"""Arabic text helpers + small utilities."""
import re
import unicodedata

_HD_MAP = (
    ("/thumb/178x260/", "/thumb/400x585/"),
    ("/thumb/260x380/", "/thumb/400x585/"),
    ("/thumb/300x438/", "/thumb/400x585/"),
    ("/thumb/830x506/", "/thumb/1280x720/"),
)


def hd_img(u):
    """Upgrade akwam thumbnail URLs to crisp sizes (cards 2:3, hero 16:9)."""
    if not u:
        return u
    for a, b in _HD_MAP:
        if a in u:
            u = u.replace(a, b)
    return u

_DIAC = re.compile(r"[\u0610-\u061A\u064B-\u0652\u0670\u0640]")
_ORD = {
    "الاول": 1, "اول": 1, "الاولى": 1, "الاولي": 1,
    "الثاني": 2, "الثانيه": 2, "الثانية": 2, "التاني": 2, "التانيه": 2,
    "الثالث": 3, "الثالثه": 3, "الثالثة": 3,
    "الرابع": 4, "الرابعه": 4, "الرابعة": 4,
    "الخامس": 5, "الخامسه": 5, "الخامسة": 5,
    "السادس": 6, "السادسه": 6, "السادسة": 6,
    "السابع": 7, "السابعه": 7, "السابعة": 7,
    "الثامن": 8, "الثامنه": 8, "الثامنة": 8,
    "التاسع": 9, "التاسعه": 9, "التاسعة": 9,
    "العاشر": 10, "العاشره": 10, "العاشرة": 10,
    "الحادي عشر": 11, "الحادى عشر": 11, "الحاديه عشر": 11, "الحادية عشر": 11,
    "الثاني عشر": 12, "الثانى عشر": 12, "الثاني عشرة": 12, "الثانية عشر": 12,
    "الثالث عشر": 13, "الثالثة عشر": 13,
    "الرابع عشر": 14, "الرابعة عشر": 14,
    "الخامس عشر": 15, "الخامسة عشر": 15,
    "السادس عشر": 16, "السادسة عشر": 16,
    "السابع عشر": 17, "السابعة عشر": 17,
    "الثامن عشر": 18, "الثامنة عشر": 18,
    "التاسع عشر": 19, "التاسعة عشر": 19,
    "العشرون": 20, "العشرين": 20,
}
_UNIT = {
    "الاول": 1, "الاولى": 1, "الاولي": 1,
    "الثاني": 2, "الثانية": 2, "الثانيه": 2, "التاني": 2,
    "الثالث": 3, "الثالثة": 3, "الثالثه": 3,
    "الرابع": 4, "الرابعة": 4, "الرابعه": 4,
    "الخامس": 5, "الخامسة": 5, "الخامسه": 5,
    "السادس": 6, "السادسة": 6, "السادسه": 6,
    "السابع": 7, "السابعة": 7, "السابعه": 7,
    "الثامن": 8, "الثامنة": 8, "الثامنه": 8,
    "التاسع": 9, "التاسعة": 9, "التاسعه": 9,
    "العاشر": 10, "العاشرة": 10, "العاشره": 10,
    "الحادي": 1, "الحادى": 1, "الحادية": 1, "الحاديه": 1,
}
_TENS = {
    "العشرون": 20, "العشرين": 20, "الثلاثون": 30, "الثلاثين": 30,
    "الاربعون": 40, "الاربعين": 40, "الخمسون": 50, "الخمسين": 50,
    "الستون": 60, "الستين": 60, "السبعون": 70, "السبعين": 70,
    "الثمانون": 80, "الثمانين": 80, "التسعون": 90, "التسعين": 90,
}
_NOISE = re.compile(
    r"\b(مترجم|مترجمة|مدبلج|مدبلجة|جميع الحلقات|جميع المواسم|اون لاين|أون لاين|"
    r"اونلاين|hd|full|series|episodes|الموسم|مسلسل)\b", re.I)


def norm(t):
    if not t:
        return ""
    t = _DIAC.sub("", str(t))
    t = (t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
          .replace("ى", "ي").replace("ة", "ه").replace("ؤ", "و").replace("ئ", "ي")
          .replace("ک", "ك").replace("ی", "ي").replace("ۀ", "ه"))
    t = t.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789"))
    t = re.sub(r"[^\w\u0600-\u06FF]+", " ", t)
    return re.sub(r"\s+", " ", t).strip().lower()


def _fold(t):
    t = _DIAC.sub("", str(t or ""))
    return (t.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
            .replace("ى", "ي").replace("ة", "ه"))


_ORD_F = {}
for _k, _v in _ORD.items():
    _ORD_F[_fold(_k)] = _v
_UNIT_F = {}
for _k, _v in _UNIT.items():
    _UNIT_F[_fold(_k)] = _v
_TENS_F = {}
for _k, _v in _TENS.items():
    _TENS_F[_fold(_k)] = _v
_TAIL_NOISE = r"(?:\s+(?:مدبلج|مدبلجة|مدبلجه|مترجم|مترجمة|مترجمه|كاملة|كامل|اون لاين|أون لاين|hd))+"
_TAIL_NOISE_RE = re.compile(_TAIL_NOISE + r"\s*$", re.I)
_TAIL_KEEP_RE = re.compile(r"((?:\s+(?:مدبلج|مدبلجة|مدبلجه|مترجم|مترجمة|مترجمه))+\s*)$")


def _season_from_phrase(frag):
    """'الثاني و الثلاثون' -> 32, 'الرابع' -> 4, 'الموسم الرابع' -> 4."""
    key = re.sub(r"\s+", " ", _fold(frag)).strip()
    key = re.sub(r"^الموسم\s+", "", key).strip()
    if key in _ORD_F:
        return _ORD_F[key]
    # compound: unit + tens ("الثاني و الثلاثون" / "الحادي والعشرون")
    for tens_word, tv in sorted(_TENS_F.items(), key=lambda kv: -len(kv[0])):
        if tens_word in key:
            rest = key.replace(tens_word, "").strip()
            rest = re.sub(r"^و\s*|\s*و$", "", rest).strip()
            rest = re.sub(r"\s+و\s+", " ", rest).strip()
            if rest.endswith("و"):
                rest = rest[:-1].strip()
            return tv + (_UNIT_F.get(rest, 0) if rest else 0)
    return 0


def season_of(title):
    if not title:
        return 0
    t = _TAIL_NOISE_RE.sub("", _DIAC.sub("", str(title))).strip()
    m = re.search(r"الموسم\s*(\d{1,2})\b", t)
    if m:
        return int(m.group(1))
    m = re.search(r"\bS\s?(\d{1,2})\b", t, re.I)
    if m:
        return int(m.group(1))
    m = re.search(r"الموسم\s+(?:الموسم\s+)?([\u0600-\u06FF]+(?:\s+(?:و\s*)?[\u0600-\u06FF]+){0,2})", t)
    if m:
        v = _season_from_phrase(m.group(1))
        if v:
            return v
    return 0


def _cut_tail(t):
    """Drop bilingual suffix like ' - Daha 17 مترجم' but keep 'The Baby-Sitters Club'."""
    m = re.search(r"\s+[-–—|]\s+(.+)$", t)
    if m:
        right = re.sub(r"\s*الموسم\s.*$", "", m.group(1)).strip()
        if re.search(r"[\u0600-\u06FF]", right):
            return t[:m.start()]
    return t


def is_dub(title):
    return "مدبلج" in (title or "")


def family_key(source, title, kind="series"):
    """Identity of a series across its season/dub pages."""
    if kind != "series":
        return ""
    b = norm(base_title(title))
    if not b:
        return ""
    return "%s:%s%s" % (source or "", b, "|dub" if is_dub(title) else "")


_SEASON_TAIL_WORDS = re.compile(
    r"\s*الموسم\s+(?:[\u0600-\u06FF]+\s*و\s*|[\u0600-\u06FF]+\s+){0,2}[\u0600-\u06FF]+\s*$")
_PART_TAIL = re.compile(
    r"\s*الجزء\s+(?:\d{1,2}|(?:[\u0600-\u06FF]+\s*و\s*)?[\u0600-\u06FF]+)\s*$")


def strip_season_suffix(t):
    """Drop trailing 'الموسم الرابع' / 'الموسم الثاني و الثلاثون' / 'الجزء 2'."""
    for _ in range(2):
        t2 = re.sub(r"\s*الموسم\s+\d{1,2}\s*$", "", t)
        if t2 == t:
            t2 = _SEASON_TAIL_WORDS.sub("", t)
        t = t2
    t = _PART_TAIL.sub("", t)
    return t


def clean_series_title(title):
    """'The Simpsons الموسم الرابع' -> 'The Simpsons' (keeps مدبلج/مترجم)."""
    t = _DIAC.sub("", str(title or "")).strip()
    t = _cut_tail(t).strip()
    tail = ""
    m = _TAIL_KEEP_RE.search(t)
    if m:
        tail = m.group(1).strip()
        t = t[:m.start()].strip()
    t = strip_season_suffix(t)
    t = re.sub(r"\s+", " ", t).strip(" -–|:")
    t = re.sub(r"^\s*مسلسل\s+", "", t).strip()
    return (t + (" " + tail if tail else "")).strip()


def numeric_season(title):
    """'العتاولة 2' / 'مسلسل المداح 6' -> ('العتاولة', 2). Arabic stems only,
    so show names with numbers ('Echo 3', 'منزل 12') are never treated as seasons."""
    t = _DIAC.sub("", str(title or "")).strip()
    t = re.sub(r"^\s*مسلسل\s+", "", t).strip()
    m = re.match(r"^(.*[\u0600-\u06FF].*?)\s+(\d{1,2})$", t)
    if not m:
        return None
    stem, n = m.group(1).strip(" -–|:"), int(m.group(2))
    if n < 2 or n > 30 or not stem or re.search(r"\sال$", stem):
        return None
    return stem, n


def base_title(title):
    if not title:
        return ""
    t = _DIAC.sub("", str(title))
    t = re.sub(r"^\s*مسلسل\s+", "", t)
    t = _cut_tail(t)
    t = _TAIL_NOISE_RE.sub("", t).strip()
    t = strip_season_suffix(t)
    t = _NOISE.sub(" ", t)
    t = re.sub(r"\s+", " ", t).strip(" -–|:")
    return t


def is_series_stub(title):
    """A standalone episode leaked into a movies listing (ddr watch.php links)."""
    t = _DIAC.sub("", str(title or ""))
    if re.search(r"(?:ال)?حلق(?:ة|ه|ات)\s*\(?\d+", t):
        return True
    if re.search(r"(?:ال)?حلق(?:ة|ه)\s+(?:الاولى|الاول|الثانية|الثاني|الاخيرة|الاخير)", t):
        return True
    return False


def ep_number(text, fallback=0):
    if not text:
        return fallback
    t = _DIAC.sub("", str(text))
    m = re.search(r"(?:الحلقة|حلقة|الحلقه|حلقه)\s*(\d{1,4})", t)
    if m:
        return int(m.group(1))
    m = re.search(r"\bE\s?(\d{1,4})\b", t, re.I)
    if m:
        return int(m.group(1))
    m = re.search(r"(\d{1,4})", t)
    if m:
        return int(m.group(1))
    return fallback


def year_of(text):
    if not text:
        return ""
    m = re.search(r"(19\d{2}|20\d{2})", str(text))
    return m.group(1) if m else ""


def to_int(v, default=0):
    try:
        return int(float(v))
    except Exception:
        return default


def to_float(v, default=0.0):
    try:
        return float(v)
    except Exception:
        return default


def clean(t):
    if not t:
        return ""
    t = re.sub(r"<[^>]+>", " ", str(t))
    t = unicodedata.normalize("NFKC", t)
    return re.sub(r"\s+", " ", t).strip()
