import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.build.export_static import export_instances, static_manifest_path
from scripts.config import REGIONS, STYLES
from tests.font_fixtures import write_tiny_vf


class ExportStaticAtomicSwapTest(unittest.TestCase):
    def test_failure_during_swap_rolls_back_previous_ttfs_and_manifest(self) -> None:
        region = REGIONS["jp"]
        style = STYLES["sans"]
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            tmp_dir = Path(tmp_str)
            vf_path = write_tiny_vf(tmp_dir / "GenSouSansJP-VF.ttf")
            out_dir = tmp_dir / "static" / style.key

            export_instances(
                vf_path=vf_path,
                region=region,
                style=style,
                wdth_list=[70, 75],
                wght_list=[400],
                out_dir=out_dir,
                workers=1,
            )

            manifest_path = static_manifest_path(out_dir, style)
            old_manifest_bytes = manifest_path.read_bytes()
            old_files = {p.name: p.read_bytes() for p in out_dir.glob("*.ttf")}
            self.assertEqual(
                sorted(old_files),
                [
                    "GenSouSansJPCond-Regular.ttf",
                    "GenSouSansJPExtraCond-Regular.ttf",
                ],
            )

            orig_replace = Path.replace
            replace_calls = 0

            def _failing_replace(self_path: Path, target: Path) -> Path:
                nonlocal replace_calls
                if self_path == out_dir or target == out_dir:
                    replace_calls += 1
                    if target == out_dir and replace_calls == 2:
                        raise OSError("Simulated interruption mid-swap")
                return orig_replace(self_path, target)

            with (
                patch.object(Path, "replace", _failing_replace),
                self.assertRaisesRegex(OSError, "Simulated interruption mid-swap"),
            ):
                export_instances(
                    vf_path=vf_path,
                    region=region,
                    style=style,
                    wdth_list=[80, 88],
                    wght_list=[400],
                    out_dir=out_dir,
                    workers=1,
                )

            self.assertEqual(manifest_path.read_bytes(), old_manifest_bytes)
            after_files = {p.name: p.read_bytes() for p in out_dir.glob("*.ttf")}
            self.assertEqual(after_files, old_files)
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(
                sorted(str(m["ttf_path"]) for m in loaded),
                sorted(old_files),
            )

    def test_re_export_replaces_stale_ttfs_without_affecting_other_style_dir(
        self,
    ) -> None:
        region = REGIONS["jp"]
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            tmp_dir = Path(tmp_str)
            serif_vf = write_tiny_vf(tmp_dir / "Serif-VF.ttf", style_key="serif")
            sans_vf = write_tiny_vf(tmp_dir / "Sans-VF.ttf", style_key="sans")
            serif_dir = tmp_dir / "static" / "serif"
            sans_dir = tmp_dir / "static" / "sans"

            export_instances(
                vf_path=serif_vf,
                region=region,
                style=STYLES["serif"],
                wdth_list=[75],
                wght_list=[400],
                out_dir=serif_dir,
                workers=1,
            )
            serif_ttf = serif_dir / "GenSouSerifJPCond-Regular.ttf"
            serif_manifest = static_manifest_path(serif_dir, STYLES["serif"])
            self.assertTrue(serif_ttf.exists())
            self.assertTrue(serif_manifest.exists())

            export_instances(
                vf_path=sans_vf,
                region=region,
                style=STYLES["sans"],
                wdth_list=[75, 80],
                wght_list=[400],
                out_dir=sans_dir,
                workers=1,
            )
            export_instances(
                vf_path=sans_vf,
                region=region,
                style=STYLES["sans"],
                wdth_list=[88],
                wght_list=[400],
                out_dir=sans_dir,
                workers=1,
            )

            self.assertTrue(serif_ttf.exists())
            self.assertTrue(serif_manifest.exists())
            self.assertEqual(
                sorted(p.name for p in sans_dir.glob("*.ttf")),
                ["GenSouSansJPSemiCond-Regular.ttf"],
            )

    def test_export_instances_rejects_vf_with_stale_font_revision(self) -> None:
        from fontTools.ttLib import TTFont

        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            tmp_dir = Path(tmp_str)
            vf_path = write_tiny_vf(tmp_dir / "GenSouSansJP-VF.ttf")
            with TTFont(vf_path) as vf:
                vf["head"].fontRevision = 0.050
                vf.save(vf_path)
            with self.assertRaisesRegex(ValueError, "fontRevision"):
                export_instances(
                    vf_path=vf_path,
                    region=REGIONS["jp"],
                    style=STYLES["sans"],
                    wdth_list=[75],
                    wght_list=[400],
                    out_dir=tmp_dir / "static" / "sans",
                    workers=1,
                )

            # Reject a VF belonging to a different family (Serif VF passed for Sans)
            serif_vf = write_tiny_vf(
                tmp_dir / "GenSouSerifJP-VF.ttf", style_key="serif"
            )
            with self.assertRaisesRegex(ValueError, "nameID 3"):
                export_instances(
                    vf_path=serif_vf,
                    region=REGIONS["jp"],
                    style=STYLES["sans"],
                    wdth_list=[75],
                    wght_list=[400],
                    out_dir=tmp_dir / "static" / "sans",
                    workers=1,
                )

    def test_export_instances_rejects_out_dir_containing_input_vf(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            dist_dir = Path(tmp_str) / "dist"
            vf_path = STYLES["sans"].vf_path(dist_dir, REGIONS["jp"])
            vf_path.parent.mkdir(parents=True, exist_ok=True)
            write_tiny_vf(vf_path)
            before_bytes = vf_path.read_bytes()

            for bad_out in (dist_dir, dist_dir / "jp", vf_path.parent, vf_path):
                with (
                    self.subTest(bad_out=bad_out.name),
                    self.assertRaisesRegex(
                        ValueError, "must not contain|not a directory"
                    ),
                ):
                    export_instances(
                        vf_path=vf_path,
                        region=REGIONS["jp"],
                        style=STYLES["sans"],
                        wdth_list=[75],
                        wght_list=[400],
                        out_dir=bad_out,
                        workers=1,
                    )
                self.assertEqual(vf_path.read_bytes(), before_bytes)

            # Case-insensitive alias (e.g. APFS) of the VF directory must also be rejected
            upper_var = dist_dir / "JP" / "VARIABLE"
            if upper_var.exists() and upper_var.samefile(vf_path.parent):
                with self.assertRaisesRegex(ValueError, "must not contain"):
                    export_instances(
                        vf_path=vf_path,
                        region=REGIONS["jp"],
                        style=STYLES["sans"],
                        wdth_list=[75],
                        wght_list=[400],
                        out_dir=upper_var,
                        workers=1,
                    )
                self.assertEqual(vf_path.read_bytes(), before_bytes)

    def test_replace_dir_atomic_restores_backup_if_interrupted_right_after_backup_move(
        self,
    ) -> None:
        from scripts.config import replace_dir_atomic

        with tempfile.TemporaryDirectory() as tmp_str:
            root = Path(tmp_str)
            target = root / "target"
            staging = root / "staging"
            backup = root / ".target.old"
            target.mkdir()
            (target / "old.txt").write_text("old", encoding="utf-8")
            staging.mkdir()
            (staging / "new.txt").write_text("new", encoding="utf-8")

            orig_replace = Path.replace

            def _interrupt_after_backup(self_path: Path, dst: Path) -> Path:
                res = orig_replace(self_path, dst)
                if self_path == target and dst == backup:
                    raise KeyboardInterrupt("Simulated interrupt after backup move")
                return res

            with (
                patch.object(Path, "replace", _interrupt_after_backup),
                self.assertRaises(KeyboardInterrupt),
            ):
                replace_dir_atomic(staging, target, backup)

            self.assertTrue(target.exists())
            self.assertEqual((target / "old.txt").read_text(encoding="utf-8"), "old")
            self.assertFalse(backup.exists())

    def test_cli_out_dir_preserves_default_static_dir_and_rejects_multi_style(
        self,
    ) -> None:
        import sys

        from scripts.build import export_static

        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            tmp_dir = Path(tmp_str)
            dist_dir = tmp_dir / "dist"
            vf_path = STYLES["sans"].vf_path(dist_dir, REGIONS["jp"])
            vf_path.parent.mkdir(parents=True, exist_ok=True)
            write_tiny_vf(vf_path)

            default_dir = dist_dir / "jp" / "static" / "sans"
            export_instances(
                vf_path=vf_path,
                region=REGIONS["jp"],
                style=STYLES["sans"],
                wdth_list=[70],
                wght_list=[400],
                out_dir=default_dir,
                workers=1,
            )
            custom_dir = tmp_dir / "custom_narrow"
            with patch.object(
                sys,
                "argv",
                [
                    "export_static.py",
                    "--region",
                    "jp",
                    "--style",
                    "sans",
                    "--wdth",
                    "94",
                    "--wght",
                    "400",
                    "--dist-dir",
                    str(dist_dir),
                    "--out-dir",
                    str(custom_dir),
                ],
            ):
                export_static.main()

            self.assertEqual(
                sorted(p.name for p in default_dir.glob("*.ttf")),
                ["GenSouSansJPExtraCond-Regular.ttf"],
            )
            self.assertEqual(
                sorted(p.name for p in custom_dir.glob("*.ttf")),
                ["GenSouSansJPNarrow-Regular.ttf"],
            )

            with (
                patch.object(
                    sys,
                    "argv",
                    [
                        "export_static.py",
                        "--region",
                        "jp",
                        "--style",
                        "all",
                        "--out-dir",
                        str(custom_dir),
                    ],
                ),
                contextlib.redirect_stderr(io.StringIO()) as err_buf,
            ):
                with self.assertRaises(SystemExit) as ctx:
                    export_static.main()
                self.assertEqual(ctx.exception.code, 2)
                self.assertIn("--out-dir", err_buf.getvalue())

            # --out-dir targeting or containing default static dirs must be rejected
            for bad_custom in (
                dist_dir / "jp" / "static",
                default_dir,
                dist_dir / "jp" / "static" / "serif",
            ):
                with (
                    self.subTest(bad_custom=bad_custom),
                    patch.object(
                        sys,
                        "argv",
                        [
                            "export_static.py",
                            "--region",
                            "jp",
                            "--style",
                            "sans",
                            "--wdth",
                            "94",
                            "--wght",
                            "400",
                            "--dist-dir",
                            str(dist_dir),
                            "--out-dir",
                            str(bad_custom),
                        ],
                    ),
                    contextlib.redirect_stderr(io.StringIO()) as err_buf,
                ):
                    with self.assertRaises(SystemExit) as ctx:
                        export_static.main()
                    self.assertEqual(ctx.exception.code, 2)
                    self.assertIn("protected path", err_buf.getvalue())
            self.assertEqual(
                sorted(p.name for p in default_dir.glob("*.ttf")),
                ["GenSouSansJPExtraCond-Regular.ttf"],
            )


if __name__ == "__main__":
    unittest.main()
