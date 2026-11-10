import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.tools.preview import (
    MAX_GLYPH_CANVAS_SIZE,
    MAX_SPECIMEN_PRESETS,
    apply_gpos_layout,
    parse_features,
    parse_presets,
    render_glyph_diff,
    render_line_specimen,
)
from tests.font_fixtures import write_tiny_vf


class PreviewValidationTest(unittest.TestCase):
    def test_parse_presets_rejects_empty_elements(self) -> None:
        for bad in ("", "100:400,", ",100:400", "100:400,,70:700"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_presets(bad)

    def test_parse_presets_rejects_too_many_presets(self) -> None:
        too_many_spec = ",".join(["100:400"] * (MAX_SPECIMEN_PRESETS + 1))
        with self.assertRaisesRegex(ValueError, "Too many presets"):
            parse_presets(too_many_spec)

    def test_render_glyph_diff_and_line_specimen_reject_out_of_range_dimensions(
        self,
    ) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_root = Path(tmp_str)
            for bad_size in (16, MAX_GLYPH_CANVAS_SIZE + 1):
                with (
                    self.subTest(bad_size=bad_size),
                    self.assertRaisesRegex(ValueError, "Canvas size"),
                ):
                    render_glyph_diff(
                        "jp",
                        "sans",
                        0x5F23,
                        900.0,
                        100.0,
                        bad_size,
                        tmp_root / "out.png",
                        repo_root / "sources",
                        tmp_root,
                    )
            with self.assertRaisesRegex(ValueError, "Specimen dimensions"):
                render_line_specimen(
                    "jp",
                    "sans",
                    "あ" * 200,
                    [(100.0, 400.0)],
                    1.0,
                    tmp_root / "line.png",
                    tmp_root,
                )

    def test_parse_features_rejects_empty_and_unknown_tags(self) -> None:
        self.assertEqual(parse_features(""), ())
        self.assertEqual(parse_features("palt, kern"), ("palt", "kern"))
        for bad in ("palt,", ",kern", "palt,,kern", "unknown", "palt,vert"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_features(bad)

    def test_apply_gpos_layout_rejects_unknown_feature_tag(self) -> None:
        from fontTools.ttLib import TTFont

        with tempfile.TemporaryDirectory() as tmp_str:
            vf_path = write_tiny_vf(Path(tmp_str) / "Tiny-VF.ttf")
            with TTFont(vf_path) as vf:
                gs = vf.getGlyphSet()
                with self.assertRaisesRegex(ValueError, "Unsupported GPOS feature"):
                    apply_gpos_layout(vf, gs, ["a"], features=("unknown",))

    def test_apply_gpos_layout_preserves_unattached_mark_advance_and_zeroes_attached_marks(
        self,
    ) -> None:
        from fontTools.ttLib import TTFont, newTable
        from fontTools.ttLib.tables import otTables
        from fontTools.ttLib.tables.otBase import ValueRecord

        mock_font = TTFont()
        mock_font.setGlyphOrder([".notdef", "base_glyph", "mark_glyph", "other_glyph"])

        gdef_tbl = newTable("GDEF")
        gdef_tbl.table = otTables.GDEF()
        gdef_tbl.table.GlyphClassDef = otTables.GlyphClassDef()
        gdef_tbl.table.GlyphClassDef.classDefs = {
            "base_glyph": 1,
            "mark_glyph": 3,
            "other_glyph": 1,
        }
        mock_font["GDEF"] = gdef_tbl

        lkp_mark = otTables.Lookup()
        lkp_mark.LookupType = 4
        lkp_mark.LookupFlag = 0
        mbp = otTables.MarkBasePos()
        mbp.Format = 1
        mbp.ClassCount = 1
        mbp.MarkCoverage = otTables.Coverage()
        mbp.MarkCoverage.glyphs = ["mark_glyph"]
        mr = otTables.MarkRecord()
        mr.Class = 0
        m_anc = otTables.Anchor()
        m_anc.Format = 1
        m_anc.XCoordinate = 150
        m_anc.YCoordinate = 700
        mr.MarkAnchor = m_anc
        mbp.MarkArray = otTables.MarkArray()
        mbp.MarkArray.MarkRecord = [mr]
        mbp.BaseCoverage = otTables.Coverage()
        mbp.BaseCoverage.glyphs = ["base_glyph"]
        br = otTables.BaseRecord()
        b_anc = otTables.Anchor()
        b_anc.Format = 1
        b_anc.XCoordinate = 500
        b_anc.YCoordinate = 820
        br.BaseAnchor = [b_anc]
        mbp.BaseArray = otTables.BaseArray()
        mbp.BaseArray.BaseRecord = [br]
        lkp_mark.SubTable = [mbp]

        lkp_palt = otTables.Lookup()
        lkp_palt.LookupType = 1
        lkp_palt.LookupFlag = 0
        sp = otTables.SinglePos()
        sp.Format = 1
        sp.Coverage = otTables.Coverage()
        sp.Coverage.glyphs = ["base_glyph"]
        vr = ValueRecord(5)
        vr.XPlacement = -40
        vr.XAdvance = -80
        sp.Value = vr
        lkp_palt.SubTable = [sp]

        gpos_tbl = newTable("GPOS")
        gpos_tbl.table = otTables.GPOS()
        gpos_tbl.table.LookupList = otTables.LookupList()
        gpos_tbl.table.LookupList.Lookup = [lkp_mark, lkp_palt]
        fr_mark = otTables.FeatureRecord()
        fr_mark.FeatureTag = "mark"
        fr_mark.Feature = otTables.Feature()
        fr_mark.Feature.LookupListIndex = [0]
        fr_palt = otTables.FeatureRecord()
        fr_palt.FeatureTag = "palt"
        fr_palt.Feature = otTables.Feature()
        fr_palt.Feature.LookupListIndex = [1]
        gpos_tbl.table.FeatureList = otTables.FeatureList()
        gpos_tbl.table.FeatureList.FeatureRecord = [fr_mark, fr_palt]
        mock_font["GPOS"] = gpos_tbl

        class _Glyph:
            def __init__(self, width: int) -> None:
                self.width = width

        class _GS(dict):
            def __init__(self, *args, **kwargs) -> None:
                super().__init__(*args, **kwargs)
                self.location: dict[str, float] = {}

        gs = _GS(
            {
                "base_glyph": _Glyph(1000),
                "mark_glyph": _Glyph(500),
                "other_glyph": _Glyph(800),
            }
        )

        # Baseline (existing behavior with features=()): unshaped glyphs use hmtx width (500.0).
        self.assertEqual(
            apply_gpos_layout(mock_font, gs, ["mark_glyph"], features=()),
            ([0.0], [0.0], [500.0]),
        )
        # Enabling "palt" (which only covers "base_glyph") must match the unshaped baseline
        # for "mark_glyph" rather than collapsing GDEF class-3 hmtx advances when "mark" is off.
        x_pla, y_pla, x_adv = apply_gpos_layout(
            mock_font, gs, ["mark_glyph"], features=("palt",)
        )
        self.assertEqual((x_pla, y_pla, x_adv), ([0.0], [0.0], [500.0]))

        # Per OpenType GPOS LookupType 4 (MarkBasePosFormat1) and apply_gpos_layout's docstring,
        # a mark not preceded by a glyph in BaseCoverage is not attached and keeps its hmtx width
        # (consistent with unattached non-class-3 marks such as U+02EA/U+02EB in docs/limitations.md).
        _, _, x_adv_unattached = apply_gpos_layout(
            mock_font, gs, ["other_glyph", "mark_glyph"], features=("mark",)
        )
        self.assertEqual(x_adv_unattached, [800.0, 500.0])

        # Attached mark zeroes x_adv and aligns mark anchor (150, 700) to base anchor (500, 820).
        x_pla_m, y_pla_m, x_adv_m = apply_gpos_layout(
            mock_font, gs, ["base_glyph", "mark_glyph"], features=("mark",)
        )
        self.assertEqual(x_adv_m, [1000.0, 0.0])
        self.assertEqual(x_pla_m, [0.0, -650.0])
        self.assertEqual(y_pla_m, [0.0, 120.0])

        # With ("palt", "mark"), mark placement accounts for palt adjustments on the base glyph.
        x_pla_pm, y_pla_pm, x_adv_pm = apply_gpos_layout(
            mock_font, gs, ["base_glyph", "mark_glyph"], features=("palt", "mark")
        )
        self.assertEqual(x_adv_pm, [920.0, 0.0])
        self.assertEqual(x_pla_pm, [-40.0, -610.0])
        self.assertEqual(y_pla_pm, [0.0, 120.0])

        # A subsequent SinglePos lookup targeting the attached mark itself preserves its delta.
        sp.Coverage.glyphs = ["mark_glyph"]
        vr.XPlacement = -40
        vr.XAdvance = 0
        x_pla_mp, y_pla_mp, x_adv_mp = apply_gpos_layout(
            mock_font, gs, ["base_glyph", "mark_glyph"], features=("mark", "palt")
        )
        self.assertEqual(x_adv_mp, [1000.0, 0.0])
        self.assertEqual(x_pla_mp, [0.0, -690.0])
        self.assertEqual(y_pla_mp, [0.0, 120.0])

    def test_cli_converts_parse_value_errors_into_parser_error(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        preview_script = str(repo_root / "scripts" / "tools" / "preview.py")
        cases = [
            ["glyph", "--char", "not-a-hex", "-o", "out.png"],
            ["line", "--text", "あ", "--presets", "100:400,", "-o", "out.png"],
            ["line", "--text", "あ", "--presets", "bad", "-o", "out.png"],
            ["line", "--text", "あ", "--features", "unknown", "-o", "out.png"],
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                res = subprocess.run(
                    [sys.executable, preview_script, *argv],
                    cwd=repo_root,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(res.returncode, 2, msg=res.stderr)
                self.assertNotIn("Traceback", res.stderr)


if __name__ == "__main__":
    unittest.main()
