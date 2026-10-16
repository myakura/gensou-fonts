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
from pathlib import Path
import sys
import time
import unicodedata
import numpy as np

from fontTools.ttLib import TTFont, newTable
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
from fontTools.varLib import build as varLib_build
from fontTools.otlLib.builder import buildStatTable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import (
    REGIONS,
    STYLES,
    FONT_VERSION,
    RegionConfig,
    StyleConfig,
    ensure_supported_region,
)

type Point2D = tuple[float, float]
type RecordingOp = tuple[str, tuple[Point2D, ...]]
type RecordingOps = list[RecordingOp]
type MasterKey = tuple[float, float]

YS_SCAN = np.linspace(-40.0, 780.0, 18)[None, :]

OPENING_YAKUMONO = set("〈《「『【〔〖〘〚〝（［｛｟“‘")
CLOSING_YAKUMONO = set("、。，．〉》」』】〕〗〙〛〞〟）］｝｠”’")
CENTERED_YAKUMONO = set("・：；！？‧")
TABULAR_DIGITS = set("0123456789")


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
                    # Check across 250 (master 0) and 900 (master 2) whether this
                    # segment already returns to the contour start point (within 0.5 UPM
                    # to absorb CFF2 fixed-point accumulation drift) or leaves an
                    # implied closing line segment.
                    p250_s = master_pts_lists[0][start_idx]
                    p250_e = master_pts_lists[0][last_i]
                    p900_s = master_pts_lists[2][start_idx]
                    p900_e = master_pts_lists[2][last_i]
                    d250 = max(abs(p250_e[0] - p250_s[0]), abs(p250_e[1] - p250_s[1]))
                    d900 = max(abs(p900_e[0] - p900_s[0]), abs(p900_e[1] - p900_s[1]))
                    if d250 <= 0.5 and d900 <= 0.5:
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



def fast_count_horizontal_strokes(ops: RecordingOps) -> float:
    """Vectorized horizontal scanline crossing count."""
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
    crossings = np.sum((y1 <= YS_SCAN) ^ (y2 <= YS_SCAN), axis=0) * 0.5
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


def classify_yakumono(ch: str, lsb: float, rsb: float) -> str | None:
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
    if cat.startswith("P") and (lsb + rsb > 420) and (lsb > 220 or rsb > 220):
        if lsb - rsb > 160:
            return "opening"
        if rsb - lsb > 160:
            return "closing"
    return None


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

    stat_axes = [
        dict(
            tag="wght",
            name="Weight",
            ordering=0,
            values=[
                dict(value=250, name="ExtraLight"),
                dict(value=300, name="Light"),
                dict(value=400, name="Regular", flags=0x2),
                dict(value=500, name="Medium"),
                dict(value=600, name="SemiBold"),
                dict(value=700, name="Bold", linkedValue=400),
                dict(value=900, name="Black"),
            ],
        ),
        dict(
            tag="wdth",
            name="Width",
            ordering=1,
            values=[
                dict(value=70, name="ExtraCondensed"),
                dict(value=75, name="Condensed"),
                dict(value=80, name="SemiCondensed"),
                dict(value=88, name="Narrow"),
                dict(value=94, name="SemiNarrow"),
                dict(value=100, name="Normal", flags=0x2),
            ],
        ),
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


def build_variable_font(
    subset_font: TTFont,
    region: RegionConfig,
    style: StyleConfig,
    out_ttf: Path,
) -> TTFont:
    t0 = time.time()
    ensure_supported_region(region)
    validate_upstream_vf_structure(subset_font)
    cmap = subset_font.getBestCmap()
    mapped_gnames = set(cmap.values()) | {".notdef"}
    glyph_order = [g for g in subset_font.getGlyphOrder() if g in mapped_gnames]

    gset250 = subset_font.getGlyphSet(location={"wght": 250.0}, normalized=False)
    gset900 = subset_font.getGlyphSet(location={"wght": 900.0}, normalized=False)

    wght_avar_segments: dict[float, float] = (
        dict(subset_font["avar"].segments.get("wght", {}))
        if "avar" in subset_font
        else {}
    )
    weights = [250.0, 400.0, 900.0]
    avar_t = {w: eval_avar_wght(wght_avar_segments, w) for w in weights}
    widths = [100.0, 70.0]
    master_keys: list[MasterKey] = [(w, d) for d in widths for w in weights]

    gamma_skel = style.gamma_skel
    alpha_prop_base = style.alpha_prop_base

    tt_glyphs_per_master: dict[MasterKey, dict] = {k: {} for k in master_keys}
    hmtx_per_master: dict[MasterKey, dict[str, tuple[int, int]]] = {k: {} for k in master_keys}
    tt_pens = [
        TTGlyphPen(None, outputImpliedClosingLine=False) for _ in master_keys
    ]
    multi_pen = Cu2QuMultiPen(tt_pens, max_err=1.0, reverse_direction=True)

    gname_to_char = {v: chr(k) for k, v in reversed(sorted(cmap.items()))}

    total_glyphs = len(glyph_order)
    for idx_g, gname in enumerate(glyph_order):
        if idx_g > 0 and idx_g % 2500 == 0:
            print(f"      Processed {idx_g}/{total_glyphs} glyphs ({time.time() - t0:.1f}s)...")

        g250 = gset250[gname]
        g900 = gset900[gname]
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
        ch_glyph = gname_to_char.get(gname, "")
        cp_glyph = ord(ch_glyph) if ch_glyph else 0
        is_halfwidth_cjk = (
            cp_glyph == 0x2002
            or (0xFF61 <= cp_glyph <= 0xFF9F)
            or (0xFFE8 <= cp_glyph <= 0xFFEE)
        )
        is_zero_adv = adv_w == 0
        is_proportional = (
            (adv_250 != adv_900 or adv_w < 900)
            and not is_halfwidth_cjk
            and not is_zero_adv
        )

        if len(pts_250) == 0 or len(pts_250) != len(pts_900):
            cond_ratio = 0.0 if is_zero_adv else (0.82 if is_proportional else 0.70)
            for w in weights:
                aw = adv_by_w[w]
                hmtx_per_master[(w, 100.0)][gname] = (aw, 0)
                hmtx_per_master[(w, 70.0)][gname] = (int(round(aw * cond_ratio)), 0)
                empty_g_100 = tt_pens[0].glyph()
                empty_g_100.xMin = 0
                empty_g_70 = tt_pens[0].glyph()
                empty_g_70.xMin = 0
                tt_glyphs_per_master[(w, 100.0)][gname] = empty_g_100
                tt_glyphs_per_master[(w, 70.0)][gname] = empty_g_70
            continue

        delta_250_900 = pts_900 - pts_250
        pts_400 = pts_250 + avar_t[400.0] * delta_250_900
        pts_by_w = {250.0: pts_250, 400.0: pts_400, 900.0: pts_900}

        skel_pts = pts_250 - gamma_skel * delta_250_900

        oncurve_indices = [
            idx_pt - 1
            for idx_pt in np.cumsum([len(args) for _, args in ops_250 if args])
        ]
        xmin_400 = float(np.min(pts_400[oncurve_indices, 0]))
        xmax_400 = float(np.max(pts_400[oncurve_indices, 0]))
        lsb_400 = xmin_400
        rsb_400 = adv_w - xmax_400
        yakumono_kind = (
            None
            if (is_proportional or is_halfwidth_cjk or is_zero_adv)
            else classify_yakumono(ch_glyph, lsb_400, rsb_400)
        )

        new_adv = int(round(adv_w * 0.70))
        touches_left = False
        touches_right = False
        if not is_proportional and not is_zero_adv and yakumono_kind is None:
            touches_left = adv_w >= 800 and abs(lsb_400) <= 2.0
            touches_right = adv_w >= 800 and abs(rsb_400) <= 2.0
            is_kumimoji = 0x3300 <= cp_glyph <= 0x33FF
            is_cell_tiling = (
                (0x23BE <= cp_glyph <= 0x23CC)
                or (0x2500 <= cp_glyph <= 0x259F)
                or (0x25E2 <= cp_glyph <= 0x25E5)
                or cp_glyph in (0x3030, 0xFE33, 0xFE4B, 0xFE4C, 0xFE4F, 0xFF3F, 0xFFE3)
            )
            h_strokes = fast_count_horizontal_strokes(ops_250)
            density = float(np.clip((h_strokes - 1.5) / 5.5, 0.0, 1.0))
            if is_cell_tiling or is_kumimoji or touches_left or touches_right:
                s_skel = 0.70
            else:
                s_skel = 0.735 if adv_w >= 800 else 0.72
            x_center_orig = adv_w * 0.5
            x_center_new = new_adv * 0.5
            skel_cond = np.copy(skel_pts)
            skel_cond[:, 0] = x_center_new + s_skel * (skel_pts[:, 0] - x_center_orig)
        else:
            density = 0.0
            skel_cond = skel_pts

        pts_100_lists: list[list[Point2D]] = []
        pts_70_lists: list[list[Point2D]] = []
        for w in weights:
            pts_w = pts_by_w[w]
            aw = adv_by_w[w]
            pts_100_lists.append(np.round(pts_w, 2).tolist())
            hmtx_per_master[(w, 100.0)][gname] = (aw, 0)

            r_vec = pts_w - skel_pts
            w_norm = avar_t[w]

            if is_zero_adv:
                alpha_prop = alpha_prop_base - 0.08 * w_norm
                s_zero = 0.70 if xmax_400 <= 0.0 else 0.80
                cond_pts = np.empty_like(pts_w)
                cond_pts[:, 0] = np.round(s_zero * skel_pts[:, 0] + alpha_prop * r_vec[:, 0], 2)
                cond_pts[:, 1] = np.round(skel_pts[:, 1] + r_vec[:, 1], 2)
                new_adv_w = 0
            elif is_proportional:
                xmin_w = float(np.min(pts_w[oncurve_indices, 0]))
                xmax_w = float(np.max(pts_w[oncurve_indices, 0]))
                lsb_w = xmin_w
                rsb_w = aw - xmax_w
                ink_c = 0.5 * (xmin_w + xmax_w)
                alpha_prop = alpha_prop_base - 0.08 * w_norm
                cond_x = ink_c + 0.78 * (skel_pts[:, 0] - ink_c) + alpha_prop * r_vec[:, 0]
                c_xmin = float(np.min(cond_x[oncurve_indices]))
                c_xmax = float(np.max(cond_x[oncurve_indices]))
                c_width = c_xmax - c_xmin
                if ch_glyph in TABULAR_DIGITS:
                    new_adv_w = int(round(aw * 0.80))
                    target_xmin = 0.5 * (new_adv_w - c_width)
                else:
                    new_lsb = max(18, int(round(0.85 * lsb_w))) if lsb_w > 5 else int(round(0.85 * lsb_w))
                    new_rsb = max(18, int(round(0.85 * rsb_w))) if rsb_w > 5 else int(round(0.85 * rsb_w))
                    target_xmin = float(new_lsb)
                    new_adv_w = new_lsb + int(round(c_width)) + new_rsb
                cond_pts = np.empty_like(pts_w)
                cond_pts[:, 0] = np.round(cond_x + (target_xmin - c_xmin), 2)
                cond_pts[:, 1] = np.round(skel_pts[:, 1] + r_vec[:, 1], 2)
            elif yakumono_kind is not None:
                xmin_w = float(np.min(pts_w[oncurve_indices, 0]))
                xmax_w = float(np.max(pts_w[oncurve_indices, 0]))
                lsb_w = xmin_w
                rsb_w = aw - xmax_w
                ink_c = 0.5 * (xmin_w + xmax_w)
                cond_x = ink_c + 0.85 * (skel_pts[:, 0] - ink_c) + 0.95 * r_vec[:, 0]
                c_xmin = float(np.min(cond_x[oncurve_indices]))
                c_xmax = float(np.max(cond_x[oncurve_indices]))
                c_width = c_xmax - c_xmin
                if yakumono_kind == "opening":
                    new_lsb = int(round(0.35 * lsb_w))
                    new_rsb = int(round(0.75 * rsb_w))
                elif yakumono_kind == "closing":
                    new_lsb = int(round(0.75 * lsb_w))
                    new_rsb = int(round(0.35 * rsb_w))
                else:
                    new_lsb = int(round(0.48 * lsb_w))
                    new_rsb = int(round(0.48 * rsb_w))
                new_adv_w = new_lsb + int(round(c_width)) + new_rsb
                cond_pts = np.empty_like(pts_w)
                cond_pts[:, 0] = np.round(cond_x + (new_lsb - c_xmin), 2)
                cond_pts[:, 1] = np.round(skel_pts[:, 1] + r_vec[:, 1], 2)
            else:
                alpha_x = (0.99 - 0.04 * density) - (0.06 + 0.09 * density) * (w_norm**1.15)
                new_adv_w = new_adv
                cond_x = skel_cond[:, 0] + alpha_x * r_vec[:, 0]
                if touches_left or touches_right:
                    lsb_w = float(np.min(pts_w[oncurve_indices, 0]))
                    rsb_w = float(aw - np.max(pts_w[oncurve_indices, 0]))
                    c_xmin = float(np.min(cond_x[oncurve_indices]))
                    c_xmax = float(np.max(cond_x[oncurve_indices]))
                    if touches_left and touches_right:
                        target_xmin = 0.70 * lsb_w
                        target_xmax = new_adv_w - 0.70 * rsb_w
                        if c_xmax > c_xmin:
                            cond_x = target_xmin + (cond_x - c_xmin) * (
                                (target_xmax - target_xmin) / (c_xmax - c_xmin)
                            )
                        else:
                            cond_x = cond_x + (target_xmin - c_xmin)
                    elif touches_left:
                        target_xmin = 0.70 * lsb_w
                        cond_x = cond_x + (target_xmin - c_xmin)
                    else:
                        target_xmax = new_adv_w - 0.70 * rsb_w
                        cond_x = cond_x + (target_xmax - c_xmax)
                cond_pts = np.empty_like(pts_w)
                cond_pts[:, 0] = np.round(cond_x, 2)
                cond_pts[:, 1] = np.round(skel_cond[:, 1] + r_vec[:, 1], 2)

            pts_70_lists.append(cond_pts.tolist())
            hmtx_per_master[(w, 70.0)][gname] = (new_adv_w, 0)

        draw_masters_to_multi_pen(ops_250, pts_100_lists + pts_70_lists, multi_pen)

        for k, pen in zip(master_keys, tt_pens):
            g = pen.glyph()
            if g.numberOfContours > 0 and len(g.flags) > 0:
                g.flags[0] |= 0x40  # OVERLAP_SIMPLE
            g.xMin = 0
            tt_glyphs_per_master[k][gname] = g

    print(
        f"[2/3] Synthesized 6 masters ({total_glyphs} glyphs) in {time.time() - t0:.2f}s"
    )

    t1 = time.time()
    template_f = subset_font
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

    template_f["post"].formatType = 2.0
    template_f["post"].extraNames = []
    template_f["post"].mapping = {}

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

    ds = DesignSpaceDocument()

    ax_wght = AxisDescriptor()
    ax_wght.tag = "wght"
    ax_wght.name = "Weight"
    ax_wght.minimum = 250.0
    ax_wght.default = 400.0
    ax_wght.maximum = 900.0
    ds.addAxis(ax_wght)

    ax_wdth = AxisDescriptor()
    ax_wdth.tag = "wdth"
    ax_wdth.name = "Width"
    ax_wdth.minimum = 70.0
    ax_wdth.default = 100.0
    ax_wdth.maximum = 100.0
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
    named_widths = [
        (100.0, "", ""),
        (94.0, "SemiNarrow ", "SemiNarrow"),
        (88.0, "Narrow ", "Narrow"),
        (80.0, "SemiCondensed ", "SemiCond"),
        (75.0, "Condensed ", "Cond"),
        (70.0, "ExtraCondensed ", "ExtraCond"),
    ]
    named_weights = [
        (250.0, "ExtraLight", "ExtraLight"),
        (300.0, "Light", "Light"),
        (400.0, "Regular", "Regular"),
        (500.0, "Medium", "Medium"),
        (600.0, "SemiBold", "SemiBold"),
        (700.0, "Bold", "Bold"),
        (900.0, "Black", "Black"),
    ]
    for d_val, d_label, d_ps in named_widths:
        for w_val, w_label, w_ps in named_weights:
            inst = InstanceDescriptor()
            inst.familyName = family_en
            style_name = f"{d_label}{w_label}".strip()
            inst.styleName = style_name
            inst.postScriptFontName = f"{family_ps}{d_ps}-{w_ps}"
            inst.location = {"Weight": w_val, "Width": d_val}
            ds.addInstance(inst)

    vf, _, _ = varLib_build(ds, exclude=["STAT", "avar"])
    configure_avar_table(vf, wght_avar_segments)
    configure_stat_and_names(vf, region, style)

    out_ttf.parent.mkdir(parents=True, exist_ok=True)
    vf.flavor = None
    vf.save(out_ttf)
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
        nargs="+",
        choices=[*REGIONS.keys(), "all"],
        default=["jp"],
        help="Target region(s) to build (default: jp)",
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

    region_keys = list(REGIONS.keys()) if "all" in args.region else args.region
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
