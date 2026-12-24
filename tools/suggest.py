"""Gensh — search suggestions index (Arabic-normalised, prefix first).

Public entry: ``suggest(q, limit)`` returns [{q, sub, kind, year}] ranked like
type-ahead: exact prefix matches beat contains-matches, and short prefixes
with more engagement (rating / episodes) float up.
"""
import time

from gensh import db

_INDEX = None
_INDEX_AT = 0.0
_TTL = 300

# curated popular Arabic shows the catalog often ranks oddly by rating
_CURATED = [
    "لعبة الحبار", "الاختيار", "الاختيار 2", "الاختيار 3", "العتاولة", "العتاولة 2",
    "جعفر العمدة", "العمدة", "الكبير أوي", "الكبير أوي 7", "الكبير أوي 8",
    "بيت الحديقة", "أشغال شقة", "أشغال شقة جدا", "الهرشة السابعة", "حكيم باشا",
    "رحمة", "النص", "المداح", "المداح 4", "المداح 5", "النون وما يعلمون",
    "ألف ليلة وليلة", "سيدنا إبراهيم", "خواتم", "صقر الصعيد", "بيت العنكبوت",
    "حارة اليهود", "سره الباتع", "تحت الوصاية", "زينة", "ابن أصول",
    "الأسطورة", "Lost", "Breaking Bad", "Money Heist", "Squid Game", "Lupin",
    "Stranger Things", "The Last of Us", "Wednesday", "Dexter", "Prison Break",
    "The Mandalorian", "House of the Dragon", "The Crown", "Friends", "Sherlock",
    "انمي هجوم العمالقة", "دكتور ستون", "ون بيس", "قاتل الشياطين", "ناروتو",
    "فيلم الجوكر", "فيلم الأب الروحي", "فيلم الممر", "فيلم كيرة والجن",
    "tom and jerry", "SpongeBob", "Moana", "Frozen", "Inside Out",
]


def _add(out, seen, title, sub, iid='', kind='', year=''):
    t = (title or '').strip()
    if not t:
        return
    k = t.lower()
    if k in seen:
        return
    seen.add(k)
    out.append({'q': t, 'sub': sub, 'id': iid, 'kind': kind, 'year': str(year or '')})


def _build():
    out, seen = [], set()
    for t in _CURATED:
        _add(out, seen, t, 'مقترح')
    if db.is_cloud():
        rows = db.cloud().items
        ranked = []
        for iid, d in rows.items():
            if (d.get('source') not in db._CloudCatalog.ACTIVE_SOURCES or
                    not d.get('canonical', 1) or d.get('hidden')):
                continue
            t = (d.get('title') or '').strip()
            if len(t) < 2:
                continue
            try:
                pop = float(d.get('rating') or 0) * 10 + float(d.get('ep_count') or 0) * 0.05
            except Exception:  # noqa: BLE001
                pop = 0.0
            ranked.append((pop, t, d))
        ranked.sort(key=lambda x: -x[0])
        for _pop, t, d in ranked[:5000]:
            kind = d.get('kind') or ''
            sub = ('مسلسل' if kind == 'series' else 'فيلم') + (
                (' · ' + str(d.get('year'))) if d.get('year') else '')
            _add(out, seen, t, sub, d.get('id') or '', kind, d.get('year') or '')
    return out


def _index():
    global _INDEX, _INDEX_AT
    now = time.time()
    if _INDEX is None or now - _INDEX_AT > _TTL:
        try:
            _INDEX = _build()
        except Exception:  # noqa: BLE001
            _INDEX = _INDEX or []
        _INDEX_AT = now
    return _INDEX


def suggest(q, limit=10):
    q = (q or '').strip()
    if not q:
        return []
    low = q.lower()
    compact = low.replace(' ', '')
    scored = []
    for i, it in enumerate(_index()):
        t = it['q'].lower()
        tc = t.replace(' ', '')
        if t.startswith(low) or tc.startswith(compact):
            score = 3.0 + min(2.0, 40.0 / (len(t) + 1))
        elif low in t or compact in tc:
            score = 2.0
        else:
            continue
        scored.append((score, i, it))
    scored.sort(key=lambda x: (-x[0], x[1]))
    out = []
    seen = set()
    for _s, _i, it in scored:
        if it['q'].lower() in seen:
            continue
        seen.add(it['q'].lower())
        out.append(it)
        if len(out) >= limit:
            break
    return out


def debug_probe(q):
    try:
        idx = _index()
        return [{"q": "DEBUG n=%d first=%r len(q)=%d" % (len(idx), idx[0]["q"] if idx else "", len(q)), "sub": ""}]
    except Exception as e:  # noqa: BLE001
        return [{"q": "DEBUG-ERR " + repr(e)[:200], "sub": ""}]


def warm():
    _index()
