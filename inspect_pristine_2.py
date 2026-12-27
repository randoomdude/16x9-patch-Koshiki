import struct
import subprocess
from pathlib import Path
from PIL import Image

GAME = Path(r"G:\SteamLibrary\steamapps\common\Little Busters! English Edition")
PATCH = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\lbee-restoration-1.1.2\source")
INSPECT = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\work\16x9-patch\inspect")
CZUTIL = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\work\lbee-utils\target\release\czutil.exe")

(INSPECT / "uncensored_cg").mkdir(parents=True, exist_ok=True)
(INSPECT / "charcg").mkdir(parents=True, exist_ok=True)
(INSPECT / "othcg").mkdir(parents=True, exist_ok=True)


def parse_pak(path: Path):
    data = path.read_bytes()
    data_off, count, id_start, block_size, subdir_off, u2, u3, u4, flags = struct.unpack_from("<9I", data, 0)
    extra = {0: 1, 1: 2, 2: 4, 3: 5, 4: 7}.get(flags & 7, 0)
    entry_off = 0x24 + extra * 4
    entries = [struct.unpack_from("<II", data, entry_off + i * 8) for i in range(count)]
    return dict(
        data=data,
        data_off=data_off,
        count=count,
        id_start=id_start,
        block_size=block_size,
        flags=flags,
        after_entries=entry_off + count * 8,
        entries=entries,
    )


def parse_cz(buf: bytes):
    magic = buf[:4].rstrip(b"\x00").decode("ascii", "replace")
    hlen = struct.unpack_from("<I", buf, 4)[0]
    w, h, bpp = struct.unpack_from("<HHH", buf, 8)
    cb = buf[0x0E]
    x, y = struct.unpack_from("<hh", buf, 0x10)
    cw, ch, bw, bh = struct.unpack_from("<HHHH", buf, 0x14)
    extra8 = buf[0x1C:0x24].hex() if hlen == 36 else ""
    return dict(magic=magic, hlen=hlen, w=w, h=h, bpp=bpp, cb=cb, x=x, y=y, cw=cw, ch=ch, bw=bw, bh=bh, extra8=extra8)


def cz_decode(src: Path, dst: Path):
    r = subprocess.run([str(CZUTIL), "decode", str(src), str(dst)], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"{src}: {r.stderr} {r.stdout}")


print("=== 1. CHARCG 10023..10036 vs PATCH ===")
cp = parse_pak(GAME / "files" / "CHARCG.PAK")
for cid in [10001, 10023, 10024, 10025, 10027, 10029, 10031, 10033, 10035, 10037, 11888]:
    idx = cid - cp["id_start"]
    blk, sz = cp["entries"][idx]
    foff = blk * cp["block_size"]
    hdr = parse_cz(cp["data"][foff:foff + 36])
    print(f"stock {cid}: {hdr}")

for cid in [10001, 10023, 10025, 11888]:
    ppng = INSPECT / "charcg" / f"patch_{cid}.png"
    cz_decode(PATCH / "charcg-done" / str(cid), ppng)
    with Image.open(ppng) as pim:
        pb = pim.getbbox()
    idx = cid - cp["id_start"]
    blk, sz = cp["entries"][idx]
    foff = blk * cp["block_size"]
    scz = INSPECT / "charcg" / f"stock_{cid}.cz"
    spng = INSPECT / "charcg" / f"stock_{cid}.png"
    scz.write_bytes(cp["data"][foff:foff + sz])
    sh = parse_cz(cp["data"][foff:foff + 36])
    cz_decode(scz, spng)
    with Image.open(spng) as sim:
        sb = sim.getbbox()
    sb_canvas = (sh["x"] + sb[0], sh["y"] + sb[1], sh["x"] + sb[2], sh["y"] + sb[3])
    print(f"id={cid}: patch(1280x960) bbox={pb} | stock(1280x820) canvas_bbox={sb_canvas} raw_bbox={sb} xy=({sh['x']},{sh['y']})")

e23 = cp["entries"][10023 - 10001]
e24 = cp["entries"][10024 - 10001]
print("stock 10023 == 10024:", cp["data"][e23[0] * 2048:e23[0] * 2048 + e23[1]] == cp["data"][e24[0] * 2048:e24[0] * 2048 + e24[1]])
print("patch 10023 hdr:", parse_cz((PATCH / "charcg-done" / "10023").read_bytes()[:36]))

# Also compare pixel similarity between stock_10023 (cropped/scaled) and patch_10023!
with Image.open(INSPECT / "charcg" / "stock_10023.png") as sim, Image.open(INSPECT / "charcg" / "patch_10023.png") as pim:
    # Resize stock canvas (1280x820) bbox vs patch bbox height/width ratios
    pb = pim.getbbox()
    sb = sim.getbbox()
    sh = parse_cz((INSPECT / "charcg" / "stock_10023.cz").read_bytes()[:36])
    sc_w, sc_h = sb[2] - sb[0], sb[3] - sb[1]
    pc_w, pc_h = pb[2] - pb[0], pb[3] - pb[1]
    print(f"10023 silhouette sizes: stock={sc_w}x{sc_h} patch={pc_w}x{pc_h} ratio=({pc_w/sc_w:.3f}, {pc_h/sc_h:.3f})")
    # Check RGB color histogram / non-transparent mean color of stock 10023 vs patch 10023
    s_rgba = [p for p in sim.getdata() if p[3] > 200]
    p_rgba = [p for p in pim.getdata() if p[3] > 200]
    if s_rgba:
        print("stock 10023 avg RGB (a>200):", tuple(round(sum(p[c] for p in s_rgba)/len(s_rgba), 1) for c in range(3)))
    if p_rgba:
        print("patch 10023 avg RGB (a>200):", tuple(round(sum(p[c] for p in p_rgba)/len(p_rgba), 1) for c in range(3)))

# Check if ANY pristine stock sprite in 10023..10036 is referenced in ANY stock script or has same color as Suginami
print("\n=== 2. EVENTCG 15 UNCENSORED ALPHA CHECK + OVERLAY TABLE ===")
ep = parse_pak(GAME / "files" / "EVENTCG.PAK")
unc_ids = [1051, 1052, 1053, 1054, 1055, 1056, 1112, 1174, 1175, 1176, 1253, 1254, 1255, 1256, 1261]
ov_u16 = struct.unpack_from(f"<{(ep['data_off'] - ep['after_entries']) // 2}H", ep["data"], ep["after_entries"])
print("EVENTCG after_entries..data_off u16 count:", len(ov_u16))
for eid in unc_ids:
    idx = eid - ep["id_start"]
    val = ov_u16[idx] if idx < len(ov_u16) else None
    src = PATCH / "auxiliary-files" / "uncensored" / "eventcg-done" / str(eid)
    dst = INSPECT / "uncensored_cg" / f"{eid}.png"
    cz_decode(src, dst)
    with Image.open(dst) as im:
        a_ext = im.convert("RGBA").getchannel("A").getextrema()
        sz_im = im.size
    print(f"  unc {eid} (idx={idx:3d}): ov_u16[{idx}]={val} size={sz_im} alpha_extrema={a_ext}")
base_refs = [v for v in ov_u16[325:] if v in unc_ids]
print("EVENTCG base_id list refs to unc_ids:", base_refs)

print("\n=== 3. OTHCG NYKD_MASK01 ===")
op = parse_pak(GAME / "files" / "OTHCG.PAK")
for idx in range(1006, 1010):
    blk, sz = op["entries"][idx]
    foff = blk * op["block_size"]
    print(f"stock OTHCG idx={idx} id={op['id_start'] + idx} sz={sz} hdr={parse_cz(op['data'][foff:foff + 36])}")
blk, sz = op["entries"][1006]
foff = blk * op["block_size"]
stock_mask_cz = INSPECT / "othcg" / "NYKD_MASK01_stock.cz"
stock_mask_png = INSPECT / "othcg" / "NYKD_MASK01_stock.png"
unc_mask_cz = PATCH / "auxiliary-files" / "uncensored" / "othcg-done" / "NYKD_MASK01"
unc_mask_png = INSPECT / "othcg" / "NYKD_MASK01_unc.png"
main_mask_cz = PATCH / "othcg-done" / "NYKD_MASK01"
main_mask_png = INSPECT / "othcg" / "NYKD_MASK01_main.png"
stock_mask_cz.write_bytes(op["data"][foff:foff + sz])
print("stock==main:", stock_mask_cz.read_bytes() == main_mask_cz.read_bytes())
print("stock==unc :", stock_mask_cz.read_bytes() == unc_mask_cz.read_bytes())
print("main hdr:", parse_cz(main_mask_cz.read_bytes()[:36]))
print("unc  hdr:", parse_cz(unc_mask_cz.read_bytes()[:36]))
cz_decode(stock_mask_cz, stock_mask_png)
cz_decode(unc_mask_cz, unc_mask_png)
cz_decode(main_mask_cz, main_mask_png)
with Image.open(stock_mask_png) as s_im, Image.open(unc_mask_png) as u_im, Image.open(main_mask_png) as m_im:
    print(f"sizes: stock={s_im.size}/{s_im.mode}, unc={u_im.size}/{u_im.mode}, main={m_im.size}/{m_im.mode}")
    sb, ub, mb = s_im.convert("L").tobytes(), u_im.convert("L").tobytes(), m_im.convert("L").tobytes()
    if s_im.size == u_im.size:
        print("diff stock vs unc :", sum(1 for a, b in zip(sb, ub) if a != b), "/", len(sb))
        print("diff stock vs main:", sum(1 for a, b in zip(sb, mb) if a != b), "/", len(sb))
        print("diff main  vs unc :", sum(1 for a, b in zip(mb, ub) if a != b), "/", len(sb))
        print("stock extrema:", s_im.getextrema(), "main extrema:", m_im.getextrema(), "unc extrema:", u_im.getextrema())

print("\n=== 4. PRISTINE MOVIES ===")
def parse_webm(path: Path):
    data = path.read_bytes()[:65536]
    vi = data.find(b"\xe0")
    vdata = data[vi:vi + 256] if vi != -1 else data
    def fu(buf, tag):
        i = buf.find(tag)
        if i == -1:
            return None
        p = i + len(tag)
        if p >= len(buf):
            return None
        sz = buf[p]
        if sz & 0x80:
            ln = sz & 0x7F
            return int.from_bytes(buf[p + 1:p + 1 + ln], "big")
        return None
    return dict(size=path.stat().st_size, pw=fu(vdata, b"\xb0"), ph=fu(vdata, b"\xba"), dw=fu(vdata, b"\x54\xb0"), dh=fu(vdata, b"\x54\xba"))

for mp in sorted((GAME / "files" / "movie").rglob("*.webm")):
    print(mp.relative_to(GAME).as_posix(), parse_webm(mp))
