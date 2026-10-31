import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from config import STYLES
from package_release import render_style_ofl_text


class RenderStyleOflTextTest(unittest.TestCase):
    def test_current_ofl_serif_starts_with_serif_copyright_years(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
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


if __name__ == "__main__":
    unittest.main()
