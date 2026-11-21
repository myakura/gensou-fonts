import sys
import tempfile
import unittest
from pathlib import Path

from fontTools.ttLib import TTFont

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.build.export_static import (
    MAX_GDI_NON_RIBBI_WEIGHT_LEN,
    format_gdi_legacy_family,
    update_static_metadata,
)
from scripts.config import REGIONS, STYLES, WEIGHT_META, WIDTH_META
from tests.font_fixtures import write_tiny_vf


class FormatGdiLegacyFamilyTest(unittest.TestCase):
    def test_ribbi_31_char_boundary_switches_from_w_name_to_w_short_to_gdi_short(
        self,
    ) -> None:
        # Exactly 31 chars with full w_name: "GenSou Sans JP " (15 chars) + 16-char w_name = 31
        w_name_16 = "CondensedWidth16"
        res_31 = format_gdi_legacy_family(
            "GenSou Sans JP", w_name_16, "Cond", "Regular", is_ribbi=True
        )
        self.assertEqual(res_31, f"GenSou Sans JP {w_name_16}")
        self.assertEqual(len(res_31), 31)

        # 32 chars with full w_name (17 chars) -> falls back to w_short ("ExtraCond", total 15 + 9 = 24 <= 31)
        w_name_17 = "MediumCondensed82"
        res_short = format_gdi_legacy_family(
            "GenSou Sans JP", w_name_17, "ExtraCond", "Regular", is_ribbi=True
        )
        self.assertEqual(res_short, "GenSou Sans JP ExtraCond")
        self.assertLessEqual(len(res_short), 31)

        # When base_family_en + " " + w_short exceeds 31 chars, falls back to GDI_WIDTH_SHORT ("ExCond")
        long_base = "A" * 22  # 22 + 1 + len("ExtraCond")=9 -> 32 > 31
        res_gdi_short = format_gdi_legacy_family(
            long_base, "ExtraCondensed", "ExtraCond", "Bold", is_ribbi=True
        )
        self.assertEqual(res_gdi_short, f"{long_base} ExCond")
        self.assertEqual(len(res_gdi_short), 29)

    def test_non_ribbi_31_char_boundary_and_consistent_width_abbreviation(
        self,
    ) -> None:
        self.assertEqual(MAX_GDI_NON_RIBBI_WEIGHT_LEN, 7)
        # Threshold for keeping w_short across all non-RIBBI weights:
        # len(base_family_en) + 1 + len(w_short) + 1 + 7 <= 31  <=>  len(base_family_en) + len(w_short) <= 22.
        # For "GenSou Serif JP" (len=15):
        # - w_short="MedCond" (len=7): 15 + 7 = 22 -> keeps "MedCond"
        #   - with "Black" (len=5): "GenSou Serif JP MedCond Black" (29 chars <= 31)
        #   - with "ExtraLight" (len=10): "GenSou Serif JP MedCond ExtraLight" is 34 > 31 -> abbreviates weight to "ExLight" (31 chars)
        res_exact_31 = format_gdi_legacy_family(
            "GenSou Serif JP",
            "MediumCondensed",
            "MedCond",
            "ExtraLight",
            is_ribbi=False,
        )
        self.assertEqual(res_exact_31, "GenSou Serif JP MedCond ExLight")
        self.assertEqual(len(res_exact_31), 31)

        # - w_short="ExtraCond" (len=9): 15 + 9 = 24 > 22 -> switches to GDI_WIDTH_SHORT["ExtraCond"] = "ExCond"
        #   across all non-RIBBI weights (even short ones like "Black") so width prefix stays consistent.
        res_consistent_short_wt = format_gdi_legacy_family(
            "GenSou Serif JP",
            "ExtraCondensed",
            "ExtraCond",
            "Black",
            is_ribbi=False,
        )
        self.assertEqual(res_consistent_short_wt, "GenSou Serif JP ExCond Black")
        self.assertLessEqual(len(res_consistent_short_wt), 31)


class UpdateStaticMetadataTest(unittest.TestCase):
    def test_updates_os2_head_and_name_records_for_ribbi_and_non_ribbi(
        self,
    ) -> None:
        region = REGIONS["jp"]
        style = STYLES["serif"]
        with tempfile.TemporaryDirectory() as tmp_str:
            vf_path = write_tiny_vf(Path(tmp_str) / "Tiny-VF.ttf")

            # Bold (wght=700, RIBBI) at wdth=75
            with TTFont(vf_path) as font_bold:
                ps_name, full_en, full_local = update_static_metadata(
                    font_bold, region, style, wdth=75, wght=700
                )
                self.assertEqual(ps_name, "GenSouSerifJPCond-Bold")
                self.assertEqual(full_en, "GenSou Serif JP Condensed Bold")
                self.assertEqual(full_local, "ゲンソウ明朝 JP コンデンス Bold")
                self.assertEqual(font_bold["OS/2"].usWeightClass, 700)
                self.assertEqual(font_bold["OS/2"].usWidthClass, 3)
                self.assertTrue(bool(font_bold["OS/2"].fsSelection & (1 << 5)))
                self.assertFalse(bool(font_bold["OS/2"].fsSelection & (1 << 6)))
                self.assertEqual(font_bold["OS/2"].panose.bWeight, 8)
                self.assertEqual(font_bold["OS/2"].panose.bProportion, 6)
                self.assertTrue(bool(font_bold["head"].macStyle & (1 << 0)))
                self.assertEqual(
                    font_bold["name"].getDebugName(1),
                    "GenSou Serif JP Condensed",
                )
                self.assertEqual(font_bold["name"].getDebugName(2), "Bold")
                self.assertEqual(
                    font_bold["name"].getDebugName(16),
                    "GenSou Serif JP Condensed",
                )
                self.assertEqual(font_bold["name"].getDebugName(17), "Bold")

            # ExtraLight (wght=250, non-RIBBI) at wdth=70
            with TTFont(vf_path) as font_el:
                ps_name, full_en, _ = update_static_metadata(
                    font_el, region, style, wdth=70, wght=250
                )
                self.assertEqual(ps_name, "GenSouSerifJPExtraCond-ExtraLight")
                self.assertEqual(full_en, "GenSou Serif JP ExtraCondensed ExtraLight")
                self.assertEqual(font_el["OS/2"].usWeightClass, 250)
                self.assertEqual(font_el["OS/2"].usWidthClass, 2)
                self.assertFalse(bool(font_el["OS/2"].fsSelection & (1 << 5)))
                self.assertTrue(bool(font_el["OS/2"].fsSelection & (1 << 6)))
                self.assertEqual(font_el["OS/2"].panose.bWeight, 2)
                self.assertFalse(bool(font_el["head"].macStyle & (1 << 0)))
                self.assertEqual(
                    font_el["name"].getDebugName(1),
                    "GenSou Serif JP ExCond ExLight",
                )
                self.assertEqual(font_el["name"].getDebugName(2), "Regular")
                self.assertEqual(
                    font_el["name"].getDebugName(16),
                    "GenSou Serif JP ExtraCondensed",
                )
                self.assertEqual(font_el["name"].getDebugName(17), "ExtraLight")


class GdiNamingMatrixTest(unittest.TestCase):
    def test_supported_regions_and_styles_satisfy_gdi_31_char_invariants(self) -> None:
        supported_regions = [r for r in REGIONS.values() if r.supported]
        self.assertTrue(supported_regions)

        for region in supported_regions:
            for style in STYLES.values():
                with self.subTest(region=region.key, style=style.key):
                    base_family_en, _, _ = style.family_names(region)
                    matrix_long: list[tuple[int, int, str, int]] = []
                    matrix_trunc: dict[tuple[str, str], list[tuple[int, int]]] = {}
                    matrix_prefixes: dict[int, set[str]] = {}
                    for d_val, (w_en, w_short, _) in WIDTH_META.items():
                        for w_val, (
                            wt_en,
                            _,
                            _,
                            is_bold_ribbi,
                        ) in WEIGHT_META.items():
                            is_ribbi = is_bold_ribbi or wt_en == "Regular"
                            n1 = format_gdi_legacy_family(
                                base_family_en, w_en, w_short, wt_en, is_ribbi
                            )
                            n2 = wt_en if is_ribbi else "Regular"
                            if len(n1) > 31:
                                matrix_long.append((d_val, w_val, n1, len(n1)))
                            matrix_trunc.setdefault((n1[:31].rstrip(), n2), []).append(
                                (d_val, w_val)
                            )
                            if not is_ribbi:
                                matrix_prefixes.setdefault(d_val, set()).add(
                                    n1.rsplit(" ", 1)[0]
                                )
                    matrix_collisions = [
                        (k, v) for k, v in matrix_trunc.items() if len(v) > 1
                    ]
                    matrix_inconsistent = {
                        d: sorted(v) for d, v in matrix_prefixes.items() if len(v) > 1
                    }
                    self.assertEqual(matrix_long, [])
                    self.assertEqual(matrix_collisions, [])
                    self.assertEqual(matrix_inconsistent, {})


if __name__ == "__main__":
    unittest.main()
