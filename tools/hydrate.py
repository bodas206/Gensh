"""Seed a local Gensh SQLite DB from the live cloud shards (gensh-data).

The cloud-refresh workflow runs on a fresh GitHub runner with no local DB, so
it hydrates ``data/gensh.db`` from the published shards (52k items / 372k
episodes) first.  The indexer then crawls only what is new, and
``tools/export_shards.py --push`` uploads the delta.

Usage:
    python tools/hydrate.py                 # data/gensh.db from gensh-data
    python tools/hydrate.py --db path.db
"""
import argparse
import gzip
import io
import json
import os
import sqlite3
import sys
import time

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "data", "gensh.db")
CDNS = ("https://cdn.jsdelivr.net/gh/bodas206/gensh-data@main/",
        "https://raw.githubusercontent.com/bodas206/gensh-data/main/")

ITEM_COLS = ("id", "source", "kind", "title", "base_title", "season", "poster", "backdrop",
             "year", "rating", "quality", "ep_count", "genres", "plot", "url", "extra",
             "added", "seen", "family", "ep_hint", "canonical", "hidden")
EP_COLS = ("id", "item_id", "source", "season", "num", "title", "poster", "url",
           "duration", "ord", "qualities")

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY, source TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL,
    base_title TEXT, season INTEGER DEFAULT 0, poster TEXT, backdrop TEXT, year TEXT,
    rating REAL DEFAULT 0, quality TEXT, ep_count INTEGER DEFAULT 0, genres TEXT,
    plot TEXT, url TEXT NOT NULL, extra TEXT, added REAL DEFAULT 0, seen REAL DEFAULT 0,
    family TEXT DEFAULT '', canonical INTEGER DEFAULT 1, ep_hint INTEGER DEFAULT 0,
    hidden INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS cats (item_id TEXT NOT NULL, cat TEXT NOT NULL, PRIMARY KEY (item_id, cat));
CREATE TABLE IF NOT EXISTS episodes (
    id TEXT PRIMARY KEY, item_id TEXT NOT NULL, source TEXT NOT NULL, season INTEGER DEFAULT 1,
    num INTEGER DEFAULT 0, title TEXT, poster TEXT, url TEXT, duration TEXT, ord INTEGER DEFAULT 0,
    qualities TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS streams (
    key TEXT PRIMARY KEY, url TEXT, referer TEXT, kind TEXT, quality TEXT, created REAL,
    qualities TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS progress (
    ep_id TEXT PRIMARY KEY, item_id TEXT NOT NULL, pos REAL DEFAULT 0, dur REAL DEFAULT 0,
    updated REAL DEFAULT 0);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS warm_pings (item_id TEXT PRIMARY KEY, ts REAL);
CREATE INDEX IF NOT EXISTS idx_items_kind ON items(kind);
CREATE INDEX IF NOT EXISTS idx_items_source ON items(source);
CREATE INDEX IF NOT EXISTS idx_items_added ON items(added);
CREATE INDEX IF NOT EXISTS idx_items_base ON items(base_title);
CREATE INDEX IF NOT EXISTS idx_items_seen ON items(seen DESC);
CREATE INDEX IF NOT EXISTS idx_cats_cat ON cats(cat);
CREATE INDEX IF NOT EXISTS idx_eps_item ON episodes(item_id);
"""


def _fetch(rel):
    last = None
    for base in CDNS:
        try:
            r = requests.get(base + rel, timeout=60)
            if r.status_code == 200:
                return r.content
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError("fetch %s failed: %s" % (rel, last))


def _json(rel):
    raw = _fetch(rel)
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return json.loads(raw)


def hydrate(db_path=DB, log=print):
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    if os.path.exists(db_path):
        try:
            os.remove(db_path)
        except OSError:
            pass
    c = sqlite3.connect(db_path, timeout=60)
    c.executescript(SCHEMA)
    t0 = time.time()
    idx = _json("index.json")
    items = _json("items.json.gz")
    c.executemany("INSERT OR REPLACE INTO items (%s) VALUES (%s)" % (
        ",".join(ITEM_COLS), ",".join("?" * len(ITEM_COLS))), items)
    log("items:", len(items), "%.1fs" % (time.time() - t0))
    n = 0
    for sh in idx.get("shards", []):
        rows = _json(sh["file"])
        c.executemany("INSERT OR IGNORE INTO episodes (%s) VALUES (%s)" % (
            ",".join(EP_COLS), ",".join("?" * len(EP_COLS))), rows)
        n += len(rows)
    log("episodes:", n, "%.1fs" % (time.time() - t0))
    try:
        cats = _json("cats.json.gz")
        c.executemany("INSERT OR IGNORE INTO cats VALUES (?,?)", cats)
        log("cats:", len(cats))
    except Exception as e:  # noqa: BLE001
        log("cats skip:", str(e)[:80])
    try:
        st = _json("streams.json.gz")
        c.executemany("INSERT OR REPLACE INTO streams VALUES (?,?,?,?,?,?,?)", st)
        log("streams:", len(st))
    except Exception as e:  # noqa: BLE001
        log("streams skip:", str(e)[:80])
    try:
        meta = json.loads(_fetch("meta.json").decode("utf-8"))
        c.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)", list(meta.items()))
        log("meta:", len(meta))
    except Exception as e:  # noqa: BLE001
        log("meta skip:", str(e)[:80])
    try:
        emb = _json("ddr_embed.json.gz")
        c.execute("CREATE TABLE IF NOT EXISTS ddr_embed (vid TEXT PRIMARY KEY, embed TEXT NOT NULL, ts REAL)")
        c.executemany("INSERT OR REPLACE INTO ddr_embed VALUES (?,?,?)",
                      [(k, v, time.time()) for k, v in emb.items() if v])
        log("ddr_embed:", len(emb))
    except Exception as e:  # noqa: BLE001
        log("ddr_embed skip:", str(e)[:80])
    c.commit()
    c.close()
    log("hydrated:", db_path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=DB)
    a = ap.parse_args()
    hydrate(a.db)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    main()
