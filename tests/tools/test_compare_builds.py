import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.tools.compare_builds import compare_builds
from tests.font_fixtures import write_tiny_vf


class CompareBuildsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _build(self, name: str, **kwargs) -> Path:
        build_dir = self.root / name
        (build_dir / "variable").mkdir(parents=True)
        write_tiny_vf(build_dir / "variable" / "Tiny-VF.ttf", **kwargs)
        return build_dir

    def test_identical_builds(self) -> None:
        self.assertEqual(compare_builds(self._build("a"), self._build("b")), [])

    def test_head_modified_is_ignored(self) -> None:
        a = self._build("a", modified=3_000_000_000)
        b = self._build("b", modified=3_100_000_000)
        self.assertEqual(compare_builds(a, b), [])

    def test_changed_hmtx_is_reported(self) -> None:
        a = self._build("a", advance=500)
        b = self._build("b", advance=520)
        diffs = compare_builds(a, b)
        self.assertIn("variable/Tiny-VF.ttf: hmtx", diffs)

    def test_single_files(self) -> None:
        a = write_tiny_vf(self.root / "a.ttf", advance=500)
        b = write_tiny_vf(self.root / "b.ttf", advance=520)
        self.assertIn("b.ttf: hmtx", compare_builds(a, b))

    def test_missing_font_is_reported(self) -> None:
        a = self._build("a")
        b = self._build("b")
        write_tiny_vf(a / "variable" / "Extra-VF.ttf")
        self.assertIn(f"variable/Extra-VF.ttf: missing in {b}", compare_builds(a, b))

    def test_empty_directory_is_rejected(self) -> None:
        a = self._build("a")
        empty = self.root / "empty"
        empty.mkdir()
        with self.assertRaisesRegex(FileNotFoundError, "No .ttf files"):
            compare_builds(a, empty)


if __name__ == "__main__":
    unittest.main()
