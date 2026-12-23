"""Source adapter: shofha.tv (PHP Melody "echo" template).

Shofha is an *episode-only* site: there is no series detail page, every
/watch.php?vid=ID page is one episode (or a movie) carrying rich schema.org
metadata:

    itemprop="name"             مسلسل المرسى الحلقة 79 التاسعة والسبعون
    itemprop="episodeNumber"    79
    itemprop="seasonNumber"     1
    itemprop="partOfSeries"     المرسى
    itemprop="genre"            مسلسلات خليجية
    itemprop="duration"         PT40M35S
    itemprop="thumbnailUrl"     https://w.shofha.tv/uploads/thumbs/...
    itemprop="uploadDate"       2026-02-09T03:44:18+0200

Catalog model:
  * Categories (category.php?cat=SLUG&page=N) list 40 cards per page.
  * Series are reconstructed by grouping episodes on (series name, season):
    every episode becomes a row of the canonical series item; the series item
    is emitted by :func:`built_series` with the newest episode's poster.
  * Movies (no الحلقة in the title) stay single items.
  * Playback: watch.php?vid -> embed.php?vid -> iframe (either a direct MP4 on
    a rotating CDN host or a liiivideo/playerjs embed with packed JS -> signed
    HLS master.m3u8).  Both are returned in the form catalog.resolve_stream
    expects.
"""
import re
import threading
import time
from urllib.parse import quote, urljoin, urlparse

from bs4 import BeautifulSoup

from .. import net, util
from ..packer import unpack

NAME = "shofha"
BASE = "https://w.shofha.tv/"
DOMAINS = ("shofha.tv", "www.shofha.tv")
REFERER = BASE

# (label, slug, kind) — the slugs the site exposes; every one except the
# "adult" / empty listings currently returns 40 cards per page.
CATEGORIES = [
    ("مسلسلات عربية", "arabic-series", "series"),
    ("مسلسلات مصرية", "egyptian-series", "series"),
    ("مسلسلات خليجية", "khaliji-series", "series"),
    ("مسلسلات تركية", "turkish-series", "series"),
    ("مسلسلات أجنبية", "english-series", "series"),
    ("مسلسلات آسيوية", "asian-series", "series"),
    ("مسلسلات هندية", "indian-series", "series"),
    ("مسلسلات كورية", "korean-series", "series"),
    ("مسلسلات صينية", "chinese-series", "series"),
    ("مسلسلات يابانية", "japanese-series", "series"),
    ("مسلسلات تايلاندية", "thai-series", "series"),
    ("مسلسلات مدبلجة", "dubbed-series", "series"),
    ("أنمي", "anime-series", "series"),
    ("رمضان", "ramadan-series", "series"),
    ("أفلام عربي", "arabic-movies", "movie"),
    ("أفلام أجنبي", "english-movies", "movie"),
    ("أفلام هندي", "indian-movies", "movie"),
    ("أفلام تركية", "turkish-movies", "movie"),
    ("أفلام كورية", "korean-movies", "movie"),
    ("أفلام آسيوية", "asian-movies", "movie"),
    ("أفلام يابانية", "japanese-movies", "movie"),
    ("أفلام أنمي", "anime-movies", "movie"),
]

# Ramadan catalogues per year (the slug above is the current-season hub).
HUB_CATS = [(l, s, k) for l, s, k in CATEGORIES]

SERIES_INDEX_SLUG = "arabic-series"

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
FETCH_HEADERS = {"User-Agent": _UA}

_EP_TITLE_RE = re.compile(r"(?:ال)?حلق[ةه]\s*(?:رقم\s*)?(\d{1,4})")
_SEASON_RE = re.compile(r"(?:ال)?موسم\s*(\d{1,2})|(?:\bS)\s?(\d{1,2})\b")
_EP_SUFFIX_RE = re.compile(
    r"\s*(?:\(?\s*(?:ال)?(?:حلق[ةه])\s*(?:رقم\s*)?\d{1,4}(?:\s+[\u0600-\u06FF\s]+?)?"  # الحلقة 79 التاسعة والسبعون
    r"|\s*(?:\(ال)?(?:أخيرة|اخيرة)\)?"                                  # (الأخيرة)
    r"|\s*مترجمة?|\s*مدبلجة?"                                        # مترجمة / مدبلجة
    r"|\s*كاملة?)\s*\)?\s*$")


def _clean(t):
    return re.sub(r"\s+", " ", t or "").strip()


def _is_blocked(html):
    low = (html or "").lower()
    return "access denied" in low or "attention required" in low and "cloudflare" in low


def fetch_html(url, tries=3):
    for attempt in range(tries):
        try:
            r = net.get(url, referer=REFERER, headers=FETCH_HEADERS,
                        timeout=(5, 14), retries=0, verify=False)
        except Exception:  # noqa: BLE001
            time.sleep(1 + attempt)
            continue
        code = r.status_code
        html = r.text
        try:
            r.close()
        except Exception:  # noqa: BLE001
            pass
        if code < 400 and not _is_blocked(html):
            return html
        time.sleep(1 + attempt)
    raise RuntimeError("shofha fetch failed: %s" % url)


def catalog_url(slug, page=1):
    u = BASE + "category.php?cat=" + quote(slug)
    if page and page > 1:
        u += "&page=%d" % page
    return u


def cat_url(slug, page=1):
    return catalog_url(slug, page)


def series_index_url(page=1):
    return catalog_url(SERIES_INDEX_SLUG, page)


def fetch(url):
    html = fetch_html(url)
    return parse_detail(html, {"url": url, "source": NAME})


def _max_page(html):
    pages = [int(x) for x in re.findall(r"[?&](?:amp;)?page=(\d+)", html or "")]
    return max(pages) if pages else 0


def _vid_of(url):
    m = re.search(r"[?&]vid=([A-Za-z0-9]+)", url or "")
    return m.group(1) if m else ""


def _parse_cards(html):
    """Cards from a category/search page: [{vid, title, poster, duration}]."""
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    for wrap in soup.select(".pm-video-thumb"):
        a = wrap.find("a", href=re.compile(r"watch\.php\?vid="))
        if not a:
            continue
        vid = _vid_of(a.get("href", ""))
        if not vid or vid in seen:
            continue
        seen.add(vid)
        title = _clean(a.get("title") or "")
        if not title:
            h3 = wrap.select_one("h3.caption")
            title = _clean(h3.get_text(" ", strip=True)) if h3 else ""
        if not title:
            continue
        img = wrap.find("img")
        poster = ""
        if img:
            poster = (img.get("data-echo") or img.get("data-src")
                      or img.get("src") or "")
            if poster and not poster.startswith("http"):
                poster = urljoin(BASE, poster)
        # the template ships a placeholder before lazy-load; prefer data-echo
        if poster and "echo-lzld" in poster:
            poster = (img.get("data-echo") or poster) if img else poster
            if not poster.startswith("http"):
                poster = urljoin(BASE, poster)
        dur = wrap.select_one(".pm-label-duration")
        out.append({
            "vid": vid,
            "title": title,
            "poster": poster,
            "duration": _clean(dur.get_text()) if dur else "",
            "url": BASE + "watch.php?vid=" + vid,
        })
    return out


# ------------------------------------------------------------------- titles
_SUFFIXES = ("مترجمة", "مدبلجة", "مترجم", "مدبلج")


def split_episode_title(raw):
    """(series_title, season, episode, suffix) from an episode card title.

    ``مسلسل المرسى الحلقة 79 التاسعة والسبعون`` -> ('المرسى', 1, 79, '')
    ``مسلسل Hijack الموسم 2 الحلقة 4 مترجمة``     -> ('Hijack', 2, 4, 'مترجمة')
    ``مسلسل مرعشلي الحلقة 80 (الأخيرة) مدبلجة``   -> ('مرعشلي', 1, 80, 'مدبلجة')
    """
    t = _clean(raw)
    if not t:
        return "", 1, 0, ""
    suffix = ""
    for s in _SUFFIXES:
        if t.endswith(s):
            suffix = s
            t = t[: -len(s)].strip()
            break
    season = 1
    m = _SEASON_RE.search(t)
    if m:
        season = int(m.group(1) or m.group(2) or 1)
        t = (t[:m.start()] + " " + t[m.end():]).strip()
    ep = 0
    m = _EP_TITLE_RE.search(t)
    if m:
        ep = int(m.group(1))
        t = t[:m.start()].strip()
    else:
        m = re.search(r"(?:ال)?حلق[ةه]\s+", t)
        if m:
            t = t[:m.start()].strip()
    t = re.sub(r"\(?\s*(?:ال)?(?:أخيرة|اخيرة)\s*\)?", "", t).strip()
    t = re.sub(r"^\s*(?:مشاهدة\s+)?(?:مسلسل|أنمي|انمي|فيلم|مسرحية|عرض)\s+", "", t).strip()
    t = re.sub(r"\s+", " ", t).strip(" -–|:()")
    return t, max(1, season), ep, suffix


def is_episode_title(raw):
    return bool(_EP_TITLE_RE.search(raw or "") or re.search(r"(?:ال)?حلق[ةه]\s", raw or ""))


def series_id_for(title):
    """Canonical series id derived from the clean series title."""
    return "shofha:series:" + util.norm(title)


def series_item_for(raw_title, poster="", url="", vid="", upload="", duration=""):
    """Build the canonical series row from an episode card title."""
    name, season, ep, suffix = split_episode_title(raw_title)
    name = name or _clean(raw_title)
    title = name + (" " + suffix if suffix else "")
    fam = util.family_key(NAME, title, "series") or ("shofha:" + util.norm(title))
    sid = series_id_for(title)
    return {
        "id": sid,
        "source": NAME,
        "kind": "series",
        "title": title,
        "base_title": util.base_title(title) or name,
        "season": season,
        "ep_num": ep,
        "poster": poster,
        "backdrop": poster,
        "year": "",
        "rating": 0.0,
        "quality": "HD",
        "ep_count": 1,
        "genres": "",
        "plot": "",
        "url": url,
        "family": fam,
        "canonical": 1,
        "ep_hint": 1,
        "extra": "",
    }


def movie_item_for(card, cat_slug=""):
    title = _clean(card.get("title") or "")
    title = re.sub(r"^\s*(?:مشاهدة\s+)?فيلم\s+", "", title).strip() or title
    title = re.sub(r"\s+", " ", title)
    return {
        "id": "shofha:movie:" + card["vid"],
        "source": NAME,
        "kind": "movie",
        "title": title,
        "base_title": util.base_title(title) or title,
        "season": 0,
        "ep_num": 0,
        "poster": card.get("poster") or "",
        "backdrop": card.get("poster") or "",
        "year": "",
        "rating": 0.0,
        "quality": "HD",
        "ep_count": 1,
        "genres": "",
        "plot": "",
        "url": card.get("url") or (BASE + "watch.php?vid=" + card["vid"]),
        "family": "",
        "canonical": 1,
        "ep_hint": 1,
        "extra": "",
    }


def parse_listing(html, kind="movie", cat=None):
    """Cards from a listing page.

    Series listings are episode cards: each episode is returned as a *series
    member* item (canonical=0, hidden=1) carrying its episode number; the
    canonical series row is whatever the indexer/upsert builds from the
    family.  Movies are plain movie rows.
    """
    out = []
    for c in _parse_cards(html):
        if is_episode_title(c["title"]):
            name, season, ep, suffix = split_episode_title(c["title"])
            title = (name or c["title"]) + (" " + suffix if suffix else "")
            fam = util.family_key(NAME, title, "series") or ("shofha:" + util.norm(title))
            out.append({
                "id": "shofha:ep:" + c["vid"],
                "source": NAME,
                "kind": "series",
                "title": title,
                "base_title": util.base_title(title) or name,
                "season": season,
                "ep_num": ep,
                "poster": c["poster"],
                "backdrop": c["poster"],
                "year": "",
                "rating": 0.0,
                "quality": "HD",
                "ep_count": 1,
                "genres": "",
                "plot": "",
                "url": c["url"],
                "family": fam,
                "canonical": 0,
                "hidden": 1,
                "ep_hint": 1,
                "extra": "",
                "cat": cat or "",
            })
        else:
            m = movie_item_for(c, cat or "")
            m["cat"] = cat or ""
            out.append(m)
    return out


def parse_detail(html, item):
    """Watch page -> (patch, episodes).  One watch page = one episode."""
    soup = BeautifulSoup(html, "html.parser")
    patch, eps = {}, []

    def meta(**attrs):
        t = soup.find("meta", attrs=attrs)
        return _clean(t.get("content", "")) if t and t.get("content") else ""

    h1 = soup.find("h1")
    raw_title = _clean(h1.get_text(" ", strip=True)) if h1 else ""
    if not raw_title:
        raw_title = meta(itemprop="name") or meta(property="og:title") or item.get("title") or ""
    raw_title = re.sub(r"\s*-\s*شوفها\s*TV\s*$", "", raw_title).strip()

    series_name = ""
    ps = soup.find(attrs={"itemprop": "partOfSeries"})
    if ps is not None:
        nm = ps.find("meta", attrs={"itemprop": "name"})
        if nm and nm.get("content"):
            series_name = _clean(nm["content"])
    ep_num = 0
    try:
        ep_num = int(meta(itemprop="episodeNumber") or 0)
    except ValueError:
        ep_num = 0
    try:
        season = int(meta(itemprop="seasonNumber") or 0) or 0
    except ValueError:
        season = 0
    is_ep = ep_num > 0 or bool(series_name) or is_episode_title(raw_title)

    poster = meta(itemprop="thumbnailUrl") or meta(itemprop="image") or meta(property="og:image")
    if poster and not poster.startswith("http"):
        poster = urljoin(BASE, poster)
    plot = meta(itemprop="description") or meta(property="og:description")
    genre = meta(itemprop="genre")
    duration = ""
    dur_raw = meta(itemprop="duration")
    m = re.match(r"P?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", dur_raw or "", re.I)
    if m and any(m.groups()):
        h, mi, s = (int(x or 0) for x in m.groups())
        duration = ("%d:%02d:%02d" % (h, mi, s)) if h else ("%d:%02d" % (mi, s))
    upload = meta(itemprop="uploadDate")
    year = ""
    ym = re.search(r"\b(20\d{2})\b", upload or "")
    if not ym:
        ym = re.search(r"\b(20\d{2})\b", plot or "")
    if ym:
        year = ym.group(1)

    if is_ep:
        name, tseason, trect_ep, suffix = split_episode_title(raw_title)
        title = series_name or name or raw_title
        if suffix:
            title = title + " " + suffix
        season = season or tseason or 1
        ep_num = ep_num or trect_ep or 0
        patch.update({
            "title": title,
            "base_title": util.base_title(title) or title,
            "poster": poster or item.get("poster") or "",
            "backdrop": poster or item.get("poster") or "",
            "plot": plot or "",
            "year": year,
            "genres": genre or "",
            "quality": "HD",
            "duration": duration,
        })
        if not patch["poster"]:
            patch["poster"] = patch["backdrop"] = ""
        ep_title = ("الحلقة %d" % ep_num) if ep_num else raw_title
        eps.append({
            "id": "shofha:ep:" + (_vid_of(item.get("url") or "") or _vid_of(meta(itemprop="url")) or
                                  util.norm(raw_title)),
            "source": NAME,
            "season": season,
            "num": ep_num or 1,
            "title": ep_title,
            "poster": poster or "",
            "url": item.get("url") or meta(itemprop="url") or "",
            "duration": duration,
        })
        return patch, eps

    # movie
    title = re.sub(r"^\s*(?:مشاهدة\s+)?فيلم\s+", "", raw_title).strip() or raw_title
    patch.update({
        "title": title,
        "base_title": util.base_title(title) or title,
        "poster": poster or "",
        "backdrop": poster or "",
        "plot": plot or "",
        "year": year,
        "genres": genre or "",
        "quality": "HD",
        "duration": duration,
    })
    return patch, eps


# -------------------------------------------------------------- live search
def search(q):
    """Shofha search -> catalog items (series reconstructed from episodes)."""
    try:
        html = fetch_html(BASE + "search.php?keywords=" + quote(q), tries=2)
    except Exception:  # noqa: BLE001
        return []
    cards = _parse_cards(html)
    if not cards:
        return []
    out, seen_ser, seen_mov = [], set(), set()
    for c in cards:
        if is_episode_title(c["title"]):
            it = series_item_for(c["title"], c["poster"], c["url"], c["vid"],
                                 duration=c.get("duration"))
            if it["id"] in seen_ser:
                continue
            seen_ser.add(it["id"])
            out.append(it)
            if len(seen_ser) >= 8:
                break
    for c in cards:
        if is_episode_title(c["title"]):
            continue
        it = movie_item_for(c)
        if it["id"] in seen_mov:
            continue
        seen_mov.add(it["id"])
        out.append(it)
        if len(seen_mov) >= 8:
            break
    return out


# ---------------------------------------------------------------- resolving
_IFRAME = re.compile(r"<iframe[^>]+(?:id=[\"']video-frame[\"'][^>]+)?src=[\"']([^\"']+)[\"']", re.I)
_SRCSET = re.compile(r"src=[\"'](https?://[^\"']+\.(?:mp4|m3u8)[^\"']*)[\"']", re.I)
_PACKED = "eval(function(p,a,c,k,e,d)"

_embed_cache = {}
_embed_lock = threading.Lock()
EMBED_TTL = 3 * 3600


def _fetch_embed(url):
    # net.get infers a source from the host and returns early when that
    # source's breaker is open — but these are shofha's playback hosts
    # (liiivideo / vidspeed / govid / vk), not laroza.  Go straight through
    # the shared session for non-shofha hosts.
    host = urlparse(url).netloc.lower() if "://" in url else ""
    if "shofha.tv" not in host:
        r = net.session().get(url, headers=dict(FETCH_HEADERS, Referer=REFERER),
                              timeout=(6, 16), verify=False)
        if r.status_code >= 400:
            raise RuntimeError("shofha embed http %s" % r.status_code)
        return r.text
    r = net.get(url, referer=REFERER, headers=FETCH_HEADERS,
                timeout=(5, 14), retries=1, verify=False)
    if r.status_code >= 400:
        raise RuntimeError("shofha embed http %s" % r.status_code)
    return r.text


def _resolve_server(src):
    """One server URL -> stream dict or raise.

    Handles direct MP4 / HLS, liiivideo-style playerjs embeds (packed JS),
    and nested iframes.  VK embeds return a genericRuntimeError so the
    caller can fall through to the next <option> server in the embed page.
    """
    lower = src.lower().split("?")[0]
    if lower.endswith(".m3u8"):
        return {"kind": "hls", "url": src, "referer": BASE}
    if lower.endswith(".mp4"):
        return {"kind": "mp4", "url": src, "referer": BASE}
    if "vk.com/video_ext" in src:
        raise RuntimeError("vk embed needs js")

    page = _fetch_embed(src)
    if _PACKED in page:
        page = unpack(page)
    mm = re.search(r"https?://[^\"'\s<>\\]+\.m3u8[^\"'\s<>\\]*", page, re.I)
    if not mm:
        im = re.search(r"<iframe[^>]+src=[\"']([^\"']+)[\"']", page, re.I)
        if im:
            nxt = urljoin(src, im.group(1))
            page2 = _fetch_embed(nxt)
            if _PACKED in page2:
                page2 = unpack(page2)
            mm = re.search(r"https?://[^\"'\s<>\\]+\.m3u8[^\"'\s<>\\]*", page2, re.I)
            if mm:
                src = nxt
    if not mm:
        raise RuntimeError("shofha: stream not found")
    return {"kind": "hls", "url": mm.group(0), "referer": src}


def resolve(video_url):
    """watch.php?vid -> embed.php -> stream source.

    The embed page lists one or more server <option> URLs (direct MP4 on a
    rotating CDN host, direct HLS like govid.live, a liiivideo/playerjs embed
    whose packed JS yields a signed HLS master m3u8, or vk.com which we can't
    play).  We try the iframe server first, then every <option> in order and
    return the first one that resolves.
    """
    import html as _html
    vid = _vid_of(video_url or "")
    if not vid:
        raise RuntimeError("bad shofha url")
    now = time.time()
    emb_page = None
    with _embed_lock:
        hit = _embed_cache.get(vid)
        if hit and now - hit[1] < EMBED_TTL:
            emb_page = hit[0]
    if not emb_page:
        emb_page = _fetch_embed(BASE + "embed.php?vid=" + vid)
        with _embed_lock:
            _embed_cache[vid] = (emb_page, now)

    # candidate server URLs: iframe src first (unescape &amp;), then every <option> value
    cands = []
    m = _IFRAME.search(emb_page) or _SRCSET.search(emb_page)
    if m:
        u = _html.unescape(m.group(1).strip())
        cands.append(urljoin(BASE, u))
    for om in re.finditer(r"<option[^>]+value=[\"']([^\"']+)[\"']", emb_page, re.I):
        u = _html.unescape(om.group(1).strip())
        if u and u not in cands:
            cands.append(u)

    last_err = None
    for raw in cands:
        src = _html.unescape(urljoin(BASE, raw))
        try:
            return _resolve_server(src)
        except Exception as e:  # noqa: BLE001
            last_err = e
            continue
    with _embed_lock:
        _embed_cache.pop(vid, None)
    raise RuntimeError("shofha: stream not found (%s)" % (last_err or "no servers"))
