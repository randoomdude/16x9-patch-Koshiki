import argparse
import hashlib
import json
import math
import struct
import subprocess
import sys
from collections import deque
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

KOSHIKI = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\work\16x9-patch\koshiki")
REFS = KOSHIKI / "refs"
RAW = KOSHIKI / "raw"
FROZEN = KOSHIKI / "frozen"
MOCKUPS = KOSHIKI / "mockups"
CZ_OUT = KOSHIKI / "charcg-koshiki"
RT_DIR = KOSHIKI / "cz-roundtrip"
CZUTIL = Path(r"C:\Users\Reiwa\Documents\Codex\2026-12-11\ok-l\work\lbee-utils\target\release\czutil.exe")

for d in (RAW, FROZEN, MOCKUPS, CZ_OUT, RT_DIR):
    d.mkdir(parents=True, exist_ok=True)


def smoothstep(edge0, edge1, x):
    t = np.clip((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def srgb_to_linear(c):
    c = np.clip(c, 0.0, 1.0)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(c):
    c = np.clip(c, 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * (c ** (1.0 / 2.4)) - 0.055)


def rgb_to_luma(rgb):
    return 0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2]


def rgb_to_lstar(rgb255):
    lin = srgb_to_linear(rgb255 / 255.0)
    y = 0.2126 * lin[..., 0] + 0.7152 * lin[..., 1] + 0.0722 * lin[..., 2]
    return np.where(y > 0.008856, 116.0 * np.cbrt(np.maximum(y, 1e-12)) - 16.0, 903.3 * y)


def source_edt(seed_mask: np.ndarray):
    """Exact 2D Euclidean distance transform with nearest seed coordinates (pure numpy/scipy-free)."""
    # Fast two-pass chamfer/exact via Felzenszwalb-Huttenlocher 1D squared EDT?
    # Use multi-source BFS? Even better: FH exact 1D EDT in numba if available, else fast BFS for <=4px.
    h, w = seed_mask.shape
    try:
        from numba import njit

        @njit
        def _edt_1d(f, v, z, out_d, out_i):
            n = f.shape[0]
            k = 0
            v[0] = 0
            z[0] = -1e20
            z[1] = 1e20
            for q in range(1, n):
                fq = f[q]
                if fq >= 1e19:
                    continue
                while True:
                    r = v[k]
                    s = ((fq + q * q) - (f[r] + r * r)) / (2.0 * q - 2.0 * r)
                    if s <= z[k]:
                        k -= 1
                        if k < 0:
                            k = 0
                            break
                    else:
                        break
                k += 1
                v[k] = q
                z[k] = s
                z[k + 1] = 1e20
            k = 0
            for q in range(n):
                while z[k + 1] < q:
                    k += 1
                r = v[k]
                out_d[q] = (q - r) * (q - r) + f[r]
                out_i[q] = r

        @njit
        def _edt_2d(mask):
            hh, ww = mask.shape
            INF = 1e20
            f = np.empty((hh, ww), dtype=np.float64)
            iy = np.empty((hh, ww), dtype=np.int32)
            ix = np.empty((hh, ww), dtype=np.int32)
            tmp_d = np.empty((hh, ww), dtype=np.float64)
            # Vertical pass
            maxdim = max(hh, ww)
            v = np.empty(maxdim, dtype=np.int32)
            z = np.empty(maxdim + 1, dtype=np.float64)
            col_in = np.empty(hh, dtype=np.float64)
            col_d = np.empty(hh, dtype=np.float64)
            col_i = np.empty(hh, dtype=np.int32)
            for x in range(ww):
                any_seed = False
                for y in range(hh):
                    if mask[y, x]:
                        col_in[y] = 0.0
                        any_seed = True
                    else:
                        col_in[y] = INF
                if any_seed:
                    _edt_1d(col_in, v, z, col_d, col_i)
                    for y in range(hh):
                        tmp_d[y, x] = col_d[y]
                        iy[y, x] = col_i[y]
                else:
                    for y in range(hh):
                        tmp_d[y, x] = INF
                        iy[y, x] = -1
            # Horizontal pass
            row_in = np.empty(ww, dtype=np.float64)
            row_d = np.empty(ww, dtype=np.float64)
            row_i = np.empty(ww, dtype=np.int32)
            final_iy = np.empty((hh, ww), dtype=np.int32)
            for y in range(hh):
                any_seed = False
                for x in range(ww):
                    val = tmp_d[y, x]
                    row_in[x] = val
                    if val < INF * 0.5:
                        any_seed = True
                if any_seed:
                    _edt_1d(row_in, v, z, row_d, row_i)
                    for x in range(ww):
                        f[y, x] = np.sqrt(row_d[x])
                        sx = row_i[x]
                        ix[y, x] = sx
                        final_iy[y, x] = iy[y, sx]
                else:
                    for x in range(ww):
                        f[y, x] = INF
                        ix[y, x] = -1
                        final_iy[y, x] = -1
            return f, final_iy, ix

        return _edt_2d(seed_mask.astype(np.bool_))
    except Exception:
        # Pure-numpy exact fallback for small radius only
        raise


def largest_connected_component_8(mask: np.ndarray) -> np.ndarray:
    h, w = mask.shape
    try:
        from numba import njit

        @njit
        def _lcc(m):
            hh, ww = m.shape
            vis = np.zeros((hh, ww), dtype=np.int32)
            qy = np.empty(hh * ww, dtype=np.int32)
            qx = np.empty(hh * ww, dtype=np.int32)
            best_label = 0
            best_count = 0
            label = 0
            for y0 in range(hh):
                for x0 in range(ww):
                    if m[y0, x0] and vis[y0, x0] == 0:
                        label += 1
                        head = 0
                        tail = 0
                        qy[tail] = y0
                        qx[tail] = x0
                        tail += 1
                        vis[y0, x0] = label
                        while head < tail:
                            y = qy[head]
                            x = qx[head]
                            head += 1
                            for dy in (-1, 0, 1):
                                ny = y + dy
                                if ny < 0 or ny >= hh:
                                    continue
                                for dx in (-1, 0, 1):
                                    nx = x + dx
                                    if nx < 0 or nx >= ww or (dy == 0 and dx == 0):
                                        continue
                                    if m[ny, nx] and vis[ny, nx] == 0:
                                        vis[ny, nx] = label
                                        qy[tail] = ny
                                        qx[tail] = nx
                                        tail += 1
                        if tail > best_count:
                            best_count = tail
                            best_label = label
            out = np.zeros((hh, ww), dtype=np.bool_)
            for y in range(hh):
                for x in range(ww):
                    if vis[y, x] == best_label:
                        out[y, x] = True
            return out, label, best_count

        return _lcc(mask.astype(np.bool_))
    except Exception:
        raise


def count_components_8(mask: np.ndarray) -> int:
    _, n_comp, _ = largest_connected_component_8(mask)
    return int(n_comp)


def matte_green_screen(img_path: Path, border_tol=32.0, bg_dist=36.0, bg_dom=80.0, u_radius=3.5, edge_ink=True):
    """Chroma-key #00FF00 matting with unmixing, nearest-FG fallback, despill, LCC, and edge-ink polish."""
    rgb = np.array(Image.open(img_path).convert("RGB"), dtype=np.float32)
    h, w, _ = rgb.shape
    border = np.concatenate([rgb[0, :, :], rgb[-1, :, :], rgb[1:-1, 0, :], rgb[1:-1, -1, :]], axis=0)
    # Use top/left/right borders (bottom has character skirt/hair!)
    tlr_border = np.concatenate([rgb[0, :, :], rgb[:, 0, :], rgb[:, -1, :]], axis=0)
    k_med = np.median(tlr_border, axis=0)
    dist_to_pure = np.linalg.norm(tlr_border - np.array([0.0, 255.0, 0.0], dtype=np.float32), axis=-1)
    p50_pure = float(np.median(dist_to_pure))
    p95_pure = float(np.percentile(dist_to_pure, 95))
    dist_to_med = np.linalg.norm(tlr_border - k_med, axis=-1)
    # Note: bottom-left/right edges of top-left-right border may contain stray hair at bottom corner, so inspect median
    print(f"[MATTE] {img_path.name} ({w}x{h}): border median RGB={k_med.round(1).tolist()} "
          f"dist_to_#00FF00 med={p50_pure:.1f} p95={p95_pure:.1f} spread_p95={np.percentile(dist_to_med,95):.1f}")
    if p50_pure > border_tol:
        raise ValueError(f"Background border median not close enough to #00FF00 (med={p50_pure:.1f} > {border_tol})")

    # Use actual detected key color if very close to pure green (handles slight compression offset like [2,253,1])
    K = k_med.astype(np.float32)
    D = np.linalg.norm(rgb - K, axis=-1)
    d = rgb[..., 1] - np.maximum(rgb[..., 0], rgb[..., 2])

    # B0 core background: close to key color AND strongly green-dominant
    B0 = (D <= bg_dist) & (d >= bg_dom)
    dist_B0, _, _ = source_edt(B0)
    # Also catch pure green pockets enclosed between hair strands (same strict threshold)
    U = (~B0) & (dist_B0 <= u_radius) & (d > -24.0)
    # Also handle slightly wider soft green halo between hair strands where green dominates strongly
    green_pocket = (~B0) & (~U) & (d >= 70.0) & (rgb[..., 1] >= 165.0)
    U = U | green_pocket
    F0 = ~(B0 | U)

    _, ny, nx = source_edt(F0)
    ny_c = np.clip(ny, 0, h - 1)
    nx_c = np.clip(nx, 0, w - 1)
    Fhat = rgb[ny_c, nx_c]

    alpha = np.ones((h, w), dtype=np.float32)
    alpha[B0] = 0.0
    F = rgb.copy()

    # Unmix unknown band U
    v = Fhat[U] - K
    c = rgb[U] - K
    vv = np.sum(v * v, axis=-1)
    vnorm = np.sqrt(np.maximum(vv, 0.0))
    a_u = np.where(vnorm < 32.0, 0.0, np.sum(c * v, axis=-1) / np.maximum(vv, 1e-6))
    a_u = np.clip(a_u, 0.0, 1.0)
    # Clean thresholds
    a_u = np.where(a_u < 0.03, 0.0, a_u)
    a_u = np.where(a_u > 0.98, 1.0, a_u)

    # Recover foreground color
    a_safe = np.maximum(a_u, 0.03)[..., None]
    F_rec = np.clip(K + c / a_safe, 0.0, 255.0)
    wst = smoothstep(0.08, 0.30, a_u)[..., None]
    F_u = np.where((a_u <= 0.0)[..., None], 0.0, wst * F_rec + (1.0 - wst) * Fhat[U])
    # If strictly high-alpha (>0.98) keep raw RGB (pre-despill)
    F_u = np.where((a_u >= 1.0)[..., None], rgb[U], F_u)

    alpha[U] = a_u
    F[U] = F_u

    # Edge-only green fringe suppression: also clear faint residual green-dominant specks
    # Despill ALL alpha > 0 pixels (valid for Koshiki palette — zero legitimate green-dominant foreground)
    fg_mask = alpha > 0.0
    F[..., 1] = np.where(fg_mask, np.minimum(F[..., 1], np.maximum(F[..., 0], F[..., 2])), F[..., 1])

    # Remove disconnected specks (keep largest 8-connected component)
    keep, n_comp, kept_px = largest_connected_component_8(fg_mask)
    removed = int(fg_mask.sum() - kept_px)
    if removed > 0:
        print(f"[MATTE] Removed {removed} speck pixels across {n_comp - 1} stray component(s)")
    alpha[~keep] = 0.0
    F[~keep] = 0.0

    # Check edge ΔL* against nearest opaque pixel; polish only if lighter fringe detected
    op_mask = alpha >= 0.98
    semi_mask = (alpha > 0.0) & (~op_mask)
    if semi_mask.any() and op_mask.any():
        lstar = rgb_to_lstar(F)
        _, oy, ox = source_edt(op_mask)
        oy_c = np.clip(oy, 0, h - 1)
        ox_c = np.clip(ox, 0, w - 1)
        dl = lstar[semi_mask] - lstar[oy_c[semi_mask], ox_c[semi_mask]]
        print(f"[MATTE] Edge ΔL* before polish: mean={dl.mean():.2f} med={np.median(dl):.2f} "
              f"frac(>+10)={(dl>10).mean():.3f} semi_frac={semi_mask.sum()/keep.sum():.4f}")
        if edge_ink and dl.mean() > -2.0:
            # Blend semi pixels gently toward darkest opaque pixel in 5x5 neighborhood
            lum_op = np.where(op_mask, rgb_to_luma(F), 999.0)
            best_lum = lum_op.copy()
            best_rgb = F.copy()
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    if dy == 0 and dx == 0:
                        continue
                    sy0, sy1 = max(0, -dy), h - max(0, dy)
                    sx0, sx1 = max(0, -dx), w - max(0, dx)
                    ty0, ty1 = max(0, dy), h - max(0, -dy)
                    tx0, tx1 = max(0, dx), w - max(0, -dx)
                    cand_l = lum_op[sy0:sy1, sx0:sx1]
                    better = cand_l < best_lum[ty0:ty1, tx0:tx1]
                    best_lum[ty0:ty1, tx0:tx1] = np.where(better, cand_l, best_lum[ty0:ty1, tx0:tx1])
                    best_rgb[ty0:ty1, tx0:tx1] = np.where(better[..., None], F[sy0:sy1, sx0:sx1], best_rgb[ty0:ty1, tx0:tx1])
            has_dark = best_lum < 900.0
            pol = semi_mask & has_dark
            w_dark = np.sqrt(1.0 - alpha[pol])[..., None] * 0.75
            F[pol] = (1.0 - w_dark) * F[pol] + w_dark * best_rgb[pol]
            F[..., 1] = np.where(keep, np.minimum(F[..., 1], np.maximum(F[..., 0], F[..., 2])), 0.0)
            lstar2 = rgb_to_lstar(F)
            dl2 = lstar2[semi_mask] - lstar2[oy_c[semi_mask], ox_c[semi_mask]]
            print(f"[MATTE] Edge ΔL* after polish:  mean={dl2.mean():.2f} med={np.median(dl2):.2f} "
                  f"frac(>+10)={(dl2>10).mean():.3f}")

    # Quantize & canonicalize
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    a_u8 = np.clip(np.rint(alpha * 255.0), 0, 255).astype(np.uint8)
    rgb_u8 = np.clip(np.rint(F), 0, 255).astype(np.uint8)
    nz = a_u8 > 0
    rgba[nz, :3] = rgb_u8[nz]
    rgba[nz, 3] = a_u8[nz]
    return rgba


def resize_premul_linear(rgba: np.ndarray, new_w: int, new_h: int) -> np.ndarray:
    """Premultiplied linear-light Lanczos resampling to prevent dark/light halos."""
    a = rgba[..., 3:4].astype(np.float32) / 255.0
    rgb_lin = srgb_to_linear(rgba[..., :3].astype(np.float32) / 255.0)
    premul = rgb_lin * a
    out_premul = np.zeros((new_h, new_w, 3), dtype=np.float32)
    for c in range(3):
        pil_c = Image.fromarray(premul[..., c], mode="F")
        out_premul[..., c] = np.array(pil_c.resize((new_w, new_h), Image.LANCZOS), dtype=np.float32)
    pil_a = Image.fromarray(a[..., 0], mode="F")
    out_a = np.clip(np.array(pil_a.resize((new_w, new_h), Image.LANCZOS), dtype=np.float32), 0.0, 1.0)
    out_lin = np.where(out_a[..., None] > 1e-4, out_premul / np.maximum(out_a[..., None], 1e-4), 0.0)
    out_srgb = linear_to_srgb(np.clip(out_lin, 0.0, 1.0))
    # Despill again post-resample just in case Lanczos ringing bumped G
    out_srgb[..., 1] = np.minimum(out_srgb[..., 1], np.maximum(out_srgb[..., 0], out_srgb[..., 2]))

    res = np.zeros((new_h, new_w, 4), dtype=np.uint8)
    au8 = np.clip(np.rint(out_a * 255.0), 0, 255).astype(np.uint8)
    ru8 = np.clip(np.rint(out_srgb * 255.0), 0, 255).astype(np.uint8)
    nz = au8 > 0
    res[nz, :3] = ru8[nz]
    res[nz, 3] = au8[nz]
    return res


def measure_stats(rgba: np.ndarray, label: str):
    a = rgba[..., 3]
    op = a >= 250
    ys, xs = np.where(a >= 128)
    rgb = rgba[..., :3].astype(np.float32)
    luma = rgb_to_luma(rgb)
    maxc = rgb.max(axis=-1)
    minc = rgb.min(axis=-1)
    sat = np.where(maxc > 0, (maxc - minc) / np.maximum(maxc, 1.0), 0.0)
    gy = np.abs(np.diff(luma, axis=0, prepend=luma[:1]))
    gx = np.abs(np.diff(luma, axis=1, prepend=luma[:, :1]))
    grad = np.hypot(gx, gy)
    gr = op & (sat < 0.15) & (luma >= 25) & (luma <= 130)
    peak = -1
    if gr.any():
        hist, _ = np.histogram(luma[gr], bins=np.arange(0, 256))
        peak = int(np.argmax(hist))
    wh = op & (sat <= 0.10) & (maxc >= 200)
    w_v = float(maxc[wh].mean() / 255.0) if wh.any() else 0.0
    w_s = float(sat[wh].mean()) if wh.any() else 0.0
    semi = (a > 0) & (a < 255)
    g_dom = int(np.sum((a > 0) & (rgba[..., 1] > np.maximum(rgba[..., 0], rgba[..., 2]))))
    stats = dict(
        label=label,
        bbox128=[int(xs.min()), int(ys.min()), int(xs.max() + 1), int(ys.max() + 1)],
        luma_mean=round(float(luma[op].mean()), 2),
        luma_std=round(float(luma[op].std()), 2),
        sat_mean=round(float(sat[op].mean()), 3),
        grad_mean=round(float(grad[op].mean()), 2),
        blazer_peak=peak,
        white_v=round(w_v, 3),
        white_s=round(w_s, 3),
        semi_frac=round(float(semi.sum() / max(1, (a > 0).sum())), 4),
        semi_med_a=int(np.median(a[semi])) if semi.any() else 0,
        green_dom_px=g_dom,
        n_comp=count_components_8(a > 0),
    )
    print(f"[STATS] {label}: {json.dumps(stats)}")
    return stats


def find_face_center_x(rgba: np.ndarray) -> float:
    """Estimate horizontal center of head/face region (top 8%..28% of visible sprite height)."""
    a = rgba[..., 3]
    ys, xs = np.where(a >= 128)
    y0, y1 = int(ys.min()), int(ys.max())
    h_vis = y1 - y0
    band = (a >= 128)
    band[:y0 + int(0.06 * h_vis), :] = False
    band[y0 + int(0.30 * h_vis):, :] = False
    # Weight skin pixels higher so flowing back hair doesn't pull face center off!
    rgb = rgba[..., :3].astype(np.float32)
    skin = band & (rgb[..., 0] > 210) & (rgb[..., 1] > 180) & (rgb[..., 2] > 145) & ((rgb[..., 0] - rgb[..., 2]) > 12)
    if skin.sum() > 200:
        _, sxs = np.where(skin)
        return float(np.median(sxs))
    _, bxs = np.where(band)
    return float(np.median(bxs))


def apply_master_lut(rgba: np.ndarray, lut_params: dict) -> np.ndarray:
    """Apply subtle frozen affine/gamma normalization to opaque & semi RGB without altering alpha."""
    gain = lut_params.get("gain", 1.0)
    bias = lut_params.get("bias", 0.0)
    gamma = lut_params.get("gamma", 1.0)
    sat_scale = lut_params.get("sat_scale", 1.0)
    if abs(gain - 1.0) < 1e-4 and abs(bias) < 1e-4 and abs(gamma - 1.0) < 1e-4 and abs(sat_scale - 1.0) < 1e-4:
        return rgba.copy()
    out = rgba.copy()
    nz = out[..., 3] > 0
    rgb = out[..., :3].astype(np.float32) / 255.0
    rgb = np.clip(rgb ** gamma, 0.0, 1.0)
    rgb = np.clip(rgb * gain + bias / 255.0, 0.0, 1.0)
    lum = rgb_to_luma(rgb)[..., None]
    rgb = np.clip(lum + (rgb - lum) * sat_scale, 0.0, 1.0)
    # Despill guard
    rgb[..., 1] = np.minimum(rgb[..., 1], np.maximum(rgb[..., 0], rgb[..., 2]))
    out[nz, :3] = np.clip(np.rint(rgb[nz] * 255.0), 0, 255).astype(np.uint8)
    out[~nz] = 0
    return out


def render_mockup(bg_name: str, sprites: list, text: str, speaker: str, out_path: Path):
    """sprites: list of (rgba_1280x820, pos_x, pos_y) using Luca anchor (640, 770)."""
    bg = Image.open(REFS / bg_name).convert("RGBA")
    for rgba, px, py in sprites:
        spr = Image.fromarray(rgba, mode="RGBA")
        # Anchor (640, 770) maps canvas (0,0) -> (px-640, py-770)
        ox, oy = px - 640, py - 770
        # Paste safely with cropping for negative offsets
        tmp = Image.new("RGBA", bg.size, (0, 0, 0, 0))
        tmp.paste(spr, (ox, oy))
        bg.alpha_composite(tmp)

    tb = Image.open(REFS / "textbox_SS_MW00_A.png").convert("RGBA")
    tmp_tb = Image.new("RGBA", bg.size, (0, 0, 0, 0))
    tmp_tb.paste(tb, (0, 532))
    bg.alpha_composite(tmp_tb)

    draw = ImageDraw.Draw(bg)
    try:
        font_name = ImageFont.truetype("C:/Windows/Fonts/segoeui.ttf", 24)
        font_text = ImageFont.truetype("C:/Windows/Fonts/segoeui.ttf", 26)
    except Exception:
        font_name = font_text = ImageFont.load_default()
    if speaker:
        draw.text((210, 551), speaker, font=font_name, fill=(0, 0, 0, 180))
        draw.text((208, 549), speaker, font=font_name, fill=(255, 255, 255, 255))
    if text:
        draw.text((210, 592), text, font=font_text, fill=(0, 0, 0, 180))
        draw.text((208, 590), text, font=font_text, fill=(255, 255, 255, 255))
    bg.convert("RGB").save(out_path)
    print(f"[MOCKUP] Saved {out_path}")


def cmd_freeze_master(args):
    src = Path(args.input)
    rgba_raw = matte_green_screen(
        src,
        border_tol=args.border_tol,
        bg_dist=args.bg_dist,
        bg_dom=args.bg_dom,
        u_radius=args.u_radius,
        edge_ink=not args.no_edge_ink,
    )
    Image.fromarray(rgba_raw, "RGBA").save(FROZEN / "10037_matted_raw.png")
    raw_h, raw_w = rgba_raw.shape[:2]
    ys, xs = np.where(rgba_raw[..., 3] >= 128)
    y_top, y_bot = int(ys.min()), int(ys.max() + 1)
    vis_h = y_bot - y_top
    print(f"[MASTER] Raw matted visible y=[{y_top}, {y_bot}) (h={vis_h}), x=[{int(xs.min())}, {int(xs.max()+1)})")

    # Compute scale so head top maps to args.head_top and bottom extends >= 820
    target_h = 820 - args.head_top
    scale = args.scale if args.scale else (target_h / float(vis_h))
    # Verify bottom fills past 820
    scaled_w = int(round(raw_w * scale))
    scaled_h = int(round(raw_h * scale))
    scaled = resize_premul_linear(rgba_raw, scaled_w, scaled_h)

    sys_ys, _ = np.where(scaled[..., 3] >= 128)
    sc_top, sc_bot = int(sys_ys.min()), int(sys_ys.max() + 1)
    face_cx = find_face_center_x(scaled)
    place_x = int(round(args.center_x - face_cx))
    place_y = int(args.head_top - sc_top)
    print(f"[MASTER] scale={scale:.5f} -> {scaled_w}x{scaled_h}, face_cx={face_cx:.1f}, paste=({place_x},{place_y}), sc_y=[{sc_top},{sc_bot})")

    canvas = np.zeros((820, 1280, 4), dtype=np.uint8)
    # Copy overlapping rectangle
    sy0 = max(0, -place_y)
    sx0 = max(0, -place_x)
    dy0 = max(0, place_y)
    dx0 = max(0, place_x)
    ch = min(scaled_h - sy0, 820 - dy0)
    cw = min(scaled_w - sx0, 1280 - dx0)
    canvas[dy0:dy0 + ch, dx0:dx0 + cw] = scaled[sy0:sy0 + ch, sx0:sx0 + cw]

    # Check skirt reaches bottom row y=819
    bot_cov = int((canvas[819, :, 3] >= 128).sum())
    print(f"[MASTER] Bottom row y=819 opaque px count: {bot_cov}")
    if bot_cov < 100:
        print("[WARN] Bottom row has few pixels — skirt might be floating or too narrow!")

    stats_before = measure_stats(canvas, "master_before_lut")
    lut_params = dict(
        gain=args.gain,
        bias=args.bias,
        gamma=args.gamma,
        sat_scale=args.sat_scale,
    )
    canvas_final = apply_master_lut(canvas, lut_params)
    # Force LCC & canonical alpha==0
    keep, n_comp, _ = largest_connected_component_8(canvas_final[..., 3] > 0)
    canvas_final[~keep] = 0
    stats_after = measure_stats(canvas_final, "master_after_lut")

    out_master = FROZEN / "10037_canvas.png"
    Image.fromarray(canvas_final, "RGBA").save(out_master)

    # Also save green-screen version of exact frozen 1280x820 canvas (and tight crop) for Step 4 expression editing
    green_bg = np.zeros((820, 1280, 3), dtype=np.float32)
    green_bg[..., 1] = 255.0
    a = canvas_final[..., 3:4].astype(np.float32) / 255.0
    comp = np.clip(np.rint(canvas_final[..., :3].astype(np.float32) * a + green_bg * (1.0 - a)), 0, 255).astype(np.uint8)
    Image.fromarray(comp, "RGB").save(FROZEN / "10037_on_green.png")
    # Save tight portrait crop centered around head for higher-res inspection / edit ref if needed
    ys2, xs2 = np.where(canvas_final[..., 3] >= 128)
    bx0 = max(0, (int(xs2.min()) - 8) & ~7)
    by0 = max(0, (int(ys2.min()) - 8) & ~7)
    bx1 = min(1280, (int(xs2.max()) + 16) & ~7)
    by1 = min(820, (int(ys2.max()) + 16) & ~7)
    # Save cropped on-green (same ratio as raw if preferred, full 1280x820 is unambiguous)
    Image.fromarray(comp[:, bx0:bx1], "RGB").save(FROZEN / "10037_crop_on_green.png")

    manifest = dict(
        source=str(src),
        source_sha256=hashlib.sha256(src.read_bytes()).hexdigest(),
        master_sha256=hashlib.sha256(out_master.read_bytes()).hexdigest(),
        matte_params=dict(border_tol=args.border_tol, bg_dist=args.bg_dist, bg_dom=args.bg_dom, u_radius=args.u_radius, edge_ink=not args.no_edge_ink),
        scale=scale,
        scaled_size=[scaled_w, scaled_h],
        place_xy=[place_x, place_y],
        head_top=args.head_top,
        center_x=args.center_x,
        lut_params=lut_params,
        bbox_8px=[bx0, by0, bx1, by1],
        stats_before=stats_before,
        stats_after=stats_after,
    )
    (FROZEN / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # Render Visual Gate #1 mockups
    render_mockup(
        "bg_83.png",
        [(canvas_final, 640, 720)],
        "As if being provoked by the wind, Koshiki-san turned around.",
        "",
        MOCKUPS / "master_rooftop_center.png",
    )
    kengo_10416 = np.array(Image.open(REFS / "kengo_10416.png").convert("RGBA"))
    render_mockup(
        "bg_188.png",
        [(kengo_10416, 336, 720), (canvas_final, 944, 720)],
        '"I... I even took away your dream from you..."',
        "Koshiki",
        MOCKUPS / "master_room_sidebyside.png",
    )
    # Also render height-comparison sheet next to Rin 11097 and Mio 10783 and Kengo 10368!
    rin = np.array(Image.open(REFS / "rin_11097.png").convert("RGBA"))
    mio = np.array(Image.open(REFS / "mio_10783.png").convert("RGBA"))
    kengo = np.array(Image.open(REFS / "kengo_10368.png").convert("RGBA"))
    sheet = Image.new("RGB", (1600, 620), (235, 238, 244))
    dr = ImageDraw.Draw(sheet)
    try:
        fnt = ImageFont.truetype("C:/Windows/Fonts/segoeui.ttf", 20)
    except Exception:
        fnt = ImageFont.load_default()
    items = [("Kengo 10368 (180cm)", kengo), ("Mio 10783 (153cm)", mio), ("Koshiki 10037", canvas_final), ("Rin 11097 (153cm)", rin)]
    for i, (lbl, arr) in enumerate(items):
        # Crop center 560x820 -> scale 0.65 -> 364x533
        cx0, cx1 = 360, 920
        crop = Image.fromarray(arr[:, cx0:cx1], "RGBA").resize((364, 533), Image.LANCZOS)
        sheet.paste(crop, (25 + i * 390, 55), crop)
        dr.text((90 + i * 390, 18), lbl, font=fnt, fill=(30, 30, 40))
    # Draw horizontal reference lines for head tops (y=80, y=100, y=120 on 820 canvas)
    for cy, col in [(80, (220, 40, 40)), (100, (40, 120, 220))]:
        sy = int(55 + cy * (533 / 820.0))
        dr.line([(0, sy), (1600, sy)], fill=col, width=1)
        dr.text((6, sy - 18), f"y={cy}", font=fnt, fill=col)
    sheet.save(MOCKUPS / "master_height_comparison.png")
    print(f"[MOCKUP] Saved {MOCKUPS / 'master_height_comparison.png'}")


def fft_phase_shift(ref_gray: np.ndarray, mov_gray: np.ndarray):
    """Estimate (dy, dx) subpixel shift aligning mov onto ref via FFT phase correlation."""
    f1 = np.fft.fft2(ref_gray)
    f2 = np.fft.fft2(mov_gray)
    cross = f1 * np.conj(f2)
    denom = np.abs(cross)
    r = cross / np.maximum(denom, 1e-8)
    cc = np.real(np.fft.ifft2(r))
    iy, ix = np.unravel_index(np.argmax(cc), cc.shape)
    h, w = ref_gray.shape
    dy = iy if iy <= h // 2 else iy - h
    dx = ix if ix <= w // 2 else ix - w
    # Parabolic subpixel refinement
    if 0 < iy < h - 1 and 0 < ix < w - 1:
        v0, vm, vp = cc[iy, ix], cc[iy - 1, ix], cc[iy + 1, ix]
        denom_y = (vm - 2 * v0 + vp)
        if abs(denom_y) > 1e-9:
            dy += 0.5 * (vm - vp) / denom_y
        vm, vp = cc[iy, ix - 1], cc[iy, ix + 1]
        denom_x = (vm - 2 * v0 + vp)
        if abs(denom_x) > 1e-9:
            dx += 0.5 * (vm - vp) / denom_x
    return float(dy), float(dx)


def warp_rgb_subpixel(rgb: np.ndarray, dy: float, dx: float) -> np.ndarray:
    """Shift image by (dy, dx) using Pillow affine bicubic."""
    # PIL AFFINE transforms output (x,y) -> input (a*x+b*y+c, d*x+e*y+f)
    out = np.zeros_like(rgb)
    for c in range(rgb.shape[2]):
        im = Image.fromarray(rgb[..., c], mode="F")
        shifted = im.transform((rgb.shape[1], rgb.shape[0]), Image.AFFINE, (1, 0, -dx, 0, 1, -dy), resample=Image.BICUBIC)
        out[..., c] = np.array(shifted, dtype=np.float32)
    return out


def ncc_score(a: np.ndarray, b: np.ndarray, mask: np.ndarray) -> float:
    va = a[mask].astype(np.float64)
    vb = b[mask].astype(np.float64)
    va -= va.mean()
    vb -= vb.mean()
    na = np.linalg.norm(va)
    nb = np.linalg.norm(vb)
    if na < 1e-6 or nb < 1e-6:
        return 0.0
    return float(np.dot(va, vb) / (na * nb))


def cmd_composite(args):
    manifest = json.loads((FROZEN / "manifest.json").read_text(encoding="utf-8"))
    master = np.array(Image.open(FROZEN / "10037_canvas.png").convert("RGBA"))
    m_alpha = master[..., 3]
    m_gray = rgb_to_luma(master[..., :3].astype(np.float32))
    m_lin = srgb_to_linear(master[..., :3].astype(np.float32) / 255.0)

    # Load feathered ROI mask PNG (grayscale 0..255, drawn manually/programmatically) OR build from box specs
    mask_path = Path(args.roi_mask)
    if not mask_path.exists():
        raise FileNotFoundError(f"ROI mask missing: {mask_path}")
    M = np.array(Image.open(mask_path).convert("L"), dtype=np.float32) / 255.0
    assert M.shape == (820, 1280), f"ROI mask shape {M.shape} != (820, 1280)"
    # Protected halo ring: opaque master pixels strictly outside ROI (M == 0)
    ring = (m_alpha >= 250) & (M == 0.0)

    # Optional override list: id=path
    expr_map = {}
    for pair in args.expr:
        sid, path_s = pair.split("=", 1)
        expr_map[int(sid)] = Path(path_s)

    scale_m = manifest["scale"]
    px_m, py_m = manifest["place_xy"]
    lut = manifest["lut_params"]

    for sid, vpath in expr_map.items():
        v_raw_img = np.array(Image.open(vpath).convert("RGB"))
        # Handle either full 1280x820 raw variant OR raw resolution needing frozen resize/paste
        if v_raw_img.shape[:2] == (820, 1280):
            # Matte directly at 1280x820 (or skip green if already matched? Always matte safely!)
            v_m = matte_green_screen(vpath, **manifest["matte_params"])
            v_can = apply_master_lut(v_m, lut)
        else:
            v_m = matte_green_screen(vpath, **manifest["matte_params"])
            vw, vh = v_m.shape[1], v_m.shape[0]
            sw, sh = int(round(vw * scale_m)), int(round(vh * scale_m))
            # If image-generator returned slightly different resolution of the same aspect, match master scaled_size
            target_sw, target_sh = manifest["scaled_size"]
            if abs(sw - target_sw) <= 60 and abs(sh - target_sh) <= 60 and (sw != target_sw or sh != target_sh):
                sw, sh = target_sw, target_sh
            v_sc = resize_premul_linear(v_m, sw, sh)
            v_can = np.zeros((820, 1280, 4), dtype=np.uint8)
            sy0, sx0 = max(0, -py_m), max(0, -px_m)
            dy0, dx0 = max(0, py_m), max(0, px_m)
            ch = min(sh - sy0, 820 - dy0)
            cw = min(sw - sx0, 1280 - dx0)
            v_can[dy0:dy0 + ch, dx0:dx0 + cw] = v_sc[sy0:sy0 + ch, sx0:sx0 + cw]
            v_can = apply_master_lut(v_can, lut)

        # FFT phase correlation + NCC verification on protected ring (head/collar crop for sharpness)
        v_gray = rgb_to_luma(v_can[..., :3].astype(np.float32))
        ncc_before = ncc_score(m_gray, v_gray, ring)
        # Estimate shift on head-and-shoulders crop (y=40..420, x=440..840) where ring is densest
        hy0, hy1, hx0, hx1 = 40, 420, 440, 840
        r_crop = np.where(ring[hy0:hy1, hx0:hx1], m_gray[hy0:hy1, hx0:hx1], 0.0)
        v_crop = np.where(ring[hy0:hy1, hx0:hx1], v_gray[hy0:hy1, hx0:hx1], 0.0)
        dy, dx = fft_phase_shift(r_crop, v_crop)
        if abs(dy) <= 12.0 and abs(dx) <= 12.0 and (abs(dy) > 0.05 or abs(dx) > 0.05):
            v_rgb_f = warp_rgb_subpixel(v_can[..., :3].astype(np.float32), dy, dx)
            v_gray_w = rgb_to_luma(v_rgb_f)
            ncc_after = ncc_score(m_gray, v_gray_w, ring)
            if ncc_after > ncc_before:
                print(f"[ALIGN] {sid}: shift (dy={dy:.2f}, dx={dx:.2f}), NCC {ncc_before:.5f} -> {ncc_after:.5f}")
                v_rgb_use = np.clip(v_rgb_f, 0.0, 255.0)
            else:
                print(f"[ALIGN] {sid}: shift rejected (dy={dy:.2f}, dx={dx:.2f}), keeping 0,0 NCC={ncc_before:.5f}")
                v_rgb_use = v_can[..., :3].astype(np.float32)
        else:
            ncc_after = ncc_before
            print(f"[ALIGN] {sid}: shift (dy={dy:.2f}, dx={dx:.2f}), NCC={ncc_before:.5f}")
            v_rgb_use = v_can[..., :3].astype(np.float32)

        # Composite in linear light using feathered ROI mask M; preserve Master alpha byte-for-byte!
        v_lin = srgb_to_linear(v_rgb_use / 255.0)
        out_lin = (1.0 - M[..., None]) * m_lin + M[..., None] * v_lin
        out_srgb = linear_to_srgb(np.clip(out_lin, 0.0, 1.0))
        out_srgb[..., 1] = np.minimum(out_srgb[..., 1], np.maximum(out_srgb[..., 0], out_srgb[..., 2]))

        out = master.copy()
        inside = M > 0.0
        nz_inside = inside & (m_alpha > 0)
        out[nz_inside, :3] = np.clip(np.rint(out_srgb[nz_inside] * 255.0), 0, 255).astype(np.uint8)
        # Hard asserts:
        assert np.array_equal(out[..., 3], m_alpha), f"{sid} alpha mismatch!"
        outside = ~inside
        assert np.array_equal(out[outside], master[outside]), f"{sid} changed pixels outside ROI!"
        assert int(np.sum((out[..., 3] > 0) & (out[..., 1] > np.maximum(out[..., 0], out[..., 2])))) == 0, f"{sid} green spill!"
        assert count_components_8(out[..., 3] > 0) == 1, f"{sid} multiple components!"

        out_path = FROZEN / f"{sid}_canvas.png"
        Image.fromarray(out, "RGBA").save(out_path)
        diff_px = int(np.sum(np.any(out != master, axis=-1)))
        mean_abs_roi = float(np.abs(out[nz_inside, :3].astype(np.float32) - master[nz_inside, :3].astype(np.float32)).mean())
        print(f"[COMP] {sid} OK -> {out_path} (changed_px={diff_px}, mean_diff_in_ROI={mean_abs_roi:.2f}, NCC={max(ncc_before, ncc_after):.5f})")


def cmd_encode(args):
    ids = [10037, 10038, 10039, 10040, 10334]
    canvases = {}
    for sid in ids:
        p = FROZEN / f"{sid}_canvas.png"
        canvases[sid] = np.array(Image.open(p).convert("RGBA"))
        assert canvases[sid].shape == (820, 1280, 4)

    # Verify identical alpha across all 5!
    ref_a = canvases[10037][..., 3]
    for sid in ids[1:]:
        assert np.array_equal(canvases[sid][..., 3], ref_a), f"{sid} alpha differs from 10037!"

    # Compute shared 8-px-aligned bbox
    ys, xs = np.where(ref_a > 0)
    x0 = max(0, (int(xs.min()) - 8) & ~7)
    y0 = max(0, (int(ys.min()) - 8) & ~7)
    x1 = min(1280, (int(xs.max()) + 16) & ~7)
    y1 = min(820, (int(ys.max()) + 16) & ~7)
    w, h = x1 - x0, y1 - y0
    print(f"[ENCODE] Shared 8px-aligned bbox: w={w} h={h} @ ({x0},{y0}) .. ({x1},{y1})")

    for sid in ids:
        crop = canvases[sid][y0:y1, x0:x1]
        assert crop.shape == (h, w, 4)
        # Canonicalize zero alpha
        crop = crop.copy()
        crop[crop[..., 3] == 0] = 0
        header = struct.pack(
            "<4sIHHHBBhhHHHHHHI",
            b"CZ0\x00", 36, w, h, 32, 3, 0,
            x0, y0, w, h, 1280, 820,
            640, 770, 0,
        )
        assert len(header) == 36
        rgba_bytes = crop.tobytes()
        assert len(rgba_bytes) == w * h * 4
        out_cz = CZ_OUT / str(sid)
        out_cz.write_bytes(header + rgba_bytes)

        rt_png = RT_DIR / f"{sid}.png"
        r = subprocess.run([str(CZUTIL), "decode", str(out_cz), str(rt_png)], capture_output=True, text=True)
        assert r.returncode == 0, f"czutil decode failed for {sid}: {r.stderr}"
        with Image.open(rt_png) as rim:
            assert rim.size == (w, h)
            assert rim.convert("RGBA").tobytes() == rgba_bytes, f"{sid} CZ0 round-trip pixel mismatch!"
        print(f"[ENCODE] {sid}: {len(header)+len(rgba_bytes)} B, round-trip byte-for-byte OK!")


def cmd_mockups(args):
    ids = [10037, 10038, 10039, 10040, 10334]
    cs = {sid: np.array(Image.open(FROZEN / f"{sid}_canvas.png").convert("RGBA")) for sid in ids}
    kengo_10416 = np.array(Image.open(REFS / "kengo_10416.png").convert("RGBA"))
    kengo_10368 = np.array(Image.open(REFS / "kengo_10368.png").convert("RGBA"))
    kengo_10428 = np.array(Image.open(REFS / "kengo_10428.png").convert("RGBA"))

    render_mockup("bg_83.png", [(cs[10037], 640, 720)], "As if being provoked by the wind, Koshiki-san turned around.", "", MOCKUPS / "rooftop_downcast_10037.png")
    render_mockup("bg_83.png", [(cs[10334], 640, 720)], "Koshiki-san loses her balance as a strong gust blows past!", "", MOCKUPS / "rooftop_shocked_10334.png")
    render_mockup("bg_188.png", [(kengo_10416, 336, 720), (cs[10038], 944, 720)], '"Wait... what about the competition...?"', "Koshiki", MOCKUPS / "room_10038_with_kengo.png")
    render_mockup("bg_188.png", [(kengo_10368, 336, 720), (cs[10039], 944, 720)], '"Yes... I promise, Kengo-san."', "Koshiki", MOCKUPS / "room_10039_with_kengo.png")
    render_mockup("bg_188.png", [(kengo_10428, 336, 720), (cs[10040], 944, 720)], '"Eh...?"', "Koshiki", MOCKUPS / "room_10040_with_kengo.png")

    # 5-expression close-up + full-frame grid
    labels = {
        10037: "10037: Downcast / Guilty",
        10038: "10038: Distressed Objection",
        10039: "10039: Solemn Tearful Promise",
        10040: "10040: Soft Surprise / Hope",
        10334: "10334: Rooftop Shock / Gasp",
    }
    tile_w, tile_h = 300, 320
    grid = Image.new("RGB", (tile_w * 5 + 40, tile_h + 60), (242, 244, 248))
    dr = ImageDraw.Draw(grid)
    try:
        fnt = ImageFont.truetype("C:/Windows/Fonts/segoeui.ttf", 17)
    except Exception:
        fnt = ImageFont.load_default()
    # Crop head area tightly around face (x=490..790, y=60..380)
    for i, sid in enumerate(ids):
        crop = Image.fromarray(cs[sid][60:380, 490:790], "RGBA")
        # Composite on light gray backdrop so edges are easy to inspect
        bg_tile = Image.new("RGBA", (tile_w, tile_h), (225, 229, 236, 255))
        bg_tile.alpha_composite(crop)
        grid.paste(bg_tile.convert("RGB"), (10 + i * (tile_w + 5), 42))
        dr.text((14 + i * (tile_w + 5), 14), labels[sid], font=fnt, fill=(25, 25, 35))
    grid.save(MOCKUPS / "expressions_grid.png")
    print(f"[MOCKUP] Saved {MOCKUPS / 'expressions_grid.png'}")


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)

    pm = sub.add_parser("master")
    pm.add_argument("--input", required=True)
    pm.add_argument("--head-top", type=int, default=82)
    pm.add_argument("--center-x", type=int, default=640)
    pm.add_argument("--scale", type=float, default=0.0)
    pm.add_argument("--border-tol", type=float, default=32.0)
    pm.add_argument("--bg-dist", type=float, default=36.0)
    pm.add_argument("--bg-dom", type=float, default=80.0)
    pm.add_argument("--u-radius", type=float, default=3.5)
    pm.add_argument("--no-edge-ink", action="store_true")
    pm.add_argument("--gain", type=float, default=1.0)
    pm.add_argument("--bias", type=float, default=0.0)
    pm.add_argument("--gamma", type=float, default=1.0)
    pm.add_argument("--sat-scale", type=float, default=1.0)
    pm.set_defaults(func=cmd_freeze_master)

    pc = sub.add_parser("composite")
    pc.add_argument("--roi-mask", required=True)
    pc.add_argument("--expr", nargs="+", required=True)
    pc.set_defaults(func=cmd_composite)

    pe = sub.add_parser("encode")
    pe.set_defaults(func=cmd_encode)

    pk = sub.add_parser("mockups")
    pk.set_defaults(func=cmd_mockups)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
