"""Catalog services shared by HTTP handlers and the background warmer.

Everything that can be slow (scraping a detail page, resolving a stream)
lives here so the warmer can fill the caches ahead of clicks.
"""
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlparse

from . import db, health, net, prefix, util
from .sources import get as get_source

DETAIL_TTL = 6 * 3600
NOEPS_TTL = 900          # a series that genuinely has no episodes: re-check after 15m
FAIL_BACKOFF = 45        # a failed page fetch: don't hammer the source again right away
STREAM_TTL = 2100

# The home screen carries the *current* Ramadan season only; the full
# multi-year Ramadan catalogue lives in the Series filters (سنة + قسم: رمضان).
# Bump this when the next Ramadan season is indexed (2027 -> 2027).
RAMADAN_YEAR = "2026"

# Platforms that actually play (the four active ones). shofha is retired from
# the public catalogue: its cards stay in the cloud data but never surface in
# Home, browse or the UI.
ENABLED_SOURCES = ("ddr", "laroza", "akwam", "myseed")
RETIRED_SOURCES = ("shofha",)

# (title, category slug, sort, style) — keep in sync with /api/home
HOME_ROWS = [
    ("أحدث الإضافات", "__fresh__", "new", ""),
    ("الترندي المصري · الأكثر رواجًا", "__eg__", "hot", "wide"),
    ("رمضان " + RAMADAN_YEAR, "__ramadan__", "new", ""),
    ("أحدث المسلسلات", "__series_new__", "new", ""),
    ("أحدث الأفلام", "__movies_new__", "new", ""),
    ("مسلسلات عربية · دراما كافيه", "moslslat-arabia", "new", ""),
    ("أفلام عربي · دراما كافيه", "aflam-araby2", "new", ""),
    ("مسلسلات عربية · لاروزا", "laroza:arabic-series46", "new", ""),
    ("أفلام عربي · لاروزا", "laroza:arabic-movies35", "new", ""),
    ("أفلام أجنبي", "aflam-agnaby", "new", ""),
    ("أفلام هندي", "aflam-hindi", "new", ""),
    ("مسلسلات تركية", "moslslat-turkya", "new", ""),
    ("مسلسلات تركية · لاروزا", "laroza:turkish-3isk-seriess48", "new", ""),
    ("أنمي", "moslslat-anime", "new", ""),
    ("مدبلجة", "moslslat-modablaja", "new", ""),
    ("أفلام أجنبية · لاروزا", "laroza:all_movies_13", "new", ""),
    ("أفلام أنمي", "laroza:anime-movies-7", "new", ""),
    ("أفلام مدبلجة · لاروزا", "laroza:7-aflammdblgh", "new", ""),
]

# extra rows shown when the user filters the home screen to one platform
SOURCE_ROWS = {
    "ddr": [
        ("مسلسلات عربية", "moslslat-arabia"), ("أفلام عربي", "aflam-araby2"),
        ("أفلام أجنبي", "aflam-agnaby"), ("أفلام هندي", "aflam-hindi"),
        ("أفلام كرتون", "aflam-cartoon"), ("مسلسلات تركية", "moslslat-turkya"),
        ("مسلسلات مدبلجة", "moslslat-modablaja"), ("مسلسلات هندي", "moslslat-hindia"),
        ("مسلسلات أنمي", "moslslat-anime"), ("مسلسلات أجنبية", "moslslat-agnaby"),
    ],
    "laroza": [
        ("مسلسلات عربية", "laroza:arabic-series46"), ("أفلام عربي", "laroza:arabic-movies35"),
        ("مسلسلات تركية", "laroza:turkish-3isk-seriess48"),
        ("مسلسلات أجنبية", "laroza:english-series10"),
        ("مسلسلات هندية", "laroza:11indian-series"), ("مسلسلات آسيوية", "laroza:6-asya"),
        ("أفلام أجنبية", "laroza:all_movies_13"), ("أفلام هندية", "laroza:indian-movies9"),
        ("أفلام أنمي", "laroza:anime-movies-7"), ("أفلام مدبلجة", "laroza:7-aflammdblgh"),
        ("أفلام تركية", "laroza:8-aflam3isk"), ("أفلام آسيوية", "laroza:6-asian-movies"),
    ],
    "myseed": [
        ("مسلسلات عربية", "myseed:arabic-series"), ("مسلسلات تركية", "myseed:turkish-series"),
        ("مسلسلات أجنبية", "myseed:foreign-series"), ("مسلسلات كرتون وأنمي", "myseed:cartoon-series"),
        ("مسلسلات نتفليكس", "myseed:netflix-series"), ("مسلسلات كورية", "myseed:korean-series"),
        ("مسلسلات مدبلجة", "myseed:dubbed-series"), ("مسلسلات مصرية", "myseed:egyptian-series"),
        ("مسلسلات هندية", "myseed:indian-series"),
        ("أفلام عربية", "myseed:arabic-movies"), ("أفلام أجنبية", "myseed:foreign-movies"),
        ("أفلام هندية", "myseed:indian-movies"), ("أفلام أنيميشن", "myseed:animation-movies"),
        ("أفلام نتفليكس", "myseed:netflix-movies"), ("أفلام كلاسيكية", "myseed:classic-movies"),
        ("أفلام مدبلجة", "myseed:dubbed-movies"), ("أفلام آسيوية", "myseed:asian-movies"),
        ("أفلام تركية", "myseed:turkish-movies"),
    ],
    "akwam": [],
    "shofha": [
        ("مسلسلات عربية", "shofha:arabic-series"), ("مسلسلات مصرية", "shofha:egyptian-series"),
        ("مسلسلات خليجية", "shofha:khaliji-series"), ("مسلسلات تركية", "shofha:turkish-series"),
        ("مسلسلات أجنبية", "shofha:english-series"), ("مسلسلات آسيوية", "shofha:asian-series"),
        ("مسلسلات كورية", "shofha:korean-series"), ("مسلسلات مدبلجة", "shofha:dubbed-series"),
        ("أنمي", "shofha:anime-series"), ("رمضان", "shofha:ramadan-series"),
        ("أفلام عربي", "shofha:arabic-movies"), ("أفلام أجنبي", "shofha:english-movies"),
    ],
}

_detail_locks = {}
_resolve_locks = {}
_guard = threading.Lock()


def _lock_for(table, key):
    with _guard:
        lk = table.get(key)
        if lk is None:
            lk = threading.Lock()
            table[key] = lk
        return lk


def _ts(key):
    try:
        return float(db.meta_get(key, "0") or 0)
    except Exception:
        return 0.0


def _page_fresh(page_id, force=False):
    if force:
        return False
    ts = _ts("page_sync:" + page_id) or _ts("detail:" + page_id)
    return bool(ts) and (time.time() - ts) < DETAIL_TTL


def _page_failed(page_id):
    ts = _ts("detail_fail:" + page_id)
    return bool(ts) and (time.time() - ts) < FAIL_BACKOFF


def _mark_page(item_id, ok):
    now = time.time()
    if ok:
        db.meta_set("page_sync:" + item_id, now)
        db.meta_set("detail_fail:" + item_id, "0")
    else:
        db.meta_set("detail_fail:" + item_id, now)


def _fetch_page(it):
    """GET a detail page with the headers the item's source expects."""
    src = get_source(it["source"])
    t0 = time.time()
    try:
        r = net.get(it["url"], referer=getattr(src, "REFERER", None),
                    headers=getattr(src, "FETCH_HEADERS", None),
                    timeout=(4, 11), retries=1)
    except Exception as e:  # noqa: BLE001
        health.record(it["source"], False, int((time.time() - t0) * 1000), str(e)[:160])
        raise
    code = r.status_code
    if code in (403, 429) or code >= 500:
        health.record(it["source"], False, int((time.time() - t0) * 1000), "http %s" % code)
        raise RuntimeError("source http %s" % code)
    if code >= 400:
        # 404 etc: one item moved, the site itself is fine
        raise RuntimeError("item http %s" % code)
    health.record(it["source"], True, int((time.time() - t0) * 1000))
    if not r.encoding or r.encoding.lower() == "iso-8859-1":
        r.encoding = "utf-8"
    return r.text


def _scrape_member(canon, member, now):
    """Scrape one season page of a series family into the canonical item."""
    mid = member["id"]
    if _page_failed(mid):
        return 0
    try:
        src = get_source(member["source"])
        html = _fetch_page(member)
        _patch, eps = src.parse_detail(html, member)
        season = int(member.get("season") or 0) or 1
        ns = util.numeric_season(member.get("title") or "")
        if member["source"] != "laroza":
            for e in eps:
                if ns:
                    e["season"] = season
                elif season > 1 and int(e.get("season") or 1) == 1:
                    e["season"] = season
                elif not e.get("season"):
                    e["season"] = season
        if eps:
            db.upsert_episodes(canon["id"], member["source"], eps)
        db.meta_set("page_sync:" + mid, now)
        db.meta_set("detail:" + mid, now)
        db.meta_set("detail_fail:" + mid, "0")
        return len(eps)
    except Exception as e:  # noqa: BLE001
        db.meta_set("detail_fail:" + mid, now)
        try:
            db.meta_set("detail_err:" + mid, str(e)[:240])
        except Exception:
            pass
        return 0


def _scrape_own(it):
    """Canonical page fetch: metadata patch + own episodes."""
    src = get_source(it["source"])
    html = _fetch_page(it)
    patch, eps = src.parse_detail(html, it)
    sib_pages = patch.pop("_seasons", None) or []
    extra_cats = patch.pop("_cats", None) or []
    patch.pop("_work_type", None)
    patch.pop("_country", None)
    patch.pop("_cast", None)
    kind = it["kind"]
    season = int(it.get("season") or 0) or 1
    if kind == "series":
        # laroza series pages carry every season with per-episode season numbers
        # already parsed from the season tabs; never flatten them onto one number
        ns = util.numeric_season(it.get("title") or "") if it["source"] != "laroza" else None
        for e in eps:
            if ns:
                e["season"] = ns[1]
            elif not e.get("season"):
                e["season"] = season
    elif not eps:
        # single watch page (ddr movies / one-off videos): play the page itself
        suffix = it["id"].split(":", 2)[-1]
        ep_id = it["source"] + ":ep:" + suffix
        eps = [{
            "id": ep_id,
            "source": it["source"],
            "season": 1,
            "num": 1,
            "title": patch.get("title") or it["title"],
            "poster": patch.get("poster") or it.get("poster") or "",
            "url": it["url"],
            "duration": "",
        }]
    merged = dict(it)
    merged.update({k: v for k, v in patch.items() if v})
    merged["id"] = it["id"]
    merged["url"] = it["url"]
    merged["source"] = it["source"]
    merged["kind"] = it["kind"]
    merged["seen"] = it.get("seen") or 0  # keep the catalog order intact
    merged["canonical"] = it.get("canonical", 1)
    merged["family"] = it.get("family") or ""
    db.upsert_items([merged], touch=False)
    if extra_cats:
        try:
            db.add_cats(it["id"], extra_cats)
        except Exception:  # noqa: BLE001
            pass
    if kind == "series" and sib_pages:
        # "مواسم اخرى" links: register not-yet-known season pages of the same
        # family so one template gathers every season (reconcile will merge).
        known = {r["id"] for r in db.conn().execute(
            "SELECT id FROM items WHERE source=? AND kind='series' AND family=?",
            (it["source"], it.get("family") or "")).fetchall()}
        rows = []
        for sp in sib_pages:
            sid, surl, stitle = sp.get("id"), sp.get("url"), sp.get("title") or ""
            if not sid or not surl or sid in known or sid == it["id"]:
                continue
            fam = util.family_key(it["source"], stitle, "series")
            if not fam or fam != (it.get("family") or ""):
                continue  # never fold a dub/original variant into this family
            known.add(sid)
            rows.append({
                "id": sid, "source": it["source"], "kind": "series",
                "title": stitle, "base_title": util.base_title(stitle),
                "season": util.season_of(stitle) or 1,
                "poster": merged.get("poster") or "", "backdrop": merged.get("backdrop") or "",
                "year": merged.get("year") or "", "rating": float(merged.get("rating") or 0),
                "quality": merged.get("quality") or "", "ep_count": 0,
                "genres": merged.get("genres") or "", "plot": merged.get("plot") or "",
                "url": surl, "seen": float(it.get("seen") or 0) or time.time(),
            })
        if rows:
            db.upsert_items(rows, touch=False)
    if eps:
        db.upsert_episodes(it["id"], it["source"], eps)
    return len(eps)


def ensure_detail(item_id, force=False):
    """Return (item, episodes), scraping + caching the detail page when stale."""
    it = db.get_item(item_id)
    if not it:
        return None, []
    if it["kind"] == "series" and not it.get("canonical"):
        c = db.canonical_of(item_id)
        if c:
            it = c
    item_id = it["id"]
    key = "detail:" + item_id
    eps = db.episodes(item_id)
    try:
        if getattr(get_source(it["source"]), "SELF_CONTAINED", False):
            # fully pre-synced catalogue (MySeed): episodes + metadata live in
            # SQLite already, so opening or playing never hits the source page
            return it, eps
    except KeyError:
        pass
    last = _ts(key)
    now = time.time()

    def _fresh(episodes):
        ttl = DETAIL_TTL if episodes else NOEPS_TTL
        if not (bool(last) and now - last < ttl and (
                bool(episodes) or db.meta_get("detail_empty:" + item_id, "0") == "1")):
            return False
        # a season page may have joined the family after this detail was cached
        if it["kind"] == "series" and it.get("family"):
            for m in db.family(it["family"]):
                if not _page_fresh(m["id"], force) and not _page_failed(m["id"]):
                    return False
        return True

    if not force and _fresh(eps):
        return it, eps

    with _lock_for(_detail_locks, item_id):
        it = db.get_item(item_id) or it
        eps = db.episodes(item_id)
        last = _ts(key)
        now = time.time()
        if not force and _fresh(eps):
            return it, eps
        # failing page: short backoff instead of hammering the source
        if not force and not eps and _page_failed(item_id):
            return it, eps

        own_ok = _page_fresh(item_id, force)
        if own_ok:
            own_ok = bool(_ts("page_sync:" + item_id) or _ts(key))
        if not own_ok and not _page_failed(item_id):
            try:
                _scrape_own(it)
                _mark_page(item_id, True)
                own_ok = True
            except Exception as e:  # noqa: BLE001
                _mark_page(item_id, False)
                try:
                    db.meta_set("detail_err:" + item_id, str(e)[:240])
                except Exception:
                    pass
                own_ok = False

        if it["kind"] == "series" and it.get("family"):
            members = [m for m in db.family(it["family"]) if m["id"] != item_id]
            todo = [m for m in members if not _page_fresh(m["id"], force) and not _page_failed(m["id"])]
            if todo:
                workers = min(4, len(todo))
                with ThreadPoolExecutor(max_workers=workers) as ex:
                    list(ex.map(lambda m: _scrape_member(it, m, now), todo))

        if it["kind"] == "series" and it.get("family"):
            # fold any freshly registered members/episodes and refresh ep_count
            db.reconcile_families([it["family"]])
        eps = db.episodes(item_id)
        cur = db.get_item(item_id) or it
        if cur.get("kind") == "series" and not cur.get("canonical"):
            cur = db.canonical_of(item_id) or cur
            item_id = cur["id"]
        eps = db.episodes(item_id)
        if own_ok:
            db.meta_set("detail:" + item_id, now)
            db.meta_set("detail_empty:" + item_id, "0" if eps else "1")
        return cur, eps


# ------------------------------------------------------------------- streams
def _parse_json(raw, default):
    if not raw:
        return default
    if isinstance(raw, (list, dict)):
        return raw
    try:
        v = json.loads(raw)
        return v if v is not None else default
    except Exception:
        return default


def preferred_label(labels):
    """Default playback quality for MP4 multi-quality pages.

    akwam's 1080p MP4s are huge (~2 GB) and their CDN bursts can be slower than
    the opening bitrate, so 720p (when offered) is the smooth default; 1080p
    stays one tap away in the quality menu. Falls back to the highest offered.
    """
    labels = [l for l in (labels or []) if l]
    if len(labels) <= 1:
        return labels[0] if labels else ""
    if "720p" in labels:
        return "720p"
    nums = []
    for l in labels:
        m = re.match(r"^(\d{3,4})p$", l)
        if m:
            nums.append((int(m.group(1)), l))
    le = [x for x in nums if x[0] <= 720]
    if le:
        return max(le)[1]
    return labels[0]


def stream_qualities(st):
    """[{label}] available for a cached stream row."""
    if not st:
        return []
    q = _parse_json(st.get("qualities"), [])
    if not isinstance(q, list):
        return []
    return [x for x in q if isinstance(x, dict) and x.get("label")]


def stream_fresh(row, max_age=21600):
    """True when a cached stream row can still play: signed CDN tokens carry
    ``s=<epoch>&e=<seconds>`` in the query; unsigned rows fall back to age."""
    if not row or not row.get("url"):
        return False
    now = time.time()
    try:
        q = parse_qs(urlparse(row["url"]).query)
        if "s" in q and "e" in q:
            exp = int(q["s"][0]) + int(q["e"][0])
            if exp > now + 30:
                return True
            return False
    except Exception:  # noqa: BLE001
        pass
    try:
        created = float(row.get("created") or 0)
        return (not created) or (now - created <= max_age)
    except Exception:  # noqa: BLE001
        return False


def has_fresh_stream(ep_id):
    """Any cached row for this episode that is not expired (stale fallback)."""
    try:
        return any(stream_fresh(r) for r in db.streams_like(ep_id))
    except Exception:  # noqa: BLE001
        return False


def resolve_stream(ep, force=False, q=None, allow_stale=False):
    """Return cached stream row for an episode; resolves by requested quality.

    Streams are keyed ``ep_id`` (best/default quality) plus one row
    ``ep_id|label`` per direct quality variant, so a quality switch is a cache
    hit even after the page itself went stale. ``allow_stale`` accepts an
    expired cached row (last-resort fallback when the source is unreachable).
    """
    ep_id = ep["id"]
    qlabel = (q or "").strip()
    if qlabel in ("", "auto", "تلقائي"):
        qlabel = ""
    ttl = 10 ** 9 if allow_stale else STREAM_TTL

    def _hit():
        if allow_stale:
            rows = [r for r in db.streams_like(ep_id) if r.get("url")]
            fresh = [r for r in rows if stream_fresh(r)] or rows
            if qlabel:
                for r in fresh:
                    if r.get("key") == ep_id + "|" + qlabel:
                        return r
            for r in fresh:
                if r.get("key") == ep_id:
                    return r
            return fresh[0] if fresh else None
        if qlabel:
            row = db.get_stream(ep_id + "|" + qlabel, ttl=ttl)
            if row and row.get("url"):
                return row
        row = db.get_stream(ep_id, ttl=ttl)
        if row and row.get("url"):
            return row
        return None

    if not force:
        hit = _hit()
        if hit:
            return hit

    with _lock_for(_resolve_locks, ep_id):
        if not force:
            hit = _hit()
            if hit:
                return hit
        src = get_source(ep["source"])
        target = ep["url"]
        ep_quals = _parse_json(ep.get("qualities"), [])
        tab_pick = False
        if qlabel and isinstance(ep_quals, list) and ep_quals:
            m = next((x for x in ep_quals if isinstance(x, dict) and x.get("label") == qlabel), None)
            if m and m.get("url"):
                target = m["url"]
                tab_pick = True
        _t0 = time.time()
        try:
            res = src.resolve(target)
        except Exception as _e:  # noqa: BLE001
            health.record(ep["source"], False, int((time.time() - _t0) * 1000), str(_e)[:160])
            raise
        health.record(ep["source"], True, int((time.time() - _t0) * 1000))
        ref = res.get("referer", "")
        kind = res["kind"]
        variants = res.get("qualities") or []
        labels = [{"label": v["label"], "url": v.get("url", "")}
                  for v in variants if isinstance(v, dict) and v.get("label")]
        qjson = json.dumps(labels, ensure_ascii=False) if labels else ""
        best_label = preferred_label([v["label"] for v in labels])
        best_url = next((v["url"] for v in labels if v["label"] == best_label and v.get("url")),
                        res["url"])

        # signed CDN links rotate on re-resolve: carry warmed prefixes over to
        # the fresh URLs so playback/quality switches stay instant
        try:
            old_by_label, old_main_url = {}, ""
            for r in db.streams_like(ep_id):
                if not r.get("url"):
                    continue
                if r["key"] == ep_id:
                    old_main_url = r["url"]
                    for x in _parse_json(r.get("qualities"), []):
                        if isinstance(x, dict) and x.get("label") and x.get("url"):
                            old_by_label.setdefault(x["label"], x["url"])
                    if r.get("quality"):
                        old_by_label.setdefault(r["quality"], r["url"])
                else:
                    lbl = r["key"][len(ep_id) + 1:]
                    if lbl:
                        old_by_label[lbl] = r["url"]
            new_by_label = {v["label"]: v["url"] for v in labels if v.get("url")}
            for lbl, nu in new_by_label.items():
                ou = old_by_label.get(lbl)
                if ou and ou != nu:
                    prefix.remap(ou, nu)
            if not new_by_label and old_main_url and best_url != old_main_url:
                prefix.remap(old_main_url, best_url)
        except Exception:  # noqa: BLE001
            pass

        have_main = db.get_stream(ep_id, ttl=STREAM_TTL) is not None
        if not have_main or not qlabel:
            db.del_streams_like(ep_id + "|")
            db.put_stream(ep_id, best_url, ref, kind, quality=best_label, qualities=qjson)
        for v in labels:
            db.put_stream(ep_id + "|" + v["label"], v["url"], ref, kind,
                          quality=v["label"], qualities=qjson)
        if qlabel:
            got = db.get_stream(ep_id + "|" + qlabel, ttl=STREAM_TTL)
            if got:
                return got
            if tab_pick:
                return {"key": ep_id + "|" + qlabel, "url": res["url"], "referer": ref,
                        "kind": kind, "quality": qlabel, "qualities": qjson, "created": time.time()}
        main = db.get_stream(ep_id, ttl=STREAM_TTL)
        if main is None:
            main = {"key": ep_id, "url": best_url, "referer": ref, "kind": kind,
                    "quality": best_label, "qualities": qjson, "created": time.time()}
        return main


def browse_ids(per=16):
    """Newest + top-rated titles of both kinds: warm them beyond home rows."""
    ids, seen = [], set()

    def add(seq):
        for it in seq:
            i = it["id"]
            if i not in seen:
                seen.add(i)
                ids.append(i)

    for kind in ("series", "movie"):
        add(db.query(kind=kind, sort="new", limit=per))
        add(db.query(kind=kind, sort="rating", limit=per))
    return ids


def _same_title(a, b):
    na, nb = util.norm(a or ""), util.norm(b or "")
    if not na or not nb:
        return False
    if na == nb:
        return True
    if len(na) >= 4 and len(nb) >= 4 and (na in nb or nb in na):
        return len(min(na, nb, key=len)) >= 0.6 * len(max(na, nb, key=len))
    return False


def alt_episode(item, ep):
    """Find the same title (and same episode for series) on another platform.

    Used only when the requested source cannot resolve a stream, so playback
    falls through to a working mirror instead of a dead 404/502."""
    if not item or not ep:
        return None, None
    base = item.get("base_title") or util.base_title(item.get("title") or "")
    if not base:
        return None, None
    kind = item["kind"]
    if db.is_cloud():
        cc = db.cloud()
        rows = [dict(d) for d in cc.items.values()
                if d.get("canonical", 1) == 1 and not d.get("hidden")
                and d.get("kind") == kind and d.get("source") != item["source"]
                and (d.get("base_title") == base)]
        if not rows:
            rows = [dict(d) for d in cc.items.values()
                    if d.get("canonical", 1) == 1 and not d.get("hidden")
                    and d.get("kind") == kind and d.get("source") != item["source"]][:400]
        rows.sort(key=lambda r: -(r.get("ep_count") or 0))
    else:
        c = db.conn()
        rows = []
        try:
            # indexed lookup first (fast, exact), then a loose pass for titles whose
            # base_title was stored in slightly different shapes
            rows = [dict(r) for r in c.execute(
                "SELECT * FROM items WHERE canonical=1 AND COALESCE(hidden,0)=0 AND kind=? AND source<>? "
                "AND base_title=? ORDER BY ep_count DESC, seen DESC LIMIT 40",
                (kind, item["source"], base)).fetchall()]
            if not rows:
                rows = [dict(r) for r in c.execute(
                    "SELECT * FROM items WHERE canonical=1 AND COALESCE(hidden,0)=0 AND kind=? AND source<>? "
                    "ORDER BY ep_count DESC, seen DESC LIMIT 400", (kind, item["source"])).fetchall()]
        except Exception:
            return None, None
    cands = [r for r in rows
             if _same_title(base, r["base_title"] or util.base_title(r["title"] or ""))]
    if not cands:
        return None, None
    # prefer healthy mirrors, then titles whose year agrees, then the richest page
    iyear = str(item.get("year") or "")
    cands.sort(key=lambda r: (0 if health.usable(r["source"]) else 1,
                              0 if (iyear and str(r.get("year") or "") == iyear) else 1,
                              -(r.get("ep_count") or 0)))
    want_season = int(ep.get("season") or 1)
    want_num = int(ep.get("num") or 0)
    deadline = time.time() + 12.0
    tried = 0
    for cand in cands[:8]:
        if time.time() > deadline:
            break
        try:
            cid = cand["id"]
            eps = db.episodes(cid)
            if not eps:
                # a title whose source is down would only burn the budget
                if not health.usable(cand["source"]):
                    continue
                tried += 1
                _it, eps = ensure_detail(cid)
            if not eps:
                continue
            if kind == "movie":
                return cand, eps[0]
            if want_num <= 0:
                continue
            pick = next((e for e in eps if int(e.get("num") or 0) == want_num
                         and int(e.get("season") or 1) == want_season), None)
            if pick is None:
                # single-season mirrors: season tabs may be flattened there
                seasons = {int(e.get("season") or 1) for e in eps}
                if len(seasons) <= 1 and want_season == 1:
                    pick = next((e for e in eps if int(e.get("num") or 0) == want_num), None)
            if pick is not None:
                return db.get_item(cid) or cand, pick
        except Exception:  # noqa: BLE001
            continue
    return None, None


def _interleave(lists, limit):
    out, seen = [], set()
    idx = [0] * len(lists)
    while len(out) < limit:
        moved = False
        for n, lst in enumerate(lists):
            while idx[n] < len(lst):
                it = lst[idx[n]]
                idx[n] += 1
                if it["id"] not in seen:
                    seen.add(it["id"])
                    out.append(it)
                    moved = True
                    break
            if len(out) >= limit:
                return out
        if not moved:
            break
    return out


def _poster_seq(seq):
    return [x for x in seq if x.get("poster")]


def eg_trend(limit=24, source=None):
    """Egyptian / Arabic trending across every platform, Egyptian-first.

    Rows are interleaved so the top of the rail mixes ready-to-play series,
    fresh Arabic movies and top-rated classics from all enabled platforms."""
    lists = []
    use = (lambda s: (source in (None, s)) and (s in ENABLED_SOURCES))
    if use("ddr"):
        series = _poster_seq(db.query(source="ddr", kind="series", sort="new", limit=60))
        ready = [x for x in series if (x.get("ep_count") or 0) > 0]
        fresh = [x for x in series if not (x.get("ep_count") or 0) > 0]
        movies = _poster_seq(db.query(cat="aflam-araby2", sort="new", limit=24))
        top = db.query(cat="moslslat-arabia", sort="rating", limit=16)
        lists += [ready, movies, top, fresh]
    if use("laroza"):
        lseries = _poster_seq(db.query(cat="laroza:arabic-series46", sort="new", limit=60))
        lready = [x for x in lseries if (x.get("ep_count") or 0) > 0]
        lfresh = [x for x in lseries if not (x.get("ep_count") or 0) > 0]
        lmovies = _poster_seq(db.query(cat="laroza:arabic-movies35", sort="new", limit=24))
        lram = _poster_seq(db.query(cat="laroza:ramadan-2026", sort="new", limit=24))
        lists += [lready, lmovies, lfresh, lram]
    if use("akwam"):
        aseries = _poster_seq(db.query(source="akwam", kind="series", sort="new", limit=40))
        aready = [x for x in aseries if (x.get("ep_count") or 0) > 0]
        amovies = _poster_seq(db.query(source="akwam", kind="movie", sort="new", limit=24))
        lists += [aready, amovies]
    if use("myseed"):
        mseries = _poster_seq(db.query(cat="myseed:arabic-series", sort="new", limit=60))
        mready = [x for x in mseries if (x.get("ep_count") or 0) > 0]
        mfresh = [x for x in mseries if not (x.get("ep_count") or 0) > 0]
        mmovies = _poster_seq(db.query(cat="myseed:arabic-movies", sort="new", limit=24))
        mram = _poster_seq(db.query(cat="myseed:ramadan-2026", sort="new", limit=24))
        lists += [mready, mmovies, mram, mfresh]
    return _interleave(lists, limit)


def _interleave_by_seen(lists, limit):
    """Round-robin across platforms, always preferring the most recent item."""
    lists = [lst for lst in lists if lst]
    out, seen = [], set()
    idx = [0] * len(lists)
    while len(out) < limit:
        best = -1
        for n, lst in enumerate(lists):
            while idx[n] < len(lst) and lst[idx[n]].get("id") in seen:
                idx[n] += 1
            if idx[n] >= len(lst):
                continue
            if best < 0 or (lst[idx[n]].get("seen") or 0) > (lists[best][idx[best]].get("seen") or 0):
                best = n
        if best < 0:
            break
        it = lists[best][idx[best]]
        idx[best] += 1
        seen.add(it["id"])
        out.append(it)
    return out


def _ready(rows):
    """Playable with artwork first; never let a blank/unplayable lead a rail."""
    out = [x for x in rows
           if (x.get("ep_count") or 0) > 0 and x.get("poster")]
    if out:
        return out
    out = [x for x in rows if x.get("poster")]
    return out or list(rows)


def fresh_items(limit=24, source=None):
    """Newest arrivals from every platform, latest first.

    Only rows that actually play (episode count > 0) and carry artwork are
    shown, so the Home rail never opens on an unplayable or blank card."""
    if source:
        rows = db.query(source=source, sort="new", limit=limit * 4)
        return _ready(rows)[:limit]
    seqs = [_ready(db.query(source=s, sort="new", limit=limit * 4))[:limit]
            for s in ENABLED_SOURCES]
    return _interleave_by_seen(seqs, limit)


def _row_items(cat, sort, limit, source=None):
    if cat == "__eg__":
        return eg_trend(limit, source=source)
    if cat == "__fresh__":
        return fresh_items(limit, source=source)
    if cat == "__ramadan__":
        # current season only (رمضان 2026); all years live under the Series filters
        if source:
            rows, _total = db.browse(ramadan=True, ramadan_year=RAMADAN_YEAR, source=source,
                                     sort="new", limit=limit)
            return rows
        # mixed row: newest from every platform, latest first
        seqs = [db.browse(ramadan=True, ramadan_year=RAMADAN_YEAR, source=s, sort="new",
                          limit=limit)[0] for s in ENABLED_SOURCES]
        return _interleave_by_seen(seqs, limit)
    if cat == "__series_new__":
        if source:
            return _ready(db.query(kind="series", source=source, sort="new", limit=limit * 3))[:limit]
        seqs = [_ready(db.query(kind="series", source=s, sort="new", limit=limit * 3))[:limit]
                for s in ENABLED_SOURCES]
        return _interleave_by_seen(seqs, limit)
    if cat == "__movies_new__":
        if source:
            return _ready(db.query(kind="movie", source=source, sort="new", limit=limit * 3))[:limit]
        seqs = [_ready(db.query(kind="movie", source=s, sort="new", limit=limit * 3))[:limit]
                for s in ENABLED_SOURCES]
        return _interleave_by_seen(seqs, limit)
    if source and cat.startswith("__"):
        return []
    if cat.startswith("__") or source in ENABLED_SOURCES:
        return db.query(cat=cat, source=source if not cat.startswith("__") else None,
                        sort=sort, limit=limit)
    # not a synthetic row and no explicit source: merge the four active platforms,
    # newest first (retired sources like shofha never leak into Home).
    seqs = [db.query(cat=cat, source=s, sort=sort, limit=limit) for s in ENABLED_SOURCES]
    return _interleave_by_seen(seqs, limit)


def home_items(per_row=24, source=None):
    """Rows for /api/home + hero (Egyptian trending first), shared with the warmer."""
    rows = []
    hero = []
    spec = list(HOME_ROWS)
    if source in SOURCE_ROWS:
        spec = [r for r in HOME_ROWS[:5]] + [
            (title, cat, "new", "") for title, cat in SOURCE_ROWS[source]]
    for title, cat, sort, style in spec:
        items = _row_items(cat, sort, per_row, source=source)
        if not items and source and cat.startswith("__"):
            continue
        if cat == "__fresh__" and not hero:
            hero = [x for x in items if x.get("poster")][:6]
        rows.append({"title": title, "items": items, "style": style, "cat": cat, "sort": sort})
    return hero, rows


def home_ids(per_row=12):
    """Item ids shown on the home screen, hero first, interleaved by row position."""
    ids, seen = [], set()

    def add(seq):
        for it in seq:
            i = it["id"]
            if i not in seen:
                seen.add(i)
                ids.append(i)

    hero, rows = home_items(per_row)
    add(hero)
    lists = [r["items"] for r in rows]
    for k in range(per_row):
        for items in lists:
            if k < len(items):
                add([items[k]])
    return ids
