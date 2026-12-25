import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fontTools.ttLib import TTFont

from scripts.build import build_all, fetch_sources
from scripts.build.build_vf import build_variable_font
from scripts.config import REGIONS, STYLES
from tests.build.test_source_date_epoch import _write_tiny_upstream_cff2


class BuildAllCliTest(unittest.TestCase):
    def test_rejects_out_of_range_or_duplicate_axes_before_building_vf(self) -> None:
        cases = (
            ("wdth_out_of_range", ["--wdth", "60"]),
            ("wght_out_of_range", ["--wght", "1000"]),
            ("wdth_duplicate", ["--wdth", "70,70"]),
            ("wght_duplicate", ["--wght", "400,400"]),
            (
                "package_custom_matrix_without_flag",
                ["--wdth", "75", "--wght", "400", "--package"],
            ),
        )
        for label, extra_args in cases:
            with (
                self.subTest(case=label),
                tempfile.TemporaryDirectory() as tmp_str,
                patch.object(build_all, "build_variable_font") as mock_build_vf,
                patch.object(
                    sys,
                    "argv",
                    [
                        "build_all.py",
                        "--region",
                        "jp",
                        "--style",
                        "sans",
                        "--sources-dir",
                        tmp_str,
                        "--out-dir",
                        tmp_str,
                        *extra_args,
                    ],
                ),
                contextlib.redirect_stderr(io.StringIO()) as err_buf,
            ):
                with self.assertRaises(SystemExit) as ctx:
                    build_all.main()
                self.assertEqual(ctx.exception.code, 2)
                self.assertNotIn("Traceback", err_buf.getvalue())
                mock_build_vf.assert_not_called()

    def test_skip_static_and_package_and_bail_combinations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_root = Path(tmp_str)
            sources_dir = tmp_root / "sources"
            out_dir = tmp_root / "dist"
            for s_key in ("sans", "serif"):
                src = STYLES[s_key].source_path(sources_dir, REGIONS["jp"])
                src.parent.mkdir(parents=True, exist_ok=True)
                src.write_bytes(b"fake-source")

            # --skip-static --package calls package_region with include_static=False
            with (
                patch.object(build_all, "verify_source_sha256"),
                patch.object(build_all, "prepare_working_font", return_value=object()),
                patch.object(build_all, "build_variable_font") as mock_vf,
                patch.object(build_all, "export_instances") as mock_export,
                patch.object(build_all, "verify_style", return_value=[]) as mock_verify,
                patch.object(build_all, "package_region") as mock_pkg,
                patch.object(
                    sys,
                    "argv",
                    [
                        "build_all.py",
                        "--region",
                        "jp",
                        "--style",
                        "sans",
                        "--sources-dir",
                        str(sources_dir),
                        "--out-dir",
                        str(out_dir),
                        "--skip-static",
                        "--package",
                    ],
                ),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                build_all.main()
                mock_vf.assert_called_once()
                mock_export.assert_not_called()
                mock_verify.assert_called_once()
                self.assertFalse(mock_verify.call_args.kwargs["check_static"])
                mock_pkg.assert_called_once()
                self.assertFalse(mock_pkg.call_args.kwargs["include_static"])

            # --bail stops after first failing style without building second or packaging
            with (
                patch.object(build_all, "verify_source_sha256"),
                patch.object(build_all, "prepare_working_font", return_value=object()),
                patch.object(build_all, "build_variable_font") as mock_vf,
                patch.object(build_all, "export_instances", return_value=[]),
                patch.object(
                    build_all, "verify_style", return_value=["[GenSouSansJP] fail"]
                ),
                patch.object(build_all, "package_region") as mock_pkg,
                patch.object(
                    sys,
                    "argv",
                    [
                        "build_all.py",
                        "--region",
                        "jp",
                        "--style",
                        "all",
                        "--sources-dir",
                        str(sources_dir),
                        "--out-dir",
                        str(out_dir),
                        "--bail",
                        "--package",
                    ],
                ),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    build_all.main()
                self.assertEqual(ctx.exception.code, 1)
                self.assertEqual(mock_vf.call_count, 1)
                mock_pkg.assert_not_called()

    def test_missing_source_formats_error_without_traceback(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            patch.object(
                sys,
                "argv",
                [
                    "build_all.py",
                    "--region",
                    "jp",
                    "--style",
                    "sans",
                    "--sources-dir",
                    tmp_str,
                    "--out-dir",
                    tmp_str,
                ],
            ),
            contextlib.redirect_stderr(io.StringIO()) as err_buf,
        ):
            with self.assertRaises(SystemExit) as ctx:
                build_all.main()
            self.assertEqual(ctx.exception.code, 2)
            self.assertNotIn("Traceback", err_buf.getvalue())
            self.assertIn("Missing source font", err_buf.getvalue())

    def test_pre_1980_source_date_epoch_formats_cli_error_without_traceback(
        self,
    ) -> None:
        import os

        from scripts.build import export_static

        for mod, argv in (
            (build_all, ["build_all.py", "--region", "jp", "--style", "sans"]),
            (export_static, ["export_static.py", "--region", "jp", "--style", "sans"]),
        ):
            with (
                self.subTest(module=mod.__name__),
                patch.dict(os.environ, {"SOURCE_DATE_EPOCH": "0"}, clear=False),
                patch.object(sys, "argv", argv),
                contextlib.redirect_stderr(io.StringIO()) as err_buf,
            ):
                with self.assertRaises(SystemExit) as ctx:
                    mod.main()
                self.assertEqual(ctx.exception.code, 2)
                self.assertNotIn("Traceback", err_buf.getvalue())
                self.assertIn("SOURCE_DATE_EPOCH", err_buf.getvalue())


class BuildVfTempCleanupTest(unittest.TestCase):
    def test_build_variable_font_removes_tmp_file_when_replace_fails(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            tmp_dir = Path(tmp_str)
            src_path = _write_tiny_upstream_cff2(tmp_dir / "Source.otf")
            out_ttf = tmp_dir / "Out-VF.ttf"
            with (
                TTFont(src_path) as src_font,
                patch.object(Path, "replace", side_effect=OSError("replace failed")),
                self.assertRaisesRegex(OSError, "replace failed"),
            ):
                build_variable_font(
                    src_font, REGIONS["jp"], STYLES["sans"], out_ttf, workers=1
                )
            self.assertFalse(out_ttf.exists())
            self.assertEqual(list(tmp_dir.glob("*.tmp")), [])


class FetchSourcesPartCleanupTest(unittest.TestCase):
    def test_fetch_source_deletes_part_file_on_sha256_mismatch(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            sources_dir = Path(tmp_str) / "sources"
            fake_resp = io.BytesIO(b"corrupt-upstream-bytes")
            with (
                patch.object(
                    fetch_sources.urllib.request, "urlopen", return_value=fake_resp
                ),
                self.assertRaisesRegex(ValueError, "SHA-256 mismatch"),
            ):
                fetch_sources.fetch_source(REGIONS["jp"], STYLES["sans"], sources_dir)

            dest = STYLES["sans"].source_path(sources_dir, REGIONS["jp"])
            self.assertFalse(dest.exists())
            self.assertEqual(list(dest.parent.glob("*.part")), [])


if __name__ == "__main__":
    unittest.main()
