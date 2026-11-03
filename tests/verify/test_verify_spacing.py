import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

from fontTools.ttLib import TTFont

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.config import STYLES
from scripts.verify.verify import _check_condensed_kana_and_latin_spacing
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


if __name__ == "__main__":
    unittest.main()
