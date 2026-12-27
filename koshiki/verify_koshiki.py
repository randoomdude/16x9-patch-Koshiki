import hashlib
import json
import struct
import subprocess
from pathlib import Path

GAME = Path(r"G:\SteamLibrary\steamapps\common\Little Busters! English Edition")
STAGE169 = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\work\16x9-patch")
KOSHIKI = STAGE169 / "koshiki"
CZUTIL = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\work\lbee-utils\target\release\czutil.exe")
SAVE_LIVE = Path(r"C:\Program Files (x86)\Steam\userdata\41857346\635940\remote")
SAVE_BAK = KOSHIKI / "backups" / "remote"
SCRIPT_ORIG = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\work\LB_repack\steam\SCRIPT\SCRIPT_steam.PAK")
RT = KOSHIKI / "verify-rt"
RT.mkdir(parents=True, exist_ok=True)


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def parse_pak(path: Path):
    data = path.read_bytes()
    data_off, count, id_start, block_size, subdir_off, u2, u3, u4, flags = struct.unpack_from("<9I", data, 0)
    extra = {0: 1, 1: 2, 2: 4, 3: 5, 4: 7}.get(flags & 7, 0)
    entry_off = 0x24 + extra * 4
    entries = [struct.unpack_from("<II", data, entry_off + i * 8) for i in range(count)]
    return dict(data=data, data_off=data_off, count=count, id_start=id_start, block_size=block_size, flags=flags, entries=entries, entry_off=entry_off)


def parse_script_pak(path: Path):
    p = parse_pak(path)
    pos = p["entry_off"] + p["count"] * 8
    names = []
    for _ in range(p["count"]):
        end = p["data"].index(b"\x00", pos)
        names.append(p["data"][pos:end].decode("ascii"))
        pos = end + 1
    out = {}
    for name, (blk, sz) in zip(names, p["entries"]):
        out[name] = p["data"][blk * p["block_size"]:blk * p["block_size"] + sz]
    return out


def main():
    # 1. Verify CHARCG.PAK
    cp = parse_pak(GAME / "files/CHARCG.PAK")
    assert cp["count"] == 1910
    ov_vals = struct.unpack_from(f"<{(0xA800 - 0x9564)//2}H", cp["data"], 0x9564)
    nz_ov = sum(1 for v in ov_vals if v != 0)
    assert nz_ov == 1616, f"Overlay table altered! nz={nz_ov}"

    # Verify Suginami 10023-10036 untouched
    for sid in range(10023, 10037):
        idx = sid - cp["id_start"]
        blk, sz = cp["entries"][idx]
        actual = cp["data"][blk * cp["block_size"]:blk * cp["block_size"] + sz]
        expected = (STAGE169 / "suginami-charcg-16x9" / str(sid)).read_bytes()
        assert actual == expected, f"Suginami {sid} mismatch!"

    # Verify 5 Koshiki CZ0s match & decode cleanly
    k_ids = [10037, 10038, 10039, 10040, 10334]
    for sid in k_ids:
        idx = sid - cp["id_start"]
        assert ov_vals[idx] == 0, f"{sid} ov != 0"
        blk, sz = cp["entries"][idx]
        actual = cp["data"][blk * cp["block_size"]:blk * cp["block_size"] + sz]
        expected = (KOSHIKI / "charcg-koshiki" / str(sid)).read_bytes()
        assert actual == expected, f"Koshiki {sid} mismatch!"
        cz = RT / f"{sid}.cz"
        cz.write_bytes(actual)
        r = subprocess.run([str(CZUTIL), "decode", str(cz), str(RT / f"{sid}.png")], capture_output=True, text=True)
        assert r.returncode == 0, f"czutil decode failed for {sid}: {r.stderr}"
    print(f"[OK] CHARCG.PAK: 1910 entries, overlay intact ({nz_ov} nonzero), 14 Suginami untouched, 5 Koshiki match & decode!")

    # 2. Verify SCRIPT.PAK
    s_orig = parse_script_pak(SCRIPT_ORIG)
    s_cur = parse_script_pak(GAME / "files/SCRIPT.PAK")
    assert set(s_orig.keys()) == set(s_cur.keys()) and len(s_cur) == 169
    expected_changed = {"SEEN0520", "SEEN0524", "SEEN2000", "SEEN5000", "SEEN0522"}
    changed = {k for k in s_orig if s_orig[k] != s_cur[k]}
    assert changed == expected_changed, f"SCRIPT.PAK changed mismatch: {changed}"
    for k in ("SEEN0520", "SEEN0524", "SEEN2000", "SEEN5000"):
        assert s_cur[k] == (STAGE169 / "script-16x9" / k).read_bytes(), f"{k} mismatch!"
    assert s_cur["SEEN0522"] == (KOSHIKI / "script-koshiki" / "SEEN0522").read_bytes(), "SEEN0522 mismatch!"
    print("[OK] SCRIPT.PAK: 164 stock + 4 aux + exact patched SEEN0522!")

    # 3. Verify Steam Cloud saves byte-for-byte identical to pre-Koshiki backup
    if SAVE_BAK.exists():
        bak_files = sorted(p.relative_to(SAVE_BAK).as_posix() for p in SAVE_BAK.rglob("*") if p.is_file())
        live_files = sorted(p.relative_to(SAVE_LIVE).as_posix() for p in SAVE_LIVE.rglob("*") if p.is_file())
        assert bak_files == live_files, f"Save file list mismatch: {set(bak_files) ^ set(live_files)}"
        for rel in bak_files:
            assert sha256(SAVE_LIVE / rel) == sha256(SAVE_BAK / rel), f"Save changed: {rel}"
        print(f"[OK] Steam Cloud saves: {len(live_files)} files byte-identical to pre-Koshiki backup!")
    print("\nALL KOSHIKI CHECKS PASSED!")


if __name__ == "__main__":
    main()
