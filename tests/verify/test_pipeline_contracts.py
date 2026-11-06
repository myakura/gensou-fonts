import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

from fontTools.otlLib.builder import buildStatTable
from fontTools.ttLib import TTFont, newTable

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.build.export_static import export_instances
from scripts.config import REGIONS, STYLES
from scripts.verify.verify import _check_opentype_table_invariants
from scripts.verify.verify_contracts import (
    verify_pipeline_contracts,
    verify_static_fonts,
)
from tests.font_fixtures import write_tiny_vf


class PipelineContractsTest(unittest.TestCase):
    def test_contracts_hold_for_every_style(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            vf_path = write_tiny_vf(Path(tmp_str) / "Tiny-VF.ttf")
            for style in STYLES.values():
                with (
                    self.subTest(style=style.key),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    self.assertEqual(
                        verify_pipeline_contracts(REGIONS["jp"], style, vf_path), []
                    )

    def test_verify_static_fonts_reports_missing_name_records_without_crashing(
        self,
    ) -> None:
        region = REGIONS["jp"]
        style = STYLES["sans"]
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            dist_dir = Path(tmp_str) / "dist"
            static_dir = dist_dir / "jp" / "static"
            vf_path = write_tiny_vf(Path(tmp_str) / "Tiny-VF.ttf")
            manifest = export_instances(
                vf_path=vf_path,
                region=region,
                style=style,
                wdth_list=[75],
                wght_list=[400],
                out_dir=static_dir,
                workers=1,
            )
            static_ttf = Path(str(manifest[0]["ttf_path"]))
            with TTFont(static_ttf) as sf:
                sf["name"].names = [
                    n for n in sf["name"].names if n.nameID not in (1, 16)
                ]
                sf.save(static_ttf)

            errors = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=manifest,
                expected_wdth=[75],
                expected_wght=[400],
                quiet=True,
            )
            self.assertTrue(
                any("missing required English nameID" in e for e in errors),
                f"Expected missing nameID error, got: {errors}",
            )

    def test_stat_wght_400_and_700_failures_are_both_reported(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            vf_path = write_tiny_vf(Path(tmp_str) / "Tiny-VF.ttf")
            with TTFont(vf_path) as vf:
                avar = newTable("avar")
                avar.segments = {
                    "wght": {-1.0: -1.0, 0.0: 0.0, 1.0: 1.0},
                    "wdth": {-1.0: -1.0, 0.0: 0.0, 1.0: 1.0},
                }
                vf["avar"] = avar
                buildStatTable(
                    vf,
                    [
                        {
                            "tag": "wght",
                            "name": "Weight",
                            "ordering": 0,
                            "values": [
                                {"value": 400, "name": "Regular"},
                                {"value": 700, "name": "Bold", "linkedValue": 400},
                            ],
                        },
                        {
                            "tag": "wdth",
                            "name": "Width",
                            "ordering": 1,
                            "values": [{"value": 100, "name": "Normal"}],
                        },
                    ],
                    macNames=False,
                )
                errors: list[str] = []
                _check_opentype_table_invariants(
                    "GenSouSansJP", vf, errors, bail=False
                )
                self.assertTrue(
                    any("STAT wght=400" in e for e in errors),
                    f"Expected wght=400 STAT error, got: {errors}",
                )
                self.assertTrue(
                    any("STAT wght=700" in e for e in errors),
                    f"Expected wght=700 STAT error, got: {errors}",
                )


if __name__ == "__main__":
    unittest.main()
