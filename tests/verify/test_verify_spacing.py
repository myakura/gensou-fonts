import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables._g_v_a_r import TupleVariation

from scripts.config import STYLES
from scripts.verify.verify import _check_condensed_kana_and_latin_spacing
from scripts.verify.verify_glyphs import run_glyph_verification_pool
from tests.font_fixtures import write_tiny_vf


class KanaAndLatinSpacingCheckTest(unittest.TestCase):
    def test_no_kana_with_bail_false_records_error_without_exception(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            vf_path = write_tiny_vf(Path(tmp_str) / "Tiny-VF.ttf")
            with TTFont(vf_path) as o_font:
                o_gs_def = o_font.getGlyphSet()
                o_cmap = dict(o_font.getBestCmap())
                errors: list[str] = []
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    ok = _check_condensed_kana_and_latin_spacing(
                        style=STYLES["sans"],
                        family_ps="GenSouSansJP",
                        o_font=o_font,
                        o_gs_def=o_gs_def,
                        o_cmap=o_cmap,
                        errors=errors,
                        bail=False,
                    )
                self.assertFalse(ok)
                self.assertTrue(
                    any("kana spacing check failed" in e for e in errors),
                    f"Expected kana spacing error, got: {errors}",
                )
                self.assertNotIn("[OK]", buf.getvalue())

    def test_verification_pool_expands_iup_gvar_consistently_across_reads(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            src_path = write_tiny_vf(tmp_dir / "Src-VF.ttf", advance=1000)
            vf_path = write_tiny_vf(tmp_dir / "Out-VF.ttf", advance=1000)

            with TTFont(vf_path) as vf:
                pen = TTGlyphPen(None)
                pen.moveTo((100, 100))
                pen.lineTo((100, 700))
                pen.lineTo((900, 700))
                pen.lineTo((900, 100))
                pen.closePath()
                vf["glyf"]["a"] = pen.glyph()
                vf["hmtx"].metrics["a"] = (1000, 100)
                # 4 outline points + 4 phantom points; points 1 and 3 are unencoded (None) for IUP.
                tv = TupleVariation(
                    {"wdth": (-1.0, -1.0, 0.0)},
                    [
                        (20, 0),
                        None,
                        (-220, 0),
                        None,
                        (0, 0),
                        (-300, 0),
                        (0, 0),
                        (0, 0),
                    ],
                )
                vf["gvar"].variations["a"] = [tv]
                vf.save(vf_path)

            res = run_glyph_verification_pool(
                src_path=src_path,
                vf_path=vf_path,
                items=[("a", "a", 0x4E00, True), ("a", "a", 0x4E00, True)],
                n_workers=1,
                area_check_weights=(400,),
            )
            # At wdth=100 (idx 0): xmin=100, xmax=900, width=1000 -> lsb+rsb = 200.0
            self.assertEqual(res.all_kanji_sums[0], [200.0, 200.0])
            # At wdth=70 (idx -1): IUP expands None points to +20/-220 -> xmin=120, xmax=680, width=700 -> lsb+rsb = 140.0
            self.assertEqual(res.all_kanji_sums[-1], [140.0, 140.0])


if __name__ == "__main__":
    unittest.main()
