"""Deploy Gensh cloud app (static web/ + Flask API) to Vercel.

Usage:
    python tools/cloud_deploy.py --project gensh --target production
    python tools/cloud_deploy.py --project gensh-probe --alias gensh-probe.vercel.app

Reads the token from data/secrets/vercel_token.txt (never committed).
Default project ``gensh`` is the live one (gensh-tv.vercel.app); use a probe
project for verification before switching production.
"""
import argparse
import base64
import json
import os
import sys
import time

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOKEN = os.path.join(ROOT, "data", "secrets", "vercel_token.txt")
TEAM = "team_C7rJNUsRBhfVOmn48H21T5CA"
API = "https://api.vercel.com"

INCLUDE_DIRS = ("gensh", "web")
SKIP_NAMES = {".map", "gensh.apk"}


def _tok():
    return open(TOKEN, encoding="utf-8").read().strip()


def collect_files():
    files = []

    def add(rel, raw):
        files.append({"file": rel.replace(os.sep, "/"),
                      "data": base64.b64encode(raw).decode("ascii"),
                      "encoding": "base64"})

    for rel in ("index.py", "app.py", "pyproject.toml"):
        p = os.path.join(ROOT, rel)
        if os.path.exists(p):
            add(rel, open(p, "rb").read())
    for d in INCLUDE_DIRS:
        base = os.path.join(ROOT, d)
        for dp, dn, fn in os.walk(base):
            dn[:] = [x for x in dn if x != "__pycache__" and not x.startswith(".")]
            for f in fn:
                if f in SKIP_NAMES or f.endswith(".map") or f.endswith(".pyc"):
                    continue
                p = os.path.join(dp, f)
                rel = os.path.relpath(p, ROOT)
                add(rel, open(p, "rb").read())
    return files


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default="gensh")
    ap.add_argument("--target", default="production")
    ap.add_argument("--alias", default="")
    ap.add_argument("--test", action="store_true", help="only show files + size")
    a = ap.parse_args()

    files = collect_files()
    total = sum(len(f["data"]) for f in files)
    print("files:", len(files), "inline KB:", total // 1024)
    if total > 9 * 1024 * 1024:
        raise SystemExit("inline payload too large for one request: %d KB" % (total // 1024))
    if a.test:
        return

    tok = _tok()
    H = {"Authorization": "Bearer " + tok, "Content-Type": "application/json"}
    params = {"teamId": TEAM}
    body = {"name": a.project, "files": files, "target": a.target,
            "projectSettings": {"framework": "flask"}}
    st, dep = _call(API + "/v13/deployments?forceNew=1", "POST", body, H, params)
    if st not in (200, 201):
        raise SystemExit("deploy failed: %s %s" % (st, str(dep)[:500]))
    did = dep["id"]
    print("deployment:", did, dep.get("url"))
    d = None
    for _ in range(120):
        st, d = _call(API + "/v13/deployments/" + did, "GET", None, H, params)
        rs = (d or {}).get("readyState")
        if rs == "READY":
            print("READY:", d.get("url"), "aliases:", d.get("alias"))
            break
        if rs in ("ERROR", "CANCELED"):
            raise SystemExit("deployment %s" % rs)
        time.sleep(4)
    else:
        raise SystemExit("deployment not ready in 8 min")

    url = "https://" + d["url"]
    print("url:", url)

    if a.alias:
        st, out = _call(API + "/v10/projects/%s/alias" % a.project, "POST",
                        {"alias": a.alias, "deploymentId": did}, H, params)
        print("alias:", st, str(out)[:200])

    # wait for aliases and verify the three core endpoints
    for attempt in range(6):
        time.sleep(5)
        try:
            r = requests.get(url + "/api/health", timeout=20)
            h = r.json()
            if r.status_code == 200 and h.get("ok"):
                break
        except Exception as e:  # noqa: BLE001
            print("waiting:", str(e)[:80])
    else:
        raise SystemExit("health check failed on deployment url")
    for path in ("/", "/api/health", "/api/home", "/api/browse?kind=series&limit=3",
                 "/api/categories"):
        try:
            r = requests.get(url + path, timeout=60)
            print(" ", path[:40], r.status_code, len(r.content) // 1024, "KB",
                  r.headers.get("Content-Type", "")[:24])
        except Exception as e:  # noqa: BLE001
            print(" ", path, "ERR", str(e)[:100])


def _call(url, method, body, H, params):
    try:
        r = requests.request(method, url, headers=H, params=params,
                             json=body if body is not None else None, timeout=180)
        try:
            data = r.json()
        except Exception:
            data = r.text[:400]
        return r.status_code, data
    except Exception as e:  # noqa: BLE001
        return 0, str(e)[:300]


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    main()
