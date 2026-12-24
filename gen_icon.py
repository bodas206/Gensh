"""Generate Gensh icons: pure-green borderless G mark (no white, transparent bg).

Outputs:
  web/img/icon-{512,192,180}.png   full-bleed black + green G (PWA / maskable safe zone)
  web/img/gensh.ico, web/img/logo.svg  transparent green G (favicon / brand mark)
  android/res/mipmap-*/ic_launcher.png           legacy: transparent, green G only
  android/res/mipmap-*/ic_launcher_foreground.png adaptive foreground: transparent, safe-zone G
  android/res/mipmap-anydpi-v26/ic_launcher*.xml  adaptive icon (black bg + mono themed layer)
  android/res/drawable/ic_launcher_mono.xml, ic_stat_gensh.xml  white vector G (themed + status bar)
Pure stdlib (PNG/ICO/SVG writers built in).
"""
import math
import os
import struct
import zlib

GREEN = (48, 209, 88)
DARK = (4, 23, 10)
BLACK = (0, 0, 0)


def _chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def png(size, pixels):
    raw = bytearray()
    for y in range(size):
        raw.append(0)
        raw += pixels[y * size * 4:(y + 1) * size * 4]
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + _chunk(b"IEND", b""))


def _clamp01(v):
    return 0.0 if v < 0 else (1.0 if v > 1 else v)


def mark_alpha(x, y, size, r_f=0.285, th_f=0.105):
    """Coverage of the G mark at pixel (x, y): 1 inside, 0 outside, antialiased edge."""
    c = (size - 1) / 2.0
    R = size * r_f
    th = size * th_f
    aa = max(1.0, size / 256.0)
    dx, dy = x - c, y - c
    d = math.hypot(dx, dy)
    ang = math.degrees(math.atan2(dy, dx))  # 0 = right, +down
    ring = _clamp01((th * 0.5 - abs(d - R)) / aa + 0.5)
    if -48.0 <= ang <= 18.0:
        ring = 0.0
    half = th * 0.5
    bx0, bx1 = c - size * 0.005 * (r_f / 0.285), c + R + half * 0.35
    by0, by1 = c - half, c + half
    mx = _clamp01((min(x - bx0, bx1 - x)) / aa + 0.5)
    my = _clamp01((min(y - by0, by1 - y)) / aa + 0.5)
    bar = mx * my
    return max(ring, bar)


def render(size, fg=GREEN, bg=None, r_f=0.285, th_f=0.105):
    """RGBA pixels. bg=None -> transparent outside the mark; else full-bleed bg with fg mark.

    When bg is set it is the full-bleed tile colour and the mark is drawn in fg.
    When bg is None the mark itself is fg and everything else is transparent.
    """
    px = bytearray(size * size * 4)
    for y in range(size):
        for x in range(size):
            m = mark_alpha(x + 0.5, y + 0.5, size, r_f, th_f)
            idx = (y * size + x) * 4
            if bg is None:
                px[idx] = fg[0]
                px[idx + 1] = fg[1]
                px[idx + 2] = fg[2]
                px[idx + 3] = int(round(255 * m))
            else:
                px[idx] = int(round(bg[0] + (fg[0] - bg[0]) * m))
                px[idx + 1] = int(round(bg[1] + (fg[1] - bg[1]) * m))
                px[idx + 2] = int(round(bg[2] + (fg[2] - bg[2]) * m))
                px[idx + 3] = 255
    return px


def build_ico(path, sizes=(256, 64, 48, 32, 16)):
    frames = [(s, png(s, render(s, bg=None, r_f=0.34, th_f=0.125))) for s in sizes]
    head = struct.pack("<HHH", 0, 1, len(frames))
    offset = 6 + 16 * len(frames)
    entries, data = b"", b""
    for s, d in frames:
        w = 0 if s >= 256 else s
        entries += struct.pack("<BBBBHHII", w, w, 0, 0, 1, 32, len(d), offset)
        offset += len(d)
        data += d
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(head + entries + data)
    return path


def build_png(path, size, fg=GREEN, bg=None, r_f=0.285, th_f=0.105):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(png(size, render(size, fg=fg, bg=bg, r_f=r_f, th_f=th_f)))
    return path


# Green G mark, 512 viewBox, transparent (brand logo — same on web + app)
GLYPH_SVG = ('<path d="M355 146 A 148 148 0 1 0 397 302" fill="none" stroke="#30D158" '
             'stroke-width="58" stroke-linecap="butt"/><rect x="250" y="226" width="168" height="58" rx="0" fill="#30D158"/>')


def build_svg(path):
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">\n  ' + GLYPH_SVG + '\n</svg>\n')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(svg)
    return path


VECTOR_G = '''<?xml version="1.0" encoding="utf-8"?>
<vector xmlns:android="http://schemas.android.com/apk/res/android"
    android:width="%dpx" android:height="%dpx"
    android:viewportWidth="512" android:viewportHeight="512">
    <group android:translateX="%s" android:translateY="%s" android:scaleX="%s" android:scaleY="%s">
        <path android:pathData="M355,146 A148,148 0 1,0 397,302"
            android:strokeColor="#FFFFFFFF" android:strokeWidth="58"
            android:fillColor="#00000000" />
        <path android:pathData="M250,226 h168 v58 h-168 z" android:fillColor="#FFFFFFFF" />
    </group>
</vector>
'''


def build_vectors(and_dir):
    dr = os.path.join(and_dir, "drawable")
    os.makedirs(dr, exist_ok=True)
    # monochrome adaptive layer: 108dp canvas, 512 glyph scaled into the 66dp safe zone
    s = 68.0 / 512.0
    tr = (108 - 68.0) / 2.0
    with open(os.path.join(dr, "ic_launcher_mono.xml"), "w", encoding="utf-8") as f:
        f.write(VECTOR_G % (108, 108, tr, tr, s, s))
    # notification small icon: 24dp, white silhouette, fits the status-bar safe area
    s2 = 20.0 / 512.0
    tr2 = (24 - 20.0) / 2.0
    with open(os.path.join(dr, "ic_stat_gensh.xml"), "w", encoding="utf-8") as f:
        f.write(VECTOR_G % (24, 24, tr2, tr2, s2, s2))


def build_adaptive(and_dir):
    anydpi = os.path.join(and_dir, "mipmap-anydpi-v26")
    os.makedirs(anydpi, exist_ok=True)
    icon = '''<?xml version="1.0" encoding="utf-8"?>
<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">
    <background android:drawable="@color/ic_launcher_bg"/>
    <foreground android:drawable="@mipmap/ic_launcher_foreground"/>
    <monochrome android:drawable="@drawable/ic_launcher_mono"/>
</adaptive-icon>
'''
    for name in ("ic_launcher.xml", "ic_launcher_round.xml"):
        with open(os.path.join(anydpi, name), "w", encoding="utf-8") as f:
            f.write(icon)
    vals = os.path.join(and_dir, "values")
    os.makedirs(vals, exist_ok=True)
    with open(os.path.join(vals, "colors.xml"), "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="utf-8"?>\n<resources>\n'
                '    <color name="ic_launcher_bg">#000000</color>\n</resources>\n')


if __name__ == "__main__":
    root = os.path.dirname(os.path.abspath(__file__))
    img = os.path.join(root, "web", "img")
    out = build_ico(os.path.join(img, "gensh.ico"))
    print("icon:", out, os.path.getsize(out), "bytes")
    for size, name in ((512, "icon-512.png"), (192, "icon-192.png"), (180, "icon-180.png")):
        p = build_png(os.path.join(img, name), size, fg=GREEN, bg=BLACK, r_f=0.27, th_f=0.10)
        print("png:", p, os.path.getsize(p), "bytes")
    print("svg:", build_svg(os.path.join(img, "logo.svg")))
    # Android resources live in the Gradle module (android/src/main/res), not
    # the retired legacy path; keep the generated palette in colors.xml.
    ares = os.path.join(root, "android", "src", "main", "res")
    for dpi, size in (("mdpi", 48), ("hdpi", 72), ("xhdpi", 96), ("xxhdpi", 144), ("xxxhdpi", 192)):
        d = os.path.join(ares, "mipmap-" + dpi)
        os.makedirs(d, exist_ok=True)
        # legacy launcher: just the green G on transparent
        p = build_png(os.path.join(d, "ic_launcher.png"), size, fg=GREEN, bg=None, r_f=0.33, th_f=0.125)
        print("android:", p, os.path.getsize(p), "bytes")
        # adaptive foreground: 108dp canvas
        fsz = int(round(size * 108 / 48.0))
        p = build_png(os.path.join(d, "ic_launcher_foreground.png"), fsz, fg=GREEN, bg=None, r_f=0.195, th_f=0.072)
        print("android fg:", p, os.path.getsize(p), "bytes")
    build_vectors(ares)
    ad_any = os.path.join(ares, "mipmap-anydpi-v26")
    os.makedirs(ad_any, exist_ok=True)
    icon_xml = '''<?xml version="1.0" encoding="utf-8"?>
<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">
    <background android:drawable="@color/ic_launcher_bg"/>
    <foreground android:drawable="@mipmap/ic_launcher_foreground"/>
    <monochrome android:drawable="@drawable/ic_launcher_mono"/>
</adaptive-icon>
'''
    for name in ("ic_launcher.xml", "ic_launcher_round.xml"):
        with open(os.path.join(ad_any, name), "w", encoding="utf-8") as f:
            f.write(icon_xml)
    vals = os.path.join(ares, "values")
    os.makedirs(vals, exist_ok=True)
    with open(os.path.join(vals, "colors.xml"), "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="utf-8"?>\n<resources>\n'
                '    <color name="ic_launcher_bg">#0B0926</color>\n'
                '    <color name="gensh_accent">#FF3D7F</color>\n</resources>\n')
    print("adaptive + colors:", ad_any, vals)
