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
import contextlib
import datetime
import os
import re
import sys
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.build.export_static import (
    ManifestEntry,
    load_static_manifest,
    validate_static_manifest_entries,
)
from scripts.config import (
    DEFAULT_STATIC_WEIGHTS,
    DEFAULT_STATIC_WIDTHS,
    FONT_VERSION,
    REGIONS,
    STYLES,
    RegionConfig,
    StyleConfig,
    compute_sha256,
    ensure_source_date_epoch,
    ensure_supported_region,
    parse_region_tokens,
    replace_dir_atomic,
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


REQUIRED_RELEASE_DOCS: tuple[str, ...] = (
    "LICENSE",
    "README.md",
    "README.ja.md",
    "docs/limitations.md",
    "docs/limitations.ja.md",
    "sources/README.md",
    "sources/README.ja.md",
)


def collect_doc_files(repo_root: Path) -> list[tuple[Path, str]]:
    docs: list[tuple[Path, str]] = []
    for rel_name in REQUIRED_RELEASE_DOCS:
        doc_path = repo_root / rel_name
        if not doc_path.exists():
            raise FileNotFoundError(
                f"Missing required release document '{rel_name}': {doc_path}"
            )
        docs.append((doc_path, rel_name))
    return docs


def _validate_static_manifest_matrix(
    static_manifest: list[ManifestEntry],
    style: StyleConfig,
    region: RegionConfig | None = None,
    *,
    expected_vf_sha256: str | None = None,
    expected_font_version: str | None = None,
    require_vf_provenance: bool = False,
    allow_custom_matrix: bool = False,
) -> tuple[int, int]:
    """
    Validate static manifest entries against the default 16-font release matrix
    (or any complete `widths` x `weights` matrix when `allow_custom_matrix` is
    true), returning `(n_widths, n_weights)`.
    """
    errors, matrix_shape = validate_static_manifest_entries(
        static_manifest,
        style,
        region=region,
        require_complete_matrix=True,
        expected_wdth=None if allow_custom_matrix else DEFAULT_STATIC_WIDTHS,
        expected_wght=None if allow_custom_matrix else DEFAULT_STATIC_WEIGHTS,
        expected_vf_sha256=expected_vf_sha256,
        expected_font_version=expected_font_version,
        require_vf_provenance=require_vf_provenance,
    )
    if errors or matrix_shape is None:
        raise ValueError(
            f"Invalid static font matrix for '{style.key}': {'; '.join(errors)}."
        )
    return matrix_shape


def package_style(
    region: RegionConfig,
    style: StyleConfig,
    dist_dir: Path,
    style_release_dir: Path,
    version_tag: str,
    repo_root: Path,
    static_manifest: list[ManifestEntry] | None = None,
    include_static: bool = True,
    allow_custom_matrix: bool = False,
) -> list[ReleaseAsset]:
    """
    Package Variable (and, when `include_static` is true, Static) release ZIPs for a style.

    When `include_static` is enabled, the supplied or on-disk static manifest must match
    the default release width x weight matrix (or any complete matrix when
    `allow_custom_matrix` is true), match the current VF SHA-256 and `FONT_VERSION`,
    and reference existing `.ttf` files.
    """
    doc_files = collect_doc_files(repo_root)
    ofl_inline = [("OFL.txt", render_style_ofl_text(repo_root, style))]
    assets: list[ReleaseAsset] = []
    _, family_ps, _ = style.family_names(region)

    f_path = style.vf_path(dist_dir, region)
    if not f_path.exists():
        raise FileNotFoundError(f"Missing Variable Font for '{style.key}': {f_path}")
    vf_sha256 = compute_sha256(f_path)

    static_ttfs: list[Path] = []
    matrix_shape: tuple[int, int] | None = None
    if include_static:
        if static_manifest is None:
            static_manifest = load_static_manifest(
                dist_dir / region.key / "static" / style.key, style
            )
        if not static_manifest:
            raise FileNotFoundError(f"Static manifest for '{style.key}' is empty.")
        matrix_shape = _validate_static_manifest_matrix(
            static_manifest,
            style,
            region=region,
            expected_vf_sha256=vf_sha256,
            expected_font_version=FONT_VERSION,
            require_vf_provenance=True,
            allow_custom_matrix=allow_custom_matrix,
        )
        static_ttfs = [m.ttf_path for m in static_manifest]
        missing = [str(p) for p in static_ttfs if not p.exists()]
        if missing:
            raise FileNotFoundError(
                f"Missing static font file(s) referenced in manifest for '{style.key}': {missing}"
            )

    bundle_specs: list[tuple[str, str, list[Path]]] = [
        (
            "Variable",
            "Variable / バリアブルフォント (`wght: 250–900`, `wdth: 70–100`, `.ttf`)",
            [f_path],
        )
    ]
    if include_static:
        assert matrix_shape is not None
        n_widths, n_weights = matrix_shape
        bundle_specs.append(
            (
                "Static",
                f"Static / スタティックフォント ({n_widths} widths × {n_weights} weights, `.ttf`)",
                static_ttfs,
            )
        )

    def _pack_bundle(spec: tuple[str, str, list[Path]]) -> ReleaseAsset:
        kind, desc, font_paths = spec
        stem = f"{family_ps}-{kind}-{version_tag}"
        zip_path = style_release_dir / f"{stem}.zip"
        files = [*doc_files, *((p, p.name) for p in font_paths)]
        size_b, sha = create_zip_archive(zip_path, stem, files, inline_texts=ofl_inline)
        return ReleaseAsset(
            filename=zip_path.name,
            kind=kind,
            description=desc,
            size_mb=format_size_mb(size_b),
            sha256=sha,
        )

    if len(bundle_specs) > 1:
        with ThreadPoolExecutor(max_workers=len(bundle_specs)) as pool:
            assets.extend(pool.map(_pack_bundle, bundle_specs))
    else:
        assets.append(_pack_bundle(bundle_specs[0]))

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

See [README.md](https://github.com/myakura/gensou-fonts/blob/main/README.md) for font specifications and package details. / フォント仕様やパッケージ構成の詳細は [README.ja.md](https://github.com/myakura/gensou-fonts/blob/main/README.ja.md) を参照してください。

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


def verify_staged_release_bundle(
    staging_dir: Path,
    assets: list[ReleaseAsset],
    static_manifest: list[ManifestEntry] | None = None,
) -> None:
    """
    Verify exact set equality between packaged release assets, on-disk `.zip`
    files, `SHA256SUMS.txt` checksums, and (when present) static manifest TTFs.
    """
    expected_zips = {a.filename: a for a in assets}
    actual_zips = {p.name: p for p in staging_dir.glob("*.zip")}
    if set(actual_zips) != set(expected_zips):
        raise ValueError(
            f"Release ZIP set mismatch in {staging_dir}: "
            f"on-disk={sorted(actual_zips)}, expected={sorted(expected_zips)}"
        )

    sha_path = staging_dir / "SHA256SUMS.txt"
    if not sha_path.exists():
        raise FileNotFoundError(f"Missing SHA256SUMS.txt in {staging_dir}")
    sha_entries: dict[str, str] = {}
    for raw_line in sha_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 2:
            raise ValueError(f"Malformed SHA256SUMS.txt line: {raw_line!r}")
        digest, fname = parts
        if fname in sha_entries:
            raise ValueError(f"Duplicate SHA256SUMS.txt entry for {fname!r}")
        sha_entries[fname] = digest

    if set(sha_entries) != set(expected_zips):
        raise ValueError(
            f"SHA256SUMS.txt file set mismatch: "
            f"checksums={sorted(sha_entries)}, expected={sorted(expected_zips)}"
        )
    for fname, asset in expected_zips.items():
        actual_sha = compute_sha256(actual_zips[fname])
        if sha_entries[fname] != asset.sha256 or actual_sha != asset.sha256:
            raise ValueError(
                f"SHA-256 mismatch for release archive {fname}: "
                f"manifest={asset.sha256}, sums={sha_entries[fname]}, disk={actual_sha}"
            )

    if static_manifest is not None:
        static_assets = [a for a in assets if a.kind == "Static"]
        if len(static_assets) != 1:
            raise ValueError(
                f"Expected exactly 1 Static ZIP when static_manifest is present, got {len(static_assets)}"
            )
        static_zip_path = actual_zips[static_assets[0].filename]
        with zipfile.ZipFile(static_zip_path) as zf:
            packed_ttfs = [
                Path(name).name for name in zf.namelist() if name.endswith(".ttf")
            ]
        expected_ttfs = [m.ttf_path.name for m in static_manifest]
        if len(packed_ttfs) != len(set(packed_ttfs)) or sorted(packed_ttfs) != sorted(
            expected_ttfs
        ):
            raise ValueError(
                f"Static ZIP TTF set mismatch against manifest: "
                f"zip={sorted(packed_ttfs)}, manifest={sorted(expected_ttfs)}"
            )


def package_region(
    region: RegionConfig,
    style_keys: list[str],
    dist_dir: Path,
    releases_base_dir: Path,
    version_tag: str,
    repo_root: Path,
    static_manifests: dict[str, list[ManifestEntry]] | None = None,
    include_static: bool = True,
    allow_custom_matrix: bool = False,
) -> dict[str, list[ReleaseAsset]]:
    ensure_supported_region(region)
    version_tag = validate_version_tag(version_tag)
    region_releases_dir = releases_base_dir / region.key
    region_releases_dir.mkdir(parents=True, exist_ok=True)

    def _stage_one_style(
        item: tuple[str, Path],
    ) -> tuple[str, StyleConfig, Path, Path, list[ReleaseAsset]]:
        s_key, staging_dir = item
        style = STYLES[s_key]
        style_release_dir = region_releases_dir / f"{style.key}-{version_tag}"
        style_manifest = (
            static_manifests.get(s_key) if static_manifests is not None else None
        )
        if (
            include_static
            and style_manifest is None
            and style.vf_path(dist_dir, region).exists()
        ):
            style_manifest = load_static_manifest(
                dist_dir / region.key / "static" / style.key, style
            )
        assets = package_style(
            region=region,
            style=style,
            dist_dir=dist_dir,
            style_release_dir=staging_dir,
            version_tag=version_tag,
            repo_root=repo_root,
            static_manifest=style_manifest,
            include_static=include_static,
            allow_custom_matrix=allow_custom_matrix,
        )

        sha_text = "\n".join(f"{a.sha256}  {a.filename}" for a in assets) + "\n"
        (staging_dir / "SHA256SUMS.txt").write_text(sha_text, encoding="utf-8")
        (staging_dir / "RELEASE_NOTES.md").write_text(
            generate_release_notes(version_tag, region, style, assets),
            encoding="utf-8",
        )
        verify_staged_release_bundle(
            staging_dir,
            assets,
            static_manifest=style_manifest if include_static else None,
        )
        return s_key, style, staging_dir, style_release_dir, assets

    unique_style_keys = list(dict.fromkeys(style_keys))
    results: dict[str, list[ReleaseAsset]] = {}
    with contextlib.ExitStack() as stack:
        stage_items = [
            (
                s_key,
                Path(
                    stack.enter_context(
                        tempfile.TemporaryDirectory(
                            prefix=f".{STYLES[s_key].key}-{version_tag}.staging-",
                            dir=region_releases_dir,
                        )
                    )
                ),
            )
            for s_key in unique_style_keys
        ]
        if len(stage_items) > 1:
            with ThreadPoolExecutor(max_workers=len(stage_items)) as pool:
                staged = list(pool.map(_stage_one_style, stage_items))
        else:
            staged = [_stage_one_style(item) for item in stage_items]

        for s_key, style, staging_dir, style_release_dir, assets in staged:
            backup_dir = (
                region_releases_dir / f".{style.key}-{version_tag}.old-{os.getpid()}"
            )
            replace_dir_atomic(staging_dir, style_release_dir, backup_dir)
            for asset in assets:
                print(
                    f"[ZIP]  {asset.filename:42s} ({asset.size_mb:>7s})  sha256:{asset.sha256[:12]}..."
                )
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
    parser.add_argument(
        "--allow-custom-matrix",
        action="store_true",
        help="Allow packaging a non-default static width x weight matrix instead of the default 16-font release matrix",
    )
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
        try:
            package_region(
                region=region,
                style_keys=style_keys,
                dist_dir=args.dist_dir,
                releases_base_dir=releases_base_dir,
                version_tag=version_tag,
                repo_root=repo_root,
                allow_custom_matrix=args.allow_custom_matrix,
            )
        except (ValueError, FileNotFoundError, TypeError) as exc:
            parser.error(str(exc))


if __name__ == "__main__":
    main()
