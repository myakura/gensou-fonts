import dataclasses
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.config import REGIONS, STYLES, verify_source_sha256


class SourceSha256Test(unittest.TestCase):
    def test_unchanged_pinned_source_passes(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        region = REGIONS["jp"]
        style = STYLES["sans"]
        src_path = style.source_path(repo_root / "sources", region)
        if not src_path.exists():
            self.skipTest(f"Missing source font: {src_path}")
        verify_source_sha256(src_path, style, region)

    def test_supported_region_without_sha256_pin_raises_value_error(self) -> None:
        region = REGIONS["jp"]
        style_no_pin = dataclasses.replace(STYLES["sans"], sha256_by_region={})
        with tempfile.TemporaryDirectory() as tmp_str:
            dummy_src = Path(tmp_str) / "SourceHanSansJP-VF.otf"
            dummy_src.write_bytes(b"dummy")
            with self.assertRaisesRegex(ValueError, "Missing SHA-256 pin"):
                verify_source_sha256(dummy_src, style_no_pin, region)

    def test_modified_source_raises_with_both_hashes(self) -> None:
        region = REGIONS["jp"]
        style = STYLES["sans"]
        expected = style.expected_sha256(region)
        assert expected is not None
        repo_root = Path(__file__).resolve().parents[2]
        orig_path = style.source_path(repo_root / "sources", region)
        with tempfile.TemporaryDirectory() as tmp_str:
            corrupted = Path(tmp_str) / orig_path.name
            if orig_path.exists():
                shutil.copyfile(orig_path, corrupted)
                with corrupted.open("r+b") as f:
                    b0 = f.read(1)
                    f.seek(0)
                    f.write(bytes([b0[0] ^ 0xFF]))
            else:
                corrupted.write_bytes(b"corrupted source font bytes")
            with self.assertRaises(ValueError) as ctx:
                verify_source_sha256(corrupted, style, region)
            msg = str(ctx.exception)
            self.assertIn("SHA-256", msg)
            self.assertIn(expected, msg)


if __name__ == "__main__":
    unittest.main()
