# -*- coding: utf-8 -*-
"""Publish the static Gensh web/ to Vercel and point its rewrites at the backend.

Usage:
  python publish_vercel.py                 # backend = data/public_url.txt
  python publish_vercel.py https://backend # explicit backend
  python publish_vercel.py https://backend gensh-tv.vercel.app

Reads the Vercel token from $VERCEL_TOKEN or data/secrets/vercel_token.txt
(never committed). Prints the stable URL and writes data/web_url.txt.
"""
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(ROOT, "web")
DATA = os.path.join(ROOT, "data")
PROJECT = "gensh"
DEFAULT_WEB = "https://gensh-tv.vercel.app"


def token():
    t = os.environ.get("VERCEL_TOKEN", "").strip()
    if t:
        return t
    for p in (
        os.path.join(DATA, "secrets", "vercel_token.txt"),
        os.path.join(os.path.expanduser("~"), ".gensh_vercel_token"),
    ):
        try:
            with open(p, encoding="utf-8") as f:
                v = f.read().strip()
            if v:
                return v
        except OSError:
            pass
    raise SystemExit("no Vercel token: set VERCEL_TOKEN or data/secrets/vercel_token.txt")


def call(url, vt, method="GET", body=None):
    h = {"Authorization": "Bearer " + vt, "User-Agent": "gensh-publish/1.0", "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            raw = r.read().decode("utf-8", "ignore")
            return r.status, (json.loads(raw) if raw.strip().startswith(("{", "[")) else raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "ignore")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw[:500]


def deployment_config(backend):
    return {
        "version": 2,
        "framework": None,
        "rewrites": [
            {"source": "/api/:path*", "destination": backend + "/api/:path*"},
            {"source": "/stream", "destination": backend + "/stream"},
            {"source": "/img", "destination": backend + "/img"},
        ],
        "headers": [
            {"source": "/sw.js", "headers": [{"key": "Cache-Control", "value": "no-cache, no-store, must-revalidate"}]},
            {"source": "/version.json", "headers": [{"key": "Cache-Control", "value": "no-cache, no-store, must-revalidate"}]},
            {"source": "/manifest.webmanifest", "headers": [{"key": "Content-Type", "value": "application/manifest+json"}]},
        ],
    }


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    backend = args[0].rstrip("/") if args else ""
    if not backend:
        try:
            with open(os.path.join(DATA, "public_url.txt"), encoding="utf-8") as f:
                backend = f.read().strip().rstrip("/")
        except OSError:
            raise SystemExit("no backend: pass a URL or run start_gensh.py first")
    if backend.startswith("http://127.0.0.1") or backend.startswith("http://localhost"):
        raise SystemExit("backend must be publicly reachable (not localhost)")
    web_url = (args[1] if len(args) > 1 else DEFAULT_WEB).rstrip("/")
    vt = token()

    files = []
    for base, _dirs, names in os.walk(WEB):
        for n in names:
            if n.endswith(".map"):
                continue
            p = os.path.join(base, n)
            rel = os.path.relpath(p, WEB).replace(os.sep, "/")
            with open(p, "rb") as f:
                raw = f.read()
            files.append({"file": rel, "data": base64.b64encode(raw).decode("ascii"), "encoding": "base64"})
    cfg = deployment_config(backend)
    files.append({"file": "vercel.json",
                  "data": base64.b64encode(json.dumps(cfg, ensure_ascii=False).encode("utf-8")).decode("ascii"),
                  "encoding": "base64"})
    kb = sum(len(f["data"]) for f in files) * 3 // 4 // 1024
    print("publishing", len(files), "files (~%d KB) -> %s via %s" % (kb, web_url, backend))

    body = {
        "name": PROJECT,
        "files": files,
        "target": "production",
        "projectSettings": {"framework": None, "buildCommand": None, "installCommand": None,
                            "outputDirectory": None, "devCommand": None},
    }
    st, dep = call("https://api.vercel.com/v13/deployments?forceNew=1", vt, "POST", body)
    if st not in (200, 201) or not isinstance(dep, dict):
        raise SystemExit("deploy failed: %s %s" % (st, str(dep)[:600]))
    did = dep.get("id")
    print("deployment:", did, dep.get("url"))
    state = dep.get("readyState")
    for i in range(80):
        if state in ("READY", "ERROR", "CANCELED"):
            break
        time.sleep(3)
        st, d = call("https://api.vercel.com/v13/deployments/" + did, vt)
        state = d.get("readyState") if isinstance(d, dict) else "?"
        if i % 5 == 0:
            print("  ...", state)
    if state != "READY":
        raise SystemExit("deployment ended as %s" % state)

    # make sure the stable alias owns this production deployment
    st, p = call("https://api.vercel.com/v9/projects/" + PROJECT, vt)
    pid = p.get("id") if isinstance(p, dict) else None
    if pid:
        st, d = call("https://api.vercel.com/v9/projects/%s/domains" % pid, vt)
        names = [x.get("name") for x in (d.get("domains") or [])] if isinstance(d, dict) else []
        if web_url.replace("https://", "") not in names:
            call("https://api.vercel.com/v10/projects/%s/domains" % pid, vt, "POST",
                 {"name": web_url.replace("https://", "")})

    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, "web_url.txt"), "w", encoding="utf-8", newline="\n") as f:
        f.write(web_url + "/\n")
    print("live:", web_url + "/")


if __name__ == "__main__":
    main()
