#!/usr/bin/env python3
"""
Package built Variable and Static fonts into release ZIP archives and generate
SHA256SUMS.txt + RELEASE_NOTES.md for GitHub Releases.

Produces 4 ZIP archives per region under `dist/releases/v<version>/`:
  - GenSouSans<REGION>-Variable-v<version>.zip
  - GenSouSans<REGION>-Static-v<version>.zip
  - GenSouSerif<REGION>-Variable-v<version>.zip
  - GenSouSerif<REGION>-Static-v<version>.zip

Usage:
  python scripts/package_release.py --region jp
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


def package_region(
    region: RegionConfig,
    style_keys: list[str],
    dist_dir: Path,
    release_dir: Path,
    version_tag: str,
    repo_root: Path,
) -> list[dict[str, str | int]]:
    doc_files = collect_doc_files(repo_root)
    assets: list[dict[str, str | int]] = []

    for s_key in style_keys:
        style = STYLES[s_key]
        family_en, family_ps, family_local = style.family_names(region)

        # 1. Variable Font ZIP
        var_dir = dist_dir / region.key / "variable"
        var_files: list[tuple[Path, str]] = [*doc_files]
        for ext in ("ttf", "woff2"):
            f_path = var_dir / f"{family_ps}-VF.{ext}"
            if f_path.exists():
                var_files.append((f_path, f_path.name))
        if len(var_files) > len(doc_files):
            stem = f"{family_ps}-Variable-{version_tag}"
            zip_path = release_dir / f"{stem}.zip"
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
        for sub in ("ttf", "woff2"):
            sub_dir = static_base / sub
            if sub_dir.exists():
                for f_path in sorted(sub_dir.glob(f"{family_ps}*.*")):
                    static_files.append((f_path, f"{sub}/{f_path.name}"))
        if len(static_files) > len(doc_files):
            stem = f"{family_ps}-Static-{version_tag}"
            zip_path = release_dir / f"{stem}.zip"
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
    assets: list[dict[str, str | int]],
) -> str:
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

    sans_style = STYLES["sans"]
    serif_style = STYLES["serif"]

    return f"""# ゲンソウフォント / GenSou Font {version_tag}

Two-axis (`wght` × `wdth`) variable and condensed static (ExtraCondensed / Condensed / SemiCondensed / Narrow / SemiNarrow) Japanese font families derived from Adobe Source Han Sans (源ノ角ゴシック) and Source Han Serif (源ノ明朝).

Adobe「源ノ角ゴシック（Source Han Sans）」および「源ノ明朝（Source Han Serif）」をベースにした、2軸（`wght` × `wdth`）のバリアブルフォントと長体スタティックフォント（ExtraCondensed / Condensed / SemiCondensed / Narrow / SemiNarrow）の日本語フォントファミリーです。

---

## Which file should I download? / どれをダウンロードすればいい？

- **`*-Variable-*.zip`（バリアブルフォント版 / Variable Font）**
  - Web（CSS `font-variation-settings` / `font-stretch`）や Figma・Illustrator・Photoshop 等で、太さ（`wght: 250–900`）と字幅（`wdth: 70–100`）をスライダーで無段階に調整したい方向け（`.ttf` / `.woff2` 同梱）。
  - Best for web typography, Figma, Adobe CC, and apps supporting continuous `wght` (`250–900`) and `wdth` (`70–100`) axes.
- **`*-Static-*.zip`（スタティックフォント版 / Static Condensed Fonts）**
  - 動画編集ソフト、プレゼンツール（PowerPoint / Keynote）、オフィスソフトなど、通常の固定フォントとして長体を使いたい方向け（5段階の字幅 × 4ウェイト＝各20書体、`.ttf` / `.woff2` 同梱）。
  - Best for desktop apps, video editors, and office suites that expect separate static font families:
    - **Widths (`wdth`)**: {widths_desc}
    - **Weights (`wght`)**: {weights_desc}

| File | Family | Type | Size |
| :--- | :--- | :---: | :---: |
{asset_rows}

---

## Upstream Source Fonts / ベースフォント仕様

- **Sans (`ゲンソウゴシック {region.code}` / `GenSou Sans {region.code}`)**:
  Based on `{sans_style.source_filename(region)}` — release `{sans_style.upstream_release_tag}` (`v{sans_style.upstream_version}`, {sans_style.upstream_variant})
- **Serif (`ゲンソウ明朝 {region.code}` / `GenSou Serif {region.code}`)**:
  Based on `{serif_style.source_filename(region)}` — release `{serif_style.upstream_release_tag}` (`v{serif_style.upstream_version}`, {serif_style.upstream_variant})

---

## SHA-256 Checksums

```text
{checksum_lines}
```
"""


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Package GenSou Font builds into release ZIPs with SHA256SUMS.txt and RELEASE_NOTES.md.",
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
    release_dir = args.dist_dir / "releases" / args.version

    assets = package_region(
        region=region,
        style_keys=style_keys,
        dist_dir=args.dist_dir,
        release_dir=release_dir,
        version_tag=args.version,
        repo_root=repo_root,
    )
    if not assets:
        raise FileNotFoundError(
            f"No built fonts found under {args.dist_dir / region.key}. Run `python scripts/build_all.py` first."
        )

    sha_path = release_dir / "SHA256SUMS.txt"
    sha_text = "\n".join(f"{a['sha256']}  {a['filename']}" for a in assets) + "\n"
    sha_path.write_text(sha_text)

    notes_path = release_dir / "RELEASE_NOTES.md"
    notes_text = generate_release_notes(args.version, region, assets)
    notes_path.write_text(notes_text)

    print(f"\n[DONE] Release artifacts written to {release_dir}/:")
    print(f"       - {len(assets)} ZIP archives")
    print(f"       - {sha_path}")
    print(f"       - {notes_path}")


if __name__ == "__main__":
    main()
