"""Build the compact, read-only catalogue bundle used by the cloud API.

The local machine keeps the full 277 MB SQLite (scrape state, per-item error
logs, MySeed staging tables).  The cloud function needs only what the app can
serve: canonical cards, their episodes, cached streams, hub categories and a
handful of meta keys.  This script copies exactly that into a small SQLite file
(and optionally gzips it) so it can live inside the Vercel function bundle or in
a GitHub release asset.

Usage:
    python tools/cloud_bundle.py                # build/dist/gensh-cloud.db (+ .gz)
    python tools/cloud_bundle.py --out path.db
"""
import argparse
import gzip
import json
import os
import shutil
import sqlite3
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "data", "gensh.db")
OUT_DIR = os.path.join(ROOT, "build")

# meta keys the cloud app actually reads
META_KEYS = ("status_json",)
META_PREFIXES = ("health:",)


def log(*a):
    print(*a, flush=True)


def build(src=SRC, out=None):
    out = out or os.path.join(OUT_DIR, "gensh-cloud.db")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = out + ".tmp"
    for p in (tmp, tmp + "-wal", tmp + "-shm"):
        try:
            os.remove(p)
        except OSError:
            pass
    if not os.path.exists(src):
        raise SystemExit("source db missing: " + src)

    s = sqlite3.connect("file:%s?mode=ro" % src.replace("\\", "/"), uri=True, timeout=60)
    s.row_factory = sqlite3.Row
    d = sqlite3.connect(tmp, timeout=60)
    d.row_factory = sqlite3.Row
    d.executescript("""
    PRAGMA journal_mode=OFF;
    PRAGMA synchronous=OFF;
    PRAGMA page_size=4096;
    CREATE TABLE items (
        id TEXT PRIMARY KEY, source TEXT, kind TEXT, title TEXT, base_title TEXT,
        season INTEGER, poster TEXT, backdrop TEXT, year TEXT, rating REAL,
        quality TEXT, ep_count INTEGER, genres TEXT, plot TEXT, url TEXT,
        extra TEXT, added REAL, seen REAL, family TEXT, ep_hint INTEGER,
        canonical INTEGER DEFAULT 1, hidden INTEGER DEFAULT 0);
    CREATE TABLE episodes (
        id TEXT PRIMARY KEY, item_id TEXT, source TEXT, season INTEGER, num INTEGER,
        title TEXT, poster TEXT, url TEXT, duration TEXT, ord INTEGER, qualities TEXT);
    CREATE TABLE streams (
        key TEXT PRIMARY KEY, url TEXT, referer TEXT, kind TEXT, quality TEXT,
        created REAL, qualities TEXT);
    CREATE TABLE cats (item_id TEXT, cat TEXT, PRIMARY KEY (item_id, cat));
    CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
    CREATE TABLE progress (
        ep_id TEXT PRIMARY KEY, item_id TEXT, pos REAL, dur REAL, updated REAL);
    """)

    t0 = time.time()
    # 1. canonical, visible cards only
    ids = [r["id"] for r in s.execute(
        "SELECT id FROM items WHERE canonical=1 AND COALESCE(hidden,0)=0")]
    log("canonical items:", len(ids))
    keep = set(ids)
    rows = []
    cols = ("id source kind title base_title season poster backdrop year rating "
            "quality ep_count genres plot url extra added seen family ep_hint "
            "canonical hidden").split()
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        q = "SELECT %s FROM items WHERE id IN (%s)" % (",".join(cols), ",".join("?" * len(chunk)))
        for r in s.execute(q, chunk):
            rows.append(tuple(r))
    d.executemany("INSERT INTO items (%s) VALUES (%s)" % (
        ",".join(cols), ",".join("?" * len(cols))), rows)
    log("items copied:", len(rows), "%.1fs" % (time.time() - t0))
    d.commit()

    # 2. episodes of those cards
    t0 = time.time()
    eps = s.execute(
        "SELECT id,item_id,source,season,num,title,poster,url,duration,ord,qualities "
        "FROM episodes WHERE item_id IN (SELECT id FROM items WHERE canonical=1 "
        "AND COALESCE(hidden,0)=0) ORDER BY item_id, season, ord, num")
    n = 0
    while True:
        batch = eps.fetchmany(5000)
        if not batch:
            break
        d.executemany("INSERT OR IGNORE INTO episodes VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      [tuple(r) for r in batch])
        n += len(batch)
    d.commit()
    log("episodes copied:", n, "%.1fs" % (time.time() - t0))

    # 3. cached streams (playable without touching a provider page)
    t0 = time.time()
    streams = [tuple(r) for r in s.execute(
        "SELECT key,url,referer,kind,quality,created,qualities FROM streams")]
    d.executemany("INSERT OR REPLACE INTO streams VALUES (?,?,?,?,?,?,?)", streams)
    log("streams copied:", len(streams), "%.1fs" % (time.time() - t0))

    # 4. hub categories of visible cards
    t0 = time.time()
    cats = [tuple(r) for r in s.execute(
        "SELECT c.item_id, c.cat FROM cats c JOIN items i ON i.id=c.item_id "
        "WHERE i.canonical=1 AND COALESCE(i.hidden,0)=0")]
    d.executemany("INSERT OR IGNORE INTO cats VALUES (?,?)", cats)
    log("cats copied:", len(cats), "%.1fs" % (time.time() - t0))

    # 5. breaker state: every source starts closed+healthy in the cloud bundle
    now = time.time()
    meta = []
    for r in s.execute("SELECT k, v FROM meta WHERE k IN (%s)" % ",".join("?" * len(META_KEYS)),
                       META_KEYS):
        meta.append((r["k"], r["v"]))
    for src_name in ("ddr", "akwam", "laroza", "myseed"):
        meta.append(("health:" + src_name, json.dumps({
            "src": src_name, "state": "closed", "fails": 0, "oks": 1,
            "open_until": 0.0, "last_ok": now, "last_fail": 0.0, "ms": 200,
            "err": "", "trips": 0})))
    d.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)", meta)

    d.commit()
    d.execute("VACUUM")
    d.close()
    s.close()

    for suf in ("-wal", "-shm"):
        try:
            os.remove(tmp + suf)
        except OSError:
            pass
    os.replace(tmp, out)
    raw = os.path.getsize(out)
    gz = out + ".gz"
    with open(out, "rb") as fi, gzip.open(gz, "wb", compresslevel=9) as fo:
        shutil.copyfileobj(fi, fo)
    zsize = os.path.getsize(gz)
    log("built: %s  %.1f MB (gz %.1f MB)" % (out, raw / 1048576, zsize / 1048576))
    return out, gz


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=SRC)
    ap.add_argument("--out", default=os.path.join(OUT_DIR, "gensh-cloud.db"))
    a = ap.parse_args()
    build(a.src, a.out)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    main()
