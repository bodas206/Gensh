# ربط Gensh بـ Vercel (ويب + أبلكيشن + تحديثات أونلاين)

الفكرة: **الواجهة** (مجلد `web/`) تترفع على Vercel، و**الباك-إند** (Flask + قاعدة البيانات + الفهرس + البروكسي `/stream`) يفضل شغّال على جهاز/سيرفر ثابت، وVercel بتعمل Rewrite لـ `/api/*` و`/stream` و`/img` عليه.

## 1) اعمل نشر للباك-إند على عنوان عام
أي حاجة بتديك `https://` ثابت:
- VPS / Render / Railway / Fly، أو
- من نفس الجهاز: `cloudflared tunnel --url http://127.0.0.1:8770` (يديك رابط https مؤقت/دائم).

## 2) ارفع الويب على Vercel
```powershell
npm i -g vercel
vercel login
vercel --prod
```
من غير أي Build — `vercel.json` بيقول لـ Vercel إن `outputDirectory = web`.

## 3) اربط الاتنين بأمر واحد
```powershell
python link_vercel.py https://<BACKEND-URL> https://<PROJECT>.vercel.app --build
```
الأمر بيعمل:
- `vercel.json` → يحوّل `/api/*` و`/stream` و`/img` للباك-إند.
- `android/assets/server.txt` → `https://<PROJECT>.vercel.app/` (الأبلكيشن يفتح الويب الأونلاين).
- يعيد بناء `android/Gensh.apk` وينسخه في `web/gensh.apk` ويكتب `web/version.json`.

بعدها `vercel --prod` تاني عشان `vercel.json` الجديد يطلع.

## 4) التحديثات الأونلاين
- **الويب**: أي تعديل في `web/` + `vercel --prod` يظهر فورًا للويب وللأبلكيشن (لأن الأبلكيشن يحمّل نفس الويب من Vercel، والـ Service Worker بيجيب الملفات Network-First).
- **الأبلكيشن**: زوّد `versionCode` في `android/AndroidManifest.xml` (وكذلك `VERSION_CODE` في `MainActivity.java`) ثم `python build_apk.py` ثم `vercel --prod`; الأجهزة المثبتة عليها النسخة القديمة هتلاقي شريط «تحديث جديد» + إشعار، والتحميل من `/gensh.apk` مباشرة من Vercel.

## ملاحظة مهمة
Vercel لوحدها مش هتشغّل Flask/SQLite/الفهرس لأنها Serverless وبدون قرص دائم، ومش هتعدّي فيديو بحجم كبير من غير باك-إند ثابت. عشان كده الباك-إند لازم يكون على جهاز/سيرفر شغّال، وVercel واجهة + توزيع تحديثات.
