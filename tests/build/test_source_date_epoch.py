import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fontTools.fontBuilder import FontBuilder
from fontTools.misc.timeTools import epoch_diff
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.ttLib import TTFont, newTable

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts import config
from scripts.build.build_vf import build_variable_font
from scripts.config import REGIONS, STYLES, ensure_source_date_epoch


def _write_tiny_upstream_cff2(path: Path) -> Path:
    fb = FontBuilder(unitsPerEm=1000, isTTF=False)
    fb.setupGlyphOrder([".notdef", "a"])
    fb.setupCharacterMap({0x61: "a"})
    pen_notdef = T2CharStringPen(None, None, CFF2=True)
    pen_a = T2CharStringPen(None, None, CFF2=True)
    pen_a.moveTo((50, 0))
    pen_a.lineTo((50, 700))
    pen_a.lineTo((450, 700))
    pen_a.closePath()
    fb.setupNameTable({"familyName": "Tiny", "styleName": "Regular"})
    fb.setupFvar(
        axes=[("wght", 250, 250, 900, "Weight")],
        instances=[],
    )
    fb.setupCFF2(
        charStringsDict={
            ".notdef": pen_notdef.getCharString(),
            "a": pen_a.getCharString(),
        },
        regions=[{"wght": (0.0, 1.0, 1.0)}],
    )
    fb.setupHorizontalMetrics({".notdef": (500, 0), "a": (500, 50)})
    fb.setupHorizontalHeader(ascent=880, descent=-120)
    fb.setupOS2()
    fb.setupPost()

    avar = newTable("avar")
    avar.segments = {"wght": {-1.0: -1.0, 0.0: 0.0, 0.2308: 0.39, 1.0: 1.0}}
    fb.font["avar"] = avar
    fb.save(str(path))
    return path


class EnsureSourceDateEpochTest(unittest.TestCase):
    def test_unset_env_returns_configured_release_epoch(self) -> None:
        self.assertTrue(hasattr(config, "FONT_SOURCE_DATE_EPOCH"))
        self.assertFalse(hasattr(config, "DEFAULT_SOURCE_DATE_EPOCH"))
        expected = getattr(config, "FONT_SOURCE_DATE_EPOCH", 1767225600)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SOURCE_DATE_EPOCH", None)
            epoch = ensure_source_date_epoch()
            self.assertEqual(epoch, expected)
            self.assertEqual(os.environ.get("SOURCE_DATE_EPOCH"), str(expected))

    def test_set_env_returns_env_value(self) -> None:
        with patch.dict(os.environ, {"SOURCE_DATE_EPOCH": "1700000000"}, clear=False):
            epoch = ensure_source_date_epoch()
            self.assertEqual(epoch, 1700000000)
            self.assertEqual(os.environ.get("SOURCE_DATE_EPOCH"), "1700000000")

    def test_build_variable_font_sets_source_date_epoch_directly(self) -> None:
        expected = config.FONT_SOURCE_DATE_EPOCH
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            patch.dict(os.environ, {}, clear=False),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            os.environ.pop("SOURCE_DATE_EPOCH", None)
            tmp_dir = Path(tmp_str)
            src_path = _write_tiny_upstream_cff2(tmp_dir / "Source.otf")
            out_ttf = tmp_dir / "Out-VF.ttf"
            with TTFont(src_path) as src_font:
                build_variable_font(
                    src_font, REGIONS["jp"], STYLES["sans"], out_ttf, workers=1
                )
            self.assertEqual(os.environ.get("SOURCE_DATE_EPOCH"), str(expected))
            with TTFont(out_ttf) as built_vf:
                self.assertEqual(built_vf["head"].modified, expected - epoch_diff)


if __name__ == "__main__":
    unittest.main()
