"""Export the local Gensh SQLite catalogue into CDN shards for gensh-data.

Reads ``data/gensh.db`` (built by the indexer / worker) and writes:

    build/split/items.json.gz       [[ITEM_COLS...], ...]
    build/split/eps_00..N.json.gz   [[EP_COLS...], ...]  (split by size)
    build/split/streams.json.gz     [[key,url,referer,kind,quality,created,qualities]]
    build/split/cats.json.gz        [[item_id, cat], ...]
    build/split/meta.json           {"health:akwam": "{...}", ...}
    build/split/index.json          {"shards":[{file,items,n,raw,gz}], "total":N, "built":ts}

The Vercel function reads these from https://cdn.jsdelivr.net/gh/bodas206/gensh-data@main/.
Publishing is done by ``tools/export_shards.py --push`` (GitHub contents API).

Usage:
    python tools/export_shards.py                # build build/split/ only
    python tools/export_shards.py --push         # + push every changed shard to gensh-data
    python tools/export_shards.py --src path.db --out dir
"""
import argparse
import gzip
import json
import os
import sqlite3
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "data", "gensh.db")
OUT = os.path.join(ROOT, "build", "split")
DATA_REPO = "bodas206/gensh-data"

ITEM_COLS = ("id", "source", "kind", "title", "base_title", "season", "poster", "backdrop",
             "year", "rating", "quality", "ep_count", "genres", "plot", "url", "extra",
             "added", "seen", "family", "ep_hint", "canonical", "hidden")
EP_COLS = ("id", "item_id", "source", "season", "num", "title", "poster", "url",
           "duration", "ord", "qualities")

# each episode shard holds at most this many rows (keeps each gz under ~1.2 MB)
EPS_PER_SHARD = 40000


def _gz_json(value):
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return gzip.compress(raw, compresslevel=9)


def build(src=SRC, out=OUT, log=print):
    os.makedirs(out, exist_ok=True)
    s = sqlite3.connect("file:%s?mode=ro" % src.replace("\\", "/"), uri=True, timeout=60)
    s.row_factory = sqlite3.Row

    # ---- items (canonical, visible)
    cols = ", ".join(ITEM_COLS)
    items = [list(r) for r in s.execute(
        "SELECT %s FROM items WHERE canonical=1 AND COALESCE(hidden,0)=0 "
        "ORDER BY seen DESC, id" % cols)]
    log("items:", len(items))
    with open(os.path.join(out, "items.json.gz"), "wb") as f:
        f.write(_gz_json(items))

    ids = [r[0] for r in items]
    keep = set(ids)

    # ---- episodes of those items, split into shards
    ep_cols = ", ".join(EP_COLS)
    eps = [list(r) for r in s.execute(
        "SELECT %s FROM episodes WHERE item_id IN (SELECT id FROM items WHERE canonical=1 "
        "AND COALESCE(hidden,0)=0) ORDER BY item_id, season, ord, num" % ep_cols)]
    log("episodes:", len(eps))
    shards = []
    for n, start in enumerate(range(0, max(1, len(eps)), EPS_PER_SHARD)):
        chunk = eps[start:start + EPS_PER_SHARD]
        name = "eps_%02d.json.gz" % n
        raw = _gz_json(chunk)
        with open(os.path.join(out, name), "wb") as f:
            f.write(raw)
        shard_ids = sorted({e[1] for e in chunk})
        shards.append({"file": name, "items": shard_ids, "n": len(chunk),
                       "raw": len(json.dumps(chunk, ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
                       "gz": len(raw)})
    # remove stale shard files from a previous, larger run
    keep_files = {"items.json.gz", "streams.json.gz", "cats.json.gz", "meta.json", "index.json",
                  "ddr_embed.json.gz"}
    keep_files.update(sh["file"] for sh in shards)
    for fn in os.listdir(out):
        if fn.startswith("eps_") and fn.endswith(".json.gz") and fn not in keep_files:
            try:
                os.remove(os.path.join(out, fn))
            except OSError:
                pass

    # ---- streams
    st = [list(r) for r in s.execute(
        "SELECT key,url,referer,kind,quality,created,qualities FROM streams")]
    with open(os.path.join(out, "streams.json.gz"), "wb") as f:
        f.write(_gz_json(st))
    log("streams:", len(st))

    # ---- cats (only visible items)
    cats = [list(r) for r in s.execute(
        "SELECT c.item_id, c.cat FROM cats c JOIN items i ON i.id=c.item_id "
        "WHERE i.canonical=1 AND COALESCE(i.hidden,0)=0")]
    with open(os.path.join(out, "cats.json.gz"), "wb") as f:
        f.write(_gz_json(cats))
    log("cats:", len(cats))

    # ---- ddr embed map: vid -> player embed URL (loaded lazily by the cloud API)
    try:
        has_tbl = s.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ddr_embed'").fetchone()
        emb = {}
        if has_tbl:
            for r in s.execute("SELECT vid, embed FROM ddr_embed WHERE embed<>''"):
                emb[r[0]] = r[1]
        with open(os.path.join(out, "ddr_embed.json.gz"), "wb") as f:
            f.write(_gz_json(emb))
        log("ddr_embed:", len(emb))
    except Exception as e:  # noqa: BLE001
        log("ddr_embed skip:", str(e)[:80])

    # ---- meta: breaker state, provider bases, status
    meta = {}
    for r in s.execute("SELECT k, v FROM meta WHERE k LIKE 'health:%' OR k LIKE 'base:%' "
                       "OR k IN ('status_json')"):
        meta[r["k"]] = r["v"]
    with open(os.path.join(out, "meta.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(meta, f, ensure_ascii=False)
    log("meta keys:", len(meta))

    index = {"shards": shards, "total": len(eps), "built": time.time()}
    with open(os.path.join(out, "index.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(index, f, ensure_ascii=False, separators=(",", ":"))
    s.close()
    log("index: %d shard(s), total eps %d" % (len(shards), len(eps)))
    return index


def publish_shards(out=OUT, log=print):
    """Upload build/split/* to the public gensh-data repo using GitHub Actions.

    Inside Actions (GITHUB_REPOSITORY set) the default GITHUB_TOKEN can push
    another repo in the same account by shelling out to `gh api`; that token
    is not exposed in secrets and works with no PAT setup.  Returns the number
    of bytes uploaded or raises on the first hard failure."""
    import base64
    import subprocess

    repo = DATA_REPO
    names = [f for f in sorted(os.listdir(out)) if f.endswith(".gz") or f.endswith(".json")]
    names = [n for n in names if n != "index.json"] + ["index.json"]
    changed = 0
    for name in names:
        p = os.path.join(out, name)
        if not os.path.isfile(p):
            continue
        raw = open(p, "rb").read()
        # current sha on the remote (empty when the file is new)
        try:
            r = subprocess.run(
                ["gh", "api", "repos/%s/contents/%s" % (repo, name),
                 "--jq", ".sha // empty"], capture_output=True, text=True, timeout=60)
            sha = (r.stdout or "").strip()
        except Exception:
            sha = ""
        if sha:
            import hashlib
            blob = hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest()
            if blob == sha:
                log("  unch:", name)
                continue
        payload = {"message": "catalogue: %s %s" % (name, time.strftime("%Y-%m-%d %H:%M")),
                   "content": base64.b64encode(raw).decode("ascii")}
        if sha:
            payload["sha"] = sha
        r = subprocess.run(
            ["gh", "api", "-X", "PUT", "repos/%s/contents/%s" % (repo, name),
             "--input", "-"], input=json.dumps(payload),
            capture_output=True, text=True, timeout=180)
        if r.returncode != 0:
            raise RuntimeError("gh api put %s failed: %s" % (name, (r.stderr or "")[:200]))
        changed += 1
        log("  put:", name, "%.1fKB" % (len(raw) / 1024.0))
    log("pushed %d file(s)" % changed)
    return changed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=SRC)
    ap.add_argument("--out", default=OUT)
    ap.add_argument("--push", action="store_true")
    a = ap.parse_args()
    index = build(a.src, a.out)
    if a.push:
        # never replace the live catalogue with a near-empty export
        if int(index.get("total") or 0) < 1000:
            raise SystemExit("refusing to push an empty/near-empty catalogue (%d eps)" % index.get("total", 0))
        publish_shards(a.out)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    main()
