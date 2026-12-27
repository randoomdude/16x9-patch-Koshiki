import hashlib
import json
import struct
import subprocess
from pathlib import Path
from PIL import Image

GAME = Path(r"G:\SteamLibrary\steamapps\common\Little Busters! English Edition")
PATCH = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\lbee-restoration-1.1.2\source")
STAGE = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\work\16x9-patch")
INSPECT = STAGE / "inspect"
CZUTIL = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\work\lbee-utils\target\release\czutil.exe")

INSPECT.mkdir(parents=True, exist_ok=True)
(INSPECT / "uncensored_cg").mkdir(exist_ok=True)
(INSPECT / "charcg").mkdir(exist_ok=True)
(INSPECT / "othcg").mkdir(exist_ok=True)


def parse_pak(path: Path):
    data = path.read_bytes()
    data_off, count, id_start, block_size, subdir_off, u2, u3, u4, flags = struct.unpack_from("<9I", data, 0)
    extra = {0: 1, 1: 2, 2: 4, 3: 5, 4: 7}.get(flags & 7, 0)
    entry_off = 0x24 + extra * 4
    entries = [struct.unpack_from("<II", data, entry_off + i * 8) for i in range(count)]
    after_entries = entry_off + count * 8
    return {
        "data": data,
        "data_off": data_off,
        "count": count,
        "id_start": id_start,
        "block_size": block_size,
        "subdir_off": subdir_off,
        "flags": flags,
        "extra": extra,
        "entry_off": entry_off,
        "after_entries": after_entries,
        "entries": entries,
    }


def parse_cz_hdr(buf: bytes):
    magic, hlen, w, h, bpp, cb, x, y, cw, ch, bw, bh = struct.unpack_from("<4sIHHBBhhHHHH", buf, 0)
    return {
        "magic": magic.rstrip(b"\x00").decode("ascii", errors="replace"),
        "hlen": hlen,
        "w": w,
        "h": h,
        "bpp": bpp,
        "cb": cb,
        "x": x,
        "y": y,
        "cw": cw,
        "ch": ch,
        "bw": bw,
        "bh": bh,
    }


def parse_cz_hdr_exact(buf: bytes):
    magic = buf[0:4].rstrip(b"\x00").decode("ascii", errors="replace")
    hlen = struct.unpack_from("<I", buf, 4)[0]
    w, h, bpp = struct.unpack_from("<HHH", buf, 8)
    cb = buf[0x0E]
    x, y = struct.unpack_from("<hh", buf, 0x10)
    cw, ch, bw, bh = struct.unpack_from("<HHHH", buf, 0x14)
    return {
        "magic": magic,
        "hlen": hlen,
        "w": w,
        "h": h,
        "bpp": bpp,
        "cb": cb,
        "x": x,
        "y": y,
        "cw": cw,
        "ch": ch,
        "bw": bw,
        "bh": bh,
    }


def cz_decode(src: Path, dst: Path):
    res = subprocess.run([str(CZUTIL), "decode", str(src), str(dst)], capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"czutil decode failed for {src}: {res.stderr}\n{res.stdout}")


def parse_webm_info(path: Path):
    # Minimal EBML scan for PixelWidth (0xB0), PixelHeight (0xBA), DisplayWidth (0x54B0), DisplayHeight (0x54BA)
    data = path.read_bytes()[:65536]
    def find_uint(tag_bytes):
        idx = data.find(tag_bytes)
        if idx == -1:
            return None
        pos = idx + len(tag_bytes)
        if pos >= len(data):
            return None
        sz = data[pos]
        if sz & 0x80:
            length = sz & 0x7F
            return int.from_bytes(data[pos + 1:pos + 1 + length], "big")
        return None
    return {
        "size": path.stat().st_size,
        "pixel_w": find_uint(b"\xb0"),
        "pixel_h": find_uint(b"\xba"),
        "display_w": find_uint(b"\x54\xb0"),
        "display_h": find_uint(b"\x54\xba"),
    }


print("=== 1. PRISTINE CHARCG.PAK ===")
cp = parse_pak(GAME / "files" / "CHARCG.PAK")
print(
    f"data_off={hex(cp['data_off'])} count={cp['count']} id_start={cp['id_start']} "
    f"block_size={cp['block_size']} flags={hex(cp['flags'])} extra={cp['extra']} "
    f"entry_off={hex(cp['entry_off'])} after_entries={hex(cp['after_entries'])} subdir_off={hex(cp['subdir_off'])}"
)
meta_off = cp["after_entries"]
# Check where metadata block ends and u16 overlay table begins
# Each metadata record is 12 bytes for 1910 entries = 22920 = 0x5988; 0x3BDC + 0x5988 = 0x9564
meta_end = meta_off + cp["count"] * 12
print(f"meta_off={hex(meta_off)} meta_end={hex(meta_end)}")
# Dump bytes around 0x9560..0x9580 and 0xA420..0xA440
print(f"bytes 0x9560..0x9580: {cp['data'][0x9560:0x9580].hex()}")
print(f"bytes 0xA420..0xA440: {cp['data'][0xA420:0xA440].hex()}")

ov_start = 0x9564
ov_vals_all = struct.unpack_from(f"<{(0xA800 - ov_start)//2}H", cp["data"], ov_start)
nz_ov = [(ov_start + i * 2, v) for i, v in enumerate(ov_vals_all) if v != 0]
print(f"Total non-zero u16s in 0x9564..0xA800: {len(nz_ov)}")
print("First 25 non-zero:", [(hex(a), v) for a, v in nz_ov[:25]])
print("Last 25 non-zero:", [(hex(a), v) for a, v in nz_ov[-25:]])

# Inspect key entries
key_ids = [10001, 10002, 10003, 10022] + list(range(10023, 10037)) + [10037, 10038, 10039, 10040, 10726, 11882, 11888, 11890, 11892, 11893]
for cid in key_ids:
    idx = cid - cp["id_start"]
    blk, sz = cp["entries"][idx]
    foff = blk * cp["block_size"]
    hdr = parse_cz_hdr_exact(cp["data"][foff:foff + 36])
    meta = struct.unpack_from("<6H", cp["data"], meta_off + idx * 12)
    meta_signed = struct.unpack_from("<4H2h", cp["data"], meta_off + idx * 12)
    ov_val_m2 = struct.unpack_from("<H", cp["data"], 0x9568 + (idx - 2) * 2)[0] if idx >= 2 else None
    ov_val_0 = struct.unpack_from("<H", cp["data"], 0x9564 + idx * 2)[0]
    print(
        f"id={cid} idx={idx:4d} sz={sz:7d} {hdr['magic']} hlen={hdr['hlen']} "
        f"{hdr['w']}x{hdr['h']} bpp={hdr['bpp']} cb={hdr['cb']} "
        f"xy=({hdr['x']},{hdr['y']}) crop=({hdr['cw']},{hdr['ch']}) bounds=({hdr['bw']},{hdr['bh']}) "
        f"meta={meta} ov@9564+2i={ov_val_0} ov@9568+2(i-2)={ov_val_m2}"
    )

# Also sample overall bounds/sizes across CHARCG slots 0..1891
from collections import Counter
bounds_counter = Counter()
xy_counter = Counter()
for idx in range(1892):
    blk, sz = cp["entries"][idx]
    foff = blk * cp["block_size"]
    h = parse_cz_hdr_exact(cp["data"][foff:foff + 28])
    bounds_counter[(h["bw"], h["bh"])] += 1
    if (h["w"], h["h"]) == (h["bw"], h["bh"]):
        xy_counter[(h["w"], h["h"], h["x"], h["y"])] += 1
print("CHARCG 0..1891 bounds counter:", bounds_counter.most_common(10))
print("CHARCG 0..1891 full-size (w,h,x,y):", xy_counter.most_common(10))

# Decode stock sprites 10023 (if non-tiny), 10726, 11890 for visual/bbox check
for cid in [10023, 10726, 11882, 11888, 11890]:
    idx = cid - cp["id_start"]
    blk, sz = cp["entries"][idx]
    foff = blk * cp["block_size"]
    raw_path = INSPECT / "charcg" / f"{cid}.cz"
    png_path = INSPECT / "charcg" / f"{cid}.png"
    raw_path.write_bytes(cp["data"][foff:foff + sz])
    cz_decode(raw_path, png_path)
    with Image.open(png_path) as im:
        bbox = im.getbbox()
        print(f"Decoded stock CHARCG {cid}: mode={im.mode} size={im.size} bbox={bbox}")

print("\n=== 2. PRISTINE EVENTCG.PAK + UNCENSORED ALPHA CHECK ===")
ep = parse_pak(GAME / "files" / "EVENTCG.PAK")
print(
    f"data_off={hex(ep['data_off'])} count={ep['count']} id_start={ep['id_start']} "
    f"block_size={ep['block_size']} flags={hex(ep['flags'])} after_entries={hex(ep['after_entries'])}"
)
unc_ids = [1051, 1052, 1053, 1054, 1055, 1056, 1112, 1174, 1175, 1176, 1253, 1254, 1255, 1256, 1261]
for eid in unc_ids + [1323, 1324]:
    idx = eid - ep["id_start"]
    blk, sz = ep["entries"][idx]
    foff = blk * ep["block_size"]
    h = parse_cz_hdr_exact(ep["data"][foff:foff + 28])
    print(f"stock EVENTCG {eid} (idx={idx:3d}): sz={sz:7d} {h['magic']} {h['w']}x{h['h']} bpp={h['bpp']} xy=({h['x']},{h['y']}) bounds=({h['bw']},{h['bh']})")

# Check EVENTCG overlay/extra table after entries
ep_extra_bytes = ep["data"][ep["after_entries"]:ep["data_off"]]
print(f"EVENTCG header extra table size={len(ep_extra_bytes)} bytes ({hex(ep['after_entries'])}..{hex(ep['data_off'])})")
# Print first 60 u16s of EVENTCG table after 12-byte metadata (if any)
print("EVENTCG bytes after entries[0:64]:", ep_extra_bytes[:64].hex())
# Check if unc_ids appear in EVENTCG metadata/tail
ep_meta_end = ep["after_entries"] + ep["count"] * 12
print(f"EVENTCG meta_end={hex(ep_meta_end)}, bytes[meta_end:meta_end+64]={ep['data'][ep_meta_end:ep_meta_end+64].hex()}")
ep_u16_tail = struct.unpack_from(f"<{(ep['data_off'] - ep_meta_end)//2}H", ep["data"], ep_meta_end)
for eid in unc_ids:
    if eid in ep_u16_tail:
        print(f"  EVENTCG tail references base id {eid}!")
# Decode all 15 uncensored CGs and check alpha == 255
for eid in unc_ids:
    src = PATCH / "auxiliary-files" / "uncensored" / "eventcg-done" / str(eid)
    dst = INSPECT / "uncensored_cg" / f"{eid}.png"
    cz_decode(src, dst)
    with Image.open(dst) as im:
        a_ext = im.convert("RGBA").getchannel("A").getextrema()
        print(f"  uncensored {eid}: size={im.size} mode={im.mode} alpha_extrema={a_ext}")

print("\n=== 3. PRISTINE OTHCG.PAK (NYKD_MASK01 & peers) ===")
op = parse_pak(GAME / "files" / "OTHCG.PAK")
print(f"data_off={hex(op['data_off'])} count={op['count']} id_start={op['id_start']} block_size={op['block_size']} flags={hex(op['flags'])}")
for idx in range(1006, 1010):
    blk, sz = op["entries"][idx]
    foff = blk * op["block_size"]
    h = parse_cz_hdr_exact(op["data"][foff:foff + 28])
    print(f"stock OTHCG idx={idx} id={op['id_start']+idx} sz={sz} {h}")

# Extract & decode stock NYKD_MASK01 (idx 1006) and uncensored NYKD_MASK01
blk, sz = op["entries"][1006]
foff = blk * op["block_size"]
stock_mask_cz = INSPECT / "othcg" / "NYKD_MASK01_stock.cz"
stock_mask_png = INSPECT / "othcg" / "NYKD_MASK01_stock.png"
unc_mask_cz = PATCH / "auxiliary-files" / "uncensored" / "othcg-done" / "NYKD_MASK01"
unc_mask_png = INSPECT / "othcg" / "NYKD_MASK01_unc.png"
main_mask_cz = PATCH / "othcg-done" / "NYKD_MASK01"
main_mask_png = INSPECT / "othcg" / "NYKD_MASK01_main.png"

stock_mask_cz.write_bytes(op["data"][foff:foff + sz])
print("stock mask header:", parse_cz_hdr_exact(stock_mask_cz.read_bytes()[:36]))
print("unc   mask header:", parse_cz_hdr_exact(unc_mask_cz.read_bytes()[:36]))
print("main  mask header:", parse_cz_hdr_exact(main_mask_cz.read_bytes()[:36]))
print("stock==main:", stock_mask_cz.read_bytes() == main_mask_cz.read_bytes())
print("stock==unc :", stock_mask_cz.read_bytes() == unc_mask_cz.read_bytes())
cz_decode(stock_mask_cz, stock_mask_png)
cz_decode(unc_mask_cz, unc_mask_png)
cz_decode(main_mask_cz, main_mask_png)

with Image.open(stock_mask_png) as s_im, Image.open(unc_mask_png) as u_im, Image.open(main_mask_png) as m_im:
    print(f"stock_mask PNG: size={s_im.size} mode={s_im.mode}")
    print(f"unc_mask   PNG: size={u_im.size} mode={u_im.mode}")
    print(f"main_mask  PNG: size={m_im.size} mode={m_im.mode}")
    # Also compute basic mean abs diff if same size, or vertical crop offsets if 720 vs 960
    sb = s_im.convert("L").tobytes()
    ub = u_im.convert("L").tobytes()
    if s_im.size == u_im.size:
        diff_px = sum(1 for a, b in zip(sb, ub) if a != b)
        print(f"stock vs unc diff pixels: {diff_px}/{len(sb)}")
        mb = m_im.convert("L").tobytes()
        diff_sm = sum(1 for a, b in zip(sb, mb) if a != b)
        print(f"stock vs main diff pixels: {diff_sm}/{len(sb)}")
    elif s_im.size == (1280, 720) and u_im.size == (1280, 960):
        import array
        for label, src_im in [("stock_vs_main", m_im), ("stock_vs_unc", u_im)]:
            print(f"Checking vertical crop match for {label}:")
            sl = s_im.convert("L")
            ul = src_im.convert("L")
            for y0 in [0, 60, 120, 180, 240]:
                crop = ul.crop((0, y0, 1280, y0 + 720))
                cb = crop.tobytes()
                exact = sum(1 for a, b in zip(sb, cb) if a == b)
                mad = sum(abs(a - b) for a, b in zip(sb[::16], cb[::16])) / (len(sb) // 16)
                print(f"  y0={y0:3d}: exact_px={exact}/{len(sb)} ({exact*100/len(sb):.2f}%) sample_MAD={mad:.3f}")

print("\n=== 4. PRISTINE MOVIES ===")
for mp in sorted((GAME / "files" / "movie").rglob("*.webm")):
    rel = mp.relative_to(GAME)
    print(rel, parse_webm_info(mp))
