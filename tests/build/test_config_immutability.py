import unittest
from typing import Any

from scripts.build.export_static import GDI_WEIGHT_SHORT, GDI_WIDTH_SHORT
from scripts.config import REGIONS, STYLES, WEIGHT_META, WIDTH_META
from scripts.verify import verify_glyphs


class ConfigImmutabilityTest(unittest.TestCase):
    def test_region_and_style_configs_are_hashable(self) -> None:
        regions = list(REGIONS.values())
        styles = list(STYLES.values())

        self.assertEqual(len({hash(r) for r in regions}), len(regions))
        self.assertEqual(len(set(regions)), len(regions))
        self.assertEqual(len({hash(s) for s in styles}), len(styles))
        self.assertEqual(len(set(styles)), len(styles))

        region_map = {r: r.key for r in regions}
        style_map = {s: s.key for s in styles}
        self.assertEqual(region_map[REGIONS["jp"]], "jp")
        self.assertEqual(style_map[STYLES["sans"]], "sans")

    def test_constant_mappings_are_frozendict_and_reject_mutation(self) -> None:
        constants: list[tuple[str, Any, Any, Any]] = [
            ("REGIONS", REGIONS, "jp", REGIONS["jp"]),
            ("STYLES", STYLES, "sans", STYLES["sans"]),
            ("WIDTH_META", WIDTH_META, 70, WIDTH_META[70]),
            ("WEIGHT_META", WEIGHT_META, 400, WEIGHT_META[400]),
            ("GDI_WIDTH_SHORT", GDI_WIDTH_SHORT, "ExtraCond", "ExCond"),
            ("GDI_WEIGHT_SHORT", GDI_WEIGHT_SHORT, "Medium", "Med"),
        ]
        for name, mapping, existing_key, value in constants:
            with self.subTest(constant=name):
                self.assertIsInstance(mapping, frozendict)
                with self.assertRaises(TypeError):
                    mapping[existing_key] = value
                with self.assertRaises(TypeError):
                    del mapping[existing_key]

    def test_config_dataclass_mappings_are_frozendict_and_reject_mutation(
        self,
    ) -> None:
        for key, region in REGIONS.items():
            with self.subTest(region=key):
                names: Any = region.width_names_local
                self.assertIsInstance(names, frozendict)
                with self.assertRaises(TypeError):
                    names[70] = "mutated"
                with self.assertRaises(TypeError):
                    del names[70]

        for key, style in STYLES.items():
            with self.subTest(style=key):
                pins: Any = style.sha256_by_region
                self.assertIsInstance(pins, frozendict)
                with self.assertRaises(TypeError):
                    pins["jp"] = "0" * 64
                with self.assertRaises(TypeError):
                    del pins["jp"]

    def test_kanji_scalar_cache_uses_order_independent_frozendict_keys(self) -> None:
        previous_state = verify_glyphs._VERIFY_WORKER_STATE.copy()
        try:
            verify_glyphs._VERIFY_WORKER_STATE.clear()
            verify_glyphs._VERIFY_WORKER_STATE["scalar_cache"] = {}
            loc_tuples = [
                (100, 400, {"wght": 0.0, "wdth": 0.0}, None),
                (70, 700, {"wght": 0.6, "wdth": -1.0}, None),
            ]
            axes_a = [
                {"wght": (-1.0, -1.0, 0.0), "wdth": (-1.0, -1.0, 0.0)},
                {"wdth": (-1.0, -1.0, 0.0)},
            ]
            axes_b = [
                {"wdth": (-1.0, -1.0, 0.0), "wght": (-1.0, -1.0, 0.0)},
                {"wdth": (-1.0, -1.0, 0.0)},
            ]

            first = verify_glyphs._get_kanji_scalars(axes_a, loc_tuples)
            second = verify_glyphs._get_kanji_scalars(axes_b, loc_tuples)

            self.assertIs(first, second)
            self.assertEqual(len(verify_glyphs._VERIFY_WORKER_STATE["scalar_cache"]), 1)
            (cache_key,) = verify_glyphs._VERIFY_WORKER_STATE["scalar_cache"].keys()
            self.assertTrue(all(isinstance(item, frozendict) for item in cache_key))
        finally:
            verify_glyphs._VERIFY_WORKER_STATE.clear()
            verify_glyphs._VERIFY_WORKER_STATE.update(previous_state)


if __name__ == "__main__":
    unittest.main()
