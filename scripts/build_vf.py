#!/usr/bin/env python3
"""
Build 2-axis (wght x wdth) TrueType Variable Fonts for GenSou Sans and GenSou Serif
from official Adobe Source Han Sans / Source Han Serif Variable OTF subsets.

Algorithm overview:
1. Instantiate the 2 exact CFF2 endpoint masters (wght=250 and wght=900) from the
   upstream Variable OTF, guaranteeing 100% point-count and contour-order compatibility.
2. Read the upstream `avar` weight curve to evaluate intermediate master coordinates
   analytically with zero CFF2 rounding drift.
3. Extract the Virtual Centerline (Skeleton) C_i = P_{i,250} - gamma * (P_{i,900} - P_{i,250})
   and the Stroke Thickness Offset Vector R_i(w) = P_i(w) - C_i.
4. Measure per-glyph horizontal stroke crossing density via vectorized scanlines and
   apply optical horizontal stem compensation so condensed glyphs retain open counters.
5. Handle proportional Latin/digits (with weight-specific HVAR advance widths and
   sidebearing preservation) and full-width CJK punctuation (yakumono) with asymmetric
   blank-side compression.
6. Convert cubic CFF2 masters to quadratic TrueType (`glyf`/`gvar`) simultaneously via
   Cu2QuMultiPen and build `fvar`, `HVAR`, `STAT`, and localized `name` tables.
"""

import argparse
import copy
from functools import partial
import multiprocessing as mp
from pathlib import Path
import sys
import time
import unicodedata
import numpy as np

from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables._g_l_y_f import GlyphCoordinates
from fontTools.ttLib.tables._g_v_a_r import TupleVariation
from fontTools.misc.fixedTools import floatToFixedToFloat
from fontTools.pens.recordingPen import RecordingPen
from fontTools.pens.cu2quPen import Cu2QuMultiPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.designspaceLib import (
    DesignSpaceDocument,
    AxisDescriptor,
    SourceDescriptor,
    InstanceDescriptor,
)
from fontTools.varLib import build as varLib_build, load_designspace, models
from fontTools.otlLib.builder import buildStatTable

from dataclasses import dataclass

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import (
    REGIONS,
    STYLES,
    FONT_VERSION,
    WIDTH_META,
    WEIGHT_META,
    VF_NAMED_WIDTHS,
    VF_NAMED_WEIGHTS,
    VF_MASTER_WEIGHTS,
    VF_MASTER_WIDTHS,
    CondensationParams,
    RegionConfig,
    StyleConfig,
    default_worker_count,
    ensure_source_date_epoch,
    ensure_supported_region,
    parse_region_tokens,
)

type Point2D = tuple[float, float]
type RecordingOp = tuple[str, tuple[Point2D, ...]]
type RecordingOps = list[RecordingOp]
type MasterKey = tuple[float, float]

IDX_MASTER_250 = VF_MASTER_WEIGHTS.index(250.0)
IDX_MASTER_900 = VF_MASTER_WEIGHTS.index(900.0)

OPENING_YAKUMONO = set("〈《「『【〔〖〘〚〝（［｛｟“‘")
CLOSING_YAKUMONO = set("、。，．〉》」』】〕〗〙〛〞〟）］｝｠”’")
CENTERED_YAKUMONO = set("・：；！？‧")
TABULAR_DIGITS = set("0123456789")
CELL_TILING_CODEPOINTS = frozenset({0x3030, 0xFE33, 0xFE4B, 0xFE4C, 0xFE4F, 0xFF3F, 0xFFE3})


@dataclass(frozen=True, slots=True)
class GlyphClassification:
    ch: str
    cp: int
    adv_w: int
    is_halfwidth_cjk: bool
    is_zero_adv: bool
    is_proportional: bool
    yakumono_kind: str | None
    touches_left: bool
    touches_right: bool
    is_cell_or_edge_locked: bool


def patch_unmapped_uvs_base_chars(font: TTFont) -> dict[int, str]:
    """
    Restore base codepoints that exist in `cmap` Format 14 (Variation Sequences)
    with an explicit glyph name but were accidentally omitted from the standard
    Format 4 / Format 12 Unicode `cmap` subtables in upstream Source Han releases
    (notably U+553E '唾' -> glyph03714 in SourceHanSansJP-VF.otf v2.005).
    """
    best_cmap = dict(font.getBestCmap())
    for table in font["cmap"].tables:
        if table.format == 14:
            for _, records in sorted(table.uvsDict.items()):
                for cp, gname in records:
                    if cp not in best_cmap and gname is not None:
                        best_cmap[cp] = gname
                        for subtable in font["cmap"].tables:
                            if subtable.format == 12 or (subtable.format == 4 and cp <= 0xFFFF):
                                subtable.cmap[cp] = gname
    return best_cmap


def prepare_working_font(source_path: Path) -> TTFont:
    t0 = time.time()
    font = TTFont(source_path)
    best_cmap = patch_unmapped_uvs_base_chars(font)
    for tbl in ("BASE", "GPOS", "GSUB", "GDEF", "VORG", "vhea", "vmtx", "VVAR"):
        if tbl in font:
            del font[tbl]
    font["cmap"].tables = [t for t in font["cmap"].tables if t.format in (4, 12)]
    glyph_count = len(set(best_cmap.values()) | {".notdef"})
    print(
        f"[1/3] Prepared {source_path.name}: {len(best_cmap)} chars, "
        f"{glyph_count} glyphs in {time.time() - t0:.2f}s"
    )
    return font


def extract_recording(glyph) -> RecordingOps:
    pen = RecordingPen()
    glyph.draw(pen)
    return pen.value


def flatten_ops_points(ops: RecordingOps) -> np.ndarray:
    pts = [pt for _, args in ops for pt in args]
    return np.array(pts, dtype=np.float64) if pts else np.zeros((0, 2), dtype=np.float64)


def draw_masters_to_multi_pen(
    ops_250: RecordingOps,
    master_pts_lists: list[list[Point2D]],
    multi_pen: Cu2QuMultiPen,
    closing_drift_tol: float = 0.5,
) -> None:
    idx = 0
    start_idx = 0
    num_ops = len(ops_250)
    for op_idx, (op, args) in enumerate(ops_250):
        if args:
            n = len(args)
            end_idx = idx + n
            if op == "moveTo":
                start_idx = idx
                multi_pen.moveTo([(pts[idx],) for pts in master_pts_lists])
            else:
                is_last_seg = (
                    op_idx + 1 < num_ops
                    and ops_250[op_idx + 1][0] in ("closePath", "endPath")
                )
                last_i = end_idx - 1
                need_explicit_close_line = False
                if is_last_seg:
                    # Check across 250 and 900 masters whether this segment already
                    # returns to the contour start point (within closing_drift_tol UPM
                    # to absorb CFF2 fixed-point accumulation drift) or leaves an
                    # implied closing line segment.
                    p250_s = master_pts_lists[IDX_MASTER_250][start_idx]
                    p250_e = master_pts_lists[IDX_MASTER_250][last_i]
                    p900_s = master_pts_lists[IDX_MASTER_900][start_idx]
                    p900_e = master_pts_lists[IDX_MASTER_900][last_i]
                    d250 = max(abs(p250_e[0] - p250_s[0]), abs(p250_e[1] - p250_s[1]))
                    d900 = max(abs(p900_e[0] - p900_s[0]), abs(p900_e[1] - p900_s[1]))
                    if d250 <= closing_drift_tol and d900 <= closing_drift_tol:
                        for pts in master_pts_lists:
                            pts[last_i] = pts[start_idx]
                    elif any(pts[last_i] == pts[start_idx] for pts in master_pts_lists):
                        need_explicit_close_line = True

                if op == "lineTo":
                    multi_pen.lineTo([tuple(pts[idx:end_idx]) for pts in master_pts_lists])
                elif op == "curveTo":
                    multi_pen.curveTo([tuple(pts[idx:end_idx]) for pts in master_pts_lists])
                else:
                    getattr(multi_pen, op)([tuple(pts[idx:end_idx]) for pts in master_pts_lists])

                if need_explicit_close_line:
                    multi_pen.lineTo([(pts[start_idx],) for pts in master_pts_lists])
            idx = end_idx
        else:
            if op == "closePath":
                multi_pen.closePath()
            elif op == "endPath":
                multi_pen.endPath()
            else:
                getattr(multi_pen, op)()


def fast_count_vertical_stems(
    ops: RecordingOps,
    ys_scan: np.ndarray | None = None,
) -> float:
    """
    Estimate the number of horizontally arranged vertical stems by counting
    contour control-polygon crossings along horizontal scanlines (`ys_scan`).
    Each vertical stem has two vertical contour edges, so the crossing count is
    halved (`* 0.5`) and the 75th percentile across active scanlines is returned.
    """
    if ys_scan is None:
        ys_scan = np.linspace(-40.0, 780.0, 18)[None, :]
    y1s: list[float] = []
    y2s: list[float] = []
    start_pt: Point2D | None = None
    prev_pt: Point2D | None = None
    for op, args in ops:
        if op == "moveTo":
            start_pt = args[0]
            prev_pt = start_pt
        elif op in ("lineTo", "curveTo"):
            assert prev_pt is not None
            for pt in args:
                y1s.append(prev_pt[1])
                y2s.append(pt[1])
                prev_pt = pt
        elif op in ("closePath", "endPath"):
            if prev_pt is not None and start_pt is not None and prev_pt != start_pt:
                y1s.append(prev_pt[1])
                y2s.append(start_pt[1])
            start_pt = None
            prev_pt = None
    if not y1s:
        return 1.0
    y1 = np.array(y1s, dtype=np.float64)[:, None]
    y2 = np.array(y2s, dtype=np.float64)[:, None]
    crossings = np.sum((y1 <= ys_scan) ^ (y2 <= ys_scan), axis=0) * 0.5
    valid = crossings[crossings >= 1.0]
    return float(np.percentile(valid, 75)) if len(valid) else 1.0


def eval_avar_wght(
    wght_segments: dict[float, float],
    wght: float,
    w_min: float = 250.0,
    w_max: float = 900.0,
) -> float:
    """Evaluate the normalized [0, 1] CFF2 interpolation coordinate for a given `wght`."""
    u = float(np.clip((wght - w_min) / (w_max - w_min), 0.0, 1.0))
    if not wght_segments:
        return u
    segs = sorted((k, v) for k, v in wght_segments.items() if k >= 0.0)
    if not segs:
        return u
    xs = [k for k, _ in segs]
    ys = [v for _, v in segs]
    return float(np.interp(u, xs, ys))


def classify_yakumono(
    ch: str,
    lsb: float,
    rsb: float,
    params: CondensationParams = CondensationParams(),
) -> str | None:
    """
    Classify full-width CJK punctuation into 'opening', 'closing', or 'centered'.
    Uses explicit character sets first, with a geometry-based fallback on Unicode
    punctuation (`P*`) so regional variants (JP, SC, TC, HK, KR) work out of the box.
    """
    if not ch:
        return None
    cp = ord(ch)
    if (0xFE10 <= cp <= 0xFE1F) or (0xFE30 <= cp <= 0xFE6B):
        return None
    if ch in OPENING_YAKUMONO:
        return "opening"
    if ch in CLOSING_YAKUMONO:
        return "closing"
    if ch in CENTERED_YAKUMONO:
        return "centered"
    cat = unicodedata.category(ch)
    if (
        cat.startswith("P")
        and (lsb + rsb > params.yakumono_min_sb_sum)
        and (lsb > params.yakumono_min_single_sb or rsb > params.yakumono_min_single_sb)
    ):
        if lsb - rsb > params.yakumono_asymmetry_min:
            return "opening"
        if rsb - lsb > params.yakumono_asymmetry_min:
            return "closing"
    return None


def classify_glyph(
    ch_glyph: str,
    adv_250: int,
    adv_400: int,
    adv_900: int,
    lsb_400: float,
    rsb_400: float,
    params: CondensationParams,
) -> GlyphClassification:
    """Classify a glyph's width and condensation category from its codepoint and metrics."""
    cp = ord(ch_glyph) if ch_glyph else 0
    is_halfwidth_cjk = (
        cp == 0x2002
        or (0xFF61 <= cp <= 0xFF9F)
        or (0xFFE8 <= cp <= 0xFFEE)
    )
    is_zero_adv = adv_400 == 0
    is_proportional = (
        (adv_250 != adv_900 or adv_400 < 900)
        and not is_halfwidth_cjk
        and not is_zero_adv
    )
    yakumono_kind = (
        None
        if (is_proportional or is_halfwidth_cjk or is_zero_adv)
        else classify_yakumono(ch_glyph, lsb_400, rsb_400, params)
    )
    touches_left = False
    touches_right = False
    is_cell_or_edge_locked = False
    if not is_proportional and not is_zero_adv and yakumono_kind is None:
        is_fullwidth = adv_400 >= params.fullwidth_adv_threshold
        touches_left = is_fullwidth and abs(lsb_400) <= params.edge_touch_tol
        touches_right = is_fullwidth and abs(rsb_400) <= params.edge_touch_tol
        is_kumimoji = 0x3300 <= cp <= 0x33FF
        is_cell_tiling = (
            (0x23BE <= cp <= 0x23CC)
            or (0x2500 <= cp <= 0x259F)
            or (0x25E2 <= cp <= 0x25E5)
            or cp in CELL_TILING_CODEPOINTS
        )
        is_cell_or_edge_locked = (
            is_cell_tiling or is_kumimoji or touches_left or touches_right
        )
    return GlyphClassification(
        ch=ch_glyph,
        cp=cp,
        adv_w=adv_400,
        is_halfwidth_cjk=is_halfwidth_cjk,
        is_zero_adv=is_zero_adv,
        is_proportional=is_proportional,
        yakumono_kind=yakumono_kind,
        touches_left=touches_left,
        touches_right=touches_right,
        is_cell_or_edge_locked=is_cell_or_edge_locked,
    )


def extract_curve_quads(
    ops: RecordingOps,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
    """Return `(c0, c1, c2, c3)` point index arrays for all cubic `curveTo` segments."""
    idx = 0
    prev_idx = 0
    c0: list[int] = []
    c1: list[int] = []
    c2: list[int] = []
    c3: list[int] = []
    for op, args in ops:
        if args:
            n = len(args)
            if op == "curveTo":
                c0.append(prev_idx)
                c1.append(idx)
                c2.append(idx + 1)
                c3.append(idx + 2)
            prev_idx = idx + n - 1
            idx += n
    if not c0:
        return None
    return (
        np.array(c0, dtype=np.intp),
        np.array(c1, dtype=np.intp),
        np.array(c2, dtype=np.intp),
        np.array(c3, dtype=np.intp),
    )


def cubic_x_bounds_and_skel(
    dx_skel: np.ndarray,
    dx_r: np.ndarray,
    x_center_new: float,
    s_w: float,
    oncurve_indices: list[int],
    curve_quads: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None,
) -> tuple[float, float, float, float]:
    """
    Compute the exact horizontal bounding box `(xmin, xmax)` and corresponding
    skeleton derivatives `(sk_min, sk_max)` for `cx = x_center_new + s_w * dx_skel + dx_r`
    by evaluating on-curve endpoints and analytical roots of `dX(t)/dt = 0` on `t in (0, 1)`.
    """
    cx = x_center_new + s_w * dx_skel + dx_r
    cx_on = cx[oncurve_indices]
    sk_on = dx_skel[oncurve_indices]
    i_min_on = int(np.argmin(cx_on))
    i_max_on = int(np.argmax(cx_on))
    xmin = float(cx_on[i_min_on])
    sk_min = float(sk_on[i_min_on])
    xmax = float(cx_on[i_max_on])
    sk_max = float(sk_on[i_max_on])
    if curve_quads is None:
        return xmin, xmax, sk_min, sk_max

    c0, c1, c2, c3 = curve_quads
    x0, x1, x2, x3 = cx[c0], cx[c1], cx[c2], cx[c3]
    a = -x0 + 3.0 * x1 - 3.0 * x2 + x3
    b = x0 - 2.0 * x1 + x2
    c = x1 - x0
    disc = np.maximum(0.0, b * b - a * c)
    sqrt_d = np.sqrt(disc)
    linear = np.abs(a) <= 1e-9
    safe_a = np.where(linear, 1.0, a)
    safe_b = np.where(np.abs(b) <= 1e-9, 1.0, b)
    t_lin = np.where(np.abs(b) > 1e-9, -0.5 * c / safe_b, -1.0)
    t1 = np.where(linear, t_lin, (-b + sqrt_d) / safe_a)
    t2 = np.where(linear, -1.0, (-b - sqrt_d) / safe_a)

    for t in (t1, t2):
        valid = (t > 0.0) & (t < 1.0)
        if not np.any(valid):
            continue
        tv = t[valid]
        uv = 1.0 - tv
        w0 = uv**3
        w1 = 3.0 * (uv**2) * tv
        w2 = 3.0 * uv * (tv**2)
        w3 = tv**3
        bx = w0 * x0[valid] + w1 * x1[valid] + w2 * x2[valid] + w3 * x3[valid]
        bsk = (
            w0 * dx_skel[c0[valid]]
            + w1 * dx_skel[c1[valid]]
            + w2 * dx_skel[c2[valid]]
            + w3 * dx_skel[c3[valid]]
        )
        jmin = int(np.argmin(bx))
        if float(bx[jmin]) < xmin:
            xmin = float(bx[jmin])
            sk_min = float(bsk[jmin])
        jmax = int(np.argmax(bx))
        if float(bx[jmax]) > xmax:
            xmax = float(bx[jmax])
            sk_max = float(bsk[jmax])
    return xmin, xmax, sk_min, sk_max


def _transform_zero_adv_weight(
    pts_w: np.ndarray,
    skel_pts: np.ndarray,
    r_vec: np.ndarray,
    w_norm: float,
    xmax_400: float,
    style: StyleConfig,
) -> tuple[np.ndarray, int]:
    params = style.condensation
    alpha_prop = style.alpha_prop_base - params.prop_weight_decay * w_norm
    s_zero = (
        params.target_wdth_ratio
        if xmax_400 <= 0.0
        else params.combining_mark_pos_scale
    )
    cond_pts = np.empty_like(pts_w)
    cond_pts[:, 0] = np.round(s_zero * skel_pts[:, 0] + alpha_prop * r_vec[:, 0], 2)
    cond_pts[:, 1] = np.round(skel_pts[:, 1] + r_vec[:, 1], 2)
    return cond_pts, 0


def _transform_proportional_weight(
    pts_w: np.ndarray,
    aw: int,
    skel_pts: np.ndarray,
    r_vec: np.ndarray,
    w_norm: float,
    oncurve_indices: list[int],
    cls: GlyphClassification,
    style: StyleConfig,
) -> tuple[np.ndarray, int]:
    params = style.condensation
    xmin_w = float(np.min(pts_w[oncurve_indices, 0]))
    xmax_w = float(np.max(pts_w[oncurve_indices, 0]))
    lsb_w = xmin_w
    rsb_w = aw - xmax_w
    ink_c = 0.5 * (xmin_w + xmax_w)
    alpha_prop = style.alpha_prop_base - params.prop_weight_decay * w_norm
    cond_x = (
        ink_c
        + params.skel_scale_proportional * (skel_pts[:, 0] - ink_c)
        + alpha_prop * r_vec[:, 0]
    )
    c_xmin = float(np.min(cond_x[oncurve_indices]))
    c_xmax = float(np.max(cond_x[oncurve_indices]))
    c_width = c_xmax - c_xmin
    if cls.ch in TABULAR_DIGITS:
        new_adv_w = int(round(aw * params.tabular_digit_adv_ratio))
        target_xmin = 0.5 * (new_adv_w - c_width)
    else:
        scaled_lsb = int(round(params.prop_sb_scale * lsb_w))
        scaled_rsb = int(round(params.prop_sb_scale * rsb_w))
        new_lsb = (
            max(params.prop_min_sb, scaled_lsb)
            if lsb_w > params.prop_min_sb_threshold
            else scaled_lsb
        )
        new_rsb = (
            max(params.prop_min_sb, scaled_rsb)
            if rsb_w > params.prop_min_sb_threshold
            else scaled_rsb
        )
        target_xmin = float(new_lsb)
        new_adv_w = new_lsb + int(round(c_width)) + new_rsb
    cond_pts = np.empty_like(pts_w)
    cond_pts[:, 0] = np.round(cond_x + (target_xmin - c_xmin), 2)
    cond_pts[:, 1] = np.round(skel_pts[:, 1] + r_vec[:, 1], 2)
    return cond_pts, new_adv_w


def _transform_yakumono_weight(
    pts_w: np.ndarray,
    aw: int,
    skel_pts: np.ndarray,
    r_vec: np.ndarray,
    oncurve_indices: list[int],
    cls: GlyphClassification,
    params: CondensationParams,
) -> tuple[np.ndarray, int]:
    xmin_w = float(np.min(pts_w[oncurve_indices, 0]))
    xmax_w = float(np.max(pts_w[oncurve_indices, 0]))
    lsb_w = xmin_w
    rsb_w = aw - xmax_w
    ink_c = 0.5 * (xmin_w + xmax_w)
    cond_x = (
        ink_c
        + params.skel_scale_yakumono * (skel_pts[:, 0] - ink_c)
        + params.stroke_scale_yakumono * r_vec[:, 0]
    )
    c_xmin = float(np.min(cond_x[oncurve_indices]))
    c_xmax = float(np.max(cond_x[oncurve_indices]))
    c_width = c_xmax - c_xmin
    if cls.yakumono_kind == "opening":
        new_lsb = int(round(params.yakumono_open_lsb_scale * lsb_w))
        new_rsb = int(round(params.yakumono_open_rsb_scale * rsb_w))
    elif cls.yakumono_kind == "closing":
        new_lsb = int(round(params.yakumono_close_lsb_scale * lsb_w))
        new_rsb = int(round(params.yakumono_close_rsb_scale * rsb_w))
    else:
        new_lsb = int(round(params.yakumono_center_sb_scale * lsb_w))
        new_rsb = int(round(params.yakumono_center_sb_scale * rsb_w))
    new_adv_w = new_lsb + int(round(c_width)) + new_rsb
    cond_pts = np.empty_like(pts_w)
    cond_pts[:, 0] = np.round(cond_x + (new_lsb - c_xmin), 2)
    cond_pts[:, 1] = np.round(skel_pts[:, 1] + r_vec[:, 1], 2)
    return cond_pts, new_adv_w


def _transform_cjk_weight(
    pts_w: np.ndarray,
    aw: int,
    new_adv: int,
    skel_pts: np.ndarray,
    skel_cond: np.ndarray,
    r_vec: np.ndarray,
    w_norm: float,
    density: float,
    oncurve_indices: list[int],
    curve_quads: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None,
    cls: GlyphClassification,
    params: CondensationParams,
) -> tuple[np.ndarray, int]:
    alpha_x = (
        params.cjk_alpha_base - params.cjk_alpha_density_slope * density
    ) - (
        params.cjk_alpha_weight_base
        + params.cjk_alpha_weight_density_slope * density
    ) * (w_norm**params.cjk_alpha_weight_exp)
    new_adv_w = new_adv
    dx_r = alpha_x * r_vec[:, 0]
    if not cls.is_cell_or_edge_locked and cls.adv_w >= params.fullwidth_adv_threshold:
        x_center_orig = cls.adv_w * 0.5
        x_center_new = new_adv_w * 0.5
        dx_skel = skel_pts[:, 0] - x_center_orig
        s_w = params.skel_scale_fullwidth
        target_span = float(new_adv_w) - params.cjk_min_sb_sum
        for _ in range(3):
            c_xmin, c_xmax, sk_min, sk_max = cubic_x_bounds_and_skel(
                dx_skel,
                dx_r,
                x_center_new,
                s_w,
                oncurve_indices,
                curve_quads,
            )
            cur_span = c_xmax - c_xmin
            if cur_span <= target_span:
                break
            skel_diff = sk_max - sk_min
            if skel_diff <= 1e-3:
                break
            s_w = max(0.50, s_w - (cur_span - target_span) / skel_diff)
        c_xmin, c_xmax, _, _ = cubic_x_bounds_and_skel(
            dx_skel,
            dx_r,
            x_center_new,
            s_w,
            oncurve_indices,
            curve_quads,
        )
        cond_x = x_center_new + s_w * dx_skel + dx_r
        min_single = params.cjk_min_sb_sum * 0.5
        if c_xmin < min_single and (new_adv_w - c_xmax) < min_single:
            cond_x = cond_x + (x_center_new - 0.5 * (c_xmin + c_xmax))
        elif c_xmin < min_single:
            cond_x = cond_x + (min_single - c_xmin)
        elif (new_adv_w - c_xmax) < min_single:
            cond_x = cond_x + ((new_adv_w - min_single) - c_xmax)
    else:
        cond_x = skel_cond[:, 0] + dx_r

    if cls.touches_left or cls.touches_right:
        lsb_w = float(np.min(pts_w[oncurve_indices, 0]))
        rsb_w = float(aw - np.max(pts_w[oncurve_indices, 0]))
        c_xmin = float(np.min(cond_x[oncurve_indices]))
        c_xmax = float(np.max(cond_x[oncurve_indices]))
        r_target = params.target_wdth_ratio
        if cls.touches_left and cls.touches_right:
            target_xmin = r_target * lsb_w
            target_xmax = new_adv_w - r_target * rsb_w
            if c_xmax > c_xmin:
                cond_x = target_xmin + (cond_x - c_xmin) * (
                    (target_xmax - target_xmin) / (c_xmax - c_xmin)
                )
            else:
                cond_x = cond_x + (target_xmin - c_xmin)
        elif cls.touches_left:
            target_xmin = r_target * lsb_w
            cond_x = cond_x + (target_xmin - c_xmin)
        else:
            target_xmax = new_adv_w - r_target * rsb_w
            cond_x = cond_x + (target_xmax - c_xmax)

    cond_pts = np.empty_like(pts_w)
    cond_pts[:, 0] = np.round(cond_x, 2)
    cond_pts[:, 1] = np.round(skel_cond[:, 1] + r_vec[:, 1], 2)
    return cond_pts, new_adv_w


def transform_condensed_glyph(
    ops_250: RecordingOps,
    pts_by_w: dict[float, np.ndarray],
    adv_by_w: dict[float, int],
    avar_t: dict[float, float],
    weights: list[float],
    oncurve_indices: list[int],
    cls: GlyphClassification,
    style: StyleConfig,
    ys_scan: np.ndarray,
) -> tuple[list[list[Point2D]], list[list[Point2D]], dict[float, int]]:
    """
    Pure NumPy coordinate transformation for a single glyph across weights.
    Returns `(pts_100_lists, pts_70_lists, adv_70_by_w)`.
    """
    params = style.condensation
    pts_250 = pts_by_w[250.0]
    pts_400 = pts_by_w[400.0]
    pts_900 = pts_by_w[900.0]
    delta_250_900 = pts_900 - pts_250
    skel_pts = pts_250 - style.gamma_skel * delta_250_900
    xmax_400 = float(np.max(pts_400[oncurve_indices, 0]))

    new_adv = int(round(cls.adv_w * params.target_wdth_ratio))
    curve_quads: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = None
    if not cls.is_proportional and not cls.is_zero_adv and cls.yakumono_kind is None:
        v_stems = fast_count_vertical_stems(ops_250, ys_scan)
        density = float(
            np.clip(
                (v_stems - params.v_stem_density_min) / params.v_stem_density_span,
                0.0,
                1.0,
            )
        )
        if cls.is_cell_or_edge_locked:
            s_skel = params.skel_scale_edge_or_tiling
        else:
            s_skel = (
                params.skel_scale_fullwidth
                if cls.adv_w >= params.fullwidth_adv_threshold
                else params.skel_scale_narrow
            )
            if cls.adv_w >= params.fullwidth_adv_threshold:
                curve_quads = extract_curve_quads(ops_250)
        x_center_orig = cls.adv_w * 0.5
        x_center_new = new_adv * 0.5
        skel_cond = np.copy(skel_pts)
        skel_cond[:, 0] = x_center_new + s_skel * (skel_pts[:, 0] - x_center_orig)
    else:
        density = 0.0
        skel_cond = skel_pts

    pts_100_lists: list[list[Point2D]] = []
    pts_70_lists: list[list[Point2D]] = []
    adv_70_by_w: dict[float, int] = {}

    for w in weights:
        pts_w = pts_by_w[w]
        aw = adv_by_w[w]
        pts_100_lists.append(np.round(pts_w, 2).tolist())

        r_vec = pts_w - skel_pts
        w_norm = avar_t[w]

        if cls.is_zero_adv:
            cond_pts, new_adv_w = _transform_zero_adv_weight(
                pts_w, skel_pts, r_vec, w_norm, xmax_400, style
            )
        elif cls.is_proportional:
            cond_pts, new_adv_w = _transform_proportional_weight(
                pts_w, aw, skel_pts, r_vec, w_norm, oncurve_indices, cls, style
            )
        elif cls.yakumono_kind is not None:
            cond_pts, new_adv_w = _transform_yakumono_weight(
                pts_w, aw, skel_pts, r_vec, oncurve_indices, cls, params
            )
        else:
            cond_pts, new_adv_w = _transform_cjk_weight(
                pts_w,
                aw,
                new_adv,
                skel_pts,
                skel_cond,
                r_vec,
                w_norm,
                density,
                oncurve_indices,
                curve_quads,
                cls,
                params,
            )

        pts_70_lists.append(cond_pts.tolist())
        adv_70_by_w[w] = new_adv_w

    return pts_100_lists, pts_70_lists, adv_70_by_w


def validate_upstream_vf_structure(font: TTFont) -> None:
    """
    Assert that the upstream Source Han Variable OTF satisfies the structural
    assumptions required for 2-master linear centerline extraction and 400-centered
    avar remapping:
    - `fvar` has `wght` with (minValue, defaultValue, maxValue) == (250.0, 250.0, 900.0)
    - `CFF2` VarStore has a single linear region [(0.0, 1.0, 1.0)]
    """
    if "fvar" not in font:
        raise ValueError("Upstream font is missing 'fvar' table.")
    wght_axes = [a for a in font["fvar"].axes if a.axisTag == "wght"]
    if len(wght_axes) != 1:
        raise ValueError(f"Expected 1 'wght' axis in upstream fvar, found {len(wght_axes)}.")
    ax = wght_axes[0]
    if (ax.minValue, ax.defaultValue, ax.maxValue) != (250.0, 250.0, 900.0):
        raise ValueError(
            f"Unexpected upstream wght axis bounds: "
            f"({ax.minValue}, {ax.defaultValue}, {ax.maxValue}) != (250.0, 250.0, 900.0)"
        )
    if "CFF2" not in font:
        raise ValueError("Upstream font is missing 'CFF2' table.")
    vs = font["CFF2"].cff.topDictIndex[0].VarStore.otVarStore
    regions = [
        [(r.StartCoord, r.PeakCoord, r.EndCoord) for r in reg.VarRegionAxis]
        for reg in vs.VarRegionList.Region
    ]
    if regions != [[(0.0, 1.0, 1.0)]]:
        raise ValueError(
            f"Expected single linear CFF2 VarStore region [[(0.0, 1.0, 1.0)]], found {regions}."
        )


def configure_avar_table(vf: TTFont, wght_segments: dict[float, float]) -> None:
    """
    Remap the upstream Source Han `avar` weight curve (defined over [250 -> 0.0, 900 -> 1.0])
    into GenSou Font's 400-centered designspace ([250 -> -1.0, 400 -> 0.0, 900 -> +1.0])
    so intermediate weights (300, 350, 500, 600, 700) match upstream stem weights identically.
    """
    if not wght_segments:
        raise ValueError("Upstream 'avar' table is missing 'wght' segments.")
    t400 = eval_avar_wght(wght_segments, 400.0)
    if not (0.0 < t400 < 1.0):
        raise ValueError(f"Invalid t400={t400} evaluated from upstream avar segments.")

    wght_segs: dict[float, float] = {-1.0: -1.0, 0.0: 0.0, 1.0: 1.0}
    for u_src, t_adobe in sorted(wght_segments.items()):
        if u_src < 0.0:
            continue
        w = round(250.0 + u_src * 650.0)
        if abs(w - 400.0) < 1e-4:
            u_in = 0.0
            u_out = 0.0
        elif w < 400.0:
            u_in = (w - 400.0) / (400.0 - 250.0)
            u_out = (t_adobe / t400) - 1.0
        else:
            u_in = (w - 400.0) / (900.0 - 400.0)
            u_out = (t_adobe - t400) / (1.0 - t400)
        u_in_f = floatToFixedToFloat(float(np.clip(u_in, -1.0, 1.0)), 14)
        u_out_f = floatToFixedToFloat(float(np.clip(u_out, -1.0, 1.0)), 14)
        wght_segs[u_in_f] = u_out_f

    avar_tbl = newTable("avar")
    avar_tbl.segments = {
        "wght": wght_segs,
        "wdth": {-1.0: -1.0, 0.0: 0.0, 1.0: 1.0},
    }
    vf["avar"] = avar_tbl


def configure_stat_and_names(
    vf: TTFont,
    region: RegionConfig,
    style: StyleConfig,
) -> None:
    family_en, family_ps, family_local = style.family_names(region)

    wght_stat_values = []
    for w in VF_NAMED_WEIGHTS:
        w_en, _, _, _ = WEIGHT_META[w]
        entry: dict[str, object] = {"value": w, "name": w_en}
        if w == 400:
            entry["flags"] = 0x2
            entry["linkedValue"] = 700
        wght_stat_values.append(entry)

    wdth_stat_values = []
    for d in VF_NAMED_WIDTHS:
        d_en, _, _ = WIDTH_META[d]
        entry = {"value": d, "name": d_en}
        if d == 100:
            entry["flags"] = 0x2
        wdth_stat_values.append(entry)

    stat_axes = [
        dict(tag="wght", name="Weight", ordering=0, values=wght_stat_values),
        dict(tag="wdth", name="Width", ordering=1, values=wdth_stat_values),
    ]
    buildStatTable(vf, stat_axes, macNames=False)

    if "head" in vf:
        vf["head"].fontRevision = float(FONT_VERSION)

    if "OS/2" in vf:
        os2 = vf["OS/2"]
        os2.achVendID = "GNSO"
        os2.usWeightClass = 400
        os2.usWidthClass = 5
        os2.fsSelection = (os2.fsSelection & ~((1 << 5) | (1 << 6))) | (1 << 6)
        os2.panose.bWeight = 5
        os2.recalcAvgCharWidth(vf)

    name_tbl = vf["name"]

    en_lang = 0x0409
    local_lang = region.lang_id
    ps_vf_name = f"{family_ps}-VF"

    name_tbl.setName(style.copyright_notice(region), 0, 3, 1, en_lang)
    for nid in (1, 4, 16):
        name_tbl.setName(family_en, nid, 3, 1, en_lang)
        name_tbl.setName(family_local, nid, 3, 1, local_lang)
    for nid in (2, 17):
        name_tbl.setName("Regular", nid, 3, 1, en_lang)
        name_tbl.setName("Regular", nid, 3, 1, local_lang)
    name_tbl.setName(f"{FONT_VERSION};{ps_vf_name}", 3, 3, 1, en_lang)
    name_tbl.setName(style.version_string(region), 5, 3, 1, en_lang)
    name_tbl.setName(ps_vf_name, 6, 3, 1, en_lang)
    name_tbl.setName(
        "This Font Software is licensed under the SIL Open Font License, Version 1.1.",
        13,
        3,
        1,
        en_lang,
    )
    name_tbl.setName("https://openfontlicense.org", 14, 3, 1, en_lang)
    name_tbl.setName(family_ps, 25, 3, 1, en_lang)


def assemble_master_ttfonts(
    template_f: TTFont,
    glyph_order: list[str],
    master_keys: list[MasterKey],
    tt_glyphs_per_master: dict[MasterKey, dict],
    hmtx_per_master: dict[MasterKey, dict[str, tuple[int, int]]],
) -> dict[MasterKey, TTFont]:
    """Assemble the 6 TrueType master TTFont objects from synthesized glyf and hmtx dictionaries."""
    for tbl in ("CFF2", "fvar", "avar", "HVAR", "STAT"):
        if tbl in template_f:
            del template_f[tbl]
    template_f.setGlyphOrder(glyph_order)
    template_f["hmtx"] = newTable("hmtx")
    template_f["name"].names = []
    template_f["name"].setName("Regular", 2, 3, 1, 0x0409)
    template_f.sfntVersion = "\x00\x01\x00\x00"

    maxp = newTable("maxp")
    maxp.tableVersion = 0x00010000
    maxp.numGlyphs = len(glyph_order)
    maxp.maxZones = 1
    maxp.maxTwilightPoints = 0
    maxp.maxStorage = 0
    maxp.maxFunctionDefs = 0
    maxp.maxInstructionDefs = 0
    maxp.maxStackElements = 0
    maxp.maxSizeOfInstructions = 0
    maxp.maxComponentElements = 0
    maxp.maxComponentDepth = 0
    template_f["maxp"] = maxp

    template_f["post"].formatType = 3.0

    master_ttfonts: dict[MasterKey, TTFont] = {}
    for k in master_keys:
        is_base_master = k == (400.0, 100.0)
        base_f = copy.deepcopy(template_f)

        glyf_tbl = newTable("glyf")
        glyf_tbl.glyphs = tt_glyphs_per_master[k]
        glyf_tbl.glyphOrder = glyph_order
        base_f["glyf"] = glyf_tbl
        base_f["loca"] = newTable("loca")

        hmetrics = hmtx_per_master[k]
        if is_base_master:
            for gname, g in glyf_tbl.glyphs.items():
                g.recalcBounds(glyf_tbl)
                if g.numberOfContours > 0:
                    hmetrics[gname] = (hmetrics[gname][0], g.xMin)
            gasp = newTable("gasp")
            gasp.version = 1
            gasp.gaspRange = {0xFFFF: 0x000F}
            base_f["gasp"] = gasp
        base_f["hmtx"].metrics = hmetrics

        if "OS/2" in base_f:
            _, d = k
            scale_d = d / 100.0
            base_f["OS/2"].ySubscriptXSize = int(round(base_f["OS/2"].ySubscriptXSize * scale_d))
            base_f["OS/2"].ySuperscriptXSize = int(round(base_f["OS/2"].ySuperscriptXSize * scale_d))

        master_ttfonts[k] = base_f
    return master_ttfonts


def build_designspace(
    master_keys: list[MasterKey],
    master_ttfonts: dict[MasterKey, TTFont],
    region: RegionConfig,
    style: StyleConfig,
) -> DesignSpaceDocument:
    """Create the 2-axis (wght x wdth) DesignSpaceDocument with sources and named instances."""
    ds = DesignSpaceDocument()

    ax_wght = AxisDescriptor()
    ax_wght.tag = "wght"
    ax_wght.name = "Weight"
    ax_wght.minimum = min(VF_MASTER_WEIGHTS)
    ax_wght.default = 400.0
    ax_wght.maximum = max(VF_MASTER_WEIGHTS)
    ds.addAxis(ax_wght)

    ax_wdth = AxisDescriptor()
    ax_wdth.tag = "wdth"
    ax_wdth.name = "Width"
    ax_wdth.minimum = min(VF_MASTER_WIDTHS)
    ax_wdth.default = 100.0
    ax_wdth.maximum = max(VF_MASTER_WIDTHS)
    ds.addAxis(ax_wdth)

    for k in master_keys:
        w, d = k
        src = SourceDescriptor()
        src.font = master_ttfonts[k]
        src.location = {"Weight": w, "Width": d}
        if w == 400.0 and d == 100.0:
            src.copyLib = True
            src.copyInfo = True
            src.copyGroups = True
            src.copyFeatures = True
        ds.addSource(src)

    family_en, family_ps, _ = style.family_names(region)
    for d_int in reversed(VF_NAMED_WIDTHS):
        d_en, d_ps_short, _ = WIDTH_META[d_int]
        d_label = "" if d_int == 100 else f"{d_en} "
        d_ps = "" if d_int == 100 else d_ps_short
        for w_int in VF_NAMED_WEIGHTS:
            w_en, w_ps, _, _ = WEIGHT_META[w_int]
            inst = InstanceDescriptor()
            inst.familyName = family_en
            inst.styleName = f"{d_label}{w_en}".strip()
            inst.postScriptFontName = f"{family_ps}{d_ps}-{w_ps}"
            inst.location = {"Weight": float(w_int), "Width": float(d_int)}
            ds.addInstance(inst)

    return ds


_VF_WORKER_STATE: dict[str, object] = {}


def _init_vf_worker(
    source_path: Path,
    style: StyleConfig,
    normalized_master_locs: list[dict[str, float]],
    axis_tags: list[str],
) -> None:
    font = TTFont(source_path)
    params = style.condensation
    gset250 = font.getGlyphSet(location={"wght": 250.0}, normalized=False)
    gset900 = font.getGlyphSet(location={"wght": 900.0}, normalized=False)
    wght_avar_segments: dict[float, float] = (
        dict(font["avar"].segments.get("wght", {})) if "avar" in font else {}
    )
    weights = list(VF_MASTER_WEIGHTS)
    avar_t = {w: eval_avar_wght(wght_avar_segments, w) for w in weights}
    widths = list(VF_MASTER_WIDTHS)
    master_keys: list[MasterKey] = [(w, d) for d in widths for w in weights]
    ys_scan = np.linspace(params.scan_y_min, params.scan_y_max, params.scan_y_count)[None, :]
    tt_pens = [TTGlyphPen(None, outputImpliedClosingLine=False) for _ in master_keys]
    multi_pen = Cu2QuMultiPen(
        tt_pens,
        max_err=params.cu2qu_max_err,
        reverse_direction=True,
    )
    worker_glyf = newTable("glyf")
    worker_glyf.glyphs = {}
    var_model = models.VariationModel(normalized_master_locs, axisOrder=axis_tags)
    round_func = partial(GlyphCoordinates.__round__, round=round)

    _VF_WORKER_STATE.clear()
    _VF_WORKER_STATE.update(
        gset250=gset250,
        gset900=gset900,
        style=style,
        params=params,
        weights=weights,
        avar_t=avar_t,
        master_keys=master_keys,
        ys_scan=ys_scan,
        tt_pens=tt_pens,
        multi_pen=multi_pen,
        worker_glyf=worker_glyf,
        var_model=var_model,
        round_func=round_func,
    )


def _build_glyph_gvar_variations(
    gname: str,
    master_keys: list[MasterKey],
    master_glyphs: dict[MasterKey, object],
    hmtx_g: dict[MasterKey, tuple[int, int]],
    worker_glyf,
    var_model: models.VariationModel,
    round_func,
) -> list[TupleVariation]:
    """
    Build optimized `gvar` TupleVariations for a single glyph using fontTools's own
    `_getCoordinatesAndControls` and `VariationModel` (identical to `varLib._add_gvar`).
    """
    default_master_idx = var_model.reverseMapping[0]
    all_data = []
    for k in master_keys:
        worker_glyf.glyphs[gname] = master_glyphs[k]
        all_data.append(
            worker_glyf._getCoordinatesAndControls(gname, {gname: hmtx_g[k]}, None)
        )
    worker_glyf.glyphs.pop(gname, None)

    if all_data[default_master_idx][1].numberOfContours != 0:
        all_data = [
            d if d is not None and d[1].numberOfContours != 0 else None
            for d in all_data
        ]

    sub_model, all_data = var_model.getSubModel(all_data)
    all_coords = [d[0] for d in all_data]
    all_controls = [d[1] for d in all_data]
    control = all_controls[0]
    if not models.allEqual(all_controls):
        raise ValueError(f"Glyph {gname} has incompatible master controls across axes.")

    deltas = sub_model.getDeltas(all_coords, round=round_func)
    supports = sub_model.supports
    orig_coords = deltas[0]
    end_pts = control.endPts

    gvar_list: list[TupleVariation] = []
    for delta, support in zip(deltas[1:], supports[1:]):
        if all(v == 0 for v in delta.array):
            continue
        var = TupleVariation(support, delta)
        var.optimize(orig_coords, end_pts, tolerance=0.5)
        gvar_list.append(var)
    return gvar_list


def _synthesize_glyph_chunk(
    chunk: list[tuple[str, str]],
) -> list[tuple[str, object, dict[MasterKey, tuple[int, int]], list[TupleVariation]]]:
    st = _VF_WORKER_STATE
    gset250 = st["gset250"]
    gset900 = st["gset900"]
    style: StyleConfig = st["style"]  # type: ignore[assignment]
    params: CondensationParams = st["params"]  # type: ignore[assignment]
    weights: list[float] = st["weights"]  # type: ignore[assignment]
    avar_t: dict[float, float] = st["avar_t"]  # type: ignore[assignment]
    master_keys: list[MasterKey] = st["master_keys"]  # type: ignore[assignment]
    ys_scan: np.ndarray = st["ys_scan"]  # type: ignore[assignment]
    tt_pens: list[TTGlyphPen] = st["tt_pens"]  # type: ignore[assignment]
    multi_pen: Cu2QuMultiPen = st["multi_pen"]  # type: ignore[assignment]
    worker_glyf = st["worker_glyf"]
    var_model: models.VariationModel = st["var_model"]  # type: ignore[assignment]
    round_func = st["round_func"]
    base_key: MasterKey = (400.0, 100.0)

    results: list[
        tuple[str, object, dict[MasterKey, tuple[int, int]], list[TupleVariation]]
    ] = []
    for gname, ch_glyph in chunk:
        g250 = gset250[gname]  # type: ignore[index]
        g900 = gset900[gname]  # type: ignore[index]
        ops_250 = extract_recording(g250)
        ops_900 = extract_recording(g900)
        pts_250 = flatten_ops_points(ops_250)
        pts_900 = flatten_ops_points(ops_900)

        adv_250 = int(round(g250.width))
        adv_900 = int(round(g900.width))
        adv_by_w = {
            w: int(round(adv_250 + avar_t[w] * (adv_900 - adv_250)))
            for w in weights
        }
        adv_w = adv_by_w[400.0]

        hmtx_g: dict[MasterKey, tuple[int, int]] = {}
        master_glyphs: dict[MasterKey, object] = {}

        if len(pts_250) == 0 or len(pts_250) != len(pts_900):
            empty_cls = classify_glyph(
                ch_glyph, adv_250, adv_w, adv_900, 0.0, float(adv_w), params
            )
            cond_ratio = (
                0.0
                if empty_cls.is_zero_adv
                else (
                    params.empty_prop_adv_ratio
                    if empty_cls.is_proportional
                    else params.target_wdth_ratio
                )
            )
            for w in weights:
                aw = adv_by_w[w]
                hmtx_g[(w, 100.0)] = (aw, 0)
                hmtx_g[(w, 70.0)] = (int(round(aw * cond_ratio)), 0)
                empty_g_100 = tt_pens[0].glyph()
                empty_g_100.xMin = 0
                empty_g_70 = tt_pens[0].glyph()
                empty_g_70.xMin = 0
                master_glyphs[(w, 100.0)] = empty_g_100
                master_glyphs[(w, 70.0)] = empty_g_70
        else:
            delta_250_900 = pts_900 - pts_250
            pts_400 = pts_250 + avar_t[400.0] * delta_250_900
            pts_by_w = {250.0: pts_250, 400.0: pts_400, 900.0: pts_900}

            oncurve_indices = [
                idx_pt - 1
                for idx_pt in np.cumsum([len(args) for _, args in ops_250 if args])
            ]
            xmin_400 = float(np.min(pts_400[oncurve_indices, 0]))
            xmax_400 = float(np.max(pts_400[oncurve_indices, 0]))
            cls = classify_glyph(
                ch_glyph,
                adv_250,
                adv_w,
                adv_900,
                xmin_400,
                adv_w - xmax_400,
                params,
            )

            pts_100_lists, pts_70_lists, adv_70_by_w = transform_condensed_glyph(
                ops_250,
                pts_by_w,
                adv_by_w,
                avar_t,
                weights,
                oncurve_indices,
                cls,
                style,
                ys_scan,
            )
            for w in weights:
                hmtx_g[(w, 100.0)] = (adv_by_w[w], 0)
                hmtx_g[(w, 70.0)] = (adv_70_by_w[w], 0)

            draw_masters_to_multi_pen(
                ops_250,
                pts_100_lists + pts_70_lists,
                multi_pen,
                closing_drift_tol=params.closing_drift_tol,
            )

            for k, pen in zip(master_keys, tt_pens):
                g = pen.glyph()
                if g.numberOfContours > 0 and len(g.flags) > 0:
                    g.flags[0] |= 0x40  # OVERLAP_SIMPLE
                g.xMin = 0
                master_glyphs[k] = g

        base_g = master_glyphs[base_key]
        base_g.recalcBounds(worker_glyf)  # type: ignore[attr-defined]
        if base_g.numberOfContours > 0:  # type: ignore[attr-defined]
            hmtx_g[base_key] = (hmtx_g[base_key][0], base_g.xMin)  # type: ignore[attr-defined]

        gvar_list = _build_glyph_gvar_variations(
            gname,
            master_keys,
            master_glyphs,
            hmtx_g,
            worker_glyf,
            var_model,
            round_func,
        )
        results.append((gname, base_g, hmtx_g, gvar_list))

    return results


def build_variable_font(
    subset_font: TTFont,
    region: RegionConfig,
    style: StyleConfig,
    out_ttf: Path,
    workers: int | None = None,
) -> TTFont:
    t0 = time.time()
    ensure_supported_region(region)
    validate_upstream_vf_structure(subset_font)
    cmap = subset_font.getBestCmap()
    mapped_gnames = set(cmap.values()) | {".notdef"}
    glyph_order = [g for g in subset_font.getGlyphOrder() if g in mapped_gnames]

    wght_avar_segments: dict[float, float] = (
        dict(subset_font["avar"].segments.get("wght", {}))
        if "avar" in subset_font
        else {}
    )
    weights = list(VF_MASTER_WEIGHTS)
    widths = list(VF_MASTER_WIDTHS)
    master_keys: list[MasterKey] = [(w, d) for d in widths for w in weights]

    # Derive normalized master locations and axis order via fontTools.varLib.load_designspace
    spec_ds = build_designspace(
        master_keys,
        {k: None for k in master_keys},  # type: ignore[arg-type]
        region,
        style,
    )
    ds_loaded = load_designspace(spec_ds)
    normalized_master_locs = [
        {ds_loaded.axes[k].tag: v for k, v in loc.items()}
        for loc in ds_loaded.normalized_master_locs
    ]
    axis_tags = [axis.tag for axis in spec_ds.axes]

    gname_to_char = {v: chr(k) for k, v in reversed(sorted(cmap.items()))}
    total_glyphs = len(glyph_order)
    items = [(gname, gname_to_char.get(gname, "")) for gname in glyph_order]

    n_workers = workers if workers is not None else default_worker_count()
    if n_workers < 1:
        raise ValueError(f"workers must be >= 1, got {n_workers}")
    chunk_size = 250
    chunks = [items[i : i + chunk_size] for i in range(0, total_glyphs, chunk_size)]

    source_path = Path(subset_font.reader.file.name)
    base_glyphs: dict[str, object] = {}
    hmtx_per_master: dict[MasterKey, dict[str, tuple[int, int]]] = {
        k: {} for k in master_keys
    }
    gvar_variations: dict[str, list[TupleVariation]] = {}

    processed = 0
    next_report = 2500

    def _consume_synthesis_chunks(chunk_iterable) -> None:
        nonlocal processed, next_report
        for chunk_res in chunk_iterable:
            for gname, base_g, hmtx_g, gvar_list in chunk_res:
                base_glyphs[gname] = base_g
                for k, mval in hmtx_g.items():
                    hmtx_per_master[k][gname] = mval
                gvar_variations[gname] = gvar_list
            processed += len(chunk_res)
            if processed >= next_report and processed < total_glyphs:
                print(
                    f"      Processed {processed}/{total_glyphs} glyphs ({time.time() - t0:.1f}s)..."
                )
                next_report += 2500

    if n_workers == 1:
        _init_vf_worker(source_path, style, normalized_master_locs, axis_tags)
        _consume_synthesis_chunks(_synthesize_glyph_chunk(c) for c in chunks)
    else:
        with mp.Pool(
            processes=n_workers,
            initializer=_init_vf_worker,
            initargs=(source_path, style, normalized_master_locs, axis_tags),
        ) as pool:
            _consume_synthesis_chunks(pool.imap(_synthesize_glyph_chunk, chunks))

    if len(base_glyphs) != total_glyphs or len(gvar_variations) != total_glyphs:
        raise RuntimeError(
            f"Incomplete glyph synthesis: got {len(base_glyphs)}/{total_glyphs} base glyphs "
            f"and {len(gvar_variations)}/{total_glyphs} gvar entries."
        )

    print(
        f"[2/3] Synthesized 6 masters + gvar ({total_glyphs} glyphs, {n_workers} workers) in {time.time() - t0:.2f}s"
    )

    t1 = time.time()
    empty_glyphs_per_master: dict[MasterKey, dict] = {k: {} for k in master_keys}
    master_ttfonts = assemble_master_ttfonts(
        subset_font,
        glyph_order,
        master_keys,
        empty_glyphs_per_master,
        hmtx_per_master,
    )
    ds = build_designspace(master_keys, master_ttfonts, region, style)

    vf, _, _ = varLib_build(ds, exclude=["STAT", "avar", "gvar"])
    vf["glyf"].glyphs = base_glyphs
    vf["glyf"].glyphOrder = glyph_order
    gvar_tbl = newTable("gvar")
    gvar_tbl.version = 1
    gvar_tbl.reserved = 0
    gvar_tbl.variations = gvar_variations
    vf["gvar"] = gvar_tbl

    configure_avar_table(vf, wght_avar_segments)
    configure_stat_and_names(vf, region, style)

    out_ttf.parent.mkdir(parents=True, exist_ok=True)
    vf.flavor = None
    tmp_ttf = out_ttf.with_name(f".{out_ttf.name}.tmp")
    vf.save(tmp_ttf)
    tmp_ttf.replace(out_ttf)
    ttf_kb = out_ttf.stat().st_size // 1024

    print(
        f"[3/3] Built Variable Font ({total_glyphs} glyphs): "
        f"{out_ttf} ({ttf_kb} KB) in {time.time() - t1:.2f}s"
    )
    return vf


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build 2-axis (wght x wdth) Variable Fonts for GenSou Sans and GenSou Serif.",
        suggest_on_error=True,
    )
    parser.add_argument(
        "--region",
        default="jp",
        help="Target region(s) to build, comma-separated (e.g. jp or JP,TC; default: jp)",
    )
    parser.add_argument(
        "--style",
        choices=[*STYLES.keys(), "all"],
        default="all",
        help="Target style(s) to build: sans, serif, or all (default: all)",
    )
    parser.add_argument(
        "--sources-dir",
        type=Path,
        default=Path("sources"),
        help="Directory containing regional source variable OTFs (default: sources)",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("dist"),
        help="Output base directory (default: dist)",
    )
    args = parser.parse_args()
    ensure_source_date_epoch()

    try:
        region_keys = parse_region_tokens(args.region)
    except ValueError as exc:
        parser.error(str(exc))
    style_keys = list(STYLES.keys()) if args.style == "all" else [args.style]

    for r_key in region_keys:
        region = REGIONS[r_key]
        for s_key in style_keys:
            style = STYLES[s_key]
            src_path = style.source_path(args.sources_dir, region)
            if not src_path.exists():
                raise FileNotFoundError(
                    f"Missing source font: {src_path}. Run `python scripts/fetch_sources.py --region {region.key}` first."
                )
            _, family_ps, _ = style.family_names(region)
            var_dir = args.out_dir / region.key / "variable"
            out_ttf = var_dir / f"{family_ps}-VF.ttf"

            subset_font = prepare_working_font(src_path)
            build_variable_font(subset_font, region, style, out_ttf)


if __name__ == "__main__":
    main()
