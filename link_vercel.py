# -*- coding: utf-8 -*-
"""Link Gensh web (Vercel) + Android app to one backend and publish online updates.

Usage:
  python link_vercel.py https://my-backend.example.com
  python link_vercel.py https://my-backend.example.com https://gensh.vercel.app --build --install

What it does:
  1. writes vercel.json: static web/ on Vercel, /api/* + /stream + /img proxied to <backend>
  2. if a Vercel web URL is given: sets android/assets/server.txt -> <web>/ so the APK loads
     the online web (any later Vercel deploy / version.json / gensh.apk update reaches the app)
  3. --build rebuilds android/Gensh.apk (and mirrors web/gensh.apk + web/version.json)
  4. --install pushes the APK to a connected adb device
"""
import json
import os
import subprocess
import sys

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.abspath(__file__))


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    if not args:
        raise SystemExit("usage: python link_vercel.py <backend_url> [vercel_web_url] [--build] [--install]")
    backend = args[0].rstrip("/")
    if not backend.startswith(("http://", "https://")):
        raise SystemExit("backend_url must start with http:// or https://")
    web = args[1].rstrip("/") + "/" if len(args) > 1 else None
    if web and not web.startswith(("http://", "https://")):
        raise SystemExit("vercel_web_url must start with http:// or https://")

    cfg = {
        "framework": None,
        "outputDirectory": "web",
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
    with open(os.path.join(ROOT, "vercel.json"), "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    print("[1/3] vercel.json -> backend", backend)

    if web:
        path = os.path.join(ROOT, "android", "assets", "server.txt")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(web + "\n")
        print("[2/3] android/assets/server.txt ->", web)
    else:
        print("[2/3] server.txt unchanged (pass the Vercel URL to point the APK online)")

    py = sys.executable
    if "--build" in flags:
        subprocess.run([py, os.path.join(ROOT, "build_apk.py")], cwd=ROOT, check=True)
        print("[3/3] APK rebuilt + web/gensh.apk + web/version.json refreshed")
    else:
        print("[3/3] skip build (add --build)")

    if "--install" in flags:
        adb = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Android", "Sdk", "platform-tools", "adb.exe")
        r = subprocess.run([adb, "devices"], capture_output=True, text=True)
        serials = [ln.split("\t")[0] for ln in r.stdout.splitlines()[1:] if "\tdevice" in ln]
        if not serials:
            print("no adb device connected")
        else:
            s = serials[0]
            subprocess.run([adb, "-s", s, "install", "-r", os.path.join(ROOT, "android", "Gensh.apk")])
            print("installed on", s)


if __name__ == "__main__":
    main()
