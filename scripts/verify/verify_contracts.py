"""
Static font verification, pipeline boundary contract self-tests, and failure output formatters.
"""

import contextlib
import io
import struct
import sys
import tempfile
from pathlib import Path

from fontTools.ttLib import TTFont

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.build.export_static import (
    export_instances,
    get_weight_info,
    get_width_info,
)
from scripts.config import (
    DEFAULT_STATIC_WEIGHTS,
    DEFAULT_STATIC_WIDTHS,
    REGIONS,
    RegionConfig,
    StyleConfig,
    parse_int_tokens,
    parse_region_tokens,
)
from scripts.tools.package_release import package_region, validate_version_tag
from scripts.tools.preview import (
    MAX_GLYPH_CANVAS_SIZE,
    MAX_SPECIMEN_PRESETS,
    parse_presets,
    render_glyph_diff,
    render_line_specimen,
)


def format_capped_glyph_items(items: list[object], limit: int = 10) -> str:
    shown = items[:limit]
    extra = len(items) - len(shown)
    return f"{shown} ... and {extra} more failed glyphs" if extra > 0 else f"{shown}"


def verify_static_fonts(
    region: RegionConfig,
    style: StyleConfig,
    dist_dir: Path,
    static_manifest: list[dict[str, str | int]] | None = None,
    expected_wdth: list[int] | None = None,
    expected_wght: list[int] | None = None,
    quiet: bool = False,
    bail: bool = False,
) -> list[str]:
    errors: list[str] = []
    _, family_ps, _ = style.family_names(region)
    static_dir = dist_dir / region.key / "static"
    if not static_dir.exists():
        return [f"[{family_ps}] Missing static font directory: {static_dir}"]

    if static_manifest is not None:
        if not static_manifest:
            errors.append(f"[{family_ps}] Static manifest is empty")
            if bail:
                return errors
        expected_paths = [Path(str(m["ttf_path"])) for m in static_manifest]
        if expected_wdth is not None and expected_wght is not None:
            expected_total = len(expected_wdth) * len(expected_wght)
            if len(expected_paths) != expected_total:
                errors.append(
                    f"[{family_ps}] Static manifest count ({len(expected_paths)}) != expected ({expected_total})"
                )
                if bail:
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


def verify_pipeline_contracts(
    region: RegionConfig,
    style: StyleConfig,
    vf_path: Path,
) -> list[str]:
    """Self-test axis boundary rejection, static directory completeness, and atomic release staging."""
    errors: list[str] = []
    _, family_ps, _ = style.family_names(region)
    repo_root = Path(__file__).resolve().parents[2]

    with (
        tempfile.TemporaryDirectory(prefix="gensou-contract-") as tmp_str,
        contextlib.redirect_stdout(io.StringIO()),
    ):
        tmp_root = Path(tmp_str)
        sentinel_dir = tmp_root / "static_sentinel"
        sentinel_dir.mkdir(parents=True, exist_ok=True)
        sentinel_file = sentinel_dir / f"{family_ps}Cond-Regular.ttf"
        sentinel_file.write_bytes(b"sentinel")

        for bad_wdth, bad_wght in (([60], [400]), ([70], [1000]), ([60], [1000])):
            try:
                export_instances(
                    vf_path, region, style, bad_wdth, bad_wght, sentinel_dir
                )
                errors.append(
                    f"[{family_ps}] export_instances accepted out-of-range axes {bad_wdth}/{bad_wght}"
                )
            except ValueError as exc:
                if "outside" not in str(exc):
                    errors.append(f"[{family_ps}] Unexpected ValueError message: {exc}")
            if not sentinel_file.exists():
                errors.append(
                    f"[{family_ps}] export_instances deleted files before validating axes"
                )

        empty_dist = tmp_root / "empty_dist"
        if not verify_static_fonts(region, style, empty_dist, quiet=True):
            errors.append(
                f"[{family_ps}] verify_static_fonts passed when static dir is missing"
            )
        (empty_dist / region.key / "static").mkdir(parents=True, exist_ok=True)
        if not verify_static_fonts(region, style, empty_dist, quiet=True):
            errors.append(
                f"[{family_ps}] verify_static_fonts passed when static dir is empty"
            )

        pkg_dist = tmp_root / "pkg_dist"
        var_dir = pkg_dist / region.key / "variable"
        stat_dir = pkg_dist / region.key / "static"
        rel_dir = pkg_dist / "releases"
        var_dir.mkdir(parents=True, exist_ok=True)
        stat_dir.mkdir(parents=True, exist_ok=True)
        (var_dir / f"{family_ps}-VF.ttf").write_bytes(b"dummy-vf")
        existing_stat = stat_dir / f"{family_ps}Cond-Regular.ttf"
        existing_stat.write_bytes(b"dummy-static")
        missing_stat = stat_dir / f"{family_ps}ExtraCond-Regular.ttf"

        try:
            package_region(
                region,
                [style.key],
                pkg_dist,
                rel_dir,
                "v0.100",
                repo_root,
                static_manifests={
                    style.key: [
                        {"wdth": 75, "wght": 400, "ttf_path": str(existing_stat)},
                        {"wdth": 70, "wght": 400, "ttf_path": str(missing_stat)},
                    ]
                },
                include_static=True,
            )
            errors.append(
                f"[{family_ps}] package_region succeeded despite missing static file"
            )
        except FileNotFoundError as exc:
            if "Missing static font" not in str(exc):
                errors.append(f"[{family_ps}] Unexpected FileNotFoundError: {exc}")

        valid_manifest: list[dict[str, str | int]] = [
            {"wdth": 75, "wght": 400, "ttf_path": str(existing_stat)},
        ]
        res1 = package_region(
            region,
            [style.key],
            pkg_dist,
            rel_dir,
            "v0.100",
            repo_root,
            {style.key: valid_manifest},
            True,
        )
        res2 = package_region(
            region, [style.key], pkg_dist, rel_dir, "v0.100", repo_root, {}, False
        )
        bundle_dir = rel_dir / region.key / f"{style.key}-v0.100"
        zips_on_disk = sorted(p.name for p in bundle_dir.glob("*.zip"))
        zips_in_return = sorted(str(a["filename"]) for a in res2[style.key])
        sha_lines = [
            line.split()[-1]
            for line in (bundle_dir / "SHA256SUMS.txt")
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip()
        ]
        if (
            len(res1[style.key]) != 2
            or zips_on_disk != zips_in_return
            or zips_on_disk != sorted(sha_lines)
        ):
            errors.append(
                f"[{family_ps}] Stale ZIP or checksum mismatch after re-packaging"
            )

        supported_regions = [k for k, r in REGIONS.items() if r.supported]
        if (
            parse_region_tokens("JP") != ["jp"]
            or parse_region_tokens("all") != supported_regions
        ):
            errors.append(f"[{family_ps}] parse_region_tokens contract failed")
        if parse_int_tokens("70, 75,80", "--wdth") != [70, 75, 80]:
            errors.append(f"[{family_ps}] parse_int_tokens contract failed")
        for bad_reg, sub in (
            ("", "At least one"),
            ("jp,", "Empty region"),
            ("bad", "Invalid region"),
            ("sc", "not yet verified"),
        ):
            try:
                parse_region_tokens(bad_reg)
                errors.append(f"[{family_ps}] parse_region_tokens accepted {bad_reg!r}")
            except ValueError as exc:
                if sub not in str(exc):
                    errors.append(f"[{family_ps}] Unexpected ValueError: {exc}")
        for bad_int, sub in (
            ("", "At least one"),
            ("70,", "Empty value"),
            ("70,abc", "Invalid integer"),
        ):
            try:
                parse_int_tokens(bad_int, "--wdth")
                errors.append(f"[{family_ps}] parse_int_tokens accepted {bad_int!r}")
            except ValueError as exc:
                if sub not in str(exc):
                    errors.append(f"[{family_ps}] Unexpected ValueError: {exc}")

        if validate_version_tag(" v0.100-rc.1_test ") != "v0.100-rc.1_test":
            errors.append(f"[{family_ps}] validate_version_tag valid contract failed")
        for bad_ver in (
            "",
            "../evil",
            "v0.100/../../etc",
            "v0..100",
            ".hidden",
            "v1\\foo",
            "v1 bar",
        ):
            try:
                validate_version_tag(bad_ver)
                errors.append(
                    f"[{family_ps}] validate_version_tag accepted {bad_ver!r}"
                )
            except ValueError as exc:
                if "Invalid version tag" not in str(exc):
                    errors.append(
                        f"[{family_ps}] Unexpected ValueError for version tag: {exc}"
                    )

        for bad_size in (16, MAX_GLYPH_CANVAS_SIZE + 1):
            try:
                render_glyph_diff(
                    region.key,
                    style.key,
                    0x5F23,
                    900.0,
                    100.0,
                    bad_size,
                    tmp_root / "out.png",
                    repo_root / "sources",
                    pkg_dist,
                )
                errors.append(
                    f"[{family_ps}] render_glyph_diff accepted out-of-range size={bad_size}"
                )
            except ValueError as exc:
                if "Canvas size" not in str(exc):
                    errors.append(
                        f"[{family_ps}] Unexpected ValueError for size={bad_size}: {exc}"
                    )

        too_many_spec = ",".join(["100:400"] * (MAX_SPECIMEN_PRESETS + 1))
        try:
            parse_presets(too_many_spec)
            errors.append(
                f"[{family_ps}] parse_presets accepted > {MAX_SPECIMEN_PRESETS} presets"
            )
        except ValueError as exc:
            if "Too many presets" not in str(exc):
                errors.append(
                    f"[{family_ps}] Unexpected ValueError for too many presets: {exc}"
                )

        try:
            render_line_specimen(
                region.key,
                style.key,
                "あ" * 200,
                [(100.0, 400.0)],
                1.0,
                tmp_root / "line.png",
                pkg_dist,
            )
            errors.append(
                f"[{family_ps}] render_line_specimen accepted oversized canvas"
            )
        except ValueError as exc:
            if "Specimen dimensions" not in str(exc):
                errors.append(
                    f"[{family_ps}] Unexpected ValueError for oversized specimen: {exc}"
                )

    if not errors:
        print(
            "  [OK] Pipeline boundary contracts (axis bounds, static completeness, release staging) verified"
        )
    return errors
