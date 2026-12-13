"""
Package built Variable and Static fonts into per-style release bundles with
ZIP archives, SHA256SUMS.txt, and style-specific RELEASE_NOTES.md for GitHub Releases.

Static manifests must be non-empty and contain every `wdth` x `wght` combination in
their width x weight matrix exactly once before packaging begins.

Produces separate release directories per region and style under `dist/releases/<region>/`:
  - dist/releases/<region>/sans-v<version>/
      - GenSouSans<REGION>-Variable-v<version>.zip
      - GenSouSans<REGION>-Static-v<version>.zip
      - SHA256SUMS.txt
      - RELEASE_NOTES.md
  - dist/releases/<region>/serif-v<version>/
      - GenSouSerif<REGION>-Variable-v<version>.zip
      - GenSouSerif<REGION>-Static-v<version>.zip
      - SHA256SUMS.txt
      - RELEASE_NOTES.md

Usage:
  python scripts/tools/package_release.py --region jp
  python scripts/tools/package_release.py --region jp --style sans
"""

import argparse
import datetime
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.build.export_static import ManifestEntry, static_manifest_path
from scripts.config import (
    FONT_VERSION,
    REGIONS,
    STYLES,
    RegionConfig,
    StyleConfig,
    compute_sha256,
    ensure_source_date_epoch,
    ensure_supported_region,
    parse_region_tokens,
)

_VERSION_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


@dataclass(frozen=True, slots=True)
class ReleaseAsset:
    filename: str
    kind: str
    description: str
    size_mb: str
    sha256: str


def validate_version_tag(version_tag: str) -> str:
    tag = version_tag.strip()
    if not tag or ".." in tag or not _VERSION_TAG_RE.match(tag):
        raise ValueError(
            f"Invalid version tag {version_tag!r}: must start with an alphanumeric character "
            f"and contain only ASCII letters, digits, '.', '_', or '-' (no '..' or path separators)."
        )
    return tag


def format_size_mb(size_bytes: int) -> str:
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def create_zip_archive(
    zip_path: Path,
    root_folder: str,
    files_to_pack: list[tuple[Path, str]],
    inline_texts: list[tuple[str, str]] | None = None,
) -> tuple[int, str]:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    dt = datetime.datetime.fromtimestamp(ensure_source_date_epoch(), tz=datetime.UTC)
    zip_dt = (dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second)
    with zipfile.ZipFile(
        zip_path, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as zf:
        entries: list[tuple[str, bytes]] = [
            *((rel, txt.encode("utf-8")) for rel, txt in (inline_texts or [])),
            *((rel, src.read_bytes()) for src, rel in files_to_pack),
        ]
        for rel_dest, payload in entries:
            info = zipfile.ZipInfo(
                filename=f"{root_folder}/{rel_dest}", date_time=zip_dt
            )
            info.compress_type = zipfile.ZIP_DEFLATED
            info.compress_level = 9
            info.external_attr = 0o100644 << 16
            zf.writestr(info, payload)
    return zip_path.stat().st_size, compute_sha256(zip_path)


_OFL_COPYRIGHT_NEEDLE = "Copyright 2014-2025 Adobe"


def render_style_ofl_text(repo_root: Path, style: StyleConfig) -> str:
    ofl_path = repo_root / "OFL.txt"
    text = ofl_path.read_text(encoding="utf-8")
    count = text.count(_OFL_COPYRIGHT_NEEDLE)
    if count != 1:
        raise ValueError(
            f"Expected {_OFL_COPYRIGHT_NEEDLE!r} exactly once in {ofl_path}, found {count}."
        )
    return text.replace(
        _OFL_COPYRIGHT_NEEDLE, f"Copyright {style.copyright_years} Adobe", 1
    )


def collect_doc_files(repo_root: Path) -> list[tuple[Path, str]]:
    docs: list[tuple[Path, str]] = []
    for name in ("LICENSE", "README.md", "README.ja.md"):
        doc_path = repo_root / name
        if not doc_path.exists():
            raise FileNotFoundError(
                f"Missing required release document '{name}': {doc_path}"
            )
        docs.append((doc_path, name))
    return docs


def load_static_manifest(
    static_dir: Path,
    style: StyleConfig,
) -> list[ManifestEntry]:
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
    for item in loaded:
        if not isinstance(item, dict) or "ttf_path" not in item:
            raise ValueError(
                f"Invalid static manifest entry for '{style.key}' in {manifest_path}: expected object with 'ttf_path'."
            )
        raw_path = Path(str(item["ttf_path"]))
        ttf_path = raw_path if raw_path.is_absolute() else static_dir / raw_path
        resolved.append(ManifestEntry(**{**item, "ttf_path": ttf_path}))
    return resolved


def _validate_static_manifest_matrix(
    static_manifest: list[ManifestEntry],
    style: StyleConfig,
) -> tuple[int, int]:
    """
    Validate that `static_manifest` contains every `(wdth, wght)` combination
    in its `widths` x `weights` matrix exactly once, returning `(n_widths, n_weights)`.
    """
    widths = sorted({m.wdth for m in static_manifest})
    weights = sorted({m.wght for m in static_manifest})
    pair_counts = Counter((m.wdth, m.wght) for m in static_manifest)
    duplicates = sorted(pair for pair, count in pair_counts.items() if count > 1)
    missing = [
        (wdth, wght)
        for wdth in widths
        for wght in weights
        if (wdth, wght) not in pair_counts
    ]
    if duplicates or missing:
        details: list[str] = []
        if missing:
            missing_str = ", ".join(
                f"(wdth={wdth}, wght={wght})" for wdth, wght in missing
            )
            details.append(f"missing {len(missing)} pair(s): {missing_str}")
        if duplicates:
            dup_str = ", ".join(
                f"(wdth={wdth}, wght={wght}) x{pair_counts[(wdth, wght)]}"
                for wdth, wght in duplicates
            )
            details.append(f"duplicate pair(s): {dup_str}")
        expected_total = len(widths) * len(weights)
        raise ValueError(
            f"Invalid static font matrix for '{style.key}': "
            f"expected {len(widths)} widths × {len(weights)} weights ({expected_total} unique entries), "
            f"got {len(static_manifest)} ({'; '.join(details)})."
        )
    return len(widths), len(weights)


def package_style(
    region: RegionConfig,
    style: StyleConfig,
    dist_dir: Path,
    style_release_dir: Path,
    version_tag: str,
    repo_root: Path,
    static_manifest: list[ManifestEntry] | None = None,
    include_static: bool = True,
) -> list[ReleaseAsset]:
    """
    Package Variable (and, when `include_static` is true, Static) release ZIPs for a style.

    When `include_static` is enabled, the supplied or on-disk static manifest must be
    non-empty, contain every `wdth` x `wght` combination in its matrix exactly once, and
    reference existing `.ttf` files.
    """
    doc_files = collect_doc_files(repo_root)
    ofl_inline = [("OFL.txt", render_style_ofl_text(repo_root, style))]
    assets: list[ReleaseAsset] = []
    _, family_ps, _ = style.family_names(region)

    f_path = dist_dir / region.key / "variable" / f"{family_ps}-VF.ttf"
    if not f_path.exists():
        raise FileNotFoundError(f"Missing Variable Font for '{style.key}': {f_path}")

    static_ttfs: list[Path] = []
    matrix_shape: tuple[int, int] | None = None
    if include_static:
        if static_manifest is None:
            static_manifest = load_static_manifest(
                dist_dir / region.key / "static" / style.key, style
            )
        if not static_manifest:
            raise FileNotFoundError(f"Static manifest for '{style.key}' is empty.")
        matrix_shape = _validate_static_manifest_matrix(static_manifest, style)
        static_ttfs = [m.ttf_path for m in static_manifest]
        missing = [str(p) for p in static_ttfs if not p.exists()]
        if missing:
            raise FileNotFoundError(
                f"Missing static font file(s) referenced in manifest for '{style.key}': {missing}"
            )

    def _pack_bundle(kind: str, desc: str, font_paths: list[Path]) -> None:
        stem = f"{family_ps}-{kind}-{version_tag}"
        zip_path = style_release_dir / f"{stem}.zip"
        files = [*doc_files, *((p, p.name) for p in font_paths)]
        size_b, sha = create_zip_archive(zip_path, stem, files, inline_texts=ofl_inline)
        print(
            f"[ZIP]  {zip_path.name:42s} ({format_size_mb(size_b):>7s})  sha256:{sha[:12]}..."
        )
        assets.append(
            ReleaseAsset(
                filename=zip_path.name,
                kind=kind,
                description=desc,
                size_mb=format_size_mb(size_b),
                sha256=sha,
            )
        )

    _pack_bundle(
        "Variable",
        "Variable / バリアブルフォント (`wght: 250–900`, `wdth: 70–100`, `.ttf`)",
        [f_path],
    )
    if include_static:
        assert matrix_shape is not None
        n_widths, n_weights = matrix_shape
        _pack_bundle(
            "Static",
            f"Static / スタティックフォント ({n_widths} widths × {n_weights} weights, `.ttf`)",
            static_ttfs,
        )

    return assets


def generate_release_notes(
    version_tag: str,
    region: RegionConfig,
    style: StyleConfig,
    assets: list[ReleaseAsset],
) -> str:
    family_en, _, family_local = style.family_names(region)
    src_file = style.source_filename(region)
    file_lines = "\n".join(
        f"- `{a.filename}` ({a.size_mb}) — {a.description}" for a in assets
    )
    checksum_lines = "\n".join(f"{a.sha256}  {a.filename}" for a in assets)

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
    static_manifests: dict[str, list[ManifestEntry]] | None = None,
    include_static: bool = True,
) -> dict[str, list[ReleaseAsset]]:
    ensure_supported_region(region)
    version_tag = validate_version_tag(version_tag)
    region_releases_dir = releases_base_dir / region.key
    region_releases_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, list[ReleaseAsset]] = {}
    for s_key in style_keys:
        style = STYLES[s_key]
        style_release_dir = region_releases_dir / f"{style.key}-{version_tag}"
        style_manifest = (
            static_manifests.get(s_key) if static_manifests is not None else None
        )
        with tempfile.TemporaryDirectory(
            prefix=f".{style.key}-{version_tag}.staging-",
            dir=region_releases_dir,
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

            sha_text = "\n".join(f"{a.sha256}  {a.filename}" for a in assets) + "\n"
            (staging_dir / "SHA256SUMS.txt").write_text(sha_text, encoding="utf-8")
            (staging_dir / "RELEASE_NOTES.md").write_text(
                generate_release_notes(version_tag, region, style, assets),
                encoding="utf-8",
            )

            backup_dir = (
                region_releases_dir / f".{style.key}-{version_tag}.old-{os.getpid()}"
            )
            if backup_dir.exists():
                shutil.rmtree(backup_dir)
            had_existing = style_release_dir.exists()
            if had_existing:
                style_release_dir.replace(backup_dir)
            try:
                staging_dir.replace(style_release_dir)
                staging_dir.mkdir(parents=True, exist_ok=True)
            except Exception:
                if (
                    had_existing
                    and backup_dir.exists()
                    and not style_release_dir.exists()
                ):
                    backup_dir.replace(style_release_dir)
                raise
            finally:
                if backup_dir.exists():
                    shutil.rmtree(backup_dir)

        print(
            f"[DONE] {style.label_en} release bundle written to {style_release_dir}/:"
        )
        print(f"       - {len(assets)} ZIP archives")
        print(f"       - {style_release_dir / 'SHA256SUMS.txt'}")
        print(f"       - {style_release_dir / 'RELEASE_NOTES.md'}")
        results[s_key] = assets

    return results


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Package GenSou Fonts builds into per-style release bundles with SHA256SUMS.txt and RELEASE_NOTES.md.",
        suggest_on_error=True,
    )
    parser.add_argument(
        "--region",
        default="jp",
        help="Target supported region(s), comma-separated or 'all' (default: jp)",
    )
    parser.add_argument("--style", choices=[*STYLES.keys(), "all"], default="all")
    parser.add_argument("--dist-dir", type=Path, default=Path("dist"))
    parser.add_argument("--version", default=f"v{FONT_VERSION}")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[2]
    try:
        region_keys = parse_region_tokens(args.region)
        version_tag = validate_version_tag(args.version)
    except ValueError as exc:
        parser.error(str(exc))
    style_keys = list(STYLES.keys()) if args.style == "all" else [args.style]
    releases_base_dir = args.dist_dir / "releases"

    for r_key in region_keys:
        region = REGIONS[r_key]
        package_region(
            region=region,
            style_keys=style_keys,
            dist_dir=args.dist_dir,
            releases_base_dir=releases_base_dir,
            version_tag=version_tag,
            repo_root=repo_root,
        )


if __name__ == "__main__":
    main()
