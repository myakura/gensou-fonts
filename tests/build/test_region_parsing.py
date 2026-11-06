import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.config import REGIONS, parse_int_tokens, parse_region_tokens


class ParseRegionTokensTest(unittest.TestCase):
    def test_all_expands_to_supported_regions_only(self) -> None:
        supported_regions = [k for k, r in REGIONS.items() if r.supported]
        self.assertEqual(parse_region_tokens("all"), supported_regions)
        self.assertEqual(parse_region_tokens("JP"), ["jp"])

    def test_invalid_or_empty_region_tokens_raise_value_error(self) -> None:
        for bad_reg, sub in (
            ("", "At least one"),
            ("jp,", "Empty region"),
            ("bad", "Invalid region"),
            ("sc", "not yet verified"),
        ):
            with (
                self.subTest(bad_reg=bad_reg),
                self.assertRaisesRegex(ValueError, sub),
            ):
                parse_region_tokens(bad_reg)

    def test_parse_int_tokens_contract(self) -> None:
        self.assertEqual(parse_int_tokens("70, 75,80", "--wdth"), [70, 75, 80])
        for bad_int, sub in (
            ("", "At least one"),
            ("70,", "Empty value"),
            ("70,abc", "Invalid integer"),
        ):
            with (
                self.subTest(bad_int=bad_int),
                self.assertRaisesRegex(ValueError, sub),
            ):
                parse_int_tokens(bad_int, "--wdth")

    def test_unsupported_region_raises_not_yet_verified(self) -> None:
        for spec in ("sc", "SC", "jp,sc", "tc", "hk", "kr"):
            with self.subTest(spec=spec):
                with self.assertRaises(ValueError) as ctx:
                    parse_region_tokens(spec)
                self.assertIn("not yet verified", str(ctx.exception))

    def test_verify_cli_rejects_unsupported_region_at_argument_parsing(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        res = subprocess.run(
            [
                sys.executable,
                str(repo_root / "scripts" / "verify" / "verify.py"),
                "--region",
                "sc",
                "--style",
                "sans",
            ],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 2)
        self.assertIn("not yet verified", res.stderr)
        self.assertEqual(res.stdout, "")


if __name__ == "__main__":
    unittest.main()
