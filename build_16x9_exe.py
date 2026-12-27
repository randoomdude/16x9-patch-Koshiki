from pathlib import Path
import struct

STAGE = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\work\16x9-patch")
STOCK = STAGE / "LITBUS_WIN32_stock.exe"
V112 = STAGE / "LITBUS_WIN32_v112.exe"
OUT = STAGE / "LITBUS_WIN32_16x9.exe"

TEXT_REVERTS = [
    (0x136D3A, bytes.fromhex("688d020000"), bytes.fromhex("68b4010000"), "Status push 653->436"),
    (0x136DD8, bytes.fromhex("688d020000"), bytes.fromhex("68b4010000"), "Status push 653->436"),
    (0x170521, bytes.fromhex("6869030000"), bytes.fromhex("6879020000"), "Battle push 873->633"),
    (0x1708A7, bytes.fromhex("681c030000"), bytes.fromhex("682c020000"), "Battle push 796->556"),
    (0x170928, bytes.fromhex("681c030000"), bytes.fromhex("682c020000"), "Battle push 796->556"),
    (0x1748E5, bytes.fromhex("6880030000"), bytes.fromhex("687c020000"), "Battle push 896->636"),
    (0x174900, bytes.fromhex("686a040000"), bytes.fromhex("687e040000"), "Battle push 1130->1150"),
    (0x178DB4, bytes.fromhex("68c0030000"), bytes.fromhex("68d0020000"), "BattleVS push 960->720"),
    (0x178DE3, bytes.fromhex("68c0030000"), bytes.fromhex("68d0020000"), "BattleVS push 960->720"),
    (0x178E0B, bytes.fromhex("68ee030000"), bytes.fromhex("68fe020000"), "BattleVS push 1006->766"),
    (0x178E33, bytes.fromhex("681c040000"), bytes.fromhex("682c030000"), "BattleVS push 1052->812"),
    (0x1795DF, bytes.fromhex("68e6010000"), bytes.fromhex("686e010000"), "BattleVS push 486->366"),
    (0x17979C, bytes.fromhex("ba00030000"), bytes.fromhex("ba10020000"), "BattleVS mov edx 768->528"),
    (0x179CD0, bytes.fromhex("6835030000"), bytes.fromhex("6845020000"), "BattleVS push 821->581"),
]

stock = STOCK.read_bytes()
v112 = V112.read_bytes()
out = bytearray(v112)

# 1. Restore entire .data section from stock (0x3DF000..0x49A000)
out[0x3DF000:0x49A000] = stock[0x3DF000:0x49A000]

# 2. In .rdata, revert only the Battle float byte at 0x3BED72 (796.0 -> 556.0)
assert out[0x3BED72] == 0x47, f"Unexpected byte at 0x3BED72: {out[0x3BED72]:02x}"
assert stock[0x3BED72] == 0x0B, f"Unexpected stock byte at 0x3BED72: {stock[0x3BED72]:02x}"
out[0x3BED72] = 0x0B

# 3. In .text, keep movie label push at 0x12B62F and revert the 14 status/battle instructions
assert out[0x12B62F:0x12B634] == bytes.fromhex("68cedb7900"), (
    f"Unexpected movie label push: {out[0x12B62F:0x12B634].hex()}"
)
for off, expected_v112, orig_bytes, desc in TEXT_REVERTS:
    actual = bytes(out[off:off + len(expected_v112)])
    assert actual == expected_v112, f"{desc} @ 0x{off:06X}: got {actual.hex()}, expected {expected_v112.hex()}"
    out[off:off + len(orig_bytes)] = orig_bytes

out_bytes = bytes(out)

# Assertions
data_diffs = [i for i in range(0x3DF000, 0x49A000) if out_bytes[i] != stock[i]]
assert not data_diffs, f".data still differs at {len(data_diffs)} bytes"

rdata_diffs = [i for i in range(0x361000, 0x3DF000) if out_bytes[i] != stock[i]]
assert len(rdata_diffs) == 32, f"Expected 32 .rdata diffs, got {len(rdata_diffs)}"
assert all(0x39CBC0 <= i < 0x39CBE9 for i in rdata_diffs), (
    f".rdata diffs outside movie labels: {[hex(i) for i in rdata_diffs]}"
)

text_diffs = [i for i in range(0x400, 0x361000) if out_bytes[i] != v112[i]]
allowed_text_ranges = [(off, off + len(old)) for off, old, _, _ in TEXT_REVERTS]
assert len(text_diffs) == 26, f"Expected 26 .text diffs vs v112, got {len(text_diffs)}"
assert all(any(a <= i < b for a, b in allowed_text_ranges) for i in text_diffs), (
    f".text diffs outside allowed sites: {[hex(i) for i in text_diffs]}"
)

# Confirm other sections identical to v112
for name, start, end in [
    ("headers", 0, 0x400),
    (".rodata", 0x49A000, 0x49AC00),
    ("_RDATA", 0x49AC00, 0x49B400),
    (".rsrc", 0x49B400, 0x4AA200),
    (".reloc", 0x4AA200, 0x4D4A00),
]:
    assert out_bytes[start:end] == v112[start:end], f"Section {name} unexpectedly changed"

# Confirm default SCREEN_HEIGHT/WIDTH and movie strings
h_default = struct.unpack_from("<I", out_bytes, 0x400CA4)[0]
w_default = struct.unpack_from("<I", out_bytes, 0x400CA8)[0]
f_battle = struct.unpack_from("<f", out_bytes, 0x3BED70)[0]
assert (w_default, h_default) == (1280, 720), f"Bad default res: {w_default}x{h_default}"
assert f_battle == 556.0, f"Bad battle float: {f_battle}"

OUT.write_bytes(out_bytes)
print(f"Wrote {OUT} ({len(out_bytes)} bytes)")
print(f"Default resolution: {w_default}x{h_default}")
print(f"Battle float @ 0x3BED70: {f_battle}")
print(f"Movie strings @ 0x39CBC0..0x39CBE9: {out_bytes[0x39CBC0:0x39CBE9]!r}")
print(f"Movie push @ 0x12B62F: {out_bytes[0x12B62F:0x12B634].hex()}")
print(f"Diffs verified: .data=0 vs stock, .rdata={len(rdata_diffs)} vs stock, .text={len(text_diffs)} vs v112")
