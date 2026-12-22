"""SQLite store: catalog, episodes, resolved streams, watch progress."""
import json
import os
import re
import sqlite3
import threading
import time

from . import util

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
os.makedirs(DATA, exist_ok=True)
DB_PATH = os.path.join(DATA, "gensh.db")

_lock = threading.RLock()
_local = threading.local()

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS items (
    id          TEXT PRIMARY KEY,
    source      TEXT NOT NULL,
    kind        TEXT NOT NULL,          -- movie | series
    title       TEXT NOT NULL,
    base_title  TEXT,
    season      INTEGER DEFAULT 0,
    poster      TEXT,
    backdrop    TEXT,
    year        TEXT,
    rating      REAL DEFAULT 0,
    quality     TEXT,
    ep_count    INTEGER DEFAULT 0,
    genres      TEXT,
    plot        TEXT,
    url         TEXT NOT NULL,
    extra       TEXT,
    added       REAL DEFAULT 0,
    seen        REAL DEFAULT 0,
    family      TEXT DEFAULT '',
    canonical   INTEGER DEFAULT 1,
    ep_hint     INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_items_kind ON items(kind);
CREATE INDEX IF NOT EXISTS idx_items_source ON items(source);
CREATE INDEX IF NOT EXISTS idx_items_added ON items(added);
CREATE INDEX IF NOT EXISTS idx_items_base ON items(base_title);
CREATE INDEX IF NOT EXISTS idx_items_seen ON items(seen DESC);
CREATE INDEX IF NOT EXISTS idx_items_kind_seen ON items(kind, seen DESC);
CREATE INDEX IF NOT EXISTS idx_items_rating ON items(rating DESC, seen DESC);

CREATE TABLE IF NOT EXISTS cats (
    item_id TEXT NOT NULL,
    cat     TEXT NOT NULL,
    PRIMARY KEY (item_id, cat)
);
CREATE INDEX IF NOT EXISTS idx_cats_cat ON cats(cat);
CREATE INDEX IF NOT EXISTS idx_cats_cat_item ON cats(cat, item_id);
CREATE INDEX IF NOT EXISTS idx_cats_item ON cats(item_id);

CREATE TABLE IF NOT EXISTS episodes (
    id        TEXT PRIMARY KEY,
    item_id   TEXT NOT NULL,
    source    TEXT NOT NULL,
    season    INTEGER DEFAULT 1,
    num       INTEGER DEFAULT 0,
    title     TEXT,
    poster    TEXT,
    url       TEXT,
    duration  TEXT,
    ord       INTEGER DEFAULT 0,
    qualities TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_eps_item ON episodes(item_id);

CREATE TABLE IF NOT EXISTS streams (
    key       TEXT PRIMARY KEY,
    url       TEXT,
    referer   TEXT,
    kind      TEXT,
    quality   TEXT,
    created   REAL,
    qualities TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS progress (
    ep_id    TEXT PRIMARY KEY,
    item_id  TEXT NOT NULL,
    pos      REAL DEFAULT 0,
    dur      REAL DEFAULT 0,
    updated  REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_prog_updated ON progress(updated);

CREATE TABLE IF NOT EXISTS meta (
    k TEXT PRIMARY KEY,
    v TEXT
);

CREATE TABLE IF NOT EXISTS warm_pings (
    item_id TEXT PRIMARY KEY,
    ts      REAL
);
"""


def conn():
    c = getattr(_local, "conn", None)
    if c is None:
        c = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA busy_timeout=30000")
        _local.conn = c
    return c


def _migrate(c):
    icols = {r["name"] for r in c.execute("PRAGMA table_info(items)")}
    for col, ddl in (
        ("family", "ALTER TABLE items ADD COLUMN family TEXT DEFAULT ''"),
        ("canonical", "ALTER TABLE items ADD COLUMN canonical INTEGER DEFAULT 1"),
        ("ep_hint", "ALTER TABLE items ADD COLUMN ep_hint INTEGER DEFAULT 0"),
        ("hidden", "ALTER TABLE items ADD COLUMN hidden INTEGER DEFAULT 0"),
    ):
        if col not in icols:
            c.execute(ddl)
    ecols = {r["name"] for r in c.execute("PRAGMA table_info(episodes)")}
    if "qualities" not in ecols:
        c.execute("ALTER TABLE episodes ADD COLUMN qualities TEXT DEFAULT ''")
    scols = {r["name"] for r in c.execute("PRAGMA table_info(streams)")}
    if "qualities" not in scols:
        c.execute("ALTER TABLE streams ADD COLUMN qualities TEXT DEFAULT ''")
    c.execute("CREATE INDEX IF NOT EXISTS idx_items_family ON items(family)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_items_canon ON items(canonical)")
    try:
        c.execute("CREATE INDEX IF NOT EXISTS idx_items_hidden ON items(hidden)")
    except Exception:
        pass


# Categories that never belong in the movie/series hubs (TV programs, plays).
JUNK_CATS = ("laroza:tv-programs12", "laroza:masrh-5")
# A "movie" whose title is really a single episode of a show/program is not a
# movie: it must never leak into the movies hub as a standalone card.
_EP_TITLE_RE = re.compile(
    r"(?:ال)?حلقة\s*(?:[\d٠-٩]|ال[أا]?ول[ىي]|الثانية|الثالثة|الرابعة|الخامسة|السادسة"
    r"|السابعة|الثامنة|التاسعة|العاشرة|الحادية|الثانية\s*عشر|عشر)")


# TV programs and stage plays are not movies/series — hide them everywhere.
_PROG_TITLE_RE = re.compile(r"^\s*(?:برنامج|مسرحية)\s+")


def _is_junk_item(it):
    t = it.get("title") or ""
    if _PROG_TITLE_RE.search(t):
        return True
    if it.get("kind") == "movie" and _EP_TITLE_RE.search(t):
        return True
    for x in (it.get("cats") or ()):
        if x in JUNK_CATS:
            return True
    return False


def _hide_junk_c(c):
    """Hide TV-program/play rows and episode-stub movies; returns rows hidden."""
    ids = set()
    for r in c.execute("SELECT DISTINCT item_id FROM cats WHERE cat IN (?,?)", JUNK_CATS):
        ids.add(r["item_id"])
    for r in c.execute("SELECT id, kind, title FROM items WHERE COALESCE(hidden,0)=0"):
        t = r["title"] or ""
        if _PROG_TITLE_RE.search(t) or (r["kind"] == "movie" and _EP_TITLE_RE.search(t)):
            ids.add(r["id"])
    changed = 0
    for i in ids:
        changed += c.execute(
            "UPDATE items SET hidden=1 WHERE id=? AND COALESCE(hidden,0)=0", (i,)).rowcount
    return changed


def hide_junk():
    with _lock:
        c = conn()
        n = _hide_junk_c(c)
        if n:
            c.commit()
            _sidx["dirty"] = True
    return n


def init():
    with _lock:
        c = conn()
        c.executescript(SCHEMA)
        _migrate(c)
        try:
            _hide_junk_c(c)
        except Exception:  # noqa: BLE001
            pass
        c.execute("PRAGMA optimize")
        c.commit()


def _row(r):
    return dict(r) if r is not None else None


def _ep_qualities(eps):
    out = []
    for e in eps:
        q = e.get("qualities")
        if isinstance(q, (list, dict)):
            q = json.dumps(q, ensure_ascii=False)
        out.append(q or "")
    return out


# ------------------------------------------------------------ family / seasons
def _mem_weight(m):
    return (int(m["ep_hint"] or m["ep_count"] or 0), float(m["seen"] or 0), str(m["id"]))


def _reconcile_family(c, fam):
    """Make one series family = 1 canonical card (all seasons) + hidden season pages.

    - Each distinct season of the family becomes a page (canonical=0) whose
      episodes are stored under the canonical item id.
    - Duplicate pages for a season that is already covered (same family) are
      removed so nothing shows up twice and no episode nums collide.
    """
    if not fam:
        return
    members = c.execute(
        """SELECT id,title,base_title,season,ep_count,ep_hint,seen,canonical,rating,
                  poster,backdrop,plot,quality
           FROM items WHERE family=? AND kind='series'""", (fam,)).fetchall()
    if not members:
        return
    if len(members) == 1:
        m = members[0]
        ctitle = util.clean_series_title(m["title"]) or m["base_title"] or m["title"]
        actual = c.execute("SELECT COUNT(*) FROM episodes WHERE item_id=?", (m["id"],)).fetchone()[0] or 0
        own_hint = int(m["ep_hint"] or 0)
        if not own_hint and actual == 0:
            own_hint = int(m["ep_count"] or 0)
        new_count = actual if actual > 0 else max(int(m["ep_count"] or 0), own_hint)
        # keep the page's own season (a lone "الموسم الثاني" page stays season 2
        # so a season 1 page arriving later is not mistaken for a duplicate)
        c.execute(
            """UPDATE items SET canonical=1, season=?, title=?, ep_hint=?, ep_count=?
                WHERE id=?""",
            (int(m["season"] or 0) or 1, ctitle, own_hint, new_count, m["id"]))
        return

    assigned = {}
    taken = set()
    dup = []
    for m in sorted(members, key=_mem_weight, reverse=True):
        s = int(m["season"] or 0)
        if s > 0 and s not in taken:
            taken.add(s)
            assigned[m["id"]] = s
    for m in sorted([x for x in members if x["id"] not in assigned], key=_mem_weight, reverse=True):
        if 1 not in taken:
            taken.add(1)
            assigned[m["id"]] = 1
        else:
            dup.append(m["id"])
    if not assigned:
        return

    # canonical = season 1 else the lowest season
    canon = min(assigned, key=lambda i: (assigned[i], i))
    old_canon = next((m["id"] for m in members if m["canonical"]), None)

    if old_canon and old_canon != canon:
        # episodes already merged under the old canonical keep their seasons
        c.execute("UPDATE episodes SET item_id=? WHERE item_id=?", (canon, old_canon))
        c.execute("UPDATE progress SET item_id=? WHERE item_id=?", (canon, old_canon))
        c.execute("INSERT OR IGNORE INTO cats (item_id, cat) SELECT ?, cat FROM cats WHERE item_id=?",
                  (canon, old_canon))
        c.execute("DELETE FROM cats WHERE item_id=?", (old_canon,))

    for mid, s in assigned.items():
        if mid == canon:
            continue
        # categories of a folded season page (e.g. a Ramadan catalogue) belong
        # to the canonical card too, so hub/filter queries still find the show
        c.execute("INSERT OR IGNORE INTO cats (item_id, cat) SELECT ?, cat FROM cats WHERE item_id=?",
                  (canon, mid))
        c.execute("UPDATE episodes SET item_id=?, season=? WHERE item_id=?", (canon, s, mid))
        c.execute("UPDATE progress SET item_id=? WHERE item_id=?", (canon, mid))
        c.execute("DELETE FROM cats WHERE item_id=?", (mid,))
        c.execute("UPDATE items SET canonical=0, season=? WHERE id=?", (s, mid))

    # duplicate season pages: fold any episode the canonical season does not
    # have yet, then drop the duplicate page itself
    dup_season = {m["id"]: (int(m["season"] or 0) or 1) for m in members}
    for did in dup:
        ds = dup_season.get(did, 1)
        c.execute("INSERT OR IGNORE INTO cats (item_id, cat) SELECT ?, cat FROM cats WHERE item_id=?",
                  (canon, did))
        for er in c.execute("SELECT id, num FROM episodes WHERE item_id=?", (did,)).fetchall():
            clash = c.execute(
                "SELECT 1 FROM episodes WHERE item_id=? AND season=? AND num=? AND id<>?",
                (canon, ds, er["num"], er["id"])).fetchone()
            if clash:
                c.execute("DELETE FROM streams WHERE key=? OR key LIKE ?", (er["id"], er["id"] + "|%"))
                c.execute("DELETE FROM progress WHERE ep_id=?", (er["id"],))
                c.execute("DELETE FROM episodes WHERE id=?", (er["id"],))
            else:
                c.execute("UPDATE episodes SET item_id=?, season=? WHERE id=?", (canon, ds, er["id"]))
        c.execute("DELETE FROM episodes WHERE item_id=?", (did,))
        c.execute("DELETE FROM cats WHERE item_id=?", (did,))
        c.execute("DELETE FROM items WHERE id=?", (did,))

    canon_row = c.execute("SELECT title, base_title FROM items WHERE id=?", (canon,)).fetchone()
    clean_title = util.clean_series_title(canon_row["title"]) or canon_row["base_title"] or canon_row["title"]
    hint_total = c.execute(
        "SELECT COALESCE(SUM(MAX(ep_hint,0)),0) n FROM items WHERE family=? AND id<>?",
        (fam, canon)).fetchone()["n"] or 0
    hint_total += c.execute("SELECT COALESCE(MAX(ep_hint,0),0) n FROM items WHERE id=?", (canon,)).fetchone()["n"] or 0
    actual = c.execute("SELECT COUNT(*) n FROM episodes WHERE item_id=?", (canon,)).fetchone()["n"] or 0
    # sum of each season page's own claim (canonical's ep_hint stays its own
    # page hint, never the running total) -- estimate only while unwarmed
    new_count = int(actual) if actual > 0 else int(hint_total)
    c.execute(
        "UPDATE items SET canonical=1, season=1, title=?, ep_count=? WHERE id=?",
        (clean_title, new_count, canon))
    # keep recency / rating / artwork of the most recently seen season page
    best = max(members, key=lambda m: (float(m["seen"] or 0), float(m["rating"] or 0)))
    if best["id"] != canon:
        c.execute(
            """UPDATE items SET
                 seen=MAX(seen, ?), rating=MAX(rating, ?),
                 poster=COALESCE(NULLIF(poster,''), ?),
                 backdrop=COALESCE(NULLIF(backdrop,''), ?),
                 plot=COALESCE(NULLIF(plot,''), ?),
                 quality=COALESCE(NULLIF(quality,''), ?)
               WHERE id=?""",
            (float(best["seen"] or 0), float(best["rating"] or 0), best["poster"] or "",
             best["backdrop"] or "", best["plot"] or "", best["quality"] or "", canon))


def reconcile_families(fams):
    fams = [f for f in dict.fromkeys(fams) if f]
    if not fams:
        return
    with _lock:
        c = conn()
        for fam in fams:
            _reconcile_family(c, fam)
        c.commit()


# ---------------------------------------------------------------------- items
def upsert_item(it, cat=None, touch=True):
    upsert_items([it], cat=cat, touch=touch)


_JUNK_TITLE_RE = re.compile(
    r"^\s*(?:4\d\d|5\d\d)?\s*(?:forbidden|not found|error|bad gateway|service unavailable|"
    r"just a moment|attention required|access denied|too many requests|cloudflare)\b",
    re.I,
)


def is_junk_title(title):
    t = (title or "").strip()
    return (not t) or bool(_JUNK_TITLE_RE.match(t))


def upsert_items(items, cat=None, touch=True, mark_new=None):
    """Insert/update many catalog rows in one transaction (fast bulk crawl path).

    mark_new: only fresh-listing crawls (default: = touch) stamp `added` so
    notifications fire for real new releases, never for backfill/live search.
    """
    items = [it for it in (items or []) if not is_junk_title(it.get("title"))]
    if not items:
        return
    now = time.time()
    added_val = now if (touch if mark_new is None else bool(mark_new)) else 0.0
    rows = []
    fams = set()
    stem_map = {}
    existing = {}
    try:
        ids = [it["id"] for it in items if it.get("kind") == "series" and it.get("id")]
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            q0 = ("SELECT id,family,season,canonical,base_title FROM items WHERE id IN (%s)"
                  % ",".join("?" * len(chunk)))
            for er in conn().execute(q0, chunk).fetchall():
                existing[er["id"]] = dict(er)
    except Exception:  # noqa: BLE001
        pass
    if any(it.get("kind") == "series" for it in items):
        srcs = sorted({it["source"] for it in items if it.get("kind") == "series"})

        def _stem_put(src, nm, fam):
            if not nm or not fam:
                return
            k = (src, nm)
            prev = stem_map.get(k, "")
            if prev == "":
                stem_map[k] = fam
            elif prev != fam:
                stem_map[k] = None  # ambiguous stem: never fold

        try:
            q = ("SELECT source, base_title, family FROM items WHERE kind='series' "
                 "AND family<>'' AND source IN (%s)" % ",".join("?" * len(srcs)))
            for sr in conn().execute(q, srcs).fetchall():
                _stem_put(sr["source"], util.norm(sr["base_title"] or ""), sr["family"])
        except Exception:  # noqa: BLE001
            pass
        for it in items:
            if it.get("kind") == "series" and not it.get("family") and not util.numeric_season(it.get("title") or ""):
                nm = util.norm(it.get("base_title") or util.base_title(it.get("title") or ""))
                _stem_put(it["source"], nm, util.family_key(it["source"], it.get("title") or "", "series"))
    for it in items:
        raw_extra = it.get("extra")
        if isinstance(raw_extra, str):
            try:
                extra = json.loads(raw_extra) if raw_extra else {}
            except Exception:  # noqa: BLE001
                extra = {}
        else:
            extra = dict(raw_extra or {})
        if it.get("ep_num"):
            extra["ep_num"] = int(it["ep_num"])
        seen_val = now if touch else float(it.get("seen") or 0)
        kind = it["kind"]
        title = it["title"]
        base = it.get("base_title") or util.base_title(title)
        fam = (it.get("family") or "") if kind == "series" else ""
        if not fam and kind == "series":
            fam = util.family_key(it["source"], title, kind)
        season_val = int(it.get("season") or (util.season_of(title) if kind == "series" else 0))
        ex = existing.get(it["id"]) if kind == "series" else None
        if ex and ex.get("family"):
            # a page already assigned to a family keeps its identity/season even
            # when a later scrape returns a longer title or a season phrase changes
            fam = ex["family"]
            if not ex.get("canonical"):
                base = ex.get("base_title") or base
                season_val = int(ex.get("season") or season_val or 1)
        else:
            if kind == "series" and fam:
                ns = util.numeric_season(title)
                if ns:
                    sstem, snum = ns
                    sfam = stem_map.get((it["source"], util.norm(util.base_title(sstem))))
                    if sfam and sfam != fam:
                        fam = sfam
                        season_val = snum
                        base = util.base_title(sstem)
        if fam:
            fams.add(fam)
        if kind == "series":
            if it.get("ep_hint") is not None:
                ep_hint = int(it.get("ep_hint") or 0)
            else:
                ep_hint = int(it.get("ep_count") or 0)
        else:
            ep_hint = 0
        rows.append((
            it["id"], it["source"], kind, title, base,
            season_val,
            it.get("poster") or "", it.get("backdrop") or "",
            it.get("year") or "", float(it.get("rating") or 0), it.get("quality") or "",
            ep_hint if kind == "series" else 0,
            it.get("genres") or "", it.get("plot") or "", it["url"],
            json.dumps(extra, ensure_ascii=False), added_val, seen_val, fam, ep_hint,
        ))
    if not rows:
        return
    sql = """INSERT INTO items (id,source,kind,title,base_title,season,poster,backdrop,year,
                                  rating,quality,ep_count,genres,plot,url,extra,added,seen,
                                  family,ep_hint)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 title=excluded.title, base_title=excluded.base_title, season=excluded.season,
                 poster=COALESCE(NULLIF(excluded.poster,''),items.poster),
                 backdrop=COALESCE(NULLIF(excluded.backdrop,''),items.backdrop),
                 year=COALESCE(NULLIF(excluded.year,''),items.year),
                 rating=MAX(items.rating, excluded.rating),
                 quality=COALESCE(NULLIF(excluded.quality,''),items.quality),
                 ep_count=CASE WHEN excluded.kind='series' THEN MAX(items.ep_count, excluded.ep_count)
                               ELSE 0 END,
                 ep_hint=CASE WHEN excluded.kind='series' THEN excluded.ep_hint ELSE 0 END,
                 family=CASE WHEN excluded.kind='series' THEN
                           CASE WHEN items.family<>'' THEN items.family ELSE excluded.family END
                         ELSE '' END,
                 genres=COALESCE(NULLIF(excluded.genres,''),items.genres),
                 plot=COALESCE(NULLIF(excluded.plot,''),items.plot),
                 extra=COALESCE(NULLIF(excluded.extra,''),items.extra),
                 seen=excluded.seen"""
    with _lock:
        c = conn()
        c.executemany(sql, rows)
        cat_rows = []
        for it in items:
            for x in (it.get("cats") or ()):
                if x:
                    cat_rows.append((it["id"], x))
        if cat:
            cat_rows.extend((r[0], cat) for r in rows)
        if cat_rows:
            c.executemany(
                "INSERT OR IGNORE INTO cats (item_id,cat) VALUES (?,?)",
                cat_rows,
            )
        junk_ids = [it["id"] for it in items if _is_junk_item(it)]
        if junk_ids:
            c.executemany("UPDATE items SET hidden=1 WHERE id=?", [(i,) for i in junk_ids])
        if any(x in JUNK_CATS for x, in ((cr[1],) for cr in cat_rows)):
            c.execute("UPDATE items SET hidden=1 WHERE id IN (SELECT item_id FROM cats WHERE cat IN (?,?))",
                      JUNK_CATS)
        for fam in fams:
            _reconcile_family(c, fam)
        c.commit()
    _sidx["dirty"] = True


def _upsert_episodes_c(c, item_id, source, eps):
    """Insert/update episodes of one item inside the caller's transaction."""
    quals = _ep_qualities(eps)
    for i, e in enumerate(eps):
        c.execute(
            """INSERT INTO episodes (id,item_id,source,season,num,title,poster,url,duration,ord,qualities)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 item_id=CASE WHEN episodes.item_id=? THEN episodes.item_id ELSE excluded.item_id END,
                 season=excluded.season, num=excluded.num, title=excluded.title,
                 poster=CASE WHEN excluded.poster<>'' THEN excluded.poster ELSE episodes.poster END,
                 url=excluded.url, duration=excluded.duration, ord=excluded.ord,
                 qualities=CASE WHEN excluded.qualities<>'' THEN excluded.qualities ELSE episodes.qualities END""",
            (e["id"], item_id, source, int(e.get("season") or 1), int(e.get("num") or i + 1),
             e.get("title") or "", e.get("poster") or "", e.get("url") or "",
             e.get("duration") or "", i, quals[i], item_id),
        )
    dups = [r["id"] for r in c.execute(
        """SELECT id FROM episodes WHERE item_id=? AND rowid NOT IN
             (SELECT MIN(rowid) FROM episodes WHERE item_id=? GROUP BY season, num)""",
        (item_id, item_id)).fetchall()]
    for eid in dups:
        c.execute("DELETE FROM streams WHERE key=? OR key LIKE ?", (eid, eid + "|%"))
        c.execute("DELETE FROM progress WHERE ep_id=?", (eid,))
        c.execute("DELETE FROM episodes WHERE id=?", (eid,))
    c.execute(
        "UPDATE items SET ep_count=MAX(ep_count, (SELECT COUNT(*) FROM episodes WHERE item_id=?)) WHERE id=?",
        (item_id, item_id))


def upsert_episodes(item_id, source, eps):
    with _lock:
        c = conn()
        _upsert_episodes_c(c, item_id, source, eps)
        c.commit()


def upsert_episodes_bulk(pairs):
    """[(item_id, source, eps)] in ONE transaction (bulk catalogue backfills)."""
    pairs = [p for p in (pairs or []) if p and p[2]]
    if not pairs:
        return 0
    n = 0
    with _lock:
        c = conn()
        for item_id, source, eps in pairs:
            _upsert_episodes_c(c, item_id, source, eps)
            n += len(eps)
        c.commit()
    return n


def touch_item(item_id):
    with _lock:
        conn().execute("UPDATE items SET seen=? WHERE id=?", (time.time(), item_id))
        conn().commit()


def get_item(item_id):
    with _lock:
        return _row(conn().execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone())


def canonical_of(item_id):
    """If item is a hidden season page, return its canonical item row."""
    it = get_item(item_id)
    if not it or it["kind"] != "series" or it.get("canonical") or not it.get("family"):
        return it
    with _lock:
        r = conn().execute(
            "SELECT * FROM items WHERE family=? AND canonical=1 AND kind='series' LIMIT 1",
            (it["family"],)).fetchone()
    return _row(r) or it


def family_canon(fam):
    """Canonical (visible) item id of a series family, '' when unknown."""
    if not fam:
        return ""
    with _lock:
        r = conn().execute(
            "SELECT id FROM items WHERE family=? AND canonical=1 AND kind='series' LIMIT 1",
            (fam,)).fetchone()
    return r["id"] if r else ""


def family(fam):
    if not fam:
        return []
    with _lock:
        rows = conn().execute(
            "SELECT * FROM items WHERE family=? AND kind='series' AND canonical=0 ORDER BY season, id",
            (fam,)).fetchall()
    return [dict(r) for r in rows]


def episodes(item_id, season=None):
    with _lock:
        if season is None:
            rows = conn().execute(
                "SELECT * FROM episodes WHERE item_id=? ORDER BY season, ord, num", (item_id,)
            ).fetchall()
        else:
            rows = conn().execute(
                "SELECT * FROM episodes WHERE item_id=? AND season=? ORDER BY ord, num",
                (item_id, season),
            ).fetchall()
    return [dict(r) for r in rows]


def get_episode(ep_id):
    with _lock:
        r = conn().execute("SELECT * FROM episodes WHERE id=?", (ep_id,)).fetchone()
    return _row(r)


def seasons(item_id):
    with _lock:
        rows = conn().execute(
            "SELECT season, COUNT(*) n FROM episodes WHERE item_id=? GROUP BY season ORDER BY season",
            (item_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def siblings(base_title, item_id, fam=""):
    if not base_title:
        return []
    with _lock:
        rows = conn().execute(
            """SELECT * FROM items WHERE kind='series' AND canonical=1 AND base_title=? AND id<>?
                 AND (?='' OR family<>?)
               ORDER BY season, year DESC LIMIT 20""",
            (base_title, item_id, fam, fam),
        ).fetchall()
    return [dict(r) for r in rows]


def query(kind=None, source=None, cat=None, q=None, limit=60, offset=0, sort="new", include_hidden=False):
    sql = ["SELECT i.* FROM items i"]
    args = []
    if cat:
        sql.append("JOIN cats c ON c.item_id=i.id AND c.cat=?")
        args.append(cat)
    where = []
    if not include_hidden:
        where.append("i.canonical=1")
        where.append("COALESCE(i.hidden,0)=0")
    if kind:
        where.append("i.kind=?")
        args.append(kind)
    if source:
        where.append("i.source=?")
        args.append(source)
    if q:
        where.append("(i.title LIKE ? OR i.base_title LIKE ?)" + (" OR i.family LIKE ?" if include_hidden else ""))
        args += ["%" + q + "%", "%" + q + "%"] + (["%" + q + "%"] if include_hidden else [])
    if where:
        sql.append("WHERE " + " AND ".join(where))
    order = {
        "new": "i.seen DESC",
        "rating": "i.rating DESC, i.seen DESC",
        "title": "i.title ASC",
    }.get(sort, "i.seen DESC")
    sql.append("ORDER BY " + order + " LIMIT ? OFFSET ?")
    args += [limit, offset]
    with _lock:
        rows = conn().execute(" ".join(sql), args).fetchall()
    return [dict(r) for r in rows]


SORTS = {
    "new": "i.seen DESC",
    "rating": "i.rating DESC, i.seen DESC",
    "title": "i.title ASC",
    "year": "CAST(NULLIF(i.year,'') AS INTEGER) DESC, i.seen DESC",
    "year_asc": "CAST(NULLIF(i.year,'') AS INTEGER) ASC, i.seen DESC",
}
RAMADAN_MIN_YEAR = 2013
RAMADAN_MAX_YEAR = 2026  # bump together with catalog.RAMADAN_YEAR

_RAMADAN_CAT_SQL = (
    "(c.cat LIKE '%ramadan%' OR c.cat LIKE '%Ramdan%' OR c.cat LIKE '%1ramdan%')"
)
_RAMADAN_CAT_WHERE = (
    "(cat LIKE '%ramadan%' OR cat LIKE '%Ramdan%' OR cat LIKE '%1ramdan%')"
)
# materialised (hashed) IN subqueries: one index scan of `cats` instead of a
# correlated EXISTS per catalogue row (keeps every browse/facet query < 100ms)
_RAMADAN_IDS = "(SELECT item_id FROM cats WHERE " + _RAMADAN_CAT_WHERE + ")"
_RAMADAN_SQL = (
    "(i.id IN " + _RAMADAN_IDS + " OR i.genres LIKE '%رمضان%' OR i.title LIKE '%رمضان%'"
    " OR i.base_title LIKE '%رمضان%')"
)
_RAMADAN_DATED_IDS = ("(SELECT item_id FROM cats WHERE " + _RAMADAN_CAT_WHERE +
                      " AND cat LIKE ?)")
_RAMADAN_ANY_DATED_IDS = ("(SELECT item_id FROM cats WHERE " + _RAMADAN_CAT_WHERE +
                          " AND cat GLOB '*20[0-9][0-9]*')")


def _scope_where(kind=None, source=None, cat=None, q=None, year=None, genre=None, ramadan=False):
    where, args = [], []
    if kind:
        where.append("i.kind=?")
        args.append(kind)
    if source:
        where.append("i.source=?")
        args.append(source)
    if cat:
        where.append("i.id IN (SELECT item_id FROM cats WHERE cat=?)")
        args.append(cat)
    if q:
        where.append("(i.title LIKE ? OR i.base_title LIKE ?)")
        args += ["%" + q + "%", "%" + q + "%"]
    if ramadan:
        where.append(_RAMADAN_SQL)
        if year:
            # Ramadan year: a dated Ramadan catalogue (e.g. ramadan-2025) is
            # authoritative; only items without one fall back to production year
            where.append(
                "(i.id IN " + _RAMADAN_DATED_IDS + " OR (i.id NOT IN " +
                _RAMADAN_ANY_DATED_IDS + " AND i.year=?))")
            args += ["%" + str(year) + "%", str(year)]
    elif year:
        where.append("i.year=?")
        args.append(str(year))
    if genre:
        g = str(genre).replace(" ", "").replace("،", ",")
        where.append("(',' || REPLACE(REPLACE(i.genres,' ',''),'،',',') || ',') LIKE ?")
        args.append("%," + g + ",%")
    return where, args


def browse(kind=None, source=None, cat=None, q=None, year=None, genre=None, ramadan=False,
           sort="new", limit=40, offset=0, include_hidden=False):
    """Filtered catalogue page -> (rows, total)."""
    where, args = _scope_where(kind, source, cat, q, year, genre, ramadan)
    if not include_hidden:
        where.insert(0, "i.canonical=1")
        where.insert(1, "COALESCE(i.hidden,0)=0")
    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    order = SORTS.get(sort, SORTS["new"])
    with _lock:
        c = conn()
        total = c.execute("SELECT COUNT(*) n FROM items i" + wsql, args).fetchone()["n"]
        rows = c.execute(
            "SELECT i.* FROM items i" + wsql + " ORDER BY " + order + " LIMIT ? OFFSET ?",
            args + [int(limit), int(offset)]).fetchall()
    return [dict(r) for r in rows], int(total)


def _ramadan_year_counts(c, where, args):
    """Exact per-year Ramadan totals for an item scope (same rule as browse).

    An item's Ramadan year is the dated Ramadan catalogue it sits in; only
    items with no dated Ramadan catalogue fall back to their production year.
    Returns {source: {year: n}, "__total__": {year: n}}.
    """
    dated = {}
    for r in c.execute("SELECT c.item_id item_id, c.cat cat FROM cats c WHERE " + _RAMADAN_CAT_SQL).fetchall():
        m = re.search(r"(20\d{2})", r["cat"] or "")
        if m and RAMADAN_MIN_YEAR <= int(m.group(1)) <= RAMADAN_MAX_YEAR:
            dated.setdefault(r["item_id"], set()).add(m.group(1))
    sql = ("SELECT i.id, i.source, i.year FROM items i WHERE i.canonical=1"
           " AND COALESCE(i.hidden,0)=0" + ((" AND " + " AND ".join(where)) if where else ""))
    out = {}
    for r in c.execute(sql, args).fetchall():
        ys = dated.get(r["id"])
        if not ys:
            y = str(r["year"] or "")
            ys = {y} if (y.isdigit() and RAMADAN_MIN_YEAR <= int(y) <= RAMADAN_MAX_YEAR) else ()
        for y in ys:
            d = out.setdefault(r["source"], {})
            d[y] = d.get(y, 0) + 1
            t = out.setdefault("__total__", {})
            t[y] = t.get(y, 0) + 1
    return out


def facets(kind=None, source=None, cat=None, q=None, ramadan=False, year=None, genre=None):
    """Available filter values (sources / years / genres / Ramadan years) for the
    current hub scope; every facet respects the other active filters."""
    out = {"sources": {}, "years": [], "genres": [], "kinds": {}}

    # Single pass over the scope (no source/year/genre filter): every facet is
    # then computed in Python against the other active filters, so counts are
    # exact and the whole call costs one indexed scan.
    base_w, base_a = _scope_where(kind=kind, source=None, cat=cat, q=q,
                                  year=None, genre=None, ramadan=ramadan)
    base_w[:0] = ["i.canonical=1", "COALESCE(i.hidden,0)=0"]
    sql = ("SELECT i.id id, i.source source, i.kind kind, i.year year, i.genres genres"
           " FROM items i WHERE " + " AND ".join(base_w))
    dated = None
    if ramadan:
        dated = {}
        for r in conn().execute("SELECT c.item_id item_id, c.cat cat FROM cats c WHERE " +
                                _RAMADAN_CAT_SQL).fetchall():
            m = re.search(r"(20\d{2})", r["cat"] or "")
            if m and RAMADAN_MIN_YEAR <= int(m.group(1)) <= RAMADAN_MAX_YEAR:
                dated.setdefault(r["item_id"], set()).add(m.group(1))
    g_norm = str(genre).replace(" ", "").replace("،", ",") if genre else None
    ks = str(kind) if kind else None
    ss = str(source) if source else None
    ys_req = str(year) if year else None
    srcs, kinds_, years, gcount, ram = {}, {}, {}, {}, {}
    with _lock:
        rows = conn().execute(sql, base_a).fetchall()
    for r in rows:
        y = r["year"] or ""
        s = r["source"]
        gs = r["genres"] or ""
        g_ok = True
        if g_norm:
            g_ok = False
            for g in re.split(r"[,،]", gs):
                if g.strip().replace(" ", "") == g_norm:
                    g_ok = True
                    break
        if ramadan:
            ys_set = dated.get(r["id"])
            if not ys_set:
                ys_set = {y} if (y.isdigit() and RAMADAN_MIN_YEAR <= int(y) <= RAMADAN_MAX_YEAR) else set()
            y_ok = (not ys_req) or (ys_req in ys_set)
        else:
            ys_set = None
            y_ok = (not ys_req) or (y == ys_req)
        s_ok = (not ss) or (s == ss)
        # platform chips + kinds: honour genre + year (ignore source)
        if g_ok and y_ok:
            srcs[s] = srcs.get(s, 0) + 1
            k = r["kind"]
            kinds_[k] = kinds_.get(k, 0) + 1
        if s_ok:
            # production years: honour source + genre (ignore the year filter)
            if g_ok and len(y) == 4 and y.isdigit() and y[:2] == "20":
                years[y] = years.get(y, 0) + 1
            # genres: honour source + year (ignore the genre filter itself)
            if y_ok and not g_norm and gs:
                for g in re.split(r"[,،]", gs):
                    g = g.strip()
                    if g and g != "رمضان" and len(g) <= 24:
                        gcount[g] = gcount.get(g, 0) + 1
    # genres must ignore the genre filter itself: recompute that slice only
    if g_norm:
        gcount = {}
        for r in rows:
            y = r["year"] or ""
            s = r["source"]
            if ss and s != ss:
                continue
            if ramadan and ys_req:
                ys_set = dated.get(r["id"])
                if not ys_set:
                    ys_set = {y} if (y.isdigit() and RAMADAN_MIN_YEAR <= int(y) <= RAMADAN_MAX_YEAR) else set()
                if ys_req not in ys_set:
                    continue
            elif ys_req and y != ys_req:
                continue
            for g in re.split(r"[,،]", r["genres"] or ""):
                g = g.strip()
                if g and g != "رمضان" and len(g) <= 24:
                    gcount[g] = gcount.get(g, 0) + 1
    if ramadan:
        for r in rows:
            y = r["year"] or ""
            s = r["source"]
            if ss and s != ss:
                continue
            if g_norm and not any(g.strip().replace(" ", "") == g_norm
                                  for g in re.split(r"[,،]", r["genres"] or "")):
                continue
            ys = dated.get(r["id"])
            if not ys:
                ys = {y} if (y.isdigit() and RAMADAN_MIN_YEAR <= int(y) <= RAMADAN_MAX_YEAR) else ()
            for yy in ys:
                ram[yy] = ram.get(yy, 0) + 1
        out["ramadan_years"] = ram
    out["sources"] = srcs
    out["kinds"] = kinds_
    out["years"] = [{"year": y, "count": n} for y, n in
                    sorted(years.items(), key=lambda kv: kv[0], reverse=True)]
    out["genres"] = [{"genre": g, "count": n} for g, n in
                     sorted(gcount.items(), key=lambda kv: (-kv[1], kv[0]))[:48]]
    return out


def ramadan_years():
    """[(year, {source: count})] newest first — every Ramadan catalogue year."""
    with _lock:
        c = conn()
        m = _ramadan_year_counts(c, [_RAMADAN_SQL], [])
    totals = m.get("__total__", {})
    return [(y, {s: d[y] for s, d in m.items() if s != "__total__" and y in d})
            for y in sorted(totals.keys(), reverse=True)]


def add_cats(item_id, cats):
    cats = [x for x in dict.fromkeys(cats or []) if x]
    if not cats:
        return
    with _lock:
        c = conn()
        c.executemany("INSERT OR IGNORE INTO cats (item_id,cat) VALUES (?,?)",
                      [(item_id, x) for x in cats])
        c.commit()


def counts_by_cats(cat_prefix=""):
    """{cat: count} over canonical items."""
    with _lock:
        rows = conn().execute(
            "SELECT c.cat cat, COUNT(*) n FROM cats c JOIN items i ON i.id=c.item_id "
            "WHERE i.canonical=1 AND COALESCE(i.hidden,0)=0 AND c.cat LIKE ? GROUP BY c.cat", (cat_prefix + "%",)).fetchall()
    return {r["cat"]: r["n"] for r in rows}


_sidx = {"ver": None, "rows": [], "vocab": {}, "ts": 0.0, "dirty": True}
_sidx_lock = threading.Lock()


def _arabic_lev(a, b, maxd):
    """Bounded Levenshtein distance; returns maxd+1 when clearly too far."""
    la, lb = len(a), len(b)
    if abs(la - lb) > maxd:
        return maxd + 1
    if a == b:
        return 0
    prev = list(range(lb + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * lb
        best = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            v = prev[j] + 1
            if cur[j - 1] + 1 < v:
                v = cur[j - 1] + 1
            if prev[j - 1] + cost < v:
                v = prev[j - 1] + cost
            cur[j] = v
            if v < best:
                best = v
        if best > maxd:
            return maxd + 1
        prev = cur
    return prev[lb]


def _token_score(q, tok, maxd):
    """How well one query token matches one vocabulary token (0 = no match)."""
    if q == tok:
        return 1.0
    if q in tok:
        if tok.startswith(q):
            return 0.9 + 0.07 * (len(q) / len(tok))
        return 0.8 + 0.1 * (len(q) / len(tok))
    if len(tok) >= 3 and tok in q:
        return 0.78
    lq, lt = len(q), len(tok)
    if lq < 3 or abs(lq - lt) > maxd:
        return 0.0
    # typo prefilter: a real typo almost always keeps the first or last letter
    if q[0] != tok[0] and q[-1] != tok[-1]:
        return 0.0
    d = _arabic_lev(q, tok, maxd)
    if d > maxd:
        return 0.0
    return 0.74 * (1.0 - d / max(lq, lt))


def _search_index(force=False):
    """In-memory inverted index, rebuilt cheaply whenever the DB changes."""
    c = conn()
    try:
        dv = c.execute("PRAGMA data_version").fetchone()[0]
    except Exception:  # noqa: BLE001
        dv = None
    cnt = c.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    ver = (dv, cnt)
    now = time.time()
    with _sidx_lock:
        age = now - float(_sidx.get("ts") or 0.0)
        if (not force and _sidx["rows"] and not _sidx.get("dirty")
                and ((_sidx["ver"] == ver and age < 300) or age < 30)):
            return _sidx
    rows = c.execute(
        "SELECT id, kind, title, base_title, family, canonical, rating, seen FROM items "
        "WHERE COALESCE(hidden,0)=0"
    ).fetchall()
    fam = {}
    for r in rows:
        if r["canonical"] and r["family"]:
            fam[r["family"]] = r["id"]
    vocab = {}
    idx = []
    for r in rows:
        nt = util.norm(r["title"] or "")
        nb = util.norm(r["base_title"] or "")
        toks = tuple(dict.fromkeys((nt + " " + nb).split()))
        cid = r["id"]
        if not r["canonical"] and r["family"]:
            cid = fam.get(r["family"], r["id"])
        ri = len(idx)
        idx.append((cid, nt, nb, 1 if r["canonical"] else 0,
                    float(r["rating"] or 0), float(r["seen"] or 0)))
        for t in toks:
            lst = vocab.get(t)
            if lst is None:
                vocab[t] = [ri]
            else:
                lst.append(ri)
    out = {"ver": ver, "rows": idx, "vocab": vocab, "ts": time.time(), "dirty": False}
    with _sidx_lock:
        _sidx.clear()
        _sidx.update(out)
        return _sidx


def _search_core(q, limit=96, include_hidden=True):
    """Smart Arabic search: folded letters, middle-of-word fragments, multi-token, typos.

    Every query word is matched against the title vocabulary as an exact token, a
    substring (so fragments from the middle of any word work) or within a small edit
    distance (so spelling mistakes still find what the user meant). Hidden season
    pages map back to their canonical series card, and results are ranked by how
    close the match is.
    """
    q = (q or "").strip()
    if not q:
        return []
    qn = util.norm(q)
    qtoks = qn.split()
    if not qtoks:
        return []
    qnospace = "".join(qtoks)
    limit = max(1, int(limit))
    idx_data = _search_index()
    rows, vocab = idx_data["rows"], idx_data["vocab"]
    n = len(rows)
    # per-row accumulators: matched score sum, strong-token count, exact token seen
    matched = [0.0] * n
    strong = [0] * n
    exact = [False] * n
    for qtk in qtoks:
        best = {}
        maxd = 1 if len(qtk) <= 4 else (2 if len(qtk) <= 7 else 3)
        minl = max(1, len(qtk) - maxd)
        maxl = len(qtk) + maxd
        short = len(qtk) <= 2
        for tok, rlist in vocab.items():
            lt = len(tok)
            if short:
                if tok != qtk:
                    continue
            elif qtk not in tok and (len(qtk) < 3 or lt < minl or lt > maxl):
                continue
            s = _token_score(qtk, tok, maxd)
            if s <= 0:
                continue
            if s >= 0.97:
                for ri in rlist:
                    best[ri] = 1.0
            else:
                for ri in rlist:
                    if s > best.get(ri, 0.0):
                        best[ri] = s
        for ri, s in best.items():
            matched[ri] += s
            if s >= 0.82:
                strong[ri] += 1
            if s >= 0.97:
                exact[ri] = True
    nq = " ".join(qtoks)
    ntoks = len(qtoks)
    ranked = {}
    for ri in range(n):
        score = 0.0
        cid, nt, nb, canon, rating, seen = rows[ri]
        whole = 0.0
        if nq == nt or nq == nb:
            whole = 100.0
        elif nq in nt:
            whole = 86.0 + 10.0 * (len(nq) / max(1, len(nt)))
        elif nq in nb:
            whole = 83.0 + 10.0 * (len(nq) / max(1, len(nb)))
        elif ntoks == 1 and len(qnospace) >= 3 and qnospace in nt.replace(" ", ""):
            whole = 86.0
        if whole > 0:
            score = whole
        elif matched[ri] > 0:
            avg = matched[ri] / ntoks
            if strong[ri] == ntoks:
                score = 40.0 + 44.0 * avg + (6.0 if exact[ri] else 0.0)
            elif ntoks > 1 and strong[ri] >= max(1, (ntoks + 1) // 2):
                score = 18.0 + 26.0 * avg
            elif strong[ri] == 0 and avg >= 0.55 and ntoks <= 2:
                score = 10.0 + 18.0 * avg
        if score <= 0:
            continue
        is_strong = bool(whole > 0 or strong[ri] == ntoks)
        rank = (score + (3.0 if canon else 0.0) + min(4.0, rating * 0.4)
                + (2.0 if nt.startswith(qtoks[0]) else 0.0) + (30.0 if is_strong else 0.0))
        prev = ranked.get(cid)
        if prev is None or rank > prev[0]:
            ranked[cid] = (rank, canon, rating, seen, is_strong, score)
    if not ranked:
        return []
    order = sorted(ranked.items(), key=lambda kv: (kv[1][1], kv[1][0], kv[1][2], kv[1][3]), reverse=True)[:limit]
    ids = [cid for cid, _ in order]
    with _lock:
        c = conn()
        got = {}
        for i in range(0, len(ids), 300):
            chunk = ids[i:i + 300]
            q0 = "SELECT * FROM items WHERE id IN (%s)" % ",".join("?" * len(chunk))
            for r in c.execute(q0, chunk).fetchall():
                got[r["id"]] = dict(r)
    out = []
    for cid, (rank, canon, rating, seen, is_strong, score) in order:
        row = got.get(cid)
        if row is None:
            continue
        row["_strong"] = is_strong
        row["_score"] = round(score, 2)
        out.append(row)
    return out


# Popular Arabic titles whose catalog entry is stored under its English name.
# When the user types the Arabic name we also search the English alias.
_ALIASES_RAW = {
    "بيت التنين": "House of the Dragon",
    "صراع العروش": "Game of Thrones",
    "لعبة الحبار": "Squid Game",
    "هجوم العمالقة": "Attack on Titan",
    "قاتل الشياطين": "Demon Slayer",
    "ون بنش مان": "One Punch Man",
    "دكتور سترينج": "Doctor Strange",
    "الرجل الحديدي": "Iron Man",
    "كابتن امريكا": "Captain America",
    "حرب النجوم": "Star Wars",
    "السرعة والغضب": "Fast & Furious",
    "مهمة مستحيلة": "Mission: Impossible",
    "قراصنة الكاريبي": "Pirates of the Caribbean",
    "هاري بوتر": "Harry Potter",
    "سيد الخواتم": "The Lord of the Rings",
    "الهوبيت": "The Hobbit",
    "ريك اند مورتي": "Rick and Morty",
    "بريكنج باد": "Breaking Bad",
    "شيرنوبل": "Chernobyl",
    "الويتشر": "The Witcher",
    "الماندالوريان": "The Mandalorian",
    "ستارك": "Stark",
    "ستراينجر ثينجز": "Stranger Things",
    "ذا لاست اوف اس": "The Last of Us",
    "سولو ليفلينج": "Solo Leveling",
    "جوجوتسو كايسن": "Jujutsu Kaisen",
    "ديث نوت": "Death Note",
    "اتاك اون تايتن": "Attack on Titan",
    "فريندز": "Friends",
    "لوست": "Lost",
    "الاختيار": "الاختيار",
    "بيكي بلايندرز": "Peaky Blinders",
    "ذا بويز": "The Boys",
    "لوكي": "Loki",
    "ويدنسداي": "Wednesday",
    "فالوت": "Fallout",
    "دارك": "Dark",
    "منزل التنين": "House of the Dragon",
}
_ALIASES = {util.norm(k): v for k, v in _ALIASES_RAW.items() if util.norm(k) != util.norm(v)}


def shared_prefix(a, b):
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def search(q, limit=96, include_hidden=True):
    """Public search: typo-tolerant local search + English alias expansion."""
    rows = _search_core(q, limit, include_hidden)
    qn = util.norm(q)
    alias = _ALIASES.get(qn)
    if not alias:
        # typo-tolerant alias lookup ("بيت تنيين" -> "بيت التنين" -> House of the Dragon)
        for k, v in _ALIASES.items():
            if len(qn.split()) == 1 and len(k.split()) == 1 and qn in k:
                alias = v
                break
            md = 1 if len(k) <= 5 else (2 if len(k) <= 8 else 3)
            d = _arabic_lev(qn, k, md)
            if d <= md and len(qn) >= 5 and shared_prefix(qn, k) >= min(3, len(k) // 2):
                alias = v
                break
    if not alias:
        return rows
    if rows and rows[0].get("_strong"):
        return rows
    seen = {r["id"] for r in rows}
    extra = [r for r in _search_core(alias, limit, include_hidden) if r["id"] not in seen]
    return (extra + rows)[:limit] if extra else rows


def new_items(since, limit=30):
    """Canonical items first added after `since` (unix seconds), newest first."""
    with _lock:
        rows = conn().execute(
            "SELECT * FROM items WHERE canonical=1 AND COALESCE(hidden,0)=0 AND added>? ORDER BY added DESC LIMIT ?",
            (float(since or 0), int(limit)),
        ).fetchall()
    return [dict(r) for r in rows]


def count_new(since):
    with _lock:
        return conn().execute(
            "SELECT COUNT(*) n FROM items WHERE canonical=1 AND COALESCE(hidden,0)=0 AND added>?",
            (float(since or 0),),
        ).fetchone()["n"]


def count(kind=None, source=None):
    sql = "SELECT COUNT(*) n FROM items WHERE canonical=1 AND COALESCE(hidden,0)=0"
    args = []
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    if source:
        sql += " AND source=?"
        args.append(source)
    with _lock:
        return conn().execute(sql, args).fetchone()["n"]


def put_stream(key, url, referer, kind, quality="", qualities=""):
    if isinstance(qualities, (list, dict)):
        qualities = json.dumps(qualities, ensure_ascii=False)
    with _lock:
        conn().execute(
            "INSERT OR REPLACE INTO streams (key,url,referer,kind,quality,created,qualities) VALUES (?,?,?,?,?,?,?)",
            (key, url, referer or "", kind, quality or "", time.time(), qualities or ""),
        )
        conn().commit()


def del_stream(key):
    with _lock:
        conn().execute("DELETE FROM streams WHERE key=?", (key,))
        conn().commit()


def del_streams_like(prefix):
    with _lock:
        conn().execute("DELETE FROM streams WHERE key=? OR key LIKE ?", (prefix, prefix + "|%"))
        conn().commit()


def streams_like(prefix):
    """All cached stream rows for a base key (main + quality variants)."""
    with _lock:
        rows = conn().execute(
            "SELECT * FROM streams WHERE key=? OR key LIKE ?", (prefix, prefix + "|%")).fetchall()
    return [dict(r) for r in rows]


def get_stream(key, ttl=1800):
    with _lock:
        r = conn().execute("SELECT * FROM streams WHERE key=?", (key,)).fetchone()
    if not r:
        return None
    d = dict(r)
    if time.time() - d["created"] > ttl:
        return None
    return d


def save_progress(ep_id, item_id, pos, dur):
    with _lock:
        conn().execute(
            """INSERT INTO progress (ep_id,item_id,pos,dur,updated) VALUES (?,?,?,?,?)
               ON CONFLICT(ep_id) DO UPDATE SET item_id=excluded.item_id,pos=excluded.pos,dur=excluded.dur,updated=excluded.updated""",
            (ep_id, item_id, pos, dur, time.time()),
        )
        conn().commit()


def progress_for(ep_id):
    with _lock:
        r = conn().execute("SELECT * FROM progress WHERE ep_id=?", (ep_id,)).fetchone()
    return _row(r)


def continue_watching(limit=18):
    """One entry per title (its most recently watched episode), newest first."""
    with _lock:
        rows = conn().execute(
            """SELECT p.*, e.title ep_title, e.num ep_num, e.season ep_season,
                      COALESCE(NULLIF(e.poster,''), i.poster, '') ep_poster,
                      i.poster item_poster, i.backdrop item_backdrop,
                      i.title item_title, i.kind, i.source
               FROM progress p
               JOIN episodes e ON e.id=p.ep_id
               JOIN items i ON i.id=p.item_id
               WHERE p.pos > 25 AND (p.dur=0 OR p.pos < p.dur*0.95) AND i.canonical=1
               ORDER BY p.updated DESC LIMIT ?""",
            (max(limit * 4, 48),),
        ).fetchall()
    out, seen = [], set()
    for r in rows:
        if r["item_id"] in seen:
            continue
        seen.add(r["item_id"])
        out.append(dict(r))
        if len(out) >= limit:
            break
    return out


def meta_get(k, default=None):
    with _lock:
        r = conn().execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default


def meta_set(k, v):
    with _lock:
        conn().execute("INSERT OR REPLACE INTO meta (k,v) VALUES (?,?)", (k, str(v)))
        conn().commit()


def add_warm_ping(item_id):
    """Cross-process warm request: web process -> worker process."""
    if not item_id:
        return
    with _lock:
        conn().execute("INSERT OR REPLACE INTO warm_pings (item_id, ts) VALUES (?,?)",
                       (item_id, time.time()))
        conn().commit()


def take_warm_pings(limit=24):
    with _lock:
        c = conn()
        rows = c.execute("SELECT item_id FROM warm_pings ORDER BY ts LIMIT ?", (limit,)).fetchall()
        if rows:
            ids = [r["item_id"] for r in rows]
            c.executemany("DELETE FROM warm_pings WHERE item_id=?", [(i,) for i in ids])
            c.commit()
            return ids
    return []
