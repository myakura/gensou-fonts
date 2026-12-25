"""
Static font verification and failure output formatters.
"""

import struct
from pathlib import Path

from fontTools.ttLib import TTFont

from scripts.build.export_static import (
    ManifestEntry,
    get_weight_info,
    get_width_info,
    validate_static_manifest_entries,
)
from scripts.config import (
    DEFAULT_STATIC_WEIGHTS,
    DEFAULT_STATIC_WIDTHS,
    FONT_VERSION,
    RegionConfig,
    StyleConfig,
    compute_sha256,
)


def format_capped_glyph_items(items: list[object], limit: int = 10) -> str:
    shown = items[:limit]
    extra = len(items) - len(shown)
    return f"{shown} ... and {extra} more failed glyphs" if extra > 0 else f"{shown}"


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

    expected_meta_by_path: dict[Path, tuple[str, str, int, int]] = {}
    if static_manifest is not None:
        if not static_manifest:
            errors.append(f"[{family_ps}] Static manifest is empty")
            if bail:
                return errors
        expected_paths = [
            m.ttf_path for m in static_manifest if isinstance(m.ttf_path, Path)
        ]
        manifest_errors_start = len(errors)
        vf_path = style.vf_path(dist_dir, region)
        expected_vf_sha = compute_sha256(vf_path) if vf_path.exists() else None
        manifest_errors, _ = validate_static_manifest_entries(
            static_manifest,
            style,
            region=region,
            expected_wdth=expected_wdth,
            expected_wght=expected_wght,
            expected_vf_sha256=expected_vf_sha,
            expected_font_version=FONT_VERSION,
        )
        errors.extend(f"[{family_ps}] {err}" for err in manifest_errors)
        if bail and len(errors) > manifest_errors_start:
            return errors
        for m in static_manifest:
            if (
                isinstance(m, ManifestEntry)
                and isinstance(m.ttf_path, Path)
                and isinstance(m.wdth, int)
                and not isinstance(m.wdth, bool)
                and isinstance(m.wght, int)
                and not isinstance(m.wght, bool)
            ):
                exp_ps = (
                    f"{family_ps}{get_width_info(region, m.wdth)[1]}"
                    f"-{get_weight_info(m.wght)[1]}"
                )
                exp_weight = int(get_weight_info(m.wght)[2])
                exp_width = int(get_width_info(region, m.wdth)[3])
                expected_meta_by_path.setdefault(
                    m.ttf_path.resolve(), (m.ps_name, exp_ps, exp_weight, exp_width)
                )
    else:
        wdth_list = (
            expected_wdth if expected_wdth is not None else DEFAULT_STATIC_WIDTHS
        )
        wght_list = (
            expected_wght if expected_wght is not None else DEFAULT_STATIC_WEIGHTS
        )
        expected_paths = []
        for d in wdth_list:
            w_short = get_width_info(region, d)[1]
            exp_width = int(get_width_info(region, d)[3])
            for w in wght_list:
                wt_short = get_weight_info(w)[1]
                exp_weight = int(get_weight_info(w)[2])
                exp_ps = f"{family_ps}{w_short}-{wt_short}"
                ttf_path = static_dir / f"{exp_ps}.ttf"
                expected_paths.append(ttf_path)
                expected_meta_by_path[ttf_path.resolve()] = (
                    exp_ps,
                    exp_ps,
                    exp_weight,
                    exp_width,
                )

    static_paths = sorted(static_dir.glob("*.ttf"))
    actual_resolved = {p.resolve() for p in static_paths}
    expected_resolved = {p.resolve() for p in expected_paths}

    missing_from_dir = [
        p.name if p.parent.resolve() == static_dir.resolve() else str(p)
        for p in expected_paths
        if p.resolve() not in actual_resolved
    ]
    if missing_from_dir:
        errors.append(
            f"[{family_ps}] Missing {len(missing_from_dir)}/{len(expected_paths)} "
            f"expected static font(s) in {static_dir}: {missing_from_dir[:5]}"
        )
        if bail:
            return errors

    extra_on_disk = [
        p.name for p in static_paths if p.resolve() not in expected_resolved
    ]
    if extra_on_disk:
        errors.append(
            f"[{family_ps}] Extra static font(s) on disk in {static_dir} not in expected set: "
            f"{extra_on_disk[:5]}"
        )
        if bail:
            return errors

    if not static_paths:
        return [
            *errors,
            f"[{family_ps}] No static font files found in {static_dir}",
        ]

    inspect_paths = [p for p in static_paths if p.resolve() in expected_resolved]
    long_n1: list[tuple[str, str, int]] = []
    missing_name_records: list[tuple[str, list[int]]] = []
    metadata_mismatches: list[str] = []
    trunc_groups: dict[tuple[str, str], list[str]] = {}
    non_ribbi_prefixes: dict[str, set[str]] = {}
    leftover_var_tables: list[tuple[str, list[str]]] = []
    lsb_mismatches: list[tuple[str, int]] = []
    corrupt_glyf: list[tuple[str, int]] = []

    for sp in inspect_paths:
        with TTFont(sp, lazy=True) as sf:
            name_tbl = sf["name"]
            raw_names = {
                nid: name_tbl.getName(nid, 3, 1, 0x0409) for nid in (1, 2, 6, 16, 17)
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
            expected_meta = expected_meta_by_path.get(sp.resolve())
            if expected_meta is not None:
                manifest_ps, exp_ps, exp_weight, exp_width = expected_meta
                if raw_names[6] is not None:
                    actual_ps = raw_names[6].toUnicode()
                    if actual_ps != manifest_ps or actual_ps != exp_ps:
                        metadata_mismatches.append(
                            f"{sp.name}: nameID 6={actual_ps!r} "
                            f"(manifest={manifest_ps!r}, expected={exp_ps!r})"
                        )
                if "OS/2" not in sf:
                    metadata_mismatches.append(f"{sp.name}: missing OS/2 table")
                else:
                    os2 = sf["OS/2"]
                    if int(os2.usWeightClass) != exp_weight:
                        metadata_mismatches.append(
                            f"{sp.name}: OS/2.usWeightClass={os2.usWeightClass}, expected {exp_weight}"
                        )
                    if int(os2.usWidthClass) != exp_width:
                        metadata_mismatches.append(
                            f"{sp.name}: OS/2.usWidthClass={os2.usWidthClass}, expected {exp_width}"
                        )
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
            f"[{family_ps}] {len(missing_name_records)} static fonts missing required English nameID(s) (1, 2, 6, 16, 17): "
            f"{missing_name_records[:5]}"
        )
    if metadata_mismatches:
        errors.append(
            f"[{family_ps}] Static font metadata mismatch against manifest/coordinates: "
            f"{metadata_mismatches[:5]}"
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
            f"  [OK] {len(inspect_paths)} static fonts: all expected files present, "
            f"manifest/TTF metadata matched, nameID 1 <= 31 chars, 0 GDI collisions, consistent width prefixes"
        )
    return errors
