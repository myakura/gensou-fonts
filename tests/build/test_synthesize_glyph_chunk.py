import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.ttLib import TTFont, newTable

from scripts.build.build_vf import build_variable_font
from scripts.build.vf_synthesis import Point2D, RecordingOps
from scripts.config import REGIONS, STYLES
from scripts.verify.verify_glyphs import glyph_bounds


class _FakeGlyph:
    def __init__(self, pts: list[Point2D], width: int = 1000) -> None:
        self._pts = pts
        self.width = width

    def draw(self, pen) -> None:
        if not self._pts:
            return
        pen.moveTo(self._pts[0])
        for pt in self._pts[1:]:
            pen.lineTo(pt)
        pen.closePath()


def _write_upstream_cff2(
    path: Path,
    glyph_order: list[str],
    cmap: dict[int, str],
    ops_by_glyph: dict[str, RecordingOps],
    widths: dict[str, int],
) -> Path:
    fb = FontBuilder(unitsPerEm=1000, isTTF=False)
    fb.setupGlyphOrder(glyph_order)
    fb.setupCharacterMap(cmap)
    charstrings = {}
    for gname in glyph_order:
        pen = T2CharStringPen(None, None, CFF2=True)
        for op, args in ops_by_glyph.get(gname, []):
            getattr(pen, op)(*args)
        charstrings[gname] = pen.getCharString()
    fb.setupNameTable({"familyName": "Tiny", "styleName": "Regular"})
    fb.setupFvar(axes=[("wght", 250, 250, 900, "Weight")], instances=[])
    fb.setupCFF2(
        charStringsDict=charstrings,
        regions=[{"wght": (0.0, 1.0, 1.0)}],
    )
    fb.setupHorizontalMetrics({g: (widths.get(g, 1000), 0) for g in glyph_order})
    fb.setupHorizontalHeader(ascent=880, descent=-120)
    fb.setupOS2()
    fb.setupPost()

    avar = newTable("avar")
    avar.segments = {"wght": {-1.0: -1.0, 0.0: 0.0, 0.2308: 0.39, 1.0: 1.0}}
    fb.font["avar"] = avar
    fb.save(str(path))
    return path


class SynthesizeGlyphChunkPointCountTest(unittest.TestCase):
    def test_empty_glyph_in_both_masters_returns_empty_outline(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            tmp_dir = Path(tmp_str)
            src_path = _write_upstream_cff2(
                tmp_dir / "Source.otf",
                glyph_order=[".notdef", "space"],
                cmap={0x20: "space"},
                ops_by_glyph={},
                widths={".notdef": 500, "space": 500},
            )
            out_ttf = tmp_dir / "Out-VF.ttf"
            with TTFont(src_path) as src_font:
                build_variable_font(
                    src_font, REGIONS["jp"], STYLES["sans"], out_ttf, workers=1
                )

            with TTFont(out_ttf) as vf:
                self.assertEqual(vf["glyf"]["space"].numberOfContours, 0)
                self.assertEqual(vf["hmtx"]["space"], (500, 0))
                gs70 = vf.getGlyphSet(
                    location={"wght": 400.0, "wdth": 70.0}, normalized=False
                )
                self.assertEqual(
                    gs70["space"].width,
                    round(500 * STYLES["sans"].condensation.empty_prop_adv_ratio),
                )

    def test_mismatched_point_counts_between_masters_raises_value_error_with_glyph_name(
        self,
    ) -> None:
        gset250 = {
            ".notdef": _FakeGlyph([], width=500),
            "uni4E00": _FakeGlyph([(0.0, 0.0), (0.0, 700.0), (500.0, 700.0)]),
        }
        gset900 = {
            ".notdef": _FakeGlyph([], width=500),
            "uni4E00": _FakeGlyph(
                [(0.0, 0.0), (0.0, 700.0), (500.0, 700.0), (500.0, 0.0)]
            ),
        }
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            tmp_dir = Path(tmp_str)
            src_path = _write_upstream_cff2(
                tmp_dir / "Source.otf",
                glyph_order=[".notdef", "uni4E00"],
                cmap={0x4E00: "uni4E00"},
                ops_by_glyph={},
                widths={".notdef": 500, "uni4E00": 1000},
            )
            with (
                TTFont(src_path) as src_font,
                patch.object(
                    TTFont,
                    "getGlyphSet",
                    side_effect=lambda location=None, normalized=False: (
                        gset250 if location == {"wght": 250.0} else gset900
                    ),
                ),
                self.assertRaisesRegex(ValueError, "uni4E00"),
            ):
                build_variable_font(
                    src_font,
                    REGIONS["jp"],
                    STYLES["sans"],
                    tmp_dir / "Out-VF.ttf",
                    workers=1,
                )

    def test_empty_250_master_and_non_empty_900_master_raises_value_error(
        self,
    ) -> None:
        gset250 = {
            ".notdef": _FakeGlyph([], width=500),
            "uni4E8C": _FakeGlyph([]),
        }
        gset900 = {
            ".notdef": _FakeGlyph([], width=500),
            "uni4E8C": _FakeGlyph([(0.0, 0.0), (0.0, 700.0), (500.0, 700.0)]),
        }
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            tmp_dir = Path(tmp_str)
            src_path = _write_upstream_cff2(
                tmp_dir / "Source.otf",
                glyph_order=[".notdef", "uni4E8C"],
                cmap={0x4E8C: "uni4E8C"},
                ops_by_glyph={},
                widths={".notdef": 500, "uni4E8C": 1000},
            )
            with (
                TTFont(src_path) as src_font,
                patch.object(
                    TTFont,
                    "getGlyphSet",
                    side_effect=lambda location=None, normalized=False: (
                        gset250 if location == {"wght": 250.0} else gset900
                    ),
                ),
                self.assertRaisesRegex(ValueError, "uni4E8C"),
            ):
                build_variable_font(
                    src_font,
                    REGIONS["jp"],
                    STYLES["sans"],
                    tmp_dir / "Out-VF.ttf",
                    workers=1,
                )

    def test_cubic_offcurve_extrema_drive_classification_and_sidebearings(self) -> None:
        # Per .agents/docs/glyph-synthesis-and-metrics.md, horizontal bounding boxes and
        # sidebearings must use analytical cubic Bezier extrema (at t=0.5: 0.25*x_on + 0.75*x_ctrl):
        # 1) '一' (adv=1000): on-curve x in [60, 940], cubic extrema at [0.0, 1000.0] -> touches_left/right,
        #    preserving [0.0, 700.0] at wdth=70 (within 1.5 UPM cu2qu/integer rounding tolerance).
        # 2) 'く' (adv=1000): on-curve x in [260, 800], left cubic extremum at 0.25*260+0.75*180 = 200.0 ->
        #    lsb100=200.0, rsb100=200.0, and kana_sb_scale (0.35) yields lsb70=70.0, rsb70=70.0.
        edge_ops: RecordingOps = [
            ("moveTo", ((60.0, 100.0),)),
            ("curveTo", ((-20.0, 300.0), (-20.0, 500.0), (60.0, 700.0))),
            ("lineTo", ((940.0, 700.0),)),
            ("curveTo", ((1020.0, 500.0), (1020.0, 300.0), (940.0, 100.0))),
            ("closePath", ()),
        ]
        kana_ops: RecordingOps = [
            ("moveTo", ((260.0, 100.0),)),
            ("curveTo", ((180.0, 300.0), (180.0, 500.0), (260.0, 700.0))),
            ("lineTo", ((800.0, 700.0),)),
            ("lineTo", ((800.0, 100.0),)),
            ("closePath", ()),
        ]
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            tmp_dir = Path(tmp_str)
            src_path = _write_upstream_cff2(
                tmp_dir / "Source.otf",
                glyph_order=[".notdef", "uni4E00", "uni304F"],
                cmap={0x4E00: "uni4E00", 0x304F: "uni304F"},
                ops_by_glyph={"uni4E00": edge_ops, "uni304F": kana_ops},
                widths={".notdef": 500, "uni4E00": 1000, "uni304F": 1000},
            )
            out_ttf = tmp_dir / "Out-VF.ttf"
            with TTFont(src_path) as src_font:
                build_variable_font(
                    src_font, REGIONS["jp"], STYLES["sans"], out_ttf, workers=1
                )

            with TTFont(out_ttf) as vf:
                gs100 = vf.getGlyphSet(
                    location={"wght": 400.0, "wdth": 100.0}, normalized=False
                )
                gs70 = vf.getGlyphSet(
                    location={"wght": 400.0, "wdth": 70.0}, normalized=False
                )

                edge_b70 = glyph_bounds(gs70, "uni4E00")
                assert edge_b70 is not None
                self.assertEqual(gs70["uni4E00"].width, 700)
                self.assertAlmostEqual(edge_b70[0], 0.0, delta=1.5)
                self.assertAlmostEqual(
                    gs70["uni4E00"].width - edge_b70[2], 0.0, delta=1.5
                )

                kana_b100 = glyph_bounds(gs100, "uni304F")
                kana_b70 = glyph_bounds(gs70, "uni304F")
                assert kana_b100 is not None and kana_b70 is not None
                self.assertAlmostEqual(kana_b100[0], 200.0, delta=1.5)
                self.assertAlmostEqual(
                    gs100["uni304F"].width - kana_b100[2], 200.0, delta=1.5
                )
                self.assertAlmostEqual(kana_b70[0], 70.0, delta=1.5)
                self.assertAlmostEqual(
                    gs70["uni304F"].width - kana_b70[2], 70.0, delta=1.5
                )


if __name__ == "__main__":
    unittest.main()
