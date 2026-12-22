# -*- coding: utf-8 -*-
"""Build Gensh WebView APK using Android SDK build-tools + JDK 17 (no gradle)."""
import os
import shutil
import subprocess
import sys
import zipfile

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.abspath(__file__))
AND = os.path.join(ROOT, "android")
SDK = r"C:\Users\boda\AppData\Local\Android\Sdk"
JDK = r"C:\Users\boda\AppData\Local\Android\jdk-17\jdk-17.0.12+7"
BT = os.path.join(SDK, "build-tools", "36.0.0")
PLATFORM = os.path.join(SDK, "platforms", "android-36", "android.jar")
BUILD = os.path.join(AND, "build")
OUT_APK = os.path.join(AND, "Gensh.apk")


def run(cmd, **kw):
    print(">", " ".join(cmd[:6]), "..." if len(cmd) > 6 else "")
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode != 0:
        print(r.stdout[-3000:])
        print(r.stderr[-3000:])
        raise SystemExit("FAILED: " + cmd[0])
    return r


# 1. icons: web PWA + legacy/adaptive/themed launcher icons + notification silhouette
import gen_icon
img = os.path.join(ROOT, "web", "img")
for size, name in ((512, "icon-512.png"), (192, "icon-192.png"), (180, "icon-180.png")):
    gen_icon.build_png(os.path.join(img, name), size, fg=gen_icon.GREEN, bg=gen_icon.BLACK, r_f=0.27, th_f=0.10)
gen_icon.build_ico(os.path.join(img, "gensh.ico"))
gen_icon.build_svg(os.path.join(img, "logo.svg"))
for dpi, size in (("mdpi", 48), ("hdpi", 72), ("xhdpi", 96), ("xxhdpi", 144), ("xxxhdpi", 192)):
    d = os.path.join(AND, "res", "mipmap-" + dpi)
    os.makedirs(d, exist_ok=True)
    # legacy launcher: pure green G on transparent (no white tile)
    gen_icon.build_png(os.path.join(d, "ic_launcher.png"), size, fg=gen_icon.GREEN, bg=None, r_f=0.33, th_f=0.125)
    # adaptive foreground: 108dp canvas, mark inside the 66dp safe zone
    fsz = int(round(size * 108 / 48.0))
    gen_icon.build_png(os.path.join(d, "ic_launcher_foreground.png"), fsz, fg=gen_icon.GREEN, bg=None, r_f=0.195, th_f=0.072)
gen_icon.build_vectors(AND)
gen_icon.build_adaptive(AND)

shutil.rmtree(BUILD, ignore_errors=True)
for d in ("res_c", "gen", "classes", "dex"):
    os.makedirs(os.path.join(BUILD, d), exist_ok=True)

# 2. aapt2 compile + link
run([os.path.join(BT, "aapt2.exe"), "compile", "--dir", os.path.join(AND, "res"),
     "-o", os.path.join(BUILD, "res.zip")])
run([os.path.join(BT, "aapt2.exe"), "link", "-o", os.path.join(BUILD, "base.apk"),
     "-I", PLATFORM, "--manifest", os.path.join(AND, "AndroidManifest.xml"),
     "-R", os.path.join(BUILD, "res.zip"), "-A", os.path.join(AND, "assets"),
     "--java", os.path.join(BUILD, "gen"), "--auto-add-overlay"])

# 3. javac
srcs = []
for base in (os.path.join(AND, "src"), os.path.join(BUILD, "gen")):
    for dp, _, fs in os.walk(base):
        for f in fs:
            if f.endswith(".java"):
                srcs.append(os.path.join(dp, f))
run([os.path.join(JDK, "bin", "javac.exe"), "--release", "8", "-encoding", "UTF-8", "-nowarn",
     "-classpath", PLATFORM, "-d", os.path.join(BUILD, "classes")] + srcs)

# 4. d8
classes = []
for dp, _, fs in os.walk(os.path.join(BUILD, "classes")):
    for f in fs:
        if f.endswith(".class"):
            classes.append(os.path.join(dp, f))
run([os.path.join(BT, "d8.bat"), "--release", "--lib", PLATFORM,
     "--output", os.path.join(BUILD, "dex")] + classes)

# 5. add classes.dex to apk
apk2 = os.path.join(BUILD, "unaligned.apk")
shutil.copyfile(os.path.join(BUILD, "base.apk"), apk2)
with zipfile.ZipFile(apk2, "a", zipfile.ZIP_DEFLATED) as z:
    z.write(os.path.join(BUILD, "dex", "classes.dex"), "classes.dex")

# 6. zipalign
aligned = os.path.join(BUILD, "aligned.apk")
run([os.path.join(BT, "zipalign.exe"), "-f", "-p", "4", apk2, aligned])

# 7. sign
ks = os.path.join(AND, "gensh-release.keystore")
if not os.path.exists(ks):
    run([os.path.join(JDK, "bin", "keytool.exe"), "-genkeypair", "-v", "-keystore", ks,
         "-storepass", "gensh2026", "-keypass", "gensh2026", "-alias", "gensh",
         "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000",
         "-dname", "CN=Gensh, OU=Gensh, O=Gensh, L=Cairo, C=EG"])
run([os.path.join(BT, "apksigner.bat"), "sign", "--ks", ks, "--ks-pass", "pass:gensh2026",
     "--key-pass", "pass:gensh2026", "--ks-key-alias", "gensh", "--out", OUT_APK, aligned])
run([os.path.join(BT, "apksigner.bat"), "verify", "--print-certs", OUT_APK])

# 8. mirror the APK into the web root + publish version.json (online updates for web + app)
import json, re, time
man = open(os.path.join(AND, "AndroidManifest.xml"), encoding="utf-8").read()
vc = int(re.search(r'versionCode="(\d+)"', man).group(1))
vn = re.search(r'versionName="([^"]+)"', man).group(1)
shutil.copyfile(OUT_APK, os.path.join(ROOT, "web", "gensh.apk"))
NOTES = ("جديد في Gensh " + vn + ":\n"
         "• 4 منصات في مكان واحد: دراما كافيه، أكوام، لاروزا، ماي سيد\n"
         "• فلاتر دقيقة: القسم + المنصة + السنة + النوع + الترتيب مع عدد النتائج\n"
         "• رمضان: تبويب بالسنين من 2013 لحد 2026 وكل سنة على حدة\n"
         "• الرئيسية فيها رمضان 2026 بس، واختيار المنصة فوري\n"
         "• مسلسلات وأفلام منفصلة، كل موسم وحلقاته داخل عمل واحد\n"
         "• تشغيل أسرع، بدائل تلقائية للجودة، وتحديث إجباري من داخل التطبيق")
with open(os.path.join(ROOT, "web", "version.json"), "w", encoding="utf-8", newline="\n") as f:
    json.dump({"versionCode": vc, "versionName": vn, "apk": "/gensh.apk",
               "built": time.strftime("%Y-%m-%d %H:%M"), "notes": NOTES}, f, ensure_ascii=False, indent=2)
    f.write("\n")
print("APK built:", OUT_APK, os.path.getsize(OUT_APK), "bytes", "| web/gensh.apk + web/version.json v" + vn)
