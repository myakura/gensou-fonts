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
import json
import multiprocessing as mp
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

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
    WEIGHT_META,
    WIDTH_META,
    RegionConfig,
    StyleConfig,
    default_worker_count,
    ensure_source_date_epoch,
    ensure_supported_region,
    parse_int_tokens,
    parse_region_tokens,
)

type ManifestEntry = dict[str, str | int]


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
    "MedCond82": "MdCnd82",
    "SemiCond": "SmCond",
    "SemiCond85": "SmCnd85",
    "SemiCond90": "SmCnd90",
    "SlightNarrow": "SlNrw",
}

GDI_WEIGHT_SHORT: dict[str, str] = {
    "ExtraLight": "ExLight",
    "DemiLight": "DmLight",
    "Medium": "Med",
    "SemiBold": "SmBold",
    "ExtraBold": "ExBold",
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


def validate_axis_values(
    vf: TTFont,
    wdth_list: list[int],
    wght_list: list[int],
) -> None:
    if not wdth_list:
        raise ValueError("wdth_list must not be empty.")
    if not wght_list:
        raise ValueError("wght_list must not be empty.")
    if len(set(wdth_list)) != len(wdth_list):
        raise ValueError(f"Duplicate wdth values in request: {wdth_list}")
    if len(set(wght_list)) != len(wght_list):
        raise ValueError(f"Duplicate wght values in request: {wght_list}")
    if "fvar" not in vf:
        raise ValueError("Variable font is missing 'fvar' table.")
    axis_bounds = {
        ax.axisTag: (float(ax.minValue), float(ax.maxValue)) for ax in vf["fvar"].axes
    }
    for required_tag in ("wdth", "wght"):
        if required_tag not in axis_bounds:
            raise ValueError(f"Variable font 'fvar' is missing '{required_tag}' axis.")
    min_wdth, max_wdth = axis_bounds["wdth"]
    for wdth in wdth_list:
        if not (min_wdth <= float(wdth) <= max_wdth):
            raise ValueError(
                f"Requested wdth={wdth} is outside the variable font 'wdth' axis range [{min_wdth:g}, {max_wdth:g}]."
            )
    min_wght, max_wght = axis_bounds["wght"]
    for wght in wght_list:
        if not (min_wght <= float(wght) <= max_wght):
            raise ValueError(
                f"Requested wght={wght} is outside the variable font 'wght' axis range [{min_wght:g}, {max_wght:g}]."
            )


_STATIC_WORKER_STATE: dict[str, object] = {}


def _init_static_worker(
    vf_path: Path,
    region: RegionConfig,
    style: StyleConfig,
) -> None:
    ensure_source_date_epoch()
    vf = TTFont(vf_path)
    if "STAT" in vf:
        del vf["STAT"]
    _STATIC_WORKER_STATE.clear()
    _STATIC_WORKER_STATE.update(
        vf=vf,
        region=region,
        style=style,
    )


def _export_one_static(
    task: tuple[int, int, Path],
) -> tuple[ManifestEntry, float]:
    wdth, wght, stage_dir = task
    t0 = time.time()
    vf: TTFont = _STATIC_WORKER_STATE["vf"]  # type: ignore[assignment]
    region: RegionConfig = _STATIC_WORKER_STATE["region"]  # type: ignore[assignment]
    style: StyleConfig = _STATIC_WORKER_STATE["style"]  # type: ignore[assignment]

    static_font = instantiateVariableFont(
        vf,
        {"wdth": float(wdth), "wght": float(wght)},
        inplace=False,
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

    entry: ManifestEntry = {
        "region": region.key,
        "style": style.key,
        "ps_name": ps_name,
        "full_name_en": full_name_en,
        "full_name_local": full_name_local,
        "wdth": wdth,
        "wght": wght,
        "ttf_path": str(staged_ttf),
        "ttf_kb": ttf_kb,
    }
    return entry, time.time() - t0


def static_manifest_path(static_dir: Path, style: StyleConfig) -> Path:
    return static_dir / f"manifest-{style.key}.json"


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
            f"Variable font not found: {vf_path}. Run `python scripts/build/build_vf.py --region {region.key}` first."
        )
    with TTFont(vf_path, lazy=True) as vf_check:
        validate_axis_values(vf_check, wdth_list, wght_list)

    print(f"\nLoading variable font: {vf_path} ...")
    target_dir = out_dir.resolve() if out_dir.is_symlink() else out_dir
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    _, base_family_ps, _ = style.family_names(region)

    spec_pairs = [(wdth, wght) for wdth in wdth_list for wght in wght_list]
    n_workers = workers if workers is not None else default_worker_count()
    if n_workers < 1:
        raise ValueError(f"workers must be >= 1, got {n_workers}")
    n_workers = min(n_workers, len(spec_pairs))

    manifest: list[ManifestEntry] = []
    with tempfile.TemporaryDirectory(
        prefix=f".staging-{base_family_ps}-", dir=target_dir.parent
    ) as tmp_str:
        stage_dir = Path(tmp_str)
        tasks = [(wdth, wght, stage_dir) for wdth, wght in spec_pairs]

        def _consume(results_iterable) -> None:
            for entry, dt in results_iterable:
                print(
                    f"  -> {entry['ps_name']!s:36s} ({entry['full_name_local']}) "
                    f"| TTF: {int(entry['ttf_kb']):5d} KB ({dt:.2f}s)"
                )
                manifest.append(entry)

        if n_workers == 1:
            _init_static_worker(vf_path, region, style)
            _consume(_export_one_static(t) for t in tasks)
        else:
            with mp.Pool(
                processes=n_workers,
                initializer=_init_static_worker,
                initargs=(vf_path, region, style),
            ) as pool:
                _consume(pool.imap(_export_one_static, tasks))

        if len(manifest) != len(spec_pairs):
            raise RuntimeError(
                f"Expected {len(spec_pairs)} static instances for {base_family_ps}, got {len(manifest)}."
            )

        manifest_path = static_manifest_path(out_dir, style)
        for entry in manifest:
            staged_path = Path(str(entry["ttf_path"]))
            if not staged_path.exists():
                raise FileNotFoundError(f"Missing staged static font: {staged_path}")
            entry["ttf_path"] = str(out_dir / staged_path.name)

        staged_manifest = stage_dir / manifest_path.name
        serialized_manifest = [
            {**entry, "ttf_path": Path(str(entry["ttf_path"])).name}
            for entry in manifest
        ]
        staged_manifest.write_text(
            json.dumps(serialized_manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        backup_dir = target_dir.parent / f".{target_dir.name}.old-{os.getpid()}"
        if not target_dir.exists():
            stale_backups = sorted(
                target_dir.parent.glob(f".{target_dir.name}.old-*"),
                key=lambda p: p.stat().st_mtime_ns,
                reverse=True,
            )
            if stale_backups:
                stale_backups[0].replace(target_dir)

        if target_dir.exists():
            shutil.copymode(target_dir, stage_dir)
            for existing in target_dir.iterdir():
                if existing.name == manifest_path.name or (
                    existing.name.startswith(base_family_ps)
                    and existing.suffix == ".ttf"
                ):
                    continue
                dest = stage_dir / existing.name
                if existing.is_symlink():
                    dest.symlink_to(existing.readlink())
                elif existing.is_dir():
                    shutil.copytree(existing, dest, symlinks=True)
                else:
                    shutil.copy2(existing, dest)
        else:
            current_umask = os.umask(0)
            os.umask(current_umask)
            stage_dir.chmod(0o777 & ~current_umask)

        if backup_dir.exists():
            shutil.rmtree(backup_dir)
        had_existing = target_dir.exists()
        if had_existing:
            target_dir.replace(backup_dir)
        try:
            stage_dir.replace(target_dir)
            stage_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            if had_existing and backup_dir.exists() and not target_dir.exists():
                backup_dir.replace(target_dir)
            raise
        for old_backup in target_dir.parent.glob(f".{target_dir.name}.old-*"):
            shutil.rmtree(old_backup)

    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export static condensed font families from GenSou Variable Fonts.",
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
    args = parser.parse_args()
    ensure_source_date_epoch()

    try:
        region_keys = parse_region_tokens(args.region)
        wdth_list = parse_int_tokens(args.wdth, "--wdth")
        wght_list = parse_int_tokens(args.wght, "--wght")
    except ValueError as exc:
        parser.error(str(exc))
    style_keys = list(STYLES.keys()) if args.style == "all" else [args.style]

    total = 0
    for r_key in region_keys:
        region = REGIONS[r_key]
        for s_key in style_keys:
            style = STYLES[s_key]
            _, family_ps, _ = style.family_names(region)
            vf_path = args.dist_dir / region.key / "variable" / f"{family_ps}-VF.ttf"
            static_out_dir = args.dist_dir / region.key / "static"
            total += len(
                export_instances(
                    vf_path, region, style, wdth_list, wght_list, static_out_dir
                )
            )

    print(f"\nDone! Exported {total} static font instances.")


if __name__ == "__main__":
    main()
