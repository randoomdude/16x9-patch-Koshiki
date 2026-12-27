import hashlib
import struct
from pathlib import Path

GAME_SCRIPT_PAK = Path(r"G:\SteamLibrary\steamapps\common\Little Busters! English Edition\files\SCRIPT.PAK")
OPCODES_TXT = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\work\LB_repack\steam\core\opcode_steam.txt")
KOSHIKI = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\work\16x9-patch\koshiki")
OUT_DIR = KOSHIKI / "script-koshiki"
OUT_DIR.mkdir(parents=True, exist_ok=True)

EXPECTED_ORIG_SHA = "f6930e54c4a8f8cce0563ddd8b2c45872188d55eea4f6d7a5a31b28680d64238"
EXPECTED_HOOK_BYTES = bytes.fromhex("06003e00140004003d00")  # DRAW 1400 (6B) + WAIT (4B)
EXPECTED_END_BYTES = bytes.fromhex("06001801fa22")           # END at 548540

KENGO_X_EDITS = [
    (8325, 316284, 10416),
    (8334, 316810, 10404),
    (8355, 318268, 10416),
    (8372, 318926, 10368),
    (8389, 320334, 10428),
    (8398, 320612, 10392),
]

# (hook_num, hook_offset, fp, layer_mode (1 or 257), koshiki_id, pos_x, pos_y, desc)
HOOKS = [
    (1, 306798, 5149, 1,   10037, 640, 720, "rooftop 8114-8115: turned around (downcast)"),
    (2, 308564, 5166, 1,   10037, 640, 720, "rooftop 8138-8139: standing at edge (downcast)"),
    (3, 309442, 5176, 1,   10334, 640, 720, "rooftop 8155-8156: gust/shock gasp"),
    (4, 314824, 5268, 1,   10037, 640, 720, "room 8309-8310: solo intro"),
    (5, 316288, 5286, 257, 10038, 944, 720, "room 8326-8327: distressed objection w/ Kengo 10416"),
    (6, 316814, 5291, 257, 10038, 944, 720, "room 8335-8336: distressed objection w/ Kengo 10404"),
    (7, 318272, 5305, 257, 10037, 944, 720, "room 8356-8357: remorseful apology w/ Kengo 10416"),
    (8, 318930, 5315, 257, 10039, 944, 720, "room 8373-8374: solemn tearful promise w/ Kengo 10368"),
    (9, 320338, 5328, 257, 10040, 944, 720, "room 8390-8391: soft surprise/hope w/ Kengo 10428"),
    (10, 320616, 5333, 257, 10040, 944, 720, "room 8399-8400: tentative hope w/ Kengo 10392"),
]


def extract_seen0522(pak_path: Path) -> bytes:
    data = pak_path.read_bytes()
    data_off, count, id_start, block_size, subdir_off, u2, u3, u4, flags = struct.unpack_from("<9I", data, 0)
    extra = {0: 1, 1: 2, 2: 4, 3: 5, 4: 7}.get(flags & 7, 0)
    entry_off = 0x24 + extra * 4
    entries = [struct.unpack_from("<II", data, entry_off + i * 8) for i in range(count)]
    pos = entry_off + count * 8
    names = []
    for _ in range(count):
        end = data.index(b"\x00", pos)
        names.append(data[pos:end].decode("ascii"))
        pos = end + 1
    idx = names.index("SEEN0522")
    blk, sz = entries[idx]
    return data[blk * block_size:blk * block_size + sz]


def parse_commands(buf: bytes, opnames: dict):
    cmds = []
    pos = 0
    while pos < len(buf):
        clen, op, flag = struct.unpack_from("<HBB", buf, pos)
        assert clen >= 4 and pos + clen <= len(buf), f"Bad cmd at {pos}: len={clen} op=0x{op:02x}"
        raw = buf[pos:pos + clen]
        fp = []
        param = buf[pos + 4:pos + clen]
        if flag >= 2:
            fp = list(struct.unpack_from("<HH", buf, pos + 4))
            param = buf[pos + 8:pos + clen]
        elif flag == 1:
            fp = [struct.unpack_from("<H", buf, pos + 4)[0]]
            param = buf[pos + 6:pos + clen]
        align = 1 if clen % 2 else 0
        cmds.append(dict(
            idx=len(cmds),
            pos=pos,
            len=clen,
            op=op,
            opstr=opnames.get(op, f"OP_{op:02X}"),
            flag=flag,
            fp=fp,
            param=param,
            raw=raw,
        ))
        pos += clen + align
    assert pos == len(buf), f"Trailing bytes: {pos} != {len(buf)}"
    return cmds


def encode_imageload(mode: int, img_id: int, x: int, y: int) -> bytes:
    assert mode in (1, 257)
    layer = 0 if mode == 1 else 1
    return struct.pack("<HHBBHHHH", 14, 0x002C, 1, layer, img_id, 0, x, y)


def encode_goto_fp(fp: int, target_off: int) -> bytes:
    return struct.pack("<HBBHI", 10, 0x0E, 1, fp, target_off)


def encode_goto_plain(target_off: int) -> bytes:
    return struct.pack("<HBBI", 8, 0x0E, 0, target_off)


def extract_jump_targets(cmds):
    targets = []
    for c in cmds:
        op = c["opstr"]
        p = c["param"]
        if op == "GOTO" and len(p) == 4:
            t = struct.unpack_from("<I", p, 0)[0]
            targets.append((c["idx"], c["pos"], op, t))
        elif op == "GOSUB" and len(p) == 4:
            t = struct.unpack_from("<I", p, 0)[0]
            targets.append((c["idx"], c["pos"], op, t))
        elif op in ("IFN", "IFY"):
            # Conditional jump ends with uint32 target offset
            if len(p) >= 4:
                t = struct.unpack_from("<I", p, len(p) - 4)[0]
                targets.append((c["idx"], c["pos"], op, t))
        elif op == "SELECT" or op == "JUMP":
            # Scan known offset fields only for JUMP
            if op == "JUMP" and len(p) >= 4:
                t = struct.unpack_from("<I", p, len(p) - 4)[0]
                targets.append((c["idx"], c["pos"], op, t))
    return targets


def main():
    opnames = {i: s for i, s in enumerate(OPCODES_TXT.read_text(encoding="utf-8").splitlines())}
    orig = extract_seen0522(GAME_SCRIPT_PAK)
    orig_sha = hashlib.sha256(orig).hexdigest()
    assert orig_sha == EXPECTED_ORIG_SHA, f"SEEN0522 SHA mismatch: {orig_sha}"
    assert len(orig) == 548546 and orig[-6:] == EXPECTED_END_BYTES
    print(f"[OK] Loaded pristine/current SEEN0522 ({len(orig)} B, sha256={orig_sha[:16]}...)")

    orig_cmds = parse_commands(orig, opnames)
    orig_by_pos = {c["pos"]: c for c in orig_cmds}
    used_fps = set()
    for c in orig_cmds:
        for f in c["fp"]:
            used_fps.add(f)

    # Check opcode names for GOTO/DRAW/WAIT/IMAGELOAD/END
    for off in (306798, 306804, 548540):
        c = orig_by_pos[off]
        print(f"  cmd @{off}: idx={c['idx']} op={c['opstr']} (0x{c['op']:02x}) flag={c['flag']} fp={c['fp']} len={c['len']} raw={c['raw'].hex()}")

    # Check no existing jumps hit WAIT offsets or END offset
    forbidden_targets = {off + 6 for _, off, *_ in HOOKS} | {548540}
    orig_jumps = extract_jump_targets(orig_cmds)
    bad_hits = [j for j in orig_jumps if j[3] in forbidden_targets]
    assert not bad_hits, f"Existing jumps hit hook WAIT/END: {bad_hits}"
    # Also verify all orig GOTO/GOSUB/IFN/IFY targets land on valid command starts
    # (Skip IFN/IFY if any weird encoding doesn't end in offset)
    goto_targets = [j for j in orig_jumps if j[2] in ("GOTO", "GOSUB")]
    for ci, cp, op, t in goto_targets:
        assert t in orig_by_pos, f"Original {op} @cmd {ci} ({cp}) -> invalid offset {t}"
    print(f"[OK] Original {len(orig_cmds)} cmds, {len(goto_targets)} GOTO/GOSUB targets valid, 0 hit hook WAIT/END")

    # Verify all 10 hook fps are unused
    for n, off, fp, mode, kid, x, y, desc in HOOKS:
        assert fp not in used_fps, f"Hook {n} fp={fp} already used!"
        assert orig[off:off + 10] == EXPECTED_HOOK_BYTES, f"Hook {n} bytes mismatch at {off}"
        assert orig_by_pos[off]["opstr"] == "DRAW" and orig_by_pos[off + 6]["opstr"] == "WAIT"
    print(f"[OK] All 10 hook fixed_params unused and all 10 DRAW+WAIT slots match")

    # Build patched bytecode
    end_off = len(orig) - 6
    assert end_off == 548540
    body = bytearray(orig[:end_off])
    tramp_blob = bytearray()
    tramp_base = end_off

    # 1. Apply 6 Kengo X-coord edits (640 -> 336)
    for cmd_idx, x_off, k_id in KENGO_X_EDITS:
        old_x = struct.unpack_from("<H", body, x_off)[0]
        assert old_x == 640, f"Kengo cmd {cmd_idx} @{x_off}: expected x=640, got {old_x}"
        il_cmd = orig_by_pos[x_off - 10]
        assert il_cmd["opstr"] == "IMAGELOAD" and struct.unpack_from("<H", body, x_off - 4)[0] == k_id
        struct.pack_into("<H", body, x_off, 336)
    print(f"[OK] Applied 6 Kengo X edits (640 -> 336)")

    # 2. Apply 10 hooks + 32-byte trampolines
    draw_wait = EXPECTED_HOOK_BYTES  # 6B DRAW 1400 + 4B WAIT
    assert len(draw_wait) == 10
    for n, off, fp, mode, kid, x, y, desc in HOOKS:
        tramp_off = tramp_base + len(tramp_blob)
        ret_off = off + 10
        assert ret_off in orig_by_pos, f"Return off {ret_off} not a command start!"
        il = encode_imageload(mode, kid, x, y)
        ret = encode_goto_plain(ret_off)
        tramp = il + draw_wait + ret
        assert len(tramp) == 32, f"Trampoline len {len(tramp)} != 32"
        tramp_blob.extend(tramp)

        call = encode_goto_fp(fp, tramp_off)
        assert len(call) == 10
        body[off:off + 10] = call
        print(f"  hook {n:2d} @{off} fp={fp} -> tramp @{tramp_off} ({kid} m={mode} ({x},{y})) -> ret @{ret_off} | {desc}")

    patched = bytes(body) + bytes(tramp_blob) + EXPECTED_END_BYTES
    assert len(patched) == 548866, f"Expected 548866 B, got {len(patched)}"

    # Re-parse and verify exhaustively!
    new_cmds = parse_commands(patched, opnames)
    new_by_pos = {c["pos"]: c for c in new_cmds}

    # Verify every MESSAGE and SELECT has IDENTICAL offset and raw bytes
    orig_ms = [(c["pos"], c["opstr"], c["raw"]) for c in orig_cmds if c["opstr"] in ("MESSAGE", "SELECT")]
    new_ms = [(c["pos"], c["opstr"], c["raw"]) for c in new_cmds if c["opstr"] in ("MESSAGE", "SELECT")]
    assert orig_ms == new_ms, "MESSAGE/SELECT mismatch!"
    n_msg = sum(1 for _, o, _ in new_ms if o == "MESSAGE")
    n_sel = sum(1 for _, o, _ in new_ms if o == "SELECT")
    print(f"[OK] All {n_msg} MESSAGE and {n_sel} SELECT cmds have IDENTICAL offsets and raw bytes!")

    # Verify EVERY GOTO/GOSUB target in patched script lands on valid command start
    new_jumps = extract_jump_targets(new_cmds)
    new_gotos = [j for j in new_jumps if j[2] in ("GOTO", "GOSUB")]
    for ci, cp, op, t in new_gotos:
        assert t in new_by_pos, f"Patched {op} @cmd {ci} ({cp}) -> invalid target {t}"
    print(f"[OK] All {len(new_gotos)} GOTO/GOSUB targets in patched script land on valid command boundaries")

    # Verify our new trampolines decode cleanly as IMAGELOAD -> DRAW -> WAIT -> GOTO
    for n, off, fp, mode, kid, x, y, desc in HOOKS:
        hc = new_by_pos[off]
        assert hc["opstr"] == "GOTO" and hc["flag"] == 1 and hc["fp"] == [fp]
        t_off = struct.unpack_from("<I", hc["param"], 0)[0]
        c1 = new_by_pos[t_off]
        c2 = new_by_pos[t_off + c1["len"]]
        c3 = new_by_pos[t_off + c1["len"] + c2["len"]]
        c4 = new_by_pos[t_off + c1["len"] + c2["len"] + c3["len"]]
        assert (c1["opstr"], c2["opstr"], c3["opstr"], c4["opstr"]) == ("IMAGELOAD", "DRAW", "WAIT", "GOTO"), \
            f"Bad trampoline decode for hook {n}: {c1['opstr'], c2['opstr'], c3['opstr'], c4['opstr']}"
        assert struct.unpack_from("<I", c4["param"], 0)[0] == off + 10
    print(f"[OK] All 10 trampolines decode cleanly as IMAGELOAD -> DRAW -> WAIT -> GOTO")

    out_path = OUT_DIR / "SEEN0522"
    out_path.write_bytes(patched)
    out_sha = hashlib.sha256(patched).hexdigest()
    print(f"[WROTE] {out_path} ({len(patched)} B, sha256={out_sha})")


if __name__ == "__main__":
    main()
