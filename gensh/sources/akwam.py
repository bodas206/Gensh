"""Source adapter: akwam.ss"""
import json
import re
from urllib.parse import unquote, urljoin

from bs4 import BeautifulSoup

from .. import net
from ..util import base_title, clean, ep_number, season_of, to_float, to_int, year_of

BASE = "https://akwam.ss/"

IMG = "https://img-akwam.dl365s.com/"


def poster_urls(raw):
    """Derive (poster 2:3, backdrop 16:9) from an akwam image url."""
    if not raw:
        return "", ""
    if "/uploads/" not in raw:
        return raw, raw
    key = raw.split("/uploads/", 1)[1]
    return IMG + "thumb/400x585/uploads/" + key, IMG + "thumb/1280x720/uploads/" + key


def search(q):
    """Live akwam search -> listing items (both series and movies)."""
    from urllib.parse import quote
    html = net.text(BASE + "search?q=" + quote(q), timeout=(4, 10), retries=1)
    return parse_listing(html, "series", cat="")


def list_urls(kind, page):
    if kind == "movie":
        return BASE + ("movies" if page <= 1 else "movies?page=%d" % page)
    return BASE + ("series" if page <= 1 else "series?page=%d" % page)


def parse_listing(html, kind, cat=None):
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    for box in soup.select(".entry-box"):
        a = box.select_one("h3.entry-title a") or box.select_one("a[href*='/series/'], a[href*='/movie/']")
        if not a:
            continue
        href = urljoin(BASE, a["href"])
        m = re.search(r"/(series|movie)/(\d+)/", href)
        if not m:
            continue
        k, nid = m.group(1), m.group(2)
        if nid in seen:
            continue
        seen.add(nid)

        title = clean(a.get_text(" ", strip=True)) or clean(a.get("title"))
        img = box.select_one("img")
        raw = ""
        if img:
            raw = img.get("data-src") or img.get("src") or ""
        poster, backdrop = poster_urls(raw)

        rating = 0.0
        rl = box.select_one(".label.rating")
        if rl:
            rating = to_float(re.sub(r"[^\d.]", "", rl.get_text()), 0)
        quality = ""
        ql = box.select_one(".label.quality")
        if ql:
            quality = clean(ql.get_text())
        eps = 0
        el = box.select_one(".label.series")
        if el:
            eps = to_int(re.sub(r"[^\d]", "", el.get_text()), 0)

        badges = [clean(b.get_text()) for b in box.select(".badge")]
        year = next((b for b in badges if re.fullmatch(r"(19|20)\d{2}", b)), "") or year_of(title)
        genres = ", ".join(b for b in badges if b and not re.fullmatch(r"(19|20)\d{2}", b))

        out.append({
            "id": "akwam:%s:%s" % (k, nid),
            "source": "akwam",
            "kind": "movie" if k == "movie" else "series",
            "title": title,
            "base_title": base_title(title),
            "season": season_of(title),
            "poster": poster,
            "backdrop": backdrop or poster,
            "year": year,
            "rating": rating,
            "quality": quality,
            "ep_count": eps if k == "series" else 0,
            "genres": genres,
            "plot": "",
            "url": href,
            "cat": cat or "",
        })
    return out


def _meta(soup, prop):
    t = soup.find("meta", property=prop)
    return clean(t.get("content", "")) if t else ""


def parse_detail(html, item):
    soup = BeautifulSoup(html, "html.parser")
    patch = {}
    h1 = soup.find("h1")
    title = clean(h1.get_text(" ", strip=True)) if h1 else ""
    title = title or _meta(soup, "og:title") or item.get("title", "")
    title = re.sub(r"\s*\|\s*اكوام\s*$", "", title)
    patch["title"] = title
    patch["base_title"] = base_title(title)
    patch["season"] = season_of(title)

    big = soup.select_one('img[src*="thumb/260x380"], img[src*="thumb/1920x600"]')
    raw = big.get("src") if big else _meta(soup, "og:image")
    poster, backdrop = poster_urls(raw or "")
    if not backdrop:
        backdrop = _meta(soup, "og:image")
    if poster:
        patch["poster"], patch["backdrop"] = poster, backdrop or poster
    patch["plot"] = _meta(soup, "og:description")[:900]

    head = soup.find("h1")
    scope = head.find_parent("div", class_="row") if head else soup
    text = clean(scope.get_text(" ", strip=True)) if scope else ""

    m = re.search(r"السنة\s*:\s*((?:19|20)\d{2})", text)
    if m:
        patch["year"] = m.group(1)
    m = re.search(r"الجودة\s*:\s*([^ ]+(?:\s*-\s*\w+)?)", text)
    if m:
        patch["quality"] = clean(m.group(1))
    m = re.search(r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)", text)
    if m:
        patch["rating"] = to_float(m.group(2) if to_float(m.group(2)) <= 10 else m.group(1), 0)
    m = re.search(r"(?:انتاج|البلد)\s*:\s*([\u0600-\u06FF ]+)", text)
    if m:
        patch["country"] = clean(m.group(1))
    genres = [clean(a.get_text()) for a in soup.select('a[href*="?category="]')]
    if genres:
        patch["genres"] = ", ".join(dict.fromkeys(g for g in genres if g))[:160]

    eps = []
    if item.get("kind") == "series":
        eps = _parse_episodes(soup, item)
    else:
        # Only accept the watch links that belong to THIS movie (the page can
        # carry related-movie links in sidebars). Each quality tab gives one.
        nid = (item.get("id") or "").split(":")[-1]
        quals = _movie_qualities(soup, nid)
        if quals:
            eps = [{
                "id": "akwam:ep:" + nid,
                "source": "akwam",
                "season": 1,
                "num": 1,
                "title": patch["title"],
                "poster": poster,
                "url": quals[0]["url"],
                "duration": "",
                "qualities": quals,
            }]
    if item.get("kind") == "series":
        sibs = _sibling_seasons(soup)
        if sibs:
            patch["_seasons"] = sibs
    return patch, eps


def _own_watch(href, nid):
    return bool(nid) and bool(re.search(r"/watch/\d+/%s(?:/|$)" % re.escape(nid), href))


def _movie_qualities(soup, nid):
    """All quality tabs (1080p/720p/480p...) -> their watch pages for this movie."""
    labels = {}
    for a in soup.select(".header-tabs a[href^='#tab-']"):
        labels[a["href"].lstrip("#")] = clean(a.get_text(" ", strip=True)) or a["href"].lstrip("#")
    out, seen = [], set()
    boxes = soup.select(".tab-content.quality") or soup.select(".tab-content")
    for box in boxes:
        label = labels.get(box.get("id") or "", "")
        for a in box.select("a[href*='/watch/']"):
            href = urljoin(BASE, a["href"])
            if not _own_watch(href, nid):
                continue
            if not label:
                m = re.search(r"/(\d+)p[./]", href, re.I)
                label = (m.group(1) + "p") if m else "جودة"
            if label in seen:
                continue
            seen.add(label)
            out.append({"label": label, "url": href})
    if not out:
        # fallback: plain own watch links, order given by the page
        for a in soup.select("a.link-show[href*='/watch/'], .qualities a[href*='/watch/']"):
            href = urljoin(BASE, a["href"])
            if not _own_watch(href, nid) or href in seen:
                continue
            seen.add(href)
            out.append({"label": "جودة %d" % (len(out) + 1), "url": href})
    return out


def _sibling_seasons(soup):
    """'مواسم اخرى' widget on an akwam series page -> other season pages.

    The site reuses id="series-episodes" for both the episodes widget and the
    other-seasons widget, so tell them apart by whether they link to episodes.
    """
    out, seen = [], set()
    for box in soup.select("#series-episodes"):
        if box.select_one("a[href*='/episode/']"):
            continue
        for a in box.find_all("a", href=True):
            href = urljoin(BASE, a["href"])
            m = re.search(r"/series/(\d+)(?:/|$)", href)
            if not m:
                continue
            key = m.group(1)
            text = clean(a.get_text(" ", strip=True))
            if not text:
                continue
            if key in seen:
                continue
            seen.add(key)
            out.append({"id": "akwam:series:" + key, "title": text, "url": href})
    return out


def _parse_episodes(soup, item):
    """Episodes come ONLY from this series' own episodes widget.

    The widget repeats each episode twice (title + thumbnail links) and the
    source sometimes carries two different episode ids for the same number:
    keep one (first in page order) per episode number.
    """
    eps = []
    boxes = [b for b in soup.select("#series-episodes") if b.select_one("a[href*='/episode/']")]
    if not boxes:
        return eps
    season = int(item.get("season") or 0)
    if season <= 1:
        season = season_of(item.get("title", "")) or 1
    seen_eids, seen_nums = set(), set()
    for container in boxes:
      for a in container.find_all("a", href=True):
        href = urljoin(BASE, a["href"])
        m = re.search(r"/episode/(\d+)(?:/|$)", href)
        if not m:
            continue
        eid = m.group(1)
        if eid in seen_eids:
            continue
        href_u = unquote(href)
        text = clean(a.get_text(" ", strip=True))
        num = 0
        mm = re.search(r"الحلقة-(\d+)|الحلقه-(\d+)|-(\d+)/?$", href_u)
        if mm:
            num = int(next(g for g in mm.groups() if g))
        if not num:
            num = ep_number(text, 0)
        if num and num in seen_nums:
            continue
        seen_eids.add(eid)
        if num:
            seen_nums.add(num)
        img = a.find("img")
        poster = ""
        if img:
            poster = img.get("data-src") or img.get("src") or ""
        if not text:
            text = "حلقة " + (str(num) if num else "")
        eps.append({
            "id": "akwam:ep:" + eid,
            "source": "akwam",
            "season": season,
            "num": num or (len(eps) + 1),
            "title": re.sub(r"\s*:\s*مسلسل.*$", "", text).strip() or text,
            "poster": poster,
            "url": href,
            "duration": "",
        })
    eps.sort(key=lambda e: (e["num"], e["id"]))
    return eps


# ---------------------------------------------------------------- resolving

_SRC = re.compile(r"<source[^>]+src=[\"']([^\"']+)[\"'][^>]*?(?:size=[\"'](\d+)[\"'])?", re.I)
_MP4 = re.compile(r"https?://[^\s\"'<>\\]+?\.mp4[^\s\"'<>\\]*", re.I)
_M3U8 = re.compile(r"https?://[^\s\"'<>\\]+?\.m3u8[^\s\"'<>\\]*", re.I)


_SRC_TAG = re.compile(r"<source\b[^>]*>", re.I | re.S)
_ATTR_SRC = re.compile(r"src\s*=\s*[\"']([^\"']+)[\"']", re.I)
_ATTR_SIZE = re.compile(r"size\s*=\s*[\"'](\d+)p?[\"']", re.I)
_RES_IN_NAME = re.compile(r"(?<!\d)(2160|1440|1080|720|480|360|240)p(?!\d)", re.I)


def _source_qualities(page):
    """All direct MP4 sources on an akwam watch page, highest quality first."""
    out, seen = [], set()
    for tag in _SRC_TAG.findall(page):
        ms = _ATTR_SRC.search(tag)
        if not ms:
            continue
        url = ms.group(1)
        if url in seen:
            continue
        seen.add(url)
        mz = _ATTR_SIZE.search(tag)
        h = int(mz.group(1)) if mz else 0
        if not h:
            mr = _RES_IN_NAME.search(url)
            h = int(mr.group(1)) if mr else 0
        label = ("%dp" % h) if h else "جودة %d" % (len(out) + 1)
        out.append({"label": label, "height": h, "url": url})
    if len(out) > 1 and any(q["height"] for q in out):
        out.sort(key=lambda q: -q["height"])
    # same label twice -> number them so keys stay unique
    labels = {}
    for q in out:
        n = labels.get(q["label"], 0) + 1
        labels[q["label"]] = n
        if n > 1:
            q["label"] = "%s-%d" % (q["label"], n)
    return out


def resolve(ep_url):
    """Watch page -> direct media url + every direct quality on that page."""
    if "/watch/" in ep_url:
        page = net.text(ep_url, referer=BASE, timeout=(4, 9), retries=1)
    else:
        html = net.text(ep_url, referer=BASE, timeout=(4, 9), retries=1)
        links = re.findall(r"https://akwam\.ss/watch/[^\s\"'<>]+", html)
        mw = re.search(r"/(?:movie|episode|series)/(\d+)/", ep_url)
        if mw:
            # never grab a related movie's watch link
            own = [l for l in links if re.search(r"/watch/\d+/%s(?:/|$)" % mw.group(1), l)]
            links = own or links
        if not links:
            raise RuntimeError("no watch page")
        watch = links[0]
        page = net.text(watch, referer=BASE, timeout=(4, 9), retries=1)

    m3 = _M3U8.search(page)
    if m3:
        return {"kind": "hls", "url": m3.group(0), "referer": BASE, "qualities": []}

    quals = _source_qualities(page)
    if quals:
        return {"kind": "mp4", "url": quals[0]["url"], "referer": BASE,
                "qualities": [{"label": q["label"], "url": q["url"]} for q in quals]}

    m = _MP4.search(page)
    if m:
        return {"kind": "mp4", "url": m.group(0), "referer": BASE, "qualities": []}

    ld = re.search(r'"contentUrl":"(.*?)"', page)
    if ld:
        return {"kind": "mp4", "url": ld.group(1).replace("\\/", "/"), "referer": BASE, "qualities": []}
    raise RuntimeError("stream not found")
