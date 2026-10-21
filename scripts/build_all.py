#!/usr/bin/env python3
"""
Build both Variable Fonts (`wght` x `wdth`) and Static condensed
(ExtraCondensed / Condensed / MediumCondensed / SemiCondensed)
font families for GenSou Sans and GenSou Serif.

Usage:
  python scripts/build_all.py --region jp --style all
  python scripts/build_all.py --region jp --style all --bail
  python scripts/build_all.py --region jp --package
"""

import argparse
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import (
    REGIONS,
    STYLES,
    FONT_VERSION,
    DEFAULT_STATIC_WIDTHS,
    DEFAULT_STATIC_WEIGHTS,
    ensure_source_date_epoch,
    ensure_supported_region,
    parse_int_tokens,
    parse_region_tokens,
)
from build_vf import prepare_working_font, build_variable_font
from export_static import export_instances
from package_release import package_region
from verify import verify_style


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build Variable and Static font families for GenSou Font.",
        suggest_on_error=True,
    )
    parser.add_argument(
        "--region",
        nargs="+",
        default=["jp"],
        help="Target region(s) to build, space- or comma-separated (e.g. jp or JP,TC; default: jp)",
    )
    parser.add_argument(
        "--style",
        choices=[*STYLES.keys(), "all"],
        default="all",
        help="Target style(s) to build: sans, serif, or all (default: all)",
    )
    parser.add_argument(
        "--sources-dir",
        type=Path,
        default=Path("sources"),
        help="Base directory containing regional source Variable OTFs (default: sources)",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("dist"),
        help="Output base directory (default: dist)",
    )
    parser.add_argument(
        "--wdth",
        nargs="+",
        default=[str(x) for x in DEFAULT_STATIC_WIDTHS],
        help="Static width (wdth) presets to export, space- or comma-separated (default: 70,75,80,88)",
    )
    parser.add_argument(
        "--wght",
        nargs="+",
        default=[str(x) for x in DEFAULT_STATIC_WEIGHTS],
        help="Static weight (wght) presets to export, space- or comma-separated (default: 400,500,700,900)",
    )
    parser.add_argument(
        "--bail",
        action="store_true",
        help="Abort remaining styles/regions immediately on the first build or verification failure (exit 1)",
    )
    parser.add_argument(
        "--skip-static",
        action="store_true",
        help="Only build Variable Fonts and skip static instance export",
    )
    parser.add_argument(
        "--skip-verify",
        action="store_true",
        help="Skip post-build verification checks",
    )
    parser.add_argument(
        "--package",
        action="store_true",
        help="Package built fonts into release ZIP archives and generate RELEASE_NOTES.md",
    )
    args = parser.parse_args()
    ensure_source_date_epoch()

    try:
        region_keys = parse_region_tokens(args.region)
        wdth_list = parse_int_tokens(args.wdth, "--wdth")
        wght_list = parse_int_tokens(args.wght, "--wght")
    except ValueError as exc:
        parser.error(str(exc))

    t_start = time.time()
    style_keys = list(STYLES.keys()) if args.style == "all" else [args.style]

    all_errors: list[str] = []
    for r_key in region_keys:
        region = REGIONS[r_key]
        try:
            ensure_supported_region(region)
        except Exception as exc:
            if args.bail:
                print(f"\n[FAIL] {exc}", file=sys.stderr)
                sys.exit(1)
            raise
        static_manifests: dict[str, list[dict[str, str | int]]] = {}
        for s_key in style_keys:
            style = STYLES[s_key]
            src_path = style.source_path(args.sources_dir, region)
            if not src_path.exists():
                msg = (
                    f"Missing source font: {src_path}. "
                    f"Run `python scripts/fetch_sources.py --region {region.key}` first."
                )
                if args.bail:
                    print(f"\n[FAIL] {msg}", file=sys.stderr)
                    sys.exit(1)
                raise FileNotFoundError(msg)
            _, family_ps, _ = style.family_names(region)
            var_dir = args.out_dir / region.key / "variable"
            out_ttf = var_dir / f"{family_ps}-VF.ttf"

            print(f"\n=== Building {family_ps} Variable Font ({region.code} / {style.label_en}) ===")
            try:
                subset_font = prepare_working_font(src_path)
                build_variable_font(subset_font, region, style, out_ttf)

                if not args.skip_static:
                    static_dir = args.out_dir / region.key / "static"
                    static_manifests[s_key] = export_instances(
                        vf_path=out_ttf,
                        region=region,
                        style=style,
                        wdth_list=wdth_list,
                        wght_list=wght_list,
                        out_dir=static_dir,
                    )
            except Exception as exc:
                if args.bail:
                    print(f"\n[FAIL] Build failed for {family_ps}: {exc}", file=sys.stderr)
                    sys.exit(1)
                raise

            if not args.skip_verify:
                errs = verify_style(
                    region=region,
                    style=style,
                    sources_dir=args.sources_dir,
                    dist_dir=args.out_dir,
                    check_static=not args.skip_static,
                    static_manifest=(
                        static_manifests.get(s_key) if not args.skip_static else None
                    ),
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
            releases_base_dir = args.out_dir / "releases"
            repo_root = Path(__file__).resolve().parent.parent
            print(f"\n=== Packaging releases {version_tag} ({region.code}) ===")
            package_region(
                region=region,
                style_keys=style_keys,
                dist_dir=args.out_dir,
                releases_base_dir=releases_base_dir,
                version_tag=version_tag,
                repo_root=repo_root,
                static_manifests=static_manifests if not args.skip_static else {},
                include_static=not args.skip_static,
            )

    print(f"\nAll builds completed in {time.time() - t_start:.1f}s.")


if __name__ == "__main__":
    main()
