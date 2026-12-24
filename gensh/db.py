"""SQLite store: catalog, episodes, resolved streams, watch progress.

Two modes, same API:

* **Local (default)** — one SQLite file under ``data/gensh.db``.  The full
  scrape state lives here; the indexer/worker/warmer run against it.

* **Cloud (``VERCEL`` env or a missing writable ``data`` dir)** — the catalogue
  is read from the prebuilt GitHub-hosted shards (``CDN_BASE``), held in memory
  per function instance.  Writes (watch progress, breaker state, stream cache)
  go to a tiny SQLite overlay in ``/tmp`` so the function needs no local PC
  and no writable repo directory.

Every read/write helper below delegates to a small backend object so the
rest of the app never has to know which mode it is running in.
"""
import gzip
import json
import os
import re
import sqlite3
import threading
import time

from . import util

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
DB_PATH = os.path.join(DATA, "gensh.db")
CLOUD_DB = os.path.join(DATA, "gensh-cloud.db")
BUNDLE_DB = os.path.join(ROOT, "bundle", "gensh-cloud.db")

# Where the split JSON shards live (public repo, served by jsDelivr + raw).
CDN_BASES = (
    "https://cdn.jsdelivr.net/gh/bodas206/gensh-data@main/",
    "https://raw.githubusercontent.com/bodas206/gensh-data/main/",
)
CDN_REPO = "bodas206/gensh-data"
CDN_REV = "main"

# Item column order used by the items shard (matches cloud_bundle.py export)
ITEM_COLS = ("id", "source", "kind", "title", "base_title", "season", "poster", "backdrop",
             "year", "rating", "quality", "ep_count", "genres", "plot", "url", "extra",
             "added", "seen", "family", "ep_hint", "canonical", "hidden")
EP_COLS = ("id", "item_id", "source", "season", "num", "title", "poster", "url", "duration",
           "ord", "qualities")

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


def is_cloud():
    """True when running as a read-only cloud function (Vercel or explicit)."""
    if os.environ.get("GENSH_CLOUD") == "1":
        return True
    if os.environ.get("VERCEL"):
        return True
    # local runs never flip: data/ is writable on the operator machine
    return False


def _cloud_dir():
    d = os.environ.get("GENSH_TMP_DIR") or "/tmp/gensh"
    try:
        os.makedirs(d, exist_ok=True)
        return d
    except OSError:
        d = os.path.join(os.path.dirname(DB_PATH), "cloud")
        os.makedirs(d, exist_ok=True)
        return d


# ============================================================ cloud backend
class _CloudCatalog:
    """In-memory catalogue loaded from the GitHub-hosted split shards.

    Loaded lazily on first access per function instance.  Each accessor is
    tuned for the app's real query shapes (home rows, hubs, search, item
    detail, playback) and keeps simple indexes so those calls stay < 50 ms.
    """

    def __init__(self):
        self._guard = threading.Lock()
        self.loaded = False
        self.items = {}          # id -> dict
        self.by_kind = {"movie": [], "series": []}
        self.by_source = {}
        self.cats = {}           # cat -> set(item_id)
        self.episodes = {}       # item_id -> list[dict]
        self.ep_by_id = {}       # ep_id -> dict
        self.streams = {}        # key -> dict
        self.meta = {}           # k -> v
        self.shards = []         # [{"file":..., "items":[item_id, ...]}]
        self.built = 0.0
        self.load_errors = []
        self._sorted_seen = None
        self._sorted_seen_key = ""
        self._base_index = None  # base_title -> list[item_id]

    # ------------------------------------------------------------ load
    def _fetch(self, rel, timeout=45):
        import requests
        last = None
        # jsDelivr sits in front of GitHub with a CDN cache that can lag behind
        # a freshly pushed shard (or 404 a brand-new branch state).  Try the
        # canonical raw mirror first so the function always sees the latest
        # publish; fall back to the CDN only if raw is unreachable.
        bases = tuple(reversed(CDN_BASES))
        for base in bases:
            try:
                r = requests.get(base + rel, timeout=timeout)
                if r.status_code == 200:
                    return r.content
                last = "http %s" % r.status_code
            except Exception as e:  # noqa: BLE001
                last = e
        raise RuntimeError("shard fetch failed: %s (%s)" % (rel, last))

    def _load_json_gz(self, rel):
        raw = self._fetch(rel)
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return json.loads(raw)

    def load(self):
        with self._guard:
            if self.loaded:
                return
            idx = self._load_json_gz("index.json")
            self.built = idx.get("built") or 0.0
            self.shards = idx.get("shards") or []
            items = self._load_json_gz("items.json.gz")
            for row in items:
                d = dict(zip(ITEM_COLS, row))
                self.items[d["id"]] = d
                self.by_kind.setdefault(d["kind"], []).append(d["id"])
                self.by_source.setdefault(d["source"], []).append(d["id"])
                b = d.get("base_title") or ""
                if b:
                    pass
            # categories
            try:
                cats = self._load_json_gz("cats.json.gz")
            except Exception:
                cats = []
            for cid, cat in cats:
                self.cats.setdefault(cat, set()).add(cid)
            # streams
            try:
                st = self._load_json_gz("streams.json.gz")
            except Exception:
                st = []
            for row in st:
                d = dict(zip(("key", "url", "referer", "kind", "quality", "created", "qualities"), row))
                self.streams[d["key"]] = d
            # meta (small, plain json)
            try:
                self.meta = json.loads(self._fetch("meta.json").decode("utf-8")) or {}
            except Exception:
                self.meta = {}
            # episodes: streamed shard by shard into per-item lists
            for sh in self.shards:
                try:
                    arr = self._load_json_gz(sh["file"])
                except Exception as e:  # noqa: BLE001
                    self.load_errors.append("%s: %s" % (sh.get("file"), str(e)[:120]))
                    continue
                tmp = {}
                for row in arr:
                    d = dict(zip(EP_COLS, row))
                    tmp.setdefault(d["item_id"], []).append(d)
                for iid, lst in tmp.items():
                    self.episodes.setdefault(iid, []).extend(lst)
                del arr
            for iid, lst in self.episodes.items():
                lst.sort(key=lambda e: (e.get("season") or 0, e.get("ord") or 0, e.get("num") or 0))
                for e in lst:
                    self.ep_by_id[e["id"]] = e
            self.loaded = True

    # ------------------------------------------------------------ helpers
    def _visible(self, d):
        return d.get("canonical", 1) == 1 and not d.get("hidden")

    def _sorted(self, ids, sort="new"):
        def key(i):
            d = self.items[i]
            if sort == "rating":
                return (float(d.get("rating") or 0), float(d.get("seen") or 0))
            if sort == "title":
                return (str(d.get("title") or ""),)
            if sort == "year":
                try:
                    y = int(d.get("year") or 0)
                except Exception:
                    y = 0
                return (y, float(d.get("seen") or 0))
            if sort == "year_asc":
                try:
                    y = int(d.get("year") or 0)
                except Exception:
                    y = 0
                return (y, -float(d.get("seen") or 0))
            return (float(d.get("seen") or 0),)
        if sort in ("rating",):
            return sorted(ids, key=key, reverse=True)
        if sort in ("title",):
            return sorted(ids, key=key)
        if sort == "year":
            return sorted(ids, key=key, reverse=True)
        if sort == "year_asc":
            return sorted(ids, key=lambda i: key(i)[0])
        return sorted(ids, key=key, reverse=True)

    # ------------------------------------------------------------ reads
    def get_item(self, item_id):
        self.load()
        d = self.items.get(item_id)
        return dict(d) if d else None

    def _base_ids(self, base_title):
        if self._base_index is None:
            idx = {}
            for iid, d in self.items.items():
                b = d.get("base_title") or ""
                if b and self._visible(d):
                    idx.setdefault(b, []).append(iid)
            self._base_index = idx
        return self._base_index.get(base_title or "", [])

    def episodes_for(self, item_id, season=None):
        self.load()
        lst = self.episodes.get(item_id) or []
        if season is None:
            return [dict(e) for e in lst]
        return [dict(e) for e in lst if e.get("season") == season]

    def get_episode(self, ep_id):
        self.load()
        e = self.ep_by_id.get(ep_id)
        return dict(e) if e else None

    def seasons(self, item_id):
        self.load()
        cnt = {}
        for e in self.episodes.get(item_id) or []:
            s = e.get("season") or 1
            cnt[s] = cnt.get(s, 0) + 1
        return [{"season": s, "n": cnt[s]} for s in sorted(cnt)]

    def search_ids(self, q, limit=96):
        self.load()
        ql = (q or "").strip().lower()
        if not ql:
            return []
        out = []
        for iid, d in self.items.items():
            if not self._visible(d) or d.get("source") not in self.ACTIVE_SOURCES:
                continue
            hay = ((d.get("title") or "") + " " + (d.get("base_title") or "")
                   + " " + (d.get("genres") or "")).lower()
            if ql in hay:
                out.append(iid)
        return self._sorted(out, "new")[:limit]

    def _match_cat(self, iid, cat):
        if cat:
            return iid in self.cats.get(cat, ())
        return True

    # Platforms that still exist publicly. Rows from retired platforms (shofha)
    # remain in the cloud shard but never surface in browse, facets or search.
    ACTIVE_SOURCES = ("ddr", "akwam", "laroza", "myseed")

    def _base_query(self, kind=None, source=None, cat=None, q=None, year=None,
                    genre=None, ramadan=False, ramadan_year=None, include_hidden=False):
        self.load()
        # choose the smallest candidate pool first
        source = None if source == "all" else source
        if cat and cat in self.cats:
            cand = list(self.cats[cat])
        elif source:
            cand = self.by_source.get(source, [])
        elif kind:
            cand = self.by_kind.get(kind, [])
        else:
            cand = list(self.items.keys())
        if source and source not in self.ACTIVE_SOURCES:
            return []
        out = []
        ql = (q or "").strip().lower()
        for iid in cand:
            d = self.items.get(iid)
            if not d:
                continue
            if not include_hidden and not self._visible(d):
                continue
            if d.get("source") not in self.ACTIVE_SOURCES:
                continue  # retired platforms never surface publicly
            if kind and d.get("kind") != kind:
                continue
            if source and d.get("source") != source:
                continue
            if cat and iid not in self.cats.get(cat, ()):
                continue
            if ramadan:
                # a Ramadan year tab: accept the Ramadan category slugs
                # (Ramdan-Series-2026, ramadan-2025…), the production year
                # and the row's own tags — whichever the catalog carries
                if not self._is_ramadan(d, ramadan_year):
                    continue
            if year and not (ramadan and ramadan_year is not None):
                if str(d.get("year") or "") != str(year):
                    continue
            if genre and genre not in (d.get("genres") or ""):
                continue
            if ql and ql not in ((d.get("title") or "") + " " + (d.get("base_title") or "")).lower():
                continue
            out.append(iid)
        return out

    def _is_ramadan(self, d, yr=None):
        iid = d["id"]
        cats = [c for c in self.cats if iid in self.cats[c] and
                ("ramadan" in c.lower() or "ramdan" in c.lower() or "1ramdan" in c.lower())]
        in_cat = bool(cats)
        in_txt = ("رمضان" in (d.get("title") or "")) or ("رمضان" in (d.get("genres") or ""))
        if not (in_cat or in_txt):
            return False
        if yr is not None:
            # a Ramadan category slug carries its own year (Ramdan-Series-2026)
            # and outranks a stale production year on the row
            slugs = []
            for c in cats:
                m = re.search(r"(20\d\d)", c)
                if m and RAMADAN_MIN_YEAR <= int(m.group(1)) <= RAMADAN_MAX_YEAR:
                    slugs.append(int(m.group(1)))
            if slugs:
                if str(yr) not in {str(x) for x in slugs}:
                    return False
            else:
                ok = any(str(yr) in c for c in cats)
                if not ok:
                    ok = str(yr) in (d.get("year") or "")
                if not ok:
                    return False
        return True

    def query(self, kind=None, source=None, cat=None, q=None, limit=60, offset=0,
              sort="new", include_hidden=False):
        ids = self._base_query(kind=kind, source=source, cat=cat, q=q,
                               include_hidden=include_hidden)
        ids = self._sorted(ids, sort)
        return [self.items[i] for i in ids[offset:offset + limit]]

    def browse(self, kind=None, source=None, cat=None, q=None, year=None, genre=None,
               ramadan=False, ramadan_year=None, sort="new", limit=60, offset=0,
               include_hidden=False):
        # Retired platforms (shofha) stay in the cloud shard but never surface
        # publicly: resolve to an active platform or nothing, even for an
        # explicit ?source=shofha from a stale link.
        act = self.ACTIVE_SOURCES
        if source == "all":
            source = None
        if source and source not in act:
            return [], 0
        # A Ramadan year bucket (tab click) must not also apply `year` as a
        # production-year filter: the bucket already resolves via the
        # category slug, the same way _is_ramadan() does.
        if ramadan_year is None and ramadan and year and str(year).isdigit():
            ramadan_year = year
        _byear = None if (ramadan and ramadan_year is not None) else year
        ids = self._base_query(kind=kind, source=source, cat=cat, q=q, year=_byear,
                               genre=genre, ramadan=ramadan, ramadan_year=ramadan_year,
                               include_hidden=include_hidden)
        ids = [i for i in ids if self.items[i].get("source") in act]
        ids = self._sorted(ids, sort)
        return [self.items[i] for i in ids[offset:offset + limit]], len(ids)

    def facets(self, kind=None, source=None, cat=None, q=None, ramadan=False,
               year=None, genre=None, include_hidden=False, ramadan_year=None):
        # facet counts always honour the active-source filter (include_hidden
        # is kept as an accepted kwarg for older callers)
        _act = self.ACTIVE_SOURCES
        tab_mode = bool(ramadan and not year and not genre)
        if tab_mode:
            # the Ramadan year tabs need the per-year pool, not the single
            # year that is currently selected, so the year box stays out
            ids = set(self._base_query(kind=kind, source=source, cat=cat, q=q,
                                       ramadan=True, genre=None))
        else:
            # when a Ramadan year is selected (ramadan_year), `year` must not
            # be applied as a production-year filter: the bucket already
            # resolves through the category slug, the same way browse() does
            _ry = ramadan_year or (year if ramadan else None)
            ids = set(self._base_query(kind=kind, source=source, cat=cat, q=q,
                                       ramadan=ramadan,
                                       year=None if (ramadan and _ry is not None) else year,
                                       genre=genre, ramadan_year=_ry))
        ids = {i for i in ids if self.items[i].get("source") in _act}
        years, ysrcs, genres, sources, kinds = {}, {}, {}, {}, {}
        for iid in ids:
            d = self.items[iid]
            y = str(d.get("year") or "")
            if y.isdigit() and 1900 <= int(y) <= 2100:
                years[y] = years.get(y, 0) + 1
            if ramadan:
                # per-year tabs, same logic as ramadan_years() but scoped to
                # the current kind/source/query. The category slug wins;
                # rows without one count for their production year (the same
                # fallback _is_ramadan() uses) so the tab counts add up to the
                # unfiltered Ramadan total.
                yy = None
                for c in self._ramadan_cats_of(iid):
                    m = re.search(r"(20\d\d)", c)
                    if m and RAMADAN_MIN_YEAR <= int(m.group(1)) <= RAMADAN_MAX_YEAR:
                        yy = int(m.group(1))
                        break
                if yy is None:
                    ty = str(d.get("year") or "")
                    if ty.isdigit() and RAMADAN_MIN_YEAR <= int(ty) <= RAMADAN_MAX_YEAR:
                        yy = int(ty)
                if yy is not None:
                    ysrcs.setdefault(yy, set()).add(iid)
            sources[d["source"]] = sources.get(d["source"], 0) + 1
            kinds[d["kind"]] = kinds.get(d["kind"], 0) + 1
            for g in re.split(r"[,،/|]", d.get("genres") or ""):
                g = g.strip()
                if g:
                    genres[g] = genres.get(g, 0) + 1
        if tab_mode:
            years = {str(k): len(v) for k, v in ysrcs.items()}
            # tab counts must match what browse(ramadan_year=...) returns:
            # derive each bucket from the same _is_ramadan() rule (slug year
            # for slugged rows, production year for untagged rows).
            tab_years = {}
            for y_k in list(years):
                tb = set(self._base_query(kind=kind, source=source, cat=cat, q=q,
                                          ramadan=True, ramadan_year=y_k))
                tb = {i for i in tb if self.items[i].get("source") in _act}
                if tb:
                    tab_years[y_k] = len(tb)
            years = tab_years
        years = {y: n for y, n in years.items()
                 if y.isdigit() and 1900 <= int(y) <= 2100}
        return {"years": years, "genres": genres, "sources": sources, "kinds": kinds}

    def _ramadan_cats_of(self, iid):
        out = []
        for c, ids in self.cats.items():
            cl = c.lower()
            if ("ramadan" in cl or "ramdan" in cl or "1ramdan" in cl) and iid in ids:
                out.append(c)
        return out

    def ramadan_years(self):
        self.load()
        out = {}
        for cat, ids in self.cats.items():
            cl = cat.lower()
            if "ramadan" in cl or "ramdan" in cl or "1ramdan" in cl:
                m = re.search(r"(20\d\d)", cat)
                if not m:
                    continue
                y = int(m.group(1))
                if not (RAMADAN_MIN_YEAR <= y <= RAMADAN_MAX_YEAR):
                    continue
                bucket = out.setdefault(y, {})
                for iid in ids:
                    d = self.items.get(iid)
                    if d and d.get("source") in self.ACTIVE_SOURCES:
                        srcs = bucket.setdefault(d["source"], set())
                        srcs.add(iid)
        # each platform counted once per year even when it has several Ramadan
        # categories (Ramadan-Series-2026 + Ramdan-Series-2026)
        return sorted((y, {s: len(ids) for s, ids in srcs.items()})
                      for y, srcs in out.items())

    def counts_by_cats(self, cat_prefix=""):
        self.load()
        out = {}
        for cat, ids in self.cats.items():
            if cat_prefix and not cat.startswith(cat_prefix):
                continue
            out[cat] = sum(1 for iid in ids
                           if (self.items.get(iid) or {}).get("source") in self.ACTIVE_SOURCES)
        return out

    def counts(self, kind=None, source=None):
        self.load()
        n = 0
        if source and source not in self.ACTIVE_SOURCES:
            return 0
        for d in self.items.values():
            if not self._visible(d):
                continue
            if d.get("source") not in self.ACTIVE_SOURCES:
                continue
            if kind and d.get("kind") != kind:
                continue
            if source and d.get("source") != source:
                continue
            n += 1
        return n

    def siblings(self, base_title, item_id, fam=""):
        ids = [i for i in self._base_ids(base_title) if i != item_id]
        return [self.items[i] for i in ids[:20]]

    def family_canon(self, fam):
        self.load()
        if not fam:
            return ""
        for iid, d in self.items.items():
            if d.get("family") == fam and self._visible(d) and d.get("kind") == "series":
                return iid
        return ""

    def get_stream(self, key, ttl=1800):
        self.load()
        d = self.streams.get(key)
        if not d:
            return None
        if ttl and d.get("created") and time.time() - d["created"] > ttl:
            return None
        return dict(d)

    def streams_like(self, prefix):
        self.load()
        return [dict(v) for k, v in self.streams.items() if k.startswith(prefix)]


_cloud = None
_cloud_lock = threading.Lock()


def cloud():
    global _cloud
    if _cloud is None:
        with _cloud_lock:
            if _cloud is None:
                c = _CloudCatalog()
                c.load()
                _cloud = c
    return _cloud


# ============================================================ overlay (cloud)
def _overlay():
    """Per-instance writable SQLite in /tmp for writes in cloud mode."""
    c = getattr(_local, "overlay", None)
    if c is not None:
        return c
    path = os.path.join(_cloud_dir(), "overlay.db")
    c = sqlite3.connect(path, timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout=30000")
    c.executescript(SCHEMA)
    # seed meta from the bundle so breaker state / status survive cold starts
    try:
        meta = cloud().meta
        for k, v in meta.items():
            row = c.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
            if row is None:
                c.execute("INSERT INTO meta (k,v) VALUES (?,?)", (k, v))
        c.commit()
    except Exception:  # noqa: BLE001
        pass
    _local.overlay = c
    return c


# No-op write helpers keep the cloud path cheap: the catalogue is read-only.
def _noop(*args, **kwargs):
    return 0


def add_progress(ep_id, item_id, pos, dur):
    """Local indexer/worker hook (cloud has no shared progress store)."""
    if is_cloud():
        return
    save_progress(ep_id, item_id, pos, dur)


# Placeholders overridden below when the cloud backend is detected; the real
# implementations are always bound at import time after the functions exist.
def _noop_cats(*args, **kwargs):
    return 0


# Local real implementations (kept below the cloud stubs for compatibility).
def _local_upsert_episodes(item_id, source, eps):
    c = _local_conn()
    n = 0
    for e in eps:
        row = {
            "id": e.get("id"), "item_id": item_id, "source": e.get("source") or source,
            "season": e.get("season") or 1, "num": e.get("num") or 0,
            "title": e.get("title") or "", "poster": e.get("poster") or "",
            "url": e.get("url") or "", "duration": e.get("duration") or "",
            "ord": e.get("ord") or 0, "qualities": e.get("qualities") or "",
        }
        if not row["id"]:
            continue
        c.execute(
            "INSERT OR REPLACE INTO episodes (id,item_id,source,season,num,title,poster,"
            "url,duration,ord,qualities) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (row["id"], row["item_id"], row["source"], row["season"], row["num"],
             row["title"], row["poster"], row["url"], row["duration"], row["ord"],
             row["qualities"]))
        n += 1
    c.commit()
    return n


# Local-only helpers referenced by catalog.py/indexer.py under the public names.
def ensure_local_tables():
    if not is_cloud():
        _local_conn().executescript(SCHEMA)


# ============================================================ local backend
def _local_conn():
    c = getattr(_local, "conn", None)
    if c is None:
        os.makedirs(DATA, exist_ok=True)
        c = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA busy_timeout=30000")
        _local.conn = c
    return c


def conn():
    """Raw sqlite connection: overlay in cloud mode, real DB locally."""
    if is_cloud():
        return _overlay()
    return _local_conn()


def init():
    global _cloud
    if is_cloud():
        c = _overlay()
        c.commit()
        return
    with _lock:
        c = _local_conn()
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
    """Local-only: make one series family = 1 canonical card + hidden season pages."""
    if not fam:
        return
    members = c.execute(
        "SELECT * FROM items WHERE family=? AND kind='series' ORDER BY season, id",
        (fam,)).fetchall()
    if not members:
        return
    best = max(members, key=_mem_weight)
    for m in members:
        if m["id"] == best["id"]:
            continue
        if m["canonical"]:
            c.execute("UPDATE items SET canonical=0, hidden=1 WHERE id=?", (m["id"],))
        rows = c.execute("SELECT * FROM episodes WHERE item_id=?", (m["id"],)).fetchall()
        for e in rows:
            eid = e["id"].replace(m["id"], best["id"], 1)
            if eid != e["id"]:
                try:
                    c.execute(
                        "INSERT OR IGNORE INTO episodes (id,item_id,source,season,num,title,"
                        "poster,url,duration,ord,qualities) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (eid, best["id"], e["source"], e["season"], e["num"], e["title"],
                         e["poster"], e["url"], e["duration"], e["ord"], e["qualities"]))
                    c.execute("DELETE FROM episodes WHERE id=?", (e["id"],))
                except Exception:  # noqa: BLE001
                    pass
    c.execute("UPDATE items SET canonical=1, hidden=0 WHERE id=?", (best["id"],))


# Categories that never belong in the movie/series hubs (TV programs, plays).
JUNK_CATS = ("laroza:tv-programs12", "laroza:masrh-5")
_EP_TITLE_RE = re.compile(
    r"(?:ال)?حلقة\s*(?:[\d٠-٩]|ال[أا]?ول[ىي]|الثانية|الثالثة|الرابعة|الخامسة|السادسة"
    r"|السابعة|الثامنة|التاسعة|العاشرة|الحادية|الثانية\s*عشر|عشر)")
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
    if is_cloud():
        return 0
    with _lock:
        c = _local_conn()
        n = _hide_junk_c(c)
        if n:
            c.commit()
            _sidx["dirty"] = True
    return n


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


# ------------------------------------------------------------ upserts (local)
def upsert_items(items, cat=None, touch=True, mark_new=None):
    """Insert/update many catalog rows in one transaction (fast bulk crawl path).

    mark_new: only fresh-listing crawls (default: = touch) stamp `added` so
    notifications fire for real new releases, never for backfill/live search.
    Cloud mode: no-op (catalogue is read-only).
    """
    if is_cloud():
        return 0
    items = [it for it in (items or []) if it.get("id") and not _is_junk_item(it)]
    if not items:
        return 0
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
            for er in _local_conn().execute(q0, chunk).fetchall():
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
            for sr in _local_conn().execute(q, srcs).fetchall():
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
        return 0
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
        c = _local_conn()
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
        if any(cr[1] in JUNK_CATS for cr in cat_rows):
            c.execute("UPDATE items SET hidden=1 WHERE id IN (SELECT item_id FROM cats WHERE cat IN (?,?))",
                      JUNK_CATS)
        for fam in fams:
            _reconcile_family(c, fam)
        c.commit()
        _sidx["dirty"] = True
    return len(rows)


def get_item(item_id):
    if is_cloud():
        return cloud().get_item(item_id)
    with _lock:
        return _row(_local_conn().execute(
            "SELECT * FROM items WHERE id=?", (item_id,)).fetchone())


def canonical_of(item_id):
    """If item is a hidden season page, return its canonical item row."""
    it = get_item(item_id)
    if not it or it["kind"] != "series" or it.get("canonical") or not it.get("family"):
        return it
    if is_cloud():
        cc = cloud()
        for d in cc.items.values():
            if d.get("family") == it["family"] and d.get("canonical") == 1 \
                    and d.get("kind") == "series":
                return dict(d)
        return it
    with _lock:
        r = _local_conn().execute(
            "SELECT * FROM items WHERE family=? AND canonical=1 AND kind='series' LIMIT 1",
            (it["family"],)).fetchone()
    return (_row(r) or it)


def reconcile_families(fams):
    """Local-only: fold season pages into their canonical card."""
    if is_cloud():
        return
    with _lock:
        c = _local_conn()
        for fam in fams or ():
            _reconcile_family(c, fam)
        c.commit()


def add_cats(item_id, cats):
    """Local-only: attach extra hub categories to an item."""
    if is_cloud() or not cats:
        return
    with _lock:
        c = _local_conn()
        for cat in cats:
            try:
                c.execute("INSERT OR IGNORE INTO cats (item_id, cat) VALUES (?,?)",
                          (item_id, cat))
            except Exception:  # noqa: BLE001
                pass
        c.commit()


def upsert_episodes(item_id, source, eps):
    """Local-only: store scraped episodes for an item (signature: id, source, eps)."""
    if is_cloud() or not eps:
        return 0
    with _lock:
        c = _local_conn()
        n = 0
        for e in eps:
            row = {
                "id": e.get("id"),
                "item_id": item_id,
                "source": e.get("source") or source,
                "season": e.get("season") or 1,
                "num": e.get("num") or 0,
                "title": e.get("title") or "",
                "poster": e.get("poster") or "",
                "url": e.get("url") or "",
                "duration": e.get("duration") or "",
                "ord": e.get("ord") or 0,
                "qualities": e.get("qualities") or "",
            }
            if not row["id"]:
                continue
            c.execute(
                "INSERT OR REPLACE INTO episodes (id,item_id,source,season,num,title,poster,"
                "url,duration,ord,qualities) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (row["id"], row["item_id"], row["source"], row["season"], row["num"],
                 row["title"], row["poster"], row["url"], row["duration"], row["ord"],
                 row["qualities"]))
            n += 1
        c.commit()
        _sidx["dirty"] = True
        return n


def upsert_episodes_bulk(pairs):
    """Local-only: store episodes for many items in one transaction.

    ``pairs`` is an iterable of ``(item_id, source, eps)`` exactly like
    :func:`upsert_episodes`, batched so a full crawl does not commit per show.
    """
    if is_cloud() or not pairs:
        return 0
    with _lock:
        c = _local_conn()
        n = 0
        for item_id, source, eps in pairs:
            for e in eps or ():
                row = {
                    "id": e.get("id"),
                    "item_id": item_id,
                    "source": e.get("source") or source,
                    "season": e.get("season") or 1,
                    "num": e.get("num") or 0,
                    "title": e.get("title") or "",
                    "poster": e.get("poster") or "",
                    "url": e.get("url") or "",
                    "duration": e.get("duration") or "",
                    "ord": e.get("ord") or 0,
                    "qualities": e.get("qualities") or "",
                }
                if not row["id"]:
                    continue
                c.execute(
                    "INSERT OR REPLACE INTO episodes (id,item_id,source,season,num,title,poster,"
                    "url,duration,ord,qualities) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (row["id"], row["item_id"], row["source"], row["season"], row["num"],
                     row["title"], row["poster"], row["url"], row["duration"], row["ord"],
                     row["qualities"]))
                n += 1
        c.commit()
        _sidx["dirty"] = True
        return n


def add_warm_ping(key):
    if is_cloud():
        return
    with _lock:
        c = _local_conn()
        try:
            c.execute("INSERT OR REPLACE INTO warm_pings (item_id, ts) VALUES (?,?)",
                      (key, time.time()))
            c.commit()
        except Exception:  # noqa: BLE001
            pass


def family_canon(fam):
    if not fam:
        return ""
    if is_cloud():
        return cloud().family_canon(fam)
    with _lock:
        r = _local_conn().execute(
            "SELECT id FROM items WHERE family=? AND canonical=1 AND kind='series' LIMIT 1",
            (fam,)).fetchone()
    return r["id"] if r else ""


def family(fam):
    if not fam:
        return []
    if is_cloud():
        return [dict(d) for d in cloud().items.values()
                if d.get("family") == fam and d.get("kind") == "series"
                and not d.get("canonical")]
    with _lock:
        rows = _local_conn().execute(
            "SELECT * FROM items WHERE family=? AND kind='series' AND canonical=0 ORDER BY season, id",
            (fam,)).fetchall()
    return [dict(r) for r in rows]


def episodes(item_id, season=None):
    if is_cloud():
        return cloud().episodes_for(item_id, season)
    with _lock:
        if season is None:
            rows = _local_conn().execute(
                "SELECT * FROM episodes WHERE item_id=? ORDER BY season, ord, num", (item_id,)
            ).fetchall()
        else:
            rows = _local_conn().execute(
                "SELECT * FROM episodes WHERE item_id=? AND season=? ORDER BY ord, num",
                (item_id, season)).fetchall()
    return [dict(r) for r in rows]


def get_episode(ep_id):
    if is_cloud():
        return cloud().get_episode(ep_id)
    with _lock:
        r = _local_conn().execute("SELECT * FROM episodes WHERE id=?", (ep_id,)).fetchone()
    return _row(r)


def seasons(item_id):
    if is_cloud():
        return cloud().seasons(item_id)
    with _lock:
        rows = _local_conn().execute(
            "SELECT season, COUNT(*) n FROM episodes WHERE item_id=? GROUP BY season ORDER BY season",
            (item_id,)).fetchall()
    return [{"season": r["season"], "n": r["n"]} for r in rows]


def siblings(base_title, item_id, fam=""):
    if is_cloud():
        return cloud().siblings(base_title, item_id, fam)
    if not base_title:
        return []
    with _lock:
        rows = _local_conn().execute(
            """SELECT * FROM items WHERE kind='series' AND canonical=1 AND base_title=? AND id<>?
                 AND (?='' OR family<>?)
               ORDER BY season, year DESC LIMIT 20""",
            (base_title, item_id, fam, fam)).fetchall()
    return [dict(r) for r in rows]


def query(kind=None, source=None, cat=None, q=None, limit=60, offset=0, sort="new",
          include_hidden=False):
    if is_cloud():
        return cloud().query(kind=kind, source=source, cat=cat, q=q, limit=limit,
                             offset=offset, sort=sort, include_hidden=include_hidden)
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
        rows = _local_conn().execute(" ".join(sql), args).fetchall()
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
_RAMADAN_IDS = "(SELECT item_id FROM cats WHERE " + _RAMADAN_CAT_WHERE + ")"
_RAMADAN_SQL = (
    "(i.id IN " + _RAMADAN_IDS + " OR i.genres LIKE '%رمضان%' OR i.title LIKE '%رمضان%'"
    " OR i.base_title LIKE '%رمضان%')"
)
_RAMADAN_DATED_IDS = ("(SELECT item_id FROM cats WHERE " + _RAMADAN_CAT_WHERE +
                      " AND cat LIKE ?)")


def browse(kind=None, source=None, cat=None, q=None, year=None, genre=None, ramadan=False,
           ramadan_year=None, sort="new", limit=60, offset=0, include_hidden=False):
    """Filtered catalogue page + total count (movies/series hubs)."""
    # Accepted sources are active platforms only; retired platforms (shofha)
    # stay in the data files but never surface in public browse.
    if source and source not in _CloudCatalog.ACTIVE_SOURCES:
        return [], 0
    if is_cloud():
        return cloud().browse(kind=kind, source=source, cat=cat, q=q, year=year,
                              genre=genre, ramadan=ramadan, ramadan_year=ramadan_year,
                              sort=sort, limit=limit, offset=offset,
                              include_hidden=include_hidden)
    where, args = _filters(kind=kind, source=source, cat=cat, q=q, year=year,
                           genre=genre, ramadan=ramadan, ramadan_year=ramadan_year,
                           include_hidden=include_hidden)
    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    order = SORTS.get(sort, SORTS["new"])
    with _lock:
        c = _local_conn()
        total = c.execute("SELECT COUNT(*) n FROM items i" + wsql, args).fetchone()["n"]
        rows = c.execute(
            "SELECT i.* FROM items i" + wsql + " ORDER BY " + order + " LIMIT ? OFFSET ?",
            args + [int(limit), int(offset)]).fetchall()
    return [dict(r) for r in rows], int(total)


def browse_ids(kind=None, source=None, cat=None, q=None, year=None, genre=None,
               ramadan=False, ramadan_year=None, sort="new", limit=60, offset=0,
               include_hidden=False):
    """Like browse() but returns only the id list (used by some hubs)."""
    rows, _ = browse(kind=kind, source=source, cat=cat, q=q, year=year, genre=genre,
                     ramadan=ramadan, ramadan_year=ramadan_year, sort=sort,
                     limit=limit, offset=offset, include_hidden=include_hidden)
    return [r["id"] for r in rows]


def _filters(kind=None, source=None, cat=None, q=None, year=None, genre=None,
             ramadan=False, ramadan_year=None, include_hidden=False):
    where, args = [], []
    # Retired platforms (shofha) never surface in public search, browse or
    # facet counts; explicit requests for one are refused by the callers.
    where.append("i.source IN ('ddr','akwam','laroza','myseed')")
    if cat:
        where.append("i.id IN (SELECT item_id FROM cats WHERE cat=?)")
        args.append(cat)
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
        where.append("(i.title LIKE ? OR i.base_title LIKE ?)")
        args += ["%" + q + "%", "%" + q + "%"]
    if year and not ramadan:
        where.append("i.year=?")
        args.append(str(year))
    if genre:
        where.append("(i.genres LIKE ? OR i.genres LIKE ?)")
        args += [genre, "%" + genre + "%"]
    if ramadan:
        if ramadan_year is None:
            where.append(_RAMADAN_SQL)
        else:
            # a Ramadan category slug carries its own year, so the year is
            # read from cats (45 days like رمضان 2026 are listed under 2026)
            where.append("(i.id IN (SELECT cs.item_id FROM cats cs WHERE (" +
                         _ramadan_cats_sql("cs") + ") AND cs.cat LIKE ?) OR "
                         "(i.year=? AND (i.genres LIKE ? OR i.title LIKE ? "
                         "OR i.base_title LIKE ?)))")
            args += ["%" + str(ramadan_year) + "%", str(ramadan_year),
                     "%رمضان%", "%رمضان%", "%رمضان%"]
    return where, args


def facets(kind=None, source=None, cat=None, q=None, ramadan=False, year=None, genre=None,
           ramadan_year=None):
    """Facet counts for the hub filter bars."""
    if is_cloud():
        f = cloud().facets(kind=kind, source=source, cat=cat, q=q, ramadan=ramadan,
                           year=year, genre=genre, ramadan_year=ramadan_year)
        if f is not None:
            if ramadan and (ramadan_year or year):
                # `sources` for a Ramadan year bucket must count the same rows
                # browse() returns: the CloudCatalog facet keeps the production
                # year on the year bucket while browse() resolves it via the
                # category slug, so recount here from the browsing pool.
                act = _CloudCatalog.ACTIVE_SOURCES
                ids = set(cloud()._base_query(kind=kind, source=source, cat=cat, q=q, year=None,
                                              genre=genre, ramadan=True,
                                              ramadan_year=str(ramadan_year or year)))
                srcs = {}
                for iid in ids:
                    d = cloud().items.get(iid) or {}
                    if d.get("source") in act:
                        srcs[d["source"]] = srcs.get(d["source"], 0) + 1
                f["sources"] = srcs
            f["sources"] = {k: v for k, v in (f.get("sources") or {}).items()
                            if source or k in _CloudCatalog.ACTIVE_SOURCES}
            return f
    if ramadan and year and not ramadan_year and str(year).isdigit():
        ramadan_year = year
    where, args = _filters(kind=kind, source=source, cat=cat, q=q,
                           year=None if ramadan else year, genre=None,
                           ramadan=ramadan, ramadan_year=ramadan_year)
    ram_tabs = ramadan and not (year or genre)
    if year and not ramadan:
        where.append("i.year=?")
        args.append(str(year))
    elif year and ramadan and ramadan_year is None:
        # year picked inside Ramadan without an explicit ramadan_year:
        # count with the category-slug year logic
        where.append("(i.id IN (SELECT cs.item_id FROM cats cs WHERE (" + _ramadan_cats_sql("cs") +
                     ") AND cs.cat LIKE ?) OR (i.year=? AND (i.genres LIKE ? OR i.title LIKE ? "
                     "OR i.base_title LIKE ?)))")
        args += ["%" + str(year) + "%", str(year), "%رمضان%", "%رمضان%", "%رمضان%"]
    if genre:
        where.append("(i.genres LIKE ? OR i.genres LIKE ?)")
        args += [genre, "%" + genre + "%"]
    ram_tabs = ramadan and not (year or genre)
    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    with _lock:
        c = _local_conn()
        years = {str(r["year"]): r["n"] for r in c.execute(
            "SELECT i.year AS year, COUNT(*) n FROM items i" + wsql +
            " AND i.year<>'' GROUP BY i.year ORDER BY i.year DESC", args)
            if r["year"] and str(r["year"]).isdigit()
            and 1900 <= int(str(r["year"])) <= 2100}
        srcs = {r["source"]: r["n"] for r in c.execute(
            "SELECT i.source AS source, COUNT(*) n FROM items i" + wsql +
            " GROUP BY i.source", args)}
        kinds = {r["kind"]: r["n"] for r in c.execute(
            "SELECT i.kind AS kind, COUNT(*) n FROM items i" + wsql +
            " GROUP BY i.kind", args)}
        genres = {}
        for r in c.execute("SELECT i.genres AS g FROM items i" + wsql, args):
            for g in re.split(r"[,،/|]", r["g"] or ""):
                g = g.strip()
                if g:
                    genres[g] = genres.get(g, 0) + 1
        if ram_tabs:
            # year tabs while browsing Ramadan: the category slug carries the
            # season year, so keep count(*) with the slug LIKE filter
            where_t, args_t = _filters(kind=kind, source=source, cat=cat, q=q, ramadan=True)
            wt = (" WHERE " + " AND ".join(where_t)) if where_t else ""
            tab = {}
            rows_t = c.execute(
                "SELECT cs.cat AS cat, i.id AS iid FROM cats cs JOIN items i ON i.id=cs.item_id " +
                wt + " AND " + _ramadan_cats_sql("cs"), args_t).fetchall()
            seen_t = {}
            for r in rows_t:
                m = re.search(r"(20\d\d)", r["cat"] or "")
                if not m:
                    continue
                yy = int(m.group(1))
                if RAMADAN_MIN_YEAR <= yy <= RAMADAN_MAX_YEAR:
                    seen_t.setdefault(yy, set()).add(r["iid"])
            tab = {str(y): len(v) for y, v in seen_t.items()}
            years = tab
    return {"years": years, "genres": genres, "sources": srcs, "kinds": kinds}


def _ramadan_cats_sql(alias="cs"):
    """SQL fragment matching Ramadan category slugs (case-insensitive)."""
    return ("(lower(%(a)s.cat) LIKE '%%ramadan%%' OR lower(%(a)s.cat) LIKE '%%ramdan%%' "
            "OR lower(%(a)s.cat) LIKE '%%1ramdan%%' OR %(a)s.cat LIKE '%%رمضان%%')"
            % {"a": alias})


def ramadan_years():
    """[(year, {source: count})] of Ramadan seasons present in the catalogue."""
    if is_cloud():
        return cloud().ramadan_years()
    out = {}
    with _lock:
        c = _local_conn()
        rows = c.execute(
            "SELECT cs.cat AS cat, i.id AS item_id, i.source AS source "
            "FROM cats cs JOIN items i ON i.id=cs.item_id "
            "WHERE COALESCE(i.canonical,1)=1 AND COALESCE(i.hidden,0)=0 AND " +
            _ramadan_cats_sql("cs")).fetchall()
    seen = {}
    for r in rows:
        m = re.search(r"(20\d\d)", r["cat"] or "")
        if not m:
            continue
        y = int(m.group(1))
        if not (RAMADAN_MIN_YEAR <= y <= RAMADAN_MAX_YEAR):
            continue
        if r["source"] not in _CloudCatalog.ACTIVE_SOURCES:
            continue
        seen.setdefault(y, {}).setdefault(r["source"], set()).add(r["item_id"])
    for y, srcs in seen.items():
        out[y] = {s: len(ids) for s, ids in srcs.items()}
    return sorted(out.items())


def counts_by_cats(cat_prefix=""):
    if is_cloud():
        return cloud().counts_by_cats(cat_prefix)
    with _lock:
        c = _local_conn()
        if cat_prefix:
            rows = c.execute(
                "SELECT cat, COUNT(*) n FROM cats WHERE cat LIKE ? GROUP BY cat",
                (cat_prefix + "%",)).fetchall()
        else:
            rows = c.execute("SELECT cat, COUNT(*) n FROM cats GROUP BY cat").fetchall()
    return {r["cat"]: r["n"] for r in rows}


# ------------------------------------------------------------ search
_sidx = {"dirty": True, "rows": []}


def _search_index(force=False):
    """Inverted-ish list [(item_id, norm_text)] for the local DB."""
    if is_cloud():
        return []
    if _sidx.get("dirty") or force:
        with _lock:
            rows = _local_conn().execute(
                "SELECT id, title, base_title, genres FROM items WHERE canonical=1 AND COALESCE(hidden,0)=0"
            ).fetchall()
        _sidx["rows"] = [(r["id"], util.norm(" ".join(
            x for x in (r["title"], r["base_title"], r["genres"]) if x)))
            for r in rows]
        _sidx["dirty"] = False
    return _sidx["rows"]


def _search_core(q, limit=96, include_hidden=True):
    from . import util as _util
    if is_cloud():
        ids = cloud().search_ids(q, limit=limit)
        return [cloud().items[i] for i in ids]
    qn = _util.norm(q or "")
    if not qn:
        return []
    terms = qn.split()
    hits = []
    for iid, hay in _search_index():
        if all(t in hay for t in terms):
            hits.append(iid)
        if len(hits) >= limit * 4:
            break
    ids = ",".join("?" * len(hits))
    if not hits:
        return []
    with _lock:
        rows = _local_conn().execute(
            "SELECT * FROM items WHERE id IN (%s)"
            " AND source IN ('ddr','akwam','laroza','myseed') ORDER BY seen DESC LIMIT ?" % ids,
            hits + [limit]).fetchall()
    return [dict(r) for r in rows]


def search(q, limit=96, include_hidden=True):
    return _search_core(q, limit=limit, include_hidden=include_hidden)


def new_items(since, limit=30):
    if is_cloud():
        cl = cloud()
        out = [d for d in cl.items.values()
               if d.get("source") in _CloudCatalog.ACTIVE_SOURCES
               and float(d.get("added") or 0) > since]
        out.sort(key=lambda d: d.get("added") or 0, reverse=True)
        return out[:limit]
    with _lock:
        rows = _local_conn().execute(
            "SELECT * FROM items WHERE added>? AND source IN ('ddr','akwam','laroza','myseed')"
            " ORDER BY added DESC LIMIT ?",
            (since, limit)).fetchall()
    return [dict(r) for r in rows]


def count_new(since):
    if is_cloud():
        return sum(1 for d in cloud().items.values()
                   if d.get("source") in _CloudCatalog.ACTIVE_SOURCES
                   and float(d.get("added") or 0) > since)
    with _lock:
        r = _local_conn().execute(
            "SELECT COUNT(*) n FROM items WHERE added>?"
            " AND source IN ('ddr','akwam','laroza','myseed')", (since,)).fetchone()
    return int(r["n"])


def count(kind=None, source=None):
    if is_cloud():
        return cloud().counts(kind=kind, source=source)
    if source and source not in _CloudCatalog.ACTIVE_SOURCES:
        return 0  # retired platforms never count publicly
    sql = "SELECT COUNT(*) n FROM items WHERE canonical=1 AND COALESCE(hidden,0)=0"
    args = []
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    if source:
        sql += " AND source=?"
        args.append(source)
    else:
        sql += " AND source IN ('ddr','akwam','laroza','myseed')"
    with _lock:
        r = _local_conn().execute(sql, args).fetchone()
    return int(r["n"])


# ------------------------------------------------------------ streams (writes)
def put_stream(key, url, referer, kind, quality="", qualities=""):
    with _lock:
        c = conn()
        c.execute(
            "INSERT OR REPLACE INTO streams (key,url,referer,kind,quality,created,qualities) "
            "VALUES (?,?,?,?,?,?,?)",
            (key, url, referer, kind, quality, time.time(), qualities))
        c.commit()


def del_stream(key):
    with _lock:
        c = conn()
        c.execute("DELETE FROM streams WHERE key=?", (key,))
        c.commit()


def del_streams_like(prefix):
    with _lock:
        c = conn()
        c.execute("DELETE FROM streams WHERE key LIKE ?", (prefix + "%",))
        c.commit()


def _overlay_stream(key):
    """Fresh stream row written by this instance, if any (overlay wins)."""
    try:
        row = _overlay().execute("SELECT * FROM streams WHERE key=?", (key,)).fetchone()
        return dict(row) if row else None
    except Exception:  # noqa: BLE001
        return None


def _fresh_stream(d, ttl):
    if not d:
        return None
    if ttl and d.get("created") and time.time() - d["created"] > ttl:
        return None
    return dict(d)


def streams_like(prefix):
    if is_cloud():
        out = {r["key"]: r for r in cloud().streams_like(prefix) if r.get("key")}
        try:
            for r in _overlay().execute(
                    "SELECT * FROM streams WHERE key LIKE ?", (prefix + "%",)).fetchall():
                d = dict(r)
                if d.get("key"):
                    out[d["key"]] = d
        except Exception:  # noqa: BLE001
            pass
        return list(out.values())
    with _lock:
        rows = _local_conn().execute(
            "SELECT * FROM streams WHERE key LIKE ?", (prefix + "%",)).fetchall()
    return [dict(r) for r in rows]


def get_stream(key, ttl=1800):
    if is_cloud():
        hit = _overlay_stream(key)
        if hit is not None:
            return _fresh_stream(hit, ttl)
        return cloud().get_stream(key, ttl=ttl)
    with _lock:
        r = _local_conn().execute("SELECT * FROM streams WHERE key=?", (key,)).fetchone()
    if not r:
        return None
    if ttl and r["created"] and time.time() - r["created"] > ttl:
        return None
    return dict(r)


# ------------------------------------------------------------ ddr embed map
# vid -> player embed URL (1vid/vidspeeds). Scraped once locally and shipped as
# a lazy shard so cloud playback never touches the Cloudflare-challenged host.
_ddr_embed = None
_ddr_embed_lock = threading.Lock()


def ddr_embed_map():
    global _ddr_embed
    if _ddr_embed:
        return _ddr_embed
    with _ddr_embed_lock:
        if _ddr_embed:
            return _ddr_embed
        m = {}
        try:
            if is_cloud():
                raw = cloud()._fetch("ddr_embed.json.gz")
                if raw[:2] == b"\x1f\x8b":
                    raw = gzip.decompress(raw)
                m = json.loads(raw.decode("utf-8")) or {}
            else:
                rows = _local_conn().execute("SELECT vid, embed FROM ddr_embed").fetchall()
                m = {r["vid"]: r["embed"] for r in rows if r["embed"]}
        except Exception:  # noqa: BLE001
            m = {}
        # Only cache a non-empty map: an empty result (e.g. the shard had not
        # been published yet when this warm instance started) must be retried
        # on the next call instead of poisoning the instance for its lifetime.
        if m:
            _ddr_embed = m
        return m


def ddr_embed_get(vid):
    if not vid:
        return ""
    return (ddr_embed_map() or {}).get(vid, "") or ""


# ------------------------------------------------------------ progress
def save_progress(ep_id, item_id, pos, dur):
    with _lock:
        c = conn()
        c.execute(
            "INSERT OR REPLACE INTO progress (ep_id,item_id,pos,dur,updated) VALUES (?,?,?,?,?)",
            (ep_id, item_id, float(pos or 0), float(dur or 0), time.time()))
        c.commit()


def progress_for(ep_id):
    with _lock:
        c = conn()
        r = c.execute("SELECT * FROM progress WHERE ep_id=?", (ep_id,)).fetchone()
    return dict(r) if r else None


def continue_watching(limit=18):
    """Most recently watched episodes, newest first (per-user progress)."""
    with _lock:
        c = conn()
        rows = c.execute(
            "SELECT * FROM progress ORDER BY updated DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        ep = get_episode(d["ep_id"])
        if ep:
            d["episode"] = ep
        out.append(d)
    return out


def meta_get(k, default=None):
    if is_cloud():
        c = _overlay()
        r = c.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        if r is not None:
            return r["v"]
        v = cloud().meta.get(k)
        return v if v is not None else default
    with _lock:
        r = _local_conn().execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return r["v"] if r else default


def meta_set(k, v):
    with _lock:
        c = conn()
        c.execute("INSERT OR REPLACE INTO meta (k,v) VALUES (?,?)", (k, str(v)))
        c.commit()


def touch_item(item_id):
    """Bump seen/added for a newly discovered item (local indexer)."""
    if is_cloud():
        return
    with _lock:
        c = _local_conn()
        c.execute("UPDATE items SET added=? WHERE id=? AND (added IS NULL OR added=0)",
                  (time.time(), item_id))
        c.commit()
