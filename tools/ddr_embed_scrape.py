"""Precompute Drama Cafe embed-page URLs for every item vid (local only).

Drama Cafe's own host sits behind a Cloudflare managed challenge that blocks
datacenter IPs (Vercel / GitHub Actions), while its player embed hosts
(1vid.xyz / vidspeeds.org) and their CDN streams are reachable from anywhere.
This tool scrapes ``embed.php?vid=<vid>`` from a residential connection and
stores the resulting embed URL in the local ``ddr_embed`` table; the catalog
export ships that map as ``ddr_embed.json.gz`` so cloud playback never needs
to touch the challenged host.

Usage:
    python tools/ddr_embed_scrape.py [--workers 24] [--limit N] [--retry-empty]
"""
import argparse
import os
import re
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "data", "gensh.db")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
HEADERS = {"User-Agent": UA, "Accept": "text/html", "Accept-Language": "ar,en;q=0.8"}
ENTRY = "https://dramacafe-tv1.click/embed.php?vid="
IFRAME = re.compile(r"<iframe[^>]+src=[\"']([^\"']+)[\"']", re.I)

_local = threading.local()
_stop = threading.Event()
_stats = {"ok": 0, "empty": 0, "err": 0, "blocked": 0}
_slock = threading.Lock()
_started = time.time()


def _session():
    s = getattr(_local, "s", None)
    if s is None:
        s = requests.Session()
        s.headers.update(HEADERS)
        ad = requests.adapters.HTTPAdapter(pool_connections=2, pool_maxsize=8, max_retries=0)
        s.mount("https://", ad)
        _local.s = s
    return s


def _bump(k):
    with _slock:
        _stats[k] += 1


def fetch_embed(vid, attempts=3):
    url = ENTRY + vid
    for i in range(attempts):
        if _stop.is_set():
            return None
        try:
            r = _session().get(url, timeout=(5, 12), verify=False, allow_redirects=True)
            code = r.status_code
            text = r.text or ""
            if code in (403, 429, 503) or "Just a moment" in text[:600] or "cf-chl" in text[:4000]:
                _bump("blocked")
                time.sleep(2.5 * (i + 1) + 0.5 * i)
                continue
            if code >= 400:
                time.sleep(0.8 * (i + 1))
                continue
            m = IFRAME.search(text)
            if m:
                src = m.group(1).strip()
                if src.startswith("//"):
                    src = "https:" + src
                if src.startswith("http") and "dramacafe" not in src:
                    return src
            return ""
        except Exception:
            time.sleep(0.6 * (i + 1))
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=24)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--retry-empty", action="store_true")
    ap.add_argument("--db", default=DB)
    a = ap.parse_args()
    c0 = sqlite3.connect(a.db, timeout=60)
    c0.execute("PRAGMA journal_mode=WAL")
    c0.execute(
        "CREATE TABLE IF NOT EXISTS ddr_embed (vid TEXT PRIMARY KEY, embed TEXT NOT NULL, ts REAL)")
    c0.commit()
    done = {r[0] for r in c0.execute("SELECT vid FROM ddr_embed") if (r[1] if False else True)}
    if a.retry_empty:
        done = {r[0] for r in c0.execute("SELECT vid FROM ddr_embed WHERE embed<>''")}
    vids = []
    seen = set()
    for (u,) in c0.execute(
            "SELECT e.url FROM episodes e JOIN items i ON i.id=e.item_id "
            "WHERE e.source='ddr' AND i.canonical=1 AND COALESCE(i.hidden,0)=0"):
        m = re.search(r"vid=([^&#]+)", u or "")
        if not m:
            continue
        v = m.group(1)
        if v in seen or v in done:
            continue
        seen.add(v)
        vids.append(v)
    c0.close()
    if a.limit:
        vids = vids[:a.limit]
    total = len(vids)
    print("todo %d (already %d)" % (total, len(done)), flush=True)
    if not total:
        return

    wq = __import__("queue").Queue()
    for v in vids:
        wq.put(v)
    wlock = threading.Lock()
    buf = []
    last_log = [time.time()]

    def flush(force=False):
        with wlock:
            if not buf or (not force and len(buf) < 60):
                return
            rows = list(buf)
            buf.clear()
        c = sqlite3.connect(a.db, timeout=60)
        c.execute("PRAGMA busy_timeout=30000")
        c.executemany("INSERT OR REPLACE INTO ddr_embed (vid,embed,ts) VALUES (?,?,?)", rows)
        c.commit()
        c.close()

    def work():
        while not _stop.is_set():
            try:
                v = wq.get_nowait()
            except Exception:
                return
            emb = fetch_embed(v)
            if emb is None:
                _bump("err")
            elif emb == "":
                _bump("empty")
                with wlock:
                    buf.append((v, "", time.time()))
            else:
                _bump("ok")
                with wlock:
                    buf.append((v, emb, time.time()))
            flush()
            now = time.time()
            with wlock:
                if now - last_log[0] >= 10:
                    last_log[0] = now
                    el = max(1.0, now - _started)
                    done_n = _stats["ok"] + _stats["empty"]
                    rate = done_n / el
                    eta = (wq.qsize()) / rate if rate > 0 else 0
                    print("ok=%d empty=%d err=%d blocked=%d q=%d rate=%.1f/s eta=%.0fm" % (
                        _stats["ok"], _stats["empty"], _stats["err"], _stats["blocked"],
                        wq.qsize(), rate, eta / 60.0), flush=True)
                    if _stats["blocked"] > 60 and rate < 2:
                        print("too many blocks; backing off", flush=True)
                        _stop.set()

    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        for _ in range(a.workers):
            ex.submit(work)
    flush(True)
    print("DONE ok=%d empty=%d err=%d blocked=%d in %.0fs" % (
        _stats["ok"], _stats["empty"], _stats["err"], _stats["blocked"], time.time() - _started),
        flush=True)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    main()
