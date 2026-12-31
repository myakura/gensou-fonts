"""
Geometric outline synthesis and condensation transformations for GenSou Fonts.

Provides:
- Pen recording extraction and multi-master Cu2Qu drawing (`extract_recording`, `draw_masters_to_multi_pen`)
- Vectorized horizontal scanline stem counting (`fast_count_vertical_stems`)
- Analytical `avar` weight interpolation (`eval_avar_wght`)
- Glyph and yakumono classification (`classify_yakumono`, `classify_glyph`)
- Analytical cubic Bezier horizontal extrema (`extract_curve_quads`, `cubic_x_bounds_and_skel`)
- Condensed outline coordinate synthesis (`transform_condensed_glyph`)
"""

import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np
from fontTools.pens.cu2quPen import Cu2QuMultiPen
from fontTools.pens.recordingPen import RecordingPen

from scripts.config import (
    VF_MASTER_WEIGHTS,
    CondensationParams,
    StyleConfig,
)

type Point2D = tuple[float, float]
type RecordingOp = tuple[str, tuple[Point2D, ...]]
type RecordingOps = list[RecordingOp]
type CurveQuads = tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]

IDX_MASTER_250 = VF_MASTER_WEIGHTS.index(250.0)
IDX_MASTER_900 = VF_MASTER_WEIGHTS.index(900.0)

OPENING_YAKUMONO = set("〈《「『【〔〖〘〚〝（［｛｟“‘")
CLOSING_YAKUMONO = set("、。，．〉》」』】〕〗〙〛〞〟）］｝｠”’")
CENTERED_YAKUMONO = set("・：；！？‧")
ROUND_YAKUMONO = set("。・‧．")
TABULAR_DIGITS = set("0123456789")
CELL_TILING_CODEPOINTS = frozenset(
    {0x3030, 0xFE33, 0xFE4B, 0xFE4C, 0xFE4F, 0xFF3F, 0xFFE3}
)


@dataclass(frozen=True, slots=True)
class GlyphClassification:
    ch: str
    adv_w: int
    is_zero_adv: bool
    is_proportional: bool
    yakumono_kind: str | None
    is_kana: bool
    touches_left: bool
    touches_right: bool
    is_cell_or_edge_locked: bool


def is_fullwidth_kana(cp: int) -> bool:
    """Return True for full-width Hiragana and Katakana characters (excluding U+30FB middle dot and U+30FC prolonged sound mark)."""
    return (
        (0x3041 <= cp <= 0x3096)
        or (0x309D <= cp <= 0x309E)
        or (0x30A1 <= cp <= 0x30FA)
        or (0x30FD <= cp <= 0x30FE)
        or (0x31F0 <= cp <= 0x31FF)
    )


def extract_recording(glyph) -> RecordingOps:
    pen = RecordingPen()
    glyph.draw(pen)
    return pen.value


def flatten_ops_points(ops: RecordingOps) -> np.ndarray:
    pts = [pt for _, args in ops for pt in args]
    return (
        np.array(pts, dtype=np.float64) if pts else np.zeros((0, 2), dtype=np.float64)
    )


def draw_masters_to_multi_pen(
    ops_250: RecordingOps,
    master_pts_lists: list[list[Point2D]],
    multi_pen: Cu2QuMultiPen,
    closing_drift_tol: float,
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
                is_last_seg = op_idx + 1 < num_ops and ops_250[op_idx + 1][0] in (
                    "closePath",
                    "endPath",
                )
                last_i = end_idx - 1
                need_explicit_close_line = False
                if is_last_seg:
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

                getattr(multi_pen, op)(
                    [tuple(pts[idx:end_idx]) for pts in master_pts_lists]
                )

                if need_explicit_close_line:
                    multi_pen.lineTo([(pts[start_idx],) for pts in master_pts_lists])
            idx = end_idx
        else:
            getattr(multi_pen, op)()


def fast_count_vertical_stems(
    ops: RecordingOps,
    ys_scan: np.ndarray,
) -> float:
    """
    Estimate the number of horizontally arranged vertical stems by counting
    contour control-polygon crossings along horizontal scanlines (`ys_scan`).
    """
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
    wght_segments: Mapping[float, float],
    wght: float,
    w_min: float = 250.0,
    w_max: float = 900.0,
) -> float:
    """Evaluate the normalized [0, 1] CFF2 interpolation coordinate for a given `wght`."""
    if not wght_segments:
        raise ValueError("Upstream 'avar' table is missing 'wght' segments.")
    segs = sorted((k, v) for k, v in wght_segments.items() if k >= 0.0)
    if not segs:
        raise ValueError("Upstream 'avar' table has no non-negative 'wght' segments.")
    u = float(np.clip((wght - w_min) / (w_max - w_min), 0.0, 1.0))
    return float(np.interp(u, [k for k, _ in segs], [v for _, v in segs]))


def classify_yakumono(
    ch: str,
    lsb: float,
    rsb: float,
    params: CondensationParams,
) -> str | None:
    """Classify full-width CJK punctuation into 'opening', 'closing', or 'centered'."""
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
    if (
        unicodedata.category(ch).startswith("P")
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
        cp == 0x2002 or (0xFF61 <= cp <= 0xFF9F) or (0xFFE8 <= cp <= 0xFFEE)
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
    touches_left = touches_right = is_cell_or_edge_locked = False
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
    is_kana = (
        not is_proportional
        and not is_halfwidth_cjk
        and not is_zero_adv
        and yakumono_kind is None
        and not is_cell_or_edge_locked
        and is_fullwidth_kana(cp)
    )
    return GlyphClassification(
        ch=ch_glyph,
        adv_w=adv_400,
        is_zero_adv=is_zero_adv,
        is_proportional=is_proportional,
        yakumono_kind=yakumono_kind,
        is_kana=is_kana,
        touches_left=touches_left,
        touches_right=touches_right,
        is_cell_or_edge_locked=is_cell_or_edge_locked,
    )


def extract_curve_quads(ops: RecordingOps) -> CurveQuads | None:
    """Return `(c0, c1, c2, c3)` point index arrays for all cubic `curveTo` segments."""
    idx = prev_idx = 0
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
    curve_quads: CurveQuads | None,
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
    xmin, sk_min = float(cx_on[i_min_on]), float(sk_on[i_min_on])
    xmax, sk_max = float(cx_on[i_max_on]), float(sk_on[i_max_on])
    if curve_quads is None:
        return xmin, xmax, sk_min, sk_max

    c0, c1, c2, c3 = curve_quads
    x0, x1, x2, x3 = cx[c0], cx[c1], cx[c2], cx[c3]
    a = -x0 + 3.0 * x1 - 3.0 * x2 + x3
    b = x0 - 2.0 * x1 + x2
    c = x1 - x0
    sqrt_d = np.sqrt(np.maximum(0.0, b * b - a * c))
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
        w0, w1, w2, w3 = uv**3, 3.0 * (uv**2) * tv, 3.0 * uv * (tv**2), tv**3
        bx = w0 * x0[valid] + w1 * x1[valid] + w2 * x2[valid] + w3 * x3[valid]
        bsk = (
            w0 * dx_skel[c0[valid]]
            + w1 * dx_skel[c1[valid]]
            + w2 * dx_skel[c2[valid]]
            + w3 * dx_skel[c3[valid]]
        )
        jmin = int(np.argmin(bx))
        if float(bx[jmin]) < xmin:
            xmin, sk_min = float(bx[jmin]), float(bsk[jmin])
        jmax = int(np.argmax(bx))
        if float(bx[jmax]) > xmax:
            xmax, sk_max = float(bx[jmax]), float(bsk[jmax])
    return xmin, xmax, sk_min, sk_max


def transform_condensed_glyph(
    ops_250: RecordingOps,
    pts_by_w: dict[float, np.ndarray],
    adv_by_w: dict[float, int],
    avar_t: Mapping[float, float],
    weights: list[float],
    oncurve_indices: list[int],
    curve_quads: CurveQuads | None,
    cls: GlyphClassification,
    style: StyleConfig,
    ys_scan: np.ndarray,
) -> tuple[list[list[Point2D]], list[list[Point2D]], dict[float, int]]:
    """
    Pure NumPy coordinate transformation for a single glyph across weights.
    Returns `(pts_100_lists, pts_70_lists, adv_70_by_w)`.
    """
    params = style.condensation
    pts_250, pts_400, pts_900 = pts_by_w[250.0], pts_by_w[400.0], pts_by_w[900.0]
    skel_pts = pts_250 - style.gamma_skel * (pts_900 - pts_250)
    zero_r = np.zeros(len(pts_250), dtype=np.float64)
    xmax_400 = (
        cubic_x_bounds_and_skel(
            pts_400[:, 0], zero_r, 0.0, 1.0, oncurve_indices, curve_quads
        )[1]
        if cls.is_zero_adv
        else 0.0
    )

    new_adv = round(cls.adv_w * params.target_wdth_ratio)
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
        skel_cond = np.copy(skel_pts)
        skel_cond[:, 0] = new_adv * 0.5 + s_skel * (skel_pts[:, 0] - cls.adv_w * 0.5)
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
        cond_pts = np.empty_like(pts_w)

        if cls.is_zero_adv:
            alpha_prop = style.alpha_prop_base - params.prop_weight_decay * w_norm
            s_zero = (
                params.target_wdth_ratio
                if xmax_400 <= 0.0
                else params.combining_mark_pos_scale
            )
            cond_pts[:, 0] = np.round(
                s_zero * skel_pts[:, 0] + alpha_prop * r_vec[:, 0], 2
            )
            cond_pts[:, 1] = np.round(skel_pts[:, 1] + r_vec[:, 1], 2)
            new_adv_w = 0
        elif cls.is_proportional:
            xmin_w, xmax_w, _, _ = cubic_x_bounds_and_skel(
                pts_w[:, 0], zero_r, 0.0, 1.0, oncurve_indices, curve_quads
            )
            lsb_w, rsb_w = xmin_w, aw - xmax_w
            ink_c = 0.5 * (xmin_w + xmax_w)
            alpha_prop = style.alpha_prop_base - params.prop_weight_decay * w_norm
            cond_x = (
                ink_c
                + params.skel_scale_proportional * (skel_pts[:, 0] - ink_c)
                + alpha_prop * r_vec[:, 0]
            )
            c_xmin, c_xmax, _, _ = cubic_x_bounds_and_skel(
                cond_x, zero_r, 0.0, 1.0, oncurve_indices, curve_quads
            )
            c_width = c_xmax - c_xmin
            if cls.ch in TABULAR_DIGITS:
                new_adv_w = round(aw * params.tabular_digit_adv_ratio)
                target_xmin = 0.5 * (new_adv_w - c_width)
            else:
                new_lsb = round(params.prop_sb_scale * lsb_w)
                new_rsb = round(params.prop_sb_scale * rsb_w)
                target_xmin = float(new_lsb)
                new_adv_w = new_lsb + round(c_width) + new_rsb
            cond_pts[:, 0] = np.round(cond_x + (target_xmin - c_xmin), 2)
            cond_pts[:, 1] = np.round(skel_pts[:, 1] + r_vec[:, 1], 2)
        elif cls.yakumono_kind is not None:
            xmin_w, xmax_w, _, _ = cubic_x_bounds_and_skel(
                pts_w[:, 0], zero_r, 0.0, 1.0, oncurve_indices, curve_quads
            )
            lsb_w, rsb_w = xmin_w, aw - xmax_w
            ink_c = 0.5 * (xmin_w + xmax_w)
            if cls.ch in ROUND_YAKUMONO:
                ymin_w, ymax_w, _, _ = cubic_x_bounds_and_skel(
                    pts_w[:, 1], zero_r, 0.0, 1.0, oncurve_indices, curve_quads
                )
                ink_cy = 0.5 * (ymin_w + ymax_w)
                s_round = params.round_yakumono_scale
                cond_x = ink_c + s_round * (pts_w[:, 0] - ink_c)
                cond_y = ink_cy + s_round * (pts_w[:, 1] - ink_cy)
            else:
                cond_x = (
                    ink_c
                    + params.skel_scale_yakumono * (skel_pts[:, 0] - ink_c)
                    + params.stroke_scale_yakumono * r_vec[:, 0]
                )
                cond_y = skel_pts[:, 1] + r_vec[:, 1]
            c_xmin, c_xmax, _, _ = cubic_x_bounds_and_skel(
                cond_x, zero_r, 0.0, 1.0, oncurve_indices, curve_quads
            )
            c_width = c_xmax - c_xmin
            if cls.yakumono_kind == "opening":
                new_lsb = round(params.yakumono_open_lsb_scale * lsb_w)
                new_rsb = round(params.yakumono_open_rsb_scale * rsb_w)
            elif cls.yakumono_kind == "closing":
                new_lsb = round(params.yakumono_close_lsb_scale * lsb_w)
                new_rsb = round(params.yakumono_close_rsb_scale * rsb_w)
            else:
                new_lsb = round(params.yakumono_center_sb_scale * lsb_w)
                new_rsb = round(params.yakumono_center_sb_scale * rsb_w)
            new_adv_w = new_lsb + round(c_width) + new_rsb
            cond_pts[:, 0] = np.round(cond_x + (new_lsb - c_xmin), 2)
            cond_pts[:, 1] = np.round(cond_y, 2)
        else:
            alpha_x = (
                params.cjk_alpha_base - params.cjk_alpha_density_slope * density
            ) - (
                params.cjk_alpha_weight_base
                + params.cjk_alpha_weight_density_slope * density
            ) * (w_norm**params.cjk_alpha_weight_exp)
            new_adv_w = new_adv
            dx_r = alpha_x * r_vec[:, 0]
            if (
                not cls.is_cell_or_edge_locked
                and cls.adv_w >= params.fullwidth_adv_threshold
            ):
                x_center_orig, x_center_new = cls.adv_w * 0.5, new_adv_w * 0.5
                dx_skel = skel_pts[:, 0] - x_center_orig
                s_w = params.skel_scale_fullwidth
                min_sb_sum = (
                    2.0 * params.kana_min_sb if cls.is_kana else params.cjk_min_sb_sum
                )
                target_span = float(new_adv_w) - min_sb_sum
                for _ in range(3):
                    c_xmin, c_xmax, sk_min, sk_max = cubic_x_bounds_and_skel(
                        dx_skel, dx_r, x_center_new, s_w, oncurve_indices, curve_quads
                    )
                    cur_span = c_xmax - c_xmin
                    if cur_span <= target_span or (sk_max - sk_min) <= 1e-3:
                        break
                    s_w = max(0.50, s_w - (cur_span - target_span) / (sk_max - sk_min))
                else:
                    c_xmin, c_xmax, _, _ = cubic_x_bounds_and_skel(
                        dx_skel, dx_r, x_center_new, s_w, oncurve_indices, curve_quads
                    )
                cond_x = x_center_new + s_w * dx_skel + dx_r
                if cls.is_kana:
                    orig_xmin, orig_xmax, _, _ = cubic_x_bounds_and_skel(
                        dx_skel,
                        r_vec[:, 0],
                        x_center_orig,
                        1.0,
                        oncurve_indices,
                        curve_quads,
                    )
                    lsb_w, rsb_w = orig_xmin, aw - orig_xmax
                    c_width = c_xmax - c_xmin
                    cell_lsb = max(params.kana_min_sb, round(c_xmin))
                    cell_rsb = max(params.kana_min_sb, round(new_adv - c_xmax))
                    new_lsb = max(
                        params.kana_min_sb,
                        min(cell_lsb, round(params.kana_sb_scale * lsb_w)),
                    )
                    new_rsb = max(
                        params.kana_min_sb,
                        min(cell_rsb, round(params.kana_sb_scale * rsb_w)),
                    )
                    new_adv_w = min(new_adv, new_lsb + round(c_width) + new_rsb)
                    cond_x = cond_x + (new_lsb - c_xmin)
                else:
                    min_single = min_sb_sum * 0.5
                    if c_xmin < min_single and (new_adv_w - c_xmax) < min_single:
                        cond_x = cond_x + (x_center_new - 0.5 * (c_xmin + c_xmax))
                    elif c_xmin < min_single:
                        cond_x = cond_x + (min_single - c_xmin)
                    elif (new_adv_w - c_xmax) < min_single:
                        cond_x = cond_x + ((new_adv_w - min_single) - c_xmax)
            else:
                cond_x = skel_cond[:, 0] + dx_r

            if cls.touches_left or cls.touches_right:
                xmin_w, xmax_w, _, _ = cubic_x_bounds_and_skel(
                    pts_w[:, 0], zero_r, 0.0, 1.0, oncurve_indices, curve_quads
                )
                lsb_w, rsb_w = xmin_w, float(aw) - xmax_w
                c_xmin, c_xmax, _, _ = cubic_x_bounds_and_skel(
                    cond_x, zero_r, 0.0, 1.0, oncurve_indices, curve_quads
                )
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
                    cond_x = cond_x + (r_target * lsb_w - c_xmin)
                else:
                    cond_x = cond_x + ((new_adv_w - r_target * rsb_w) - c_xmax)

            cond_pts[:, 0] = np.round(cond_x, 2)
            cond_pts[:, 1] = np.round(skel_cond[:, 1] + r_vec[:, 1], 2)

        pts_70_lists.append(cond_pts.tolist())
        adv_70_by_w[w] = new_adv_w

    return pts_100_lists, pts_70_lists, adv_70_by_w
