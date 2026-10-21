#!/usr/bin/env python3
"""
Verification and regression test suite for GenSou Font Variable and Static builds.

Checks performed:
1. Codepoint & glyph coverage parity against upstream Source Han OTF (`cmap` + glyph order)
2. OpenType table invariants (`fvar`, `avar` -1/0/1 segments, `STAT` Format 3/1 flags, `name` references)
3. Static font GDI naming invariants across the full `WIDTH_META x WEIGHT_META` matrix and built static TTFs
4. Normal-width (`wdth=100`) advance width parity across weights (250..900)
5. Zero lost outlines and TrueType clockwise contour direction (`glyf` winding)
6. Perimeter-normalized outline area fidelity (`|A_orig - A_out| / P_orig <= 0.50 UPM`)
   at `wdth=100` across weights, with separate reporting for contours that have a
   non-zero closing-line segment (`d <= 0.5 UPM` at 250 and `d > 4 UPM` at 900)
7. Cell-edge contact preservation at `wdth=70` for box-drawing, block elements, and
   tiling symbols whose `wdth=100` outlines touch `x=0` or `x=advanceWidth`
8. Kanji (`U+4E00..U+9FFF`) total sidebearing (`lsb + rsb`) distribution across widths
   and weights (asserting 0% negative sidebearing and `min(lsb+rsb) >= 18.5 UPM` at `wdth=70`)
"""

import argparse
from dataclasses import dataclass
from pathlib import Path
import sys
import numpy as np

from fontTools.ttLib import TTFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import (
    DEFAULT_STATIC_WEIGHTS,
    DEFAULT_STATIC_WIDTHS,
    REGIONS,
    STYLES,
    VF_NAMED_WIDTHS,
    WEIGHT_META,
    WIDTH_META,
    RegionConfig,
    StyleConfig,
    default_worker_count,
    parse_int_tokens,
    parse_region_tokens,
)
from export_static import format_gdi_legacy_family
from verify_contracts import (
    format_capped_glyph_items,
    verify_pipeline_contracts,
    verify_static_fonts,
    write_failures_json,
)
from verify_glyphs import (
    GlyphPoolResult,
    glyph_area,
    run_glyph_verification_pool,
)
from vf_tables import patch_unmapped_uvs_base_chars


class _FailureRecorder:
    """Collect human-readable error lines and structured check failure records."""

    def __init__(
        self,
        region_key: str,
        style_key: str,
        family_ps: str,
        failure_records: list[dict[str, object]] | None,
    ) -> None:
        self.region_key = region_key
        self.style_key = style_key
        self.family_ps = family_ps
        self.errors: list[str] = []
        self.failure_records = failure_records

    def record(
        self,
        check_name: str,
        message: str,
        failed_glyphs: list[dict[str, object]] | None = None,
    ) -> None:
        self.errors.append(message)
        if self.failure_records is not None:
            entry: dict[str, object] = {
                "region": self.region_key,
                "style": self.style_key,
                "family": self.family_ps,
                "check": check_name,
                "message": message,
            }
            if failed_glyphs is not None:
                entry["total_failed_glyphs"] = len(failed_glyphs)
                entry["failed_glyphs"] = failed_glyphs
            self.failure_records.append(entry)


@dataclass(frozen=True, slots=True)
class _VerifyContext:
    region: RegionConfig
    style: StyleConfig
    family_ps: str
    u_font: TTFont
    o_font: TTFont
    rec: _FailureRecorder
    bail: bool
    max_failures: int


def _check_cmap_and_glyph_order(
    ctx: _VerifyContext,
) -> tuple[dict[int, str], list[tuple[str, str]], dict[str, int]] | None:
    u_cmap = patch_unmapped_uvs_base_chars(ctx.u_font)
    o_cmap = dict(ctx.o_font.getBestCmap())
    if set(u_cmap.keys()) != set(o_cmap.keys()):
        missing_cps = sorted(set(u_cmap.keys()) - set(o_cmap.keys()))
        extra_cps = sorted(set(o_cmap.keys()) - set(u_cmap.keys()))
        ctx.rec.record(
            "cmap_parity",
            f"[{ctx.family_ps}] cmap mismatch: missing={len(missing_cps)}, extra={len(extra_cps)}",
            [
                {"codepoint": f"U+{cp:04X}", "char": chr(cp), "status": "missing"}
                for cp in missing_cps
            ]
            + [
                {"codepoint": f"U+{cp:04X}", "char": chr(cp), "status": "extra"}
                for cp in extra_cps
            ],
        )
        if ctx.bail:
            return None
    else:
        print(f"  [OK] cmap parity: {len(o_cmap)} mapped codepoints")

    order = ctx.o_font.getGlyphOrder()
    expected_glyphs = set(u_cmap.values()) | {".notdef"}
    u_to_o_gname: dict[str, str] = {".notdef": ".notdef"}
    for cp, u_g in u_cmap.items():
        if cp in o_cmap:
            u_to_o_gname[u_g] = o_cmap[cp]
    if len(order) != len(expected_glyphs) or set(u_to_o_gname.values()) != set(order):
        ctx.rec.record(
            "glyph_order",
            f"[{ctx.family_ps}] glyph order count/mapping mismatch: got {len(order)}, expected {len(expected_glyphs)}",
        )
        if ctx.bail:
            return None

    u_order = [g for g in ctx.u_font.getGlyphOrder() if g in u_to_o_gname]
    glyph_pairs = [(u_g, u_to_o_gname[u_g]) for u_g in u_order]
    g2c = {g: cp for cp, g in sorted(o_cmap.items(), reverse=True)}
    return o_cmap, glyph_pairs, g2c


def _check_opentype_table_invariants(ctx: _VerifyContext) -> bool:
    o_font = ctx.o_font
    if "avar" not in o_font:
        ctx.rec.record("avar_table", f"[{ctx.family_ps}] Missing avar table")
        if ctx.bail:
            return False
    else:
        avar_start_errs = len(ctx.rec.errors)
        for tag, seg in o_font["avar"].segments.items():
            if seg.get(-1.0) != -1.0 or seg.get(0.0) != 0.0 or seg.get(1.0) != 1.0:
                ctx.rec.record(
                    "avar_segments",
                    f"[{ctx.family_ps}] avar axis '{tag}' missing required -1/0/1 mapping: {seg}",
                )
                if ctx.bail:
                    return False
        if len(ctx.rec.errors) == avar_start_errs:
            print("  [OK] avar table contains required -1.0 / 0.0 / 1.0 mappings")

    if "fvar" not in o_font:
        ctx.rec.record("fvar_table", f"[{ctx.family_ps}] Missing fvar table")
        return not ctx.bail
    if "STAT" not in o_font:
        ctx.rec.record("stat_table", f"[{ctx.family_ps}] Missing STAT table")
        return not ctx.bail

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
        ctx.rec.record(
            "stat_wght_400",
            f"[{ctx.family_ps}] STAT wght=400 must be Format 3 with LinkedValue=700.0 and Flags=0x2, got {wght_400_av}",
        )
        if ctx.bail:
            return False
    elif (
        wght_700_av is None
        or wght_700_av.Format != 1
        or hasattr(wght_700_av, "LinkedValue")
    ):
        ctx.rec.record(
            "stat_wght_700",
            f"[{ctx.family_ps}] STAT wght=700 must be Format 1 without LinkedValue, got {wght_700_av}",
        )
        if ctx.bail:
            return False
    else:
        print(
            "  [OK] STAT wght=400 Format 3 (linkedValue=700.0, flags=0x2) & wght=700 Format 1 verified"
        )

    unreferenced = sorted(
        {
            n.nameID
            for n in o_font["name"].names
            if n.nameID >= 256 and n.nameID not in used_name_ids
        }
    )
    if unreferenced:
        ctx.rec.record(
            "name_unreferenced",
            f"[{ctx.family_ps}] Unreferenced nameIDs >= 256: {unreferenced}",
        )
        if ctx.bail:
            return False
    else:
        print("  [OK] All nameIDs >= 256 are referenced by fvar or STAT")
    return True


def _check_gdi_naming_matrix(ctx: _VerifyContext) -> bool:
    base_family_en, _, _ = ctx.style.family_names(ctx.region)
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
        ctx.rec.record(
            "gdi_matrix_length",
            f"[{ctx.family_ps}] WIDTH_META x WEIGHT_META has {len(matrix_long)} GDI nameID 1 > 31 chars: {matrix_long[:5]}",
        )
        if ctx.bail:
            return False
    if matrix_collisions:
        ctx.rec.record(
            "gdi_matrix_collisions",
            f"[{ctx.family_ps}] WIDTH_META x WEIGHT_META GDI 31-char truncation collisions: {matrix_collisions[:5]}",
        )
        if ctx.bail:
            return False
    if matrix_inconsistent:
        ctx.rec.record(
            "gdi_matrix_prefixes",
            f"[{ctx.family_ps}] WIDTH_META x WEIGHT_META inconsistent non-RIBBI prefixes: {matrix_inconsistent}",
        )
        if ctx.bail:
            return False
    return True


def _check_wdth100_advance_widths(
    ctx: _VerifyContext,
    o_gs_def,
    glyph_pairs: list[tuple[str, str]],
    g2c: dict[str, int],
    test_weights: tuple[int, ...],
) -> dict[int, float] | None:
    adv_max_by_weight: dict[int, float] = {}
    for w in test_weights:
        ug = ctx.u_font.getGlyphSet(location={"wght": float(w)}, normalized=False)
        og = (
            o_gs_def
            if w == 400
            else ctx.o_font.getGlyphSet(
                location={"wght": float(w), "wdth": 100.0}, normalized=False
            )
        )
        bad_adv_items: list[tuple[float, str, int]] = []
        max_adv_diff = 0.0
        for u_g, o_g in glyph_pairs:
            d = abs(ug[u_g].width - og[o_g].width)
            if d > max_adv_diff:
                max_adv_diff = d
            if d > 0.5:
                bad_adv_items.append((d, o_g, g2c.get(o_g, 0)))
        adv_max_by_weight[w] = max_adv_diff
        if bad_adv_items:
            bad_adv_items.sort(key=lambda x: (-x[0], x[1]))
            formatted_adv = [
                f"{g} (U+{cp:04X}: {d:.2f})" if cp else f"{g} ({d:.2f})"
                for d, g, cp in bad_adv_items
            ]
            ctx.rec.record(
                f"advance_width_wght_{w}",
                f"[{ctx.family_ps}] wght={w} wdth=100: {len(bad_adv_items)} glyphs exceed 0.5 UPM advance diff "
                f"(max={max_adv_diff:.2f}): {format_capped_glyph_items(formatted_adv, ctx.max_failures)}",
                [
                    {
                        "glyph": g,
                        "codepoint": f"U+{cp:04X}" if cp else None,
                        "char": chr(cp) if cp else "",
                        "adv_diff": round(d, 3),
                    }
                    for d, g, cp in bad_adv_items
                ],
            )
            if ctx.bail:
                return None
    return adv_max_by_weight


def _check_area_fidelity(
    ctx: _VerifyContext,
    test_weights: tuple[int, ...],
    adv_max_by_weight: dict[int, float],
    pool_res: GlyphPoolResult,
    g2c: dict[str, int],
    max_mean_shift: float,
) -> bool:
    for w in test_weights:
        if w not in pool_res.area_results:
            continue
        max_adv_diff = adv_max_by_weight[w]
        w_res = pool_res.area_results[w]
        if len(w_res) != len(pool_res.non_empty_glyphs):
            ctx.rec.record(
                f"area_count_wght_{w}",
                f"[{ctx.family_ps}] wght={w} area check count mismatch: got {len(w_res)}, expected {len(pool_res.non_empty_glyphs)}",
            )
            if ctx.bail:
                return False
        worst_shift = 0.0
        worst_area_diff = 0.0
        worst_gname = ""
        worst_gap_shift = 0.0
        worst_gap_diff = 0.0
        worst_gap_gname = ""
        bad_shift_items: list[tuple[float, float, str]] = []
        bad_gap_items: list[tuple[float, float, str]] = []
        for mean_shift, diff, o_g, is_gap in w_res:
            if mean_shift > worst_shift:
                worst_shift = mean_shift
                worst_area_diff = diff
                worst_gname = o_g
            if mean_shift > max_mean_shift:
                bad_shift_items.append((mean_shift, diff, o_g))
            if is_gap:
                if mean_shift > worst_gap_shift:
                    worst_gap_shift = mean_shift
                    worst_gap_diff = diff
                    worst_gap_gname = o_g
                if mean_shift > max_mean_shift:
                    bad_gap_items.append((mean_shift, diff, o_g))
        if bad_gap_items:
            bad_gap_items.sort(key=lambda x: (-x[0], x[2]))
            formatted_gap = [
                f"{g} (U+{g2c[g]:04X}: {ms:.3f} UPM)"
                if g in g2c
                else f"{g} ({ms:.3f} UPM)"
                for ms, _, g in bad_gap_items
            ]
            ctx.rec.record(
                f"closing_gap_area_wght_{w}",
                f"[{ctx.family_ps}] wght={w} wdth=100: {len(bad_gap_items)}/{len(pool_res.closing_gap_glyphs)} closing-gap glyphs "
                f"exceed {max_mean_shift:.2f} UPM mean shift (worst: {worst_gap_gname} = {worst_gap_shift:.3f} UPM, "
                f"area diff={worst_gap_diff:.0f} UPM^2): {format_capped_glyph_items(formatted_gap, ctx.max_failures)}",
                [
                    {
                        "glyph": g,
                        "codepoint": f"U+{g2c[g]:04X}" if g in g2c else None,
                        "char": chr(g2c[g]) if g in g2c else "",
                        "mean_shift": round(ms, 4),
                        "area_diff": round(df, 1),
                    }
                    for ms, df, g in bad_gap_items
                ],
            )
            if ctx.bail:
                return False
        if bad_shift_items:
            bad_shift_items.sort(key=lambda x: (-x[0], x[2]))
            formatted_shift = [
                f"{g} (U+{g2c[g]:04X}: {ms:.3f} UPM)"
                if g in g2c
                else f"{g} ({ms:.3f} UPM)"
                for ms, _, g in bad_shift_items
            ]
            ctx.rec.record(
                f"area_shift_wght_{w}",
                f"[{ctx.family_ps}] wght={w} wdth=100: {len(bad_shift_items)} glyphs exceed "
                f"{max_mean_shift:.2f} UPM mean shift (worst: {worst_gname} = {worst_shift:.3f} UPM, "
                f"area diff={worst_area_diff:.0f} UPM^2): {format_capped_glyph_items(formatted_shift, ctx.max_failures)}",
                [
                    {
                        "glyph": g,
                        "codepoint": f"U+{g2c[g]:04X}" if g in g2c else None,
                        "char": chr(g2c[g]) if g in g2c else "",
                        "mean_shift": round(ms, 4),
                        "area_diff": round(df, 1),
                    }
                    for ms, df, g in bad_shift_items
                ],
            )
            if ctx.bail:
                return False
        if not bad_gap_items and not bad_shift_items:
            print(
                f"  [OK] wght={w:3d} wdth=100: max adv diff={max_adv_diff:.2f} UPM, "
                f"closing-gap max shift={worst_gap_shift:.3f} UPM ({worst_gap_gname}, {worst_gap_diff:.0f} UPM^2), "
                f"overall max shift={worst_shift:.3f} UPM ({worst_gname}, {worst_area_diff:.0f} UPM^2)"
            )
    return True


def _check_kanji_sidebearings(
    ctx: _VerifyContext,
    kanji_glyphs: list[str],
    all_kanji_sums: list[list[float]],
) -> bool:
    # Post-cu2qu + integer rounding can shift each side by up to ~0.7 UPM (~1.4 UPM combined)
    min_sb_floor = ctx.style.condensation.cjk_min_sb_sum - 1.5
    print(
        f"  [INFO] CJK Unified Ideographs ({len(kanji_glyphs)} glyphs) lsb+rsb summary:"
    )
    loc_idx = 0
    for wdth in reversed(VF_NAMED_WIDTHS):
        parts: list[str] = []
        for wght in (400, 700, 900):
            sums = all_kanji_sums[loc_idx]
            loc_idx += 1
            if len(sums) != len(kanji_glyphs):
                ctx.rec.record(
                    f"cjk_sb_count_{wdth}_{wght}",
                    f"[{ctx.family_ps}] wdth={wdth} wght={wght}: CJK sidebearing sample count ({len(sums)}) != expected ({len(kanji_glyphs)})",
                )
                if ctx.bail:
                    return False
            arr = np.array(sums, dtype=np.float64)
            neg_count = int(np.sum(arr < 0))
            min_val = float(np.min(arr)) if len(arr) > 0 else 0.0
            if wdth < 100 and neg_count > 0:
                ctx.rec.record(
                    f"cjk_sb_negative_{wdth}_{wght}",
                    f"[{ctx.family_ps}] wdth={wdth} wght={wght}: {neg_count} CJK glyphs have negative lsb+rsb (min={min_val:.1f})",
                )
                if ctx.bail:
                    return False
            if wdth == 70 and min_val < min_sb_floor:
                ctx.rec.record(
                    f"cjk_sb_floor_{wdth}_{wght}",
                    f"[{ctx.family_ps}] wdth=70 wght={wght}: CJK min(lsb+rsb)={min_val:.2f} UPM < floor {min_sb_floor:.1f} UPM",
                )
                if ctx.bail:
                    return False
            parts.append(
                f"w{wght}: med={np.median(arr):5.1f}, min={min_val:5.1f}, <0={100.0 * np.mean(arr < 0):4.1f}%"
            )
        print(f"    wdth={wdth:3d} | " + " | ".join(parts))
    return True


def verify_style(
    region: RegionConfig,
    style: StyleConfig,
    sources_dir: Path,
    dist_dir: Path,
    check_clockwise: bool = True,
    check_edge_contact: bool = True,
    check_static: bool = True,
    max_mean_shift: float = 0.50,
    static_manifest: list[dict[str, str | int]] | None = None,
    expected_wdth: list[int] | None = None,
    expected_wght: list[int] | None = None,
    workers: int | None = None,
    bail: bool = False,
    max_failures: int = 10,
    failure_records: list[dict[str, object]] | None = None,
) -> list[str]:
    if max_failures < 0:
        raise ValueError(f"max_failures must be >= 0, got {max_failures}")
    _, family_ps, _ = style.family_names(region)
    src_path = style.source_path(sources_dir, region)
    vf_path = dist_dir / region.key / "variable" / f"{family_ps}-VF.ttf"
    rec = _FailureRecorder(region.key, style.key, family_ps, failure_records)

    print(f"\n=== Verifying {family_ps} ({region.code} / {style.label_en}) ===")
    if not src_path.exists():
        rec.record("source_exists", f"Missing upstream source font: {src_path}")
        return rec.errors
    if not vf_path.exists():
        rec.record("vf_exists", f"Missing built Variable Font: {vf_path}")
        return rec.errors

    ctx = _VerifyContext(
        region=region,
        style=style,
        family_ps=family_ps,
        u_font=TTFont(src_path),
        o_font=TTFont(vf_path),
        rec=rec,
        bail=bail,
        max_failures=max_failures,
    )

    # 1. Fast metadata, OpenType table invariants (`fvar`, `avar`, `STAT`, `name`),
    #    GDI 31-char limit, static font headers, and cmap parity (before multiprocessing).
    cmap_res = _check_cmap_and_glyph_order(ctx)
    if cmap_res is None:
        return rec.errors
    o_cmap, glyph_pairs, g2c = cmap_res

    if not _check_opentype_table_invariants(ctx):
        return rec.errors

    if not _check_gdi_naming_matrix(ctx):
        return rec.errors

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
        for se in static_errs:
            rec.record("static_fonts", se)
        if static_errs and bail:
            return rec.errors

    o_gs_def = ctx.o_font.getGlyphSet()
    test_weights = (250, 300, 350, 400, 500, 600, 700, 900)
    adv_max_by_weight = _check_wdth100_advance_widths(
        ctx, o_gs_def, glyph_pairs, g2c, test_weights
    )
    if adv_max_by_weight is None:
        return rec.errors

    kanji_glyphs = sorted({g for cp, g in o_cmap.items() if 0x4E00 <= cp <= 0x9FFF})
    kanji_set = set(kanji_glyphs)
    items = [
        (u_g, o_g, g2c.get(o_g, 0), o_g in kanji_set)
        for u_g, o_g in glyph_pairs
    ]

    n_workers = workers if workers is not None else default_worker_count()
    if n_workers < 1:
        raise ValueError(f"workers must be >= 1, got {n_workers}")
    pool_res = run_glyph_verification_pool(
        src_path, vf_path, items, check_edge_contact, n_workers
    )

    if pool_res.processed_pairs != len(glyph_pairs):
        rec.record(
            "worker_chunk_aggregation",
            f"[{family_ps}] Worker chunk aggregation mismatch: processed {pool_res.processed_pairs}/{len(glyph_pairs)} glyphs",
        )
        if bail:
            return rec.errors

    # 2. Lost outlines check & contour direction sample
    if pool_res.lost_outlines:
        formatted_lost = [
            f"{g} (U+{g2c[g]:04X})" if g in g2c else g for g in pool_res.lost_outlines
        ]
        rec.record(
            "lost_outlines",
            f"[{family_ps}] {len(pool_res.lost_outlines)} glyphs lost outlines: "
            f"{format_capped_glyph_items(formatted_lost, max_failures)}",
            [
                {
                    "glyph": g,
                    "codepoint": f"U+{g2c[g]:04X}" if g in g2c else None,
                    "char": chr(g2c[g]) if g in g2c else "",
                }
                for g in pool_res.lost_outlines
            ],
        )
        if bail:
            return rec.errors
    else:
        print(f"  [OK] Zero lost outlines ({len(pool_res.non_empty_glyphs)} non-empty glyphs)")

    if check_clockwise:
        non_empty = pool_res.non_empty_glyphs
        sample_glyphs = non_empty[:: max(1, len(non_empty) // 400)][:400]
        ccw_glyphs = [g for g in sample_glyphs if glyph_area(o_gs_def, g) > 0]
        if ccw_glyphs:
            rec.record(
                "clockwise_winding",
                f"[{family_ps}] Expected TrueType clockwise contours (area < 0), "
                f"but {len(ccw_glyphs)}/{len(sample_glyphs)} sampled glyphs have positive (CCW) area: "
                f"{format_capped_glyph_items(ccw_glyphs, max_failures)}",
                [
                    {
                        "glyph": g,
                        "codepoint": f"U+{g2c[g]:04X}" if g in g2c else None,
                        "char": chr(g2c[g]) if g in g2c else "",
                    }
                    for g in ccw_glyphs
                ],
            )
            if bail:
                return rec.errors
        else:
            print(
                f"  [OK] TrueType clockwise contour direction verified ({len(sample_glyphs)} sampled glyphs)"
            )

    # 3. wdth=100 perimeter-normalized area fidelity across weights
    if not _check_area_fidelity(
        ctx, test_weights, adv_max_by_weight, pool_res, g2c, max_mean_shift
    ):
        return rec.errors

    # 4. Cell-edge contact at wdth=70 (#4)
    if check_edge_contact:
        if pool_res.lost_contact:
            rec.record(
                "cell_edge_contact",
                f"[{family_ps}] {len(pool_res.lost_contact)}/{pool_res.touch_count} cell-edge glyphs lost contact at wdth=70: "
                f"{format_capped_glyph_items(pool_res.lost_contact, max_failures)}",
                [
                    {
                        "codepoint": hx,
                        "char": ch,
                        "lsb_100": l100,
                        "rsb_100": r100,
                        "lsb_70": l70,
                        "rsb_70": r70,
                    }
                    for hx, ch, l100, r100, l70, r70 in pool_res.lost_contact
                ],
            )
            if bail:
                return rec.errors
        else:
            print(
                f"  [OK] Cell-edge contact preserved at wdth=70 ({pool_res.touch_count} touching full-width glyphs)"
            )

    # 5. Kanji sidebearing check (#3)
    if not _check_kanji_sidebearings(ctx, kanji_glyphs, pool_res.all_kanji_sums):
        return rec.errors

    # 6. Pipeline boundary self-tests
    contract_errs = verify_pipeline_contracts(region, style, vf_path)
    for ce in contract_errs:
        rec.record("pipeline_contracts", ce)
    if contract_errs and bail:
        return rec.errors

    return rec.errors


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Verify GenSou Font Variable and Static builds against upstream Source Han OTFs.",
        suggest_on_error=True,
    )
    parser.add_argument(
        "--region",
        default="jp",
        help="Target region(s) to verify, comma-separated (e.g. jp or JP,TC; default: jp)",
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
        "--wdth",
        default=",".join(str(x) for x in DEFAULT_STATIC_WIDTHS),
        help="Expected static width (wdth) presets, comma-separated (default: 70,75,80,88)",
    )
    parser.add_argument(
        "--wght",
        default=",".join(str(x) for x in DEFAULT_STATIC_WEIGHTS),
        help="Expected static weight (wght) presets, comma-separated (default: 400,500,700,900)",
    )
    parser.add_argument(
        "--bail",
        action="store_true",
        help="Stop immediately on the first failing check or font and exit with code 1",
    )
    parser.add_argument(
        "--max-failures",
        type=int,
        default=10,
        metavar="N",
        help="Maximum failed glyphs to display per check on stdout before summarizing (default: 10)",
    )
    parser.add_argument(
        "--failures-out",
        type=Path,
        default=None,
        metavar="PATH",
        help="Write full failure records (including all failed glyphs) to a JSON file",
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

    try:
        region_keys = parse_region_tokens(args.region)
        wdth_list = parse_int_tokens(args.wdth, "--wdth")
        wght_list = parse_int_tokens(args.wght, "--wght")
    except ValueError as exc:
        parser.error(str(exc))
    if args.max_failures < 0:
        parser.error(f"--max-failures must be >= 0, got {args.max_failures}")

    style_keys = list(STYLES.keys()) if args.style == "all" else [args.style]

    all_errors: list[str] = []
    failure_records: list[dict[str, object]] = []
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
                expected_wdth=wdth_list,
                expected_wght=wght_list,
                bail=args.bail,
                max_failures=args.max_failures,
                failure_records=failure_records,
            )
            all_errors.extend(errs)
            if errs and args.bail:
                break
        if all_errors and args.bail:
            break

    if args.failures_out is not None:
        write_failures_json(args.failures_out, all_errors, failure_records)
        print(f"  [INFO] Failure report written to {args.failures_out}")

    if all_errors:
        print(f"\n[FAIL] Verification found {len(all_errors)} issue(s):")
        for e in all_errors:
            print(f"  - {e}")
        sys.exit(1)
    else:
        print("\n[PASS] All verification checks passed!")


if __name__ == "__main__":
    main()
