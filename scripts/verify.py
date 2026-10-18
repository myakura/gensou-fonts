#!/usr/bin/env python3
"""
Regression and quality verification suite for GenSou Font Variable and Static builds.

Checks:
1. Glyph coverage & cmap parity against upstream Source Han Variable OTFs
   (accounting for U+553E restored from cmap Format 14 in Sans JP).
2. Zero lost outlines (every upstream glyph with contours has contours in output).
3. `wdth=100` fidelity across weights (250, 300, 350, 400, 500, 600, 700, 900):
   - Advance width difference <= 0.5 UPM across all glyphs.
   - Perimeter-normalized area difference (`||area_u| - |area_o|| / perimeter`) <= 0.50 UPM
     across all glyphs at wght = 250, 400, 700, 900 without weight-specific exceptions (#1).
4. TrueType contour winding direction (clockwise outer contours -> negative AreaPen area).
5. Cell-edge contact preservation at `wdth=70` for full-width glyphs that touch
   the cell boundary (`|lsb| <= 2` or `|rsb| <= 2`) at `wdth=100` (#4).
6. OpenType table invariants (`fvar`, `avar` required -1/0/1 mappings, `STAT`,
   no unreferenced `nameID >= 256`).
7. Static font GDI `nameID 1` length <= 31 chars, zero 31-char truncation collisions,
   and consistent non-RIBBI width abbreviations per width (#5).
8. CJK sidebearing (`lsb + rsb`) distribution across all named widths (`100, 88, 80, 75, 70`)
   and minimum floor verification (`>= 19.0 UPM` at `wdth=70`) (#3).

Usage:
  python scripts/verify.py --region jp --style all
"""

import argparse
from pathlib import Path
import sys
import numpy as np
from fontTools.ttLib import TTFont
from fontTools.pens.areaPen import AreaPen
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.perimeterPen import PerimeterPen
from fontTools.pens.recordingPen import RecordingPen

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import (
    REGIONS,
    STYLES,
    VF_NAMED_WIDTHS,
    WIDTH_META,
    WEIGHT_META,
    RegionConfig,
    StyleConfig,
)
from build_vf import patch_unmapped_uvs_base_chars
from export_static import format_gdi_legacy_family


def glyph_area(glyph_set, gname: str) -> float:
    pen = AreaPen(glyph_set)
    glyph_set[gname].draw(pen)
    return float(pen.value)


def glyph_perimeter(glyph_set, gname: str) -> float:
    pen = PerimeterPen(glyph_set)
    glyph_set[gname].draw(pen)
    return float(pen.value)


def glyph_bounds(glyph_set, gname: str) -> tuple[float, float, float, float] | None:
    pen = BoundsPen(glyph_set)
    glyph_set[gname].draw(pen)
    return pen.bounds


def verify_style(
    region: RegionConfig,
    style: StyleConfig,
    sources_dir: Path,
    dist_dir: Path,
    check_clockwise: bool = True,
    check_edge_contact: bool = True,
    check_static: bool = True,
    max_mean_shift: float = 0.50,
) -> list[str]:
    errors: list[str] = []
    _, family_ps, _ = style.family_names(region)
    src_path = style.source_path(sources_dir, region)
    vf_path = dist_dir / region.key / "variable" / f"{family_ps}-VF.ttf"

    print(f"\n=== Verifying {family_ps} ({region.code} / {style.label_en}) ===")
    if not src_path.exists():
        errors.append(f"Missing upstream source font: {src_path}")
        return errors
    if not vf_path.exists():
        errors.append(f"Missing built Variable Font: {vf_path}")
        return errors

    u_font = TTFont(src_path)
    o_font = TTFont(vf_path)

    # 1. cmap & glyph count parity
    u_cmap = patch_unmapped_uvs_base_chars(TTFont(src_path))
    o_cmap = dict(o_font.getBestCmap())
    if set(u_cmap.keys()) != set(o_cmap.keys()):
        missing_cps = set(u_cmap.keys()) - set(o_cmap.keys())
        extra_cps = set(o_cmap.keys()) - set(u_cmap.keys())
        errors.append(
            f"[{family_ps}] cmap mismatch: missing={len(missing_cps)}, extra={len(extra_cps)}"
        )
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
    u_order = [g for g in u_font.getGlyphOrder() if g in u_to_o_gname]
    glyph_pairs = [(u_g, u_to_o_gname[u_g]) for u_g in u_order]

    # 2. Lost outlines check, #1 closing-gap candidates, & contour direction sample
    u_gs250 = u_font.getGlyphSet()
    u_gs900 = u_font.getGlyphSet(location={"wght": 900.0}, normalized=False)
    o_gs_def = o_font.getGlyphSet()
    lost_outlines: list[str] = []
    non_empty_glyphs: list[str] = []
    non_empty_pairs: list[tuple[str, str]] = []
    closing_gap_glyphs: set[str] = set()

    def contour_gaps(gs, g: str) -> list[float]:
        rp = RecordingPen()
        gs[g].draw(rp)
        res: list[float] = []
        start_pt = None
        last_pt = None
        for op, args in rp.value:
            if op == "moveTo":
                start_pt = args[0]
            elif args:
                last_pt = args[-1]
            else:
                if start_pt is not None and last_pt is not None:
                    res.append(max(abs(last_pt[0] - start_pt[0]), abs(last_pt[1] - start_pt[1])))
                start_pt = None
        return res

    for u_gname, o_gname in glyph_pairs:
        gaps250 = contour_gaps(u_gs250, u_gname)
        has_o = o_font["glyf"][o_gname].numberOfContours > 0
        if gaps250 and not has_o:
            lost_outlines.append(o_gname)
        if has_o:
            non_empty_glyphs.append(o_gname)
            non_empty_pairs.append((u_gname, o_gname))
            gaps900 = contour_gaps(u_gs900, u_gname)
            for d250, d900 in zip(gaps250, gaps900):
                if d250 <= 4.0 and d900 > 4.0:
                    closing_gap_glyphs.add(o_gname)
                    break

    if lost_outlines:
        errors.append(f"[{family_ps}] {len(lost_outlines)} glyphs lost outlines: {lost_outlines[:10]}")
    else:
        print(f"  [OK] Zero lost outlines ({len(non_empty_glyphs)} non-empty glyphs)")

    if check_clockwise:
        sample_glyphs = non_empty_glyphs[:: max(1, len(non_empty_glyphs) // 400)][:400]
        ccw_count = sum(1 for g in sample_glyphs if glyph_area(o_gs_def, g) > 0)
        if ccw_count > 0:
            errors.append(
                f"[{family_ps}] Expected TrueType clockwise contours (area < 0), "
                f"but {ccw_count}/{len(sample_glyphs)} sampled glyphs have positive (CCW) area"
            )
        else:
            print(f"  [OK] TrueType clockwise contour direction verified ({len(sample_glyphs)} sampled glyphs)")

    # 3. wdth=100 advance width and perimeter-normalized area fidelity across weights
    test_weights = (250, 300, 350, 400, 500, 600, 700, 900)
    area_check_weights = {250, 400, 700, 900}
    for w in test_weights:
        ug = u_font.getGlyphSet(location={"wght": float(w)}, normalized=False)
        og = o_font.getGlyphSet(location={"wght": float(w), "wdth": 100.0}, normalized=False)
        adv_diffs = [abs(ug[u_g].width - og[o_g].width) for u_g, o_g in glyph_pairs]
        max_adv_diff = max(adv_diffs)
        bad_adv = sum(1 for d in adv_diffs if d > 0.5)
        if bad_adv > 0:
            errors.append(
                f"[{family_ps}] wght={w} wdth=100: {bad_adv} glyphs exceed 0.5 UPM advance diff (max={max_adv_diff:.2f})"
            )

        if w in area_check_weights:
            worst_shift = 0.0
            worst_area_diff = 0.0
            worst_gname = ""
            worst_gap_shift = 0.0
            worst_gap_diff = 0.0
            worst_gap_gname = ""
            bad_shift_count = 0
            bad_gap_count = 0
            for u_g, o_g in non_empty_pairs:
                au = glyph_area(ug, u_g)
                ao = glyph_area(og, o_g)
                diff = abs(abs(au) - abs(ao))
                is_gap = o_g in closing_gap_glyphs
                if diff > 10.0 or is_gap:
                    perim = max(glyph_perimeter(ug, u_g), 1.0)
                    mean_shift = diff / perim
                else:
                    mean_shift = 0.0
                if mean_shift > worst_shift:
                    worst_shift = mean_shift
                    worst_area_diff = diff
                    worst_gname = o_g
                if mean_shift > max_mean_shift:
                    bad_shift_count += 1
                if is_gap:
                    if mean_shift > worst_gap_shift:
                        worst_gap_shift = mean_shift
                        worst_gap_diff = diff
                        worst_gap_gname = o_g
                    if mean_shift > max_mean_shift:
                        bad_gap_count += 1
            if bad_gap_count > 0:
                errors.append(
                    f"[{family_ps}] wght={w} wdth=100: {bad_gap_count}/{len(closing_gap_glyphs)} closing-gap glyphs "
                    f"exceed {max_mean_shift:.2f} UPM mean shift (worst: {worst_gap_gname} = {worst_gap_shift:.3f} UPM, "
                    f"area diff={worst_gap_diff:.0f} UPM^2)"
                )
            if bad_shift_count > 0:
                errors.append(
                    f"[{family_ps}] wght={w} wdth=100: {bad_shift_count} glyphs exceed "
                    f"{max_mean_shift:.2f} UPM mean shift (worst: {worst_gname} = {worst_shift:.3f} UPM, "
                    f"area diff={worst_area_diff:.0f} UPM^2)"
                )
            if bad_gap_count == 0 and bad_shift_count == 0:
                print(
                    f"  [OK] wght={w:3d} wdth=100: max adv diff={max_adv_diff:.2f} UPM, "
                    f"closing-gap max shift={worst_gap_shift:.3f} UPM ({worst_gap_gname}, {worst_gap_diff:.0f} UPM^2), "
                    f"overall max shift={worst_shift:.3f} UPM ({worst_gname}, {worst_area_diff:.0f} UPM^2)"
                )

    # 4. Cell-edge contact at wdth=70 (#4)
    if check_edge_contact:
        g2c = {g: cp for cp, g in sorted(o_cmap.items(), reverse=True)}
        g100 = o_font.getGlyphSet(location={"wght": 400.0, "wdth": 100.0}, normalized=False)
        g70 = o_font.getGlyphSet(location={"wght": 400.0, "wdth": 70.0}, normalized=False)
        touch_count = 0
        lost_contact: list[tuple[str, str, int, int, int, int]] = []
        for g in non_empty_glyphs:
            if g100[g].width < 900:
                continue
            b100 = glyph_bounds(g100, g)
            if not b100:
                continue
            l100 = b100[0]
            r100 = g100[g].width - b100[2]
            if abs(l100) <= 2.0 or abs(r100) <= 2.0:
                touch_count += 1
                b70 = glyph_bounds(g70, g)
                if not b70:
                    continue
                l70 = b70[0]
                r70 = g70[g].width - b70[2]
                bad = (abs(l100) <= 2.0 and abs(l70) > 3.0) or (
                    abs(r100) <= 2.0 and abs(r70) > 3.0
                )
                if bad:
                    cp = g2c.get(g, 0)
                    lost_contact.append(
                        (
                            hex(cp),
                            chr(cp) if cp else "",
                            round(l100),
                            round(r100),
                            round(l70),
                            round(r70),
                        )
                    )
        if lost_contact:
            errors.append(
                f"[{family_ps}] {len(lost_contact)}/{touch_count} cell-edge glyphs lost contact at wdth=70: "
                f"{lost_contact[:10]}"
            )
        else:
            print(
                f"  [OK] Cell-edge contact preserved at wdth=70 ({touch_count} touching full-width glyphs)"
            )

    # 5. avar / STAT / fvar / name table checks (#6)
    if "avar" not in o_font:
        errors.append(f"[{family_ps}] Missing avar table")
    else:
        for tag, seg in o_font["avar"].segments.items():
            if seg.get(-1.0) != -1.0 or seg.get(0.0) != 0.0 or seg.get(1.0) != 1.0:
                errors.append(
                    f"[{family_ps}] avar axis '{tag}' missing required -1/0/1 mapping: {seg}"
                )
        print("  [OK] avar table contains required -1.0 / 0.0 / 1.0 mappings")

    used_name_ids: set[int] = set()
    for ax in o_font["fvar"].axes:
        used_name_ids.add(ax.axisNameID)
    for inst in o_font["fvar"].instances:
        used_name_ids.add(inst.subfamilyNameID)
        if inst.postscriptNameID != 0xFFFF:
            used_name_ids.add(inst.postscriptNameID)
    stat_tbl = o_font["STAT"].table
    axis_tags = [ax.AxisTag for ax in stat_tbl.DesignAxisRecord.Axis]
    wght_axis_idx = axis_tags.index("wght") if "wght" in axis_tags else -1
    wght_400_av = None
    wght_700_av = None
    for ax in stat_tbl.DesignAxisRecord.Axis:
        used_name_ids.add(ax.AxisNameID)
    for av in stat_tbl.AxisValueArray.AxisValue:
        used_name_ids.add(av.ValueNameID)
        if getattr(av, "AxisIndex", None) == wght_axis_idx:
            val = float(getattr(av, "Value", -1.0))
            if abs(val - 400.0) < 1e-4:
                wght_400_av = av
            elif abs(val - 700.0) < 1e-4:
                wght_700_av = av
    used_name_ids.add(stat_tbl.ElidedFallbackNameID)
    if (
        wght_400_av is None
        or wght_400_av.Format != 3
        or abs(float(getattr(wght_400_av, "LinkedValue", -1.0)) - 700.0) > 1e-4
        or (wght_400_av.Flags & 0x2) == 0
    ):
        errors.append(
            f"[{family_ps}] STAT wght=400 must be Format 3 with LinkedValue=700.0 and Flags=0x2, got {wght_400_av}"
        )
    elif (
        wght_700_av is None
        or wght_700_av.Format != 1
        or hasattr(wght_700_av, "LinkedValue")
    ):
        errors.append(
            f"[{family_ps}] STAT wght=700 must be Format 1 without LinkedValue, got {wght_700_av}"
        )
    else:
        print("  [OK] STAT wght=400 Format 3 (linkedValue=700.0, flags=0x2) & wght=700 Format 1 verified")

    unreferenced = sorted(
        {n.nameID for n in o_font["name"].names if n.nameID >= 256 and n.nameID not in used_name_ids}
    )
    if unreferenced:
        errors.append(f"[{family_ps}] Unreferenced nameIDs >= 256: {unreferenced}")
    else:
        print("  [OK] All nameIDs >= 256 are referenced by fvar or STAT")

    # 6. Static fonts & GDI naming matrix check (#5)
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
    if matrix_collisions:
        errors.append(
            f"[{family_ps}] WIDTH_META x WEIGHT_META GDI 31-char truncation collisions: {matrix_collisions[:5]}"
        )
    if matrix_inconsistent:
        errors.append(
            f"[{family_ps}] WIDTH_META x WEIGHT_META inconsistent non-RIBBI prefixes: {matrix_inconsistent}"
        )

    static_dir = dist_dir / region.key / "static"
    if check_static and static_dir.exists():
        static_paths = sorted(static_dir.glob(f"{family_ps}*.ttf"))
        if static_paths:
            long_n1: list[tuple[str, str, int]] = []
            trunc_groups: dict[tuple[str, str], list[str]] = {}
            non_ribbi_prefixes: dict[str, set[str]] = {}
            for sp in static_paths:
                sf = TTFont(sp, lazy=True)
                n1 = sf["name"].getName(1, 3, 1, 0x0409).toUnicode()
                n2 = sf["name"].getName(2, 3, 1, 0x0409).toUnicode()
                n16 = sf["name"].getName(16, 3, 1, 0x0409).toUnicode()
                n17 = sf["name"].getName(17, 3, 1, 0x0409).toUnicode()
                if len(n1) > 31:
                    long_n1.append((sp.name, n1, len(n1)))
                key = (n1[:31].rstrip(), n2)
                trunc_groups.setdefault(key, []).append(sp.name)
                if n17 not in ("Regular", "Bold"):
                    non_ribbi_prefixes.setdefault(n16, set()).add(n1.rsplit(" ", 1)[0])
            collisions = [(k, v) for k, v in trunc_groups.items() if len(v) > 1]
            inconsistent_prefixes = {
                k: sorted(v) for k, v in non_ribbi_prefixes.items() if len(v) > 1
            }
            if long_n1:
                errors.append(
                    f"[{family_ps}] {len(long_n1)} static fonts have nameID 1 > 31 chars: {long_n1[:5]}"
                )
            if collisions:
                errors.append(
                    f"[{family_ps}] Static font GDI 31-char truncation collisions: {collisions}"
                )
            if inconsistent_prefixes:
                errors.append(
                    f"[{family_ps}] Inconsistent GDI non-RIBBI width prefixes within same width: {inconsistent_prefixes}"
                )
            if not long_n1 and not collisions and not inconsistent_prefixes:
                print(
                    f"  [OK] {len(static_paths)} static fonts: all nameID 1 <= 31 chars, "
                    f"0 GDI collisions, consistent width prefixes"
                )

    # 7. Kanji sidebearing check (#3)
    # Post-cu2qu + integer rounding can shift each side by up to ~0.7 UPM (~1.4 UPM combined)
    kanji_glyphs = sorted({g for cp, g in o_cmap.items() if 0x4E00 <= cp <= 0x9FFF})
    min_sb_floor = style.condensation.cjk_min_sb_sum - 1.5
    print(f"  [INFO] CJK Unified Ideographs ({len(kanji_glyphs)} glyphs) lsb+rsb summary:")
    for wdth in reversed(VF_NAMED_WIDTHS):
        parts: list[str] = []
        for wght in (400, 700, 900):
            gs = o_font.getGlyphSet(
                location={"wght": float(wght), "wdth": float(wdth)}, normalized=False
            )
            sums = []
            for g in kanji_glyphs:
                b = glyph_bounds(gs, g)
                if b:
                    sums.append(b[0] + gs[g].width - b[2])
            arr = np.array(sums, dtype=np.float64)
            neg_count = int(np.sum(arr < 0))
            min_val = float(np.min(arr))
            if wdth < 100 and neg_count > 0:
                errors.append(
                    f"[{family_ps}] wdth={wdth} wght={wght}: {neg_count} CJK glyphs have negative lsb+rsb (min={min_val:.1f})"
                )
            if wdth == 70 and min_val < min_sb_floor:
                errors.append(
                    f"[{family_ps}] wdth=70 wght={wght}: CJK min(lsb+rsb)={min_val:.2f} UPM < floor {min_sb_floor:.1f} UPM"
                )
            parts.append(
                f"w{wght}: med={np.median(arr):5.1f}, min={min_val:5.1f}, <0={100.0 * np.mean(arr < 0):4.1f}%"
            )
        print(f"    wdth={wdth:3d} | " + " | ".join(parts))

    return errors


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Verify GenSou Font Variable and Static builds against upstream Source Han OTFs.",
        suggest_on_error=True,
    )
    parser.add_argument(
        "--region",
        nargs="+",
        choices=[*REGIONS.keys(), "all"],
        default=["jp"],
        help="Target region(s) to verify (default: jp)",
    )
    parser.add_argument(
        "--style",
        choices=[*STYLES.keys(), "all"],
        default="all",
        help="Target style(s) to verify: sans, serif, or all (default: all)",
    )
    parser.add_argument(
        "--sources-dir",
        type=Path,
        default=Path("sources"),
        help="Directory containing regional source variable OTFs (default: sources)",
    )
    parser.add_argument(
        "--dist-dir",
        type=Path,
        default=Path("dist"),
        help="Distribution directory containing built fonts (default: dist)",
    )
    parser.add_argument(
        "--no-clockwise-check",
        action="store_true",
        help="Skip TrueType clockwise contour direction check",
    )
    parser.add_argument(
        "--no-edge-check",
        action="store_true",
        help="Skip wdth=70 cell-edge contact check",
    )
    parser.add_argument(
        "--no-static-check",
        action="store_true",
        help="Skip static font checks",
    )
    args = parser.parse_args()

    region_keys = list(REGIONS.keys()) if "all" in args.region else args.region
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
                check_clockwise=not args.no_clockwise_check,
                check_edge_contact=not args.no_edge_check,
                check_static=not args.no_static_check,
            )
            all_errors.extend(errs)

    if all_errors:
        print(f"\n[FAIL] Verification found {len(all_errors)} issue(s):")
        for e in all_errors:
            print(f"  - {e}")
        sys.exit(1)
    else:
        print("\n[PASS] All verification checks passed!")


if __name__ == "__main__":
    main()
