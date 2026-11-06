import contextlib
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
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
            out_dir = tmp_dir / "static"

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
                if self_path.parent != target.parent and target.parent == out_dir:
                    replace_calls += 1
                    if replace_calls == 2:
                        raise OSError("Simulated interruption mid-swap")
                elif self_path == out_dir or target == out_dir:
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

    def test_re_export_one_style_preserves_other_style_in_shared_out_dir(self) -> None:
        region = REGIONS["jp"]
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            tmp_dir = Path(tmp_str)
            vf_path = write_tiny_vf(tmp_dir / "Tiny-VF.ttf")
            out_dir = tmp_dir / "static"

            export_instances(
                vf_path=vf_path,
                region=region,
                style=STYLES["serif"],
                wdth_list=[75],
                wght_list=[400],
                out_dir=out_dir,
                workers=1,
            )
            serif_ttf = out_dir / "GenSouSerifJPCond-Regular.ttf"
            serif_manifest = static_manifest_path(out_dir, STYLES["serif"])
            self.assertTrue(serif_ttf.exists())
            self.assertTrue(serif_manifest.exists())

            export_instances(
                vf_path=vf_path,
                region=region,
                style=STYLES["sans"],
                wdth_list=[75, 80],
                wght_list=[400],
                out_dir=out_dir,
                workers=1,
            )
            export_instances(
                vf_path=vf_path,
                region=region,
                style=STYLES["sans"],
                wdth_list=[88],
                wght_list=[400],
                out_dir=out_dir,
                workers=1,
            )

            self.assertTrue(serif_ttf.exists())
            self.assertTrue(serif_manifest.exists())
            self.assertEqual(
                sorted(p.name for p in out_dir.glob("GenSouSansJP*.ttf")),
                ["GenSouSansJPSemiCond-Regular.ttf"],
            )

    def test_preserves_out_dir_permissions_and_retains_backup_if_rollback_fails(
        self,
    ) -> None:
        region = REGIONS["jp"]
        style = STYLES["sans"]
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            tmp_dir = Path(tmp_str)
            vf_path = write_tiny_vf(tmp_dir / "GenSouSansJP-VF.ttf")
            out_dir = tmp_dir / "static"
            out_dir.mkdir(mode=0o755)
            out_dir.chmod(0o755)

            export_instances(
                vf_path=vf_path,
                region=region,
                style=style,
                wdth_list=[75],
                wght_list=[400],
                out_dir=out_dir,
                workers=1,
            )
            self.assertEqual(stat.S_IMODE(out_dir.stat().st_mode), 0o755)

            orig_replace = Path.replace

            def _fail_publish_and_restore(self_path: Path, target: Path) -> Path:
                if target == out_dir:
                    raise OSError("Simulated publish and restore failure")
                return orig_replace(self_path, target)

            with (
                patch.object(Path, "replace", _fail_publish_and_restore),
                self.assertRaisesRegex(
                    OSError, "Simulated publish and restore failure"
                ),
            ):
                export_instances(
                    vf_path=vf_path,
                    region=region,
                    style=style,
                    wdth_list=[80],
                    wght_list=[400],
                    out_dir=out_dir,
                    workers=1,
                )

            backups = list(tmp_dir.glob(".static.old-*"))
            self.assertEqual(len(backups), 1)
            self.assertTrue((backups[0] / "GenSouSansJPCond-Regular.ttf").exists())

            with patch(
                "scripts.build.export_static.os.getpid",
                return_value=os.getpid() + 1,
            ):
                export_instances(
                    vf_path=vf_path,
                    region=region,
                    style=STYLES["serif"],
                    wdth_list=[75],
                    wght_list=[400],
                    out_dir=out_dir,
                    workers=1,
                )
            self.assertEqual(list(tmp_dir.glob(".static.old-*")), [])
            self.assertTrue((out_dir / "GenSouSansJPCond-Regular.ttf").exists())
            self.assertTrue((out_dir / "GenSouSerifJPCond-Regular.ttf").exists())

            dangling_link = out_dir / "notes-link"
            dangling_link.symlink_to("missing-notes")
            export_instances(
                vf_path=vf_path,
                region=region,
                style=style,
                wdth_list=[80],
                wght_list=[400],
                out_dir=out_dir,
                workers=1,
            )
            self.assertTrue(dangling_link.is_symlink())
            self.assertEqual(str(dangling_link.readlink()), "missing-notes")

    def test_symlinked_out_dir_stays_symlink_and_writes_to_target(self) -> None:
        region = REGIONS["jp"]
        style = STYLES["sans"]
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            tmp_dir = Path(tmp_str)
            vf_path = write_tiny_vf(tmp_dir / "GenSouSansJP-VF.ttf")
            real_dir = tmp_dir / "real_static"
            real_dir.mkdir()
            symlink_dir = tmp_dir / "static"
            symlink_dir.symlink_to(real_dir, target_is_directory=True)

            export_instances(
                vf_path=vf_path,
                region=region,
                style=style,
                wdth_list=[75],
                wght_list=[400],
                out_dir=symlink_dir,
                workers=1,
            )
            export_instances(
                vf_path=vf_path,
                region=region,
                style=style,
                wdth_list=[80],
                wght_list=[400],
                out_dir=symlink_dir,
                workers=1,
            )

            self.assertTrue(symlink_dir.is_symlink())
            self.assertEqual(
                sorted(p.name for p in real_dir.glob("*.ttf")),
                ["GenSouSansJPMedCond-Regular.ttf"],
            )


if __name__ == "__main__":
    unittest.main()
