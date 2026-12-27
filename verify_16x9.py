import hashlib
import json
import struct
import subprocess
from pathlib import Path

GAME = Path(r"G:\SteamLibrary\steamapps\common\Little Busters! English Edition")
PATCH = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\lbee-restoration-1.1.2\source")
STAGE = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\work\16x9-patch")
CZUTIL = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\work\lbee-utils\target\release\czutil.exe")
SCRIPT_ORIG = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\work\LB_repack\steam\SCRIPT\SCRIPT_steam.PAK")
SAVE_LIVE = Path(r"C:\Program Files (x86)\Steam\userdata\41857346\635940\remote")
SAVE_BAK = STAGE / "save-backup-pre-16x9" / "remote"
TEMP_RT = STAGE / "verify-rt"
TEMP_RT.mkdir(parents=True, exist_ok=True)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().upper()


def parse_pak(path: Path):
    data = path.read_bytes()
    data_off, count, id_start, block_size, subdir_off, u2, u3, u4, flags = struct.unpack_from("<9I", data, 0)
    extra = {0: 1, 1: 2, 2: 4, 3: 5, 4: 7}.get(flags & 7, 0)
    entry_off = 0x24 + extra * 4
    entries = [struct.unpack_from("<II", data, entry_off + i * 8) for i in range(count)]
    return dict(data=data, data_off=data_off, count=count, id_start=id_start, block_size=block_size, flags=flags, entries=entries)


def parse_script_pak(path: Path):
    data = path.read_bytes()
    data_off, count, id_start, block_size, subdir_off, u2, u3, u4, flags = struct.unpack_from("<9I", data, 0)
    extra = {0: 1, 1: 2, 2: 4, 3: 5, 4: 7}.get(flags & 7, 0)
    entry_off = 0x24 + extra * 4
    entries = [struct.unpack_from("<II", data, entry_off + i * 8) for i in range(count)]
    # Read null-terminated names starting right after entries table
    name_block_start = entry_off + count * 8
    names = []
    pos = name_block_start
    for _ in range(count):
        end = data.index(b"\x00", pos)
        names.append(data[pos:end].decode("ascii"))
        pos = end + 1
    out = {}
    for name, (blk, sz) in zip(names, entries):
        out[name] = data[blk * block_size:blk * block_size + sz]
    return out


pristine = json.loads((STAGE / "pristine-hashes.json").read_text(encoding="utf-8"))

# 1. system.cnf & untouched files
untouched = [
    "system.cnf",
    "files/BATTLE.PAK", "files/BGCG.PAK", "files/GENCG.PAK", "files/GM.PAK",
    "files/PARTS.PAK", "files/PT.PAK", "files/SYSCG.PAK",
    "files/movie/AYA.webm", "files/movie/EDAL.webm", "files/movie/EDAL_en.webm",
    "files/movie/OP00.webm", "files/movie/OP00_en.webm",
]
for rel in untouched:
    actual = sha256(GAME / rel)
    expected = pristine[rel]["sha256"]
    assert actual == expected, f"UNTOUCHED MISMATCH: {rel} ({actual} != {expected})"
cnf = (GAME / "system.cnf").read_text(encoding="utf-8")
assert "SCREEN_WIDTH\t1280" in cnf and "SCREEN_HEIGHT\t720" in cnf and "SAVEDATA_PATH\tSTEAM_CLOUD" in cnf
print(f"[OK] system.cnf + {len(untouched)-1} untouched PAKs/HD movies match pristine hashes")

# 2. EXE & backup
assert sha256(GAME / "LITBUS_WIN32.exe") == sha256(STAGE / "LITBUS_WIN32_16x9.exe")
assert sha256(GAME / "LITBUS_WIN32-backup.exe") == sha256(STAGE / "LITBUS_WIN32_stock.exe")
print("[OK] LITBUS_WIN32.exe == 16x9 EXE; LITBUS_WIN32-backup.exe == stock EXE")

# 3. Low movies
for fn in ["EDAL.webm", "OP00.webm", "OP00_en.webm"]:
    assert sha256(GAME / "files/movie/low" / fn) == sha256(PATCH / "auxiliary-files/movie/low" / fn)
assert not (GAME / "files/movie/low/EDAL_en.webm").exists()
print("[OK] files/movie/low/ has 4:3 OP/ED and no EDAL_en.webm")

# 4. SCRIPT.PAK
s_orig = parse_script_pak(SCRIPT_ORIG)
s_cur = parse_script_pak(GAME / "files/SCRIPT.PAK")
assert set(s_orig.keys()) == set(s_cur.keys()) and len(s_cur) == 169
expected_changed = {"SEEN0520", "SEEN0524", "SEEN2000", "SEEN5000"}
changed = {k for k in s_orig if s_orig[k] != s_cur[k]}
assert changed == expected_changed, f"SCRIPT.PAK changed mismatch: {changed}"
for k in expected_changed:
    assert s_cur[k] == (STAGE / "script-16x9" / k).read_bytes(), f"SCRIPT {k} mismatch"
print("[OK] SCRIPT.PAK: 165 pristine + 4 exact aux scripts (SEEN0520, SEEN0524, SEEN2000, SEEN5000)")

# 5. EVENTCG.PAK
ep = parse_pak(GAME / "files/EVENTCG.PAK")
assert ep["count"] == 325
unc_ids = [1051, 1052, 1053, 1054, 1055, 1056, 1112, 1174, 1175, 1176, 1253, 1254, 1255, 1256, 1261]
for eid in unc_ids:
    idx = eid - ep["id_start"]
    blk, sz = ep["entries"][idx]
    actual = ep["data"][blk * ep["block_size"]:blk * ep["block_size"] + sz]
    expected = (PATCH / "auxiliary-files/uncensored/eventcg-done" / str(eid)).read_bytes()
    assert actual == expected, f"EVENTCG {eid} mismatch"
print(f"[OK] EVENTCG.PAK: 325 entries, 15 uncensored CGs match byte-for-byte")

# 6. OTHCG.PAK
op = parse_pak(GAME / "files/OTHCG.PAK")
assert op["count"] == 1012
blk, sz = op["entries"][1006]
actual_mask = op["data"][blk * op["block_size"]:blk * op["block_size"] + sz]
expected_mask = (STAGE / "othcg-16x9/NYKD_MASK01").read_bytes()
assert actual_mask == expected_mask and len(actual_mask) == 922652
m_tmp = TEMP_RT / "NYKD_MASK01.cz"
m_tmp.write_bytes(actual_mask)
r = subprocess.run([str(CZUTIL), "decode", str(m_tmp), str(TEMP_RT / "NYKD_MASK01.png")], capture_output=True, text=True)
assert r.returncode == 0, f"NYKD_MASK01 decode failed: {r.stderr}"
print("[OK] OTHCG.PAK: 1012 entries, NYKD_MASK01 matches 922,652 B 1280x720 CZ0 & decodes cleanly")

# 7. CHARCG.PAK
cp = parse_pak(GAME / "files/CHARCG.PAK")
assert cp["count"] == 1910
ov_vals = struct.unpack_from(f"<{(0xA800 - 0x9564)//2}H", cp["data"], 0x9564)
nz_ov = sum(1 for v in ov_vals if v != 0)
assert nz_ov == 1616, f"CHARCG overlay table altered! nonzero={nz_ov} (expected 1616)"
for sid in range(10023, 10037):
    idx = sid - cp["id_start"]
    blk, sz = cp["entries"][idx]
    actual = cp["data"][blk * cp["block_size"]:blk * cp["block_size"] + sz]
    expected = (STAGE / "suginami-charcg-16x9" / str(sid)).read_bytes()
    assert actual == expected, f"CHARCG {sid} mismatch"
    scz = TEMP_RT / f"{sid}.cz"
    scz.write_bytes(actual)
    r = subprocess.run([str(CZUTIL), "decode", str(scz), str(TEMP_RT / f"{sid}.png")], capture_output=True, text=True)
    assert r.returncode == 0, f"CHARCG {sid} decode failed: {r.stderr}"
print(f"[OK] CHARCG.PAK: 1910 entries, 14 Suginami sprites match & decode, overlay table intact ({nz_ov} nonzero)")

# 8. Steam Cloud saves byte-for-byte intact
bak_files = sorted(p.relative_to(SAVE_BAK).as_posix() for p in SAVE_BAK.rglob("*") if p.is_file())
live_files = sorted(p.relative_to(SAVE_LIVE).as_posix() for p in SAVE_LIVE.rglob("*") if p.is_file())
assert bak_files == live_files, f"Save file list mismatch: {set(bak_files) ^ set(live_files)}"
for rel in bak_files:
    assert sha256(SAVE_LIVE / rel) == sha256(SAVE_BAK / rel), f"Save file changed: {rel}"
print(f"[OK] Steam Cloud saves: {len(live_files)} files identical to pre-patch backup")
print("\nALL STATIC CHECKS PASSED!")
