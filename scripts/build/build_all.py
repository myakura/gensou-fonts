"""
Build both Variable Fonts (`wght` x `wdth`) and Static condensed
(ExtraCondensed / Condensed / MediumCondensed / SemiCondensed)
font families for GenSou Sans and GenSou Serif.

Usage:
  python scripts/build/build_all.py --region jp --style all
  python scripts/build/build_all.py --region jp --style all --bail
  python scripts/build/build_all.py --region jp --package
"""

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.build.build_vf import build_variable_font
from scripts.build.export_static import (
    ManifestEntry,
    export_instances,
    validate_requested_axis_values,
)
from scripts.build.vf_tables import prepare_working_font
from scripts.config import (
    DEFAULT_STATIC_WEIGHTS,
    DEFAULT_STATIC_WIDTHS,
    FONT_VERSION,
    REGIONS,
    STYLES,
    ensure_source_date_epoch,
    parse_int_tokens,
    parse_region_tokens,
    verify_source_sha256,
)
from scripts.tools.package_release import package_region
from scripts.verify.verify import verify_style


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build Variable and Static font families for GenSou Fonts.",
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
        "--out-dir",
        type=Path,
        default=Path("dist"),
        help="Output base directory (default: dist)",
    )
    parser.add_argument(
        "--wdth",
        default=",".join(map(str, DEFAULT_STATIC_WIDTHS)),
        help="Static width presets (default: 70,75,80,88)",
    )
    parser.add_argument(
        "--wght",
        default=",".join(map(str, DEFAULT_STATIC_WEIGHTS)),
        help="Static weight presets (default: 400,500,700,900)",
    )
    parser.add_argument(
        "--bail",
        action="store_true",
        help="Abort immediately on the first verification failure",
    )
    parser.add_argument(
        "--skip-static",
        action="store_true",
        help="Only build Variable Fonts and skip static instance export",
    )
    parser.add_argument(
        "--skip-verify", action="store_true", help="Skip post-build verification checks"
    )
    parser.add_argument(
        "--package",
        action="store_true",
        help="Package built fonts into release ZIP archives",
    )
    parser.add_argument(
        "--allow-custom-matrix",
        action="store_true",
        help="Allow --package with non-default --wdth/--wght static matrices",
    )
    args = parser.parse_args()

    try:
        ensure_source_date_epoch()
        region_keys = parse_region_tokens(args.region)
        wdth_list = parse_int_tokens(args.wdth, "--wdth")
        wght_list = parse_int_tokens(args.wght, "--wght")
        if not args.skip_static:
            validate_requested_axis_values(wdth_list, wght_list)
            if (
                args.package
                and not args.allow_custom_matrix
                and (
                    set(wdth_list) != set(DEFAULT_STATIC_WIDTHS)
                    or set(wght_list) != set(DEFAULT_STATIC_WEIGHTS)
                )
            ):
                raise ValueError(
                    "Packaging non-default static axes requires --allow-custom-matrix "
                    f"(default: wdth={DEFAULT_STATIC_WIDTHS}, wght={DEFAULT_STATIC_WEIGHTS})."
                )
    except ValueError as exc:
        parser.error(str(exc))

    t_start = time.time()
    style_keys = list(STYLES.keys()) if args.style == "all" else [args.style]

    all_errors: list[str] = []
    for r_key in region_keys:
        region = REGIONS[r_key]
        static_manifests: dict[str, list[ManifestEntry]] = {}
        for s_key in style_keys:
            style = STYLES[s_key]
            src_path = style.source_path(args.sources_dir, region)
            if not src_path.exists():
                parser.error(
                    f"Missing source font: {src_path}. Run `python scripts/build/fetch_sources.py --region {region.key}` first."
                )
            try:
                verify_source_sha256(src_path, style, region)
            except ValueError as exc:
                parser.error(str(exc))
            _, family_ps, _ = style.family_names(region)
            out_ttf = style.vf_path(args.out_dir, region)

            print(
                f"\n=== Building {family_ps} Variable Font ({region.code} / {style.label_en}) ==="
            )
            build_variable_font(prepare_working_font(src_path), region, style, out_ttf)

            if not args.skip_static:
                static_manifests[s_key] = export_instances(
                    vf_path=out_ttf,
                    region=region,
                    style=style,
                    wdth_list=wdth_list,
                    wght_list=wght_list,
                    out_dir=args.out_dir / region.key / "static" / style.key,
                )

            if not args.skip_verify:
                errs = verify_style(
                    region=region,
                    style=style,
                    sources_dir=args.sources_dir,
                    dist_dir=args.out_dir,
                    check_static=not args.skip_static,
                    static_manifest=static_manifests.get(s_key)
                    if not args.skip_static
                    else None,
                    expected_wdth=wdth_list,
                    expected_wght=wght_list,
                    bail=args.bail,
                )
                all_errors.extend(errs)
                if errs and args.bail:
                    print(
                        f"\n[FAIL] Post-build verification failed for {family_ps} (--bail):"
                    )
                    for e in errs:
                        print(f"  - {e}")
                    sys.exit(1)

        if all_errors:
            print(f"\n[FAIL] Post-build verification found {len(all_errors)} issue(s):")
            for e in all_errors:
                print(f"  - {e}")
            sys.exit(1)

        if args.package:
            version_tag = f"v{FONT_VERSION}"
            print(f"\n=== Packaging releases {version_tag} ({region.code}) ===")
            package_region(
                region=region,
                style_keys=style_keys,
                dist_dir=args.out_dir,
                releases_base_dir=args.out_dir / "releases",
                version_tag=version_tag,
                repo_root=Path(__file__).resolve().parents[2],
                static_manifests=static_manifests if not args.skip_static else {},
                include_static=not args.skip_static,
                allow_custom_matrix=args.allow_custom_matrix,
            )

    print(f"\nAll builds completed in {time.time() - t_start:.1f}s.")


if __name__ == "__main__":
    main()
