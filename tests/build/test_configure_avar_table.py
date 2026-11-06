import sys
import tempfile
import unittest
from pathlib import Path

from fontTools.misc.fixedTools import floatToFixedToFloat
from fontTools.ttLib import TTFont

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.build.vf_tables import configure_avar_table
from tests.font_fixtures import write_tiny_vf


class ConfigureAvarTableTest(unittest.TestCase):
    def test_remaps_segments_at_and_near_axis_ends_and_ignores_negative_keys(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            vf_path = write_tiny_vf(Path(tmp_str) / "Tiny-VF.ttf")
            with TTFont(vf_path) as vf:
                # Include negative key (-1.0), exact endpoints (0.0 -> wght=250, 1.0 -> wght=900),
                # near-endpoints (1/650 -> wght=251, 649/650 -> wght=899),
                # and segments around wght=400 (149/650 -> 399, 150/650 -> 400, 151/650 -> 401).
                t400 = 0.21
                wght_segments = {
                    -1.0: -1.0,
                    0.0: 0.0,
                    1.0 / 650.0: 0.002,
                    149.0 / 650.0: 0.208,
                    150.0 / 650.0: t400,
                    151.0 / 650.0: 0.212,
                    649.0 / 650.0: 0.998,
                    1.0: 1.0,
                }
                configure_avar_table(vf, wght_segments)

                self.assertIn("avar", vf)
                segs = vf["avar"].segments
                self.assertEqual(segs["wdth"], {-1.0: -1.0, 0.0: 0.0, 1.0: 1.0})

                wght_out = segs["wght"]
                for required in (-1.0, 0.0, 1.0):
                    self.assertEqual(wght_out[required], required)

                # Near-lower-end wght=251 -> u_in = (251 - 400) / 150 = -149/150
                u_in_251 = floatToFixedToFloat(-149.0 / 150.0, 14)
                u_out_251 = floatToFixedToFloat((0.002 / t400) - 1.0, 14)
                self.assertEqual(wght_out[u_in_251], u_out_251)

                # Near-400 below: wght=399 -> u_in = -1/150
                u_in_399 = floatToFixedToFloat(-1.0 / 150.0, 14)
                u_out_399 = floatToFixedToFloat((0.208 / t400) - 1.0, 14)
                self.assertEqual(wght_out[u_in_399], u_out_399)

                # Near-400 above: wght=401 -> u_in = +1/500
                u_in_401 = floatToFixedToFloat(1.0 / 500.0, 14)
                u_out_401 = floatToFixedToFloat((0.212 - t400) / (1.0 - t400), 14)
                self.assertEqual(wght_out[u_in_401], u_out_401)

                # Near-upper-end wght=899 -> u_in = 499/500
                u_in_899 = floatToFixedToFloat(499.0 / 500.0, 14)
                u_out_899 = floatToFixedToFloat((0.998 - t400) / (1.0 - t400), 14)
                self.assertEqual(wght_out[u_in_899], u_out_899)

    def test_rejects_empty_segments_or_out_of_range_t400(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            vf_path = write_tiny_vf(Path(tmp_str) / "Tiny-VF.ttf")
            with TTFont(vf_path) as vf:
                with self.assertRaisesRegex(ValueError, "missing 'wght' segments"):
                    configure_avar_table(vf, {})

                with self.assertRaisesRegex(ValueError, "Invalid t400"):
                    configure_avar_table(vf, {0.0: 0.0, 1.0: 0.0})

                with self.assertRaisesRegex(ValueError, "Invalid t400"):
                    configure_avar_table(vf, {0.0: 1.0, 1.0: 1.0})


if __name__ == "__main__":
    unittest.main()
