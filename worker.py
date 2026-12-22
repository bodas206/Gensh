"""Background worker process: catalog indexer + stream warmer.

Runs separately from the Flask process so heavy HTML parsing never slows the UI.
The web process talks to it through the shared SQLite database (meta + warm_pings).
"""
import os
import sys
import threading
import time
import traceback

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gensh import db  # noqa: E402

db.init()


def _heartbeat():
    while True:
        try:
            db.meta_set("worker_ts", time.time())
        except Exception:
            pass
        time.sleep(2.0)


def _breaker_loop():
    """Every worker tick: tune the source breakers.

    If a breaker has been open for longer than its window, ``tune()`` re-arms
    it to 'half-open' and a single probe decides whether the site is back. A
    source that stays down costs one lightweight request per window (capped
    at 10 minutes), never a torrent of failures, and comes back on its own.
    """
    from gensh import health
    time.sleep(8)
    while True:
        try:
            health.tune()
            # if any source is open/half, probe it (one tiny GET each)
            for src in health.SOURCES:
                h = health.info(src)
                if h["state"] in ("open", "half") and h["retry_in"] <= 0:
                    health.tune(src, force_probe=True)
        except Exception:
            pass
        time.sleep(30)


def _refresh_watcher(indexer, last):
    while True:
        try:
            req = float(db.meta_get("refresh_req", "0") or 0)
            if req > last:
                last = req
                if req > time.time() - 600:
                    indexer.refresh_now()
        except Exception:
            pass
        time.sleep(1.2)


_locks = []


def _single_instance():
    """Named OS mutex: only one worker process may exist per session."""
    if os.name != "nt":
        return True
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        h = k32.CreateMutexW(None, False, "Local\\GenshWorker")
        if not h:
            return True
        _locks.append(h)
        return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS
    except Exception:
        return True


def _lower_priority():
    """Crawling must never compete with the UI, Chrome or playback."""
    if os.name != "nt":
        return
    try:
        import ctypes
        BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        k32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k32.SetPriorityClass.restype = ctypes.c_int
        k32.SetPriorityClass(k32.GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS)
    except Exception:
        pass


def main():
    if not _single_instance():
        return
    _lower_priority()
    db.meta_set("worker_pid", os.getpid())
    db.meta_set("worker_ts", time.time())
    try:
        db.meta_set("worker_started", time.time())
    except Exception:
        pass

    from gensh.warmer import warmer
    from gensh.indexer import indexer

    try:
        last_req = float(db.meta_get("refresh_req", "0") or 0)
    except Exception:
        last_req = 0.0

    threading.Thread(target=_heartbeat, name="heartbeat", daemon=True).start()
    threading.Thread(target=_breaker_loop, name="breaker", daemon=True).start()
    warmer.start()
    indexer.start()
    threading.Thread(target=_refresh_watcher, args=(indexer, last_req), name="refresh-watch", daemon=True).start()
    print("Gensh worker running, pid", os.getpid(), flush=True)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        sys.exit(1)
