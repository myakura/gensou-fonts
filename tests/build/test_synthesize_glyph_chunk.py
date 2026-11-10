import sys
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import patch

import numpy as np
from fontTools.pens.cu2quPen import Cu2QuMultiPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import newTable
from fontTools.ttLib.tables._g_l_y_f import GlyphCoordinates
from fontTools.varLib import models

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.build.build_vf import _synthesize_glyph_chunk
from scripts.build.vf_synthesis import Point2D, RecordingOps
from scripts.config import STYLES, VF_MASTER_WEIGHTS, VF_MASTER_WIDTHS, MasterKey


class _FakeGlyph:
    def __init__(self, pts: list[Point2D], width: int = 1000) -> None:
        self._pts = pts
        self.width = width

    def draw(self, pen) -> None:
        if not self._pts:
            return
        pen.moveTo(self._pts[0])
        for pt in self._pts[1:]:
            pen.lineTo(pt)
        pen.closePath()


class _FakeCubicGlyph:
    def __init__(self, ops: RecordingOps, width: int = 1000) -> None:
        self._ops = ops
        self.width = width

    def draw(self, pen) -> None:
        for op, args in self._ops:
            getattr(pen, op)(*args)


def _make_worker_state(
    gset250: dict[str, object],
    gset900: dict[str, object],
) -> dict[str, object]:
    style = STYLES["sans"]
    params = style.condensation
    weights = list(VF_MASTER_WEIGHTS)
    widths = list(VF_MASTER_WIDTHS)
    master_keys: list[MasterKey] = [(w, d) for d in widths for w in weights]
    ys_scan = np.linspace(params.scan_y_min, params.scan_y_max, params.scan_y_count)[
        None, :
    ]
    tt_pens = [TTGlyphPen(None, outputImpliedClosingLine=False) for _ in master_keys]
    multi_pen = Cu2QuMultiPen(
        tt_pens,
        max_err=params.cu2qu_max_err,
        reverse_direction=True,
    )
    worker_glyf = newTable("glyf")
    worker_glyf.glyphs = {}
    w_norm = {250.0: -1.0, 400.0: 0.0, 900.0: 1.0}
    d_norm = {100.0: 0.0, 70.0: -1.0}
    locs = [{"wght": w_norm[w], "wdth": d_norm[d]} for w, d in master_keys]
    var_model = models.VariationModel(locs, axisOrder=["wght", "wdth"])
    return {
        "gset250": gset250,
        "gset900": gset900,
        "style": style,
        "params": params,
        "weights": weights,
        "avar_t": {250.0: 0.0, 400.0: 0.21, 900.0: 1.0},
        "master_keys": master_keys,
        "ys_scan": ys_scan,
        "tt_pens": tt_pens,
        "multi_pen": multi_pen,
        "worker_glyf": worker_glyf,
        "var_model": var_model,
        "round_func": partial(GlyphCoordinates.__round__, round=round),
    }


class SynthesizeGlyphChunkPointCountTest(unittest.TestCase):
    def test_empty_glyph_in_both_masters_returns_empty_outline(self) -> None:
        state = _make_worker_state(
            {"space": _FakeGlyph([], width=500)},
            {"space": _FakeGlyph([], width=500)},
        )
        with patch.dict("scripts.build.build_vf._VF_WORKER_STATE", state, clear=True):
            res = _synthesize_glyph_chunk([("space", " ")])
        self.assertEqual(len(res), 1)
        gname, base_g, hmtx_g, _, _ = res[0]
        self.assertEqual(gname, "space")
        self.assertEqual(base_g.numberOfContours, 0)
        self.assertEqual(hmtx_g[(400.0, 100.0)], (500, 0))

    def test_mismatched_point_counts_between_masters_raises_value_error_with_glyph_name(
        self,
    ) -> None:
        state = _make_worker_state(
            {"uni4E00": _FakeGlyph([(0.0, 0.0), (0.0, 700.0), (500.0, 700.0)])},
            {
                "uni4E00": _FakeGlyph(
                    [(0.0, 0.0), (0.0, 700.0), (500.0, 700.0), (500.0, 0.0)]
                )
            },
        )
        with (
            patch.dict("scripts.build.build_vf._VF_WORKER_STATE", state, clear=True),
            self.assertRaisesRegex(ValueError, "uni4E00"),
        ):
            _synthesize_glyph_chunk([("uni4E00", "一")])

    def test_empty_250_master_and_non_empty_900_master_raises_value_error(
        self,
    ) -> None:
        state = _make_worker_state(
            {"uni4E8C": _FakeGlyph([])},
            {"uni4E8C": _FakeGlyph([(0.0, 0.0), (0.0, 700.0), (500.0, 700.0)])},
        )
        with (
            patch.dict("scripts.build.build_vf._VF_WORKER_STATE", state, clear=True),
            self.assertRaisesRegex(ValueError, "uni4E8C"),
        ):
            _synthesize_glyph_chunk([("uni4E8C", "二")])

    def test_cubic_offcurve_extrema_drive_classification_and_sidebearings(self) -> None:
        # Per .agents/docs/glyph-synthesis-and-metrics.md, horizontal bounding boxes and
        # sidebearings must use analytical cubic Bezier extrema (at t=0.5: 0.25*x_on + 0.75*x_ctrl):
        # 1) '一' (adv=1000): on-curve x in [60, 940], cubic extrema at [0.0, 1000.0] -> touches_left/right,
        #    preserving [0.0, 700.0] at wdth=70 -> sb_g[400.0] == (0.0, 0.0, 0.0, 0.0).
        # 2) 'く' (adv=1000): on-curve x in [260, 800], left cubic extremum at 0.25*260+0.75*180 = 200.0 ->
        #    lsb100=200.0, rsb100=200.0, and kana_sb_scale (0.35) yields lsb70=70.0, rsb70=70.0.
        edge_ops: RecordingOps = [
            ("moveTo", ((60.0, 100.0),)),
            ("curveTo", ((-20.0, 300.0), (-20.0, 500.0), (60.0, 700.0))),
            ("lineTo", ((940.0, 700.0),)),
            ("curveTo", ((1020.0, 500.0), (1020.0, 300.0), (940.0, 100.0))),
            ("closePath", ()),
        ]
        kana_ops: RecordingOps = [
            ("moveTo", ((260.0, 100.0),)),
            ("curveTo", ((180.0, 300.0), (180.0, 500.0), (260.0, 700.0))),
            ("lineTo", ((800.0, 700.0),)),
            ("lineTo", ((800.0, 100.0),)),
            ("closePath", ()),
        ]
        gset = {
            "uni4E00": _FakeCubicGlyph(edge_ops, width=1000),
            "uni304F": _FakeCubicGlyph(kana_ops, width=1000),
        }
        state = _make_worker_state(gset, gset)
        with patch.dict("scripts.build.build_vf._VF_WORKER_STATE", state, clear=True):
            res = _synthesize_glyph_chunk([("uni4E00", "一"), ("uni304F", "く")])

        sb_edge = res[0][4][400.0]
        for val in sb_edge:
            self.assertAlmostEqual(val, 0.0, places=1)

        sb_kana = res[1][4][400.0]
        self.assertAlmostEqual(sb_kana[0], 200.0, places=2)
        self.assertAlmostEqual(sb_kana[1], 200.0, places=2)
        self.assertAlmostEqual(sb_kana[2], 70.0, places=1)
        self.assertAlmostEqual(sb_kana[3], 70.0, places=1)


if __name__ == "__main__":
    unittest.main()
