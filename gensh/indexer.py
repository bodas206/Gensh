"""Background catalog crawler.

Two independent loops share one worker process:
  * fast  — page 1-2 of every source listing, every 2 minutes, so brand new
            releases show up almost immediately (touch=True keeps "new" order).
  * sweep — a rolling cursor over EVERY listing page of both sites (akwam
            movies/series pages 3..max, ddr moslslat pages + categories +
            newvideos). Runs in small low-priority batches while the warmer
            is idle, so the whole back catalog gets indexed without ever
            competing with playback (touch=False keeps the "new" order intact).
"""
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import db, health, myseed_sync, net, prefix, util
from .sources import akwam, ddr, laroza, myseed, shofha
from .warmer import warmer

# job kind -> source, so every fetch is credited to the right breaker
JOB_SOURCE = {
    "akwam_list": "akwam",
    "ddr_list": "ddr",
    "ddr_ramadan": "ddr",
    "laroza_list": "laroza",
    "myseed_fresh": "myseed",
    "shofha_list": "shofha",
}

EXTRA_DDR_CATS = (
    "dwayne-johnson-all-movies", "shah-rukh-khan-all-movies", "jackie-chan-all-movies",
    "akshay-kumar-all-movies", "james-bond-all-movies", "johnny-depp-all-movies",
)
MAX_WORKERS = 3
FAST_EVERY = 120          # new releases refresh cadence (seconds)
SWEEP_EVERY = 16          # delay between rolling-sweep batches
SWEEP_BATCH = 12          # listing pages per rolling batch
SWEEP_START_DELAY = 55    # let the home screen warm up first
SWEEP_DEFAULT_AKWAM = {"movie": 378, "series": 240}
SWEEP_DEFAULT_SERIES_ALL = 148
SWEEP_BATCHES_PER_CYCLE = 1


class Indexer:
    def __init__(self):
        self.lock = threading.Lock()
        self.status = {
            "phase": "idle",
            "done": 0,
            "total": 0,
            "items": 0,
            "errors": 0,
            "running": False,
            "last": "",
        }
        self._thread = None
        self._stop = threading.Event()

    # ------------------------------------------------------------- lifecycle
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="indexer", daemon=True)
        self._thread.start()
        tb = threading.Thread(target=self._myseed_loop, name="myseed-backfill", daemon=True)
        tb.start()
        th = threading.Thread(target=self._health_loop, name="source-health", daemon=True)
        th.start()

    # ---------------------------------------------------------- source health
    def _health_loop(self):
        """Watchdog: probe only the sources whose breaker is open/degraded.

        One tiny GET per backoff window — the moment a site comes back the
        breaker closes and the normal poll picks the catalog up again, with no
        restart and no manual step.
        """
        self._stop.wait(20)
        while not self._stop.is_set():
            try:
                res = health.probe_all()
                if res:
                    self._set(health={"at": time.time(), "probe": res})
                    # a source just came back: refresh immediately instead of
                    # waiting for the next 2-minute tick
                    if any(v.get("ok") for v in res.values()):
                        self.refresh_now()
            except Exception:  # noqa: BLE001
                pass
            self._stop.wait(45)

    # ------------------------------------------------------- MySeed backfill
    def _mylog(self, msg):
        try:
            with open(os.path.join(db.DATA, "myseed.log"), "a", encoding="utf-8") as fh:
                fh.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
        except Exception:
            pass

    def _myseed_loop(self):
        """Resumable MySeed ingest: REST post index -> movies -> selary pages.

        Runs in its own low-priority thread, pauses while a stream is active,
        and exits once the whole 4th-platform catalogue is in SQLite (fresh
        changes are then picked up by the regular fast poll).
        """
        self._stop.wait(12)
        while not self._stop.is_set():
            try:
                if prefix.stream_active():
                    self._stop.wait(5)
                    continue
                more = myseed_sync.backfill_step(log=self._mylog)
                self._set(myseed_active=bool(more))
                if not more:
                    self._mylog("myseed backfill complete: %d items" % db.count(source="myseed"))
                    return
            except Exception as e:  # noqa: BLE001
                self._mylog("myseed backfill err: %s" % str(e)[:300])
                self._stop.wait(10)
            self._stop.wait(1.5)

    def _loop(self):
        last_fast = 0.0
        last_sweep = time.time() + SWEEP_START_DELAY - SWEEP_EVERY
        try:
            self._run_fast()
            last_fast = time.time()
            warmer.kick()
        except Exception as e:  # noqa: BLE001
            with self.lock:
                self.status["last"] = "error: %s" % e
        while not self._stop.wait(5):
            try:
                now = time.time()
                if now - last_fast >= FAST_EVERY:
                    self._run_fast()
                    last_fast = time.time()
                    warmer.kick()
                elif now - last_sweep >= SWEEP_EVERY and not prefix.stream_active():
                    for _ in range(SWEEP_BATCHES_PER_CYCLE):
                        self._sweep_tick()
                    last_sweep = time.time()
            except Exception:
                pass

    # ---------------------------------------------------------------- status
    def _set(self, **kw):
        with self.lock:
            self.status.update(kw)
            snap = json.dumps(self.status, ensure_ascii=False)
        try:
            db.meta_set("status_json", snap)
        except Exception:
            pass

    def _persist(self):
        with self.lock:
            snap = json.dumps(self.status, ensure_ascii=False)
        try:
            db.meta_set("status_json", snap)
        except Exception:
            pass

    def snapshot(self):
        with self.lock:
            d = dict(self.status)
        if self._thread is None:
            # web process: crawler lives in the worker process, read its status
            try:
                raw = db.meta_get("status_json")
                if raw:
                    d = json.loads(raw)
            except Exception:
                pass
        # merge health snapshot (read directly, not from _status)
        try:
            d["health"] = health.all_info()
        except Exception:
            d["health"] = {}
        d["items"] = db.count()
        d["movies"] = db.count(kind="movie")
        d["series"] = db.count(kind="series")
        try:
            d["myseed"] = db.count(source="myseed")
            d["myseed_active"] = bool(d.get("myseed_active"))
        except Exception:
            pass
        try:
            d["sweep_i"] = int(float(db.meta_get("sweep_i", "0") or 0))
            d["sweep_total"] = int(float(db.meta_get("sweep_total", "0") or 0))
        except Exception:
            pass
        return d

    # ----------------------------------------------------------------- crawl
    def _run_jobs(self, jobs, phase):
        jobs = [j for j in jobs if j]
        if not jobs:
            return 0
        # a dead source must not hold up the healthy ones: split the batch into
        # the fast lane (closed breakers) and the rest, then run the fast lane
        # first and only attempt the rest when their cool-down has elapsed
        allowed, skipped = [], 0
        for j in jobs:
            src = JOB_SOURCE.get(j.get("kind"))
            if src and not health.usable(src):
                skipped += 1
                continue
            allowed.append(j)
        if not allowed:
            self._set(phase=phase, running=False, done=0, total=len(jobs),
                      errors=skipped, last="%s: skipped %d (sources down)" % (phase, skipped))
            return 0
        jobs = allowed
        self._set(phase=phase, running=True, done=0, total=len(jobs), errors=skipped)
        found = 0
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
            futures = [ex.submit(self._job, j) for j in jobs]
            for f in futures:
                try:
                    found += f.result() or 0
                except Exception:
                    with self.lock:
                        self.status["errors"] += 1
                with self.lock:
                    self.status["done"] += 1
                if self.status["done"] % 4 == 0:
                    self._persist()
        self._set(running=False, items=db.count(), last="%s: +%d" % (phase, found))
        warmer.kick()
        return found

    def _job(self, job):
        kind = job["kind"]
        src = JOB_SOURCE.get(kind)
        t0 = time.time()
        try:
            items, cat = self._fetch_job(job)
        except Exception as e:  # noqa: BLE001
            if src:
                health.record(src, False, int((time.time() - t0) * 1000), str(e)[:180])
            raise
        if src:
            # an empty-but-valid listing still proves the site is alive
            health.record(src, True, int((time.time() - t0) * 1000))
        if items:
            touch = job.get("touch", True)
            db.upsert_items(items, cat, touch=touch,
                            mark_new=job.get("mark_new", touch))
        if job.get("page") == 1:
            warmer.kick()
        return len(items or [])

    def _fetch_job(self, job):
        """Do the network+parse work for one crawl job; returns (items, cat)."""
        kind = job["kind"]
        if kind == "akwam_list":
            url = akwam.list_urls(job["type"], job["page"])
            html = net.text(url)
            items = akwam.parse_listing(html, job["type"], job.get("cat"))
            if job["page"] == 1:
                pages = [int(x) for x in re.findall(r"page=(\d+)", html)]
                if pages:
                    db.meta_set("akwam_max_" + job["type"], max(pages))
            cat = job.get("cat") or ("akwam:" + job["type"])
        elif kind == "ddr_list":
            url = job["url"]
            html = net.text(url)
            items = ddr.parse_listing(html, job.get("cat"))
            cat = job.get("cat") or "ddr:list"
            if job.get("page") == 1 and cat.startswith("ddr:") and cat not in ("ddr:home",):
                pages = [int(x) for x in re.findall(r"page=(\d+)", html)]
                if pages:
                    db.meta_set("ddr_max_" + cat, max(pages))
        elif kind == "ddr_ramadan":
            slug = job.get("slug") or "Ramdan-Series-2026"
            items = ddr.ramadan_series(slug, job.get("year") or "")
            cat = slug
        elif kind == "laroza_list":
            ltype = job.get("ltype") or "movie"
            slug = job.get("slug") or ""
            lpage = int(job.get("page") or 1)
            cat = job.get("cat") or ("laroza:" + slug)
            if ltype == "series_index":
                url = laroza.series_index_url(lpage)
                html = laroza.fetch_html(url)
                items = laroza.parse_series_links(html, cat)
            else:
                url = laroza.cat_url(slug, lpage)
                html = laroza.fetch_html(url)
                if ltype == "series":
                    items = laroza.parse_series_links(html, cat)
                else:
                    items = laroza.parse_listing(html, "movie", cat)
            if lpage == 1 and slug and slug != laroza.SERIES_INDEX_SLUG:
                mx = laroza._max_page(html)
                if mx:
                    db.meta_set("laroza_max_" + cat, mx)
        elif kind == "myseed_fresh":
            res = myseed_sync.fresh_sync(log=self._mylog)
            return None, None
        elif kind == "shofha_list":
            slug = job.get("slug") or "arabic-series"
            spage = int(job.get("page") or 1)
            cat = job.get("cat") or ("shofha:" + slug)
            url = shofha.catalog_url(slug, spage)
            html = shofha.fetch_html(url)
            items = shofha.parse_listing(html, "series", cat)
            # fold each episode into its series family (1 canonical + hidden members)
            if items:
                self._fold_shofha(items, touch=job.get("touch", True),
                                  mark_new=job.get("mark_new", False))
            if spage == 1:
                mx = shofha._max_page(html)
                if mx:
                    db.meta_set("shofha_max_" + cat, mx)
            return None, None
        else:
            return None, None
        return items, cat

    def _fold_shofha(self, items, touch=False, mark_new=False):
        """Group shofha episode rows into canonical series items + episodes.

        Shofha is episode-only: every listing card is one episode
        (``shofha:ep:<vid>``) of some series.  We create one canonical series
        item per (source, title, season) family and attach each card as an
        ``episodes`` row, so the detail page lists the whole season and the
        stream resolves per episode.  Movies pass through untouched.
        """
        movies = [it for it in items if it.get("kind") == "movie"]
        eps = [it for it in items if it.get("kind") == "series"]
        if movies:
            db.upsert_items(movies, touch=touch, mark_new=mark_new)
        fams = {}
        for it in eps:
            fams.setdefault(it.get("family") or "", []).append(it)
        for fam, rows in fams.items():
            if not fam:
                continue
            rows.sort(key=lambda r: (int(r.get("season") or 1), int(r.get("ep_num") or 0)))
            newest = rows[-1]
            canon_id = shofha.series_id_for(newest["title"])
            # keep the existing canonical if one already exists for this title
            existing = db.get_item(canon_id)
            canon = {
                "id": canon_id,
                "source": "shofha",
                "kind": "series",
                "title": newest["title"],
                "base_title": newest.get("base_title") or newest["title"],
                "season": int(newest.get("season") or 1),
                "ep_num": int(newest.get("ep_num") or 0),
                "poster": newest.get("poster") or "",
                "backdrop": newest.get("backdrop") or "",
                "year": (existing or {}).get("year") or "",
                "genres": (existing or {}).get("genres") or "",
                "plot": (existing or {}).get("plot") or "",
                "quality": "HD",
                "ep_count": int((existing or {}).get("ep_count") or 0) + len(rows),
                "family": fam,
                "canonical": 1,
                "hidden": 0,
                "ep_hint": 1,
                "extra": "",
                "url": newest.get("url") or "",
            }
            db.upsert_items([canon], touch=touch, mark_new=mark_new)
            ep_rows = []
            for r in rows:
                ep_rows.append({
                    "id": r["id"],
                    "source": "shofha",
                    "season": int(r.get("season") or 1),
                    "num": int(r.get("ep_num") or 0),
                    "title": ("الحلقة %d" % int(r.get("ep_num") or 0)) if r.get("ep_num") else r["title"],
                    "poster": r.get("poster") or "",
                    "url": r.get("url") or "",
                    "duration": r.get("duration") or "",
                })
            if ep_rows:
                db.upsert_episodes(canon_id, "shofha", ep_rows)

    def _laroza_fast(self):
        jobs = []
        for label, slug, kind in laroza.CATEGORIES:
            jobs.append({"kind": "laroza_list", "ltype": kind, "slug": slug,
                         "cat": "laroza:" + slug, "page": 1})
        for year, slug in laroza.RAMADAN_YEARS:
            fresh = year >= 2026
            jobs.append({"kind": "laroza_list", "ltype": "series", "slug": slug,
                         "cat": "laroza:" + slug, "page": 1, "touch": fresh,
                         "mark_new": fresh})
        # newly added series on the site-wide series index
        jobs.append({"kind": "laroza_list", "ltype": "series_index",
                     "slug": laroza.SERIES_INDEX_SLUG, "cat": "laroza:all_series", "page": 1})
        return jobs

    def _laroza_sweep(self):
        """Full laroza back catalogue.

        The site-wide series index (moslslat4.php, ~56 pages) is the complete
        list of series bases, so it goes first; category episode listings only
        carry a few series links in their footers, so just their first pages are
        walked for late additions. Movie categories list real movie cards and
        are swept in full. Every series detail page adds its own category slugs
        (incl. the hidden Ramadan catalogues) on first scrape.
        """
        jobs = []
        mx = min(80, self._int_meta("laroza_max_laroza:all_series", 56))
        for p in range(2, mx + 1):
            jobs.append({"kind": "laroza_list", "ltype": "series_index",
                         "slug": laroza.SERIES_INDEX_SLUG, "cat": "laroza:all_series",
                         "page": p, "touch": False})
        for label, slug, kind in laroza.CATEGORIES:
            if kind != "movie":
                continue
            cat = "laroza:" + slug
            mx = self._int_meta("laroza_max_" + cat, 0)
            for p in range(2, min(mx, 300) + 1):
                jobs.append({"kind": "laroza_list", "ltype": kind, "slug": slug,
                             "cat": cat, "page": p, "touch": False})
        for year, slug in laroza.RAMADAN_YEARS:
            cat = "laroza:" + slug
            mx = self._int_meta("laroza_max_" + cat, 0)
            for p in range(2, min(mx, 200) + 1):
                jobs.append({"kind": "laroza_list", "ltype": "series", "slug": slug,
                             "cat": cat, "page": p, "touch": False})
        for label, slug, kind in laroza.CATEGORIES:
            if kind != "series":
                continue
            cat = "laroza:" + slug
            mx = self._int_meta("laroza_max_" + cat, 0)
            for p in range(2, min(mx, 8) + 1):
                jobs.append({"kind": "laroza_list", "ltype": "series", "slug": slug,
                             "cat": cat, "page": p, "touch": False})
        return jobs

    def _fast_jobs(self):
        jobs = []
        for t in ("series", "movie"):
            for p in (1, 2):
                jobs.append({"kind": "akwam_list", "type": t, "page": p})
        for label, cat, kind in ddr.CATEGORIES:
            jobs.append({"kind": "ddr_list", "cat": cat, "url": ddr.cat_url(cat, 1), "page": 1})
        jobs.append({"kind": "ddr_list", "cat": "ddr:new", "url": ddr.BASE + "newvideos.php", "page": 1})
        jobs.append({"kind": "ddr_list", "cat": "ddr:home", "url": ddr.BASE})
        jobs.append({"kind": "ddr_list", "cat": "ddr:series_all", "url": ddr.BASE + "moslslat.php", "page": 1})
        for c in EXTRA_DDR_CATS:
            jobs.append({"kind": "ddr_list", "cat": "ddr:" + c, "url": ddr.cat_url(c, 1), "page": 1})
        for slug, yr in ddr.RAMADAN_DISCOVER:
            jobs.append({"kind": "ddr_ramadan", "slug": slug, "year": yr,
                         "touch": False, "mark_new": False})
        jobs.extend(self._laroza_fast())
        jobs.extend(self._shofha_fast())
        jobs.append({"kind": "myseed_fresh"})
        return jobs

    def _shofha_fast(self):
        jobs = []
        for label, slug, kind in shofha.CATEGORIES:
            if slug in ("adult-movies", "coming-soon"):
                continue
            jobs.append({"kind": "shofha_list", "slug": slug,
                         "cat": "shofha:" + slug, "page": 1,
                         "touch": True, "mark_new": True})
        return jobs

    def _shofha_sweep(self):
        jobs = []
        for label, slug, kind in shofha.CATEGORIES:
            if slug in ("adult-movies", "coming-soon"):
                continue
            cat = "shofha:" + slug
            mx = self._int_meta("shofha_max_" + cat, 0)
            for p in range(2, min(mx, 60) + 1):
                jobs.append({"kind": "shofha_list", "slug": slug,
                             "cat": cat, "page": p, "touch": False})
        return jobs

    @staticmethod
    def _int_meta(key, default):
        try:
            return int(float(db.meta_get(key, default) or default))
        except Exception:
            return int(default)

    def _sweep_jobs(self):
        """Deterministic full-site job list; the cursor walks it forever.

        Laroza goes first: its series index (moslslat4.php) holds the bulk of
        its catalogue and was the slowest source to fill up, so it is swept
        before akwam/ddr back pages."""
        jobs = []
        jobs.extend(self._laroza_sweep())
        jobs.extend(self._shofha_sweep())
        for t in ("movie", "series"):
            mx = max(3, self._int_meta("akwam_max_" + t, SWEEP_DEFAULT_AKWAM[t]))
            for p in range(3, mx + 1):
                jobs.append({"kind": "akwam_list", "type": t, "page": p, "touch": False})
        mx = max(2, self._int_meta("ddr_max_ddr:series_all", SWEEP_DEFAULT_SERIES_ALL))
        for p in range(2, mx + 1):
            jobs.append({"kind": "ddr_list", "cat": "ddr:series_all",
                         "url": ddr.BASE + "moslslat.php?page=%d" % p, "touch": False})
        for label, cat, kind in ddr.CATEGORIES:
            mx = self._int_meta("ddr_max_" + cat, 1)
            for p in range(2, mx + 1):
                jobs.append({"kind": "ddr_list", "cat": cat,
                             "url": ddr.cat_url(cat, p), "touch": False})
        for c in EXTRA_DDR_CATS:
            mx = self._int_meta("ddr_max_ddr:" + c, 1)
            for p in range(2, mx + 1):
                jobs.append({"kind": "ddr_list", "cat": "ddr:" + c,
                             "url": ddr.cat_url(c, p), "touch": False})
        mx = min(60, self._int_meta("ddr_max_ddr:new", 1))
        for p in range(2, mx + 1):
            jobs.append({"kind": "ddr_list", "cat": "ddr:new",
                         "url": ddr.BASE + "newvideos.php?page=%d" % p, "touch": False})
        return jobs

    def _sweep_tick(self):
        jobs = self._sweep_jobs()
        if not jobs:
            return 0
        try:
            cur = int(float(db.meta_get("sweep_i", "0") or 0))
        except Exception:
            cur = 0
        if cur < 0 or cur >= len(jobs):
            cur = 0
        batch = jobs[cur:cur + SWEEP_BATCH]
        nxt = cur + len(batch)
        found = self._run_jobs(batch, "sweep")
        wrapped = nxt >= len(jobs)
        if wrapped:
            nxt = 0
            db.meta_set("sweep_pass", time.time())
        db.meta_set("sweep_i", nxt)
        db.meta_set("sweep_total", len(jobs))
        try:
            self._set(last="sweep %d/%d: +%d%s" % (nxt, len(jobs), found, " (pass done)" if wrapped else ""))
        except Exception:
            pass
        return len(batch)

    def _run_fast(self):
        self._run_jobs(self._fast_jobs(), "fast")

    def _run_deep(self):
        # backwards-compatible alias: one rolling sweep batch
        self._sweep_tick()

    def refresh_now(self):
        threading.Thread(target=self._run_fast, daemon=True).start()


indexer = Indexer()
