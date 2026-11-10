"""
Verification and regression test suite for GenSou Fonts Variable and Static builds.

Checks performed:
1. Codepoint & glyph coverage parity against upstream Source Han OTF (`cmap` + glyph order)
2. OpenType table invariants (`fvar`, `avar` -1/0/1 segments, `STAT` Format 3/1 flags, `name` references)
3. Static font GDI naming invariants across the full `WIDTH_META x WEIGHT_META` matrix and built static TTFs
4. Normal-width (`wdth=100`) advance width parity across weights (250..900)
5. Zero lost outlines and TrueType clockwise contour direction (`glyf` winding)
6. Perimeter-normalized outline area fidelity (`|A_orig - A_out| / P_orig <= 0.50 UPM`) at `wdth=100`
7. Cell-edge contact preservation at `wdth=70` for box-drawing, block elements, and tiling symbols
8. Kanji (`U+4E00..U+9FFF`) total sidebearing (`lsb + rsb`) distribution across widths and weights
"""

import argparse
import sys
from pathlib import Path

import numpy as np
from fontTools.ttLib import TTFont
from fontTools.varLib.varStore import VarStoreInstancer

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.build.export_static import format_gdi_legacy_family
from scripts.build.vf_synthesis import is_fullwidth_kana
from scripts.build.vf_tables import (
    HORIZONTAL_GPOS_FEATURES,
    patch_unmapped_uvs_base_chars,
    resolve_horizontal_feature_lookups,
)
from scripts.config import (
    DEFAULT_STATIC_WEIGHTS,
    DEFAULT_STATIC_WIDTHS,
    REGIONS,
    STYLES,
    VF_NAMED_WEIGHTS,
    VF_NAMED_WIDTHS,
    WEIGHT_META,
    WIDTH_META,
    RegionConfig,
    StyleConfig,
    default_worker_count,
    ensure_supported_region,
    parse_int_tokens,
    parse_region_tokens,
    verify_source_sha256,
)
from scripts.verify.verify_contracts import (
    format_capped_glyph_items,
    verify_pipeline_contracts,
    verify_static_fonts,
)
from scripts.verify.verify_glyphs import (
    GlyphPoolResult,
    glyph_area,
    glyph_bounds,
    run_glyph_verification_pool,
)


def _check_cmap_and_glyph_order(
    family_ps: str,
    u_font: TTFont,
    o_font: TTFont,
    errors: list[str],
    bail: bool,
) -> tuple[dict[int, str], list[tuple[str, str]], dict[str, int]] | None:
    u_cmap = patch_unmapped_uvs_base_chars(u_font)
    o_cmap = dict(o_font.getBestCmap())
    if set(u_cmap.keys()) != set(o_cmap.keys()):
        missing_cps = sorted(set(u_cmap.keys()) - set(o_cmap.keys()))
        extra_cps = sorted(set(o_cmap.keys()) - set(u_cmap.keys()))
        errors.append(
            f"[{family_ps}] cmap mismatch: missing={len(missing_cps)}, extra={len(extra_cps)}"
        )
        if bail:
            return None
    else:
        print(f"  [OK] cmap parity: {len(o_cmap)} mapped codepoints")

    order = o_font.getGlyphOrder()
    expected_glyphs = set(u_cmap.values()) | {".notdef"}
    u_to_o_gname: dict[str, str] = {".notdef": ".notdef"}
    for cp, u_g in u_cmap.items():
        if cp in o_cmap:
            u_to_o_gname[u_g] = o_cmap[cp]
    if len(order) != len(expected_glyphs) or set(u_to_o_gname.values()) != set(order):
        errors.append(
            f"[{family_ps}] glyph order count/mapping mismatch: got {len(order)}, expected {len(expected_glyphs)}"
        )
        if bail:
            return None

    u_order = [g for g in u_font.getGlyphOrder() if g in u_to_o_gname]
    glyph_pairs = [(u_g, u_to_o_gname[u_g]) for u_g in u_order]
    g2c = {g: cp for cp, g in sorted(o_cmap.items(), reverse=True)}
    return o_cmap, glyph_pairs, g2c


def _check_opentype_table_invariants(
    family_ps: str,
    o_font: TTFont,
    errors: list[str],
    bail: bool,
) -> bool:
    if "avar" not in o_font:
        errors.append(f"[{family_ps}] Missing avar table")
        if bail:
            return False
    else:
        avar_start = len(errors)
        for tag, seg in o_font["avar"].segments.items():
            if seg.get(-1.0) != -1.0 or seg.get(0.0) != 0.0 or seg.get(1.0) != 1.0:
                errors.append(
                    f"[{family_ps}] avar axis '{tag}' missing required -1/0/1 mapping: {seg}"
                )
                if bail:
                    return False
        if len(errors) == avar_start:
            print("  [OK] avar table contains required -1.0 / 0.0 / 1.0 mappings")

    for req_tbl in ("fvar", "STAT"):
        if req_tbl not in o_font:
            errors.append(f"[{family_ps}] Missing {req_tbl} table")
            return not bail

    used_name_ids: set[int] = set()
    for ax in o_font["fvar"].axes:
        used_name_ids.add(ax.axisNameID)
    actual_fvar_coords: list[tuple[float, float]] = []
    for inst in o_font["fvar"].instances:
        used_name_ids.add(inst.subfamilyNameID)
        if inst.postscriptNameID != 0xFFFF:
            used_name_ids.add(inst.postscriptNameID)
        actual_fvar_coords.append(
            (
                round(float(inst.coordinates.get("wght", -1.0)), 4),
                round(float(inst.coordinates.get("wdth", -1.0)), 4),
            )
        )

    expected_fvar_coords = [
        (float(w), float(d))
        for d in reversed(VF_NAMED_WIDTHS)
        for w in VF_NAMED_WEIGHTS
    ]
    if actual_fvar_coords != expected_fvar_coords:
        errors.append(
            f"[{family_ps}] fvar named instances mismatch: got {len(actual_fvar_coords)} "
            f"({actual_fvar_coords[:5]}), expected {len(expected_fvar_coords)} "
            f"(VF_NAMED_WIDTHS={VF_NAMED_WIDTHS} x VF_NAMED_WEIGHTS={VF_NAMED_WEIGHTS})"
        )
        if bail:
            return False
    else:
        print(
            f"  [OK] fvar contains {len(actual_fvar_coords)} named instances "
            f"({len(VF_NAMED_WIDTHS)} widths x {len(VF_NAMED_WEIGHTS)} weights)"
        )

    stat_tbl = o_font["STAT"].table
    axis_tags = [ax.AxisTag for ax in stat_tbl.DesignAxisRecord.Axis]
    wght_axis_idx = axis_tags.index("wght") if "wght" in axis_tags else -1
    wdth_axis_idx = axis_tags.index("wdth") if "wdth" in axis_tags else -1
    wght_400_av = None
    wght_700_av = None
    wdth_100_av = None
    stat_wght_vals: list[float] = []
    stat_wdth_vals: list[float] = []
    for ax in stat_tbl.DesignAxisRecord.Axis:
        used_name_ids.add(ax.AxisNameID)
    av_list = (
        stat_tbl.AxisValueArray.AxisValue if stat_tbl.AxisValueArray is not None else []
    )
    for av in av_list:
        used_name_ids.add(av.ValueNameID)
        ax_idx = getattr(av, "AxisIndex", None)
        val = round(float(getattr(av, "Value", -1.0)), 4)
        if ax_idx == wght_axis_idx:
            stat_wght_vals.append(val)
            if abs(val - 400.0) < 1e-4:
                wght_400_av = av
            elif abs(val - 700.0) < 1e-4:
                wght_700_av = av
        elif ax_idx == wdth_axis_idx:
            stat_wdth_vals.append(val)
            if abs(val - 100.0) < 1e-4:
                wdth_100_av = av
    used_name_ids.add(stat_tbl.ElidedFallbackNameID)

    stat_start = len(errors)
    expected_stat_wght = [float(w) for w in VF_NAMED_WEIGHTS]
    if stat_wght_vals != expected_stat_wght:
        errors.append(
            f"[{family_ps}] STAT wght AxisValues must match VF_NAMED_WEIGHTS {expected_stat_wght}, got {stat_wght_vals}"
        )
        if bail:
            return False
    expected_stat_wdth = [float(d) for d in VF_NAMED_WIDTHS]
    if stat_wdth_vals != expected_stat_wdth:
        errors.append(
            f"[{family_ps}] STAT wdth AxisValues must match VF_NAMED_WIDTHS {expected_stat_wdth}, got {stat_wdth_vals}"
        )
        if bail:
            return False
    if wdth_100_av is None or (wdth_100_av.Flags & 0x2) == 0:
        errors.append(
            f"[{family_ps}] STAT wdth=100 must have Flags=0x2, got {wdth_100_av}"
        )
        if bail:
            return False
    if (
        wght_400_av is None
        or wght_400_av.Format != 3
        or abs(float(getattr(wght_400_av, "LinkedValue", -1.0)) - 700.0) > 1e-4
        or (wght_400_av.Flags & 0x2) == 0
    ):
        errors.append(
            f"[{family_ps}] STAT wght=400 must be Format 3 with LinkedValue=700.0 and Flags=0x2, got {wght_400_av}"
        )
        if bail:
            return False
    if (
        wght_700_av is None
        or wght_700_av.Format != 1
        or hasattr(wght_700_av, "LinkedValue")
    ):
        errors.append(
            f"[{family_ps}] STAT wght=700 must be Format 1 without LinkedValue, got {wght_700_av}"
        )
        if bail:
            return False
    if len(errors) == stat_start:
        print(
            "  [OK] STAT AxisValues, wght=400 Format 3 (linkedValue=700.0, flags=0x2) & wght=700 Format 1 verified"
        )

    unreferenced = sorted(
        {
            n.nameID
            for n in o_font["name"].names
            if n.nameID >= 256 and n.nameID not in used_name_ids
        }
    )
    if unreferenced:
        errors.append(f"[{family_ps}] Unreferenced nameIDs >= 256: {unreferenced}")
        if bail:
            return False
    else:
        print("  [OK] All nameIDs >= 256 are referenced by fvar or STAT")

    missing_otl = [t for t in ("GDEF", "GPOS") if t not in o_font]
    if missing_otl:
        for req_otl in missing_otl:
            errors.append(f"[{family_ps}] Missing {req_otl} table")
        return not bail

    gdef_tbl = o_font["GDEF"].table
    var_store = getattr(gdef_tbl, "VarStore", None)
    var_regions = getattr(var_store, "VarRegionList", None)
    axis_count = getattr(var_regions, "RegionAxisCount", 0)
    region_list = getattr(var_regions, "Region", None) or []
    gdef_ok = (
        gdef_tbl.Version == 0x00010003
        and var_store is not None
        and axis_count == 2
        and len(region_list) >= 2
    )
    if not gdef_ok:
        errors.append(
            f"[{family_ps}] GDEF must be Version 0x00010003 with 2-axis VarStore, "
            f"got version={hex(gdef_tbl.Version)}, axes={axis_count}, regions={len(region_list)}"
        )
        if bail:
            return False

    gpos_tbl = o_font["GPOS"].table
    feat_tags = {fr.FeatureTag for fr in gpos_tbl.FeatureList.FeatureRecord}
    if feat_tags != HORIZONTAL_GPOS_FEATURES:
        errors.append(
            f"[{family_ps}] Unexpected GPOS features: got {sorted(feat_tags)}, expected {sorted(HORIZONTAL_GPOS_FEATURES)}"
        )
        if bail:
            return False

    try:
        feature_lookups = resolve_horizontal_feature_lookups(gpos_tbl)
    except ValueError as exc:
        errors.append(f"[{family_ps}] Invalid GPOS lookup layout: {exc}")
        return not bail

    halt_ok = True
    if gdef_ok and "hmtx" in o_font and "fvar" in o_font and feature_lookups["halt"]:
        wdth_axes = [a for a in o_font["fvar"].axes if a.axisTag == "wdth"]
        if wdth_axes:
            min_wdth = float(wdth_axes[0].minValue)
            def_wdth = float(wdth_axes[0].defaultValue)
            wdth_ratio = min_wdth / def_wdth
            gs100 = o_font.getGlyphSet(
                location={"wght": 400.0, "wdth": def_wdth}, normalized=False
            )
            gs70 = o_font.getGlyphSet(
                location={"wght": 400.0, "wdth": min_wdth}, normalized=False
            )
            vsi70 = VarStoreInstancer(var_store, o_font["fvar"].axes, gs70.location)
            bad_halt: list[str] = []
            for li in feature_lookups["halt"]:
                for st_raw in gpos_tbl.LookupList.Lookup[li].SubTable:
                    st = getattr(st_raw, "ExtSubTable", st_raw)
                    pairs = (
                        zip(st.Coverage.glyphs, st.Value, strict=True)
                        if st.Format == 2
                        else ((g, st.Value) for g in st.Coverage.glyphs)
                    )
                    for g, vr in pairs:
                        if g not in gs100 or g not in gs70:
                            bad_halt.append(f"{g} (missing from hmtx)")
                            continue
                        xa100 = int(getattr(vr, "XAdvance", 0) or 0)
                        dev = getattr(vr, "XAdvDevice", None)
                        xa70 = xa100
                        if dev is not None and getattr(dev, "DeltaFormat", 0) == 0x8000:
                            var_idx = (dev.StartSize << 16) + dev.EndSize
                            xa70 += round(vsi70[var_idx])
                        exp_adv70 = round((round(gs100[g].width) + xa100) * wdth_ratio)
                        got_adv70 = round(gs70[g].width) + xa70
                        if abs(got_adv70 - exp_adv70) > 1:
                            bad_halt.append(
                                f"{g} (got {got_adv70}, expected {exp_adv70})"
                            )
            if bad_halt:
                halt_ok = False
                errors.append(
                    f"[{family_ps}] GPOS halt wdth={min_wdth:g} advance mismatch on "
                    f"{len(bad_halt)} glyphs: {format_capped_glyph_items(bad_halt)}"
                )
                if bail:
                    return False

    if gdef_ok and halt_ok:
        print(
            f"  [OK] 2-axis GDEF.VarStore ({len(region_list)} regions) & GPOS ({sorted(feat_tags)}) verified"
        )
    return True


def _check_gdi_naming_matrix(
    region: RegionConfig,
    style: StyleConfig,
    family_ps: str,
    errors: list[str],
    bail: bool,
) -> bool:
    base_family_en, _, _ = style.family_names(region)
    matrix_long: list[tuple[int, int, str, int]] = []
    matrix_trunc: dict[tuple[str, str], list[tuple[int, int]]] = {}
    matrix_prefixes: dict[int, set[str]] = {}
    for d_val, (w_en, w_short, _) in WIDTH_META.items():
        for w_val, (wt_en, _, _, is_bold_ribbi) in WEIGHT_META.items():
            is_ribbi = is_bold_ribbi or wt_en == "Regular"
            n1 = format_gdi_legacy_family(
                base_family_en, w_en, w_short, wt_en, is_ribbi
            )
            n2 = wt_en if is_ribbi else "Regular"
            if len(n1) > 31:
                matrix_long.append((d_val, w_val, n1, len(n1)))
            matrix_trunc.setdefault((n1[:31].rstrip(), n2), []).append((d_val, w_val))
            if not is_ribbi:
                matrix_prefixes.setdefault(d_val, set()).add(n1.rsplit(" ", 1)[0])
    matrix_collisions = [(k, v) for k, v in matrix_trunc.items() if len(v) > 1]
    matrix_inconsistent = {
        d: sorted(v) for d, v in matrix_prefixes.items() if len(v) > 1
    }
    if matrix_long:
        errors.append(
            f"[{family_ps}] WIDTH_META x WEIGHT_META has {len(matrix_long)} GDI nameID 1 > 31 chars: {matrix_long[:5]}"
        )
        if bail:
            return False
    if matrix_collisions:
        errors.append(
            f"[{family_ps}] WIDTH_META x WEIGHT_META GDI 31-char truncation collisions: {matrix_collisions[:5]}"
        )
        if bail:
            return False
    if matrix_inconsistent:
        errors.append(
            f"[{family_ps}] WIDTH_META x WEIGHT_META inconsistent non-RIBBI prefixes: {matrix_inconsistent}"
        )
        if bail:
            return False
    return True


def _check_wdth100_advance_widths(
    family_ps: str,
    u_font: TTFont,
    o_font: TTFont,
    o_gs_def,
    glyph_pairs: list[tuple[str, str]],
    g2c: dict[str, int],
    test_weights: tuple[int, ...],
    errors: list[str],
    bail: bool,
) -> dict[int, float] | None:
    adv_max_by_weight: dict[int, float] = {}
    for w in test_weights:
        ug = u_font.getGlyphSet(location={"wght": float(w)}, normalized=False)
        og = (
            o_gs_def
            if w == 400
            else o_font.getGlyphSet(
                location={"wght": float(w), "wdth": 100.0}, normalized=False
            )
        )
        bad_adv: list[tuple[float, str, int]] = []
        max_adv_diff = 0.0
        for u_g, o_g in glyph_pairs:
            d = abs(ug[u_g].width - og[o_g].width)
            max_adv_diff = max(max_adv_diff, d)
            if d > 0.5:
                bad_adv.append((d, o_g, g2c.get(o_g, 0)))
        adv_max_by_weight[w] = max_adv_diff
        if bad_adv:
            bad_adv.sort(key=lambda x: (-x[0], x[1]))
            formatted = [
                f"{g} (U+{cp:04X}: {d:.2f})" if cp else f"{g} ({d:.2f})"
                for d, g, cp in bad_adv
            ]
            errors.append(
                f"[{family_ps}] wght={w} wdth=100: {len(bad_adv)} glyphs exceed 0.5 UPM advance diff "
                f"(max={max_adv_diff:.2f}): {format_capped_glyph_items(formatted)}"
            )
            if bail:
                return None
    return adv_max_by_weight


def _check_area_fidelity(
    family_ps: str,
    test_weights: tuple[int, ...],
    adv_max_by_weight: dict[int, float],
    pool_res: GlyphPoolResult,
    g2c: dict[str, int],
    max_mean_shift: float,
    errors: list[str],
    bail: bool,
) -> bool:
    start_errors = len(errors)
    for w in test_weights:
        if w not in pool_res.area_results:
            errors.append(
                f"[{family_ps}] wght={w} area check results missing from worker output"
            )
            if bail:
                return False
            continue
        max_adv_diff = adv_max_by_weight[w]
        w_res = pool_res.area_results[w]
        if len(w_res) != len(pool_res.non_empty_glyphs):
            errors.append(
                f"[{family_ps}] wght={w} area check count mismatch: got {len(w_res)}, expected {len(pool_res.non_empty_glyphs)}"
            )
            if bail:
                return False
            continue

        worst_shift, worst_diff, worst_g = 0.0, 0.0, ""
        worst_gap_shift, worst_gap_diff, worst_gap_g = 0.0, 0.0, ""
        bad_shift: list[tuple[float, float, str]] = []
        bad_gap: list[tuple[float, float, str]] = []
        for mean_shift, diff, o_g, is_gap in w_res:
            if mean_shift > worst_shift:
                worst_shift, worst_diff, worst_g = mean_shift, diff, o_g
            if mean_shift > max_mean_shift:
                bad_shift.append((mean_shift, diff, o_g))
            if is_gap:
                if mean_shift > worst_gap_shift:
                    worst_gap_shift, worst_gap_diff, worst_gap_g = mean_shift, diff, o_g
                if mean_shift > max_mean_shift:
                    bad_gap.append((mean_shift, diff, o_g))

        if bad_gap:
            bad_gap.sort(key=lambda x: (-x[0], x[2]))
            fmt_gap = [
                f"{g} (U+{g2c[g]:04X}: {ms:.3f} UPM)"
                if g in g2c
                else f"{g} ({ms:.3f} UPM)"
                for ms, _, g in bad_gap
            ]
            errors.append(
                f"[{family_ps}] wght={w} wdth=100: {len(bad_gap)}/{len(pool_res.closing_gap_glyphs)} closing-gap glyphs "
                f"exceed {max_mean_shift:.2f} UPM mean shift (worst: {worst_gap_g} = {worst_gap_shift:.3f} UPM, "
                f"area diff={worst_gap_diff:.0f} UPM^2): {format_capped_glyph_items(fmt_gap)}"
            )
            if bail:
                return False
        if bad_shift:
            bad_shift.sort(key=lambda x: (-x[0], x[2]))
            fmt_shift = [
                f"{g} (U+{g2c[g]:04X}: {ms:.3f} UPM)"
                if g in g2c
                else f"{g} ({ms:.3f} UPM)"
                for ms, _, g in bad_shift
            ]
            errors.append(
                f"[{family_ps}] wght={w} wdth=100: {len(bad_shift)} glyphs exceed "
                f"{max_mean_shift:.2f} UPM mean shift (worst: {worst_g} = {worst_shift:.3f} UPM, "
                f"area diff={worst_diff:.0f} UPM^2): {format_capped_glyph_items(fmt_shift)}"
            )
            if bail:
                return False
        if not bad_gap and not bad_shift:
            print(
                f"  [OK] wght={w:3d} wdth=100: max adv diff={max_adv_diff:.2f} UPM, "
                f"closing-gap max shift={worst_gap_shift:.3f} UPM ({worst_gap_g}, {worst_gap_diff:.0f} UPM^2), "
                f"overall max shift={worst_shift:.3f} UPM ({worst_g}, {worst_diff:.0f} UPM^2)"
            )
    return len(errors) == start_errors


def _check_kanji_sidebearings(
    style: StyleConfig,
    family_ps: str,
    kanji_glyphs: list[str],
    all_kanji_sums: list[list[float]],
    errors: list[str],
    bail: bool,
) -> bool:
    min_sb_floor = style.condensation.cjk_min_sb_sum - 1.5
    print(
        f"  [INFO] CJK Unified Ideographs ({len(kanji_glyphs)} glyphs) lsb+rsb summary:"
    )
    loc_idx = 0
    sums_at_100: dict[int, np.ndarray] = {}
    for wdth in reversed(VF_NAMED_WIDTHS):
        parts: list[str] = []
        for wght in (400, 700, 900):
            sums = all_kanji_sums[loc_idx]
            loc_idx += 1
            if len(sums) != len(kanji_glyphs):
                errors.append(
                    f"[{family_ps}] wdth={wdth} wght={wght}: CJK sidebearing sample count ({len(sums)}) != expected ({len(kanji_glyphs)})"
                )
                if bail:
                    return False
            arr = np.array(sums, dtype=np.float64)
            if wdth == 100:
                sums_at_100[wght] = arr
            neg_count = int(np.sum(arr < 0))
            min_val = float(np.min(arr)) if len(arr) > 0 else 0.0
            if wdth < 100:
                if wght in sums_at_100:
                    t_cond = (100.0 - float(wdth)) / 30.0
                    floor_arr = np.minimum(
                        0.0,
                        (1.0 - t_cond) * sums_at_100[wght] + t_cond * min_sb_floor,
                    )
                    bad_neg = int(np.sum(arr < floor_arr))
                else:
                    bad_neg = neg_count
                if bad_neg > 0:
                    errors.append(
                        f"[{family_ps}] wdth={wdth} wght={wght}: {bad_neg} CJK glyphs have negative lsb+rsb below interpolation floor (min={min_val:.1f})"
                    )
                    if bail:
                        return False
            if wdth == 70 and min_val < min_sb_floor:
                errors.append(
                    f"[{family_ps}] wdth=70 wght={wght}: CJK min(lsb+rsb)={min_val:.2f} UPM < floor {min_sb_floor:.1f} UPM"
                )
                if bail:
                    return False
            parts.append(
                f"w{wght}: med={np.median(arr):5.1f}, min={min_val:5.1f}, <0={100.0 * np.mean(arr < 0):4.1f}%"
            )
        print(f"    wdth={wdth:3d} | " + " | ".join(parts))
    return True


def _check_condensed_kana_and_latin_spacing(
    style: StyleConfig,
    family_ps: str,
    o_font: TTFont,
    o_gs_def,
    o_cmap: dict[int, str],
    errors: list[str],
    bail: bool,
) -> bool:
    params = style.condensation
    gs70_400 = o_font.getGlyphSet(
        location={"wght": 400.0, "wdth": 70.0}, normalized=False
    )
    gs70_900 = o_font.getGlyphSet(
        location={"wght": 900.0, "wdth": 70.0}, normalized=False
    )
    kana_sb_floor = 2.0 * params.kana_min_sb - 1.5
    kana_advs: list[float] = []
    kana_min_sb = float("inf")
    bad_kana: list[str] = []

    for cp, g in sorted(o_cmap.items()):
        if not is_fullwidth_kana(cp) or o_gs_def[g].width != 1000:
            continue
        w400 = float(gs70_400[g].width)
        w900 = float(gs70_900[g].width)
        kana_advs.append(w400)
        if w400 > 700.5 or w900 > 700.5:
            bad_kana.append(f"{g} (U+{cp:04X}: adv={w400:.0f}/{w900:.0f})")
        for wght, gs in ((400, gs70_400), (900, gs70_900)):
            b = glyph_bounds(gs, g)
            if b:
                sb_sum = b[0] + gs[g].width - b[2]
                kana_min_sb = min(kana_min_sb, sb_sum)
                if sb_sum < kana_sb_floor:
                    bad_kana.append(f"{g} (U+{cp:04X} w{wght}: sb={sb_sum:.1f})")

    kana_ok = not bad_kana and bool(kana_advs) and min(kana_advs) < 600.0
    if not kana_ok:
        errors.append(
            f"[{family_ps}] wdth=70 kana spacing check failed (adv={min(kana_advs, default=0):.0f}-{max(kana_advs, default=0):.0f}, "
            f"min_sb={kana_min_sb:.1f}): {format_capped_glyph_items(bad_kana)}"
        )
        if bail:
            return False

    bad_latin: list[str] = []
    for cp in (*range(0x41, 0x5B), *range(0x61, 0x7B)):
        g = o_cmap.get(cp)
        if not g:
            continue
        b100 = glyph_bounds(o_gs_def, g)
        b70 = glyph_bounds(gs70_400, g)
        if b100 and b70:
            l100, r100 = b100[0], o_gs_def[g].width - b100[2]
            l70, r70 = b70[0], gs70_400[g].width - b70[2]
            if (l100 > 5.0 and l70 > round(params.prop_sb_scale * l100) + 1.5) or (
                r100 > 5.0 and r70 > round(params.prop_sb_scale * r100) + 1.5
            ):
                bad_latin.append(
                    f"{chr(cp)} (L:{l100:.0f}->{l70:.0f}, R:{r100:.0f}->{r70:.0f})"
                )

    space_g = o_cmap.get(0x20)
    if space_g:
        exp_sp = round(params.empty_prop_adv_ratio * o_gs_def[space_g].width)
        got_sp = gs70_400[space_g].width
        if abs(got_sp - exp_sp) > 1.0:
            bad_latin.append(f"U+0020 (adv={got_sp:.0f}, expected={exp_sp})")

    if bad_latin:
        errors.append(
            f"[{family_ps}] wdth=70 proportional Latin spacing check failed: {format_capped_glyph_items(bad_latin)}"
        )
        if bail:
            return False

    if not kana_ok or bad_latin:
        return False

    print(
        f"  [OK] Condensed kana ({len(kana_advs)} glyphs, adv={min(kana_advs):.0f}-{max(kana_advs):.0f} UPM, "
        f"min lsb+rsb={kana_min_sb:.1f} UPM) & Latin proportional spacing verified"
    )
    return True


def verify_style(
    region: RegionConfig,
    style: StyleConfig,
    sources_dir: Path,
    dist_dir: Path,
    check_static: bool = True,
    max_mean_shift: float = 0.50,
    static_manifest: list[dict[str, str | int]] | None = None,
    expected_wdth: list[int] | None = None,
    expected_wght: list[int] | None = None,
    workers: int | None = None,
    bail: bool = False,
) -> list[str]:
    ensure_supported_region(region)
    _, family_ps, _ = style.family_names(region)
    src_path = style.source_path(sources_dir, region)
    vf_path = dist_dir / region.key / "variable" / f"{family_ps}-VF.ttf"
    errors: list[str] = []

    print(f"\n=== Verifying {family_ps} ({region.code} / {style.label_en}) ===")
    if not src_path.exists():
        return [f"Missing upstream source font: {src_path}"]
    verify_source_sha256(src_path, style, region)
    if not vf_path.exists():
        return [f"Missing built Variable Font: {vf_path}"]

    u_font = TTFont(src_path)
    o_font = TTFont(vf_path)

    cmap_res = _check_cmap_and_glyph_order(family_ps, u_font, o_font, errors, bail)
    if cmap_res is None:
        return errors
    o_cmap, glyph_pairs, g2c = cmap_res

    if not _check_opentype_table_invariants(family_ps, o_font, errors, bail):
        return errors
    if not _check_gdi_naming_matrix(region, style, family_ps, errors, bail):
        return errors

    if check_static:
        static_errs = verify_static_fonts(
            region=region,
            style=style,
            dist_dir=dist_dir,
            static_manifest=static_manifest,
            expected_wdth=expected_wdth,
            expected_wght=expected_wght,
            bail=bail,
        )
        errors.extend(static_errs)
        if static_errs and bail:
            return errors

    o_gs_def = o_font.getGlyphSet()
    test_weights = (250, 300, 350, 400, 500, 600, 700, 900)
    adv_max_by_weight = _check_wdth100_advance_widths(
        family_ps,
        u_font,
        o_font,
        o_gs_def,
        glyph_pairs,
        g2c,
        test_weights,
        errors,
        bail,
    )
    if adv_max_by_weight is None:
        return errors

    kanji_glyphs = sorted({g for cp, g in o_cmap.items() if 0x4E00 <= cp <= 0x9FFF})
    kanji_set = set(kanji_glyphs)
    items = [(u_g, o_g, g2c.get(o_g, 0), o_g in kanji_set) for u_g, o_g in glyph_pairs]

    n_workers = workers if workers is not None else default_worker_count()
    if n_workers < 1:
        raise ValueError(f"workers must be >= 1, got {n_workers}")
    pool_res = run_glyph_verification_pool(
        src_path, vf_path, items, n_workers, area_check_weights=test_weights
    )

    if pool_res.processed_pairs != len(glyph_pairs):
        errors.append(
            f"[{family_ps}] Worker chunk aggregation mismatch: processed {pool_res.processed_pairs}/{len(glyph_pairs)} glyphs"
        )
        if bail:
            return errors

    if pool_res.lost_outlines:
        formatted_lost = [
            f"{g} (U+{g2c[g]:04X})" if g in g2c else g for g in pool_res.lost_outlines
        ]
        errors.append(
            f"[{family_ps}] {len(pool_res.lost_outlines)} glyphs lost outlines: "
            f"{format_capped_glyph_items(formatted_lost)}"
        )
        if bail:
            return errors
    else:
        print(
            f"  [OK] Zero lost outlines ({len(pool_res.non_empty_glyphs)} non-empty glyphs)"
        )

    non_empty = pool_res.non_empty_glyphs
    sample_glyphs = non_empty[:: max(1, len(non_empty) // 400)][:400]
    ccw_glyphs = [g for g in sample_glyphs if glyph_area(o_gs_def, g) > 0]
    if ccw_glyphs:
        errors.append(
            f"[{family_ps}] Expected TrueType clockwise contours (area < 0), "
            f"but {len(ccw_glyphs)}/{len(sample_glyphs)} sampled glyphs have positive (CCW) area: "
            f"{format_capped_glyph_items(ccw_glyphs)}"
        )
        if bail:
            return errors
    else:
        print(
            f"  [OK] TrueType clockwise contour direction verified ({len(sample_glyphs)} sampled glyphs)"
        )

    if (
        not _check_area_fidelity(
            family_ps,
            test_weights,
            adv_max_by_weight,
            pool_res,
            g2c,
            max_mean_shift,
            errors,
            bail,
        )
        and bail
    ):
        return errors

    if pool_res.lost_contact:
        errors.append(
            f"[{family_ps}] {len(pool_res.lost_contact)}/{pool_res.touch_count} cell-edge glyphs lost contact at wdth=70: "
            f"{format_capped_glyph_items(pool_res.lost_contact)}"
        )
        if bail:
            return errors
    else:
        print(
            f"  [OK] Cell-edge contact preserved at wdth=70 ({pool_res.touch_count} touching full-width glyphs)"
        )

    if not _check_kanji_sidebearings(
        style, family_ps, kanji_glyphs, pool_res.all_kanji_sums, errors, bail
    ):
        return errors

    if (
        not _check_condensed_kana_and_latin_spacing(
            style, family_ps, o_font, o_gs_def, o_cmap, errors, bail
        )
        and bail
    ):
        return errors

    errors.extend(verify_pipeline_contracts(region, style, vf_path))
    return errors


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Verify GenSou Fonts Variable and Static builds against upstream Source Han OTFs.",
        suggest_on_error=True,
    )
    parser.add_argument(
        "--region",
        default="jp",
        help="Target supported region(s), comma-separated or 'all' (default: jp)",
    )
    parser.add_argument(
        "--style",
        choices=[*STYLES.keys(), "all"],
        default="all",
        help="Target style(s) (default: all)",
    )
    parser.add_argument(
        "--sources-dir",
        type=Path,
        default=Path("sources"),
        help="Upstream OTF directory (default: sources)",
    )
    parser.add_argument(
        "--dist-dir",
        type=Path,
        default=Path("dist"),
        help="Built font directory (default: dist)",
    )
    parser.add_argument(
        "--wdth",
        default=",".join(map(str, DEFAULT_STATIC_WIDTHS)),
        help="Expected static widths (default: 70,75,80,88)",
    )
    parser.add_argument(
        "--wght",
        default=",".join(map(str, DEFAULT_STATIC_WEIGHTS)),
        help="Expected static weights (default: 400,500,700,900)",
    )
    parser.add_argument(
        "--bail",
        action="store_true",
        help="Stop immediately on the first failing check or font",
    )
    parser.add_argument(
        "--no-static-check", action="store_true", help="Skip static font checks"
    )
    args = parser.parse_args()

    try:
        region_keys = parse_region_tokens(args.region)
        wdth_list = parse_int_tokens(args.wdth, "--wdth")
        wght_list = parse_int_tokens(args.wght, "--wght")
    except ValueError as exc:
        parser.error(str(exc))

    style_keys = list(STYLES.keys()) if args.style == "all" else [args.style]

    all_errors: list[str] = []
    for r_key in region_keys:
        region = REGIONS[r_key]
        for s_key in style_keys:
            style = STYLES[s_key]
            errs = verify_style(
                region=region,
                style=style,
                sources_dir=args.sources_dir,
                dist_dir=args.dist_dir,
                check_static=not args.no_static_check,
                expected_wdth=wdth_list,
                expected_wght=wght_list,
                bail=args.bail,
            )
            all_errors.extend(errs)
            if errs and args.bail:
                break
        if all_errors and args.bail:
            break

    if all_errors:
        print(f"\n[FAIL] Verification found {len(all_errors)} issue(s):")
        for e in all_errors:
            print(f"  - {e}")
        sys.exit(1)
    print("\n[PASS] All verification checks passed!")


if __name__ == "__main__":
    main()
