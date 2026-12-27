import shutil
import struct
import subprocess
from pathlib import Path
from PIL import Image

GAME = Path(r"G:\SteamLibrary\steamapps\common\Little Busters! English Edition")
FILES = GAME / "files"
KOSHIKI = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\work\16x9-patch\koshiki")
REFS = KOSHIKI / "refs"
TMP = KOSHIKI / "tmp_extract"
BAK_CZ = KOSHIKI / "backups" / "orig_charcg"
BAK_PNG = KOSHIKI / "backups" / "orig_charcg_preview"
CZUTIL = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\work\lbee-utils\target\release\czutil.exe")
TAKAFUMI_SRC = Path(r"C:\Users\Reiwa\.t3\userdata\attachments\a5aca207-5ba0-4dce-8d67-dc794fb4822c-86c1b949-73de-4854-a2c7-26623c643df8.png")

for d in (REFS, TMP, BAK_CZ, BAK_PNG):
    d.mkdir(parents=True, exist_ok=True)


def parse_pak(path: Path):
    data = path.read_bytes()
    data_off, count, id_start, block_size, subdir_off, u2, u3, u4, flags = struct.unpack_from("<9I", data, 0)
    extra = {0: 1, 1: 2, 2: 4, 3: 5, 4: 7}.get(flags & 7, 0)
    entry_off = 0x24 + extra * 4
    entries = [struct.unpack_from("<II", data, entry_off + i * 8) for i in range(count)]
    names = None
    if flags & 0x200:
        pos = entry_off + count * 8
        names = []
        for _ in range(count):
            end = data.index(b"\x00", pos)
            names.append(data[pos:end].decode("ascii", errors="replace"))
            pos = end + 1
    meta = None
    if path.name.upper() == "CHARCG.PAK":
        meta = [struct.unpack_from("<6H", data, 0x3BDC + i * 12) for i in range(count)]
    return dict(
        name=path.name,
        data=data,
        data_off=data_off,
        count=count,
        id_start=id_start,
        block_size=block_size,
        flags=flags,
        entry_off=entry_off,
        entries=entries,
        names=names,
        meta=meta,
    )


def get_entry(pak, entry_id=None, entry_name=None):
    if entry_name is not None:
        if pak["names"] is None:
            # Try scanning null-terminated strings anyway after entries
            pos = pak["entry_off"] + pak["count"] * 8
            names = []
            for _ in range(pak["count"]):
                end = pak["data"].index(b"\x00", pos)
                names.append(pak["data"][pos:end].decode("ascii", errors="replace"))
                pos = end + 1
            pak["names"] = names
        idx = pak["names"].index(entry_name)
    else:
        idx = entry_id - pak["id_start"]
    blk, sz = pak["entries"][idx]
    return idx, pak["data"][blk * pak["block_size"]:blk * pak["block_size"] + sz]


def parse_cz_header(raw: bytes):
    magic = raw[:4]
    hlen, w, h, bpp, color_block, pad = struct.unpack_from("<IHHHBB", raw, 4)
    x0, y0, cw, ch, bw, bh = struct.unpack_from("<hhHHHH", raw, 16)
    ax = ay = None
    if hlen >= 36:
        ax, ay = struct.unpack_from("<HH", raw, 28)
    return dict(magic=magic, hlen=hlen, w=w, h=h, bpp=bpp, x0=x0, y0=y0, cw=cw, ch=ch, bw=bw, bh=bh, ax=ax, ay=ay)


def decode_cz_to_png(raw: bytes, out_png: Path, tag: str):
    hdr = parse_cz_header(raw)
    tmp_cz = TMP / f"{tag}.cz"
    tmp_cz.write_bytes(raw)
    r = subprocess.run([str(CZUTIL), "decode", str(tmp_cz), str(out_png)], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"czutil decode failed for {tag} (hdr={hdr}):\n{r.stdout}\n{r.stderr}")
    return hdr


def composite_on_canvas(base_png: Path, base_hdr: dict, ov_png: Path = None, ov_hdr: dict = None, out_png: Path = None):
    cw = base_hdr["bw"] or 1280
    ch = base_hdr["bh"] or 820
    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    with Image.open(base_png) as bim:
        canvas.alpha_composite(bim.convert("RGBA"), (base_hdr["x0"], base_hdr["y0"]))
    if ov_png is not None and ov_hdr is not None:
        with Image.open(ov_png) as oim:
            canvas.alpha_composite(oim.convert("RGBA"), (ov_hdr["x0"], ov_hdr["y0"]))
    canvas.save(out_png)
    return canvas


def main():
    # 1. EVENTCG
    ep = parse_pak(FILES / "EVENTCG.PAK")
    print(f"EVENTCG.PAK: count={ep['count']} id_start={ep['id_start']} flags=0x{ep['flags']:x}")
    for eid in (1077, 1078):
        _, raw = get_entry(ep, entry_id=eid)
        hdr = decode_cz_to_png(raw, REFS / f"ev{eid}.png", f"ev{eid}")
        print(f"  ev{eid}: {hdr}")

    # 2. CHARCG
    cp = parse_pak(FILES / "CHARCG.PAK")
    print(f"CHARCG.PAK: count={cp['count']} id_start={cp['id_start']} flags=0x{cp['flags']:x}")
    ov_vals = struct.unpack_from(f"<{(0xA800 - 0x9564)//2}H", cp["data"], 0x9564)

    def dump_char(sid, out_path):
        idx, raw = get_entry(cp, entry_id=sid)
        hdr = decode_cz_to_png(raw, out_path, f"char_{sid}")
        ov = ov_vals[idx] if idx < len(ov_vals) else None
        meta = cp["meta"][idx]
        print(f"  char {sid}: ov={ov} meta={meta} hdr={hdr}")
        return raw, hdr, ov

    _, h_mio, _ = dump_char(10783, TMP / "mio_10783_crop.png")
    composite_on_canvas(TMP / "mio_10783_crop.png", h_mio, out_png=REFS / "mio_10783.png")

    _, h_rin, _ = dump_char(11097, TMP / "rin_11097_crop.png")
    composite_on_canvas(TMP / "rin_11097_crop.png", h_rin, out_png=REFS / "rin_11097.png")

    _, h_kbase, _ = dump_char(10368, TMP / "kengo_10368_crop.png")
    composite_on_canvas(TMP / "kengo_10368_crop.png", h_kbase, out_png=REFS / "kengo_10368.png")

    for kface in (10416, 10404, 10428, 10392):
        _, h_kf, ov_kf = dump_char(kface, TMP / f"kengo_{kface}_ov.png")
        base_id = ov_kf if ov_kf else 10368
        assert ov_kf == 0 or base_id == 10368, f"Unexpected overlay base for {kface}: ov={ov_kf}"
        composite_on_canvas(
            TMP / "kengo_10368_crop.png", h_kbase,
            TMP / f"kengo_{kface}_ov.png", h_kf,
            out_png=REFS / f"kengo_{kface}.png",
        )

    # Backup original target slots + preview
    print("Target unused CHARCG slots:")
    for sid in (10037, 10038, 10039, 10040, 10334, 10337):
        raw, hdr, ov = dump_char(sid, BAK_PNG / f"{sid}_crop.png")
        composite_on_canvas(BAK_PNG / f"{sid}_crop.png", hdr, out_png=BAK_PNG / f"{sid}.png")
        if sid in (10037, 10038, 10039, 10040, 10334):
            (BAK_CZ / str(sid)).write_bytes(raw)

    # 3. BGCG
    bp = parse_pak(FILES / "BGCG.PAK")
    print(f"BGCG.PAK: count={bp['count']} id_start={bp['id_start']} flags=0x{bp['flags']:x}")
    for bid in (83, 188):
        _, raw = get_entry(bp, entry_id=bid)
        hdr = decode_cz_to_png(raw, REFS / f"bg_{bid}.png", f"bg_{bid}")
        print(f"  bg_{bid}: {hdr}")

    # 4. PARTS (SS_MW00_A)
    pp = parse_pak(FILES / "PARTS.PAK")
    print(f"PARTS.PAK: count={pp['count']} id_start={pp['id_start']} flags=0x{pp['flags']:x}")
    idx, raw = get_entry(pp, entry_name="SS_MW00_A")
    hdr = decode_cz_to_png(raw, REFS / "textbox_SS_MW00_A.png", "SS_MW00_A")
    print(f"  SS_MW00_A (idx={idx}): {hdr}")

    # 5. Copy Takafumi pose mockup
    shutil.copy2(TAKAFUMI_SRC, REFS / "takafumi_mockup.png")
    with Image.open(REFS / "takafumi_mockup.png") as im:
        print(f"  takafumi_mockup.png: size={im.size} mode={im.mode}")

    # Also copy existing ev1075.png for convenience if present
    ev1075 = KOSHIKI.parent / "inspect" / "ev1075.png"
    if ev1075.exists():
        shutil.copy2(ev1075, REFS / "ev1075.png")
        print(f"  copied ev1075.png")

    print("DONE extracting refs!")


if __name__ == "__main__":
    main()
