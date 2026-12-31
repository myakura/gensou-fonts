import contextlib
import io
import json
import posixpath
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from scripts.build.export_static import ManifestEntry, export_instances
from scripts.config import (
    DEFAULT_STATIC_WEIGHTS,
    DEFAULT_STATIC_WIDTHS,
    FONT_VERSION,
    REGIONS,
    STYLES,
    compute_sha256,
)
from scripts.tools.package_release import (
    REQUIRED_RELEASE_DOCS,
    ReleaseAsset,
    collect_doc_files,
    generate_release_notes,
    package_region,
    package_style,
    render_style_ofl_text,
    validate_version_tag,
    verify_staged_release_bundle,
)
from tests.font_fixtures import write_tiny_vf


class ValidateVersionTagTest(unittest.TestCase):
    def test_validate_version_tag_contract(self) -> None:
        self.assertEqual(validate_version_tag(" v0.100-rc.1_test "), "v0.100-rc.1_test")
        for bad_ver in (
            "",
            "../evil",
            "v0.100/../../etc",
            "v0..100",
            ".hidden",
            "v1\\foo",
            "v1 bar",
        ):
            with (
                self.subTest(bad_ver=bad_ver),
                self.assertRaisesRegex(ValueError, "Invalid version tag"),
            ):
                validate_version_tag(bad_ver)


class CollectDocFilesTest(unittest.TestCase):
    def test_collect_doc_files_returns_all_required_docs(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        docs = collect_doc_files(repo_root)
        self.assertEqual(
            [name for _, name in docs],
            list(REQUIRED_RELEASE_DOCS),
        )

    def test_collect_doc_files_raises_when_any_required_doc_is_missing(self) -> None:
        for missing_name in REQUIRED_RELEASE_DOCS:
            with (
                self.subTest(missing=missing_name),
                tempfile.TemporaryDirectory() as tmp_str,
            ):
                tmp_root = Path(tmp_str)
                for name in REQUIRED_RELEASE_DOCS:
                    if name != missing_name:
                        p = tmp_root / name
                        p.parent.mkdir(parents=True, exist_ok=True)
                        p.write_text("doc\n", encoding="utf-8")
                with self.assertRaisesRegex(FileNotFoundError, re.escape(missing_name)):
                    collect_doc_files(tmp_root)

    def test_packaged_markdown_relative_links_resolve_inside_zip(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        link_re = re.compile(r"\[[^\]]+\]\(((?!https?://|mailto:|#)[^)#]+)\)")
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            dist_dir = Path(tmp_str) / "dist"
            rel_dir = dist_dir / "releases"
            StaticManifestMatrixValidationTest._setup_dist(
                dist_dir, [(75, 400)], write_manifest=True
            )
            assets = package_region(
                region=REGIONS["jp"],
                style_keys=["sans"],
                dist_dir=dist_dir,
                releases_base_dir=rel_dir,
                version_tag="v0.100",
                repo_root=repo_root,
                allow_custom_matrix=True,
            )["sans"]
            bundle_dir = rel_dir / "jp" / "sans-v0.100"
            for asset in assets:
                with zipfile.ZipFile(bundle_dir / asset.filename) as zf:
                    members = set(zf.namelist())
                    for member in sorted(members):
                        if not member.endswith(".md"):
                            continue
                        content = zf.read(member).decode("utf-8")
                        member_dir = posixpath.dirname(member)
                        for rel_target in link_re.findall(content):
                            resolved = posixpath.normpath(
                                posixpath.join(member_dir, rel_target)
                            )
                            self.assertIn(
                                resolved,
                                members,
                                f"Broken link {rel_target!r} in {member} of {asset.filename}",
                            )

    def test_generate_release_notes_uses_absolute_readme_urls(self) -> None:
        notes = generate_release_notes(
            "v0.100",
            REGIONS["jp"],
            STYLES["sans"],
            [
                ReleaseAsset(
                    filename="GenSouSansJP-Variable-v0.100.zip",
                    kind="Variable",
                    description="Variable",
                    size_mb="1.0 MB",
                    sha256="a" * 64,
                )
            ],
        )
        self.assertIn(
            "[README.md](https://github.com/myakura/gensou-fonts/blob/main/README.md)",
            notes,
        )
        self.assertIn(
            "[README.ja.md](https://github.com/myakura/gensou-fonts/blob/main/README.ja.md)",
            notes,
        )
        self.assertNotIn("../../", notes)

    def test_verify_staged_release_bundle_catches_checksum_and_extra_zip_mismatch(
        self,
    ) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            dist_dir = Path(tmp_str) / "dist"
            rel_dir = dist_dir / "releases"
            entries = StaticManifestMatrixValidationTest._setup_dist(
                dist_dir, [(75, 400)], write_manifest=True
            )
            assets = package_region(
                region=REGIONS["jp"],
                style_keys=["sans"],
                dist_dir=dist_dir,
                releases_base_dir=rel_dir,
                version_tag="v0.100",
                repo_root=repo_root,
                allow_custom_matrix=True,
            )["sans"]
            bundle_dir = rel_dir / "jp" / "sans-v0.100"
            verify_staged_release_bundle(bundle_dir, assets, static_manifest=entries)

            # Corrupt SHA256SUMS.txt
            sums_path = bundle_dir / "SHA256SUMS.txt"
            orig_sums = sums_path.read_text(encoding="utf-8")
            sums_path.write_text(
                orig_sums.replace(assets[0].sha256, "0" * 64), encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                verify_staged_release_bundle(
                    bundle_dir, assets, static_manifest=entries
                )
            sums_path.write_text(orig_sums, encoding="utf-8")

            # Extra stray ZIP on disk
            (bundle_dir / "stray.zip").write_bytes(b"stray")
            with self.assertRaisesRegex(ValueError, "Release ZIP set mismatch"):
                verify_staged_release_bundle(
                    bundle_dir, assets, static_manifest=entries
                )


class RenderStyleOflTextTest(unittest.TestCase):
    def test_current_ofl_serif_starts_with_serif_copyright_years(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        serif_text = render_style_ofl_text(repo_root, STYLES["serif"])
        self.assertTrue(serif_text.startswith("Copyright 2017-2024 Adobe"))

    def test_ofl_with_different_first_line_raises_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_root = Path(tmp_str)
            (tmp_root / "OFL.txt").write_text(
                "Copyright 2014-2026 Adobe (http://www.adobe.com/)\nRest of license\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                render_style_ofl_text(tmp_root, STYLES["serif"])


class PackageReleaseManifestAndRegionTest(unittest.TestCase):
    def test_standalone_packaging_without_manifest_file_raises_error(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            dist_dir = Path(tmp_str) / "dist"
            var_dir = dist_dir / "jp" / "variable"
            stat_dir = dist_dir / "jp" / "static" / "sans"
            rel_dir = dist_dir / "releases"
            var_dir.mkdir(parents=True, exist_ok=True)
            stat_dir.mkdir(parents=True, exist_ok=True)
            (var_dir / "GenSouSansJP-VF.ttf").write_bytes(b"dummy-vf")
            (stat_dir / "GenSouSansJPCond-Regular.ttf").write_bytes(b"dummy-static")

            with self.assertRaises(FileNotFoundError):
                package_region(
                    region=REGIONS["jp"],
                    style_keys=["sans"],
                    dist_dir=dist_dir,
                    releases_base_dir=rel_dir,
                    version_tag="v0.100",
                    repo_root=repo_root,
                    allow_custom_matrix=True,
                )

    def test_export_instances_writes_manifest_and_extra_ttf_is_not_packed(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            dist_dir = Path(tmp_str) / "dist"
            var_dir = dist_dir / "jp" / "variable"
            stat_dir = dist_dir / "jp" / "static" / "sans"
            rel_dir = dist_dir / "releases"
            var_dir.mkdir(parents=True, exist_ok=True)
            vf_path = write_tiny_vf(var_dir / "GenSouSansJP-VF.ttf")

            export_instances(
                vf_path=vf_path,
                region=REGIONS["jp"],
                style=STYLES["sans"],
                wdth_list=[75],
                wght_list=[400],
                out_dir=stat_dir,
                workers=1,
            )

            extra_ttf = stat_dir / "GenSouSansJPExtra-Rogue.ttf"
            extra_ttf.write_bytes(b"rogue-ttf")

            moved_dist = Path(tmp_str) / "moved_dist"
            dist_dir.replace(moved_dist)
            rel_dir = moved_dist / "releases"

            package_region(
                region=REGIONS["jp"],
                style_keys=["sans"],
                dist_dir=moved_dist,
                releases_base_dir=rel_dir,
                version_tag="v0.100",
                repo_root=repo_root,
                allow_custom_matrix=True,
            )

            bundle_dir = rel_dir / "jp" / "sans-v0.100"
            static_zip = bundle_dir / "GenSouSansJP-Static-v0.100.zip"
            self.assertTrue(static_zip.exists())
            with zipfile.ZipFile(static_zip) as zf:
                names = [Path(n).name for n in zf.namelist()]
            self.assertIn("GenSouSansJPCond-Regular.ttf", names)
            self.assertNotIn("GenSouSansJPExtra-Rogue.ttf", names)

    def test_standalone_packaging_with_missing_manifest_target_raises_error(
        self,
    ) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            dist_dir = Path(tmp_str) / "dist"
            var_dir = dist_dir / "jp" / "variable"
            stat_dir = dist_dir / "jp" / "static" / "sans"
            rel_dir = dist_dir / "releases"
            var_dir.mkdir(parents=True, exist_ok=True)
            stat_dir.mkdir(parents=True, exist_ok=True)
            vf_path = var_dir / "GenSouSansJP-VF.ttf"
            vf_path.write_bytes(b"dummy-vf")
            (stat_dir / "GenSouSansJPSemiCond-Regular.ttf").write_bytes(b"other-static")
            (stat_dir / "manifest-sans.json").write_text(
                json.dumps(
                    [
                        {
                            "region": "jp",
                            "style": "sans",
                            "ps_name": "GenSouSansJPCond-Regular",
                            "full_name_en": "GenSou Sans JP Condensed Regular",
                            "full_name_local": "ゲンソウゴシック JP コンデンス Regular",
                            "wdth": 75,
                            "wght": 400,
                            "ttf_path": str(stat_dir / "GenSouSansJPCond-Regular.ttf"),
                            "ttf_kb": 1,
                            "vf_sha256": compute_sha256(vf_path),
                            "font_version": FONT_VERSION,
                        }
                    ]
                ),
                encoding="utf-8",
            )

            with self.assertRaises(FileNotFoundError):
                package_region(
                    region=REGIONS["jp"],
                    style_keys=["sans"],
                    dist_dir=dist_dir,
                    releases_base_dir=rel_dir,
                    version_tag="v0.100",
                    repo_root=repo_root,
                    allow_custom_matrix=True,
                )


class StaticManifestMatrixValidationTest(unittest.TestCase):
    @staticmethod
    def _setup_dist(
        dist_dir: Path,
        pairs: list[tuple[int, int]],
        *,
        write_manifest: bool = True,
    ) -> list[ManifestEntry]:
        var_dir = dist_dir / "jp" / "variable"
        stat_dir = dist_dir / "jp" / "static" / "sans"
        var_dir.mkdir(parents=True, exist_ok=True)
        stat_dir.mkdir(parents=True, exist_ok=True)
        vf_path = var_dir / "GenSouSansJP-VF.ttf"
        vf_path.write_bytes(b"dummy-vf")
        vf_sha256 = compute_sha256(vf_path)

        entries: list[ManifestEntry] = []
        for idx, (wdth, wght) in enumerate(pairs):
            ps_name = f"GenSouSansJPW{wdth}-W{wght}"
            ttf_path = stat_dir / f"{ps_name}.ttf"
            ttf_path.write_bytes(f"dummy-static-{idx}".encode())
            entries.append(
                ManifestEntry(
                    region="jp",
                    style="sans",
                    ps_name=ps_name,
                    full_name_en=f"GenSou Sans JP Wdth{wdth} W{wght}",
                    full_name_local=f"ゲンソウゴシック JP Wdth{wdth} W{wght}",
                    wdth=wdth,
                    wght=wght,
                    ttf_path=ttf_path,
                    ttf_kb=1,
                    vf_sha256=vf_sha256,
                    font_version=FONT_VERSION,
                )
            )
        if write_manifest:
            serialized = [
                {**asdict(entry), "ttf_path": entry.ttf_path.name} for entry in entries
            ]
            (stat_dir / "manifest-sans.json").write_text(
                json.dumps(serialized, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        return entries

    def test_rejects_missing_pair_in_supplied_and_disk_manifests(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        pairs_4x4 = [
            (wdth, wght) for wdth in (70, 75, 80, 88) for wght in (400, 500, 700, 900)
        ]
        incomplete_pairs = pairs_4x4[:-1]

        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            dist_dir = Path(tmp_str) / "dist"
            entries = self._setup_dist(dist_dir, incomplete_pairs, write_manifest=True)

            for source, supplied in (
                ("supplied", entries),
                ("disk", None),
            ):
                with self.subTest(source=source):
                    out_dir = Path(tmp_str) / f"out_{source}"
                    out_dir.mkdir(parents=True, exist_ok=True)
                    with self.assertRaisesRegex(ValueError, r"\(wdth=88, wght=900\)"):
                        package_style(
                            region=REGIONS["jp"],
                            style=STYLES["sans"],
                            dist_dir=dist_dir,
                            style_release_dir=out_dir,
                            version_tag="v0.100",
                            repo_root=repo_root,
                            static_manifest=supplied,
                        )
                    self.assertEqual(list(out_dir.iterdir()), [])

    def test_rejects_duplicate_pairs_including_masked_missing_pair(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        cases = (
            (
                "extra_duplicate",
                [(70, 400), (70, 700), (75, 400), (75, 700), (75, 400)],
                [r"duplicate pair\(s\)", r"\(wdth=75, wght=400\) x2"],
            ),
            (
                "duplicate_masking_missing",
                [(70, 400), (70, 400), (70, 700), (75, 400)],
                [
                    r"missing 1 pair\(s\)",
                    r"\(wdth=75, wght=700\)",
                    r"duplicate pair\(s\)",
                    r"\(wdth=70, wght=400\) x2",
                ],
            ),
        )

        for case_name, pairs, patterns in cases:
            for source in ("supplied", "disk"):
                with (
                    self.subTest(case=case_name, source=source),
                    tempfile.TemporaryDirectory() as tmp_str,
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    dist_dir = Path(tmp_str) / "dist"
                    rel_dir = dist_dir / "releases"
                    entries = self._setup_dist(dist_dir, pairs, write_manifest=True)
                    manifests = {"sans": entries} if source == "supplied" else None
                    with self.assertRaises(ValueError) as ctx:
                        package_region(
                            region=REGIONS["jp"],
                            style_keys=["sans"],
                            dist_dir=dist_dir,
                            releases_base_dir=rel_dir,
                            version_tag="v0.100",
                            repo_root=repo_root,
                            static_manifests=manifests,
                            allow_custom_matrix=True,
                        )
                    msg = str(ctx.exception)
                    for pat in patterns:
                        self.assertRegex(msg, pat)

    def test_accepts_complete_custom_single_width_and_single_weight_matrices(
        self,
    ) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        cases = (
            ("custom_2x3", [72, 85], [300, 500, 800]),
            ("single_width_1x3", [75], [400, 500, 700]),
            ("single_weight_3x1", [70, 75, 88], [400]),
            ("single_1x1", [75], [400]),
        )

        for case_name, widths, weights in cases:
            pairs = [(wdth, wght) for wdth in widths for wght in weights]
            for source in ("supplied", "disk"):
                with (
                    self.subTest(case=case_name, source=source),
                    tempfile.TemporaryDirectory() as tmp_str,
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    dist_dir = Path(tmp_str) / "dist"
                    rel_dir = dist_dir / "releases"
                    entries = self._setup_dist(dist_dir, pairs, write_manifest=True)
                    manifests = {"sans": entries} if source == "supplied" else None
                    res = package_region(
                        region=REGIONS["jp"],
                        style_keys=["sans"],
                        dist_dir=dist_dir,
                        releases_base_dir=rel_dir,
                        version_tag="v0.100",
                        repo_root=repo_root,
                        static_manifests=manifests,
                        allow_custom_matrix=True,
                    )
                    static_asset = res["sans"][-1]
                    self.assertIn(
                        f"{len(widths)} widths × {len(weights)} weights",
                        static_asset.description,
                    )
                    static_zip = rel_dir / "jp" / "sans-v0.100" / static_asset.filename
                    with zipfile.ZipFile(static_zip) as zf:
                        packed_ttfs = sorted(
                            Path(n).name for n in zf.namelist() if n.endswith(".ttf")
                        )
                    self.assertEqual(
                        packed_ttfs, sorted(e.ttf_path.name for e in entries)
                    )

    def test_preserves_existing_release_bundle_when_validation_fails(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        valid_pairs = [(70, 400), (70, 700), (75, 400), (75, 700)]

        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            dist_dir = Path(tmp_str) / "dist"
            rel_dir = dist_dir / "releases"
            entries = self._setup_dist(dist_dir, valid_pairs, write_manifest=True)

            package_region(
                region=REGIONS["jp"],
                style_keys=["sans"],
                dist_dir=dist_dir,
                releases_base_dir=rel_dir,
                version_tag="v0.100",
                repo_root=repo_root,
                allow_custom_matrix=True,
            )

            bundle_dir = rel_dir / "jp" / "sans-v0.100"
            before_files = {
                p.name: p.read_bytes() for p in sorted(bundle_dir.iterdir())
            }
            self.assertTrue(before_files)

            with self.assertRaisesRegex(ValueError, r"\(wdth=75, wght=700\)"):
                package_region(
                    region=REGIONS["jp"],
                    style_keys=["sans"],
                    dist_dir=dist_dir,
                    releases_base_dir=rel_dir,
                    version_tag="v0.100",
                    repo_root=repo_root,
                    static_manifests={"sans": entries[:-1]},
                    allow_custom_matrix=True,
                )

            after_supplied = {
                p.name: p.read_bytes() for p in sorted(bundle_dir.iterdir())
            }
            self.assertEqual(after_supplied, before_files)
            self.assertEqual(
                [p.name for p in (rel_dir / "jp").iterdir()], ["sans-v0.100"]
            )

            incomplete_serialized = [
                {**asdict(entry), "ttf_path": entry.ttf_path.name}
                for entry in entries[:-1]
            ]
            (dist_dir / "jp" / "static" / "sans" / "manifest-sans.json").write_text(
                json.dumps(incomplete_serialized, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, r"\(wdth=75, wght=700\)"):
                package_region(
                    region=REGIONS["jp"],
                    style_keys=["sans"],
                    dist_dir=dist_dir,
                    releases_base_dir=rel_dir,
                    version_tag="v0.100",
                    repo_root=repo_root,
                    allow_custom_matrix=True,
                )

            after_disk = {p.name: p.read_bytes() for p in sorted(bundle_dir.iterdir())}
            self.assertEqual(after_disk, before_files)
            self.assertEqual(
                [p.name for p in (rel_dir / "jp").iterdir()], ["sans-v0.100"]
            )

    def test_rejects_duplicate_ttf_paths_wrong_owner_and_non_int_coords(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        valid_pairs = [(70, 400), (70, 700), (75, 400), (75, 700)]
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            dist_dir = Path(tmp_str) / "dist"
            rel_dir = dist_dir / "releases"
            entries = self._setup_dist(dist_dir, valid_pairs, write_manifest=True)
            stat_dir = dist_dir / "jp" / "static" / "sans"
            manifest_path = stat_dir / "manifest-sans.json"

            # All entries pointing to the same TTF path
            same_path_entries = [
                replace(e, ttf_path=entries[0].ttf_path) for e in entries
            ]
            with self.assertRaisesRegex(ValueError, "duplicate ttf_path"):
                package_region(
                    region=REGIONS["jp"],
                    style_keys=["sans"],
                    dist_dir=dist_dir,
                    releases_base_dir=rel_dir,
                    version_tag="v0.100",
                    repo_root=repo_root,
                    static_manifests={"sans": same_path_entries},
                    allow_custom_matrix=True,
                )

            # Distinct parent directories with the same basename would collide inside the flattened ZIP
            alt_dir = stat_dir / "alt"
            alt_dir.mkdir(parents=True, exist_ok=True)
            colliding_path = alt_dir / entries[0].ttf_path.name
            colliding_path.write_bytes(b"other-dir-same-basename")
            dup_basename_entries = [
                entries[0],
                replace(entries[1], ttf_path=colliding_path),
            ]
            with self.assertRaisesRegex(ValueError, "duplicate filename"):
                package_region(
                    region=REGIONS["jp"],
                    style_keys=["sans"],
                    dist_dir=dist_dir,
                    releases_base_dir=rel_dir,
                    version_tag="v0.100",
                    repo_root=repo_root,
                    static_manifests={"sans": dup_basename_entries},
                    allow_custom_matrix=True,
                )

            # Wrong style, wrong region, string wdth, out-of-range wdth on disk
            bad_disk_cases = [
                ("wrong_style", {"style": "serif"}, "style"),
                ("wrong_region", {"region": "kr"}, "region"),
                ("string_wdth", {"wdth": "10"}, "non-integer"),
                ("bool_wdth", {"wdth": True}, "non-integer"),
                ("out_of_range_wdth", {"wdth": 10}, "out-of-range"),
            ]
            base_item = {**asdict(entries[0]), "ttf_path": entries[0].ttf_path.name}
            for label, override, pattern in bad_disk_cases:
                with self.subTest(case=label):
                    manifest_path.write_text(
                        json.dumps([{**base_item, **override}], indent=2),
                        encoding="utf-8",
                    )
                    with self.assertRaisesRegex(ValueError, pattern):
                        package_region(
                            region=REGIONS["jp"],
                            style_keys=["sans"],
                            dist_dir=dist_dir,
                            releases_base_dir=rel_dir,
                            version_tag="v0.100",
                            repo_root=repo_root,
                            allow_custom_matrix=True,
                        )

    def test_swap_interruption_restores_bundle_and_keeps_backup_if_rollback_fails(
        self,
    ) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        pairs = [(75, 400)]
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            dist_dir = Path(tmp_str) / "dist"
            rel_dir = dist_dir / "releases"
            self._setup_dist(dist_dir, pairs, write_manifest=True)
            package_region(
                region=REGIONS["jp"],
                style_keys=["sans"],
                dist_dir=dist_dir,
                releases_base_dir=rel_dir,
                version_tag="v0.100",
                repo_root=repo_root,
                allow_custom_matrix=True,
            )
            bundle_dir = rel_dir / "jp" / "sans-v0.100"
            before_files = {
                p.name: p.read_bytes() for p in sorted(bundle_dir.iterdir())
            }

            orig_replace = Path.replace
            calls = 0

            def _interrupt_on_swap(self_path: Path, target: Path) -> Path:
                nonlocal calls
                if self_path == bundle_dir or target == bundle_dir:
                    calls += 1
                    if target == bundle_dir and calls == 2:
                        raise KeyboardInterrupt("Simulated Ctrl-C mid-swap")
                return orig_replace(self_path, target)

            with (
                patch.object(Path, "replace", _interrupt_on_swap),
                self.assertRaises(KeyboardInterrupt),
            ):
                package_region(
                    region=REGIONS["jp"],
                    style_keys=["sans"],
                    dist_dir=dist_dir,
                    releases_base_dir=rel_dir,
                    version_tag="v0.100",
                    repo_root=repo_root,
                    allow_custom_matrix=True,
                )

            self.assertTrue(bundle_dir.exists())
            after_files = {p.name: p.read_bytes() for p in sorted(bundle_dir.iterdir())}
            self.assertEqual(after_files, before_files)

            # If rollback itself fails, backup_dir must NOT be deleted in a finally block
            calls = 0

            def _fail_swap_and_rollback(self_path: Path, target: Path) -> Path:
                nonlocal calls
                if self_path == bundle_dir or target == bundle_dir:
                    calls += 1
                    if calls == 2:
                        raise OSError("Simulated swap failure")
                    if calls == 3:
                        raise OSError("Simulated rollback failure")
                return orig_replace(self_path, target)

            with (
                patch.object(Path, "replace", _fail_swap_and_rollback),
                self.assertRaisesRegex(OSError, "Simulated rollback failure"),
            ):
                package_region(
                    region=REGIONS["jp"],
                    style_keys=["sans"],
                    dist_dir=dist_dir,
                    releases_base_dir=rel_dir,
                    version_tag="v0.100",
                    repo_root=repo_root,
                    allow_custom_matrix=True,
                )

            backups = list((rel_dir / "jp").glob(".sans-v0.100.old-*"))
            self.assertEqual(len(backups), 1)
            backup_files = {
                p.name: p.read_bytes() for p in sorted(backups[0].iterdir())
            }
            self.assertEqual(backup_files, before_files)

    def test_cli_formats_missing_build_error_without_traceback(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        pkg_script = str(repo_root / "scripts" / "tools" / "package_release.py")
        with tempfile.TemporaryDirectory() as tmp_str:
            res = subprocess.run(
                [sys.executable, pkg_script, "--dist-dir", tmp_str, "--style", "sans"],
                cwd=repo_root,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 2, msg=res.stderr)
            self.assertNotIn("Traceback", res.stderr)
            self.assertIn("Missing Variable Font", res.stderr)

    def test_rejects_stale_static_manifest_on_vf_sha256_or_version_mismatch(
        self,
    ) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            dist_dir = Path(tmp_str) / "dist"
            rel_dir = dist_dir / "releases"
            entries = self._setup_dist(dist_dir, [(75, 400)], write_manifest=True)
            vf_path = dist_dir / "jp" / "variable" / "GenSouSansJP-VF.ttf"
            stat_dir = dist_dir / "jp" / "static" / "sans"
            manifest_path = stat_dir / "manifest-sans.json"

            # Rebuilding VF with --skip-static leaves static manifest pointing at old VF hash
            vf_path.write_bytes(b"rebuilt-vf-v2")
            with self.assertRaisesRegex(ValueError, "vf_sha256"):
                package_region(
                    region=REGIONS["jp"],
                    style_keys=["sans"],
                    dist_dir=dist_dir,
                    releases_base_dir=rel_dir,
                    version_tag="v0.100",
                    repo_root=repo_root,
                    allow_custom_matrix=True,
                )

            # Restore VF, test font_version mismatch
            vf_path.write_bytes(b"dummy-vf")
            bad_ver = [replace(entries[0], font_version="0.099")]
            with self.assertRaisesRegex(ValueError, "font_version"):
                package_region(
                    region=REGIONS["jp"],
                    style_keys=["sans"],
                    dist_dir=dist_dir,
                    releases_base_dir=rel_dir,
                    version_tag="v0.100",
                    repo_root=repo_root,
                    static_manifests={"sans": bad_ver},
                    allow_custom_matrix=True,
                )

            # Legacy manifest missing vf_sha256/font_version is rejected for packaging
            legacy_item = {
                k: v
                for k, v in asdict(entries[0]).items()
                if k not in ("vf_sha256", "font_version")
            }
            legacy_item["ttf_path"] = entries[0].ttf_path.name
            manifest_path.write_text(json.dumps([legacy_item]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "missing source VF SHA-256"):
                package_region(
                    region=REGIONS["jp"],
                    style_keys=["sans"],
                    dist_dir=dist_dir,
                    releases_base_dir=rel_dir,
                    version_tag="v0.100",
                    repo_root=repo_root,
                    allow_custom_matrix=True,
                )

    def test_requires_default_16_font_matrix_unless_allow_custom_matrix_is_set(
        self,
    ) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        pkg_script = str(repo_root / "scripts" / "tools" / "package_release.py")
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            dist_dir = Path(tmp_str) / "dist"
            rel_dir = dist_dir / "releases"
            self._setup_dist(
                dist_dir, [(94, 250), (94, 300), (94, 600)], write_manifest=True
            )

            with self.assertRaisesRegex(
                ValueError, r"missing expected coordinate pair\(s\)"
            ):
                package_region(
                    region=REGIONS["jp"],
                    style_keys=["sans"],
                    dist_dir=dist_dir,
                    releases_base_dir=rel_dir,
                    version_tag="v0.100",
                    repo_root=repo_root,
                )

            # CLI rejects custom matrix by default and accepts it with --allow-custom-matrix
            res_default = subprocess.run(
                [
                    sys.executable,
                    pkg_script,
                    "--dist-dir",
                    str(dist_dir),
                    "--style",
                    "sans",
                ],
                cwd=repo_root,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_default.returncode, 2, msg=res_default.stderr)
            self.assertNotIn("Traceback", res_default.stderr)

            res_custom = subprocess.run(
                [
                    sys.executable,
                    pkg_script,
                    "--dist-dir",
                    str(dist_dir),
                    "--style",
                    "sans",
                    "--allow-custom-matrix",
                ],
                cwd=repo_root,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res_custom.returncode, 0, msg=res_custom.stderr)

            # Full default 4x4 matrix succeeds without --allow-custom-matrix
            default_pairs = [
                (d, w) for d in DEFAULT_STATIC_WIDTHS for w in DEFAULT_STATIC_WEIGHTS
            ]
            self._setup_dist(dist_dir, default_pairs, write_manifest=True)
            res_16 = package_region(
                region=REGIONS["jp"],
                style_keys=["sans"],
                dist_dir=dist_dir,
                releases_base_dir=rel_dir,
                version_tag="v0.100",
                repo_root=repo_root,
            )
            self.assertIn("4 widths × 4 weights", res_16["sans"][-1].description)


if __name__ == "__main__":
    unittest.main()
