"""Per-source health: circuit breakers so a dead site never drags the app down.

Every source (ddr / akwam / laroza / myseed) has an independent breaker kept in
the ``meta`` table, so the web process and the worker process always agree:

    closed     normal: requests flow, failures are counted
    open       the site just failed repeatedly: no requests are sent at all
               (indexer jobs skip it, detail pages short-circuit, playback goes
               straight to the mirror on another platform)
    half-open  one cheap probe per backoff window; a success closes the breaker
               and the source is picked back up automatically

Backoff is exponential with jitter, capped at MAX_OPEN, so a site that is down
for an hour costs one small request every 10 minutes instead of thousands of
failed page fetches. Recovery is automatic: ``probe_all()`` runs in the worker
and closes the breaker the moment the site answers again.
"""
import json
import random
import threading
import time

from . import db

SOURCES = ("ddr", "akwam", "laroza", "myseed", "shofha")

FAILS_TO_OPEN = 3          # consecutive failures before the breaker opens
OKS_TO_CLOSE = 1           # a half-open probe success closes it
BASE_OPEN = 30.0           # first cool-down (seconds)
MAX_OPEN = 600.0           # cap: probe at most every 10 minutes
DEGRADED_MS = 6000         # slower than this = "degraded" (still usable)

# A source is "critical" when the catalog cannot live without it; a non-critical
# outage only dims rows instead of stalling the whole refresh.
CRITICAL = {"ddr", "akwam", "laroza", "myseed", "shofha"}

_cache = {}
_cache_lock = threading.Lock()
_CACHE_TTL = 1.0


def _key(src):
    return "health:" + src


def _blank(src):
    return {
        "src": src,
        "state": "closed",      # closed | open | half
        "fails": 0,
        "oks": 0,
        "open_until": 0.0,
        "last_ok": 0.0,
        "last_fail": 0.0,
        "ms": 0,
        "err": "",
        "trips": 0,
    }


def record(src, ok, ms=0, err=""):
    """Record one request outcome for a source."""
    if src not in SOURCES:
        return
    lock = _src_lock(src)
    with lock:
        now = time.time()
        h = _load(src, fresh=True)
        if ok:
            h["oks"] = int(h.get("oks") or 0) + 1
            h["fails"] = 0
            h["last_ok"] = now
            h["state"] = "closed"
            h["open_until"] = 0.0
            ewma = int(h.get("ms") or 0)
            h["ms"] = int(ms) if not ewma else int(ewma * 0.7 + ms * 0.3)
            h["err"] = ""
        else:
            h["fails"] = int(h.get("fails") or 0) + 1
            h["last_fail"] = now
            h["err"] = str(err)[:200]
            if h["fails"] >= FAILS_TO_OPEN:
                trips = int(h.get("trips") or 0) + 1
                h["trips"] = trips
                # step backoff from the trip point, not from the fail count:
                # 30s -> 60s -> 120s -> 240s -> 480s -> 600s (capped)
                step = min(MAX_OPEN, BASE_OPEN * (2 ** max(0, min(h["fails"] - FAILS_TO_OPEN, 6))))
                back = step * (0.85 + random.random() * 0.3)
                h["state"] = "open"
                h["open_until"] = now + back
        _save(src, h)


_src_locks = {}
_src_locks_guard = threading.Lock()


def _src_lock(src):
    """Serialises read-modify-write of one breaker row across threads."""
    with _src_locks_guard:
        return _src_locks.setdefault(src, threading.RLock())


def _load(src, fresh=False):
    now = time.time()
    if not fresh:
        with _cache_lock:
            hit = _cache.get(src)
        if hit and now - hit[0] < _CACHE_TTL:
            return dict(hit[1])
    try:
        raw = db.meta_get(_key(src))
    except Exception:
        raw = None
    h = _blank(src)
    if raw:
        try:
            h.update(json.loads(raw))
        except Exception:
            pass
    with _cache_lock:
        _cache[src] = (now, dict(h))
    return h


def _save(src, h):
    # a worker and the web process both write here: always write the version
    # of the row we loaded (read-modify-write serialised by busy_timeout) so a
    # stale in-memory copy never overwrites a newer state from the other proc.
    try:
        db.meta_set(_key(src), json.dumps(h, ensure_ascii=False))
    except Exception:
        pass
    with _cache_lock:
        _cache[src] = (time.time(), dict(h))


def invalidate():
    """Drop the local cache (used after a write from another process)."""
    with _cache_lock:
        _cache.clear()


def info(src):
    """Public snapshot of a source's health (safe for JSON)."""
    h = _load(src)
    now = time.time()
    st = h.get("state") or "closed"
    if st == "open" and float(h.get("open_until") or 0) <= now:
        st = "half"          # window elapsed: next caller may probe
    out = {
        "source": src,
        "state": st,
        "fails": int(h.get("fails") or 0),
        "trips": int(h.get("trips") or 0),
        "ms": int(h.get("ms") or 0),
        "last_ok": float(h.get("last_ok") or 0),
        "last_fail": float(h.get("last_fail") or 0),
        "retry_in": max(0, int(float(h.get("open_until") or 0) - now)),
        "err": h.get("err") or "",
    }
    if out["state"] == "closed" and out["ms"] > DEGRADED_MS:
        out["state"] = "degraded"
    out["usable"] = out["state"] in ("closed", "degraded")
    try:
        from . import sources as _sources
        b = _sources.current_base(src)
        if b:
            out["base"] = b
    except Exception:  # noqa: BLE001
        pass
    return out


def usable(src, allow_half=True):
    """True when a request to this source should be attempted right now."""
    if src not in SOURCES:
        return True
    h = _load(src)
    if (h.get("state") or "closed") != "open":
        return True
    if float(h.get("open_until") or 0) <= time.time():
        if allow_half:
            # claim the half-open probe so only one thread goes out
            h["state"] = "half"
            _save(src, h)
            return True
        return False
    return False


def all_info():
    return {s: info(s) for s in SOURCES}


def order(preferred=None, exclude=()):
    """Sources ordered best-first: healthy ones before open ones.

    Used by playback fallback and by the warmer so the app always talks to the
    fastest healthy mirror instead of a dead host.
    """
    pool = [s for s in SOURCES if s not in exclude]
    if preferred and preferred in pool:
        pool.remove(preferred)
        pool.insert(0, preferred)
    rows = [(s, info(s)) for s in pool]
    rows.sort(key=lambda x: (0 if x[1]["usable"] else 1,
                             x[1]["retry_in"],
                             x[1]["ms"] or 0))
    return [s for s, _ in rows]


# ------------------------------------------------------------------- probing
def probe(src, timeout=6):
    """One tiny GET against a source home page. Returns (ok, ms, err)."""
    from . import net
    from .sources import get as get_source, resolve as resolve_base
    t0 = time.time()
    try:
        src_mod = get_source(src)
        if getattr(src_mod, "SELF_CONTAINED", False):
            # nothing to fetch: MySeed is fully pre-indexed in SQLite
            record(src, True, 0)
            return True, 0, ""
        # domain tracking: resolve() probes the current base and every known
        # alternate, adopts redirects, and persists the live host so the whole
        # app follows a provider that rotated its domain.
        url = resolve_base(src, force=True, timeout=timeout) or getattr(src_mod, "BASE", "")
        if not url:
            return True, 0, ""
        # the lightest page each site has (search or the home page itself)
        r = net.get(url, referer=getattr(src_mod, "REFERER", None),
                    headers=getattr(src_mod, "FETCH_HEADERS", None),
                    timeout=(4, timeout), retries=0, verify=False, stream=True,
                    bypass_breaker=True)
        code = r.status_code
        try:
            r.close()
        except Exception:
            pass
        ms = int((time.time() - t0) * 1000)
        ok = code < 500 and code != 403 and code != 429
        record(src, ok, ms, "" if ok else "http %s" % code)
        return ok, ms, "" if ok else "http %s" % code
    except Exception as e:  # noqa: BLE001
        ms = int((time.time() - t0) * 1000)
        record(src, False, ms, str(e)[:160])
        return False, ms, str(e)[:160]


def probe_all(force=False):
    """Probe every source that is open/half-open (or all of them if forced)."""
    out = {}
    for s in SOURCES:
        h = info(s)
        if force or not h["usable"] or h["state"] in ("open", "half"):
            ok, ms, err = probe(s)
            out[s] = {"ok": ok, "ms": ms, "err": err}
    return out


def tune(src=None, force_probe=False):
    """Re-arm an open breaker whose cool-down has elapsed so the next probe
    can promote it to half-open. With force_probe a single tiny GET decides."""
    targets = [src] if src else list(SOURCES)
    out = {}
    now = time.time()
    for s in targets:
        h = _load(s, fresh=True)
        if h.get("state") != "open":
            out[s] = h.get("state") or "closed"
            continue
        if float(h.get("open_until") or 0) <= now:
            h["state"] = "half"
            _save(s, h)
            out[s] = "half"
            if force_probe:
                ok, _ms, _err = probe(s)
                out[s] = "closed" if ok else "open"
                # probe() records the outcome; double-check state
                out[s] = info(s)["state"]
        else:
            out[s] = "open"
    return out
