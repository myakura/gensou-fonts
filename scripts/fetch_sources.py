#!/usr/bin/env python3
"""
Download and verify official Adobe Source Han Sans & Source Han Serif Variable OTF
subset fonts into `sources/<region>/`.

Usage:
  python scripts/fetch_sources.py --region jp --style all
  python scripts/fetch_sources.py --region sc,tc,hk,kr --style all
"""

import argparse
from pathlib import Path
import shutil
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import (
    REGIONS,
    STYLES,
    RegionConfig,
    StyleConfig,
    compute_sha256,
    ensure_supported_region,
    parse_region_tokens,
)


def verify_sha256(path: Path, expected: str | None) -> None:
    actual = compute_sha256(path)
    if expected is not None and actual != expected:
        raise ValueError(
            f"SHA-256 mismatch for {path}:\n"
            f"  expected: {expected}\n"
            f"  actual:   {actual}"
        )


def fetch_source(
    region: RegionConfig,
    style: StyleConfig,
    sources_dir: Path,
    force: bool = False,
) -> None:
    ensure_supported_region(region)
    url = style.source_url(region)
    dest_path = style.source_path(sources_dir, region)
    expected_sha = style.expected_sha256(region)
    spec_info = f"{style.upstream_variant}, release {style.upstream_release_tag} (v{style.upstream_version})"

    if dest_path.exists() and not force:
        verify_sha256(dest_path, expected_sha)
        size_mb = dest_path.stat().st_size / (1024 * 1024)
        print(
            f"[OK]   {dest_path} ({size_mb:.1f} MB) — {spec_info}"
            + (" [SHA-256 verified]" if expected_sha else "")
        )
        return

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    print(f"[GET]  {url}\n   ->  {dest_path} ({spec_info})")
    tmp_path = dest_path.with_suffix(f"{dest_path.suffix}.part")
    try:
        with urllib.request.urlopen(url, timeout=60) as resp, tmp_path.open("wb") as out_f:
            shutil.copyfileobj(resp, out_f)
        verify_sha256(tmp_path, expected_sha)
        tmp_path.move(dest_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    size_mb = dest_path.stat().st_size / (1024 * 1024)
    print(
        f"[DONE] Saved {dest_path} ({size_mb:.1f} MB)"
        + (" [SHA-256 verified]" if expected_sha else "")
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Fetch and verify upstream Source Han Sans/Serif Variable OTF subset fonts.",
        suggest_on_error=True,
    )
    parser.add_argument(
        "--region",
        default="jp",
        help="Target region(s) to fetch, comma-separated (e.g. jp or JP,TC; default: jp)",
    )
    parser.add_argument(
        "--style",
        choices=[*STYLES.keys(), "all"],
        default="all",
        help="Target style(s) to fetch: sans, serif, or all (default: all)",
    )
    parser.add_argument(
        "--sources-dir",
        type=Path,
        default=Path("sources"),
        help="Base directory for source fonts (default: sources)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download and overwrite existing source font files",
    )
    args = parser.parse_args()

    try:
        region_keys = parse_region_tokens(args.region)
    except ValueError as exc:
        parser.error(str(exc))
    style_keys = list(STYLES.keys()) if args.style == "all" else [args.style]

    for r_key in region_keys:
        region = REGIONS[r_key]
        for s_key in style_keys:
            style = STYLES[s_key]
            fetch_source(region, style, args.sources_dir, force=args.force)


if __name__ == "__main__":
    main()
