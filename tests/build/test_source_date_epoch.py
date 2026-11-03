import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts import config
from scripts.config import ensure_source_date_epoch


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


if __name__ == "__main__":
    unittest.main()
