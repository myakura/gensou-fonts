import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.verify.verify import _check_area_fidelity
from scripts.verify.verify_glyphs import GlyphPoolResult, run_glyph_verification_pool
from tests.font_fixtures import write_tiny_vf


class AreaFidelityCheckTest(unittest.TestCase):
    def test_missing_weight_in_area_results_fails_instead_of_skipping(self) -> None:
        pool_res = GlyphPoolResult(
            processed_pairs=1,
            lost_outlines=[],
            non_empty_glyphs=["a"],
            closing_gap_glyphs=set(),
            area_results={250: [(0.0, 0.0, "a", False)]},
            touch_count=0,
            lost_contact=[],
            all_kanji_sums=[],
        )
        errors: list[str] = []
        with contextlib.redirect_stdout(io.StringIO()):
            ok = _check_area_fidelity(
                family_ps="GenSouSansJP",
                test_weights=(250, 300),
                adv_max_by_weight={250: 0.0, 300: 0.0},
                pool_res=pool_res,
                g2c={"a": 0x61},
                max_mean_shift=0.50,
                errors=errors,
                bail=False,
            )
        self.assertFalse(ok)
        self.assertTrue(
            any("wght=300" in e for e in errors),
            f"Expected missing weight error for wght=300, got: {errors}",
        )

    def test_pool_computes_area_results_for_all_requested_weights(self) -> None:
        weights = (250, 300, 350, 400, 500, 600, 700, 900)
        with tempfile.TemporaryDirectory() as tmp_str:
            vf_path = write_tiny_vf(Path(tmp_str) / "Tiny-VF.ttf")
            res = run_glyph_verification_pool(
                src_path=vf_path,
                vf_path=vf_path,
                items=[("a", "a", 0x61, False)],
                n_workers=1,
                area_check_weights=weights,
            )
        self.assertEqual(set(res.area_results.keys()), set(weights))
        for w in weights:
            self.assertEqual(len(res.area_results[w]), 1)


if __name__ == "__main__":
    unittest.main()
