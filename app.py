"""Gensh — local streaming shell over ddramacafe + akwam."""
import hashlib
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, quote, urlparse

from flask import Flask, Response, abort, jsonify, request, send_file, send_from_directory, stream_with_context

from gensh import catalog, db, net, prefix, util
from gensh.indexer import indexer
from gensh.sources import get as get_source

ROOT = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(ROOT, "web")
IMG_DIR = os.path.join(db.DATA, "img")
try:
    os.makedirs(IMG_DIR, exist_ok=True)
except OSError:
    import tempfile
    IMG_DIR = os.path.join(tempfile.gettempdir(), "gensh-img")
    os.makedirs(IMG_DIR, exist_ok=True)

app = Flask(__name__, static_folder=WEB, static_url_path="")
app.config["JSON_AS_ASCII"] = False
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("application/vnd.android.package-archive", ".apk")
mimetypes.add_type("application/manifest+json", ".webmanifest")

db.init()

_img_locks = {}
_img_guard = threading.Lock()
_playlist_cache = {}
_home_lock = threading.Lock()
_home_cache = {}   # source key ("" = all platforms) -> (timestamp, payload)
_home_refreshing = set()
HOME_TTL = 4.0


# ------------------------------------------------------------------ helpers
def img_url(u, referer=""):
    if not u:
        return ""
    if u.startswith("/"):
        return u
    u = util.hd_img(u)
    # /img?u=... is identical everywhere: no per-request referer in the URL, so
    # the CDN can cache one copy per poster instead of one per page. The proxy
    # sends the right Referer for the host on its own (see app.img_proxy).
    return "/img?u=%s" % quote(u, safe="")


def stream_url(u, referer=""):
    return "/stream?u=%s%s" % (quote(u, safe=""), ("&r=" + quote(referer, safe="")) if referer else "")


def ser(r):
    poster = util.hd_img(r.get("poster") or "")
    backdrop = util.hd_img(r.get("backdrop") or poster)
    extra = {}
    try:
        extra = json.loads(r.get("extra") or "{}")
    except Exception:
        extra = {}
    return {
        "id": r["id"],
        "source": r["source"],
        "kind": r["kind"],
        "title": r["title"],
        "base_title": r.get("base_title") or "",
        "season": r.get("season") or 0,
        "ep_num": util.to_int(extra.get("ep_num"), 0),
        "poster": poster,
        "posterProxy": img_url(poster),
        "backdrop": backdrop,
        "backdropProxy": img_url(backdrop),
        "year": r.get("year") or "",
        "rating": round(float(r.get("rating") or 0), 1),
        "quality": r.get("quality") or "",
        "ep_count": (r.get("ep_count") or 0) if r["kind"] == "series" else 0,
        "genres": r.get("genres") or "",
        "plot": r.get("plot") or "",
        "key": (r.get("_key") if isinstance(r, dict) else None) or "all",
    }


def ser_ep(e):
    p = util.hd_img(e.get("poster") or "")
    return {
        "id": e["id"],
        "item_id": e["item_id"],
        "season": e.get("season") or 1,
        "num": e.get("num") or 0,
        "title": e.get("title") or "",
        "poster": p,
        "posterProxy": img_url(p),
    }


# -------------------------------------------------------------------- static
@app.get("/")
def index():
    return send_from_directory(WEB, "index.html")


@app.get("/gensh.apk")
def gensh_apk():
    """Stable install URL: serve the signed APK from the deployed web/ tree, or
    redirect to the GitHub release asset when the file is not bundled (the
    Vercel payload excludes binaries)."""
    local = os.path.join(WEB, "gensh.apk")
    if os.path.getsize(local) > 100000 if os.path.exists(local) else False:
        return send_file(local, mimetype="application/vnd.android.package-archive",
                         max_age=0, conditional=True)
    ver = ""
    try:
        with open(os.path.join(WEB, "version.json"), encoding="utf-8") as f:
            ver = (json.load(f) or {}).get("versionName") or ""
    except Exception:  # noqa: BLE001
        ver = ""
    if not ver:
        abort(404)
    return Response(status=302, headers={
        "Location": "https://github.com/bodas206/Gensh/releases/download/v%s/gensh.apk" % ver,
        "Cache-Control": "no-store"})


@app.after_request
def no_cache(resp):
    if request.path.startswith("/api/"):
        # browsable catalog data is safe to share through the CDN: the edge
        # cache keys on the full query string, so every filter/page is exact
        p = request.path
        if p in ("/api/home", "/api/browse", "/api/categories", "/api/search"):
            resp.headers["Cache-Control"] = "public, s-maxage=60, stale-while-revalidate=300"
        elif p.startswith("/api/item/"):
            resp.headers["Cache-Control"] = "public, s-maxage=600, stale-while-revalidate=3600"
        else:
            resp.headers["Cache-Control"] = "no-store"
    return resp


# ---------------------------------------------------------------------- data
@app.get("/api/status")
def api_status():
    snap = indexer.snapshot()
    if isinstance(snap.get("health"), dict):
        snap["health"] = {k: v for k, v in snap["health"].items()
                          if k in catalog.ENABLED_SOURCES}
    return jsonify(snap)


@app.post("/api/refresh")
def api_refresh():
    db.meta_set("refresh_req", time.time())
    with _home_lock:
        _home_cache.clear()
    return jsonify({"ok": True})


def warm_home_ids():
    return catalog.home_ids()


def _src_arg():
    s = (request.args.get("source") or "").strip().lower()
    # Active platforms only; `shofha` is retired from public browse. A stale
    # explicit link to a retired platform must yield nothing, not "all" results.
    if s and s not in catalog.ENABLED_SOURCES:
        if s == "all":
            return ""
        return "__retired__"
    return s if s in catalog.ENABLED_SOURCES else ""


def _retired_source():
    return _src_arg() == "__retired__"


def build_home(source=None):
    source = source or None
    hero, rows = catalog.home_items(24, source=source)
    snap = dict(indexer.snapshot())
    h = {k: v for k, v in (snap.get("health") or {}).items()
         if k in catalog.ENABLED_SOURCES}
    snap["health"] = h
    return {"hero": [ser(i) for i in hero[:6]],
            "rows": [{"title": r["title"], "items": [ser(i) for i in r["items"]],
                      "style": r["style"], "cat": r.get("cat") or "",
                      "sort": r.get("sort") or "new"} for r in rows if r["items"]],
            "source": source or "all",
            "status": snap}


def _refresh_home_async(source=""):
    if source in _home_refreshing:
        return
    _home_refreshing.add(source)

    def run():
        try:
            data = build_home(source or None)
            with _home_lock:
                _home_cache[source] = (time.time(), data)
        except Exception:  # noqa: BLE001
            pass
        finally:
            _home_refreshing.discard(source)

    threading.Thread(target=run, name="home-refresh", daemon=True).start()


@app.get("/api/home")
def api_home():
    source = _src_arg()
    if source == "__retired__":
        return jsonify({"hero": [], "rows": [], "source": (request.args.get("source") or "").strip().lower()})
    if request.args.get("fresh") == "1":
        # client detected new releases (or pulled to refresh): rebuild synchronously
        data = build_home(source or None)
        with _home_lock:
            _home_cache[source] = (time.time(), data)
        return jsonify(data)
    now = time.time()
    with _home_lock:
        hit = _home_cache.get(source)
    if hit is None:
        data = build_home(source or None)
        with _home_lock:
            _home_cache[source] = (time.time(), data)
        return jsonify(data)
    if now - hit[0] > HOME_TTL:
        _refresh_home_async(source)  # stale-while-revalidate: answer instantly
    return jsonify(hit[1])


@app.get("/api/warm")
def api_warm():
    item_id = request.args.get("item") or ""
    ep_id = request.args.get("ep") or ""
    if ep_id and db.get_episode(ep_id):
        db.add_warm_ping("e:" + ep_id)
        return jsonify({"ok": True})
    if item_id and db.get_item(item_id):
        db.add_warm_ping(item_id)
        return jsonify({"ok": True})
    return jsonify({"ok": False})


@app.get("/api/updates")
def api_updates():
    """Newest canonical items added after `since` (unix seconds) — bell + notifications."""
    since = util.to_float(request.args.get("since"), 0.0)
    items = db.new_items(since, limit=30)
    total = db.count_new(since)
    return jsonify({"items": [ser(i) for i in items], "total": total,
                    "since": since, "now": time.time()})


@app.get("/api/browse")
def api_browse():
    kind = request.args.get("kind") or None
    if kind not in ("movie", "series"):
        kind = None
    source = _src_arg() or None
    cat = request.args.get("cat") or None
    q = (request.args.get("q") or "").strip() or None
    year = (request.args.get("year") or "").strip() or None
    genre = (request.args.get("genre") or "").strip() or None
    ramadan = request.args.get("ramadan") in ("1", "true", "yes")
    ramadan_year = (request.args.get("ramadan_year") or "").strip()
    if ramadan and ramadan_year.isdigit() and year and str(year) != ramadan_year:
        # Ramadan years live in the category slugs, not in the production
        # year column: a tab click carries the bucket year, never a second
        # conflicting production-year filter.
        year = None
    if ramadan and year and not ramadan_year:
        ramadan_year = year
    sort = request.args.get("sort") or "new"
    page = max(1, util.to_int(request.args.get("page"), 1))
    limit = min(60, max(10, util.to_int(request.args.get("limit"), 40)))
    if source == "__retired__":
        # retired platform: a stale ?source= link resolves to nothing
        out = {"items": [], "page": page, "kind": kind, "total": 0, "has_more": False,
               "source": (request.args.get("source") or "").strip().lower(), "ramadan": ramadan}
        if request.args.get("facets") in ("1", "true", "yes"):
            out["facets"] = {"years": [], "genres": [], "sources": {}, "kinds": {}}
        return jsonify(out)
    items, total = db.browse(kind=kind, source=source, cat=cat, q=q, year=year,
                             genre=genre, ramadan=ramadan, ramadan_year=(ramadan_year or None),
                             sort=sort, limit=limit,
                             offset=(page - 1) * limit)
    out = {"items": [ser(i) for i in items], "page": page, "kind": kind,
           "total": total, "has_more": page * limit < total,
           "source": source or "all", "ramadan": ramadan}
    if request.args.get("facets") in ("1", "true", "yes"):
        fac = db.facets(kind=kind, source=source, cat=cat, q=q, ramadan=ramadan,
                        year=year, genre=genre, ramadan_year=(ramadan_year or None))
        if not source:
            fac["sources"] = {k: v for k, v in (fac.get("sources") or {}).items()
                              if k in catalog.ENABLED_SOURCES}
        out["facets"] = fac
    return jsonify(out)


SOURCES_META = [
    {"id": "all", "name": "الكل", "short": "الكل"},
    {"id": "ddr", "name": "دراما كافيه", "short": "دراما كافيه"},
    {"id": "akwam", "name": "أكوام", "short": "أكوام"},
    {"id": "laroza", "name": "لاروزا", "short": "لاروزا"},
    {"id": "myseed", "name": "ماي سيد", "short": "ماي سيد"},
    {"id": "shofha", "name": "شوفها", "short": "شوفها", "retired": True},
]


def _sections():
    """Filter sections (قسم) for the Series/Movies hubs: one unified Ramadan
    section (all years, all platforms) + every platform's own categories."""
    from gensh.sources import ddr, laroza, myseed
    cats = db.counts_by_cats("")
    out = []
    ram_total = sum(sum(srcs.values()) for _y, srcs in db.ramadan_years())
    out.append({"id": "__ramadan__", "label": "رمضان", "kind": "series",
                "source": "", "count": ram_total})
    for kind, label in (("movie", "أفلام أكوام"), ("series", "مسلسلات أكوام")):
        out.append({"id": "akwam:" + kind, "label": label, "kind": kind, "source": "akwam",
                    "count": cats.get("akwam:" + kind, 0)})
    for label, slug, kind in ddr.CATEGORIES:
        if "رمضان" in label:
            continue
        out.append({"id": slug, "label": label, "kind": kind, "source": "ddr",
                    "count": cats.get(slug, 0)})
    for label, slug, kind in laroza.CATEGORIES:
        if "رمضان" in label:
            continue
        out.append({"id": "laroza:" + slug, "label": label, "kind": kind, "source": "laroza",
                    "count": cats.get("laroza:" + slug, 0)})
    for label, slug, kind in myseed.HUB_CATS:
        out.append({"id": "myseed:" + slug, "label": label, "kind": kind, "source": "myseed",
                    "count": cats.get("myseed:" + slug, 0)})
    return out


@app.get("/api/categories")
def api_categories():
    """Static platform list + live counts per hub/split + Ramadan years."""
    # active platforms only: `shofha` stays in the database and the adapter
    # registry but is retired from every public count and label.
    active = tuple(catalog.ENABLED_SOURCES)
    def _cnt(kind=None, source=None):
        if source and source not in active:
            return 0
        return db.count(kind=kind, source=source)

    ram = db.ramadan_years()
    cats = db.counts_by_cats("")
    by_src = {s: _cnt(kind=None, source=s) if s != "all" else db.count()
              for s in ("all",) + active}
    return jsonify({
        "sources": [x for x in SOURCES_META if not x.get("retired")],
        "counts": by_src,
        "kind_counts": {k: db.count(kind=k) for k in ("movie", "series")},
        "ramadan_years": [{"year": y, "sources": srcs, "total": sum(srcs.values())}
                          for y, srcs in ram],
        "ramadan_year": catalog.RAMADAN_YEAR,
        "sections": _sections(),
        "cats": {k: v for k, v in cats.items() if v >= 1},
    })


_search_cache = {}
_search_lock = threading.Lock()
SEARCH_LIVE_TTL = 600


def _live_source(name, q):
    try:
        src = get_source(name)
        items = src.search(q) or []
    except Exception:  # noqa: BLE001
        items = []
    if items:
        try:
            db.upsert_items(items, touch=False)  # live search hits are catalog, never "new releases"
        except Exception:  # noqa: BLE001
            pass
    return items


def live_search(q, budget=4.5):
    """Query both source sites when the local index is missing something.

    Returns (ran_live, finished). The wait is capped by `budget` so a slow source
    never stalls the search UI; finished queries are cached for SEARCH_LIVE_TTL.
    """
    key = util.norm(q)
    now = time.time()
    with _search_lock:
        hit = _search_cache.get(key)
        if hit and now - hit[0] < (SEARCH_LIVE_TTL if hit[1] else 45):
            return False, hit[1]
    ex = ThreadPoolExecutor(max_workers=4)
    futs = [ex.submit(_live_source, n, q) for n in tuple(catalog.ENABLED_SOURCES)]
    deadline = time.time() + budget
    finished = True
    for f in futs:
        try:
            f.result(timeout=max(0.05, deadline - time.time()))
        except Exception:  # noqa: BLE001
            finished = False
    ex.shutdown(wait=False)
    with _search_lock:
        _search_cache[key] = (time.time(), finished)
    return True, finished


def _local_search(q, limit=48, source=None):
    rows = db.search(q, limit=140 if source else 96, include_hidden=True)
    items, seen = [], set()
    for it in rows:
        if not it.get("canonical"):
            c = db.canonical_of(it["id"])
            if c:
                it = c
        if source and it.get("source") != source:
            continue
        k = it["id"]
        if k in seen:
            continue
        seen.add(k)
        items.append(it)
        if len(items) >= limit:
            break
    return items


@app.get("/api/suggest")
def api_suggest():
    """Type-ahead suggestions for the search box (titles from all 4 platforms)."""
    q = (request.args.get("q") or "").strip()
    try:
        from gensh import suggest as sg
        items = sg.suggest(q, limit=10)
    except Exception:  # noqa: BLE001
        items = []
    if not items and q:
        try:
            for r, l in db.browse(q=q, limit=10, sort="new"):
                items.append({"q": r.get("title"), "sub": ("مسلسل" if r.get("kind") == "series" else "فيلم") +
                              ((" · " + str(r.get("year"))) if r.get("year") else ""),
                              "id": r.get("id"), "kind": r.get("kind"), "year": str(r.get("year") or "")})
        except Exception:  # noqa: BLE001
            pass
    return jsonify({"typed": q, "items": items[:10]})


@app.get("/api/search")
def api_search():
    q = (request.args.get("q") or "").strip()
    if _retired_source():
        return jsonify({"items": [], "live": False})
    if len(q) < 2:
        return jsonify({"items": [], "live": False})
    source = _src_arg() or None
    items = _local_search(q, source=source)
    live = False
    strong = any(i.get("_strong") for i in items[:4])
    # go to the source sites when the local catalog has few hits or nothing that
    # really matches what the user typed (typos / Arabic aliases / fresh titles)
    if len(items) < 4 or not strong:
        try:
            live, _fin = live_search(q)
        except Exception:  # noqa: BLE001
            live = False
        items = _local_search(q, source=source)
    return jsonify({"items": [ser(i) for i in items], "live": live})


@app.get("/api/item/<path:item_id>")
def api_item(item_id):
    it, eps = catalog.ensure_detail(item_id)
    if not it:
        abort(404)
    item_id = it["id"]
    seasons = {}
    for e in eps:
        seasons.setdefault(e["season"], []).append(ser_ep(e))
    sibs = [ser(s) for s in db.siblings(it.get("base_title") or "", item_id, it.get("family") or "")]
    prog = {}
    for e in eps[:400]:
        p = db.progress_for(e["id"])
        if p and p["pos"] > 25:
            prog[e["id"]] = {"pos": p["pos"], "dur": p["dur"]}
    return jsonify({
        "item": ser(it),
        "seasons": [{"season": s, "episodes": v} for s, v in sorted(seasons.items())],
        "episodes": [ser_ep(e) for e in eps],
        "siblings": sibs,
        "progress": prog,
    })


def resolve_stream(ep, force=False, q=None, allow_stale=False):
    return catalog.resolve_stream(ep, force=force, q=q, allow_stale=allow_stale)


def play_payload(ep, item, force=False, q="", stale=False):
    st = resolve_stream(ep, force=force, q=q or None, allow_stale=stale)
    quals = catalog.stream_qualities(st)
    if not quals:
        main = db.get_stream(ep["id"], ttl=catalog.STREAM_TTL)
        if main:
            quals = catalog.stream_qualities(main)
    labels = [x["label"] for x in quals]
    active = st.get("quality") if labels else ""
    if labels and not active:
        active = labels[0]
    if labels and active not in labels:
        active = labels[0]
    all_eps = db.episodes(item["id"])
    idx = next((i for i, e in enumerate(all_eps) if e["id"] == ep["id"]), 0)
    nxt = all_eps[idx + 1] if idx + 1 < len(all_eps) else None
    prv = all_eps[idx - 1] if idx > 0 else None
    p = db.progress_for(ep["id"])
    quality_opts = []
    for x in quals:
        lbl = x.get("label")
        if not lbl:
            continue
        u = x.get("url") or ""
        quality_opts.append({
            "label": lbl,
            "active": lbl == active,
            "url": stream_url(u, st["referer"]) if u and not u.startswith("/") else u,
        })
    if st.get("kind") != "hls" and quality_opts:
        try:
            active_raw = st.get("url") or ""
            prefix.prefetch([x.get("url") for x in quals
                             if x.get("url", "").startswith("http")
                             and x.get("url") != active_raw], st.get("referer") or "")
        except Exception:
            pass
    return {
        "url": stream_url(st["url"], st["referer"]),
        "raw_kind": st["kind"],
        "referer": st["referer"],
        "quality": active,
        "qualities": quality_opts,
        "item": ser(item),
        "episode": ser_ep(dict(ep, item_id=item["id"])),
        "next": ser_ep(dict(nxt, item_id=item["id"])) if nxt else None,
        "prev": ser_ep(dict(prv, item_id=item["id"])) if prv else None,
        "episodes": [ser_ep(dict(e, item_id=item["id"])) for e in all_eps],
        "resume": p["pos"] if p and p["dur"] and p["pos"] < p["dur"] * 0.96 else 0,
    }


@app.get("/api/play")
def api_play():
    _mark_stream()
    ep_id = request.args.get("ep") or ""
    item_id = request.args.get("item") or ""
    if ep_id and not item_id:
        ep_row = db.get_episode(ep_id)
        item_id = ep_row.get("item_id") if ep_row else ""
    if not item_id:
        abort(400)
    canon = db.canonical_of(item_id)
    if canon:
        item_id = canon["id"]
    it, eps = catalog.ensure_detail(item_id)
    if not it:
        abort(404)
    ep = None
    if ep_id:
        ep = next((e for e in eps if e["id"] == ep_id), None)
        if ep is None:
            # never silently play a different episode/movie than the one asked for
            return jsonify({"error": "episode_not_found"}), 404
    elif not eps:
        return jsonify({"error": "no_episodes"}), 404
    else:
        ep = eps[0]
    force = request.args.get("refresh") == "1"
    q = request.args.get("q") or ""
    from gensh import health
    src_up = health.usable(ep["source"])
    if src_up:
        try:
            return jsonify(play_payload(ep, it, force=force, q=q))
        except Exception as e:  # noqa: BLE001
            err = e
            app.logger.warning("play failed %s: %s", ep["id"], e)
        # 1) transient source hiccup or an expired signed token: one forced re-resolve
        if not force:
            try:
                return jsonify(play_payload(ep, it, force=True, q=q))
            except Exception as e:  # noqa: BLE001
                err = e
                app.logger.warning("play re-resolve failed %s: %s", ep["id"], e)
        # 2) last-known cached stream, only if its signed token has not expired
        try:
            if catalog.has_fresh_stream(ep["id"]):
                return jsonify(play_payload(ep, it, force=False, q=q, stale=True))
        except Exception:  # noqa: BLE001
            pass
    else:
        # breaker open: skip straight to the mirror (still try the stale cache
        # first, it costs nothing and often still plays)
        err = RuntimeError("source %s is down" % ep["source"])
        try:
            if catalog.has_fresh_stream(ep["id"]):
                return jsonify(play_payload(ep, it, force=False, q=q, stale=True))
        except Exception:  # noqa: BLE001
            pass
    # 3) same title (+ episode) on another platform: never dead-end when a mirror exists
    try:
        alt_it, alt_ep = catalog.alt_episode(it, ep)
    except Exception:  # noqa: BLE001
        alt_it, alt_ep = None, None
    if alt_it and alt_ep:
        try:
            payload = play_payload(alt_ep, alt_it, force=False, q="")
            payload["fallback"] = {"from": it["source"], "to": alt_it["source"],
                                   "reason": str(err)[:160]}
            return jsonify(payload)
        except Exception as e:  # noqa: BLE001
            err = e
            app.logger.warning("play alt failed %s -> %s: %s", ep["id"], alt_it["id"], e)
    return jsonify({"error": "resolve_failed", "detail": str(err)}), 502


@app.post("/api/progress")
def api_progress():
    d = request.get_json(silent=True) or {}
    if d.get("ep") and d.get("item"):
        db.save_progress(d["ep"], d["item"], util.to_float(d.get("pos")), util.to_float(d.get("dur")))
    return jsonify({"ok": True})


@app.get("/api/continue")
def api_continue():
    rows = db.continue_watching()
    out = []
    for r in rows:
        out.append({
            "ep_id": r["ep_id"],
            "item_id": r["item_id"],
            "item_title": r["item_title"],
            "ep_title": r["ep_title"],
            "season": r["ep_season"],
            "num": r["ep_num"],
            "poster": img_url(r["ep_poster"] or r.get("item_poster") or ""),
            "backdrop": img_url(r.get("item_backdrop") or r.get("item_poster") or ""),
            "pos": r["pos"],
            "dur": r["dur"],
            "pct": round((r["pos"] / r["dur"] * 100) if r["dur"] else 0),
        })
    return jsonify({"items": out})


# --------------------------------------------------------------------- proxy
def _abs(u, base):
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("http"):
        return u
    return urljoin(base, u)


def _rewrite_playlist(text, base, ref=""):
    """Rewrite every variant / segment / key URI through /stream and carry the
    Referer forward: CDNs (laroza's HLS hosts) reject segments and AES keys
    requested without the embed page as Referer."""
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            if 'URI="' in s:
                def repl(m):
                    return 'URI="%s"' % stream_url(_abs(m.group(1), base), ref)
                s = re.sub(r'URI="([^"]+)"', repl, s)
            out.append(s)
        else:
            out.append(stream_url(_abs(s, base), ref))
    return "\n".join(out) + "\n"


_stream_mark_at = [0.0]


def _mark_stream():
    """Tell background warmers a client is actively streaming right now."""
    now = time.time()
    if now - _stream_mark_at[0] >= 2.0:
        _stream_mark_at[0] = now
        try:
            db.meta_set("last_stream", "%.2f" % now)
        except Exception:  # noqa: BLE001
            pass


@app.get("/stream")
def stream_proxy():
    _mark_stream()
    u = request.args.get("u") or ""
    ref = request.args.get("r") or ""
    if not u.startswith("http"):
        abort(400)

    if ".m3u8" in u.lower():
        key = hashlib.md5((u + "|" + ref).encode()).hexdigest()
        hit = _playlist_cache.get(key)
        if hit and time.time() - hit[0] < 6:
            body = hit[1]
        else:
            try:
                r = net.get(u, referer=ref or None, verify=False, retries=1, timeout=(5, 12))
            except Exception:  # noqa: BLE001
                return Response("upstream error", status=502,
                                headers={"Access-Control-Allow-Origin": "*"})
            if r.status_code >= 400:
                return Response("upstream %s" % r.status_code, status=r.status_code,
                                mimetype="text/plain",
                                headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-store"})
            body = _rewrite_playlist(r.text, r.url or u, ref)
            _playlist_cache[key] = (time.time(), body)
            if len(_playlist_cache) > 500:
                _playlist_cache.clear()
        return Response(body, mimetype="application/vnd.apple.mpegurl", headers={
            "Access-Control-Allow-Origin": "*",
            "Cache-Control": "no-store",
        })

    # locally cached opening bytes + tail (moov): instant start / instant quality-switch
    pm = prefix.meta(u)
    if pm:
        try:
            ptot = int(pm.get("total") or 0)
            psize = int(pm.get("size") or 0)
            tsize = int(pm.get("tail") or 0)
            toff = int(pm.get("tail_off") or 0) if tsize > 0 else 0
        except Exception:
            ptot = psize = tsize = toff = 0
        if ptot > 0 and psize > 0:
            rng_h = request.headers.get("Range") or ""
            pstart, pend = 0, ptot - 1
            mm = re.match(r"bytes=(\d*)-(\d*)\s*$", rng_h)
            if mm and (mm.group(1) or mm.group(2)):
                if mm.group(1) == "":
                    pstart = max(0, ptot - int(mm.group(2)))
                else:
                    pstart = int(mm.group(1))
                    if mm.group(2):
                        pend = min(ptot - 1, int(mm.group(2)))

            def local_file_response(offset, start, end, fpath=None):
                plen = end - start + 1
                pfile = fpath or prefix.path_of(u)
                prefix._touch(u)

                def genfile(path=pfile, off=offset, n=plen):
                    with open(path, "rb") as fh:
                        fh.seek(off)
                        left = n
                        while left > 0:
                            _mark_stream()
                            chunk = fh.read(min(131072, left))
                            if not chunk:
                                break
                            left -= len(chunk)
                            yield chunk

                pr = Response(genfile(), status=206, mimetype=pm.get("ct") or "video/mp4")
                pr.headers["Content-Range"] = "bytes %d-%d/%d" % (start, end, ptot)
                pr.headers["Content-Length"] = str(plen)
                pr.headers["Accept-Ranges"] = "bytes"
                pr.headers["Access-Control-Allow-Origin"] = "*"
                pr.headers["Cache-Control"] = "no-store"
                return pr

            if pstart < psize and pend >= pstart:
                pend = min(pend, psize - 1, ptot - 1)
                return local_file_response(pstart, pstart, pend)
            if (rng_h and tsize > 0 and pstart >= toff and pstart < ptot
                    and pend >= pstart):
                pend = min(pend, ptot - 1)
                return local_file_response(
                    pstart - toff, pstart, pend, prefix.tail_path_of(u))

    headers = {
        "Accept": "*/*",
        "Accept-Encoding": "identity",
        "Connection": "keep-alive",
    }
    if ref:
        headers["Referer"] = ref
    rng = request.headers.get("Range")
    if rng:
        headers["Range"] = rng
    try:
        r = net.shared().get(u, headers=headers, verify=False, stream=True, timeout=(6, 40))
    except Exception:
        abort(502)

    def gen():
        try:
            for chunk in r.iter_content(16384):
                if chunk:
                    _mark_stream()
                    yield chunk
        except Exception:
            pass
        finally:
            try:
                r.close()
            except Exception:
                pass

    resp = Response(stream_with_context(gen()), status=r.status_code)
    for h in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
        v = r.headers.get(h)
        if v:
            resp.headers[h] = v
    if "Content-Type" not in resp.headers:
        resp.headers["Content-Type"] = "application/octet-stream"
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Cache-Control"] = "no-store"
    return resp


IMG_CAP_BYTES = 400 * 1024 * 1024   # poster cache never grows past this
_img_prune_at = [0.0]


def _img_prune():
    """Trim the poster cache (oldest first) when it crosses IMG_CAP_BYTES."""
    now = time.time()
    if now - _img_prune_at[0] < 60:
        return
    _img_prune_at[0] = now
    try:
        files = []
        total = 0
        with os.scandir(IMG_DIR) as it:
            for e in it:
                try:
                    if e.is_file():
                        st = e.stat()
                        total += st.st_size
                        files.append((st.st_mtime, st.st_size, e.path))
                except OSError:
                    pass
        if total <= IMG_CAP_BYTES:
            return
        files.sort()
        target = int(IMG_CAP_BYTES * 0.7)
        for _mt, sz, p in files:
            try:
                os.remove(p)
            except OSError:
                pass
            total -= sz
            if total <= target:
                break
    except Exception:  # noqa: BLE001
        pass


def _img_file(path, mimetype=None, max_age=31536000):
    resp = send_file(path, mimetype=mimetype or "image/jpeg", max_age=max_age, conditional=True)
    cc = "public, max-age=%d, immutable, s-maxage=%d" % (max_age, max_age)
    resp.headers["Cache-Control"] = cc
    resp.headers["CDN-Cache-Control"] = "public, s-maxage=%d, immutable" % max_age
    resp.headers["Vercel-CDN-Cache-Control"] = "public, s-maxage=%d, immutable" % max_age
    return resp


@app.get("/img")
def img_proxy():
    u = request.args.get("u") or ""
    ref = request.args.get("r") or ""
    if not u.startswith("http"):
        abort(400)
    if not ref:
        # default per-host Referer so hotlink-protected poster hosts answer
        try:
            host = (urlparse(u).hostname or "").lower()
        except Exception:  # noqa: BLE001
            host = ""
        if host.endswith(".dl365s.com") or "akwam" in host:
            ref = "https://akwam.ss/"
        elif "laroza" in host:
            ref = "https://laroza1.forum/"
        elif "myseed" in host:
            ref = "https://myseed.sbs/"
        elif "dramacafe" in host:
            ref = "https://ddramacafe-tv.skin/"
    h = hashlib.sha1(u.encode()).hexdigest()
    path = os.path.join(IMG_DIR, h)
    if os.path.exists(path):
        return _img_file(path)
    with _img_guard:
        lk = _img_locks.setdefault(h, threading.Lock())
    with lk:
        if os.path.exists(path):
            return _img_file(path)
        try:
            r = net.get(u, referer=ref, verify=False, timeout=(6, 20), retries=1)
            data = r.content
            if r.status_code >= 400 or not data:
                abort(404)
            ct = r.headers.get("Content-Type", "")
            with open(path, "wb") as f:
                f.write(data)
            _img_prune()
            return _img_file(path, ct or "image/jpeg")
        except Exception:
            abort(404)


@app.get("/api/alive")
def api_alive():
    """Player heartbeat: keep background warmers from competing with playback."""
    _mark_stream()
    return Response("", status=204, headers={"Cache-Control": "no-store"})


@app.get("/api/health")
def health():
    return jsonify({"ok": True, "t": time.time()})


@app.get("/api/health/sources")
def health_sources():
    from gensh import health as hmod
    return jsonify(hmod.all_info())


# ------------------------------------------------------------------- worker
def _worker_alive():
    try:
        ts = float(db.meta_get("worker_ts", "0") or 0)
        return (time.time() - ts) < 10.0
    except Exception:
        return False


def _spawn_worker():
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        # optimistic timestamp: watchdog gives the new process time to boot
        db.meta_set("worker_ts", time.time())
        log = open(os.path.join(db.DATA, "worker.log"), "ab")
        err = open(os.path.join(db.DATA, "worker.err"), "ab")
        subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "worker.py")],
            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=err,
            creationflags=flags, close_fds=True,
        )
        return True
    except Exception as e:  # noqa: BLE001
        app.logger.warning("worker spawn failed: %s", e)
        return False


def _worker_watchdog():
    last_try = 0.0
    while True:
        time.sleep(3.0)
        if not _worker_alive() and time.time() - last_try > 8.0:
            last_try = time.time()
            _spawn_worker()


if __name__ == "__main__":
    host = os.environ.get("GENSH_HOST", "0.0.0.0")
    port = int(os.environ.get("GENSH_PORT", "8770"))
    if not _worker_alive():
        _spawn_worker()
    threading.Thread(target=_worker_watchdog, name="worker-watch", daemon=True).start()
    try:
        with _home_lock:
            _home_cache[""] = (time.time(), build_home())
    except Exception:  # noqa: BLE001
        pass

    def _prewarm_sources():
        for s in tuple(catalog.ENABLED_SOURCES):
            try:
                d = build_home(s)
                with _home_lock:
                    _home_cache[s] = (time.time(), d)
            except Exception:  # noqa: BLE001
                pass
    threading.Thread(target=_prewarm_sources, name="home-prewarm", daemon=True).start()
    print("Gensh running on http://127.0.0.1:%d (bound %s)" % (port, host), flush=True)
    try:
        from waitress import serve as _wserve
        # production WSGI server: no dev-server reloader / idle disconnects
        _wserve(app, host=host, port=port, threads=48, channel_timeout=180,
                connection_limit=400, cleanup_interval=20, ident="Gensh")
    except ImportError:
        app.run(host=host, port=port, threaded=True, debug=False, use_reloader=False)
