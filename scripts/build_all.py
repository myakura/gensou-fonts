#!/usr/bin/env python3
"""
Build both Variable Fonts (`wght` x `wdth`) and Static condensed
(ExtraCondensed / Condensed / SemiCondensed / Narrow / SemiNarrow)
font families for GenSou Sans and GenSou Serif.

Usage:
  python scripts/build_all.py --region jp --style all
  python scripts/build_all.py --region jp --package
  python scripts/build_all.py --region jp --ttf-only
"""

import argparse
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import (
    REGIONS,
    STYLES,
    DEFAULT_STATIC_WIDTHS,
    DEFAULT_STATIC_WEIGHTS,
)
from build_vf import prepare_working_font, build_variable_font
from export_static import export_instances


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build Variable and Static font families for GenSou Font.",
        suggest_on_error=True,
    )
    parser.add_argument(
        "--region",
        nargs="+",
        choices=[*REGIONS.keys(), "all"],
        default=["jp"],
        help="Target region(s) to build (default: jp)",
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
        type=int,
        nargs="+",
        default=DEFAULT_STATIC_WIDTHS,
        help="Static width (wdth) presets to export (default: 70 75 80 88 94)",
    )
    parser.add_argument(
        "--wght",
        type=int,
        nargs="+",
        default=DEFAULT_STATIC_WEIGHTS,
        help="Static weight (wght) presets to export (default: 400 500 700 900)",
    )
    parser.add_argument(
        "--full-cmap",
        action="store_true",
        help="Include all glyphs in the source subset OTF instead of filtering to standard regional charset",
    )
    parser.add_argument(
        "--ttf-only",
        action="store_true",
        help="Skip WOFF2 compression for faster local builds",
    )
    parser.add_argument(
        "--skip-static",
        action="store_true",
        help="Only build Variable Fonts and skip static instance export",
    )
    parser.add_argument(
        "--package",
        action="store_true",
        help="Package built fonts into release ZIP archives and generate RELEASE_NOTES.md",
    )
    args = parser.parse_args()

    t_start = time.time()
    region_keys = list(REGIONS.keys()) if "all" in args.region else args.region
    style_keys = list(STYLES.keys()) if args.style == "all" else [args.style]

    for r_key in region_keys:
        region = REGIONS[r_key]
        for s_key in style_keys:
            style = STYLES[s_key]
            src_path = style.source_path(args.sources_dir, region)
            if not src_path.exists():
                raise FileNotFoundError(
                    f"Missing source font: {src_path}. Run `python scripts/fetch_sources.py --region {region.key}` first."
                )
            _, family_ps, _ = style.family_names(region)
            var_dir = args.out_dir / region.key / "variable"
            out_ttf = var_dir / f"{family_ps}-VF.ttf"
            out_woff2 = None if args.ttf_only else (var_dir / f"{family_ps}-VF.woff2")

            print(f"\n=== Building {family_ps} Variable Font ({region.code} / {style.label_en}) ===")
            subset_font = prepare_working_font(src_path, region, full_cmap=args.full_cmap)
            vf_font = build_variable_font(subset_font, region, style, out_ttf, out_woff2)

            if not args.skip_static:
                static_dir = args.out_dir / region.key / "static"
                export_instances(
                    vf_path=out_ttf,
                    region=region,
                    style=style,
                    wdth_list=args.wdth,
                    wght_list=args.wght,
                    out_dir=static_dir,
                    export_ttf=True,
                    export_woff2=not args.ttf_only,
                    vf_font=vf_font,
                )

        if args.package:
            from config import FONT_VERSION
            from package_release import package_region, generate_release_notes

            version_tag = f"v{FONT_VERSION}"
            release_dir = args.out_dir / "releases" / version_tag
            repo_root = Path(__file__).resolve().parent.parent
            print(f"\n=== Packaging release {version_tag} ({region.code}) ===")
            assets = package_region(
                region=region,
                style_keys=style_keys,
                dist_dir=args.out_dir,
                release_dir=release_dir,
                version_tag=version_tag,
                repo_root=repo_root,
            )
            (release_dir / "SHA256SUMS.txt").write_text(
                "\n".join(f"{a['sha256']}  {a['filename']}" for a in assets) + "\n"
            )
            (release_dir / "RELEASE_NOTES.md").write_text(
                generate_release_notes(version_tag, region, assets)
            )
            print(f"[DONE] Release notes and ZIPs written to {release_dir}/")

    print(f"\nAll builds completed in {time.time() - t_start:.1f}s.")


if __name__ == "__main__":
    main()
