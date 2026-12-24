"""Source adapter: ddramacafe-tv.skin"""
import re
import time
from urllib.parse import urljoin, urlparse, parse_qs

from bs4 import BeautifulSoup

from .. import net
from ..packer import unpack
from ..util import (base_title, clean, ep_number, is_series_stub, norm, season_of, to_float, to_int, year_of)

BASE = "https://dramacafe-tv1.click/"
# The entry host redirects to a short-lived mirror; keep probing the stable
# entry host instead of persisting a flaky redirect target as the base.
PIN_BASE = True
# dramacafe-tv1.click answers in ~0.5s where the older .skin host often takes
# 15s+ on a cold connection, so it is the preferred entry host when it answers.
_FALLBACK_BASE = "https://ddramacafe-tv.skin/"
_OLD_HOST = re.compile(r"^https?://[a-z0-9.-]*dramacafe-tv\.net(?=/|$)", re.I)

# Cloudflare in front of this host rejects a browser-like ``Accept:
# text/html,...`` header combo with a flat 403 (915-byte page), while a plain
# ``User-Agent`` (or ``Accept: */*``) sails through.  Keep the default headers
# from net.get()/the session and override with what actually passes.
FETCH_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                              "AppleWebKit/537.36 (KHTML, like Gecko) "
                              "Chrome/131.0.0.0 Safari/537.36",
                 # Cloudflare returns its 915-byte 403 for the session's full
                 # Accept (...application/xml;q=0.9,*/*;q=0.8) header; a plain
                 # text/html Accept is accepted.
                 "Accept": "text/html"}


def canon_url(u):
    """Old mirror hosts (w1/w3/cc.dramacafe-tv.net) are dead: pin to BASE."""
    if not u:
        return u
    return _OLD_HOST.sub(BASE.rstrip("/"), u)

# (label, cat slug, kind) - main rows used on the home screen
CATEGORIES = [
    ("أفلام عربي", "aflam-araby2", "movie"),
    ("أفلام أجنبي", "aflam-agnaby", "movie"),
    ("أفلام هندي", "aflam-hindi", "movie"),
    ("أفلام كرتون", "aflam-cartoon", "movie"),
    ("أفلام تركي", "Turkish-Movies", "movie"),
    ("أفلام مدبلجة", "Dubbed-Movies", "movie"),
    ("مسلسلات عربية", "moslslat-arabia", "series"),
    ("مسلسلات أجنبية", "moslslat-agnaby", "series"),
    ("مسلسلات تركية", "moslslat-turkya", "series"),
    ("مسلسلات مدبلجة", "moslslat-modablaja", "series"),
    ("مسلسلات هندي", "moslslat-hindia", "series"),
    ("مسلسلات أنمي", "moslslat-anime", "series"),
    ("مسلسلات رمضان 2026", "Ramdan-Series-2026", "series"),
    ("دراما كافيه", "dramacafe-series", "series"),
]

# ddr's older Ramadan catalogues are normal series categories; Ramadan 2026 and
# the Ramadan TV shows only exist as "files" listings of episode pages, so their
# parent series are discovered by those episode pages (see ramadan_series()).
RAMADAN_CATS = [
    ("مسلسلات رمضان 2025", "moslsla-ramadan-2025", "series"),
    ("مسلسلات رمضان 2024", "ramadan-2024", "series"),
    ("مسلسلات رمضان 2023", "ramadan-2023", "series"),
    ("مسلسلات رمضان 2022", "1ramdan-2022", "series"),
]
CATEGORIES += RAMADAN_CATS
RAMADAN_DISCOVER = [
    ("Ramdan-Series-2026", "2026"),
    ("Ramdan-TVshaw", "2025"),
]
RAMADAN_YEAR_BY_CAT = {
    "Ramdan-Series-2026": "2026", "Ramdan-TVshaw": "2025", "moslsla-ramadan-2025": "2025",
    "ramadan-2024": "2024", "ramadan-2023": "2023", "1ramdan-2022": "2022",
}


def cat_url(cat, page=1):
    if page <= 1:
        return BASE + "category.php?cat=" + cat
    return BASE + "category.php?cat=%s&page=%d&order=DESC" % (cat, page)


def listing_urls(cat, pages):
    return [cat_url(cat, p) for p in range(1, pages + 1)]


def search(q):
    """Live ddr search -> listing items."""
    from urllib.parse import quote
    html = net.text(BASE + "search.php?keywords=" + quote(q), timeout=(4, 10), retries=1, headers=FETCH_HEADERS)
    return parse_listing(html, cat="search")


def _pick_img(tag):
    img = tag.find("img")
    if not img:
        return ""
    for attr in ("data-echo", "data-src", "src"):
        v = img.get(attr)
        if v and "echo-lzld" not in v and "placeholder" not in v:
            return canon_url(urljoin(BASE, v))
    return ""


def parse_listing(html, cat=None):
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = canon_url(urljoin(BASE, a["href"]))
        kind = None
        if "watch.php?vid=" in href:
            kind = "movie"
            key = parse_qs(urlparse(href).query).get("vid", [""])[0]
        elif "view-serie.php" in href:
            kind = "series"
            q = parse_qs(urlparse(href).query)
            key = (q.get("id") or q.get("name") or [href])[0]
        else:
            continue
        if not key or key in seen:
            continue
        seen.add(key)

        title = clean(a.get("title") or a.get_text(" ", strip=True))
        if not title or len(title) < 3:
            li = a.find_parent("li") or a.parent
            title = clean(li.get_text(" ", strip=True)) if li else title
        if not title:
            continue
        if kind == "movie" and is_series_stub(title):
            # single episode leaked into a movie listing: episodes belong to
            # their series template only, never as standalone cards
            continue

        li = a.find_parent("li") or a.find_parent("div", class_="thumbnail") or a.parent
        poster = _pick_img(a)
        if not poster and li:
            poster = _pick_img(li)
        dur = ""
        if li:
            d = li.select_one(".pm-label-duration")
            if d:
                dur = clean(d.get_text())

        out.append({
            "id": "ddr:%s:%s" % (kind, key),
            "source": "ddr",
            "kind": kind,
            "title": title,
            "base_title": base_title(title),
            "season": season_of(title) or 1,
            "ep_num": 0,
            "poster": poster,
            "backdrop": poster,
            "year": year_of(title),
            "rating": 0.0,
            "quality": "HD" if "HD" in title.upper() else "",
            "ep_count": 0,
            "genres": "",
            "plot": "",
            "url": href,
            "duration": dur,
            "cat": cat or "",
        })
    return out


def parse_detail(html, item):
    soup = BeautifulSoup(html, "html.parser")
    patch = {}
    title = ""
    h1 = soup.find("h1")
    if h1:
        title = clean(h1.get_text(" ", strip=True))
    if not title:
        og = soup.find("meta", property="og:title")
        title = clean(og.get("content", "")) if og else item.get("title", "")
    patch["title"] = re.sub(r"\s*[-|]\s*دراما كافيه\s*$", "", title) or item.get("title", "")

    ogimg = soup.find("meta", property="og:image")
    if ogimg and ogimg.get("content"):
        patch["poster"] = patch["backdrop"] = canon_url(urljoin(BASE, ogimg["content"]))
    else:
        for img in soup.find_all("img"):
            src = img.get("data-echo") or img.get("src") or ""
            if "uploads/thumbs/" in src and "logo" not in src:
                patch["poster"] = patch["backdrop"] = canon_url(urljoin(BASE, src))
                break

    desc = soup.find("meta", attrs={"name": "description"})
    if desc and desc.get("content"):
        patch["plot"] = clean(desc["content"])[:900]
    patch["year"] = year_of(patch.get("title", "")) or item.get("year", "")
    patch["base_title"] = base_title(patch["title"])
    patch["season"] = season_of(patch["title"])

    eps = _parse_series_episodes(soup, item)
    return patch, eps


def _ep_poster(li, base= BASE):
    for img in li.find_all("img"):
        v = img.get("data-echo") or img.get("data-src") or img.get("src")
        if v and "echo-lzld" not in v:
            return urljoin(base, v)
    return ""


def _parse_series_episodes(soup, item):
    # Movies / single videos have no episodes: never scan the whole page, or
    # related-video widgets would be mistaken for episodes of this item.
    if item.get("kind") != "series":
        return []
    eps, seen = [], set()
    # season blocks: buttons openCity(event, 'Season1')
    blocks = []
    for btn in soup.find_all(attrs={"onclick": re.compile(r"openCity")}):
        m = re.search(r"openCity\(event,\s*'([^']+)'", btn.get("onclick", ""))
        if not m:
            continue
        sid = m.group(1)
        label = clean(btn.get_text(" ", strip=True))
        div = soup.find(id=sid)
        if div is None:
            continue
        s = season_of(label) or season_of(sid) or (len(blocks) + 1)
        blocks.append((s, label, div))

    if not blocks:
        container = soup.select_one(".serie_eps")
        if container is None:
            return []  # no episode list on the page -> don't guess
        blocks = [(1, "الموسم 1", container)]

    has_blocks = bool(blocks)
    own_base = base_title(item.get("title") or "")
    for season, label, div in blocks:
        n = 0
        fresh = {}
        for a in div.find_all("a", href=True):
            href = urljoin(BASE, a["href"])
            if "watch.php?vid=" not in href:
                continue
            vid = parse_qs(urlparse(href).query).get("vid", [""])[0]
            if not vid or vid in seen:
                continue
            seen.add(vid)
            t = clean(a.get("title") or a.get_text(" ", strip=True))
            ep_season = season
            if not has_blocks:
                # one big episode list can hold several seasons back to back:
                # "مسلسل ليه لا 2 الحلقة 1" -> season 2
                head = re.sub(r"\s*(?:ال)?حلق[ةه].*$", "", t).strip()
                s = season_of(head)
                if not s:
                    m = re.match(r"^(.*?)\s+(\d{1,2})$", head)
                    if m:
                        stem = norm(m.group(1))
                        own = norm(own_base)
                        if not own or own in stem or stem in own:
                            s = int(m.group(2))
                if s:
                    ep_season = s
            n = fresh.get(ep_season, 0) + 1
            fresh[ep_season] = n
            li = a.find_parent("li") or a.parent
            eps.append({
                "id": "ddr:ep:" + vid,
                "source": "ddr",
                "season": ep_season,
                "num": ep_number(t, n),
                "title": t or ("الحلقة %d" % n),
                "poster": _ep_poster(li) if li else "",
                "url": href,
                "duration": "",
            })
    eps.sort(key=lambda e: (e["season"], e["num"]))
    return eps


# ------------------------------------------------------- ramadan discovery
_RAMADAN_PARENT_CACHE = {}
_RAMADAN_CACHE_TTL = 12 * 3600


def ramadan_series(slug, year, fetch_budget=80):
    """Series of a "files"-style Ramadan category (episode cards only).

    Each episode page links to its parent series page (view-serie.php?name=...);
    those parents become normal series items tagged with the Ramadan category.
    Parent lookups are cached in-process so refreshes only fetch new episodes.
    """
    from concurrent.futures import ThreadPoolExecutor
    import json as _json
    page = net.text(cat_url(slug, 1), referer=BASE, timeout=(5, 12), retries=1, headers=FETCH_HEADERS)
    soup = BeautifulSoup(page, "html.parser")
    cards, seen_vid = [], set()
    for wrap in soup.select(".pm-video-thumb"):
        a = wrap.find("a", href=re.compile(r"watch\.php\?vid="))
        if not a:
            continue
        vid = parse_qs(urlparse(a["href"]).query).get("vid", [""])[0]
        title = clean(a.get("title") or a.get_text(" ", strip=True))
        if not vid or not title or vid in seen_vid:
            continue
        seen_vid.add(vid)
        cards.append((vid, title))
    now = time.time()
    todo = []
    for vid, title in cards:
        hit = _RAMADAN_PARENT_CACHE.get(vid)
        if not hit or now - hit[0] > _RAMADAN_CACHE_TTL:
            todo.append((vid, title))
    todo = todo[:fetch_budget]

    def probe(vt):
        vid, title = vt
        try:
            w = net.text(BASE + "watch.php?vid=" + vid, referer=BASE, timeout=(4, 9), retries=1, headers=FETCH_HEADERS)
        except Exception:  # noqa: BLE001
            return vid, title, None
        m = re.search(r'href=["\']([^"\']*view-serie\.php\?[^"\']+)["\']', w)
        if not m:
            return vid, title, None
        href = canon_url(urljoin(BASE, m.group(1).replace("&amp;", "&")))
        h1 = re.search(r"<h1[^>]*>(.*?)</h1>", w, re.S)
        head = clean(re.sub(r"<[^>]+>", " ", h1.group(1))) if h1 else title
        head = re.sub(r"\s*(?:ال)?حلق[ةه].*$", "", head).strip()
        return vid, title, {"url": href, "head": head or title}

    if todo:
        with ThreadPoolExecutor(max_workers=4) as ex:
            for vid, title, info in ex.map(probe, todo):
                if info:
                    _RAMADAN_PARENT_CACHE[vid] = (now, info)

    out, seen_ser = [], set()
    for vid, title in cards:
        hit = _RAMADAN_PARENT_CACHE.get(vid)
        if not hit:
            continue
        info = hit[1]
        q = parse_qs(urlparse(info["url"]).query)
        key = (q.get("name") or q.get("id") or [""])[0]
        if not key or key in seen_ser:
            continue
        seen_ser.add(key)
        t = info["head"] or re.sub(r"\s*(?:ال)?حلق[ةه].*$", "", title).strip()
        out.append({
            "id": "ddr:series:" + key,
            "source": "ddr",
            "kind": "series",
            "title": t,
            "base_title": base_title(t),
            "season": season_of(t) or 1,
            "ep_num": 0,
            "poster": "",
            "backdrop": "",
            "year": year or year_of(t),
            "rating": 0.0,
            "quality": "HD",
            "ep_count": 0,
            "genres": "",
            "plot": "",
            "url": info["url"],
            "duration": "",
            "cat": slug,
        })
    return out


# ---------------------------------------------------------------- resolving

_IFRAME = re.compile(r"<iframe[^>]+src=[\"']([^\"']+)[\"']", re.I)
_M3U8 = re.compile(r"https?://[^\s\"'<>\\]+?\.m3u8[^\s\"'<>\\]*", re.I)
_MP4 = re.compile(r"https?://[^\s\"'<>\\]+?\.mp4[^\s\"'<>\\]*", re.I)


def _abs(u, base):
    if u.startswith("//"):
        return "https:" + u
    return urljoin(base, u)


def resolve(watch_url):
    """watch.php?vid=X -> embed.php?vid=X -> player page -> (kind, url, referer).

    The watch page only wraps the very same embed URL, so fetch embed.php
    directly (one round trip less) and fall back to the watch page on failure.
    """
    deadline = time.time() + 20.0
    m = re.search(r"[?&]vid=([^&#]+)", watch_url or "")
    vid = m.group(1) if m else ""
    srcs = []
    # Fast path: the precomputed embed URL (1vid/vidspeeds) is reachable from
    # datacenter hosts where the main site throws a Cloudflare challenge.
    try:
        from .. import db as _db
        emb = _db.ddr_embed_get(vid) if vid else ""
    except Exception:  # noqa: BLE001
        emb = ""
    if emb:
        srcs.append(emb)
    if not srcs:
        html = None
        if vid:
            for host in (BASE, _FALLBACK_BASE):
                try:
                    html = net.text(host + "embed.php?vid=" + vid, referer=host, headers=FETCH_HEADERS,
                                    timeout=(4, 9), retries=1)
                except Exception:
                    html = None
                if html:
                    break
        if html is None and "vid=" in (watch_url or ""):
            html = net.text(watch_url, referer=BASE, timeout=(4, 9), retries=1, headers=FETCH_HEADERS)
        m = _IFRAME.search(html or "")
        if m:
            srcs.append(_abs(m.group(1), watch_url))
    if not srcs and "vid=" in (watch_url or ""):
        # Last chance: the /watch.php URL itself (some hosts still serve the
        # embed iframe there when embed.php has none).
        try:
            w = net.text(watch_url, referer=BASE, timeout=(4, 9), retries=1, headers=FETCH_HEADERS)
        except Exception:
            w = ""
        m = _IFRAME.search(w or "")
        if m:
            srcs.append(_abs(m.group(1), watch_url))
    if not srcs:
        raise RuntimeError("no embed frame")

    referer = BASE
    for _ in range(2):
        if not srcs or time.time() > deadline:
            break
        nxt = srcs.pop(0)
        try:
            page = net.text(nxt, referer=referer, timeout=(4, 9), retries=1, headers=FETCH_HEADERS)
        except Exception:
            continue
        referer = nxt
        if "eval(function(p,a,c,k,e,d)" in page:
            page = unpack(page)
        mm = _M3U8.search(page)
        if mm:
            return {"kind": "hls", "url": mm.group(0), "referer": referer}
        mm = _MP4.search(page)
        if mm:
            return {"kind": "mp4", "url": mm.group(0), "referer": referer}
        if time.time() < deadline:
            for im in _IFRAME.findall(page)[:1]:
                srcs.append(_abs(im, nxt))
    raise RuntimeError("stream not found")
