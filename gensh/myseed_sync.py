"""MySeed ingest layer: WP REST post index, movies, selary season pages.

Everything the catalog needs is stored up-front so detail/play never waits on
a MySeed page fetch:

  1. ``myseed_posts``   — slug_key -> (post id, ts, year, genres, quality) for
                          every WordPress post (REST, 100/page, resumable).
  2. ``myseed_movies``  — movie posts + featured-media poster.
  3. ``myseed_selary``  — one record per ``/selary/`` season page parsed from
                          the selary sitemap; deduplicated by WordPress term id
                          AND by (family, season) so a bare show URL never
                          duplicates season 1 (or any season) and every series
                          family owns only its own episodes/seasons.

Backfill is resumable and split in small batches so the indexer thread can
interleave it with fresh-release polling without ever blocking playback.
"""
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

from . import db, net, util
from .sources import myseed

BASE = myseed.BASE
REFERER = myseed.REFERER
FIELDS = "id,date,date_gmt,link,title,categories,genre,release-year,quality,featured_media,excerpt"
MEDIA_FIELDS = "id,source_url,media_details"
POSTS_PER_PAGE = 100
MEDIA_BATCH = 40
SITEMAP_FILE = os.path.join(db.DATA, "myseed_selary_sitemap.json")
SELARY_WORKERS = 48
SELARY_BATCH = 144

_tables_ready = False
_tlock = threading.Lock()
_posts_cache = {"ver": None, "map": None}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS myseed_posts (
    slug   TEXT PRIMARY KEY,
    pid    INTEGER,
    ts     REAL,
    year   TEXT,
    genres TEXT,
    q      TEXT
);
CREATE TABLE IF NOT EXISTS myseed_movies (
    pid    INTEGER PRIMARY KEY,
    fm     INTEGER,
    ts     REAL,
    poster TEXT DEFAULT '',
    rec    TEXT
);
CREATE TABLE IF NOT EXISTS myseed_selary (
    term     TEXT PRIMARY KEY,
    fs       TEXT,
    family   TEXT,
    season   INTEGER,
    url      TEXT,
    n        INTEGER,
    explicit INTEGER,
    rec      TEXT,
    best     INTEGER DEFAULT 0,
    up       INTEGER DEFAULT 0,
    ts       REAL
);
CREATE INDEX IF NOT EXISTS idx_myseed_selary_fs ON myseed_selary(fs);
CREATE TABLE IF NOT EXISTS myseed_selary_done (
    slug TEXT PRIMARY KEY,
    ok   INTEGER,
    ts   REAL
);
"""


def _ensure_tables():
    global _tables_ready
    if _tables_ready:
        return
    with _tlock:
        if _tables_ready:
            return
        with db._lock:
            c = db.conn()
            c.executescript(_SCHEMA)
            c.commit()
        _tables_ready = True


def _say(log, msg):
    if log:
        try:
            log(msg)
        except Exception:
            pass


def _meta_json(key, default):
    try:
        v = db.meta_get(key)
        return json.loads(v) if v else default
    except Exception:
        return default


# ---------------------------------------------------------------- REST layer
def _rest_url(params):
    q = {"per_page": str(POSTS_PER_PAGE)}
    q.update({k: v for k, v in (params or {}).items() if v is not None})
    q.setdefault("_fields", FIELDS)
    return BASE + "wp-json/wp/v2/posts?" + urlencode(q)


def _rest_page(params, tax, timeout=(10, 40), retries=2):
    """One REST page -> (recs, total_pages, total_posts)."""
    url = _rest_url(params)
    r = net.get(url, referer=REFERER, timeout=timeout, retries=retries)
    if r.status_code == 400:
        try:
            if (r.json() or {}).get("code") == "rest_post_invalid_page_number":
                return [], 0, 0
        except Exception:
            pass
    if r.status_code >= 400:
        raise RuntimeError("myseed rest %s: HTTP %s" % (params.get("page"), r.status_code))
    try:
        arr = r.json()
    except Exception:
        arr = []
    if not isinstance(arr, list):
        arr = []
    tp = util.to_int(r.headers.get("X-WP-TotalPages"), 0)
    tt = util.to_int(r.headers.get("X-WP-Total"), 0)
    recs = []
    for p in arr:
        p["_tax"] = tax
        try:
            recs.append(myseed.taxonomy_records(p))
        except Exception:
            continue
    return recs, tp, tt


def rest_posts(params, tax, timeout=(10, 40), retries=2):
    """REST posts -> compact catalog records (live search, fresh poll)."""
    recs, _tp, _tt = _rest_page(params, tax, timeout=timeout, retries=retries)
    return recs


def fetch_posters(media_ids, workers=6):
    """{media_id: poster_url} through the media endpoint in batches."""
    ids = sorted({int(x) for x in (media_ids or []) if x})
    out = {}
    if not ids:
        return out
    chunks = [ids[i:i + MEDIA_BATCH] for i in range(0, len(ids), MEDIA_BATCH)]

    def one(chunk):
        q = urlencode({
            "include": ",".join(str(x) for x in chunk),
            "per_page": str(len(chunk)),
            "_fields": MEDIA_FIELDS,
        })
        u = BASE + "wp-json/wp/v2/media?" + q
        try:
            r = net.get(u, referer=REFERER, timeout=(8, 25), retries=2)
            if r.status_code != 200:
                return []
            arr = r.json() or []
            return arr if isinstance(arr, list) else []
        except Exception:
            return []

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(chunks)))) as ex:
        for arr in ex.map(one, chunks):
            for m in arr:
                try:
                    out[int(m["id"])] = myseed.pick_poster(m)
                except Exception:
                    continue
    return out


# ---------------------------------------------------------------- post index
def load_posts_index(force=False):
    """slug_key -> (pid, ts, year, genres, quality) for every known post."""
    _ensure_tables()
    ver = db.meta_get("myseed_posts_ver", "0") or "0"
    if not force and _posts_cache["ver"] == ver and _posts_cache["map"] is not None:
        return _posts_cache["map"]
    m = {}
    with db._lock:
        rows = db.conn().execute(
            "SELECT slug, pid, ts, year, genres, q FROM myseed_posts").fetchall()
    for r in rows:
        m[r["slug"]] = (int(r["pid"]), float(r["ts"] or 0), r["year"] or "",
                        r["genres"] or "", r["q"] or "")
    _posts_cache["ver"] = ver
    _posts_cache["map"] = m
    return m


def _bump_posts_ver():
    db.meta_set("myseed_posts_ver", "%.3f" % time.time())


def _save_post_batch(recs):
    """Persist REST recs into myseed_posts + myseed_movies (one transaction).

    Returns the list of movie post pids touched in this batch.
    """
    if not recs:
        return []
    _ensure_tables()
    now = time.time()
    post_rows, movie_rows, movie_pids = [], [], []
    movie_cats = myseed.MOVIE_CAT_IDS
    excluded = myseed.EXCLUDED_CAT_IDS
    for r in recs:
        slug = r.get("slug") or ""
        if not slug:
            continue
        cats = [int(x) for x in (r.get("cats") or [])]
        post_rows.append((slug, int(r["id"]), float(r.get("ts") or 0), r.get("year") or "",
                          ", ".join(r.get("genres") or []), r.get("q") or ""))
        if (movie_cats & set(cats) and not (excluded & set(cats))
                and not db._EP_TITLE_RE.search(r.get("title") or "")):
            movie_rows.append((int(r["id"]), int(r.get("fm") or 0), float(r.get("ts") or 0),
                               json.dumps(r, ensure_ascii=False)))
            movie_pids.append(int(r["id"]))
    with db._lock:
        c = db.conn()
        if post_rows:
            c.executemany(
                """INSERT INTO myseed_posts (slug,pid,ts,year,genres,q) VALUES (?,?,?,?,?,?)
                   ON CONFLICT(slug) DO UPDATE SET pid=excluded.pid, ts=excluded.ts,
                     year=CASE WHEN excluded.year<>'' THEN excluded.year ELSE myseed_posts.year END,
                     genres=CASE WHEN excluded.genres<>'' THEN excluded.genres ELSE myseed_posts.genres END,
                     q=CASE WHEN excluded.q<>'' THEN excluded.q ELSE myseed_posts.q END""",
                post_rows)
        if movie_rows:
            c.executemany(
                """INSERT INTO myseed_movies (pid,fm,ts,rec) VALUES (?,?,?,?)
                   ON CONFLICT(pid) DO UPDATE SET fm=excluded.fm, rec=excluded.rec""",
                movie_rows)
        c.commit()
    return movie_pids


def sync_posts(tax, workers=6, log=None, chunk_pages=48, budget=None):
    """Full REST enumeration (resumable) -> post index + movie staging."""
    _ensure_tables()
    t0 = time.time()
    # learn total pages from page 1
    recs0, tp, tt = _rest_page({"orderby": "id", "order": "asc", "page": 1}, tax)
    done = set(_meta_json("myseed_posts_done", []))
    total_pages = tp or (tt // POSTS_PER_PAGE + 1)
    db.meta_set("myseed_posts_total", total_pages)
    todo = [p for p in range(1, total_pages + 1) if p not in done]
    if 1 not in done:
        # page 1 is already in hand
        pass
    _say(log, "myseed posts: total=%d pages=%d todo=%d done=%d" % (tt, total_pages, len(todo), len(done)))
    if not todo:
        return {"pages": 0, "total_pages": total_pages, "done": True}

    save_lock = threading.Lock()

    def commit_pages(pairs):
        # pairs: [(page, recs)] -> persist in one tx, mark done
        all_recs = []
        for _pg, rr in pairs:
            all_recs.extend(rr or [])
        pids = _save_post_batch(all_recs)
        done.update(pg for pg, _rr in pairs)
        with db._lock:
            c = db.conn()
            c.execute("INSERT OR REPLACE INTO meta (k,v) VALUES (?,?)",
                      ("myseed_posts_done", json.dumps(sorted(done))))
            c.commit()
        return pids

    def fetch_page(pg):
        try:
            rr, _tp, _tt = _rest_page({"orderby": "id", "order": "asc", "page": pg}, tax,
                                      timeout=(10, 45), retries=3)
            return pg, rr, True
        except Exception:
            return pg, [], False

    # page 1 from the probe request above
    first = [(1, recs0)] if 1 in todo else []
    pending = [p for p in todo if p != 1]
    if first:
        commit_pages(first)
    fetched = 1 if first else 0
    failed_pages = []
    idx = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        while idx < len(pending):
            if budget and time.time() - t0 > budget:
                break
            piece = pending[idx:idx + chunk_pages]
            idx += chunk_pages
            results = list(ex.map(fetch_page, piece))
            good = [(pg, rr) for pg, rr, ok in results if ok]
            bad = [pg for pg, _rr, ok in results if not ok]
            failed_pages += bad
            # retry failures once serially
            for pg in bad:
                r2 = fetch_page(pg)
                if r2[2]:
                    good.append((pg, r2[1]))
            good.sort(key=lambda x: x[0])
            if good:
                commit_pages(good)
                fetched += len(good)
                _say(log, "myseed posts: %d/%d pages (+%d)" % (len(done), total_pages, len(good)))
            if failed_pages:
                # keep retry list for the next call
                remaining = [p for p in pending[idx:] if p not in done]
                if remaining:
                    db.meta_set("myseed_posts_failed", json.dumps(remaining[:200]))
    complete = len(done) >= total_pages
    _bump_posts_ver()
    _say(log, "myseed posts: done %d/%d in %.1fs" % (len(done), total_pages, time.time() - t0))
    return {"pages": fetched, "total_pages": total_pages, "done": complete}


# ------------------------------------------------------------------- movies
def upsert_movie_items(pairs, touch=False, mark_new=False):
    """[(item, ep)] -> items + one-episode rows. Fresh polls only stamp `added`
    on genuinely new rows, so the notification bell never re-fires old movies."""
    pairs = [(it, ep) for it, ep in (pairs or []) if it]
    if not pairs:
        return 0
    items = [it for it, _ep in pairs]
    if touch and mark_new:
        have = set()
        ids = [it["id"] for it in items]
        with db._lock:
            c = db.conn()
            for i in range(0, len(ids), 400):
                ch = ids[i:i + 400]
                q = "SELECT id FROM items WHERE id IN (%s)" % ",".join("?" * len(ch))
                for r in c.execute(q, ch).fetchall():
                    have.add(r["id"])
        new = [it for it in items if it["id"] not in have]
        old = [it for it in items if it["id"] in have]
        if new:
            db.upsert_items(new, touch=True, mark_new=True)
        if old:
            db.upsert_items(old, touch=True, mark_new=False)
    else:
        db.upsert_items(items, touch=touch, mark_new=mark_new)
    db.upsert_episodes_bulk([(it["id"], "myseed", [ep]) for it, ep in pairs if ep])
    return len(items)


def sync_movies(touch=False, mark_new=False, pids=None, log=None, workers=6):
    """Fetch missing posters and upsert movie items (backfill or fresh subset)."""
    _ensure_tables()
    with db._lock:
        c = db.conn()
        if pids is not None:
            pids = [int(x) for x in pids]
            rows = []
            for i in range(0, len(pids), 300):
                ch = pids[i:i + 300]
                q = "SELECT pid,fm,ts,poster,rec FROM myseed_movies WHERE pid IN (%s)" % ",".join("?" * len(ch))
                rows += c.execute(q, ch).fetchall()
            rows = [dict(r) for r in rows]
        else:
            rows = [dict(r) for r in c.execute("SELECT pid,fm,ts,poster,rec FROM myseed_movies").fetchall()]
    if not rows:
        return 0
    # posters for movies that still lack one
    need = {int(r["fm"]) for r in rows if not r.get("poster") and int(r.get("fm") or 0)}
    if need:
        posters = fetch_posters(sorted(need), workers=workers)
        upd = [(posters.get(int(r["fm"]), ""), int(r["pid"])) for r in rows
               if not r.get("poster") and int(r.get("fm") or 0)]
        upd = [(p, pid) for p, pid in upd if p]
        if upd:
            with db._lock:
                c = db.conn()
                c.executemany("UPDATE myseed_movies SET poster=? WHERE pid=?", upd)
                c.commit()
        by_fm = posters
        for r in rows:
            if not r.get("poster"):
                r["poster"] = by_fm.get(int(r.get("fm") or 0), "")
    pairs = []
    total = 0
    for r in rows:
        try:
            rec = json.loads(r["rec"])
        except Exception:
            continue
        it, ep = myseed.parse_movie_post(rec, r.get("poster") or "", None)
        if not it:
            continue
        pairs.append((it, ep))
        if len(pairs) >= 400:
            total += upsert_movie_items(pairs, touch=touch, mark_new=mark_new)
            pairs = []
    if pairs:
        total += upsert_movie_items(pairs, touch=touch, mark_new=mark_new)
    if touch and mark_new:
        _bump_posts_ver()
    _say(log, "myseed movies: upserted %d / %d" % (total, len(rows)))
    return total


# ------------------------------------------------------------------- series
def _norm_record_eps(rec, season):
    """Final episode rows for one season page: proper season, clean titles."""
    out = []
    poster = rec.get("poster") or ""
    for e in rec.get("eps") or []:
        out.append({
            "id": e["id"],
            "source": "myseed",
            "season": season,
            "num": int(e.get("num") or 0),
            "title": e.get("title") or "",
            "poster": poster,
            "url": e.get("url") or "",
            "duration": "",
        })
    return out


def _existing_ids(ids):
    have = set()
    if not ids:
        return have
    with db._lock:
        c = db.conn()
        for i in range(0, len(ids), 400):
            ch = ids[i:i + 400]
            q = "SELECT id FROM items WHERE id IN (%s)" % ",".join("?" * len(ch))
            for r in c.execute(q, ch).fetchall():
                have.add(r["id"])
    return have


def upsert_series_records(records, touch=False, mark_new=False):
    """Season-page records -> series items (family-grouped) + episodes."""
    records = [r for r in (records or []) if r and r.get("hero") and r.get("eps")]
    if not records:
        return 0
    items, keep = [], []
    for r in records:
        title = r.get("title") or r.get("h1") or ""
        fam = util.family_key("myseed", title, "series")
        if not fam:
            continue
        season = int(r.get("season") or 1)
        n = int(r.get("n") or len(r["eps"]))
        item = {
            "id": "myseed:series:" + str(r["term"]),
            "source": "myseed",
            "kind": "series",
            "title": title,
            "base_title": util.base_title(title),
            "season": season,
            "poster": r.get("poster") or "",
            "backdrop": r.get("backdrop") or r.get("poster") or "",
            "year": r.get("year") or "",
            "rating": float(r.get("rating") or 0),
            "quality": r.get("quality") or "",
            "ep_count": 0,
            "ep_hint": n,
            "genres": r.get("genres") or "",
            "plot": r.get("plot") or "",
            "url": r.get("url") or "",
            "seen": float(r.get("seen") or 0),
            "family": fam,
            "cats": [r["hero"]],
        }
        items.append(item)
        keep.append((item, r))
    if not items:
        return 0
    if touch and mark_new:
        have = _existing_ids([it["id"] for it in items])
        new = [it for it, _r in keep if it["id"] not in have]
        old = [it for it, _r in keep if it["id"] in have]
        if new:
            db.upsert_items(new, touch=True, mark_new=True)
        if old:
            db.upsert_items(old, touch=True, mark_new=False)
    else:
        db.upsert_items([it for it, _r in keep], touch=touch, mark_new=mark_new)

    pairs = []
    for it, r in keep:
        # episodes always land on the family's canonical item: a duplicate
        # season page may have been folded away by the reconcile above
        canon = db.family_canon(it.get("family") or "") or it["id"]
        season = int(r.get("season") or 1)
        eps = _norm_record_eps(r, season)
        if eps:
            pairs.append((canon, "myseed", eps))
    if pairs:
        db.upsert_episodes_bulk(pairs)
    return len(items)


# -------------------------------------------------------------- selary pages
def _parse_sitemap_xml(text):
    out = []
    for block in re.findall(r"<url>(.*?)</url>", text or "", re.S):
        m = re.search(r"<loc>([^<]+)</loc>", block)
        if not m:
            continue
        loc = m.group(1).strip()
        lm = 0.0
        m2 = re.search(r"<lastmod>([^<]+)</lastmod>", block)
        if m2:
            lm = myseed._parse_gmt(m2.group(1).strip()[:19])
        out.append((loc, lm))
    return out


def sitemap_urls(force=False, max_age=900):
    """[(selary_url, lastmod_ts)] from /selary-sitemap*.xml (cached on disk)."""
    if not force:
        try:
            with open(SITEMAP_FILE, "r", encoding="utf-8") as fh:
                d = json.load(fh)
            if d.get("urls") and time.time() - float(d.get("ts") or 0) < max_age:
                return [(u, float(lm or 0)) for u, lm in d["urls"]]
        except Exception:
            pass
    urls = []
    for n in range(1, 60):
        u = BASE + ("selary-sitemap.xml" if n == 1 else "selary-sitemap%d.xml" % n)
        try:
            r = net.get(u, referer=REFERER, timeout=(10, 35), retries=2)
        except Exception:
            continue
        if r.status_code != 200:
            if n > 1:
                break
            continue
        part = _parse_sitemap_xml(r.text)
        if not part:
            break
        urls += part
    # dedupe by slug key (keep the newest lastmod)
    seen = {}
    for u, lm in urls:
        k = myseed._slug_key(u)
        if k not in seen or lm > seen[k][1]:
            seen[k] = (u, lm)
    urls = list(seen.values())
    try:
        tmp = SITEMAP_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"ts": time.time(), "urls": [[u, lm] for u, lm in urls]}, fh, ensure_ascii=False)
        os.replace(tmp, SITEMAP_FILE)
    except Exception:
        pass
    return urls


def _es_fetch(url, slugmap, posts, tax_years=None):
    """Fetch + parse one selary page (thread worker)."""
    try:
        r = net.get(url, referer=REFERER, timeout=(10, 30), retries=2)
        if r.status_code != 200:
            return url, None, False
        rec = myseed.parse_series_page(r.text, url, slugmap, posts)
        return url, rec, True
    except Exception:
        return url, None, False


def _store_selary_record(c, rec):
    """Insert/replace one parsed season page; returns its (family, season) key."""
    title = rec.get("title") or rec.get("h1") or ""
    fam = util.family_key("myseed", title, "series")
    if not fam:
        return ""
    season = int(rec.get("season") or 1)
    fs = "%s|%d" % (fam, season)
    n = len(rec.get("eps") or [])
    c.execute(
        """INSERT INTO myseed_selary (term,fs,family,season,url,n,explicit,rec,best,up,ts)
           VALUES (?,?,?,?,?,?,?,?,0,0,?)
           ON CONFLICT(term) DO UPDATE SET
             fs=excluded.fs, family=excluded.family, season=excluded.season,
             url=excluded.url, n=excluded.n, explicit=excluded.explicit,
             rec=excluded.rec, ts=excluded.ts""",
        (str(rec["term"]), fs, fam, season, rec.get("url") or "", n,
         1 if rec.get("explicit") else 0, json.dumps(rec, ensure_ascii=False), time.time()))
    return fs


def _flush_fs(changed_fs, touch=False, mark_new=False):
    """Pick the best page per (family, season) and push it to the catalog."""
    if not changed_fs:
        return 0
    winners = []
    with db._lock:
        c = db.conn()
        for fs in changed_fs:
            rows = c.execute(
                "SELECT term,n,explicit,best,up,url,rec FROM myseed_selary WHERE fs=? "
                "ORDER BY n DESC, explicit DESC, LENGTH(url) ASC", (fs,)).fetchall()
            if not rows:
                continue
            w = rows[0]
            if int(w["best"] or 0) == 1 and int(w["up"] or 0) == 1:
                continue
            c.execute("UPDATE myseed_selary SET best=0 WHERE fs=?", (fs,))
            c.execute("UPDATE myseed_selary SET best=1 WHERE term=?", (w["term"],))
            try:
                winners.append((w["term"], json.loads(w["rec"])))
            except Exception:
                continue
        c.commit()
    if not winners:
        return 0
    n = upsert_series_records([r for _t, r in winners], touch=touch, mark_new=mark_new)
    with db._lock:
        c = db.conn()
        c.executemany("UPDATE myseed_selary SET up=1 WHERE term=?", [(t,) for t, _r in winners])
        c.commit()
    return n


def sync_selary(tax, posts=None, urls=None, workers=SELARY_WORKERS, batch=SELARY_BATCH,
                budget=None, log=None, force=False, touch=False, mark_new=False):
    """Fetch selary season pages in batches, dedupe, and upsert winners."""
    _ensure_tables()
    t0 = time.time()
    slugmap = myseed.slug_map(tax)
    if posts is None:
        posts = load_posts_index()
    if urls is None:
        urls = [u for u, _lm in sitemap_urls()]
    with db._lock:
        c = db.conn()
        done_rows = c.execute("SELECT slug, ok, ts FROM myseed_selary_done").fetchall()
    done_ok = set()
    recent_fail = set()
    now = time.time()
    for r in done_rows:
        if int(r["ok"] or 0) == 1:
            done_ok.add(r["slug"])
        elif now - float(r["ts"] or 0) < 6 * 3600:
            recent_fail.add(r["slug"])
    todo = []
    seen = set()
    for u in urls:
        k = myseed._slug_key(u)
        if not k or k in seen:
            continue
        seen.add(k)
        if not force and (k in done_ok or k in recent_fail):
            continue
        todo.append(u)
    _say(log, "myseed selary: urls=%d todo=%d done=%d" % (len(urls), len(todo), len(done_ok)))
    processed = 0
    good_pages = 0
    idx = 0
    while idx < len(todo):
        if budget and time.time() - t0 > budget:
            break
        piece = todo[idx:idx + batch]
        idx += len(piece)
        results = []
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(piece)))) as ex:
            results = list(ex.map(lambda u: _es_fetch(u, slugmap, posts), piece))
        changed = set()
        done_rows = []
        with db._lock:
            c = db.conn()
            for url, rec, ok in results:
                k = myseed._slug_key(url)
                done_rows.append((k, 1 if (ok and rec and rec.get("hero")) else (1 if ok else 0),
                                  time.time()))
                if rec and rec.get("hero") and rec.get("eps"):
                    fs = _store_selary_record(c, rec)
                    if fs:
                        changed.add(fs)
                    good_pages += 1
                elif ok and rec and rec.get("hero") and not rec.get("eps"):
                    # season page whose episodes could not be matched: still
                    # remember it so a later pass never creates dead cards
                    pass
            c.executemany("INSERT OR REPLACE INTO myseed_selary_done (slug,ok,ts) VALUES (?,?,?)",
                          done_rows)
            c.commit()
        processed += len(piece)
        if changed:
            _flush_fs(changed, touch=touch, mark_new=mark_new)
        if processed % (batch * 5) < batch:
            _say(log, "myseed selary: %d/%d pages, %d season pages kept, %.0fs"
                 % (processed, len(todo), good_pages, time.time() - t0))
    complete = idx >= len(todo)
    if complete and urls is not None and len(urls) == len(seen):
        # only mark the full catalogue pass when the whole sitemap was covered
        try:
            if db.meta_get("myseed_selary_full") in (None, "", "0"):
                db.meta_set("myseed_selary_full", time.time())
        except Exception:
            pass
    _say(log, "myseed selary: %d/%d processed (%d season pages), complete=%s, %.0fs"
         % (processed, len(todo), good_pages, complete, time.time() - t0))
    return {"processed": processed, "todo": len(todo), "good": good_pages, "done": complete}


# ----------------------------------------------------------------- fresh poll
def fresh_sync(tax=None, log=None):
    """Newest REST posts (movies) + recently changed selary pages (series).

    Only rows that did not exist before get `added=now`; existing rows are
    touched (seen=now) without re-triggering new-release alerts.
    """
    _ensure_tables()
    tax = tax or myseed.load_taxonomy()
    # 1) newest WP posts -> post index + movies
    recs, _tp, _tt = _rest_page({"orderby": "date", "order": "desc", "page": 1}, tax,
                                timeout=(8, 25), retries=2)
    pids = _save_post_batch(recs)
    if pids:
        sync_movies(touch=True, mark_new=True, pids=pids, log=None)
    # 2) selary pages with a newer sitemap lastmod (or brand-new URLs)
    full = db.meta_get("myseed_selary_full")
    changed_pages = 0
    if full:
        try:
            try:
                with open(SITEMAP_FILE, "r", encoding="utf-8") as fh:
                    old = json.load(fh)
                known = {myseed._slug_key(u) for u, _lm in old.get("urls") or []}
            except Exception:
                old, known = {}, set()
            if old.get("urls") and time.time() - float(old.get("ts") or 0) < 240:
                sm = [(u, float(lm or 0)) for u, lm in old["urls"]]
            else:
                sm = sitemap_urls(force=True)
            wm = float(db.meta_get("myseed_selary_wm", "0") or 0)
            now = time.time()
            if not wm:
                wm = now
                db.meta_set("myseed_selary_wm", wm)
            fresh = [u for u, lm in sm
                     if (lm and lm > wm - 3600) or (myseed._slug_key(u) not in known)]
            if fresh:
                # widen to whole seasons of the same family later in the sweep
                res = sync_selary(tax, urls=fresh, force=True, touch=True, mark_new=True,
                                  batch=min(36, max(12, len(fresh))), log=None)
                changed_pages = res.get("processed") or 0
            max_lm = max((lm for _u, lm in sm), default=0)
            if max_lm > wm:
                db.meta_set("myseed_selary_wm", max_lm)
        except Exception as e:  # noqa: BLE001
            _say(log, "myseed fresh selary err: %s" % str(e)[:160])
    _bump_posts_ver()
    return {"movies": len(pids), "selary_pages": changed_pages}


# --------------------------------------------------------------- orchestration
def backfill_step(log=None):
    """One resumable backfill slice for the worker's background thread.

    Order: full REST post index -> movie posters/items -> selary season pages.
    Returns True while there is more to do.
    """
    _ensure_tables()
    try:
        tax = myseed.load_taxonomy()
    except Exception as e:  # noqa: BLE001
        _say(log, "myseed tax err: %s" % str(e)[:160])
        return True
    # phase 1: REST post enumeration
    total_pages = util.to_int(db.meta_get("myseed_posts_total", 0), 0)
    done = _meta_json("myseed_posts_done", [])
    if not total_pages or len(done) < total_pages:
        sync_posts(tax, workers=6, log=log, chunk_pages=36, budget=75)
        return True
    if db.meta_get("myseed_movies_done") in (None, "", "0"):
        # make sure posters/items exist for the full movie staging table
        sync_movies(touch=False, mark_new=False, log=log, workers=6)
        db.meta_set("myseed_movies_done", time.time())
        return True
    # phase 2: selary sweep
    if db.meta_get("myseed_selary_full") in (None, "", "0"):
        if not db.meta_get("myseed_selary_wm"):
            db.meta_set("myseed_selary_wm", time.time() - 3600)
        sync_selary(tax, budget=115, log=log)
        return True
    return False


def backfill_all(log=None):
    """CLI: run the whole backfill to completion."""
    while backfill_step(log=log):
        time.sleep(0.2)
    return True


def _cli():
    args = sys.argv[1:]
    cmd = args[0] if args else "all"
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    def log(m):
        print(time.strftime("%H:%M:%S"), m, flush=True)

    db.init()
    if cmd in ("all", "backfill"):
        backfill_all(log=log)
    elif cmd == "posts":
        tax = myseed.load_taxonomy()
        sync_posts(tax, log=log)
    elif cmd == "movies":
        sync_movies(log=log)
        db.meta_set("myseed_movies_done", time.time())
    elif cmd == "selary":
        tax = myseed.load_taxonomy()
        limit = int(args[1]) if len(args) > 1 else 0
        urls = None
        if limit:
            urls = [u for u, _lm in sitemap_urls()][:limit]
        if not db.meta_get("myseed_selary_wm"):
            db.meta_set("myseed_selary_wm", time.time() - 3600)
        sync_selary(tax, urls=urls, log=log)
    elif cmd == "fresh":
        print(json.dumps(fresh_sync(log=log), ensure_ascii=False))
    elif cmd == "selary_full":
        # force a complete re-sweep of every selary page
        db.meta_set("myseed_selary_full", "0")
        db.meta_set("myseed_selary_wm", time.time() - 3600)
        with db._lock:
            db.conn().execute("DELETE FROM myseed_selary_done")
            db.conn().commit()
        sync_selary(myseed.load_taxonomy(), log=log)
        db.meta_set("myseed_selary_full", time.time())
    elif cmd == "reset_selary":
        with db._lock:
            c = db.conn()
            c.execute("DELETE FROM myseed_selary")
            c.execute("DELETE FROM myseed_selary_done")
            c.commit()
        for k in ("myseed_selary_full", "myseed_selary_wm"):
            db.meta_set(k, "0")
    else:
        print("usage: python -m gensh.myseed_sync [all|posts|movies|selary [n]|fresh|selary_full|reset_selary]")


if __name__ == "__main__":
    _cli()
