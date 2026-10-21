#!/usr/bin/env python3
"""
Package built Variable and Static fonts into per-style release bundles with
ZIP archives, SHA256SUMS.txt, and style-specific RELEASE_NOTES.md for GitHub Releases.

Produces separate release directories per style under `dist/releases/`:
  - dist/releases/sans-v<version>/
      - GenSouSans<REGION>-Variable-v<version>.zip
      - GenSouSans<REGION>-Static-v<version>.zip
      - SHA256SUMS.txt
      - RELEASE_NOTES.md
  - dist/releases/serif-v<version>/
      - GenSouSerif<REGION>-Variable-v<version>.zip
      - GenSouSerif<REGION>-Static-v<version>.zip
      - SHA256SUMS.txt
      - RELEASE_NOTES.md

Usage:
  python scripts/package_release.py --region jp
  python scripts/package_release.py --region jp --style sans
"""

import argparse
import datetime
import os
from pathlib import Path
import shutil
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import (
    REGIONS,
    STYLES,
    FONT_VERSION,
    RegionConfig,
    StyleConfig,
    compute_sha256,
    ensure_source_date_epoch,
    ensure_supported_region,
    parse_region_tokens,
)


def format_size_mb(size_bytes: int) -> str:
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def get_reproducible_zip_datetime() -> tuple[int, int, int, int, int, int]:
    epoch = ensure_source_date_epoch()
    dt = datetime.datetime.fromtimestamp(epoch, tz=datetime.UTC)
    return (dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second)


def create_zip_archive(
    zip_path: Path,
    root_folder: str,
    files_to_pack: list[tuple[Path, str]],
    inline_texts: list[tuple[str, str]] | None = None,
) -> tuple[int, str]:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    zip_dt = get_reproducible_zip_datetime()
    with zipfile.ZipFile(
        zip_path, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as zf:
        for rel_dest, text_content in inline_texts or []:
            info = zipfile.ZipInfo(filename=f"{root_folder}/{rel_dest}", date_time=zip_dt)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.compress_level = 9
            info.external_attr = 0o100644 << 16
            zf.writestr(info, text_content.encode("utf-8"))
        for src_path, rel_dest in files_to_pack:
            info = zipfile.ZipInfo(filename=f"{root_folder}/{rel_dest}", date_time=zip_dt)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.compress_level = 9
            info.external_attr = 0o100644 << 16
            zf.writestr(info, src_path.read_bytes())
    size_bytes = zip_path.stat().st_size
    sha256 = compute_sha256(zip_path)
    return size_bytes, sha256


def render_style_ofl_text(repo_root: Path, style: StyleConfig) -> str:
    ofl_path = repo_root / "OFL.txt"
    text = ofl_path.read_text(encoding="utf-8")
    return text.replace(
        "Copyright 2014-2025 Adobe",
        f"Copyright {style.copyright_years} Adobe",
        1,
    )


def collect_doc_files(repo_root: Path) -> list[tuple[Path, str]]:
    docs: list[tuple[Path, str]] = []
    for name in ("LICENSE", "README.md", "README.ja.md"):
        p = repo_root / name
        if p.exists():
            docs.append((p, name))
    return docs


def count_static_dimensions(
    family_ps: str,
    ttf_paths: list[Path],
    manifest: list[dict[str, str | int]] | None,
) -> tuple[int, int]:
    if manifest:
        n_widths = len({int(m["wdth"]) for m in manifest})
        n_weights = len({int(m["wght"]) for m in manifest})
        return n_widths, n_weights
    widths_seen: set[str] = set()
    weights_seen: set[str] = set()
    for p in ttf_paths:
        stem = p.stem
        if stem.startswith(family_ps) and "-" in stem:
            rest = stem[len(family_ps) :]
            w_part, wt_part = rest.split("-", 1)
            widths_seen.add(w_part)
            weights_seen.add(wt_part)
    return len(widths_seen), len(weights_seen)


def package_style(
    region: RegionConfig,
    style: StyleConfig,
    dist_dir: Path,
    style_release_dir: Path,
    version_tag: str,
    repo_root: Path,
    static_manifest: list[dict[str, str | int]] | None = None,
    include_static: bool = True,
) -> list[dict[str, str | int]]:
    doc_files = collect_doc_files(repo_root)
    ofl_inline = [("OFL.txt", render_style_ofl_text(repo_root, style))]
    assets: list[dict[str, str | int]] = []
    family_en, family_ps, family_local = style.family_names(region)

    var_dir = dist_dir / region.key / "variable"
    f_path = var_dir / f"{family_ps}-VF.ttf"
    if not f_path.exists():
        raise FileNotFoundError(
            f"Missing Variable Font for '{style.key}': {f_path}"
        )

    static_ttfs: list[Path] = []
    if include_static:
        if static_manifest is not None:
            if not static_manifest:
                raise FileNotFoundError(
                    f"Static manifest for '{style.key}' is empty."
                )
            manifest_paths = [Path(str(m["ttf_path"])) for m in static_manifest]
            missing = [str(p) for p in manifest_paths if not p.exists()]
            if missing:
                raise FileNotFoundError(
                    f"Missing static font file(s) referenced in manifest for '{style.key}': {missing}"
                )
            static_ttfs = manifest_paths
        else:
            static_base = dist_dir / region.key / "static"
            if static_base.exists():
                static_ttfs = sorted(static_base.glob(f"{family_ps}*.ttf"))
            if not static_ttfs:
                raise FileNotFoundError(
                    f"Missing static font files for '{style.key}' in {static_base}"
                )

    if style_release_dir.exists():
        for stale_zip in style_release_dir.glob(f"{family_ps}-*.zip"):
            stale_zip.unlink()

    # 1. Variable Font ZIP
    var_files: list[tuple[Path, str]] = [*doc_files, (f_path, f_path.name)]
    stem = f"{family_ps}-Variable-{version_tag}"
    zip_path = style_release_dir / f"{stem}.zip"
    size_b, sha = create_zip_archive(zip_path, stem, var_files, inline_texts=ofl_inline)
    print(f"[ZIP]  {zip_path.name:42s} ({format_size_mb(size_b):>7s})  sha256:{sha[:12]}...")
    assets.append(
        {
            "filename": zip_path.name,
            "kind": "Variable",
            "description": "Variable / バリアブルフォント (`wght: 250–900`, `wdth: 70–100`, `.ttf`)",
            "style": style.key,
            "family_local": family_local,
            "family_en": family_en,
            "size_mb": format_size_mb(size_b),
            "sha256": sha,
        }
    )

    # 2. Static Font ZIP
    if include_static:
        static_files: list[tuple[Path, str]] = [
            *doc_files,
            *((p, p.name) for p in static_ttfs),
        ]
        n_widths, n_weights = count_static_dimensions(
            family_ps, static_ttfs, static_manifest
        )
        stem = f"{family_ps}-Static-{version_tag}"
        zip_path = style_release_dir / f"{stem}.zip"
        size_b, sha = create_zip_archive(
            zip_path, stem, static_files, inline_texts=ofl_inline
        )
        print(
            f"[ZIP]  {zip_path.name:42s} ({format_size_mb(size_b):>7s})  sha256:{sha[:12]}..."
        )
        assets.append(
            {
                "filename": zip_path.name,
                "kind": "Static",
                "description": (
                    f"Static / スタティックフォント "
                    f"({n_widths} widths × {n_weights} weights, `.ttf`)"
                ),
                "style": style.key,
                "family_local": family_local,
                "family_en": family_en,
                "size_mb": format_size_mb(size_b),
                "sha256": sha,
            }
        )

    return assets


def generate_release_notes(
    version_tag: str,
    region: RegionConfig,
    style: StyleConfig,
    assets: list[dict[str, str | int]],
) -> str:
    family_en, _, family_local = style.family_names(region)
    src_file = style.source_filename(region)

    file_lines = "\n".join(
        f"- `{a['filename']}` ({a['size_mb']}) — {a.get('description', a['kind'])}"
        for a in assets
    )
    checksum_lines = "\n".join(f"{a['sha256']}  {a['filename']}" for a in assets)

    return f"""# {family_local} / {family_en} {version_tag}

See [README.md](../../blob/main/README.md) for font specifications and package details. / フォント仕様やパッケージ構成の詳細は [README.ja.md](../../blob/main/README.ja.md) を参照してください。

## Changes / 変更点

<!-- TODO: Summarize changes from git commit log -->
- TBD

## Files / ファイル

{file_lines}

Base font: `{src_file}` (`{style.upstream_release_tag}`, v{style.upstream_version})

## SHA-256

```text
{checksum_lines}
```
"""


def package_region(
    region: RegionConfig,
    style_keys: list[str],
    dist_dir: Path,
    releases_base_dir: Path,
    version_tag: str,
    repo_root: Path,
    static_manifests: dict[str, list[dict[str, str | int]]] | None = None,
    include_static: bool = True,
) -> dict[str, list[dict[str, str | int]]]:
    ensure_supported_region(region)
    releases_base_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, list[dict[str, str | int]]] = {}
    for s_key in style_keys:
        style = STYLES[s_key]
        style_release_dir = releases_base_dir / f"{style.key}-{version_tag}"
        style_manifest = (
            static_manifests.get(s_key) if static_manifests is not None else None
        )
        with tempfile.TemporaryDirectory(
            prefix=f".{style.key}-{version_tag}.staging-",
            dir=releases_base_dir,
        ) as tmp_dir_str:
            staging_dir = Path(tmp_dir_str)
            assets = package_style(
                region=region,
                style=style,
                dist_dir=dist_dir,
                style_release_dir=staging_dir,
                version_tag=version_tag,
                repo_root=repo_root,
                static_manifest=style_manifest,
                include_static=include_static,
            )

            sha_path = staging_dir / "SHA256SUMS.txt"
            sha_text = "\n".join(f"{a['sha256']}  {a['filename']}" for a in assets) + "\n"
            sha_path.write_text(sha_text, encoding="utf-8")

            notes_path = staging_dir / "RELEASE_NOTES.md"
            notes_text = generate_release_notes(version_tag, region, style, assets)
            notes_path.write_text(notes_text, encoding="utf-8")

            backup_dir = releases_base_dir / f".{style.key}-{version_tag}.old-{os.getpid()}"
            if backup_dir.exists():
                shutil.rmtree(backup_dir)
            had_existing = style_release_dir.exists()
            if had_existing:
                style_release_dir.replace(backup_dir)
            try:
                staging_dir.replace(style_release_dir)
                staging_dir.mkdir(parents=True, exist_ok=True)
            except Exception:
                if had_existing and backup_dir.exists() and not style_release_dir.exists():
                    backup_dir.replace(style_release_dir)
                raise
            finally:
                if backup_dir.exists():
                    shutil.rmtree(backup_dir)

        final_sha_path = style_release_dir / "SHA256SUMS.txt"
        final_notes_path = style_release_dir / "RELEASE_NOTES.md"
        print(f"[DONE] {style.label_en} release bundle written to {style_release_dir}/:")
        print(f"       - {len(assets)} ZIP archives")
        print(f"       - {final_sha_path}")
        print(f"       - {final_notes_path}")
        results[s_key] = assets

    return results


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Package GenSou Font builds into per-style release bundles with SHA256SUMS.txt and RELEASE_NOTES.md.",
        suggest_on_error=True,
    )
    parser.add_argument(
        "--region",
        default="jp",
        help="Target region(s) to package, comma-separated (e.g. jp or JP,TC; default: jp)",
    )
    parser.add_argument(
        "--style",
        choices=[*STYLES.keys(), "all"],
        default="all",
        help="Target style(s) to package: sans, serif, or all (default: all)",
    )
    parser.add_argument(
        "--dist-dir",
        type=Path,
        default=Path("dist"),
        help="Base distribution directory (default: dist)",
    )
    parser.add_argument(
        "--version",
        default=f"v{FONT_VERSION}",
        help=f"Release version tag (default: v{FONT_VERSION})",
    )
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    try:
        region_keys = parse_region_tokens(args.region)
    except ValueError as exc:
        parser.error(str(exc))
    style_keys = list(STYLES.keys()) if args.style == "all" else [args.style]
    releases_base_dir = args.dist_dir / "releases"

    for r_key in region_keys:
        region = REGIONS[r_key]
        results = package_region(
            region=region,
            style_keys=style_keys,
            dist_dir=args.dist_dir,
            releases_base_dir=releases_base_dir,
            version_tag=args.version,
            repo_root=repo_root,
        )
        if not results:
            raise FileNotFoundError(
                f"No built fonts found under {args.dist_dir / region.key}. Run `python scripts/build_all.py` first."
            )


if __name__ == "__main__":
    main()
