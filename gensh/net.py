"""HTTP layer: pooled sessions, retries, tolerant TLS."""
import threading
import time
import urllib3
import requests

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

BASE_HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ar,en-US;q=0.8,en;q=0.7",
    "Cache-Control": "no-cache",
}

_local = threading.local()

_shared = None
_shared_lock = threading.Lock()


def session():
    s = getattr(_local, "session", None)
    if s is None:
        s = requests.Session()
        s.headers.update(BASE_HEADERS)
        ad = requests.adapters.HTTPAdapter(pool_connections=24, pool_maxsize=48, max_retries=0)
        s.mount("https://", ad)
        s.mount("http://", ad)
        _local.session = s
    return s


def shared():
    """One process-wide pooled session: reuses TLS connections across worker threads
    (video proxy, segment fetches, playlists) so CDN requests skip the handshake."""
    global _shared
    if _shared is None:
        with _shared_lock:
            if _shared is None:
                s = requests.Session()
                s.headers.update(BASE_HEADERS)
                ad = requests.adapters.HTTPAdapter(pool_connections=48, pool_maxsize=128, max_retries=0)
                s.mount("https://", ad)
                s.mount("http://", ad)
                _shared = s
    return _shared


def get(url, referer=None, headers=None, timeout=(5, 10), retries=1, verify=True, stream=False):
    """GET with retry + TLS fallback. Returns a Response or raises the last error."""
    h = {}
    if referer:
        h["Referer"] = referer
    if headers:
        h.update(headers)
    last = None
    for attempt in range(retries + 1):
        try:
            r = session().get(url, headers=h, timeout=timeout, verify=verify, stream=stream)
            if r.status_code >= 500:
                last = requests.HTTPError("server %s" % r.status_code, response=r)
                time.sleep(0.35 * (attempt + 1))
                continue
            return r
        except requests.exceptions.SSLError as e:
            last = e
            verify = False
        except Exception as e:  # noqa: BLE001 - network layer is intentionally tolerant
            last = e
            time.sleep(0.3 * (attempt + 1))
    if last:
        raise last
    raise RuntimeError("request failed")


def text(url, referer=None, encoding=None, **kw):
    r = get(url, referer=referer, **kw)
    if encoding:
        r.encoding = encoding
    elif not r.encoding or r.encoding.lower() == "iso-8859-1":
        r.encoding = "utf-8"
    return r.text


def head_ok(url, referer=None, timeout=6):
    try:
        r = get(url, referer=referer, timeout=(4, timeout), retries=0, verify=False)
        return r.status_code < 400
    except Exception:
        return False
