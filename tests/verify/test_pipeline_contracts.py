import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.config import REGIONS, STYLES
from scripts.verify.verify_contracts import verify_pipeline_contracts
from tests.font_fixtures import write_tiny_vf


class PipelineContractsTest(unittest.TestCase):
    def test_contracts_hold_for_every_style(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            vf_path = write_tiny_vf(Path(tmp_str) / "Tiny-VF.ttf")
            for style in STYLES.values():
                with (
                    self.subTest(style=style.key),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    self.assertEqual(
                        verify_pipeline_contracts(REGIONS["jp"], style, vf_path), []
                    )


if __name__ == "__main__":
    unittest.main()
