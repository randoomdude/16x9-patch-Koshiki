import hashlib
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from PIL import Image, ImageFilter

GAME = Path(r"G:\SteamLibrary\steamapps\common\Little Busters! English Edition")
PATCH = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\lbee-restoration-1.1.2\source")
STAGE = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\work\16x9-patch")
INSPECT = STAGE / "inspect"
CZUTIL = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\work\lbee-utils\target\release\czutil.exe")
PAKUTIL = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\lbee-restoration-1.1.2\dependencies\pakutil-v0.2.1-a6-windows.exe")


def run(cmd):
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"Command failed ({r.returncode}): {cmd}\nSTDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}")
    return r


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def stage_mask():
    # 1. Stage NYKD_MASK01 (1280x720 8bpp CZ0, 922,652 bytes) — clean single-source crop
    othcg_stage = STAGE / "othcg-16x9"
    othcg_stage.mkdir(parents=True, exist_ok=True)
    stock_cz_path = INSPECT / "othcg" / "NYKD_MASK01_stock.cz"
    main_cz_path = PATCH / "othcg-done" / "NYKD_MASK01"
    unc_cz_path = PATCH / "auxiliary-files" / "uncensored" / "othcg-done" / "NYKD_MASK01"

    stock_raw = stock_cz_path.read_bytes()
    main_raw = main_cz_path.read_bytes()
    unc_raw = unc_cz_path.read_bytes()
    assert len(stock_raw) == 28 + 1024 + 1280 * 720, f"Unexpected stock mask len: {len(stock_raw)}"
    assert len(main_raw) == 28 + 1024 + 1280 * 960, f"Unexpected main mask len: {len(main_raw)}"
    assert len(unc_raw) == 28 + 1024 + 1280 * 960 - 1, f"Unexpected unc mask len: {len(unc_raw)}"

    m_px = main_raw[28 + 1024:]
    u_px = unc_raw[28 + 1024:]
    u_fixed = u_px[:195] + m_px[195:196] + u_px[195:]
    assert len(u_fixed) == 1280 * 960

    uc = Image.frombytes("L", (1280, 960), u_fixed).crop((0, 240, 1280, 960)).convert("L")
    assert uc.size == (1280, 720)
    preview_path = INSPECT / "othcg" / "NYKD_MASK01_16x9_preview.png"
    uc.save(preview_path)

    out_mask_bytes = stock_raw[:28 + 1024] + uc.tobytes()
    assert len(out_mask_bytes) == 922652
    out_mask_path = othcg_stage / "NYKD_MASK01"
    out_mask_path.write_bytes(out_mask_bytes)

    rt_mask_png = INSPECT / "othcg" / "NYKD_MASK01_roundtrip.png"
    run([CZUTIL, "decode", out_mask_path, rt_mask_png])
    with Image.open(rt_mask_png) as rt_im:
        assert rt_im.size == (1280, 720), f"Bad mask round-trip size: {rt_im.size}"
    print(f"[STAGE] NYKD_MASK01 OK (single-source crop y=240..960, {len(out_mask_bytes)} bytes, preview={preview_path})")


def stage_assets():
    stage_mask()

    # 2. Stage 14 Suginami 16:9 CZ0 sprites (10023..10036)
    png43_dir = STAGE / "suginami-png-4x3"
    png169_dir = STAGE / "suginami-png-16x9"
    cz_out_dir = STAGE / "suginami-charcg-16x9"
    rt_dir = INSPECT / "suginami-roundtrip"
    for d in [png43_dir, png169_dir, cz_out_dir, rt_dir]:
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True, exist_ok=True)

    for sid in range(10023, 10037):
        src_cz = PATCH / "charcg-done" / str(sid)
        p43 = png43_dir / f"{sid}.png"
        p169 = png169_dir / f"{sid}.png"
        out_cz = cz_out_dir / str(sid)
        rt_png = rt_dir / f"{sid}.png"

        run([CZUTIL, "decode", src_cz, p43])
        with Image.open(p43) as im:
            assert im.size == (1280, 960), f"{sid} unexpected patch size {im.size}"
            resized = im.convert("RGBA").resize((1094, 820), Image.LANCZOS)
        canvas = Image.new("RGBA", (1280, 820), (0, 0, 0, 0))
        canvas.paste(resized, (93, 0))
        bbox = canvas.getbbox()
        assert bbox is not None, f"{sid} empty canvas!"
        x0 = max(0, (bbox[0] - 8) & ~7)
        y0 = max(0, (bbox[1] - 8) & ~7)
        x1 = min(1280, (bbox[2] + 15) & ~7)
        y1 = min(820, (bbox[3] + 15) & ~7)
        w, h = x1 - x0, y1 - y0
        cropped = canvas.crop((x0, y0, x1, y1)).convert("RGBA")
        cropped.save(p169)

        header = struct.pack(
            "<4sIHHHBBhhHHHHHHI",
            b"CZ0\x00", 36, w, h, 32, 3, 0,
            x0, y0, w, h, 1280, 820,
            640, 770, 0,
        )
        assert len(header) == 36
        rgba_bytes = cropped.tobytes()
        out_cz.write_bytes(header + rgba_bytes)

        # Round-trip pixel-for-pixel verification via czutil decode
        run([CZUTIL, "decode", out_cz, rt_png])
        with Image.open(rt_png) as rim:
            assert rim.size == (w, h), f"{sid} rt size mismatch: {rim.size} vs {(w, h)}"
            assert rim.convert("RGBA").tobytes() == rgba_bytes, f"{sid} rt pixel mismatch!"
        print(f"[STAGE] Suginami {sid}: {w}x{h} @ ({x0},{y0}) bounds=(1280,820) len={len(header)+len(rgba_bytes)} OK")

    # 3. Stage 4 auxiliary scripts
    script_dir = STAGE / "script-16x9"
    if script_dir.exists():
        shutil.rmtree(script_dir)
    script_dir.mkdir(parents=True, exist_ok=True)
    for rel in [
        "auxiliary-files/uncensored/script-done/SEEN0520",
        "auxiliary-files/uncensored/script-done/SEEN0524",
        "auxiliary-files/suginami/script-done/SEEN2000",
        "auxiliary-files/suginami/script-done/SEEN5000",
    ]:
        src = PATCH / rel
        shutil.copy2(src, script_dir / src.name)
    print(f"[STAGE] scripts OK: {sorted(p.name for p in script_dir.iterdir())}")


def repack(pak_name: str, input_dir: Path):
    pak_src = GAME / "files" / pak_name
    pak_tmp = GAME / "files" / f"{pak_name}-temp"
    if pak_tmp.exists():
        pak_tmp.unlink()
    print(f"[REPACK] {pak_name} <- {input_dir} ...")
    run([PAKUTIL, pak_src, "replace", "-b", input_dir, pak_tmp])
    assert pak_tmp.exists() and pak_tmp.stat().st_size > 0, f"{pak_tmp} missing or empty"
    shutil.move(str(pak_tmp), str(pak_src))
    print(f"[REPACK] {pak_name} OK ({pak_src.stat().st_size} bytes)")


def apply_all():
    repack("EVENTCG.PAK", PATCH / "auxiliary-files" / "uncensored" / "eventcg-done")
    repack("OTHCG.PAK", STAGE / "othcg-16x9")
    repack("CHARCG.PAK", STAGE / "suginami-charcg-16x9")
    repack("SCRIPT.PAK", STAGE / "script-16x9")

    # Low movies (original 4:3 OP & ED); leave top-level 16:9 movies untouched
    low_src = PATCH / "auxiliary-files" / "movie" / "low"
    low_dst = GAME / "files" / "movie" / "low"
    for fn in ["EDAL.webm", "OP00.webm", "OP00_en.webm"]:
        shutil.copy2(low_src / fn, low_dst / fn)
        print(f"[MOVIE] Copied low/{fn} ({(low_dst / fn).stat().st_size} bytes)")
    edal_en = low_dst / "EDAL_en.webm"
    if edal_en.exists():
        edal_en.unlink()
        print("[MOVIE] Removed low/EDAL_en.webm")

    # Backup stock EXE and install clean 16:9 Movie-Type-label EXE
    stock_stage = STAGE / "LITBUS_WIN32_stock.exe"
    exe_16x9 = STAGE / "LITBUS_WIN32_16x9.exe"
    game_backup = GAME / "LITBUS_WIN32-backup.exe"
    game_exe = GAME / "LITBUS_WIN32.exe"

    expected_stock = "047748C47AB636B5A97954688C9CB3D0EE68DE7960166EB427C4E00F6B3F172D"
    assert sha256(stock_stage) == expected_stock, "Staged stock EXE hash mismatch!"
    shutil.copy2(stock_stage, game_backup)
    assert sha256(game_backup) == expected_stock, "Backup EXE hash mismatch!"
    shutil.copy2(exe_16x9, game_exe)
    assert sha256(game_exe) == sha256(exe_16x9), "Installed EXE hash mismatch!"
    print(f"[EXE] Installed LITBUS_WIN32_16x9.exe and verified LITBUS_WIN32-backup.exe")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    if mode == "mask":
        stage_mask()
    elif mode == "othcg":
        stage_mask()
        repack("OTHCG.PAK", STAGE / "othcg-16x9")
    elif mode in ("stage", "all"):
        stage_assets()
    if mode in ("apply", "all"):
        apply_all()
