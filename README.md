# Gensh — 4 منصات في مكان واحد

تطبيق بث عربي (ويب + أندرويد) بدون إعلانات فوق 4 مصادر:
دراما كافيه (`ddramacafe-tv.skin`) · أكوام (`akwam.ss`) · لاروزا (`laroza1.forum`) · ماي سيد (`myseed.sbs`).

## الروابط (ثابتة)

| | |
|---|---|
| 🌐 الموقع | **https://gensh-tv.vercel.app/** |
| 📦 تحميل APK | https://gensh-tv.vercel.app/gensh.apk — أو https://github.com/bodas206/Gensh/releases/latest |
| 🗂 المستودع | https://github.com/bodas206/Gensh |
| ⚙️ الباك-إند (نفق Cloudflare) | الرابط الحالي في `data/public_url.txt` — ولينك يقرأه `vercel.json` |

الموقع **ثابت على Vercel** (`gensh-tv.vercel.app`) وواجهته/APK من `web/`. الـAPI والتشغيل (`/api/*`, `/stream`, `/img`)
بيتوجّهوا من `vercel.json` للباك-إند المحلي عن طريق نفق Cloudflare. لو النفق اتغيّر، `start_gensh.py` بيعمل تحديث
للـ`vercel.json` + ينشر الموقع تاني، ووورك-فلو **Keep domain in sync** بيحاول كل 15 دقيقة يلقط النفق الجديد لوحده.

## التشغيل المحلي

```powershell
# السيرفر فقط (محليًا على 8770)
python serve.py

# السيرفر + النفق + تحديث الموقع الثابت تلقائيًا (لو فيه توكن Vercel في data/secrets/vercel_token.txt)
python start_gensh.py
```

- `serve.py` = مشرف يرجّع يشغّل `app.py` (Waitress على 48 threads) و`worker.py` (فهرسة/تحديث الـ4 مصادر + warming + myseed sync).
- `bin/cloudflared.exe` مستخدم للنفق (لو مش موجود، حطّ `GENSH_CLOUDFLARED`).
- التوكنات في `data/secrets/` (مستثناة من git بـ`.gitignore`) أو متغيرات بيئة: `VERCEL_TOKEN`، `GH_TOKEN`.

## تحديث أونلاين سريع (الطريقة المعتمدة)

1. عدّل `android/AndroidManifest.xml`: زوّد `versionCode` بواحد و`versionName` (مثال 1.5 → 1.6 / 6 → 7).
2. عدّل `NOTES` في `build_apk.py` (ملاحظات الإصدار اللي تظهر في شاشة التحديث الإجباري).
3. لو غيّرت ملفات `web/` (JS/CSS): زوّد `?v=15` في `web/index.html` و`web/sw.js` (و`SHELL`).
4. شغّل:
   ```powershell
   python build_apk.py
   ```
   ينتج: `android/Gensh.apk` + `web/gensh.apk` + `web/version.json` (نسخة جديدة).
5. ادفع لـGitHub: `git commit -am "v1.6" && git push` → وورك-فلو **Deploy** بينشر `web/` على Vercel وينشئ/يحدّث GitHub Release.
   (أو من غير git: `python publish_vercel.py`).

أي تطبيق مثبّت بيفتح → `checkAppUpdate()` يقرأ `version.json` من https://gensh-tv.vercel.app/version.json،
لو `versionCode` أعلى من `Android.appVersion()` يظهر **جيت التحديث الإجباري** الأول (ملاحظات + زر تحميل وتثبيت + شريط تقدّم)
→ `Android.installUpdate(url)` → تثبيت → إعادة فتح. الزرار بينزّل `https://gensh-tv.vercel.app/gensh.apk`.

**APK لسه مفتوح على `https://gensh-tv.vercel.app/`** (في `android/assets/server.txt`) — يعني التحديثات الجاية
بتوصل من غير rebuild للرابط.

## البناء (أندرويد)

`build_apk.py` يحتاج Android SDK (`build-tools 36.0.0`, `platforms/android-36`) + JDK 17 في المسارات أعلى الملف،
ويوقّع بـ`android/gensh-release.keystore` (احتفظ بالـkeystore وكلمة سره؛ أي تحديث لازم يتوقّع بنفس المفتاح — مش مرفوع في git عمدًا).

## الفلاتر والعرض

- **الرئيسية:** الترندي المصري أول صف، «رمضان 2026» فقط (الصفوف تُدمج من الـ4 منصات round-robin)، شرائح المنصات بعدد العناصر، «أكمل المشاهدة».
- **المسلسلات/الأفلام:** فلاتر قسم + منصة + سنة + نوع + ترتيب + تبويبات رمضان (بالسنين لحد 2026) مع أعداد نتائج حقيقية، تحميل تدريجي، skeletons.
- **التجميع:** عمل واحد لكل موسم/عائلة، الحلقات جوّه العمل، بدون تكرار بين المصادر، وبدون برامج توك شو/مسرحيات/حلقات مفردة كأفلام.
- **قائمة كليك يمين:** «فتح في تبويب جديد / نسخ الرابط»، والنصوص قابلة للتحديد.

## حالة المصادر

- **دراما كافيه** حاليًا بترجّع 403 Forbidden من الموقع نفسه (كلاودفلير/شبكة) — الكتالوج المحفوظ شغال،
  والتشغيل المباشر منها هيرجع خطأ لحد ما ترجع. مش مشكلة في الكود.
- **ماي سيد** اتسحب بالكامل (20,696+ عنصر) والـselary sweep خلص، وبيتحدّث مستمر.
- **أكوام** و**لاروزا** شغالين تشغيل عادي.
- `data/` فيها قاعدة البيانات (`gensh.db`) + الكاش (صور `data/img`، prefixes `data/prefix`) — لا تُرفع، تتولد تلقائيًا.
