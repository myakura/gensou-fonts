"""
Static font verification and failure output formatters.
"""

import struct
from collections import Counter
from pathlib import Path

from fontTools.ttLib import TTFont

from scripts.build.export_static import (
    ManifestEntry,
    get_weight_info,
    get_width_info,
)
from scripts.config import (
    DEFAULT_STATIC_WEIGHTS,
    DEFAULT_STATIC_WIDTHS,
    VF_MASTER_WEIGHTS,
    VF_MASTER_WIDTHS,
    RegionConfig,
    StyleConfig,
)


def format_capped_glyph_items(items: list[object], limit: int = 10) -> str:
    shown = items[:limit]
    extra = len(items) - len(shown)
    return f"{shown} ... and {extra} more failed glyphs" if extra > 0 else f"{shown}"


def _format_coord_pairs(pairs: list[tuple[int, int]]) -> str:
    return ", ".join(f"(wdth={wdth}, wght={wght})" for wdth, wght in pairs)


def _check_manifest_axis_values(
    family_ps: str,
    axis_name: str,
    actual_values: set[int],
    expected_values: set[int],
    errors: list[str],
) -> None:
    missing = sorted(expected_values - actual_values)
    if missing:
        formatted = ", ".join(f"{axis_name}={v}" for v in missing)
        errors.append(
            f"[{family_ps}] Static manifest missing expected {axis_name} value(s): "
            f"{formatted}"
        )
    unexpected = sorted(actual_values - expected_values)
    if unexpected:
        formatted = ", ".join(f"{axis_name}={v}" for v in unexpected)
        errors.append(
            f"[{family_ps}] Static manifest contains unexpected {axis_name} value(s): "
            f"{formatted}"
        )


def verify_static_fonts(
    region: RegionConfig,
    style: StyleConfig,
    dist_dir: Path,
    static_manifest: list[ManifestEntry] | None = None,
    expected_wdth: list[int] | None = None,
    expected_wght: list[int] | None = None,
    quiet: bool = False,
    bail: bool = False,
) -> list[str]:
    errors: list[str] = []
    _, family_ps, _ = style.family_names(region)
    static_dir = dist_dir / region.key / "static" / style.key
    if not static_dir.exists():
        return [f"[{family_ps}] Missing static font directory: {static_dir}"]

    if static_manifest is not None:
        if not static_manifest:
            errors.append(f"[{family_ps}] Static manifest is empty")
            if bail:
                return errors
        expected_paths = [m.ttf_path for m in static_manifest]
        manifest_errors_start = len(errors)
        pair_counts = Counter((m.wdth, m.wght) for m in static_manifest)
        duplicate_items = [
            f"(wdth={wdth}, wght={wght}) x{count}"
            for (wdth, wght), count in sorted(pair_counts.items())
            if count > 1
        ]
        if duplicate_items:
            errors.append(
                f"[{family_ps}] Static manifest contains duplicate coordinate pair(s): "
                f"{', '.join(duplicate_items)}"
            )
        actual_pairs = set(pair_counts)
        min_wdth, max_wdth = int(min(VF_MASTER_WIDTHS)), int(max(VF_MASTER_WIDTHS))
        min_wght, max_wght = int(min(VF_MASTER_WEIGHTS)), int(max(VF_MASTER_WEIGHTS))
        out_of_range_pairs = sorted(
            (d, w)
            for d, w in actual_pairs
            if not (min_wdth <= d <= max_wdth and min_wght <= w <= max_wght)
        )
        if out_of_range_pairs:
            errors.append(
                f"[{family_ps}] Static manifest contains out-of-range coordinate pair(s) "
                f"(supported wdth {min_wdth}-{max_wdth}, wght {min_wght}-{max_wght}): "
                f"{_format_coord_pairs(out_of_range_pairs)}"
            )
        if expected_wdth is not None and expected_wght is not None:
            expected_pairs = {(d, w) for d in expected_wdth for w in expected_wght}
            missing_pairs = sorted(expected_pairs - actual_pairs)
            if missing_pairs:
                errors.append(
                    f"[{family_ps}] Static manifest missing expected coordinate pair(s): "
                    f"{_format_coord_pairs(missing_pairs)}"
                )
            unexpected_pairs = sorted(actual_pairs - expected_pairs)
            if unexpected_pairs:
                errors.append(
                    f"[{family_ps}] Static manifest contains unexpected coordinate pair(s): "
                    f"{_format_coord_pairs(unexpected_pairs)}"
                )
        elif expected_wdth is not None:
            _check_manifest_axis_values(
                family_ps,
                "wdth",
                {d for d, _ in actual_pairs},
                set(expected_wdth),
                errors,
            )
        elif expected_wght is not None:
            _check_manifest_axis_values(
                family_ps,
                "wght",
                {w for _, w in actual_pairs},
                set(expected_wght),
                errors,
            )
        if bail and len(errors) > manifest_errors_start:
            return errors
    else:
        wdth_list = (
            expected_wdth if expected_wdth is not None else DEFAULT_STATIC_WIDTHS
        )
        wght_list = (
            expected_wght if expected_wght is not None else DEFAULT_STATIC_WEIGHTS
        )
        expected_paths = [
            static_dir
            / f"{family_ps}{get_width_info(region, d)[1]}-{get_weight_info(w)[1]}.ttf"
            for d in wdth_list
            for w in wght_list
        ]

    missing_expected = [p.name for p in expected_paths if not p.exists()]
    if missing_expected:
        errors.append(
            f"[{family_ps}] Missing {len(missing_expected)}/{len(expected_paths)} "
            f"expected static font(s): {missing_expected[:5]}"
        )
        if bail:
            return errors

    static_paths = sorted(static_dir.glob(f"{family_ps}*.ttf"))
    if not static_paths:
        return [
            *errors,
            f"[{family_ps}] No static font files found matching {family_ps}*.ttf in {static_dir}",
        ]

    long_n1: list[tuple[str, str, int]] = []
    missing_name_records: list[tuple[str, list[int]]] = []
    trunc_groups: dict[tuple[str, str], list[str]] = {}
    non_ribbi_prefixes: dict[str, set[str]] = {}
    leftover_var_tables: list[tuple[str, list[str]]] = []
    lsb_mismatches: list[tuple[str, int]] = []
    corrupt_glyf: list[tuple[str, int]] = []

    for sp in static_paths:
        with TTFont(sp, lazy=True) as sf:
            name_tbl = sf["name"]
            raw_names = {
                nid: name_tbl.getName(nid, 3, 1, 0x0409) for nid in (1, 2, 16, 17)
            }
            missing_nids = [nid for nid, rec in raw_names.items() if rec is None]
            if missing_nids:
                missing_name_records.append((sp.name, missing_nids))
            else:
                n1 = raw_names[1].toUnicode()
                n2 = raw_names[2].toUnicode()
                n16 = raw_names[16].toUnicode()
                n17 = raw_names[17].toUnicode()
                if len(n1) > 31:
                    long_n1.append((sp.name, n1, len(n1)))
                trunc_groups.setdefault((n1[:31].rstrip(), n2), []).append(sp.name)
                if n17 not in ("Regular", "Bold"):
                    non_ribbi_prefixes.setdefault(n16, set()).add(n1.rsplit(" ", 1)[0])
            rem_tables = [
                t for t in ("fvar", "gvar", "HVAR", "STAT", "avar") if t in sf
            ]
            if rem_tables:
                leftover_var_tables.append((sp.name, rem_tables))
            glyf_tbl = sf["glyf"]
            hmtx_metrics = sf["hmtx"].metrics
            wrong_lsb = 0
            bad_header = 0
            for g in sf.getGlyphOrder():
                raw_g = glyf_tbl.glyphs[g]
                if hasattr(raw_g, "data"):
                    data = raw_g.data
                    if not data:
                        continue
                    if len(data) < 10:
                        bad_header += 1
                        continue
                    n_contours, x_min = struct.unpack_from(">hh", data, 0)
                else:
                    n_contours = raw_g.numberOfContours
                    x_min = getattr(raw_g, "xMin", 0)
                if n_contours > 0 and x_min != hmtx_metrics[g][1]:
                    wrong_lsb += 1
            if bad_header:
                corrupt_glyf.append((sp.name, bad_header))
            if wrong_lsb:
                lsb_mismatches.append((sp.name, wrong_lsb))

    collisions = [(k, v) for k, v in trunc_groups.items() if len(v) > 1]
    inconsistent_prefixes = {
        k: sorted(v) for k, v in non_ribbi_prefixes.items() if len(v) > 1
    }
    if missing_name_records:
        errors.append(
            f"[{family_ps}] {len(missing_name_records)} static fonts missing required English nameID(s) (1, 2, 16, 17): "
            f"{missing_name_records[:5]}"
        )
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
            f"[{family_ps}] Inconsistent GDI non-RIBBI width prefixes: {inconsistent_prefixes}"
        )
    if leftover_var_tables:
        errors.append(
            f"[{family_ps}] Static fonts contain variable tables: {leftover_var_tables[:5]}"
        )
    if corrupt_glyf:
        errors.append(
            f"[{family_ps}] Static fonts have truncated (<10B) glyf headers: {corrupt_glyf[:5]}"
        )
    if lsb_mismatches:
        errors.append(
            f"[{family_ps}] Static fonts have glyf.xMin != hmtx.lsb: {lsb_mismatches[:5]}"
        )
    if not errors and not quiet:
        print(
            f"  [OK] {len(static_paths)} static fonts: all expected files present, "
            f"nameID 1 <= 31 chars, 0 GDI collisions, consistent width prefixes"
        )
    return errors
