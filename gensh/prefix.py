"""Local byte-prefix cache for warmed video streams.

The first few MB of a warmed MP4 (the slow part: DNS + TLS + CDN TTFB + moov
atom + Chrome's initial readahead burst) are stored on disk, together with the
last MB of the file (where MP4 keeps its moov atom). /stream answers range
requests hitting either region at LAN speed; everything else is proxied upstream.
"""
import hashlib
import json
import os
import re
import threading
import time

from . import db, net

DIR = os.path.join(db.DATA, "prefix")
PREFIX_BYTES = 6 * 1024 * 1024
TAIL_BYTES = 1024 * 1024
CAP_BYTES = 1600 * 1024 * 1024  # LRU cap for the prefix folder
_lock = threading.Lock()
_locks = {}
_guard_lock = threading.Lock()

_CR = re.compile(r"bytes\s+(?:0-\d+|\*)/(\d+|\*)")


def key(u):
    return hashlib.md5(u.encode("utf-8")).hexdigest()


def _paths(k):
    return os.path.join(DIR, k + ".bin"), os.path.join(DIR, k + ".json")


def path_of(u):
    return _paths(key(u))[0]


def tail_path_of(u):
    return _paths(key(u))[0][:-4] + ".tail"


def _file_lock(k):
    with _lock:
        return _locks.setdefault(k, threading.Lock())


def _complete(m):
    if not m:
        return False
    if m.get("tail"):
        return True
    try:
        return int(m.get("total") or 0) <= int(m.get("size") or 0)
    except Exception:
        return False


def meta(u):
    """Return {size,total,ct,ts,tail?,tail_off?} when a prefix file exists."""
    if not u:
        return None
    k = key(u)
    b, j = _paths(k)
    try:
        with open(j, "r", encoding="utf-8") as fh:
            m = json.load(fh)
        size = int(m.get("size") or 0)
        total = int(m.get("total") or 0)
        if size <= 0 or total < size:
            return None
        if os.path.getsize(b) < size:
            return None
        tail = int(m.get("tail") or 0)
        tail_off = m.get("tail_off")
        if tail > 0 and tail_off is not None:
            tail_off = int(tail_off)
            tp = tail_path_of(u)
            if tail_off + tail != total or tail_off < size or not os.path.exists(tp) \
                    or os.path.getsize(tp) < tail:
                m.pop("tail", None)
                m.pop("tail_off", None)
        else:
            m.pop("tail", None)
            m.pop("tail_off", None)
        return m
    except Exception:
        return None


def remap(old_u, new_u):
    """Re-use a stored prefix when a signed stream URL rotates.

    akwam's download links carry rotating path tokens; the media bytes under
    the new link are the same file. Copy the cached prefix (and tail) to the
    new URL's key so warmed streams stay warm across re-resolves. The old key
    is kept (still valid for any in-memory playlist) and ages out via LRU.
    """
    if not old_u or not new_u or old_u == new_u:
        return False
    ok, nk = key(old_u), key(new_u)
    if ok == nk or meta(new_u):
        return False
    m = meta(old_u)
    if not m:
        return False
    ob, _oj = _paths(ok)
    nb, nj = _paths(nk)
    ot, nt = tail_path_of(old_u), tail_path_of(new_u)
    try:
        os.makedirs(DIR, exist_ok=True)
        with _guard_lock:
            _evict(int(m.get("size") or 0) + int(m.get("tail") or 0))
        pid = os.getpid()
        tmp = nb + ".remap%d" % pid
        with open(ob, "rb") as src, open(tmp, "wb") as dst:
            while True:
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                dst.write(chunk)
        os.replace(tmp, nb)
        if m.get("tail") and os.path.exists(ot):
            ttmp = nt + ".remap%d" % pid
            with open(ot, "rb") as src, open(ttmp, "wb") as dst:
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    dst.write(chunk)
            os.replace(ttmp, nt)
        else:
            m.pop("tail", None)
            m.pop("tail_off", None)
        with open(nj + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(m, fh)
        os.replace(nj + ".tmp", nj)
        return True
    except Exception:
        try:
            os.remove(nb + ".remap%d" % os.getpid())
        except OSError:
            pass
        return False


def _touch(u):
    try:
        os.utime(path_of(u), None)
    except Exception:
        pass


def _evict(need):
    try:
        files, total = [], 0
        for n in os.listdir(DIR):
            if n.endswith(".bin"):
                p = os.path.join(DIR, n)
                tp = p[:-4] + ".tail"
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                sz = st.st_size
                try:
                    sz += os.path.getsize(tp)
                except OSError:
                    tp = ""
                files.append((st.st_mtime, sz, p, tp))
                total += sz
        if total + need <= CAP_BYTES:
            return
        files.sort()
        for _mt, sz, p, tp in files:
            for f in (p, p[:-4] + ".json", tp):
                if not f:
                    continue
                try:
                    os.remove(f)
                except OSError:
                    pass
            total -= sz
            if total + need <= int(CAP_BYTES * 0.82):
                break
    except Exception:
        pass


def _fetch_tail(u, ref, b, j, m):
    """Fetch and cache the last TAIL_BYTES of the file (separate .tail file)."""
    try:
        total = int(m.get("total") or 0)
        size = int(m.get("size") or 0)
        if m.get("tail") or total <= size:
            return m
        target = min(TAIL_BYTES, total - size)
        if target <= 0:
            return m
        h = {
            "Range": "bytes=%d-%d" % (total - target, total - 1),
            "Accept": "*/*",
            "Accept-Encoding": "identity",
            "Referer": ref or "",
        }
        tr = None
        try:
            tr = net.shared().get(u, headers=h, verify=False, stream=True, timeout=(6, 25))
            if tr.status_code != 206:
                return m
            tp = tail_path_of(u)
            tmp = tp + ".tmp%d" % threading.get_ident()
            got = 0
            try:
                with open(tmp, "wb") as fh:
                    for chunk in tr.iter_content(65536):
                        if not chunk:
                            continue
                        fh.write(chunk)
                        got += len(chunk)
                        if got >= target:
                            break
                if got != target:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                    return m
                os.replace(tmp, tp)
            except Exception:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                return m
            m["tail"] = got
            m["tail_off"] = total - target
            with open(j + ".tmp%d" % os.getpid(), "w", encoding="utf-8") as fh:
                json.dump(m, fh)
            os.replace(j + ".tmp%d" % os.getpid(), j)
        finally:
            if tr is not None:
                try:
                    tr.close()
                except Exception:
                    pass
    except Exception:
        pass
    return m


def ensure(u, ref="", nbytes=PREFIX_BYTES, timeout=(6, 30)):
    """Fetch and store the first nbytes of stream url u. Blocking; None on failure."""
    if not u or not u.startswith("http"):
        return None
    k = key(u)
    b, j = _paths(k)
    m = meta(u)
    if m:
        if not _complete(m):
            m = _fetch_tail(u, ref, b, j, m)
        _touch(u)
        return m
    lk = _file_lock(k)
    if not lk.acquire(blocking=False):
        return None
    try:
        m = meta(u)
        if m:
            if not _complete(m):
                m = _fetch_tail(u, ref, b, j, m)
            _touch(u)
            return m
        os.makedirs(DIR, exist_ok=True)
        with _guard_lock:
            _evict(nbytes + TAIL_BYTES)
        h = {
            "Range": "bytes=0-%d" % (nbytes - 1),
            "Accept": "*/*",
            "Accept-Encoding": "identity",
            "Referer": ref or "",
        }
        try:
            r = net.shared().get(u, headers=h, verify=False, stream=True, timeout=timeout)
        except Exception:
            return None
        try:
            if r.status_code != 206:
                return None
            mm = _CR.search(r.headers.get("Content-Range", "") or "")
            total = int(mm.group(1)) if mm and mm.group(1).isdigit() else 0
            if total <= 0:
                return None
            tmp = b + ".tmp%d" % threading.get_ident()
            n = 0
            try:
                with open(tmp, "wb") as fh:
                    for chunk in r.iter_content(65536):
                        if not chunk:
                            continue
                        fh.write(chunk)
                        n += len(chunk)
                        if n >= nbytes:
                            break
                if n <= 0 or n > total:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                    return None
                os.replace(tmp, b)
            except Exception:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                return None
            m = {
                "size": n,
                "total": total,
                "ct": r.headers.get("Content-Type") or "video/mp4",
                "ts": time.time(),
            }
            with open(j + ".tmp", "w", encoding="utf-8") as fh:
                json.dump(m, fh)
            os.replace(j + ".tmp", j)
            m = _fetch_tail(u, ref, b, j, m)
            return m
        finally:
            try:
                r.close()
            except Exception:
                pass
    except Exception:
        return None
    finally:
        lk.release()


_pq = []
_pq_lock = threading.Lock()
_pq_set = set()
_pq_started = False
PQ_MAX = 6
PQ_DELAY = 6.0
PQ_TTL = 150.0
STREAM_PAUSE = 20.0


def stream_active():
    """True while a client is watching / fetching video bytes."""
    try:
        return (time.time() - float(db.meta_get("last_stream", "0") or 0)) < STREAM_PAUSE
    except Exception:  # noqa: BLE001
        return False


def prefetch(urls, ref="", nbytes=PREFIX_BYTES):
    """Background-fetch prefixes for alternate MP4 qualities so switching is instant."""
    global _pq_started
    if os.environ.get("GENSH_PREFIX", "1") == "0":
        return
    now = time.time()
    with _pq_lock:
        for u in urls or []:
            if not u or not str(u).startswith("http") or u in _pq_set or _complete(meta(u)):
                continue
            _pq_set.add(u)
            _pq.append((now + PQ_DELAY, u, ref or "", nbytes))
        if len(_pq) > PQ_MAX:
            drop = _pq[:-PQ_MAX]
            _pq[:] = _pq[-PQ_MAX:]
            for _t, u, _r, _n in drop:
                _pq_set.discard(u)
        if _pq and not _pq_started:
            _pq_started = True
            threading.Thread(target=_pq_loop, name="prefix-q", daemon=True).start()


def _pq_loop():
    while True:
        if stream_active():
            # never steal bandwidth from an active playback
            time.sleep(2.0)
            continue
        with _pq_lock:
            if not _pq:
                job = None
            else:
                now = time.time()
                job = None
                while _pq:
                    t, u, ref, n = _pq[0]
                    if now - t > PQ_TTL:
                        _pq.pop(0)
                        _pq_set.discard(u)
                        continue
                    if t > now:
                        break
                    _pq.pop(0)
                    _pq_set.discard(u)
                    job = (u, ref, n)
                    break
        if job is None:
            time.sleep(1.0)
            continue
        try:
            ensure(job[0], job[1], nbytes=job[2], timeout=(6, 25))
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.3)


ALT_WARM_ITEMS = 10
ALT_WARM_BYTES = PREFIX_BYTES


def _warm_alts(st):
    """Warm alternate-quality prefixes for the most prominent hot items."""
    try:
        main_url = st.get("url") or ""
        qs = json.loads(st.get("qualities") or "[]")
    except Exception:
        return 0
    if not isinstance(qs, list):
        return 0
    n = 0
    for x in qs:
        if stream_active():
            break
        if not isinstance(x, dict):
            continue
        u = x.get("url") or ""
        if not u.startswith("http") or u == main_url or _complete(meta(u)):
            continue
        if ensure(u, st.get("referer") or "", nbytes=ALT_WARM_BYTES):
            n += 1
            time.sleep(0.3)
    return n


def warm_hot(limit_items=None):
    """Fetch prefixes for cached mp4 streams of the hot set (home + browse)."""
    if os.environ.get("GENSH_PREFIX", "1") == "0" or stream_active():
        return 0
    done = 0
    seen_mp4 = 0
    try:
        ids = list(dict.fromkeys(catalog_hot_ids()))
    except Exception:
        ids = []
    for iid in ids:
        if limit_items and done >= limit_items:
            break
        if stream_active():
            break
        try:
            row = db.conn().execute(
                "SELECT id FROM episodes WHERE item_id=? ORDER BY season, num, ord LIMIT 1",
                (iid,),
            ).fetchone()
            if not row:
                continue
            st = db.get_stream(row["id"], ttl=10 ** 9)
            if not st or not st.get("url") or st.get("kind") != "mp4":
                continue
            added = False
            if not _complete(meta(st["url"])):
                if ensure(st["url"], st.get("referer") or ""):
                    done += 1
                    added = True
            if seen_mp4 < ALT_WARM_ITEMS:
                _warm_alts(st)
            seen_mp4 += 1
            if added:
                time.sleep(0.6)
        except Exception:
            continue
    return done


def catalog_hot_ids():
    from . import catalog
    return catalog.home_ids() + catalog.browse_ids()
