"""
Export non-variable (static) ExtraCondensed / Condensed / MediumCondensed / SemiCondensed
font families from GenSou Sans / GenSou Serif Variable Fonts (`GenSou{Sans,Serif}{REGION}-VF.ttf`).

Default width (`wdth`) presets:
- wdth=70 (ExtraCondensed): Lower bound of the width axis for ultra-tight headlines and labels
- wdth=75 (Condensed): Matches CSS `condensed` (`75%`) & Katakana condensed ratio (~74.5-78%)
- wdth=80 (MediumCondensed): Matches Corporate Logo & Yu Gothic UI Hiragana ratio (~80-82.5%)
- wdth=88 (SemiCondensed): Matches CSS `semi-condensed` (`87.5%`) & Meiryo UI Hiragana proportion (~88-90%)

Default weight (`wght`) presets:
- wght=400 (Regular), 500 (Medium), 700 (Bold), 900 (Black)

Usage:
  python scripts/build/export_static.py --region jp --style all
  python scripts/build/export_static.py --region jp --wdth 70,75,80,88 --wght 400,500,700,900
"""

import argparse
import hashlib
import io
import json
import multiprocessing as mp
import os
import sys
import tempfile
import time
from collections import Counter
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TypedDict

from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import OverlapMode, instantiateVariableFont

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.config import (
    DEFAULT_STATIC_WEIGHTS,
    DEFAULT_STATIC_WIDTHS,
    FONT_VERSION,
    OFL_LICENSE_DESCRIPTION,
    OFL_LICENSE_URL,
    REGIONS,
    STYLES,
    VF_MASTER_WEIGHTS,
    VF_MASTER_WIDTHS,
    WEIGHT_META,
    WIDTH_META,
    RegionConfig,
    StyleConfig,
    compute_sha256,
    default_worker_count,
    ensure_source_date_epoch,
    ensure_supported_region,
    parse_int_tokens,
    parse_region_tokens,
    replace_dir_atomic,
)


@dataclass(frozen=True, slots=True)
class ManifestEntry:
    region: str
    style: str
    ps_name: str
    full_name_en: str
    full_name_local: str
    wdth: int
    wght: int
    ttf_path: Path
    ttf_kb: int
    vf_sha256: str | None = None
    font_version: str | None = None


def get_width_info(region: RegionConfig, wdth: int) -> tuple[str, str, str, int]:
    if wdth in WIDTH_META:
        w_en, w_short, os2_w = WIDTH_META[wdth]
    else:
        if wdth <= 72:
            os2_w = 2
        elif wdth <= 78:
            os2_w = 3
        elif wdth <= 95:
            os2_w = 4
        else:
            os2_w = 5
        w_en, w_short = f"Wdth{wdth}", f"W{wdth}"
    w_local = region.width_names_local.get(wdth, w_en)
    return w_en, w_short, w_local, os2_w


def get_weight_info(wght: int) -> tuple[str, str, int, bool]:
    if wght in WEIGHT_META:
        return WEIGHT_META[wght]
    return (f"W{wght}", f"W{wght}", wght, wght == 700)


GDI_WIDTH_SHORT: dict[str, str] = {
    "ExtraCond": "ExCond",
    "SemiCond": "SmCond",
}

GDI_WEIGHT_SHORT: dict[str, str] = {
    "ExtraLight": "ExLight",
    "Medium": "Med",
    "SemiBold": "SmBold",
}

MAX_GDI_NON_RIBBI_WEIGHT_LEN: int = max(
    len(GDI_WEIGHT_SHORT.get(wt_name, wt_name))
    for wt_name, _, _, is_bold_ribbi in WEIGHT_META.values()
    if not is_bold_ribbi and wt_name != "Regular"
)


def format_gdi_legacy_family(
    base_family_en: str,
    w_name: str,
    w_short: str,
    wt_name: str,
    is_ribbi: bool,
) -> str:
    if is_ribbi:
        cand = f"{base_family_en} {w_name}"
        if len(cand) <= 31:
            return cand
        cand = f"{base_family_en} {w_short}"
        if len(cand) <= 31:
            return cand
        return f"{base_family_en} {GDI_WIDTH_SHORT.get(w_short, w_short)}"

    w_non_ribbi = (
        w_short
        if len(base_family_en) + 1 + len(w_short) + 1 + MAX_GDI_NON_RIBBI_WEIGHT_LEN
        <= 31
        else GDI_WIDTH_SHORT.get(w_short, w_short)
    )
    cand = f"{base_family_en} {w_non_ribbi} {wt_name}"
    if len(cand) <= 31:
        return cand
    wt_gdi = GDI_WEIGHT_SHORT.get(wt_name, wt_name)
    cand = f"{base_family_en} {w_non_ribbi} {wt_gdi}"
    if len(cand) <= 31:
        return cand
    return f"{base_family_en} {GDI_WIDTH_SHORT.get(w_short, w_short)} {wt_gdi}"


def update_static_metadata(
    font: TTFont,
    region: RegionConfig,
    style: StyleConfig,
    wdth: int,
    wght: int,
) -> tuple[str, str, str]:
    base_family_en, base_family_ps, base_family_local = style.family_names(region)
    w_name, w_short, w_local, us_width = get_width_info(region, wdth)
    wt_name, wt_short, us_weight, is_bold_ribbi = get_weight_info(wght)

    typo_family_en = f"{base_family_en} {w_name}"
    typo_family_local = f"{base_family_local} {w_local}"
    typo_subfamily = wt_name

    is_ribbi = is_bold_ribbi or wt_name == "Regular"
    legacy_family_en = format_gdi_legacy_family(
        base_family_en, w_name, w_short, wt_name, is_ribbi
    )
    if is_ribbi:
        legacy_family_local = typo_family_local
        legacy_subfamily = wt_name
    else:
        legacy_family_local = f"{typo_family_local} {wt_name}"
        legacy_subfamily = "Regular"

    full_name_en = f"{typo_family_en} {wt_name}"
    full_name_local = f"{typo_family_local} {wt_name}"
    ps_name = f"{base_family_ps}{w_short}-{wt_short}"
    unique_id = f"{FONT_VERSION};{ps_name}"

    if "OS/2" in font:
        os2 = font["OS/2"]
        os2.usWeightClass = int(us_weight)
        os2.usWidthClass = int(us_width)
        os2.fsSelection &= ~((1 << 5) | (1 << 6))
        if is_bold_ribbi:
            os2.fsSelection |= 1 << 5
        else:
            os2.fsSelection |= 1 << 6

        if wght <= 275:
            os2.panose.bWeight = 2
        elif wght <= 350:
            os2.panose.bWeight = 3
        elif wght <= 450:
            os2.panose.bWeight = 5
        elif wght <= 550:
            os2.panose.bWeight = 6
        elif wght <= 650:
            os2.panose.bWeight = 7
        elif wght <= 750:
            os2.panose.bWeight = 8
        elif wght <= 850:
            os2.panose.bWeight = 9
        else:
            os2.panose.bWeight = 10

        if wdth < 100:
            os2.panose.bProportion = 6

    if "head" in font:
        if is_bold_ribbi:
            font["head"].macStyle |= 1 << 0
        else:
            font["head"].macStyle &= ~(1 << 0)

    name_tbl = font["name"]
    name_tbl.names = []
    en_lang = 0x0409
    local_lang = region.lang_id

    en_records = {
        0: style.copyright_notice(region),
        1: legacy_family_en,
        2: legacy_subfamily,
        3: unique_id,
        4: full_name_en,
        5: style.version_string(region),
        6: ps_name,
        13: OFL_LICENSE_DESCRIPTION,
        14: OFL_LICENSE_URL,
        16: typo_family_en,
        17: typo_subfamily,
    }
    for name_id, val in en_records.items():
        name_tbl.setName(val, name_id, 3, 1, en_lang)

    local_records = {
        1: legacy_family_local,
        2: legacy_subfamily,
        4: full_name_local,
        16: typo_family_local,
        17: typo_subfamily,
    }
    for name_id, val in local_records.items():
        name_tbl.setName(val, name_id, 3, 1, local_lang)

    return ps_name, full_name_en, full_name_local


def validate_requested_axis_values(
    wdth_list: list[int],
    wght_list: list[int],
    *,
    wdth_bounds: tuple[float, float] | None = None,
    wght_bounds: tuple[float, float] | None = None,
) -> None:
    if not wdth_list:
        raise ValueError("wdth_list must not be empty.")
    if not wght_list:
        raise ValueError("wght_list must not be empty.")
    if len(set(wdth_list)) != len(wdth_list):
        raise ValueError(f"Duplicate wdth values in request: {wdth_list}")
    if len(set(wght_list)) != len(wght_list):
        raise ValueError(f"Duplicate wght values in request: {wght_list}")
    min_wdth, max_wdth = (
        wdth_bounds
        if wdth_bounds is not None
        else (min(VF_MASTER_WIDTHS), max(VF_MASTER_WIDTHS))
    )
    for wdth in wdth_list:
        if not (min_wdth <= float(wdth) <= max_wdth):
            raise ValueError(
                f"Requested wdth={wdth} is outside the variable font 'wdth' axis range [{min_wdth:g}, {max_wdth:g}]."
            )
    min_wght, max_wght = (
        wght_bounds
        if wght_bounds is not None
        else (min(VF_MASTER_WEIGHTS), max(VF_MASTER_WEIGHTS))
    )
    for wght in wght_list:
        if not (min_wght <= float(wght) <= max_wght):
            raise ValueError(
                f"Requested wght={wght} is outside the variable font 'wght' axis range [{min_wght:g}, {max_wght:g}]."
            )


def validate_vf_version(vf: TTFont, region: RegionConfig, style: StyleConfig) -> None:
    """Verify the input Variable Font matches `FONT_VERSION` and the expected family."""
    expected_rev = float(FONT_VERSION)
    if "head" in vf:
        actual_rev = float(vf["head"].fontRevision)
        if abs(actual_rev - expected_rev) > 0.0005:
            raise ValueError(
                f"Variable Font head.fontRevision ({actual_rev:.3f}) does not match "
                f"FONT_VERSION ({FONT_VERSION}); rebuild the Variable Font first."
            )
    if "name" in vf:
        _, family_ps, _ = style.family_names(region)
        expected_n3 = f"{FONT_VERSION};{family_ps}-VF"
        n3 = vf["name"].getName(3, 3, 1, 0x0409)
        if n3 is None or n3.toUnicode() != expected_n3:
            actual_n3 = n3.toUnicode() if n3 is not None else None
            raise ValueError(
                f"Variable Font nameID 3 ({actual_n3!r}) does not match expected "
                f"{expected_n3!r}; verify the input Variable Font style/version."
            )


def _path_targets_or_contains(out_dir: Path, protected: Path) -> bool:
    """Return True if replacing `out_dir` would replace or delete `protected`."""
    for out_cand, prot_cand in (
        (out_dir.resolve(), protected.resolve()),
        (out_dir.absolute(), protected.absolute()),
    ):
        if prot_cand == out_cand or prot_cand.is_relative_to(out_cand):
            return True
    if out_dir.exists():
        for prot_base in (protected, protected.resolve()):
            for ancestor in (prot_base, *prot_base.parents):
                if ancestor.exists():
                    try:
                        if os.path.samefile(out_dir, ancestor):
                            return True
                    except OSError:
                        continue
    return False


def validate_static_out_dir(
    vf_path: Path,
    out_dir: Path,
    protected_paths: tuple[Path, ...] = (),
) -> None:
    """Reject `out_dir` if replacing it would delete or alias `vf_path` or `protected_paths`."""
    if out_dir.exists() and not out_dir.is_dir():
        raise ValueError(f"Static output path {out_dir} exists and is not a directory.")
    out_resolved = out_dir.resolve()
    if out_resolved == out_resolved.parent:
        raise ValueError(f"Refusing to replace filesystem root {out_dir}.")
    if _path_targets_or_contains(out_dir, vf_path):
        raise ValueError(
            f"Static output directory {out_dir} must not contain or target input Variable Font {vf_path}."
        )
    for protected in protected_paths:
        if _path_targets_or_contains(out_dir, protected):
            raise ValueError(
                f"Custom --out-dir {out_dir} must not overwrite or contain protected path {protected}."
            )


def validate_axis_values(
    vf: TTFont,
    wdth_list: list[int],
    wght_list: list[int],
) -> None:
    if "fvar" not in vf:
        raise ValueError("Variable font is missing 'fvar' table.")
    axis_bounds = {
        ax.axisTag: (float(ax.minValue), float(ax.maxValue)) for ax in vf["fvar"].axes
    }
    for required_tag in ("wdth", "wght"):
        if required_tag not in axis_bounds:
            raise ValueError(f"Variable font 'fvar' is missing '{required_tag}' axis.")
    validate_requested_axis_values(
        wdth_list,
        wght_list,
        wdth_bounds=axis_bounds["wdth"],
        wght_bounds=axis_bounds["wght"],
    )


class _StaticWorkerState(TypedDict, total=False):
    vf_bytes: bytes
    region: RegionConfig
    style: StyleConfig


_STATIC_WORKER_STATE: _StaticWorkerState = {}


def _init_static_worker(
    vf_path: Path,
    region: RegionConfig,
    style: StyleConfig,
    expected_vf_sha256: str,
) -> None:
    ensure_source_date_epoch()
    vf_bytes = vf_path.read_bytes()
    actual_sha256 = hashlib.sha256(vf_bytes).hexdigest()
    if actual_sha256 != expected_vf_sha256:
        raise RuntimeError(
            f"Variable font changed during static export: {vf_path} "
            f"(expected sha256 {expected_vf_sha256}, got {actual_sha256})"
        )
    _STATIC_WORKER_STATE.clear()
    _STATIC_WORKER_STATE.update(
        {
            "vf_bytes": vf_bytes,
            "region": region,
            "style": style,
        }
    )


def _export_one_static(
    task: tuple[int, int, Path],
) -> tuple[ManifestEntry, float]:
    wdth, wght, stage_dir = task
    t0 = time.time()
    vf_bytes = _STATIC_WORKER_STATE["vf_bytes"]
    region = _STATIC_WORKER_STATE["region"]
    style = _STATIC_WORKER_STATE["style"]

    with TTFont(io.BytesIO(vf_bytes)) as static_font:
        if "STAT" in static_font:
            del static_font["STAT"]
        instantiateVariableFont(
            static_font,
            {"wdth": float(wdth), "wght": float(wght)},
            inplace=True,
            overlap=OverlapMode.KEEP_AND_DONT_SET_FLAGS,
            updateFontNames=False,
        )

        ps_name, full_name_en, full_name_local = update_static_metadata(
            static_font,
            region,
            style,
            wdth,
            wght,
        )

        staged_ttf = stage_dir / f"{ps_name}.ttf"
        static_font.flavor = None
        static_font.save(staged_ttf)
    ttf_kb = staged_ttf.stat().st_size // 1024

    entry = ManifestEntry(
        region=region.key,
        style=style.key,
        ps_name=ps_name,
        full_name_en=full_name_en,
        full_name_local=full_name_local,
        wdth=wdth,
        wght=wght,
        ttf_path=staged_ttf,
        ttf_kb=ttf_kb,
    )
    return entry, time.time() - t0


def static_manifest_path(static_dir: Path, style: StyleConfig) -> Path:
    return static_dir / f"manifest-{style.key}.json"


def _is_strict_int(val: object) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _format_coord_pairs(pairs: list[tuple[int, int]]) -> str:
    return ", ".join(f"(wdth={wdth}, wght={wght})" for wdth, wght in pairs)


def _check_manifest_axis_values(
    axis_name: str,
    actual_values: set[int],
    expected_values: set[int],
    errors: list[str],
) -> None:
    missing = sorted(expected_values - actual_values)
    if missing:
        formatted = ", ".join(f"{axis_name}={v}" for v in missing)
        errors.append(
            f"Static manifest missing expected {axis_name} value(s): {formatted}"
        )
    unexpected = sorted(actual_values - expected_values)
    if unexpected:
        formatted = ", ".join(f"{axis_name}={v}" for v in unexpected)
        errors.append(
            f"Static manifest contains unexpected {axis_name} value(s): {formatted}"
        )


def validate_static_manifest_entries(
    static_manifest: list[ManifestEntry],
    style: StyleConfig,
    region: RegionConfig | None = None,
    *,
    require_complete_matrix: bool = False,
    expected_wdth: list[int] | None = None,
    expected_wght: list[int] | None = None,
    expected_vf_sha256: str | None = None,
    expected_font_version: str | None = None,
    require_vf_provenance: bool = False,
) -> tuple[list[str], tuple[int, int] | None]:
    """
    Validate static manifest entries for field types, region/style ownership,
    axis bounds, path uniqueness, coordinate-pair uniqueness, and optional
    matrix/expected-axis completeness.

    Returns `(errors, matrix_shape)` where `matrix_shape` is `(n_widths, n_weights)`
    when valid coordinate pairs exist and `None` otherwise.
    """
    errors: list[str] = []
    min_wdth, max_wdth = int(min(VF_MASTER_WIDTHS)), int(max(VF_MASTER_WIDTHS))
    min_wght, max_wght = int(min(VF_MASTER_WEIGHTS)), int(max(VF_MASTER_WEIGHTS))

    valid_coord_entries: list[ManifestEntry] = []
    valid_path_entries: list[ManifestEntry] = []

    for idx, entry in enumerate(static_manifest):
        if not isinstance(entry, ManifestEntry):
            errors.append(
                f"Static manifest entry #{idx} must be a ManifestEntry, got {type(entry).__name__}"
            )
            continue
        if not isinstance(entry.region, str) or not entry.region.strip():
            errors.append(
                f"Static manifest entry #{idx} has invalid region {entry.region!r}"
            )
        elif region is not None and entry.region != region.key:
            errors.append(
                f"Static manifest entry #{idx} has region {entry.region!r}, expected {region.key!r}"
            )
        if not isinstance(entry.style, str) or not entry.style.strip():
            errors.append(
                f"Static manifest entry #{idx} has invalid style {entry.style!r}"
            )
        elif entry.style != style.key:
            errors.append(
                f"Static manifest entry #{idx} has style {entry.style!r}, expected {style.key!r}"
            )
        for field_name in ("ps_name", "full_name_en", "full_name_local"):
            val = getattr(entry, field_name)
            if not isinstance(val, str) or not val.strip():
                errors.append(
                    f"Static manifest entry #{idx} has invalid {field_name} {val!r}"
                )
        if not _is_strict_int(entry.ttf_kb) or entry.ttf_kb < 0:
            errors.append(
                f"Static manifest entry #{idx} has invalid ttf_kb {entry.ttf_kb!r}"
            )
        if isinstance(entry.ttf_path, Path) and str(entry.ttf_path):
            valid_path_entries.append(entry)
        else:
            errors.append(
                f"Static manifest entry #{idx} has invalid ttf_path {entry.ttf_path!r}"
            )
        if _is_strict_int(entry.wdth) and _is_strict_int(entry.wght):
            valid_coord_entries.append(entry)
        else:
            errors.append(
                f"Static manifest entry #{idx} has non-integer coordinates "
                f"(wdth={entry.wdth!r}, wght={entry.wght!r})"
            )
        if entry.vf_sha256 is None:
            if require_vf_provenance:
                errors.append(
                    f"Static manifest entry #{idx} is missing source VF SHA-256 ('vf_sha256')"
                )
        elif not isinstance(entry.vf_sha256, str) or not entry.vf_sha256.strip():
            errors.append(
                f"Static manifest entry #{idx} has invalid vf_sha256 {entry.vf_sha256!r}"
            )
        elif expected_vf_sha256 is not None and entry.vf_sha256 != expected_vf_sha256:
            errors.append(
                f"Static manifest entry #{idx} vf_sha256 {entry.vf_sha256[:12]}... "
                f"does not match current Variable Font {expected_vf_sha256[:12]}... "
                "(re-export static fonts to match the rebuilt VF)"
            )
        if entry.font_version is None:
            if require_vf_provenance:
                errors.append(
                    f"Static manifest entry #{idx} is missing font version ('font_version')"
                )
        elif not isinstance(entry.font_version, str) or not entry.font_version.strip():
            errors.append(
                f"Static manifest entry #{idx} has invalid font_version {entry.font_version!r}"
            )
        elif (
            expected_font_version is not None
            and entry.font_version != expected_font_version
        ):
            errors.append(
                f"Static manifest entry #{idx} font_version {entry.font_version!r} "
                f"does not match current FONT_VERSION {expected_font_version!r}"
            )

    path_counts = Counter(m.ttf_path.resolve() for m in valid_path_entries)
    duplicate_paths = [
        f"{p.name} x{count}"
        for p, count in sorted(path_counts.items(), key=lambda kv: str(kv[0]))
        if count > 1
    ]
    if duplicate_paths:
        errors.append(
            f"Static manifest contains duplicate ttf_path(s): {', '.join(duplicate_paths)}"
        )

    filename_counts = Counter(m.ttf_path.name for m in valid_path_entries)
    duplicate_filenames = [
        f"{name} x{count}"
        for name, count in sorted(filename_counts.items())
        if count > 1 and not any(d.startswith(f"{name} x") for d in duplicate_paths)
    ]
    if duplicate_filenames:
        errors.append(
            f"Static manifest contains duplicate filename(s): {', '.join(duplicate_filenames)}"
        )

    pair_counts = Counter((m.wdth, m.wght) for m in valid_coord_entries)
    duplicate_items = [
        f"(wdth={wdth}, wght={wght}) x{count}"
        for (wdth, wght), count in sorted(pair_counts.items())
        if count > 1
    ]
    if duplicate_items:
        errors.append(
            f"Static manifest contains duplicate pair(s): {', '.join(duplicate_items)}"
        )

    actual_pairs = set(pair_counts)
    out_of_range_pairs = sorted(
        (d, w)
        for d, w in actual_pairs
        if not (min_wdth <= d <= max_wdth and min_wght <= w <= max_wght)
    )
    if out_of_range_pairs:
        errors.append(
            f"Static manifest contains out-of-range coordinate pair(s) "
            f"(supported wdth {min_wdth}-{max_wdth}, wght {min_wght}-{max_wght}): "
            f"{_format_coord_pairs(out_of_range_pairs)}"
        )

    if expected_wdth is not None and expected_wght is not None:
        expected_pairs = {(d, w) for d in expected_wdth for w in expected_wght}
        missing_pairs = sorted(expected_pairs - actual_pairs)
        if missing_pairs:
            errors.append(
                f"Static manifest missing expected coordinate pair(s): "
                f"{_format_coord_pairs(missing_pairs)}"
            )
        unexpected_pairs = sorted(actual_pairs - expected_pairs)
        if unexpected_pairs:
            errors.append(
                f"Static manifest contains unexpected coordinate pair(s): "
                f"{_format_coord_pairs(unexpected_pairs)}"
            )
    elif expected_wdth is not None:
        _check_manifest_axis_values(
            "wdth", {d for d, _ in actual_pairs}, set(expected_wdth), errors
        )
    elif expected_wght is not None:
        _check_manifest_axis_values(
            "wght", {w for _, w in actual_pairs}, set(expected_wght), errors
        )

    widths = sorted({d for d, _ in actual_pairs})
    weights = sorted({w for _, w in actual_pairs})
    if require_complete_matrix and actual_pairs:
        missing_matrix_pairs = [
            (wdth, wght)
            for wdth in widths
            for wght in weights
            if (wdth, wght) not in pair_counts
        ]
        if missing_matrix_pairs:
            errors.append(
                f"Static manifest matrix missing {len(missing_matrix_pairs)} pair(s): "
                f"{_format_coord_pairs(missing_matrix_pairs)}"
            )

    matrix_shape = (len(widths), len(weights)) if actual_pairs else None
    return errors, matrix_shape


_REQUIRED_MANIFEST_KEYS = frozenset(
    {
        "region",
        "style",
        "ps_name",
        "full_name_en",
        "full_name_local",
        "wdth",
        "wght",
        "ttf_path",
        "ttf_kb",
    }
)
_OPTIONAL_MANIFEST_KEYS = frozenset({"vf_sha256", "font_version"})
_ALLOWED_MANIFEST_KEYS = _REQUIRED_MANIFEST_KEYS | _OPTIONAL_MANIFEST_KEYS


def load_static_manifest(
    static_dir: Path,
    style: StyleConfig,
) -> list[ManifestEntry]:
    """Decode `manifest-<style>.json` into `ManifestEntry` records without semantic checks."""
    manifest_path = static_manifest_path(static_dir, style)
    if not manifest_path.exists():
        raise FileNotFoundError(
            f"Missing static manifest for '{style.key}': {manifest_path}"
        )
    loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(loaded, list):
        raise TypeError(
            f"Invalid static manifest for '{style.key}' in {manifest_path}: expected a JSON list."
        )
    resolved: list[ManifestEntry] = []
    for idx, item in enumerate(loaded):
        if not isinstance(item, dict):
            raise ValueError(  # noqa: TRY004 — manifest schema errors consistently raise ValueError
                f"Invalid static manifest entry #{idx} for '{style.key}' in {manifest_path}: expected object."
            )
        missing_keys = sorted(_REQUIRED_MANIFEST_KEYS - set(item.keys()))
        if missing_keys:
            raise ValueError(
                f"Invalid static manifest entry #{idx} for '{style.key}' in {manifest_path}: "
                f"missing required key(s) {missing_keys}."
            )
        extra_keys = sorted(set(item.keys()) - _ALLOWED_MANIFEST_KEYS)
        if extra_keys:
            raise ValueError(
                f"Invalid static manifest entry #{idx} for '{style.key}' in {manifest_path}: "
                f"unexpected key(s) {extra_keys}."
            )
        raw_ttf_path = item["ttf_path"]
        if not isinstance(raw_ttf_path, str) or not raw_ttf_path.strip():
            raise ValueError(
                f"Invalid static manifest entry #{idx} for '{style.key}' in {manifest_path}: "
                f"ttf_path must be a non-empty string."
            )
        raw_path = Path(raw_ttf_path)
        ttf_path = raw_path if raw_path.is_absolute() else static_dir / raw_path
        resolved.append(ManifestEntry(**{**item, "ttf_path": ttf_path}))
    return resolved


def export_instances(
    vf_path: Path,
    region: RegionConfig,
    style: StyleConfig,
    wdth_list: list[int],
    wght_list: list[int],
    out_dir: Path,
    workers: int | None = None,
) -> list[ManifestEntry]:
    ensure_supported_region(region)
    ensure_source_date_epoch()
    if not vf_path.exists():
        raise FileNotFoundError(
            f"Variable font not found: {vf_path}. Run `python scripts/build/build_all.py --region {region.key} --skip-static --skip-verify` first."
        )
    validate_static_out_dir(vf_path, out_dir)
    with TTFont(vf_path, lazy=True) as vf_check:
        validate_axis_values(vf_check, wdth_list, wght_list)
        validate_vf_version(vf_check, region, style)
    vf_sha256 = compute_sha256(vf_path)

    print(f"\nLoading variable font: {vf_path} ...")
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    _, base_family_ps, _ = style.family_names(region)

    spec_pairs = [(wdth, wght) for wdth in wdth_list for wght in wght_list]
    n_workers = workers if workers is not None else default_worker_count()
    if n_workers < 1:
        raise ValueError(f"workers must be >= 1, got {n_workers}")
    n_workers = min(n_workers, len(spec_pairs))

    manifest: list[ManifestEntry] = []
    with tempfile.TemporaryDirectory(
        prefix=f".staging-{base_family_ps}-", dir=out_dir.parent
    ) as tmp_str:
        stage_dir = Path(tmp_str)
        tasks = [(wdth, wght, stage_dir) for wdth, wght in spec_pairs]

        def _consume(results_iterable) -> None:
            for entry, dt in results_iterable:
                print(
                    f"  -> {entry.ps_name:36s} ({entry.full_name_local}) "
                    f"| TTF: {entry.ttf_kb:5d} KB ({dt:.2f}s)"
                )
                manifest.append(entry)

        if n_workers == 1:
            _init_static_worker(vf_path, region, style, vf_sha256)
            _consume(_export_one_static(t) for t in tasks)
        else:
            with mp.Pool(
                processes=n_workers,
                initializer=_init_static_worker,
                initargs=(vf_path, region, style, vf_sha256),
            ) as pool:
                _consume(pool.imap(_export_one_static, tasks))

        manifest_path = static_manifest_path(out_dir, style)
        manifest = [
            replace(
                entry,
                ttf_path=out_dir / entry.ttf_path.name,
                vf_sha256=vf_sha256,
                font_version=FONT_VERSION,
            )
            for entry in manifest
        ]

        staged_manifest = stage_dir / manifest_path.name
        serialized_manifest = [
            {**asdict(entry), "ttf_path": entry.ttf_path.name} for entry in manifest
        ]
        staged_manifest.write_text(
            json.dumps(serialized_manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        backup_dir = out_dir.parent / f".{out_dir.name}.old-{os.getpid()}"
        replace_dir_atomic(stage_dir, out_dir, backup_dir)

    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Export static condensed font families from GenSou Variable Fonts. "
            "Replaces existing files in the target output directory "
            "(dist/<region>/static/<style>/ by default); pass --out-dir to write custom presets elsewhere."
        ),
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
        "--wdth",
        default=",".join(map(str, DEFAULT_STATIC_WIDTHS)),
        help="Width presets, comma-separated (default: 70,75,80,88)",
    )
    parser.add_argument(
        "--wght",
        default=",".join(map(str, DEFAULT_STATIC_WEIGHTS)),
        help="Weight presets, comma-separated (default: 400,500,700,900)",
    )
    parser.add_argument(
        "--dist-dir",
        type=Path,
        default=Path("dist"),
        help="Base distribution directory (default: dist)",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help=(
            "Optional custom output directory (requires a single --region and --style; "
            "replaces existing files in that directory without touching dist/<region>/static/<style>/)"
        ),
    )
    args = parser.parse_args()

    try:
        ensure_source_date_epoch()
        region_keys = parse_region_tokens(args.region)
        wdth_list = parse_int_tokens(args.wdth, "--wdth")
        wght_list = parse_int_tokens(args.wght, "--wght")
    except ValueError as exc:
        parser.error(str(exc))
    style_keys = list(STYLES.keys()) if args.style == "all" else [args.style]
    if args.out_dir is not None and (len(region_keys) != 1 or len(style_keys) != 1):
        parser.error("--out-dir requires a single --region and --style")

    total = 0
    for r_key in region_keys:
        region = REGIONS[r_key]
        for s_key in style_keys:
            style = STYLES[s_key]
            vf_path = style.vf_path(args.dist_dir, region)
            static_out_dir = (
                args.out_dir
                if args.out_dir is not None
                else args.dist_dir / region.key / "static" / style.key
            )
            try:
                if args.out_dir is not None:
                    protected_static_dirs = tuple(
                        args.dist_dir / region.key / "static" / k for k in STYLES
                    )
                    validate_static_out_dir(
                        vf_path,
                        static_out_dir,
                        protected_paths=protected_static_dirs,
                    )
                total += len(
                    export_instances(
                        vf_path, region, style, wdth_list, wght_list, static_out_dir
                    )
                )
            except (ValueError, FileNotFoundError) as exc:
                parser.error(str(exc))

    print(f"\nDone! Exported {total} static font instances.")


if __name__ == "__main__":
    main()
