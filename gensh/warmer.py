"""Background warmer: pre-scrapes details and resolves episode 1 streams so
clicks start playing immediately instead of waiting on the source sites."""
import threading
import time

from . import catalog, db

WORKERS = 8
HOME_REFRESH = 25      # seconds between home re-checks
DONE_SKIP = 1200       # don't re-queue recently warmed items (seconds)
FAIL_SKIP = 300        # back off failing items


class Warmer:
    def __init__(self, workers=WORKERS):
        self.n = workers
        self.qlock = threading.Condition()
        self.q = []            # queued item ids (front = most urgent)
        self.queued = set()
        self.busy = set()
        self.last_done = {}
        self.last_fail = {}
        self.wake = threading.Event()
        self.started = False

    # ------------------------------------------------------------- lifecycle
    def start(self):
        if self.started:
            return
        self.started = True
        for i in range(self.n):
            threading.Thread(target=self._worker, name="warm-%d" % i, daemon=True).start()
        threading.Thread(target=self._feeder, name="warm-feed", daemon=True).start()
        threading.Thread(target=self._ping_watcher, name="warm-pings", daemon=True).start()
        for i in range(2):
            threading.Thread(target=self._prefix_loop, name="warm-prefix-%d" % i, daemon=True).start()

    def _prefix_loop(self):
        """Cache the opening bytes of hot MP4 streams so playback starts instantly."""
        from . import prefix
        time.sleep(12)
        while True:
            try:
                if prefix.stream_active():
                    time.sleep(4)
                    continue
                n = prefix.warm_hot()
            except Exception:  # noqa: BLE001
                n = 0
            time.sleep(40 if n else 90)

    def _ping_watcher(self):
        """Drain cross-process warm requests written by the web process."""
        while True:
            try:
                ids = db.take_warm_pings()
                if ids:
                    self.enqueue(ids, front=True, skip_recent=True)
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.25)

    def pending(self):
        with self.qlock:
            return len(self.q) + len(self.busy)

    def kick(self):
        """Ask the feeder to re-scan the home screen now."""
        self.wake.set()

    # ----------------------------------------------------------------- queue
    def enqueue(self, ids, front=False, skip_recent=True):
        now = time.time()
        added = 0
        with self.qlock:
            seq = list(ids)
            if front:
                seq = list(reversed(seq))
            for i in seq:
                if not i or i in self.queued or i in self.busy:
                    continue
                if skip_recent:
                    d = self.last_done.get(i, 0)
                    f = self.last_fail.get(i, 0)
                    if now - d < DONE_SKIP or now - f < FAIL_SKIP:
                        continue
                self.queued.add(i)
                if front:
                    self.q.insert(0, i)
                else:
                    self.q.append(i)
                added += 1
            if added:
                self.qlock.notify_all()
        return added

    def ping(self, item_id):
        """Client hover/visibility ping: warm now, ahead of everything else."""
        self.enqueue([item_id], front=True, skip_recent=True)

    def _take(self):
        with self.qlock:
            while not self.q:
                self.qlock.wait(timeout=1.0)
            item_id = self.q.pop(0)
            self.queued.discard(item_id)
            self.busy.add(item_id)
            return item_id

    def _release(self, item_id, ok):
        with self.qlock:
            self.busy.discard(item_id)
            if ok:
                self.last_done[item_id] = time.time()
                self.last_fail.pop(item_id, None)
            else:
                self.last_fail[item_id] = time.time()
            if len(self.last_done) > 4000:
                cutoff = time.time() - 7200
                self.last_done = {k: v for k, v in self.last_done.items() if v > cutoff}
            if len(self.last_fail) > 4000:
                cutoff = time.time() - 3600
                self.last_fail = {k: v for k, v in self.last_fail.items() if v > cutoff}

    # ---------------------------------------------------------------- worker
    def _worker(self):
        while True:
            item_id = self._take()
            ok = False
            try:
                ok = self._warm(item_id)
            except Exception:  # noqa: BLE001
                ok = False
            self._release(item_id, ok)

    def _warm(self, item_id):
        from . import health
        if item_id.startswith("e:"):
            ep = db.get_episode(item_id[2:])
            if not ep or not health.usable(ep["source"]):
                return False
            catalog.resolve_stream(ep)
            return True
        it = db.get_item(item_id)
        # breaker open: the feeder also drops these, this is a second guard
        if it and not health.usable(it["source"]):
            return False
        it, eps = catalog.ensure_detail(item_id)
        if not it:
            return False
        if not eps:
            return False
        if not health.usable(it["source"]):
            return False
        catalog.resolve_stream(eps[0])
        return True

    def _backfill_ids(self, limit=10):
        """Series that were catalogued but whose detail page was never scraped.

        Sources whose breaker is open are skipped entirely, so a dead host
        costs zero requests from the warmer until it recovers.
        """
        from . import health
        out = []
        try:
            rows = db.conn().execute(
                "SELECT i.id, i.source FROM items i WHERE i.kind='series' AND i.canonical=1 "
                "AND COALESCE(i.hidden,0)=0 AND i.ep_count=0 "
                "ORDER BY (i.source='laroza') DESC, i.added DESC LIMIT 260").fetchall()
        except Exception:
            return out
        for r in rows:
            i = r["id"]
            if not health.usable(r["source"]):
                continue
            try:
                if db.meta_get("detail:" + i) or db.meta_get("detail_fail:" + i) \
                        or db.meta_get("page_sync:" + i):
                    continue
            except Exception:
                continue
            out.append(i)
            if len(out) >= limit:
                break
        return out

    # ---------------------------------------------------------------- feeder
    def _feeder(self):
        while True:
            try:
                from . import health
                ids = catalog.home_ids()
                try:
                    ids = ids + catalog.browse_ids()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    ids = ids + self._backfill_ids(10)
                except Exception:  # noqa: BLE001
                    pass
                # drop anything whose source breaker is open: a dead site
                # should never eat warmer slots
                try:
                    up = {s for s in health.SOURCES if health.usable(s)}
                    keep = []
                    for i in ids:
                        it = db.get_item(i)
                        if it and it.get("source") in up:
                            keep.append(i)
                            continue
                        if i.startswith("e:"):
                            ep = db.get_episode(i[2:])
                            if ep and ep.get("source") in up:
                                keep.append(i)
                    ids = keep
                except Exception:  # noqa: BLE001
                    pass
                self.enqueue(ids, front=False, skip_recent=True)
            except Exception:  # noqa: BLE001
                pass
            self.wake.wait(HOME_REFRESH)
            self.wake.clear()


warmer = Warmer()
