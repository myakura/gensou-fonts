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
import hashlib
from pathlib import Path
import sys
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import (
    REGIONS,
    STYLES,
    FONT_VERSION,
    WIDTH_META,
    WEIGHT_META,
    DEFAULT_STATIC_WIDTHS,
    DEFAULT_STATIC_WEIGHTS,
    RegionConfig,
    StyleConfig,
)


def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def format_size_mb(size_bytes: int) -> str:
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def create_zip_archive(
    zip_path: Path,
    root_folder: str,
    files_to_pack: list[tuple[Path, str]],
) -> tuple[int, str]:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(
        zip_path, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as zf:
        for src_path, rel_dest in files_to_pack:
            arcname = f"{root_folder}/{rel_dest}"
            zf.write(src_path, arcname=arcname)
    size_bytes = zip_path.stat().st_size
    sha256 = compute_sha256(zip_path)
    return size_bytes, sha256


def collect_doc_files(repo_root: Path) -> list[tuple[Path, str]]:
    docs: list[tuple[Path, str]] = []
    for name in ("OFL.txt", "README.md", "README.ja.md"):
        p = repo_root / name
        if p.exists():
            docs.append((p, name))
    return docs


def package_style(
    region: RegionConfig,
    style: StyleConfig,
    dist_dir: Path,
    style_release_dir: Path,
    version_tag: str,
    repo_root: Path,
) -> list[dict[str, str | int]]:
    doc_files = collect_doc_files(repo_root)
    assets: list[dict[str, str | int]] = []
    family_en, family_ps, family_local = style.family_names(region)

    # 1. Variable Font ZIP
    var_dir = dist_dir / region.key / "variable"
    var_files: list[tuple[Path, str]] = [*doc_files]
    f_path = var_dir / f"{family_ps}-VF.ttf"
    if f_path.exists():
        var_files.append((f_path, f_path.name))
    if len(var_files) > len(doc_files):
        stem = f"{family_ps}-Variable-{version_tag}"
        zip_path = style_release_dir / f"{stem}.zip"
        size_b, sha = create_zip_archive(zip_path, stem, var_files)
        print(f"[ZIP]  {zip_path.name:42s} ({format_size_mb(size_b):>7s})  sha256:{sha[:12]}...")
        assets.append(
            {
                "filename": zip_path.name,
                "kind": "Variable",
                "style": style.key,
                "family_local": family_local,
                "family_en": family_en,
                "size_mb": format_size_mb(size_b),
                "sha256": sha,
            }
        )

    # 2. Static Font ZIP
    static_base = dist_dir / region.key / "static"
    static_files: list[tuple[Path, str]] = [*doc_files]
    if static_base.exists():
        for f_path in sorted(static_base.glob(f"{family_ps}*.ttf")):
            static_files.append((f_path, f_path.name))
    if len(static_files) > len(doc_files):
        stem = f"{family_ps}-Static-{version_tag}"
        zip_path = style_release_dir / f"{stem}.zip"
        size_b, sha = create_zip_archive(zip_path, stem, static_files)
        print(f"[ZIP]  {zip_path.name:42s} ({format_size_mb(size_b):>7s})  sha256:{sha[:12]}...")
        assets.append(
            {
                "filename": zip_path.name,
                "kind": "Static",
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
    family_en, family_ps, family_local = style.family_names(region)
    release_tag = f"{style.key}-{version_tag}"

    if style.key == "sans":
        upstream_name_en = "Adobe Source Han Sans"
        upstream_name_ja = "源ノ角ゴシック（Source Han Sans）"
        style_desc_en = "sans-serif"
        style_desc_ja = "ゴシック体"
    else:
        upstream_name_en = "Adobe Source Han Serif"
        upstream_name_ja = "源ノ明朝（Source Han Serif）"
        style_desc_en = "serif"
        style_desc_ja = "明朝体"

    widths_desc = ", ".join(
        f"`{w}` ({WIDTH_META[w][0]} / {region.width_names_local.get(w, WIDTH_META[w][0])})"
        for w in DEFAULT_STATIC_WIDTHS
    )
    weights_desc = ", ".join(
        f"`{wt}` ({WEIGHT_META[wt][0]})" for wt in DEFAULT_STATIC_WEIGHTS
    )

    asset_rows = "\n".join(
        f"| **`{a['filename']}`** | {a['family_local']}<br>(`{a['family_en']}`) | **{a['kind']}** | {a['size_mb']} |"
        for a in assets
    )
    checksum_lines = "\n".join(f"{a['sha256']}  {a['filename']}" for a in assets)

    return f"""# {family_local} / {family_en} {version_tag} (`{release_tag}`)

Two-axis (`wght` × `wdth`) variable and condensed static (ExtraCondensed / Condensed / SemiCondensed / Narrow / SemiNarrow) Japanese {style_desc_en} font family derived from {upstream_name_en} ({upstream_name_ja}).

Adobe「{upstream_name_ja}」をベースにした、2軸（`wght` × `wdth`）のバリアブルフォントと長体スタティックフォント（ExtraCondensed / Condensed / SemiCondensed / Narrow / SemiNarrow）の日本語{style_desc_ja}フォントファミリーです。

---

## Which file should I download? / どれをダウンロードすればいい？

- **`{family_ps}-Variable-{version_tag}.zip`（バリアブルフォント版 / Variable Font）**
  - Figma・Illustrator・Photoshop 等で、太さ（`wght: 250–900`）と字幅（`wdth: 70–100`）をスライダーで無段階に調整したい方向け（`.ttf` 同梱）。
  - Best for Figma, Adobe CC, and apps supporting continuous `wght` (`250–900`) and `wdth` (`70–100`) axes.
- **`{family_ps}-Static-{version_tag}.zip`（スタティックフォント版 / Static Condensed Fonts）**
  - 動画編集ソフト、プレゼンツール（PowerPoint / Keynote）、オフィスソフトなど、通常の固定フォントとして長体を使いたい方向け（5段階の字幅 × 4ウェイト＝20書体、`.ttf` 同梱）。
  - Best for desktop apps, video editors, and office suites that expect separate static font families:
    - **Widths (`wdth`)**: {widths_desc}
    - **Weights (`wght`)**: {weights_desc}

| File | Family | Type | Size |
| :--- | :--- | :---: | :---: |
{asset_rows}

---

## Upstream Source Font / ベースフォント仕様

- **{family_local} (`{family_en}`)**:
  Based on `{style.source_filename(region)}` — release `{style.upstream_release_tag}` (`v{style.upstream_version}`, {style.upstream_variant})

---

## SHA-256 Checksums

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
) -> dict[str, list[dict[str, str | int]]]:
    results: dict[str, list[dict[str, str | int]]] = {}
    for s_key in style_keys:
        style = STYLES[s_key]
        style_release_dir = releases_base_dir / f"{style.key}-{version_tag}"
        assets = package_style(
            region=region,
            style=style,
            dist_dir=dist_dir,
            style_release_dir=style_release_dir,
            version_tag=version_tag,
            repo_root=repo_root,
        )
        if not assets:
            continue

        sha_path = style_release_dir / "SHA256SUMS.txt"
        sha_text = "\n".join(f"{a['sha256']}  {a['filename']}" for a in assets) + "\n"
        sha_path.write_text(sha_text)

        notes_path = style_release_dir / "RELEASE_NOTES.md"
        notes_text = generate_release_notes(version_tag, region, style, assets)
        notes_path.write_text(notes_text)

        print(f"[DONE] {style.label_en} release bundle written to {style_release_dir}/:")
        print(f"       - {len(assets)} ZIP archives")
        print(f"       - {sha_path}")
        print(f"       - {notes_path}")
        results[s_key] = assets

    return results


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Package GenSou Font builds into per-style release bundles with SHA256SUMS.txt and RELEASE_NOTES.md.",
        suggest_on_error=True,
    )
    parser.add_argument(
        "--region",
        choices=list(REGIONS.keys()),
        default="jp",
        help="Target region to package (default: jp)",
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
    region = REGIONS[args.region]
    style_keys = list(STYLES.keys()) if args.style == "all" else [args.style]
    releases_base_dir = args.dist_dir / "releases"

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
