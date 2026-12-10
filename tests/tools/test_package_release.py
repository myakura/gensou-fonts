import contextlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from scripts.build.export_static import export_instances
from scripts.config import REGIONS, STYLES
from scripts.tools.package_release import (
    collect_doc_files,
    package_region,
    render_style_ofl_text,
    validate_version_tag,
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
    def test_collect_doc_files_returns_all_three_required_docs(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        docs = collect_doc_files(repo_root)
        self.assertEqual(
            [name for _, name in docs],
            ["LICENSE", "README.md", "README.ja.md"],
        )

    def test_collect_doc_files_raises_when_any_required_doc_is_missing(self) -> None:
        required = ("LICENSE", "README.md", "README.ja.md")
        for missing_name in required:
            with (
                self.subTest(missing=missing_name),
                tempfile.TemporaryDirectory() as tmp_str,
            ):
                tmp_root = Path(tmp_str)
                for name in required:
                    if name != missing_name:
                        (tmp_root / name).write_text("doc\n", encoding="utf-8")
                with self.assertRaisesRegex(FileNotFoundError, missing_name):
                    collect_doc_files(tmp_root)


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
            (var_dir / "GenSouSansJP-VF.ttf").write_bytes(b"dummy-vf")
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
                )


if __name__ == "__main__":
    unittest.main()
