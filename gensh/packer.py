"""Dean-Edwards packer unpacker (used by the 1vid embed player)."""
import re

_B36 = "0123456789abcdefghijklmnopqrstuvwxyz"


def _b36(n):
    if n == 0:
        return "0"
    out = ""
    while n:
        out = _B36[n % 36] + out
        n //= 36
    return out


def unpack(src):
    i = src.find("eval(function(p,a,c,k,e,d)")
    if i < 0:
        return src
    j = src.find("</script>", i)
    chunk = src[i:j if j > 0 else len(src)].strip()
    k2 = chunk.rfind("}(")
    if k2 < 0:
        return src
    tail = chunk[k2 + 2:]
    q = tail[0]
    if q not in "'\"":
        return src
    body = tail[1:]
    m = re.match(
        r"(.*?)" + re.escape(q) + r",(\d+),(\d+)," + re.escape(q) + r"(.*)" + re.escape(q)
        + r"\.split\(" + re.escape(q) + r"\|" + re.escape(q) + r"\)\)+$",
        body, re.S)
    if not m:
        return src
    p, c, k = m.group(1), int(m.group(3)), m.group(4).split("|")
    p = p.replace("\\" + q, q).replace("\\\\", "\\")
    for idx in range(c - 1, -1, -1):
        if idx < len(k) and k[idx]:
            p = re.sub(r"\b" + _b36(idx) + r"\b", k[idx].replace("\\", "\\\\"), p)
    return p
