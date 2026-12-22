# Gensh — 4 منصات في مكان واحد

تطبيق بث عربي (ويب + أندرويد) بدون إعلانات فوق 4 مصادر:
دراما كافيه (`ddramacafe-tv.skin`) · أكوام (`akwam.ss`) · لاروزا (`laroza1.forum`) · ماي سيد (`myseed.sbs`).

- **الواجهة:** `web/` (HTML/JS/CSS ثابت، PWA + Service Worker، بدون build tools).
- **الباك-إند:** Flask + Waitress (`app.py`)، مشغّل تحت مشرف (`serve.py`)، وقاعدة SQLite (`data/gensh.db`).
- **الخلفيات:** `worker.py` → فهرسة/تحديث الـ4 مصادر + warming (`gensh/indexer.py`, `gensh/warmer.py`, `gensh/myseed_sync.py`).
- **الأندرويد:** WebView APK (`android/` + `build_apk.py`) — يفتح الويب من `android/assets/server.txt` ويقارن `Android.appVersion()` بـ `web/version.json` عشان التحديث الإجباري.

## التشغيل

```powershell
# السيرفر فقط (محليًا على 8770)
python serve.py

# السيرفر + نفق Cloudflare العام (يكتب الرابط في data/public_url.txt
# ويحدّث android/assets/server.txt و vercel.json تلقائيًا)
python start_gensh.py
```

- الرابط العام الحالي محفوظ في `data/public_url.txt` (نفق quick من Cloudflare).
- النفق السريع رابطه **مؤقت**: لو اتغير، شغّل `python start_gensh.py` تاني،
  واعمل rebuild للـAPK عشان `server.txt` ياخد الرابط الجديد.
- **لدومين ثابت:** تحتاج دومين تملكه + Cloudflare (named tunnel: `cloudflared tunnel create` + `cloudflared tunnel route dns`)،
  أو حساب Vercel (token) لنشر `web/` وربط الـrewrites في `vercel.json` بالباك-إند. مفيش توكنات محفوظة في المشروع.

## ربط دومين/Vercel

```powershell
# يوجّه vercel.json للباك-إند، و(اختياري) يخلي الـAPK يفتح رابط Vercel، ويعيد بناء الـAPK
python link_vercel.py https://<backend-domain> https://<web-domain> --build
```

## تحديث أونلاين سريع (الطريقة المعتمدة)

1. عدّل `android/AndroidManifest.xml`: زوّد `versionCode` بواحد و`versionName` (مثال 1.5 → 1.6 / 6 → 7).
2. عدّل `NOTES` في `build_apk.py` (ملاحظات الإصدار اللي تظهر في شاشة التحديث الإجباري).
3. لو غيّرت ملفات `web/` (JS/CSS): زوّد رقم `?v=15` في `web/index.html` و`web/sw.js` (و`SHELL`).
4. شغّل:
   ```powershell
   python build_apk.py
   ```
   ينتج: `android/Gensh.apk` + `web/gensh.apk` + `web/version.json` (نسخة جديدة).
5. لو الويب منشور على Vercel: `vercel --prod` (أو ارفع `web/` بأي طريقة). لو الويب على النفق الحالي: خلاص، التحديث ظاهر فورًا.

أي تطبيق مثبّت بيفتح → `checkAppUpdate()` يقرأ `version.json` من نفس الباك-إند، لو `versionCode` أعلى
يظهر جيت التحديث الإجباري الأول (ملاحظات + زر تحميل وتثبيت + شريط تقدّم) → يفتح `Android.installUpdate(url)` → تثبيت → إعادة فتح.

## البناء (أندرويد)

`build_apk.py` يحتاج Android SDK (`build-tools 36.0.0`, `platforms/android-36`) + JDK 17 في المسارات أعلى الملف،
ويوقّع بـ`android/gensh-release.keystore` (احتفظ بالـkeystore وكلمة سره؛ أي تحديث لازم يتوقّع بنفس المفتاح).

## فلاتر وعرض

- **الرئيسية:** الترندي المصري أول صف، «رمضان 2026» فقط (الصفوف تُدمج من الـ4 منصات round-robin)، شرائح المنصات بعدد العناصر، وأكمل المشاهدة.
- **المسلسلات/الأفلام:** فلاتر قسم + منصة + سنة + نوع + ترتيب + تبويبات رمضان (2013 → 2026) مع أعداد نتائج حقيقية، تحميل تدريجي، skeletons.
- **التجميع:** عمل واحد لكل موسم/عائلة، الحلقات جوّه العمل، بدون تكرار بين المصادر، بدون برامج توك شو/مسرحيات/حلقات مفردة كأفلام.
- **قائمة كليك يمين:** «فتح في تبويب جديد / نسخ الرابط»، والنصوص قابلة للتحديد.

## ملاحظات وحالة المصادر

- `data/` فيها قاعدة البيانات + الكاش (صور `data/img`، prefixes `data/prefix`) — لا تُرفع، تتولد تلقائيًا.
- **دراما كافيه** حاليًا بترجّع 403 Forbidden من الشبكة/كلاودفلير (الموقع نفسه واقع/حاجب)؛ الكتالوج المحفوظ شغال،
  والتشغيل المباشر منها هيرجع خطأ لحد ما ترجع. مش مشكلة في الكود.
- ماي سيد اتسحب بالكامل (20,696+ عنصر) والـselary sweep خلص.
- لا توجد أي توكنات/أسرار في الكود؛ الإعدادات الحساسة (لو احتجت) عبر متغيرات بيئة فقط.
