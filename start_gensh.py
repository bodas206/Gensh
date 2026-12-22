"""Gensh launcher — starts the local server (serve.py) + public tunnel (cloudflared)
detached, then records the public URL in data/public_url.txt and android/assets/server.txt.

Usage:  python start_gensh.py [--no-tunnel]
"""
import os
import re
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
LOG_TUNNEL = os.path.join(DATA, "tunnel.log")
URL_FILE = os.path.join(DATA, "public_url.txt")
WEB_URL_FILE = os.path.join(DATA, "web_url.txt")
SERVER_TXT = os.path.join(ROOT, "android", "assets", "server.txt")
PORT = int(os.environ.get("GENSH_PORT", "8770"))
LOCAL = "http://127.0.0.1:%d/" % PORT

DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
NO_WINDOW = 0x08000000


def find_cloudflared():
    cands = [
        os.environ.get("GENSH_CLOUDFLARED", ""),
        os.path.join(ROOT, "bin", "cloudflared.exe"),
        os.path.join(os.environ.get("TEMP", ""), "opencode", "cloudflared.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Temp", "opencode", "cloudflared.exe"),
        os.path.join(os.environ.get("USERPROFILE", ""), "AppData", "Local", "Temp", "opencode", "cloudflared.exe"),
    ]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return ""


def healthy(url=None, timeout=4):
    try:
        with urllib.request.urlopen((url or LOCAL) + "api/health", timeout=timeout) as r:
            return r.status == 200 and b'"ok":true' in r.read(200)
    except Exception:
        return False


def start_server():
    if healthy():
        print("server: already up")
        return
    log = open(os.path.join(DATA, "serve.log"), "ab")
    subprocess.Popen([sys.executable, os.path.join(ROOT, "serve.py")], cwd=ROOT,
                     stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                     creationflags=DETACHED | NO_WINDOW, close_fds=True)
    for _ in range(40):
        time.sleep(0.5)
        if healthy():
            print("server: up on", LOCAL)
            return
    print("server: NOT healthy after 20s (see data/serve.log)")


def read_url():
    try:
        with open(URL_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def read_web_url():
    try:
        with open(WEB_URL_FILE, encoding="utf-8") as f:
            return f.read().strip().rstrip("/")
    except OSError:
        return ""


def write_server_txt(url):
    """The APK loads the stable web domain (falls back to the tunnel URL)."""
    base = read_web_url() or url.rstrip("/")
    os.makedirs(os.path.dirname(SERVER_TXT), exist_ok=True)
    with open(SERVER_TXT, "w", encoding="utf-8", newline="\n") as f:
        f.write(base + "/\n")
    return base + "/"


def start_tunnel(exe):
    old = read_url()
    for _ in range(3):
        if old and healthy(old, timeout=10):
            print("tunnel: already up ->", old)
            return old
        time.sleep(3)
    # stale quick tunnel (its URL is gone): stop old cloudflared processes first
    try:
        subprocess.run(["taskkill", "/F", "/IM", "cloudflared.exe"], capture_output=True, timeout=15)
    except Exception:
        pass
    log = open(LOG_TUNNEL, "wb")
    subprocess.Popen([exe, "tunnel", "--url", LOCAL, "--no-autoupdate", "--protocol", "http2"],
                     cwd=ROOT, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                     creationflags=DETACHED | NO_WINDOW, close_fds=True)
    url = ""
    for _ in range(60):
        time.sleep(1.0)
        try:
            txt = open(LOG_TUNNEL, "rb").read().decode("utf-8", "ignore")
        except OSError:
            txt = ""
        m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", txt)
        if m:
            url = m.group(0)
            break
    if not url:
        print("tunnel: URL not found yet (see data/tunnel.log)")
        return old
    print("tunnel:", url)
    if url != old:
        with open(URL_FILE, "w", encoding="utf-8") as f:
            f.write(url + "\n")
        print("tunnel: app loads", write_server_txt(url))
        sync_vercel(url)
        publish_web(url)
    for _ in range(20):
        if healthy(url, timeout=8):
            print("tunnel: public health OK")
            return url
        time.sleep(1.0)
    print("tunnel: public health not confirmed yet")
    return url


def sync_vercel(url):
    """Point vercel.json rewrites at the current public backend URL."""
    import json
    path = os.path.join(ROOT, "vercel.json")
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
        for rw in cfg.get("rewrites", []):
            dst = rw.get("destination", "")
            for suffix in ("/api/:path*", "/stream", "/img"):
                if dst.endswith(suffix):
                    rw["destination"] = url.rstrip("/") + suffix
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception as e:  # noqa: BLE001
        print("tunnel: vercel.json not updated:", e)


def publish_web(url):
    """Re-deploy the Vercel web so its rewrites follow the new tunnel URL.

    Only runs when data/secrets/vercel_token.txt (or $VERCEL_TOKEN) exists.
    """
    has_token = os.environ.get("VERCEL_TOKEN") or os.path.isfile(
        os.path.join(DATA, "secrets", "vercel_token.txt"))
    if not has_token:
        print("web: no Vercel token -> tunnel URL only")
        return
    script = os.path.join(ROOT, "publish_vercel.py")
    if not os.path.isfile(script):
        return
    r = subprocess.run([sys.executable, script, url], cwd=ROOT, capture_output=True, text=True)
    tail = (r.stdout or r.stderr or "").strip().splitlines()
    print("web:", tail[-1] if tail else "publish failed")


def main():
    os.makedirs(DATA, exist_ok=True)
    start_server()
    if "--no-tunnel" in sys.argv:
        url = read_url()
        if url:
            print("app loads", write_server_txt(url))
        return
    exe = find_cloudflared()
    if not exe:
        print("tunnel: cloudflared not found (set GENSH_CLOUDFLARED)")
        return
    start_tunnel(exe)


if __name__ == "__main__":
    main()
