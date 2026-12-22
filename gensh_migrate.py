# -*- coding: utf-8 -*-
"""One-off catalog migration: clean stubs, unify series families, dedupe, rebuild."""
import os
import shutil
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gensh import catalog, db, util  # noqa: E402


def backup():
    src = sqlite3.connect(db.DB_PATH)
    tmp = db.DB_PATH + ".bak.new"
    if os.path.exists(tmp):
        os.remove(tmp)
    dst = sqlite3.connect(tmp)
    src.backup(dst)
    dst.close()
    src.close()
    os.replace(tmp, db.DB_PATH + ".bak")
    print("backup ok")


def cascade_delete(c, ids):
    ids = list(ids)
    for cid in ids:
        ep_ids = [r["id"] for r in c.execute("SELECT id FROM episodes WHERE item_id=?", (cid,))]
        for eid in ep_ids:
            c.execute("DELETE FROM streams WHERE key=? OR key LIKE ?", (eid, eid + "|%"))
        if ep_ids:
            c.executemany("DELETE FROM progress WHERE ep_id=?", [(e,) for e in ep_ids])
        c.execute("DELETE FROM episodes WHERE item_id=?", (cid,))
        c.execute("DELETE FROM cats WHERE item_id=?", (cid,))
        c.execute("DELETE FROM items WHERE id=?", (cid,))
    return len(ids)


def main():
    backup()
    db.init()
    c = db.conn()

    # 1) ddr standalone episode stubs leaked into movie listings
    rows = c.execute("SELECT id, title FROM items WHERE kind='movie' AND source='ddr'").fetchall()
    stubs = [r["id"] for r in rows if util.is_series_stub(r["title"])]
    print("ddr episode-stub movies removed:", cascade_delete(c, stubs))
    c.commit()

    # 2) recompute base_title / season / family / ep_hint
    rows = c.execute("SELECT id, source, kind, title, base_title, season, ep_count, ep_hint FROM items").fetchall()
    updates = []
    fams = set()
    for r in rows:
        kind = r["kind"]
        title = r["title"]
        base = util.base_title(title)
        if kind == "series":
            fam = util.family_key(r["source"], title, kind)
            ns = util.season_of(title)
            if not ns and (r["season"] or 0) > 0 and "الموسم" not in (title or ""):
                ns = r["season"]
            ep_hint = max(int(r["ep_hint"] or 0), int(r["ep_count"] or 0))
            fams.add(fam)
        else:
            fam, ns, ep_hint = "", 0, 0
        updates.append((base, fam, ns, ep_hint, r["id"]))
    c.executemany("UPDATE items SET base_title=?, family=?, season=?, ep_hint=? WHERE id=?", updates)
    c.commit()
    print("series families:", len(fams))

    # 3) remember which series families were previously warmed (had episodes)
    warmed = [r["id"] for r in c.execute(
        "SELECT DISTINCT item_id id FROM episodes").fetchall()]
    warm_canons = set()
    for wid in warmed:
        it = db.canonical_of(wid)
        if it and it["kind"] == "series":
            warm_canons.add(it["id"])
    print("previously warmed series canonicals:", len(warm_canons))

    # 4) reconcile every family (merge seasons under one canonical, drop duplicates)
    db.reconcile_families(sorted(fams))

    # 5) rebuild folders for series that were warmed with the old parsers
    for cid in list(warm_canons):
        it = db.get_item(cid)
        if not it:
            continue
        for eid in [r["id"] for r in c.execute("SELECT id FROM episodes WHERE item_id=?", (cid,))]:
            c.execute("DELETE FROM streams WHERE key=? OR key LIKE ?", (eid, eid + "|%"))
            c.execute("DELETE FROM progress WHERE ep_id=?", (eid,))
        c.execute("DELETE FROM episodes WHERE item_id=?", (cid,))
        c.execute("DELETE FROM meta WHERE k IN (?,?,?,?,?)",
                  ("detail:" + cid, "page_sync:" + cid, "detail_empty:" + cid, "detail_fail:" + cid, "detail_err:" + cid))
        for m in db.family(it.get("family") or ""):
            c.execute("DELETE FROM meta WHERE k IN (?,?,?,?,?,?)",
                      ("detail:" + m["id"], "page_sync:" + m["id"], "detail_empty:" + m["id"],
                       "detail_fail:" + m["id"], "detail_err:" + m["id"], "detail:" + m["id"]))
    c.commit()

    # 6) dedupe episodes by (item, season, num): keep first inserted
    dups = [r["id"] for r in c.execute(
        "SELECT id FROM episodes WHERE rowid NOT IN (SELECT MIN(rowid) FROM episodes GROUP BY item_id, season, num)").fetchall()]
    for eid in dups:
        c.execute("DELETE FROM streams WHERE key=? OR key LIKE ?", (eid, eid + "|%"))
        c.execute("DELETE FROM progress WHERE ep_id=?", (eid,))
        c.execute("DELETE FROM episodes WHERE id=?", (eid,))
    print("duplicate episodes removed:", len(dups))

    # 7) orphans + counts
    c.execute("DELETE FROM episodes WHERE item_id NOT IN (SELECT id FROM items)")
    c.execute("DELETE FROM cats WHERE item_id NOT IN (SELECT id FROM items)")
    c.execute("DELETE FROM progress WHERE ep_id NOT IN (SELECT id FROM episodes)")
    c.execute("DELETE FROM streams WHERE key NOT IN (SELECT id FROM episodes) AND substr(key,1,instr(key||'|','|')-1) NOT IN (SELECT id FROM episodes)")
    c.execute("""UPDATE items SET ep_count=MAX(ep_count,(SELECT COUNT(*) FROM episodes WHERE item_id=items.id))
                 WHERE canonical=1 AND kind='series'""")
    c.execute("UPDATE items SET ep_count=0 WHERE kind='movie' AND ep_count<>0")
    c.commit()

    print("warmed series to rebuild:", len(warm_canons))
    t0 = time.time()
    done = [0]

    def rebuild(cid):
        try:
            it, eps = catalog.ensure_detail(cid, force=True)
            done[0] += 1
            if done[0] % 20 == 0:
                print("  rebuilt %d/%d (%.0fs) eps=%d" % (done[0], len(warm_canons), time.time() - t0, len(eps)), flush=True)
        except Exception as e:  # noqa: BLE001
            print("  rebuild ERR", cid, str(e)[:80], flush=True)

    with ThreadPoolExecutor(max_workers=4) as ex:
        list(ex.map(rebuild, list(warm_canons)))
    print("rebuild done in %.1fs" % (time.time() - t0))

    # 8) final counts
    c.execute("ANALYZE")
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    c.commit()
    q = lambda s: c.execute(s).fetchone()[0]  # noqa: E731
    print("--- final ---")
    print("items:", q("SELECT COUNT(*) FROM items"), "canonical:", q("SELECT COUNT(*) FROM items WHERE canonical=1"),
          "hidden season pages:", q("SELECT COUNT(*) FROM items WHERE canonical=0"))
    print("movies:", q("SELECT COUNT(*) FROM items WHERE canonical=1 AND kind='movie'"),
          "series:", q("SELECT COUNT(*) FROM items WHERE canonical=1 AND kind='series'"))
    print("episodes:", q("SELECT COUNT(*) FROM episodes"), "orphans:",
          q("SELECT COUNT(*) FROM episodes WHERE item_id NOT IN (SELECT id FROM items)"))
    print("movies with eps:", q("SELECT COUNT(*) FROM items i WHERE canonical=1 AND kind='movie' AND EXISTS(SELECT 1 FROM episodes e WHERE e.item_id=i.id)"),
          "/", q("SELECT COUNT(*) FROM items WHERE canonical=1 AND kind='movie'"))
    print("series with 0 eps:", q("SELECT COUNT(*) FROM items i WHERE canonical=1 AND kind='series' AND NOT EXISTS(SELECT 1 FROM episodes e WHERE e.item_id=i.id)"))
    print("dup (item,season,num):", q("SELECT COUNT(*) FROM (SELECT 1 FROM episodes GROUP BY item_id, season, num HAVING COUNT(*)>1)"))
    print("series families >1 members:", q("SELECT COUNT(*) FROM (SELECT family FROM items WHERE kind='series' AND family<>'' GROUP BY family HAVING COUNT(*)>1)"))


if __name__ == "__main__":
    main()
