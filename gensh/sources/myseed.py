"""Source adapter: myseed.sbs (WordPress "MySeed" theme, 4th platform).

Content model on MySeed:
  * Movies / plays -> single WordPress posts (post categories = movie cats).
  * Series/Programs -> one `/selary/<slug>/` term page per SEASON. Its
    `.episodes__list a[href]` links are episode posts; every episode page plays
    `https://myseed.sbs/video/<post_id>.mp4` (302 -> CDN that supports Range).
  * WordPress REST (`/wp-json/wp/v2/posts`) is open: catalog post index
    (link -> post id + date + taxonomy), movies + posters, live search.
  * Sitemaps `/selary-sitemap1..N.xml` list every season page.

The catalog is therefore self-contained: the sync layer stores posters, plot,
years, genres and every episode row up front, so `catalog.ensure_detail` never
fetches a page at click/play time (SELF_CONTAINED = True).
"""
import calendar
import html as _html
import json
import os
import re
import time
import unicodedata
from urllib.parse import unquote, urlparse

from bs4 import BeautifulSoup

from .. import db, net, util
from ..util import base_title, clean, clean_series_title, season_of, to_float, to_int, year_of

NAME = "myseed"
BASE = "https://myseed.sbs/"
REFERER = BASE
VIDEO = BASE + "video/%s.mp4"
SELF_CONTAINED = True
UA = net.UA
FETCH_HEADERS = {"User-Agent": UA}
FETCH_REFERER = REFERER

# ------------------------------------------------------------- taxonomy maps
# (wp category id, Arabic label, gensh cat slug, kind, hidden from unfiltered hub)
SERIES_CATS = [
    (4, "مسلسلات أجنبية", "foreign-series", "series", False),
    (2925, "مسلسلات تركية", "turkish-series", "series", False),
    (4257, "مسلسلات عربية", "arabic-series", "series", False),
    (72239, "مسلسلات كورية", "korean-series", "series", False),
    (2496, "مسلسلات كرتون وأنمي", "cartoon-series", "series", False),
    (136792, "مسلسلات نتفليكس", "netflix-series", "series", False),
    (25308, "مسلسلات مدبلجة", "dubbed-series", "series", False),
    (76025, "مسلسلات هندية", "indian-series", "series", False),
    (318494, "مسلسلات مصرية", "egyptian-series", "series", False),
]
MOVIE_CATS = [
    (2195, "أفلام أجنبية", "foreign-movies", "movie", False),
    (325393, "أفلام عربية", "arabic-movies", "movie", False),
    (3726, "أفلام هندية", "indian-movies", "movie", False),
    (136791, "أفلام نتفليكس", "netflix-movies", "movie", False),
    (5025, "أفلام آسيوية", "asian-movies", "movie", False),
    (3482, "أفلام أنيميشن", "animation-movies", "movie", False),
    (19530, "أفلام كلاسيكية", "classic-movies", "movie", False),
    (3304, "أفلام مدبلجة", "dubbed-movies", "movie", False),
    (325394, "أفلام تركية", "turkish-movies", "movie", False),
    (579905, "أفلام أجنبية مترجمة بالمصري", "egyptian-sub-movies", "movie", False),
]
RAMADAN_YEARS = [
    (15016, 2019), (1187, 2020), (146282, 2021), (238601, 2022),
    (318535, 2023), (399250, 2024), (460072, 2025), (516323, 2026),
]
RAMADAN_CATS = [
    (cid, "رمضان %d" % y, "ramadan-%d" % y, "series", False) for cid, y in RAMADAN_YEARS
]
# ordered: movies first, plays last (plays never leak into the movies hub)
ALL_CATS = MOVIE_CATS + SERIES_CATS + RAMADAN_CATS
CAT_BY_ID = {}
for _cid, _label, _slug, _kind, _off in ALL_CATS:
    CAT_BY_ID[_cid] = {
        "id": _cid, "label": _label, "slug": _slug, "cat": "myseed:" + _slug,
        "kind": _kind, "offhub": _off,
    }
SERIES_CAT_IDS = {cid for cid, *_ in SERIES_CATS} | {cid for cid, *_ in RAMADAN_CATS}
MOVIEISH_CAT_IDS = {cid for cid, *_ in MOVIE_CATS}
MOVIE_CAT_IDS = {cid for cid in MOVIEISH_CAT_IDS if not CAT_BY_ID[cid]["offhub"]}
PLAY_CAT_IDS = {cid for cid in MOVIEISH_CAT_IDS if CAT_BY_ID[cid]["offhub"]}
OFFHUB_CATS = [CAT_BY_ID[cid]["cat"] for cid in CAT_BY_ID if CAT_BY_ID[cid]["offhub"]]

# Categories never ingested (programs, plays, songs, wwe, pc, islamiyat, sports...)
EXCLUDED_CAT_IDS = {
    494335, 5239, 19906, 2811, 31782, 3536, 230926, 36604, 11688, 62568, 28479,
    15340, 96369, 1, 165617, 245461, 403852, 470099, 2961, 327761, 239928,
    136790, 396413, 12807, 9409,
}
# hub sections exposed by /api/categories: (label, slug, kind)
HUB_CATS = [(m[1], m[2], m[3]) for m in (MOVIE_CATS + SERIES_CATS)]

# Unified Arabic genre labels (aligned with akwam/ddr spellings for facet merging)
GENRE_AR = {
    "action": "اكشن", "adventure": "مغامرة", "animation": "رسوم متحركة",
    "anime": "انيمي", "biography": "سيرة ذاتية", "comedy": "كوميديا",
    "crime": "جريمة", "documentary": "وثائقي", "drama": "دراما",
    "family": "عائلي", "fantasy": "فانتازيا", "history": "تاريخي",
    "horror": "رعب", "music": "موسيقى", "musical": "موسيقى", "mystery": "غموض",
    "romance": "رومانسي", "science fiction": "خيال علمي", "sci-fi": "خيال علمي",
    "sci-fi & fantasy": "خيال علمي وفانتازيا", "sport": "رياضة",
    "thriller": "اثارة", "war": "حرب", "war & politics": "حرب وسياسة",
    "western": "غربي", "action & adventure": "اكشن ومغامرة", "kids": "اطفال",
    "reality": "واقعي", "reality-tv": "واقعي", "talk": "حواري",
    "talk show": "حواري", "news": "اخبار", "soap": "دراما", "tv movie": "فيلم تلفزيوني",
    "mini-series": "مسلسل قصير", "short": "قصير", "film-noir": "نوار",
    "game show": "مسابقات", "مسابقات": "مسابقات", "reality tv": "واقعي",
    "اكشن": "اكشن", "أكشن": "اكشن", "كوميديا": "كوميديا", "كوميدي": "كوميديا",
    "دراما": "دراما", "جريمة": "جريمة", "رعب": "رعب", "اثارة": "اثارة",
    "إثارة": "اثارة", "رومانسي": "رومانسي", "خيال علمي": "خيال علمي",
    "مغامرة": "مغامرة", "فانتازيا": "فانتازيا", "تاريخي": "تاريخي",
    "حرب": "حرب", "وثائقي": "وثائقي", "عائلي": "عائلي", "غموض": "غموض",
    "موسيقى": "موسيقى", "رياضة": "رياضة", "رسوم متحركة": "رسوم متحركة",
    "أنيمي": "انيمي", "انيمي": "انيمي", "انمي": "انيمي", "أجنبي": "اجنبي",
    "عربي": "عربي", "تركي": "تركي", "هندي": "هندي", "كوري": "كوري",
    "مدبلج": "مدبلج", "مترجم": "مترجم",
}

TAX_FILE = os.path.join(db.DATA, "myseed_tax.json")
TAX_TTL = 7 * 24 * 3600

# ------------------------------------------------------------------ helpers
_PRE = re.compile(r"^\s*(?:مشاهدة\s+|تحميل\s+)+")
_SUF = re.compile(r"\s*(?:كاملة|كامل|اون\s*لاين|أون\s*لاين|اونلاين|HD|hd)\s*$")


def _slug_key(u):
    """Normalized, decoded path slug used to match selary episode links to
    WordPress posts (percent-encoded vs decoded, trailing slash, case)."""
    if not u:
        return ""
    p = urlparse(u).path if "://" in u else u
    p = unicodedata.normalize("NFC", unquote(p)).strip("/")
    return p.lower()


def _parse_gmt(s):
    if not s:
        return 0.0
    try:
        return float(calendar.timegm(time.strptime(str(s)[:19], "%Y-%m-%dT%H:%M:%S")))
    except Exception:
        return 0.0


def _mode(vals):
    counts = {}
    for v in vals:
        if not v:
            continue
        counts[v] = counts.get(v, 0) + 1
    if not counts:
        return ""
    return max(counts.items(), key=lambda kv: (kv[1], kv[0]))[0]


def map_genre(name):
    if not name:
        return ""
    n = util.norm(clean(_html.unescape(str(name))))
    if not n:
        return ""
    if n in GENRE_AR:
        return GENRE_AR[n]
    # try the raw (non-normalized) lower key as well
    raw = clean(_html.unescape(str(name))).lower()
    if raw in GENRE_AR:
        return GENRE_AR[raw]
    if n in ("افلام اجنبيه", "افلام اجنبية"):
        return ""
    # keep Arabic genre labels we do not know yet (short ones only)
    if re.search(r"[\u0600-\u06FF]", n) and len(n) <= 20:
        return clean(_html.unescape(str(name)))
    return ""


def norm_quality(name):
    q = clean(_html.unescape(str(name or "")))
    ql = q.lower()
    if not ql:
        return ""
    if "1080" in ql:
        return "1080p"
    if "720" in ql:
        return "720p"
    if "480" in ql:
        return "480p"
    if "blu" in ql:
        return "BluRay"
    if "web" in ql:
        return "WEB-DL"
    if "hdtv" in ql:
        return "HDTV"
    if "hd" in ql or "hdr" in ql:
        return "HD"
    return q.split()[0][:12]


def clean_movie_title(raw):
    t = clean(raw)
    for _ in range(2):
        t2 = _PRE.sub("", t).strip()
        if t2 == t:
            break
        t = t2
    for _ in range(2):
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
        for tab in (util._UNIT_F, util._TENS_F, util._ORD_F):
            if r in tab:
                return tab[r]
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


_SEASON_NUM_RE = re.compile(r"(?:^|\s)(?:ال)?موسم\s*(\d{1,2})\b")
_SEASON_S_RE = re.compile(r"(?:^|[\s\-\[\(])s(?:eason)?\s?(\d{1,2})(?!\d)", re.I)
_SEASON_PART_RE = re.compile(r"الجزء\s*(\d{1,2})\b")
_SEASON_PART_W_RE = re.compile(r"الجزء\s+([\u0600-\u06FF]+(?:\s+(?:و\s*)?[\u0600-\u06FF]+){0,2})")


def _explicit_season(title):
    """Season stated explicitly ('الموسم الثاني', 'موسم 2', 'S2', 'الجزء 2').

    Never looks at a bare trailing number: episode titles end with the episode
    number ('... الحلقة 30') and must not be mistaken for a season.
    """
    raw = util._DIAC.sub("", str(title or "")).strip()
    m = _SEASON_NUM_RE.search(raw)
    if m:
        return int(m.group(1))
    m = _SEASON_S_RE.search(raw)
    if m:
        return int(m.group(1))
    m = _SEASON_PART_RE.search(raw)
    if m:
        return int(m.group(1))
    m = re.search(r"الموسم\s+(?:الموسم\s+)?([\u0600-\u06FF]+(?:\s+(?:و\s*)?[\u0600-\u06FF]+){0,2})", raw)
    if m:
        v = util._season_from_phrase(m.group(1))
        if v:
            return v
    m = _SEASON_PART_W_RE.search(raw)
    if m:
        v = util._season_from_phrase(m.group(1).split()[0])
        if v:
            return v
    return 0


def season_from_title(title):
    """Season number from a selary title ('الموسم الثاني', 'S2', 'الجزء 2',
    'العتاولة 2')."""
    raw = util._DIAC.sub("", str(title or "")).strip()
    ex = _explicit_season(raw)
    if ex:
        return ex
    ns = util.numeric_season(raw)
    if ns:
        return ns[1]
    return 0


def _series_season(raw_title):
    return season_from_title(raw_title) or 1


# ----------------------------------------------------------------- taxonomy
def _tax_url(path, page=1):
    return BASE + "wp-json/wp/v2/" + path + "?per_page=100&page=%d&_fields=id,name,slug,parent,count" % page


def _fetch_terms(path):
    out = []
    for page in range(1, 30):
        r = net.get(_tax_url(path, page), referer=REFERER, timeout=(8, 30), retries=1)
        if r.status_code >= 400:
            break
        try:
            arr = r.json()
        except Exception:
            break
        if not arr:
            break
        out += arr
        if len(arr) < 100:
            break
    return out


def load_taxonomy(force=False):
    """{cats:[...], genres:{id:name}, years:{id:name}, quality:{id:name}, ts}"""
    if not force:
        try:
            with open(TAX_FILE, "r", encoding="utf-8") as fh:
                tax = json.load(fh)
            if tax and time.time() - float(tax.get("ts") or 0) < TAX_TTL and tax.get("cats"):
                return tax
        except Exception:
            pass
    cats = _fetch_terms("categories")
    genres = {str(x["id"]): x["name"] for x in _fetch_terms("genre")}
    years = {str(x["id"]): x["name"] for x in _fetch_terms("release-year")}
    quality = {str(x["id"]): x["name"] for x in _fetch_terms("quality")}
    tax = {"cats": cats, "genres": genres, "years": years, "quality": quality, "ts": time.time()}
    try:
        tmp = TAX_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(tax, fh, ensure_ascii=False)
        os.replace(tmp, TAX_FILE)
    except Exception:
        pass
    return tax


def slug_map(tax):
    """decoded breadcrumb category slug tail -> wp category id."""
    out = {}
    for c in tax.get("cats") or []:
        s = unquote(str(c.get("slug") or "")).strip("/").split("/")[-1].lower()
        if s:
            out[s] = int(c["id"])
    return out


def cat_meta(wp_cat_id):
    return CAT_BY_ID.get(int(wp_cat_id or 0))


def taxonomy_records(p):
    """REST post -> compact index record used by the sync layer."""
    tax = p.get("_tax") or {}
    years = tax.get("years") or {}
    genres = tax.get("genres") or {}
    quality = tax.get("quality") or {}

    def _names(ids, table):
        out = []
        for i in ids or []:
            n = table.get(str(i))
            if n:
                out.append(n)
        return out

    yr = ""
    for n in _names(p.get("release-year"), years):
        m = year_of(n) or year_of(_html.unescape(n))
        if m:
            yr = m
            break
    qn = ""
    for n in _names(p.get("quality"), quality):
        qn = norm_quality(n)
        if qn:
            break
    gs = []
    for n in _names(p.get("genre"), genres):
        g = map_genre(n)
        if g and g not in gs:
            gs.append(g)
    raw_title = ""
    t = p.get("title")
    if isinstance(t, dict):
        raw_title = t.get("rendered") or ""
    elif isinstance(t, str):
        raw_title = t
    raw_title = clean(_html.unescape(raw_title))
    exc = ""
    e = p.get("excerpt")
    if isinstance(e, dict):
        exc = clean(_html.unescape(e.get("rendered") or ""))
    elif isinstance(e, str):
        exc = clean(_html.unescape(e))
    return {
        "id": int(p.get("id") or 0),
        "ts": _parse_gmt(p.get("date_gmt") or p.get("date")),
        "slug": _slug_key(p.get("link") or ""),
        "link": p.get("link") or "",
        "title": raw_title,
        "cats": [int(x) for x in (p.get("categories") or [])],
        "genres": gs,
        "year": yr,
        "q": qn,
        "fm": int(p.get("featured_media") or 0),
        "excerpt": exc,
    }


# --------------------------------------------------------------- parsing
def parse_series_page(html, url, slugmap, posts):
    """Parse one /selary/<slug>/ season page.

    Returns a record dict (or None when the page carries no category we know):
      term, url, h1, title, season, cat, hero (cat dict), poster, plot, rating,
      eps [{id, pid, num, title, url, ts, _year, _genres, _q}], seen, year,
      genres, quality.  Posts not present in the REST index are reported in
      `unmatched` and never turned into standalone items.
    """
    if not html or len(html) < 1000:
        return None
    s = BeautifulSoup(html, "html.parser")
    h1n = s.find("h1")
    h1 = clean(h1n.get_text(" ", strip=True)) if h1n else ""
    if not h1:
        ogt = s.find("meta", property="og:title")
        h1 = clean(ogt.get("content", "")) if ogt else ""
    if not h1:
        return None
    m = re.search(r"\bterm-(\d+)\b", html)
    term = m.group(1) if m else ""
    if not term:
        term = "%x" % (abs(hash(_slug_key(url))) & 0xFFFFFF)
    # breadcrumb category (last /category/.../ link)
    cat_tail = ""
    bc = s.select_one(".bread__crumbs")
    if bc:
        for a in bc.select("a[href*='/category/']"):
            p = unquote(urlparse(a.get("href", "")).path)
            if "/category/" in p:
                cat_tail = p.split("/category/", 1)[1].strip("/").split("/")[-1].lower()
    cat_id = slugmap.get(cat_tail, 0) if cat_tail else 0
    hero = cat_meta(cat_id)
    if not hero:
        return {"term": term, "url": url, "h1": h1, "cat_id": cat_id, "cat_tail": cat_tail,
                "hero": None, "eps": [], "unmatched": [], "old": True}
    poster = ""
    pimg = s.select_one(".poster__single img")
    if pimg is not None:
        poster = pimg.get("data-src") or pimg.get("src") or ""
    if not poster:
        og = s.find("meta", property="og:image")
        if og and og.get("content"):
            poster = og.get("content")
    poster = clean(poster)
    story = s.select_one("#story") or s.select_one(".post__story") or s.select_one(".story")
    plot = clean(story.get_text(" ", strip=True))[:700] if story is not None else ""
    if not plot:
        ogd = s.find("meta", property="og:description")
        plot = clean(ogd.get("content", ""))[:700] if ogd else ""
    rating = 0.0
    st = s.select_one(".star__rating")
    if st is not None:
        rating = to_float(st.get("data-avg"), 0.0)
    # Season: explicit in the h1 wins; a bare parent URL ("مسلسل X") shows the
    # site's default tab (usually the latest season), so fall back to the season
    # named inside its episode titles ("مسلسل X الموسم الثالث – الحلقة 1").
    ns = util.numeric_season(h1)
    if ns:
        title, h1_season = clean_series_title(ns[0]) or ns[0], ns[1]
    else:
        title = clean_series_title(h1) or h1
        h1_season = _explicit_season(h1)
    # season siblings from the real tab labels (used for discovery only)
    tabs = []
    seen_tab = set()
    for b in s.select("[data-term]"):
        t = str(b.get("data-term") or "").strip()
        if not t or t in seen_tab or not t.isdigit():
            continue
        seen_tab.add(t)
        lab = clean(b.get_text(" ", strip=True))
        du = b.get("data-url") or ""
        tabs.append({"term": t, "label": lab, "season": _explicit_season(lab)})
    eps, unmatched, seen_pid = [], [], set()
    ep_seasons = []
    for i, a in enumerate(s.select(".episodes__list a[href]")):
        href = a.get("href") or ""
        if not href.startswith("http"):
            continue
        raw = clean(a.get("title") or a.get("aria-label") or a.get_text(" ", strip=True))
        # only an explicit season phrase counts here; episode titles end with
        # the episode number, which is never a season
        es = _explicit_season(raw)
        if not es:
            # a bare parent page ("مسلسل X") hides the season inside each
            # episode URL (…-الموسم-الثاني-الحلقة-1 / …-s2-eps1)
            es = _explicit_season(unquote(href).replace("-", " ").replace("_", " "))
        if es:
            ep_seasons.append(es)
        # display title: just the episode part ("الحلقة 1 الاولى")
        text = raw
        parts = re.split(r"\s*[–—\-|]\s*", raw)
        for part in parts:
            if re.search(r"(?:ال)?حلق(?:ة|ه)", part):
                text = part.strip()
                break
        key = _slug_key(href)
        p = posts.get(key)
        if not p:
            unmatched.append(key)
            continue
        # compact index tuple: (post_id, ts, year, genres, quality)
        if isinstance(p, dict):
            pid, pts, pyr = int(p["id"]), float(p.get("ts") or 0), p.get("year") or ""
            pgs, pq = p.get("genres") or [], p.get("q") or ""
            if isinstance(pgs, str):
                pgs = [x.strip() for x in pgs.split(",") if x.strip()]
        else:
            pid, pts, pyr, pgs, pq = int(p[0]), float(p[1] or 0), p[2] or "", p[3] or (), p[4] or ""
            if isinstance(pgs, str):
                pgs = [x.strip() for x in pgs.split(",") if x.strip()]
        if pid in seen_pid:
            continue
        seen_pid.add(pid)
        num = ep_num_from_text(raw, 0) or (i + 1)
        eps.append({
            "id": "myseed:ep:%d" % pid,
            "pid": pid,
            "num": num,
            "title": text or ("الحلقة %d" % num),
            "url": VIDEO % pid,
            "ts": pts,
            "_year": pyr,
            "_genres": list(pgs),
            "_q": pq,
            "_slug": key,
        })
    season = h1_season or _mode(ep_seasons) or 1
    eps.sort(key=lambda e: (e["num"], e["pid"]))
    # never let two different episodes of one season collide on the same number
    used, mx = set(), max((e["num"] for e in eps), default=0)
    for e in eps:
        if e["num"] <= 0 or e["num"] in used:
            n = 0
            m2 = re.search(r"eps?(\d+)", e.get("_slug") or "")
            if m2:
                n = int(m2.group(1))
            if n <= 0 or n in used:
                mx += 1
                n = mx
                while n in used:
                    mx += 1
                    n = mx
            e["num"] = n
        used.add(e["num"])
        e.pop("_slug", None)
    eps.sort(key=lambda e: (e["num"], e["pid"]))
    if not eps:
        return {"term": term, "url": url, "h1": h1, "title": title, "season": season,
                "cat_id": cat_id, "cat_tail": cat_tail, "hero": hero["cat"],
                "poster": poster, "plot": plot, "rating": rating, "eps": [],
                "unmatched": unmatched, "seen": 0.0, "year": "", "genres": "", "quality": "",
                "explicit": 1 if h1_season else 0, "tabs": tabs}
    seen = max((e["ts"] for e in eps), default=0.0)
    year = _mode([e.get("_year") for e in eps]) or year_of(h1)
    gcount = {}
    for e in eps:
        for g in e.get("_genres") or []:
            gcount[g] = gcount.get(g, 0) + 1
    genres = ", ".join([g for g, _n in sorted(gcount.items(), key=lambda kv: (-kv[1], kv[0]))[:3]])
    quality = _mode([e.get("_q") for e in eps])
    for e in eps:
        e.pop("_year", None)
        e.pop("_genres", None)
        e.pop("_q", None)
    return {
        "term": term, "url": url, "h1": h1, "title": title, "season": season,
        "cat_id": cat_id, "cat_tail": cat_tail, "hero": hero["cat"],
        "hero_label": hero["label"], "hero_kind": hero["kind"],
        "poster": poster, "backdrop": poster, "plot": plot, "rating": rating,
        "eps": eps, "unmatched": unmatched, "seen": seen, "year": year,
        "genres": genres, "quality": quality, "n": len(eps),
        "explicit": 1 if h1_season else 0, "tabs": tabs,
    }


def parse_movie_post(rec, poster, slugmap):
    """REST compact record -> movie/play catalog item dict (plus episode)."""
    cat_metas = [cat_meta(cid) for cid in rec.get("cats") or [] if cat_meta(cid)]
    movie_metas = [m for m in cat_metas if m["kind"] == "movie"]
    if not movie_metas:
        return None, None
    primary = movie_metas[0]
    title = clean_movie_title(rec.get("title") or "")
    if not title:
        return None, None
    pid = int(rec["id"])
    year = rec.get("year") or year_of(title)
    if not year and rec.get("ts"):
        year = time.strftime("%Y", time.gmtime(rec["ts"]))
    genres = ", ".join((rec.get("genres") or [])[:3])
    item = {
        "id": "myseed:movie:%d" % pid,
        "source": "myseed",
        "kind": "movie",
        "title": title,
        "base_title": base_title(title),
        "season": 0,
        "ep_num": 0,
        "poster": poster or "",
        "backdrop": poster or "",
        "year": year or "",
        "rating": 0.0,
        "quality": rec.get("q") or "HD",
        "ep_count": 0,
        "genres": genres,
        "plot": (rec.get("excerpt") or "")[:600],
        "url": VIDEO % pid,
        "duration": "",
        "seen": float(rec.get("ts") or 0),
        "cat": primary["cat"],
        "cats": [m["cat"] for m in movie_metas],
    }
    ep = {
        "id": "myseed:ep:%d" % pid,
        "source": "myseed",
        "season": 1,
        "num": 1,
        "title": title,
        "poster": poster or "",
        "url": VIDEO % pid,
        "duration": "",
    }
    return item, ep


def pick_poster(media):
    """Pick a crisp card-sized poster from a WP media object."""
    if not media:
        return ""
    sizes = ((media.get("media_details") or {}).get("sizes") or {})
    for k in ("large", "medium_large", "1536x1536", "poster__single", "medium", "2048x2048"):
        v = sizes.get(k)
        if isinstance(v, dict) and v.get("source_url"):
            return v["source_url"]
    return media.get("source_url") or ""


# ----------------------------------------------------------------- resolving
def resolve(video_url):
    """MySeed episodes are direct MP4s: https://myseed.sbs/video/<post_id>.mp4
    (302 -> CDN which honours Range). No page fetch needed."""
    m = re.search(r"/video/(\d+)\.mp4", video_url or "")
    if not m:
        m2 = re.search(r"(\d{4,})", video_url or "")
        if not m2:
            raise RuntimeError("bad myseed url")
        pid = m2.group(1)
    else:
        pid = m.group(1)
    return {"kind": "mp4", "url": VIDEO % pid, "referer": REFERER}


# --------------------------------------------------------------- live search
def search(q):
    """Live MySeed search through the REST API.

    Movie/play posts and series episodes are ingested properly (item + episode
    rows) before being returned so nothing in the result is a dead card.
    """
    from .. import myseed_sync  # local import: sync layer owns ingestion
    q = (q or "").strip()
    if len(q) < 2:
        return []
    try:
        tax = load_taxonomy()
        recs = myseed_sync.rest_posts({
            "search": q, "per_page": "24", "orderby": "date", "order": "desc",
        }, tax)
    except Exception:
        return []
    if not recs:
        return []
    out = []
    seen_series = set()
    # 1) movie / play posts -> full movie items (poster via media batch)
    movies = [r for r in recs if MOVIEISH_CAT_IDS & set(r.get("cats") or [])
              and not db._EP_TITLE_RE.search(r.get("title") or "")]
    if movies:
        try:
            posters = myseed_sync.fetch_posters([r["fm"] for r in movies if r.get("fm")])
            items = []
            for r in movies[:12]:
                it, ep = parse_movie_post(r, posters.get(int(r.get("fm") or 0), ""), None)
                if not it:
                    continue
                items.append((it, ep))
            if items:
                myseed_sync.upsert_movie_items(items, touch=False, mark_new=False)
                out += [it for it, _ep in items]
        except Exception:
            pass
    # 2) episode posts -> discover the parent selary page (bounded, parallel)
    looks_ep = [r for r in recs if r.get("slug") and not (MOVIEISH_CAT_IDS & set(r.get("cats") or []))]
    # global post index gives the sibling metadata for the parent page parse
    try:
        posts = myseed_sync.load_posts_index()
    except Exception:
        posts = {}
    for r in recs:
        posts[r["slug"]] = r
    ep_candidates = []
    for r in looks_ep:
        if not r.get("link"):
            continue
        if re.search(r"(?:الحلقة|الحلقه|حلقة|حلقه)[\s\-]|(?:-eps?\d+)", unquote(r["slug"]) + " " + (r.get("title") or "")) \
                or (SERIES_CAT_IDS & set(r.get("cats") or [])):
            ep_candidates.append(r)
    slugmap = slug_map(tax)
    from concurrent.futures import ThreadPoolExecutor
    todo = ep_candidates[:8]
    if todo:
        def _parent(r):
            try:
                html = net.text(r["link"], referer=REFERER, timeout=(5, 9), retries=0)
                m = re.findall(r"href=[\"'](https?://myseed\.sbs/selary/[^\"']+)[\"']", html)
                if not m:
                    return None
                return m[-1]
            except Exception:
                return None
        try:
            with ThreadPoolExecutor(max_workers=4) as ex:
                parents = list(ex.map(_parent, todo))
        except Exception:
            parents = []
        pages = {}
        for href in parents:
            if href and _slug_key(href) not in pages:
                pages[_slug_key(href)] = href
        page_list = list(pages.values())[:4]
        def _page(u):
            try:
                html = net.text(u, referer=REFERER, timeout=(5, 10), retries=0)
                return parse_series_page(html, u, slugmap, posts)
            except Exception:
                return None
        if page_list:
            try:
                with ThreadPoolExecutor(max_workers=4) as ex:
                    parsed = list(ex.map(_page, page_list))
            except Exception:
                parsed = []
            good = [p for p in parsed if p and p.get("hero") and p.get("eps")]
            if good:
                try:
                    myseed_sync.upsert_series_records(good, touch=False, mark_new=False)
                except Exception:
                    pass
                for p in good:
                    iid = "myseed:series:" + p["term"]
                    row = db.get_item(iid)
                    if row and not row.get("canonical"):
                        row = db.canonical_of(iid) or row
                    if row and row["id"] not in seen_series:
                        seen_series.add(row["id"])
                        out.append(row)
    return out[:24]
