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
from fontTools.subset import Subsetter, Options
from fontTools.varLib.instancer import instantiateVariableFont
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
)

type Point2D = tuple[float, float]
type RecordingOp = tuple[str, tuple[Point2D, ...]]
type RecordingOps = list[RecordingOp]
type MasterKey = tuple[float, float]

YS_SCAN = np.linspace(-40.0, 780.0, 18)[None, :]

OPENING_YAKUMONO = set("〈《「『【〔〖〘〚〝（［｛｟“‘≪﹙﹛﹝")
CLOSING_YAKUMONO = set("、。，．〉》」』】〕〗〙〛〞〟）］｝｠”’≫﹚﹜﹞")
CENTERED_YAKUMONO = set("・：；！？")
TABULAR_DIGITS = set("0123456789")


def collect_region_charset(font: TTFont, region: RegionConfig, full_cmap: bool = False) -> str:
    """
    Collect target characters from the font's cmap.
    By default, filters to characters encodable in the region's standard legacy charset
    (e.g., cp932 for JP ~8,370 chars) plus common Unicode symbol/punctuation blocks
    to keep web font file sizes compact. Pass `full_cmap=True` to include all mapped codepoints.
    """
    cmap = font.getBestCmap()
    if full_cmap:
        return "".join(chr(cp) for cp in sorted(cmap.keys()))

    chars = set()
    enc = region.legacy_encoding
    for codepoint in cmap.keys():
        ch = chr(codepoint)
        try:
            ch.encode(enc)
            chars.add(ch)
            continue
        except UnicodeEncodeError:
            pass
        if (
            0x0020 <= codepoint <= 0x00FF
            or 0x2000 <= codepoint <= 0x206F
            or 0x2190 <= codepoint <= 0x21FF
            or 0x2460 <= codepoint <= 0x24FF
            or 0x3000 <= codepoint <= 0x30FF
            or 0x3200 <= codepoint <= 0x33FF
            or 0xFF00 <= codepoint <= 0xFFEF
        ):
            chars.add(ch)
    return "".join(sorted(chars))


def prepare_working_font(
    source_path: Path, region: RegionConfig, full_cmap: bool = False
) -> TTFont:
    t0 = time.time()
    font = TTFont(source_path)
    text = collect_region_charset(font, region, full_cmap=full_cmap)
    print(f"[1/3] Subsetting {source_path.name} ({len(text)} chars)...")

    options = Options()
    options.drop_tables += ["BASE", "GPOS", "GSUB", "GDEF", "VORG", "vhea", "vmtx", "VVAR"]
    subsetter = Subsetter(options=options)
    subsetter.populate(text=text)
    subsetter.subset(font)
    print(
        f"      Prepared {len(font.getGlyphOrder())} glyphs in {time.time() - t0:.2f}s"
    )
    return font


def extract_recording(glyph_set, gname: str) -> RecordingOps:
    pen = RecordingPen()
    glyph_set[gname].draw(pen)
    ops: RecordingOps = pen.value
    out: RecordingOps = []
    start_pt: Point2D | None = None
    for op, args in ops:
        if op == "moveTo":
            start_pt = args[0]
            out.append((op, args))
        elif op in ("closePath", "endPath"):
            if start_pt is not None and out and out[-1][1]:
                prev_op, prev_args = out[-1]
                last_pt = prev_args[-1]
                if abs(last_pt[0] - start_pt[0]) <= 4 and abs(last_pt[1] - start_pt[1]) <= 4:
                    out[-1] = (prev_op, prev_args[:-1] + (start_pt,))
            out.append((op, args))
            start_pt = None
        else:
            out.append((op, args))
    return out


def flatten_ops_points(ops: RecordingOps) -> np.ndarray:
    pts = [pt for _, args in ops for pt in args]
    return np.array(pts, dtype=np.float64) if pts else np.zeros((0, 2), dtype=np.float64)


def unflatten_ops_points(
    ops: RecordingOps,
    flat_pts: np.ndarray,
    ref_ops: RecordingOps | None = None,
) -> RecordingOps:
    new_ops: RecordingOps = []
    idx = 0
    start_pt: Point2D | None = None
    for op_idx, (op, args) in enumerate(ops):
        if args:
            n = len(args)
            new_args = tuple(
                (float(flat_pts[idx + j, 0]), float(flat_pts[idx + j, 1]))
                for j in range(n)
            )
            idx += n
            if op == "moveTo":
                start_pt = new_args[0]
            new_ops.append((op, new_args))
        else:
            if op in ("closePath", "endPath") and start_pt is not None and new_ops and new_ops[-1][1]:
                prev_op, prev_args = new_ops[-1]
                if ref_ops is not None:
                    ref_start = None
                    for r_idx in range(op_idx - 1, -1, -1):
                        if ref_ops[r_idx][0] == "moveTo":
                            ref_start = ref_ops[r_idx][1][0]
                            break
                    ref_last = ref_ops[op_idx - 1][1][-1]
                    if ref_start == ref_last:
                        new_ops[-1] = (prev_op, prev_args[:-1] + (start_pt,))
            new_ops.append((op, ()))
            start_pt = None
    return new_ops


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


def eval_avar_wght(font: TTFont, wght: float, w_min: float = 250.0, w_max: float = 900.0) -> float:
    """Evaluate the normalized [0, 1] CFF2 interpolation coordinate for a given `wght`."""
    u = float(np.clip((wght - w_min) / (w_max - w_min), 0.0, 1.0))
    if "avar" not in font or "wght" not in font["avar"].segments:
        return u
    segs = sorted((k, v) for k, v in font["avar"].segments["wght"].items() if k >= 0.0)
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
    if (0xFE10 <= cp <= 0xFE1F) or (0xFE30 <= cp <= 0xFE4F):
        return None
    if ch in OPENING_YAKUMONO:
        return "opening"
    if ch in CLOSING_YAKUMONO:
        return "closing"
    if ch in CENTERED_YAKUMONO:
        return "centered"
    cat = unicodedata.category(ch)
    if cat.startswith("P") and (lsb + rsb > 420) and (lsb > 220 or rsb > 220):
        if cat == "Ps" or (lsb - rsb > 160):
            return "opening"
        if cat == "Pe" or (rsb - lsb > 160):
            return "closing"
        return "centered"
    return None


def configure_avar_table(vf: TTFont, subset_font: TTFont) -> None:
    """
    Remap the upstream Source Han `avar` weight curve (defined over [250 -> 0.0, 900 -> 1.0])
    into GenSou Font's 400-centered designspace ([250 -> -1.0, 400 -> 0.0, 900 -> +1.0])
    so intermediate weights (300, 350, 500, 600, 700) match upstream stem weights identically.
    """
    if "avar" not in subset_font or "wght" not in subset_font["avar"].segments:
        return
    t400 = eval_avar_wght(subset_font, 400.0)
    if t400 <= 0.0 or t400 >= 1.0:
        return

    wght_segs: dict[float, float] = {}
    for u_src, t_adobe in sorted(subset_font["avar"].segments["wght"].items()):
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
        wght_segs[float(np.clip(u_in, -1.0, 1.0))] = float(np.clip(u_out, -1.0, 1.0))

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
    buildStatTable(vf, stat_axes)

    if "head" in vf:
        vf["head"].fontRevision = float(FONT_VERSION)

    if "OS/2" in vf:
        os2 = vf["OS/2"]
        os2.achVendID = "GNSO"
        os2.usWeightClass = 400
        os2.usWidthClass = 5
        os2.fsSelection = (os2.fsSelection & ~((1 << 5) | (1 << 6))) | (1 << 6)
        os2.panose.bWeight = 5

    name_tbl = vf["name"]
    name_tbl.names = [
        r for r in name_tbl.names if r.nameID >= 256 and "Source" not in r.toUnicode()
    ]

    en_lang = 0x0409
    local_lang = region.lang_id
    ps_vf_name = f"{family_ps}-VF"
    copyright_str = (
        f"© {style.copyright_years} Adobe (http://www.adobe.com/), with Reserved Font Name 'Source'. "
        f"© 2026 矢倉 眞隆 (Masataka Yakura) (ゲンソウフォント / GenSou Font: {family_local} / {family_en}), "
        f"licensed under the SIL Open Font License 1.1."
    )
    version_str = (
        f"Version {FONT_VERSION}; based on {style.source_prefix}{region.code}-VF "
        f"{style.upstream_version} ({style.upstream_release_tag})"
    )

    name_tbl.setName(copyright_str, 0, 3, 1, en_lang)
    for nid in (1, 4, 16):
        name_tbl.setName(family_en, nid, 3, 1, en_lang)
        name_tbl.setName(family_local, nid, 3, 1, local_lang)
    for nid in (2, 17):
        name_tbl.setName("Regular", nid, 3, 1, en_lang)
        name_tbl.setName("Regular", nid, 3, 1, local_lang)
    name_tbl.setName(f"{FONT_VERSION};{ps_vf_name}", 3, 3, 1, en_lang)
    name_tbl.setName(version_str, 5, 3, 1, en_lang)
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

    if "fvar" in vf:
        width_ps_map = {
            100.0: "",
            94.0: "SemiNarrow",
            88.0: "Narrow",
            80.0: "SemiCond",
            75.0: "Cond",
            70.0: "ExtraCond",
        }
        weight_ps_map = {
            250.0: "ExtraLight",
            300.0: "Light",
            400.0: "Regular",
            500.0: "Medium",
            600.0: "SemiBold",
            700.0: "Bold",
            900.0: "Black",
        }
        for inst in vf["fvar"].instances:
            w_val = inst.coordinates.get("wght", 400.0)
            d_val = inst.coordinates.get("wdth", 100.0)
            d_ps = width_ps_map.get(d_val, f"W{int(round(d_val))}")
            w_ps = weight_ps_map.get(w_val, f"W{int(round(w_val))}")
            inst_ps_name = f"{family_ps}{d_ps}-{w_ps}"
            inst.postscriptNameID = name_tbl.addName(
                inst_ps_name, platforms=((3, 1, en_lang),)
            )


def build_variable_font(
    subset_font: TTFont,
    region: RegionConfig,
    style: StyleConfig,
    out_ttf: Path,
    out_woff2: Path | None = None,
) -> None:
    t0 = time.time()
    glyph_order = subset_font.getGlyphOrder()

    f250 = instantiateVariableFont(subset_font, {"wght": 250.0}, inplace=False)
    f900 = instantiateVariableFont(subset_font, {"wght": 900.0}, inplace=False)
    gset250 = f250.getGlyphSet()
    gset900 = f900.getGlyphSet()

    weights = [250.0, 400.0, 900.0]
    avar_t = {w: eval_avar_wght(subset_font, w) for w in weights}
    widths = [100.0, 70.0]
    master_keys: list[MasterKey] = [(w, d) for d in widths for w in weights]

    gamma_skel = style.gamma_skel
    alpha_prop_base = style.alpha_prop_base

    tt_glyphs_per_master: dict[MasterKey, dict] = {k: {} for k in master_keys}
    hmtx_per_master: dict[MasterKey, dict[str, tuple[int, int]]] = {k: {} for k in master_keys}

    cmap = subset_font.getBestCmap()
    gname_to_char = {v: chr(k) for k, v in cmap.items()}

    total_glyphs = len(glyph_order)
    for idx_g, gname in enumerate(glyph_order):
        if idx_g > 0 and idx_g % 2500 == 0:
            print(f"      Processed {idx_g}/{total_glyphs} glyphs ({time.time() - t0:.1f}s)...")

        ops_250 = extract_recording(gset250, gname)
        ops_900 = extract_recording(gset900, gname)
        pts_250 = flatten_ops_points(ops_250)
        pts_900 = flatten_ops_points(ops_900)

        adv_250, lsb_250 = f250["hmtx"].metrics[gname]
        adv_900, _ = f900["hmtx"].metrics[gname]
        adv_by_w = {
            w: int(round(adv_250 + avar_t[w] * (adv_900 - adv_250)))
            for w in weights
        }
        adv_w = adv_by_w[400.0]
        ch_glyph = gname_to_char.get(gname, "")

        if len(pts_250) == 0 or len(pts_250) != len(pts_900):
            for w in weights:
                aw = adv_by_w[w]
                cond_ratio = 0.82 if aw < 950 else 0.70
                hmtx_per_master[(w, 100.0)][gname] = (aw, lsb_250)
                hmtx_per_master[(w, 70.0)][gname] = (
                    int(round(aw * cond_ratio)),
                    int(round(lsb_250 * cond_ratio)),
                )
                empty_g = TTGlyphPen(None, outputImpliedClosingLine=True).glyph()
                tt_glyphs_per_master[(w, 100.0)][gname] = empty_g
                tt_glyphs_per_master[(w, 70.0)][gname] = empty_g
            continue

        delta_250_900 = pts_900 - pts_250
        pts_400 = pts_250 + avar_t[400.0] * delta_250_900
        pts_by_w = {250.0: pts_250, 400.0: pts_400, 900.0: pts_900}

        skel_pts = pts_250 - gamma_skel * delta_250_900
        h_strokes = fast_count_horizontal_strokes(ops_250)
        density = float(np.clip((h_strokes - 1.5) / 5.5, 0.0, 1.0))

        cp_glyph = ord(ch_glyph) if ch_glyph else 0
        is_halfwidth_cjk = (0xFF61 <= cp_glyph <= 0xFF9F) or (0xFFE8 <= cp_glyph <= 0xFFEE)
        is_proportional = adv_w < 950 and not is_halfwidth_cjk
        xmin_400 = float(np.min(pts_400[:, 0]))
        xmax_400 = float(np.max(pts_400[:, 0]))
        yakumono_kind = (
            None
            if (is_proportional or is_halfwidth_cjk)
            else classify_yakumono(ch_glyph, xmin_400, adv_w - xmax_400)
        )

        new_adv = int(round(adv_w * 0.70))
        s_skel = 0.735 if adv_w >= 800 else 0.72
        x_center_orig = adv_w * 0.5
        x_center_new = new_adv * 0.5

        skel_cond = np.copy(skel_pts)
        skel_cond[:, 0] = x_center_new + s_skel * (skel_pts[:, 0] - x_center_orig)

        cubic_recordings: dict[MasterKey, RecordingOps] = {}
        for w in weights:
            pts_w = pts_by_w[w]
            aw = adv_by_w[w]
            cubic_recordings[(w, 100.0)] = unflatten_ops_points(
                ops_250, np.round(pts_w, 2), ref_ops=ops_250
            )
            hmtx_per_master[(w, 100.0)][gname] = (aw, int(round(np.min(pts_w[:, 0]))))

            r_vec = pts_w - skel_pts
            w_norm = avar_t[w]

            if is_proportional:
                xmin_w = float(np.min(pts_w[:, 0]))
                xmax_w = float(np.max(pts_w[:, 0]))
                lsb_w = xmin_w
                rsb_w = aw - xmax_w
                ink_c = 0.5 * (xmin_w + xmax_w)
                alpha_prop = alpha_prop_base - 0.08 * w_norm
                cond_x = ink_c + 0.78 * (skel_pts[:, 0] - ink_c) + alpha_prop * r_vec[:, 0]
                c_xmin = float(np.min(cond_x))
                c_xmax = float(np.max(cond_x))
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
                xmin_w = float(np.min(pts_w[:, 0]))
                xmax_w = float(np.max(pts_w[:, 0]))
                lsb_w = xmin_w
                rsb_w = aw - xmax_w
                ink_c = 0.5 * (xmin_w + xmax_w)
                cond_x = ink_c + 0.85 * (skel_pts[:, 0] - ink_c) + 0.95 * r_vec[:, 0]
                c_xmin = float(np.min(cond_x))
                c_xmax = float(np.max(cond_x))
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
                cond_pts = np.empty_like(pts_w)
                cond_pts[:, 0] = np.round(skel_cond[:, 0] + alpha_x * r_vec[:, 0], 2)
                cond_pts[:, 1] = np.round(skel_cond[:, 1] + r_vec[:, 1], 2)

            cubic_recordings[(w, 70.0)] = unflatten_ops_points(
                ops_250, cond_pts, ref_ops=ops_250
            )
            hmtx_per_master[(w, 70.0)][gname] = (new_adv_w, int(round(np.min(cond_pts[:, 0]))))

        tt_pens = [
            TTGlyphPen(None, outputImpliedClosingLine=True) for _ in master_keys
        ]
        multi_pen = Cu2QuMultiPen(tt_pens, max_err=1.0)
        recs = [cubic_recordings[k] for k in master_keys]
        for step_idx in range(len(recs[0])):
            op = recs[0][step_idx][0]
            args_list = [r[step_idx][1] for r in recs]
            if args_list[0]:
                getattr(multi_pen, op)(args_list)
            else:
                getattr(multi_pen, op)()

        for k, pen in zip(master_keys, tt_pens):
            tt_glyphs_per_master[k][gname] = pen.glyph()

    print(
        f"[2/3] Synthesized 6 masters ({total_glyphs} glyphs) in {time.time() - t0:.2f}s"
    )

    t1 = time.time()
    master_ttfonts: dict[MasterKey, TTFont] = {}
    for k in master_keys:
        base_f = copy.deepcopy(f250)
        for tbl in [
            "CFF2",
            "VORG",
            "vhea",
            "vmtx",
            "fvar",
            "avar",
            "HVAR",
            "VVAR",
            "STAT",
            "BASE",
            "GPOS",
            "GSUB",
            "GDEF",
        ]:
            if tbl in base_f:
                del base_f[tbl]
        base_f.sfntVersion = "\x00\x01\x00\x00"

        glyf_tbl = newTable("glyf")
        glyf_tbl.glyphs = tt_glyphs_per_master[k]
        glyf_tbl.glyphOrder = glyph_order
        base_f["glyf"] = glyf_tbl
        base_f["loca"] = newTable("loca")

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
        base_f["maxp"] = maxp

        for g in glyf_tbl.glyphs.values():
            if g.numberOfContours > 0 and len(g.flags) > 0:
                g.flags[0] |= 0x40  # OVERLAP_SIMPLE
            g.recalcBounds(glyf_tbl)
        base_f["hmtx"].metrics = hmtx_per_master[k]

        if "OS/2" in base_f:
            _, d = k
            scale_d = d / 100.0
            base_f["OS/2"].ySubscriptXSize = int(round(base_f["OS/2"].ySubscriptXSize * scale_d))
            base_f["OS/2"].ySuperscriptXSize = int(round(base_f["OS/2"].ySuperscriptXSize * scale_d))

        base_f["post"].formatType = 2.0
        base_f["post"].extraNames = []
        base_f["post"].mapping = {}

        gasp = newTable("gasp")
        gasp.version = 1
        gasp.gaspRange = {0xFFFF: 0x000F}
        base_f["gasp"] = gasp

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

    vf, _, _ = varLib_build(ds)
    configure_avar_table(vf, subset_font)
    configure_stat_and_names(vf, region, style)

    out_ttf.parent.mkdir(parents=True, exist_ok=True)
    vf.flavor = None
    vf.save(out_ttf)
    ttf_kb = out_ttf.stat().st_size // 1024

    woff2_msg = ""
    if out_woff2 is not None:
        out_woff2.parent.mkdir(parents=True, exist_ok=True)
        vf.flavor = "woff2"
        vf.save(out_woff2)
        woff2_kb = out_woff2.stat().st_size // 1024
        woff2_msg = f", {out_woff2} ({woff2_kb} KB)"

    print(
        f"[3/3] Built Variable Font ({total_glyphs} glyphs): "
        f"{out_ttf} ({ttf_kb} KB){woff2_msg} in {time.time() - t1:.2f}s"
    )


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
    parser.add_argument(
        "--full-cmap",
        action="store_true",
        help="Include all glyphs in the source subset OTF instead of filtering to standard regional charset",
    )
    parser.add_argument(
        "--ttf-only",
        action="store_true",
        help="Only export .ttf Variable Font (skip .woff2 compression)",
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
            out_woff2 = None if args.ttf_only else (var_dir / f"{family_ps}-VF.woff2")

            subset_font = prepare_working_font(src_path, region, full_cmap=args.full_cmap)
            build_variable_font(subset_font, region, style, out_ttf, out_woff2)


if __name__ == "__main__":
    main()
