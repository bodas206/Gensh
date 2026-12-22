"""Gensh supervisor — keeps the web server alive forever.

Runs app.py as a child process and restarts it if it ever exits (crash, OOM,
manual kill), with a short exponential backoff when it dies young. One
instance only (Windows named mutex). Logs every start/exit to data/serve.log.

Usage:  python serve.py            (foreground)
        start /b python serve.py   (background)
"""
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
os.makedirs(DATA, exist_ok=True)
LOG = os.path.join(DATA, "serve.log")
_mutex = []


def _log(msg):
    line = "%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass
    try:
        sys.stdout.write(line)
        sys.stdout.flush()
    except Exception:
        pass


def _single_instance():
    if os.name != "nt":
        return True
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        h = k32.CreateMutexW(None, False, "Local\\GenshServe")
        if not h:
            return True
        _mutex.append(h)
        return ctypes.get_last_error() != 183
    except Exception:
        return True


def main():
    if not _single_instance():
        _log("another supervisor is already running — exit")
        return
    _log("supervisor up (pid %d)" % os.getpid())
    backoff = 1.0
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    while True:
        started = time.time()
        try:
            out = open(os.path.join(DATA, "server.log"), "ab")
            err = open(os.path.join(DATA, "server.err"), "ab")
            p = subprocess.Popen(
                [sys.executable, os.path.join(ROOT, "app.py")],
                cwd=ROOT, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                creationflags=flags, close_fds=True,
            )
            _log("server started pid %d" % p.pid)
            rc = p.wait()
        except Exception as e:  # noqa: BLE001
            rc = "spawn-error: %s" % e
        alive = time.time() - started
        _log("server exited rc=%s after %.0fs" % (rc, alive))
        if alive > 90:
            backoff = 1.0
        else:
            backoff = min(backoff * 2, 30.0)
        time.sleep(backoff)


if __name__ == "__main__":
    main()
