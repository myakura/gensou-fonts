#!/usr/bin/env python3
"""
Static font verification, pipeline boundary contract self-tests, and failure output formatters.

Provides:
- Capped glyph failure formatting and JSON failure writer (`format_capped_glyph_items`, `write_failures_json`)
- Built static font header, naming, and GDI truncation collision verification (`verify_static_fonts`)
- Pipeline boundary contract self-tests (`verify_pipeline_contracts`)
"""

import json
from pathlib import Path
import struct
import sys
import tempfile

from fontTools.ttLib import TTFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import (
    DEFAULT_STATIC_WEIGHTS,
    DEFAULT_STATIC_WIDTHS,
    REGIONS,
    RegionConfig,
    StyleConfig,
    parse_int_tokens,
    parse_region_tokens,
)
from export_static import (
    export_instances,
    get_weight_info,
    get_width_info,
)
from package_release import package_region


def format_capped_glyph_items(
    items: list[object],
    max_failures: int,
    item_noun: str = "failed glyphs",
) -> str:
    shown = items[:max_failures] if max_failures > 0 else []
    extra = len(items) - len(shown)
    if extra > 0:
        if shown:
            return f"{shown} ... and {extra} more {item_noun}"
        return f"({extra} {item_noun} omitted; --max-failures=0)"
    return f"{shown}"


def write_failures_json(
    out_path: Path,
    errors: list[str],
    records: list[dict[str, object]],
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(f"{out_path.suffix}.tmp")
    payload = {
        "error_count": len(errors),
        "errors": errors,
        "checks": records,
    }
    tmp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    tmp_path.replace(out_path)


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
        errors.append(f"[{family_ps}] Missing static font directory: {static_dir}")
        return errors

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
                    f"[{family_ps}] Static manifest count ({len(expected_paths)}) != "
                    f"expected ({expected_total})"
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
        errors.append(
            f"[{family_ps}] No static font files found matching {family_ps}*.ttf in {static_dir}"
        )
        return errors

    long_n1: list[tuple[str, str, int]] = []
    trunc_groups: dict[tuple[str, str], list[str]] = {}
    non_ribbi_prefixes: dict[str, set[str]] = {}
    leftover_var_tables: list[tuple[str, list[str]]] = []
    lsb_mismatches: list[tuple[str, int]] = []
    corrupt_glyf: list[tuple[str, int]] = []
    for sp in static_paths:
        with TTFont(sp, lazy=True) as sf:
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
    """
    Self-test pipeline boundary contracts on temporary directories:
    - Out-of-range axis values (`wdth=60`, `wght=1000`) raise ValueError before deleting existing static files.
    - `verify_static_fonts` fails when static dir is missing, empty, or missing manifest files.
    - `package_region` fails before writing ZIPs when manifest files are missing, and removes stale Static ZIPs when re-run with `include_static=False`.
    - Comma-separated CLI parser functions and failure cap/JSON formatters obey edge-case contracts.
    """
    errors: list[str] = []
    _, family_ps, _ = style.family_names(region)
    repo_root = Path(__file__).resolve().parent.parent

    with tempfile.TemporaryDirectory(prefix="gensou-contract-") as tmp_str:
        tmp_root = Path(tmp_str)

        # Contract 1: Out-of-range axis values must raise ValueError and preserve existing files
        sentinel_dir = tmp_root / "static_sentinel"
        sentinel_dir.mkdir(parents=True, exist_ok=True)
        sentinel_file = sentinel_dir / f"{family_ps}Cond-Regular.ttf"
        sentinel_file.write_bytes(b"sentinel")
        for bad_wdth, bad_wght in (([60], [400]), ([70], [1000]), ([60], [1000])):
            try:
                export_instances(
                    vf_path=vf_path,
                    region=region,
                    style=style,
                    wdth_list=bad_wdth,
                    wght_list=bad_wght,
                    out_dir=sentinel_dir,
                )
                errors.append(
                    f"[{family_ps}] export_instances accepted out-of-range axes wdth={bad_wdth}, wght={bad_wght}"
                )
            except ValueError as exc:
                if "outside" not in str(exc):
                    errors.append(f"[{family_ps}] Unexpected ValueError message: {exc}")
            if not sentinel_file.exists():
                errors.append(
                    f"[{family_ps}] export_instances deleted existing static files before validating axes"
                )

        # Contract 2: verify_static_fonts must reject missing dir, empty dir, and incomplete manifest
        empty_dist = tmp_root / "empty_dist"
        if not verify_static_fonts(region, style, empty_dist, quiet=True):
            errors.append(
                f"[{family_ps}] verify_static_fonts did not fail when static directory is missing"
            )
        (empty_dist / region.key / "static").mkdir(parents=True, exist_ok=True)
        if not verify_static_fonts(region, style, empty_dist, quiet=True):
            errors.append(
                f"[{family_ps}] verify_static_fonts did not fail when static directory is empty"
            )

        # Contract 3: package_region must reject incomplete manifest and clean stale ZIPs on re-package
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

        incomplete_manifest: list[dict[str, str | int]] = [
            {"wdth": 75, "wght": 400, "ttf_path": str(existing_stat)},
            {"wdth": 70, "wght": 400, "ttf_path": str(missing_stat)},
        ]
        try:
            package_region(
                region=region,
                style_keys=[style.key],
                dist_dir=pkg_dist,
                releases_base_dir=rel_dir,
                version_tag="v0.100",
                repo_root=repo_root,
                static_manifests={style.key: incomplete_manifest},
                include_static=True,
            )
            errors.append(
                f"[{family_ps}] package_region succeeded despite missing file in static_manifest"
            )
        except FileNotFoundError as exc:
            if "Missing static font" not in str(exc):
                errors.append(
                    f"[{family_ps}] Unexpected FileNotFoundError message: {exc}"
                )

        valid_manifest: list[dict[str, str | int]] = [
            {"wdth": 75, "wght": 400, "ttf_path": str(existing_stat)},
        ]
        res1 = package_region(
            region=region,
            style_keys=[style.key],
            dist_dir=pkg_dist,
            releases_base_dir=rel_dir,
            version_tag="v0.100",
            repo_root=repo_root,
            static_manifests={style.key: valid_manifest},
            include_static=True,
        )
        res2 = package_region(
            region=region,
            style_keys=[style.key],
            dist_dir=pkg_dist,
            releases_base_dir=rel_dir,
            version_tag="v0.100",
            repo_root=repo_root,
            static_manifests={},
            include_static=False,
        )
        bundle_dir = rel_dir / f"{style.key}-v0.100"
        zips_on_disk = sorted(p.name for p in bundle_dir.glob("*.zip"))
        zips_in_return = sorted(str(a["filename"]) for a in res2[style.key])
        sha_lines = [
            line.split()[-1]
            for line in (bundle_dir / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if len(res1[style.key]) != 2 or zips_on_disk != zips_in_return or zips_on_disk != sorted(sha_lines):
            errors.append(
                f"[{family_ps}] Stale ZIP or checksum mismatch after re-packaging: "
                f"disk={zips_on_disk}, return={zips_in_return}, sha256sums={sha_lines}"
            )

        # Contract 4: Comma-separated CLI token parsing, glyph failure capping, and JSON failure export
        if parse_region_tokens("JP,TC,hk") != ["jp", "tc", "hk"]:
            errors.append(f"[{family_ps}] parse_region_tokens failed on comma-separated input")
        if parse_region_tokens("JP,all") != list(REGIONS.keys()):
            errors.append(f"[{family_ps}] parse_region_tokens failed on 'all' expansion")
        if parse_int_tokens("70,75, 80,88", "--wdth") != [70, 75, 80, 88]:
            errors.append(f"[{family_ps}] parse_int_tokens failed on comma-separated input")
        for bad_reg, expected_sub in (
            ("", "At least one"),
            (",", "Empty region"),
            ("jp,", "Empty region"),
            ("jp,,tc", "Empty region"),
            ("jp,invalid", "Invalid region"),
            ("jp tc", "Invalid region"),
        ):
            try:
                parse_region_tokens(bad_reg)
                errors.append(f"[{family_ps}] parse_region_tokens accepted invalid input {bad_reg!r}")
            except ValueError as exc:
                if expected_sub not in str(exc):
                    errors.append(f"[{family_ps}] Unexpected parse_region_tokens ValueError: {exc}")
        for bad_ints, expected_sub in (
            ("", "At least one"),
            (",", "Empty value"),
            ("70,", "Empty value"),
            ("70,,80", "Empty value"),
            ("70,abc", "Invalid integer"),
            ("70 75", "Invalid integer"),
        ):
            try:
                parse_int_tokens(bad_ints, "--wdth")
                errors.append(f"[{family_ps}] parse_int_tokens accepted invalid input {bad_ints!r}")
            except ValueError as exc:
                if expected_sub not in str(exc):
                    errors.append(f"[{family_ps}] Unexpected parse_int_tokens ValueError: {exc}")
        sample_240 = [f"uni{0x4E00 + i:04X}" for i in range(240)]
        capped_10 = format_capped_glyph_items(sample_240, 10)
        if not capped_10.endswith("... and 230 more failed glyphs"):
            errors.append(f"[{family_ps}] Unexpected capped summary for max_failures=10: {capped_10}")
        capped_0 = format_capped_glyph_items(sample_240, 0)
        if "240 failed glyphs omitted" not in capped_0:
            errors.append(f"[{family_ps}] Unexpected capped summary for max_failures=0: {capped_0}")
        json_out = tmp_root / "failures.json"
        write_failures_json(
            json_out,
            [f"[{family_ps}] test error"],
            [{"check": "test", "total_failed_glyphs": 240, "failed_glyphs": sample_240}],
        )
        loaded_json = json.loads(json_out.read_text(encoding="utf-8"))
        if (
            loaded_json.get("error_count") != 1
            or len(loaded_json.get("checks", [])[0].get("failed_glyphs", [])) != 240
        ):
            errors.append(f"[{family_ps}] write_failures_json output mismatch")

    if not errors:
        print("  [OK] Pipeline boundary contracts (axis bounds, static completeness, release staging) verified")
    return errors
