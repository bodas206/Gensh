"""Source adapter: laroza1.forum (PHP Melody "echo" template behind Cloudflare).

Content model on Laroza:
  * Movies / plays / programs  -> category listing cards are video.php?vid=ID pages.
  * Series                     -> view-serie1.php?ser=ID pages hold every season and
                                  every episode of the show in one page.
  * Category listings of series -> episode cards + series links (footer/cards); only
                                  the series links are harvested, episodes come from
                                  the series pages themselves.
  * Playback                   -> video.php?vid=ID -> play.php?vid=ID -> mp5.okhd.site
                                  embed -> packed JS -> signed HLS master.m3u8.
                                  The HLS CDN checks `Referer` against the embed URL.
"""
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, urljoin
from urllib.parse import urlparse, parse_qs

from bs4 import BeautifulSoup

from .. import net, util
from ..packer import unpack
from ..util import base_title, clean, season_of, to_int, year_of

BASE = "https://laroza1.forum/"
UA = net.UA
REFERER = BASE
FETCH_HEADERS = {"User-Agent": UA}

# (label, category slug, kind of cards on its listing page)
CATEGORIES = [
    ("مسلسلات عربية", "arabic-series46", "series"),
    ("مسلسلات رمضان 2026", "ramadan-2026", "series"),
    ("مسلسلات تركية", "turkish-3isk-seriess48", "series"),
    ("مسلسلات أجنبية", "english-series10", "series"),
    ("مسلسلات هندية", "11indian-series", "series"),
    ("مسلسلات آسيوية", "6-asya", "series"),
    ("مسلسلات أنمي وكرتون", "6-anime-series", "series"),
    ("أفلام عربية", "arabic-movies35", "movie"),
    ("أفلام أجنبية", "all_movies_13", "movie"),
    ("أفلام هندية", "indian-movies9", "movie"),
    ("أفلام أنمي", "anime-movies-7", "movie"),
    ("أفلام مدبلجة", "7-aflammdblgh", "movie"),
    ("أفلام تركية", "8-aflam3isk", "movie"),
    ("أفلام آسيوية", "6-asian-movies", "movie"),
]

RAMADAN_YEARS = [
    (2026, "ramadan-2026"), (2025, "13-ramadan-2025"), (2024, "30-ramadan-2024"),
    (2023, "10-ramadan-2023"), (2022, "39-ramadan-2022"), (2021, "24ramadan-2021"),
    (2020, "9ramadan-2020"), (2019, "ramadan-2019"), (2018, "ramadan-2018"),
    (2017, "ramadan-2017"), (2016, "ramadan-2016"), (2015, "ramadan-2015"),
    (2014, "ramadan-2014"), (2013, "ramadan-2013"),
]
RAMADAN_LABELS = {slug: "مسلسلات رمضان %d" % y for y, slug in RAMADAN_YEARS}
CAT_BY_SLUG = {slug: (label, kind) for label, slug, kind in CATEGORIES}
CAT_BY_SLUG.update({slug: (RAMADAN_LABELS[slug], "series") for _, slug in RAMADAN_YEARS})

# every category whose listing cards are episodes (series are indexed separately)
SERIES_CATS = [c for c in CATEGORIES if c[2] == "series"] + [
    (RAMADAN_LABELS[s], s, "series") for _, s in RAMADAN_YEARS
]
MOVIE_CATS = [c for c in CATEGORIES if c[2] == "movie"]
SERIES_INDEX_SLUG = "__series__"


# ------------------------------------------------------------------ fetching
def _is_blocked(html):
    """Cloudflare / anti-bot interstitial served with HTTP 200."""
    low = (html or "").lower()
    if "just a moment" in low and len(low) < 12000:
        return True
    if "cf-chl" in low or "challenge-platform" in low or "attention required" in low:
        if len(low) < 12000:
            return True
    if "enable javascript and cookies to continue" in low:
        return True
    return False


def fetch_html(url, tries=3):
    """GET a laroza page with the desktop UA + site referer; follows the
    meta-refresh redirect old series ids use (view-serie1.php?ser=old -> new)."""
    last = None
    for attempt in range(tries):
        try:
            r = net.get(url, referer=BASE, headers={"User-Agent": UA},
                        timeout=(6, 15), retries=0)
            if r.status_code == 429 or r.status_code >= 500:
                last = RuntimeError("laroza http %s" % r.status_code)
                time.sleep(0.6 * (attempt + 1))
                continue
            if r.status_code >= 400:
                raise RuntimeError("laroza http %s" % r.status_code)
            html = r.text
            if len(html or "") < 300:
                last = RuntimeError("laroza short response")
                time.sleep(0.5 * (attempt + 1))
                continue
            m = re.search(
                r'HTTP-EQUIV=["\']?Refresh["\']?[^>]*CONTENT=["\']\d+;\s*URL=([^"\']+)',
                html, re.I)
            if m and len(html) < 3000:
                url = urljoin(BASE, m.group(1))
                continue
            if _is_blocked(html):
                last = RuntimeError("laroza blocked")
                time.sleep(0.8 * (attempt + 1))
                continue
            return html
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(0.35 * (attempt + 1))
    raise last or RuntimeError("laroza fetch failed")


def fetch(url):
    """GET a laroza page with the headers the site expects (desktop UA + referer)."""
    r = net.get(url, referer=REFERER, headers=FETCH_HEADERS,
                timeout=(5, 14), retries=1)
    if r.status_code >= 400:
        raise RuntimeError("laroza http %s" % r.status_code)
    return r.text


def cat_url(slug, page=1):
    if page <= 1:
        return BASE + "category.php?cat=" + slug
    return BASE + "category.php?cat=%s&page=%d&order=DESC" % (slug, page)


def series_index_url(page=1):
    if page <= 1:
        return BASE + "moslslat4.php"
    return BASE + "moslslat4.php?page=%d" % page


def _max_page(html):
    pages = [int(x) for x in re.findall(r"[?&](?:amp;)?page=(\d+)", html)]
    return max(pages) if pages else 0


# ----------------------------------------------------------------- text utils
_PRE = re.compile(
    r"^\s*(?:مشاهدة\s+)?(?:فيلم|مسرحية|مسرحيه|مسلسل|برنامج|حلقة|حلقه|أنمي|انمي|كرتون|عرض)\s+")
_SUF = re.compile(
    r"\s*(?:كامل(?:ة)?\s*)?(?:اون\s*لاين|أون\s*لاين|اونلاين)?\s*"
    r"(?:HD|hd|جودة\s+(?:عالية|عادية))?\s*$")


def clean_video_title(raw):
    t = clean(raw)
    for _ in range(3):
        t2 = _PRE.sub("", t, count=1).strip()
        if t2 == t:
            break
        t = t2
    for _ in range(3):
        t2 = _SUF.sub("", t).strip(" -–|:")
        if t2 == t or not t2:
            break
        t = t2
    return t or clean(raw)


def _ar_word_val(w):
    if w in util._UNIT_F:
        return util._UNIT_F[w]
    if w in util._TENS_F:
        return util._TENS_F[w]
    if w in util._ORD_F:
        return util._ORD_F[w]
    if w.startswith("و") and len(w) > 1:
        r = w[1:]
        if r in util._UNIT_F:
            return util._UNIT_F[r]
        if r in util._TENS_F:
            return util._TENS_F[r]
        if r in util._ORD_F:
            return util._ORD_F[r]
    return 0


def _ar_number(phrase):
    key = re.sub(r"\s+", " ", util._fold(phrase or "")).strip()
    key = re.sub(r"\s+(?:و\s*)?(?:ال)?(?:اخيرة|اخيره|اخير)$", "", key).strip()
    toks = key.split()
    for n in (3, 2, 1):
        if len(toks) >= n and " ".join(toks[:n]) in util._ORD_F:
            return util._ORD_F[" ".join(toks[:n])]
    total = 0
    for w in toks[:2]:
        v = _ar_word_val(w)
        if not v:
            break
        total += v
    return total


def ep_num_from_text(text, fallback=0):
    t = util._DIAC.sub("", text or "")
    m = re.search(r"(?:الحلقة|الحلقه|حلقة|حلقه)\s*(\d{1,4})", t)
    if m:
        return int(m.group(1))
    m = re.search(r"(?:الحلقة|الحلقه|حلقة|حلقه)\s+([\u0600-\u06FF][\u0600-\u06FF\s]*)", t)
    if m:
        n = _ar_number(m.group(1))
        if n:
            return n
    m = re.search(r"\b(\d{1,4})\b", t)
    if m:
        return int(m.group(1))
    return fallback


def _iso_duration(v):
    m = re.match(r"P?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", (v or "").strip(), re.I)
    if not m or not any(m.groups()):
        return ""
    h, mi, s = (to_int(x, 0) for x in m.groups())
    if h:
        return "%d:%02d:%02d" % (h, mi, s)
    if mi:
        return "%d:%02d" % (mi, s)
    return ""


def _vid_of(url):
    m = re.search(r"[?&]vid=([A-Za-z0-9]+)", url or "")
    if m:
        return m.group(1)
    return (url or "").strip().strip("/").split("/")[-1]


def _series_of(url):
    m = re.search(r"[?&]ser=([A-Za-z0-9]+)", url or "")
    return m.group(1) if m else ""


# ------------------------------------------------------------------ listings
def _cards(html):
    """Raw video cards from a category/search listing (dedup by vid)."""
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    for wrap in soup.select(".pm-video-thumb"):
        a = wrap.find("a", href=re.compile(r"video\.php\?vid="))
        if not a:
            continue
        vid = _vid_of(a.get("href", ""))
        if not vid or vid in seen:
            continue
        seen.add(vid)
        raw_title = clean(a.get("title") or a.get_text(" ", strip=True))
        if not raw_title:
            continue
        img = wrap.find("img")
        poster = ""
        if img:
            poster = img.get("data-original-thumbnail") or img.get("data-src") or img.get("src") or ""
        if poster:
            poster = urljoin(BASE, poster)
        dur = wrap.select_one(".pm-label-duration")
        quality = ""
        lab = wrap.select_one(".ribon .hot, .pm-video-labels span")
        if lab:
            quality = clean(lab.get_text())
        out.append({
            "vid": vid,
            "raw_title": raw_title,
            "poster": poster,
            "duration": clean(dur.get_text()) if dur else "",
            "quality": quality,
            "url": BASE + "video.php?vid=" + vid,
        })
    return out


def parse_listing(html, kind="movie", cat=None):
    """Movie/play/program cards from a listing or search page (series listings
    only carry episodes, which are indexed from the series pages instead)."""
    if kind != "movie":
        return []
    out = []
    for c in _cards(html):
        raw = c["raw_title"]
        title = clean_video_title(raw)
        if not title:
            continue
        out.append({
            "id": "laroza:movie:" + c["vid"],
            "source": "laroza",
            "kind": "movie",
            "title": title,
            "base_title": base_title(title),
            "season": 0,
            "ep_num": 0,
            "poster": c["poster"],
            "backdrop": c["poster"],
            "year": year_of(title) or year_of(raw),
            "rating": 0.0,
            "quality": c["quality"] or "HD",
            "ep_count": 0,
            "genres": "",
            "plot": "",
            "url": c["url"],
            "duration": c["duration"],
            "cat": cat or "",
        })
    return out


def parse_series_links(html, cat=None):
    """Series pages linked from a listing / series index (moslslat4.php cards or
    category footers). Titles are cleaned but filled in properly on detail."""
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "view-serie" not in href or "ser=" not in href:
            continue
        ser = _series_of(urljoin(BASE, href))
        if not ser or ser in seen:
            continue
        raw_title = clean(a.get("title") or a.get_text(" ", strip=True))
        if not raw_title or len(raw_title) < 2:
            continue
        seen.add(ser)
        img = a.find("img")
        if img is None:
            par = a.find_parent("li") or a.find_parent("article")
            if par is not None:
                img = par.find("img")
        poster = ""
        if img is not None:
            src = img.get("data-original-thumbnail") or img.get("data-src") or img.get("src") or ""
            if src and "placeholder" not in src:
                src = src.strip()
                if src.startswith("/thumbs/") or src.startswith("thumbs/"):
                    src = "uploads/" + src.lstrip("/")
                elif src.startswith("/uploads/"):
                    src = src.lstrip("/")
                poster = urljoin(BASE, src)
        title = util.clean_series_title(raw_title) or raw_title
        ns = util.numeric_season(title)
        out.append({
            "id": "laroza:series:" + ser,
            "source": "laroza",
            "kind": "series",
            "title": title,
            "base_title": base_title(title),
            "season": (ns[1] if ns else 0) or season_of(raw_title) or 1,
            "ep_num": 0,
            "poster": poster,
            "backdrop": poster,
            "year": year_of(raw_title),
            "rating": 0.0,
            "quality": "HD",
            "ep_count": 0,
            "genres": "",
            "plot": "",
            "url": BASE + "view-serie1.php?ser=" + ser,
            "duration": "",
            "cat": cat or "",
        })
    return out


# ------------------------------------------------------------------- details
def _meta_pairs(soup):
    out = {}
    for div in soup.select(".ls-display-metadata > div, .ls-metadata-panel dl > div"):
        dt, dd = div.find("dt"), div.find("dd")
        if dt and dd:
            out[clean(dt.get_text(" ", strip=True))] = clean(dd.get_text(" ", strip=True))
    return out


def _info_cats(soup, selector):
    box = soup.select_one(selector)
    if box is None:
        box = soup.select_one(".lr-episode-info .video-category-line")
    if box is None:
        return []
    out = []
    for a in box.find_all("a", href=True):
        m = re.search(r"cat=([A-Za-z0-9_\-]+)", a.get("href", ""))
        if m:
            c = "laroza:" + m.group(1)
            if c not in out:
                out.append(c)
    return out


def _year_from_plot(plot):
    m = re.search(r"(?:عام|سنة|إنتاج|انتاج|عرض)\s*[:]?\s*(19\d{2}|20[0-2]\d)", plot or "")
    return m.group(1) if m else ""


def _add_ep(a, holder, season, eps, seen, seq):
    href = urljoin(BASE, a["href"])
    if "video.php?vid=" not in href:
        return False
    vid = _vid_of(href)
    if not vid or vid in seen:
        return False
    text = clean(a.get("title") or "")
    if not text:
        ct = holder.select_one(".ls-card-title") if hasattr(holder, "select_one") else None
        if ct is not None:
            text = clean(ct.get_text(" ", strip=True))
        if not text:
            text = clean(a.get_text(" ", strip=True))
    if not text:
        lbl = holder.select_one(".ls-badge") if hasattr(holder, "select_one") else None
        text = clean(lbl.get_text(" ", strip=True)) if lbl is not None else ""
    num = to_int(holder.get("data-episode"), 0) if hasattr(holder, "get") else 0
    if not num and hasattr(holder, "select_one"):
        badge = holder.select_one(".ls-badge")
        if badge is not None:
            bm = re.search(r"\d+", badge.get_text(" ", strip=True))
            if bm:
                num = int(bm.group(0))
    if not num:
        num = ep_num_from_text(text, 0)
    if not num:
        num = seq + 1
    seen.add(vid)
    poster = ""
    if hasattr(holder, "find"):
        img = holder.find("img")
        if img is not None:
            src = img.get("src") or img.get("data-src") or ""
            if src:
                poster = urljoin(BASE, src)
    eps.append({
        "id": "laroza:ep:" + vid,
        "source": "laroza",
        "season": season,
        "num": num,
        "title": text or ("الحلقة %d" % num),
        "poster": poster,
        "url": href,
        "duration": "",
    })
    return True


def _parse_series_episodes(soup, item):
    eps, seen = [], set()
    panels = soup.select(".ls-season-panel")
    if panels:
        for pi, panel in enumerate(panels):
            season = (to_int(panel.get("data-season"), 0)
                      or season_of(panel.get("aria-label") or "")
                      or (pi + 1))
            cards = panel.select(".ls-card")
            if cards:
                seq = 0
                for card in cards:
                    a = card.find("a", href=True)
                    if not a:
                        continue
                    if _add_ep(a, card, season, eps, seen, seq):
                        seq += 1
            else:
                seq = 0
                for a in panel.find_all("a", href=True):
                    if "video.php?vid=" not in a["href"]:
                        continue
                    if _add_ep(a, a, season, eps, seen, seq):
                        seq += 1
    else:
        box = soup.select_one("#ls-episodes")
        if box is not None:
            seq = 0
            for a in box.find_all("a", href=True):
                if "video.php?vid=" not in a["href"]:
                    continue
                if _add_ep(a, a, 1, eps, seen, seq):
                    seq += 1
    eps.sort(key=lambda e: (e["season"], e["num"], e["id"]))
    return eps


def parse_detail(html, item):
    soup = BeautifulSoup(html, "html.parser")
    patch, eps = {}, []
    url = item.get("url") or ""
    is_series = item.get("kind") == "series" or "view-serie" in url

    if is_series:
        h1 = soup.find("h1")
        raw_t = clean(h1.get_text(" ", strip=True)) if h1 else ""
        title = (util.clean_series_title(raw_t)
                 or util.clean_series_title(item.get("title") or "")
                 or item.get("title") or "")
        if title:
            patch["title"] = title
            patch["base_title"] = base_title(title)
            ns = util.numeric_season(title)
            patch["season"] = (ns[1] if ns else 0) or season_of(raw_t) or item.get("season") or 1
        og = soup.find("meta", property="og:image")
        poster = urljoin(BASE, og.get("content")) if og and og.get("content") else ""
        if not poster:
            img = soup.select_one(".ls-poster img, .lr-series-art img")
            if img is not None:
                src = img.get("data-original-thumbnail") or img.get("data-src") or img.get("src") or ""
                if src:
                    poster = urljoin(BASE, src)
        if poster:
            patch["poster"] = patch["backdrop"] = poster
        desc = soup.select_one(".ls-description")
        plot = clean(desc.get_text(" ", strip=True))[:900] if desc is not None else ""
        if not plot:
            ogd = soup.find("meta", property="og:description")
            plot = clean(ogd.get("content", ""))[:900] if ogd else ""
        if plot:
            patch["plot"] = plot
        meta = _meta_pairs(soup)
        year = meta.get("سنة العرض") or year_of(meta.get("بداية العرض", "")) or year_of(title)
        if year:
            patch["year"] = year_of(year) or year
        if meta.get("التصنيف"):
            patch["genres"] = meta["التصنيف"][:160]
        if meta.get("نوع العمل"):
            patch["_work_type"] = meta["نوع العمل"]
        if meta.get("البلد"):
            patch["_country"] = meta["البلد"]
        if meta.get("فريق العمل"):
            patch["_cast"] = meta["فريق العمل"][:240]
        cats = _info_cats(soup, ".ls-info")
        if cats:
            patch["_cats"] = cats
        eps = _parse_series_episodes(soup, item)
        return patch, eps

    h1 = soup.find("h1")
    raw_t = clean(h1.get_text(" ", strip=True)) if h1 else ""
    if not raw_t:
        ogt = soup.find("meta", property="og:title")
        raw_t = clean(ogt.get("content", "")) if ogt else (item.get("title") or "")
    title = clean_video_title(raw_t) or item.get("title") or ""
    if title:
        patch["title"] = title
        patch["base_title"] = base_title(title)
    poster = ""
    for prop in ("thumbnailUrl",):
        t = soup.find("meta", attrs={"itemprop": prop})
        if t and t.get("content"):
            poster = t["content"]
            break
    if not poster:
        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            poster = og["content"]
    if poster:
        patch["poster"] = patch["backdrop"] = urljoin(BASE, poster)
    d = soup.select_one(".pm-video-description [itemprop=description], .pm-video-description")
    plot = clean(d.get_text(" ", strip=True)) if d is not None else ""
    if not plot:
        dm = (soup.find("meta", attrs={"itemprop": "description"})
              or soup.find("meta", property="og:description")
              or soup.find("meta", attrs={"name": "description"}))
        if dm:
            plot = clean(dm.get("content", ""))
    if plot:
        patch["plot"] = plot[:900]
    yr = year_of(title) or year_of(raw_t) or _year_from_plot(plot)
    if yr:
        patch["year"] = yr
    dur = soup.find("meta", attrs={"itemprop": "duration"})
    if dur and dur.get("content"):
        ds = _iso_duration(dur["content"])
        if ds:
            patch["duration"] = ds
    cats = _info_cats(soup, ".video-category-line")
    if cats:
        patch["_cats"] = cats
        if not patch.get("genres"):
            labels = [CAT_BY_SLUG.get(c.split(":", 1)[-1], ("", ""))[0] for c in cats]
            labels = [l for l in labels if l]
            if labels:
                patch["genres"] = ", ".join(dict.fromkeys(labels))[:160]
    return patch, eps


# --------------------------------------------------------------- live search
def _parent_series(vid):
    """Episode video page -> (ser_id, raw series title) or (None, '')."""
    try:
        html = fetch_html(BASE + "video.php?vid=" + vid, tries=2)
    except Exception:  # noqa: BLE001
        return None, ""
    m = re.search(r"view-serie1?\.php\?ser=([A-Za-z0-9]+)", html)
    if not m:
        return None, ""
    return m.group(1), ""


def search(q):
    """Live laroza search -> catalog items (series via parent lookup, plus movies)."""
    try:
        html = fetch_html(BASE + "search.php?keywords=" + quote(q), tries=2)
    except Exception:  # noqa: BLE001
        return []
    cards = _cards(html)
    if not cards:
        return []
    movies, ep_cards = [], []
    for c in cards:
        raw = c["raw_title"]
        if re.search(r"(?:ال)?حلق[ةه]", raw):
            ep_cards.append(c)
        else:
            movies.append(c)
    out = []
    # movie cards keep their real ids (detail page fills the rest)
    for c in movies[:12]:
        title = clean_video_title(c["raw_title"])
        if not title:
            continue
        out.append({
            "id": "laroza:movie:" + c["vid"],
            "source": "laroza", "kind": "movie", "title": title,
            "base_title": base_title(title), "season": 0, "ep_num": 0,
            "poster": c["poster"], "backdrop": c["poster"],
            "year": year_of(title) or year_of(c["raw_title"]), "rating": 0.0,
            "quality": c["quality"] or "HD", "ep_count": 0, "genres": "",
            "plot": "", "url": c["url"], "duration": c["duration"], "cat": "",
        })
    # episode cards: map each to its parent series page
    ep_cards = ep_cards[:10]
    seen_ser = set()
    if ep_cards:
        try:
            with ThreadPoolExecutor(max_workers=4) as ex:
                parents = list(ex.map(lambda c: _parent_series(c["vid"]), ep_cards))
        except Exception:  # noqa: BLE001
            parents = []
        for c, (ser, _t) in zip(ep_cards, parents):
            if not ser or ser in seen_ser:
                continue
            raw = c["raw_title"]
            m = re.search(r"\s*(?:ال)?حلق[ةه].*$", raw)
            base_raw = raw[:m.start()].strip() if m else raw
            title = (util.clean_series_title(base_raw)
                     or util.clean_series_title(c["raw_title"]))
            if not title:
                continue
            seen_ser.add(ser)
            ns = util.numeric_season(title)
            out.append({
                "id": "laroza:series:" + ser,
                "source": "laroza", "kind": "series", "title": title,
                "base_title": base_title(title),
                "season": (ns[1] if ns else 0) or season_of(base_raw) or 1,
                "ep_num": 0, "poster": c["poster"], "backdrop": c["poster"],
                "year": year_of(title), "rating": 0.0, "quality": "HD",
                "ep_count": 0, "genres": "", "plot": "",
                "url": BASE + "view-serie1.php?ser=" + ser, "duration": "", "cat": "",
            })
    return out


# ----------------------------------------------------------------- resolving
_IFRAME = re.compile(r"<iframe[^>]+src=[\"']([^\"']+)[\"']", re.I)
_M3U8 = re.compile(r"https?://[^\s\"'<>\\]+?\.m3u8[^\s\"'<>\\]*", re.I)
_PACKED = "eval(function(p,a,c,k,e,d)"

_embed_cache = {}
_embed_lock = threading.Lock()
EMBED_TTL = 6 * 3600


def _fetch_embed(url):
    r = net.get(url, referer=BASE, headers={"User-Agent": UA},
                timeout=(5, 12), retries=1)
    if r.status_code >= 400:
        raise RuntimeError("laroza embed http %s" % r.status_code)
    return r.text


def resolve(video_url):
    """video.php?vid=ID -> play.php -> embed -> packed JS -> signed m3u8.

    Returns {"kind": "hls", "url": master, "referer": embed_url}; the embed URL
    is the referer the HLS CDN requires for the playlist, variants, AES key and
    every segment.
    """
    vid = _vid_of(video_url or "")
    if not vid:
        raise RuntimeError("bad laroza url")
    now = time.time()
    emb = None
    with _embed_lock:
        hit = _embed_cache.get(vid)
        if hit and now - hit[1] < EMBED_TTL:
            emb = hit[0]
    if not emb:
        play = BASE + "play.php?vid=" + vid
        page = fetch_html(play)
        m = _IFRAME.search(page)
        if not m:
            mm = _M3U8.search(page)
            if mm:
                return {"kind": "hls", "url": mm.group(0), "referer": BASE}
            raise RuntimeError("no embed frame")
        emb = urljoin(BASE, m.group(1))
        with _embed_lock:
            _embed_cache[vid] = (emb, now)
    try:
        page = _fetch_embed(emb)
    except Exception:
        with _embed_lock:
            _embed_cache.pop(vid, None)
        raise
    if _PACKED in page:
        page = unpack(page)
    mm = _M3U8.search(page)
    if not mm:
        im = _IFRAME.search(page)
        if im:
            emb2 = urljoin(emb, im.group(1))
            page = _fetch_embed(emb2)
            if _PACKED in page:
                page = unpack(page)
            mm = _M3U8.search(page)
            if mm:
                emb = emb2
    if not mm:
        with _embed_lock:
            _embed_cache.pop(vid, None)
        raise RuntimeError("stream not found")
    return {"kind": "hls", "url": mm.group(0), "referer": emb}
