import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.tools.preview import (
    apply_gpos_layout,
    parse_features,
    parse_presets,
)
from tests.font_fixtures import write_tiny_vf


class PreviewValidationTest(unittest.TestCase):
    def test_parse_presets_rejects_empty_elements(self) -> None:
        for bad in ("", "100:400,", ",100:400", "100:400,,70:700"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_presets(bad)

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
