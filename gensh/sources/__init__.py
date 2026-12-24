"""Provider registry + automatic domain tracking.

Every streaming platform Gensh reads is a module in this package exposing at
minimum::

    NAME        short id ("akwam")
    BASE        https://current-domain/
    search(q)   -> list of items  (optional, only for live search)
    DOMAINS     (optional) list of known hostnames for the platform, newest
                first.  Used by :func:`gensh.gensh.sources.resolve` to keep
                working when the operator switches domains.

``resolve(name)`` is the single place that answers "which domain is alive
right now for this provider".  The answer is cached in the ``meta`` table
(``base:<name>``) together with the timestamp of the last successful probe:

* the current base is probed first (cheap HEAD/GET, 6s);
* if it fails, every hostname in ``DOMAINS`` (plus the built-in alternates
  below) is probed in order;
* the first one that answers 200..399 becomes the persisted base — so the
  whole app (indexer, detail scrape, playback) immediately follows the
  provider to its new domain, with zero manual action.

A redirect to a *new* host (e.g. ``https://old.example/`` -> ``https://new.example``)
is also adopted as the new base, which picks up silent domain rotations.
"""
import threading
import time
from urllib.parse import urlparse, urljoin

from . import akwam, ddr, laroza, myseed, shofha

SOURCES = {"ddr": ddr, "akwam": akwam, "laroza": laroza, "myseed": myseed, "shofha": shofha}

# Extra hostnames known to mirror the big four.  They are only *candidates*:
# the resolver always probes before adopting one, and the primary ``BASE``
# in each adapter stays the preferred choice while it answers.
ALTERNATES = {
    "ddr": ("https://ddramacafe-tv.skin/", "https://dramacafe-tv.net/",
            "https://w1.dramacafe-tv.net/"),
    "akwam": ("https://akwam.ss/", "https://akwam.top/", "https://akwam.one/"),
    "laroza": ("https://laroza-tv.quest/", "https://laroza1.forum/",
               "https://larozatv.com/"),
    "myseed": ("https://myseed.sbs/", "https://myseed.tv/"),
    "shofha": ("https://w.shofha.tv/", "https://shofha.tv/", "https://www.shofha.tv/"),
}

_lock = threading.Lock()
_probe_cache = {}          # name -> (ts, ok)
_PROBE_TTL = 120.0
_probing = threading.local()   # reentrancy guard: resolve() -> net.get -> rebase()


def get(name):
    return SOURCES[name]


def names():
    return list(SOURCES)


def _meta_base_key(name):
    return "base:" + name


def current_base(name):
    """Best known working base (persisted choice, else module default)."""
    mod = SOURCES.get(name)
    if mod is not None and getattr(mod, "PIN_BASE", False):
        return getattr(mod, "BASE", "") or ""
    try:
        from .. import db
        saved = (db.meta_get(_meta_base_key(name), "") or "").strip()
        if saved:
            return saved
    except Exception:  # noqa: BLE001
        pass
    mod = SOURCES.get(name)
    return getattr(mod, "BASE", "") if mod else ""


def _set_base(name, url):
    try:
        from .. import db
        db.meta_set(_meta_base_key(name), url.rstrip("/") + "/")
    except Exception:  # noqa: BLE001
        pass
    try:
        from .. import health
        health.record(name, True, 0)
    except Exception:  # noqa: BLE001
        pass


def _norm(url):
    return (url or "").strip().rstrip("/") + "/"


def _try_probe(url, mod, timeout=6):
    """GET a candidate home page. Returns (ok, final_url, code)."""
    from .. import net
    prev = getattr(_probing, "on", False)
    _probing.on = True
    try:
        r = net.get(url, referer=getattr(mod, "REFERER", None),
                    headers=getattr(mod, "FETCH_HEADERS", None),
                    timeout=(4, timeout), retries=0, verify=False, stream=True,
                    bypass_breaker=True)
        code = r.status_code
        final = r.url or url
        try:
            r.close()
        except Exception:  # noqa: BLE001
            pass
        ok = code < 400
        return ok, final, code
    except Exception:  # noqa: BLE001
        return False, url, 0
    finally:
        _probing.on = prev


def candidates(name):
    """Ordered list of bases to try for a provider (dedup, current first)."""
    mod = SOURCES.get(name)
    doms = list(getattr(mod, "DOMAINS", ()) or ())
    cur = current_base(name)
    alt = list(ALTERNATES.get(name, ()))
    out = []
    for u in [cur] + [d if str(d).startswith("http") else "https://" + str(d) for d in doms] + alt:
        u = _norm(u)
        if u and u not in out:
            out.append(u)
    return out


def resolve(name, force=False, timeout=6):
    """Return a working base for ``name``; auto-adopts redirects and alternates."""
    mod = SOURCES.get(name)
    if mod is None:
        return ""
    if getattr(mod, "SELF_CONTAINED", False):
        return getattr(mod, "BASE", "")
    with _lock:
        hit = _probe_cache.get(name)
        if hit and not force and time.time() - hit[0] < _PROBE_TTL and hit[1]:
            return current_base(name)
    cur = current_base(name)
    ok, final, _code = _try_probe(cur, mod, timeout)
    if ok:
        fbase = _base_from(final, cur)
        if fbase and fbase != cur and not getattr(mod, "PIN_BASE", False):
            _set_base(name, fbase)
            cur = fbase
        with _lock:
            _probe_cache[name] = (time.time(), True)
        return cur
    # current base failed: walk the alternates until one answers
    for cand in candidates(name):
        if _norm(cand) == cur:
            continue
        ok, final, _code = _try_probe(cand, mod, timeout)
        if ok:
            fbase = _base_from(final, cand)
            _set_base(name, fbase or cand)
            with _lock:
                _probe_cache[name] = (time.time(), True)
            return fbase or cand
    with _lock:
        _probe_cache[name] = (time.time(), False)
    return cur


def _base_from(final_url, fallback):
    """Reduce a redirected URL to scheme://host/ (keep the site root)."""
    try:
        u = urlparse(final_url or "")
        if u.scheme in ("http", "https") and u.netloc:
            return _norm("%s://%s" % (u.scheme, u.netloc))
    except Exception:  # noqa: BLE001
        pass
    return _norm(fallback)


def rebase(url, name):
    """Rewrite ``url`` onto a provider's current base when it points at a
    different well-known hostname of the same provider."""
    if not url or not name:
        return url
    if getattr(_probing, "on", False):
        return url
    mod = SOURCES.get(name)
    if mod is None:
        return url
    cur = current_base(name)
    # make sure the live base is resolved (cheap, cached for 2 min)
    if name not in _probe_cache:
        try:
            cur = resolve(name) or cur
        except Exception:  # noqa: BLE001
            pass
    try:
        host = urlparse(url).netloc
    except Exception:  # noqa: BLE001
        return url
    known = set()
    for c in candidates(name):
        try:
            known.add(urlparse(c).netloc)
        except Exception:  # noqa: BLE001
            pass
    if host and host != urlparse(cur).netloc and host in known:
        return urljoin(cur, urlparse(url).path or "/") + (
            ("?" + urlparse(url).query) if urlparse(url).query else "")
    return url
