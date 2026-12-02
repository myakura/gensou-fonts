import unittest
from unittest.mock import patch

import numpy as np
from fontTools.pens.cu2quPen import Cu2QuMultiPen
from fontTools.pens.ttGlyphPen import TTGlyphPen

from scripts.build.vf_synthesis import (
    Point2D,
    RecordingOps,
    classify_glyph,
    cubic_x_bounds_and_skel,
    draw_masters_to_multi_pen,
    extract_curve_quads,
    flatten_ops_points,
    transform_condensed_glyph,
)
from scripts.config import STYLES, VF_MASTER_WEIGHTS


class ClassifyGlyphTest(unittest.TestCase):
    def setUp(self) -> None:
        self.params = STYLES["sans"].condensation

    def test_categories_from_codepoint_and_metrics(self) -> None:
        cjk = classify_glyph("漢", 1000, 1000, 1000, 50.0, 50.0, self.params)
        self.assertFalse(cjk.is_proportional)
        self.assertFalse(cjk.is_zero_adv)
        self.assertIsNone(cjk.yakumono_kind)
        self.assertFalse(cjk.is_kana)
        self.assertFalse(cjk.is_cell_or_edge_locked)

        kana = classify_glyph("あ", 1000, 1000, 1000, 80.0, 80.0, self.params)
        self.assertTrue(kana.is_kana)
        self.assertFalse(kana.is_proportional)
        self.assertIsNone(kana.yakumono_kind)

        # U+30FC prolonged sound mark is excluded from fullwidth kana
        prolonged = classify_glyph("ー", 1000, 1000, 1000, 80.0, 80.0, self.params)
        self.assertFalse(prolonged.is_kana)

        open_yaku = classify_glyph("「", 1000, 1000, 1000, 450.0, 100.0, self.params)
        self.assertEqual(open_yaku.yakumono_kind, "opening")
        self.assertFalse(open_yaku.is_kana)

        close_yaku = classify_glyph("」", 1000, 1000, 1000, 100.0, 450.0, self.params)
        self.assertEqual(close_yaku.yakumono_kind, "closing")

        center_yaku = classify_glyph("・", 1000, 1000, 1000, 400.0, 400.0, self.params)
        self.assertEqual(center_yaku.yakumono_kind, "centered")

        # Vertical presentation form is excluded from yakumono classification
        vert_form = classify_glyph(
            "\ufe41", 1000, 1000, 1000, 450.0, 100.0, self.params
        )
        self.assertIsNone(vert_form.yakumono_kind)

        # Heuristic punctuation classification by sidebearing asymmetry
        asym_open = classify_glyph("«", 1000, 1000, 1000, 450.0, 100.0, self.params)
        self.assertEqual(asym_open.yakumono_kind, "opening")
        asym_close = classify_glyph("»", 1000, 1000, 1000, 100.0, 450.0, self.params)
        self.assertEqual(asym_close.yakumono_kind, "closing")

        prop_narrow = classify_glyph("A", 650, 650, 650, 40.0, 40.0, self.params)
        self.assertTrue(prop_narrow.is_proportional)
        self.assertIsNone(prop_narrow.yakumono_kind)

        prop_var_adv = classify_glyph("W", 920, 950, 980, 40.0, 40.0, self.params)
        self.assertTrue(prop_var_adv.is_proportional)

        halfwidth = classify_glyph("ｱ", 500, 500, 500, 40.0, 40.0, self.params)
        self.assertFalse(halfwidth.is_proportional)
        self.assertFalse(halfwidth.is_kana)
        self.assertIsNone(halfwidth.yakumono_kind)

        zero_adv = classify_glyph("\u3099", 0, 0, 0, -200.0, 100.0, self.params)
        self.assertTrue(zero_adv.is_zero_adv)
        self.assertFalse(zero_adv.is_proportional)

        box_draw = classify_glyph("─", 1000, 1000, 1000, 50.0, 50.0, self.params)
        self.assertTrue(box_draw.is_cell_or_edge_locked)
        self.assertFalse(box_draw.touches_left)
        self.assertFalse(box_draw.touches_right)

        edge_touch = classify_glyph("漢", 1000, 1000, 1000, 0.0, 1.5, self.params)
        self.assertTrue(edge_touch.touches_left)
        self.assertTrue(edge_touch.touches_right)
        self.assertTrue(edge_touch.is_cell_or_edge_locked)


class CubicXBoundsAndSkelTest(unittest.TestCase):
    def test_line_only_returns_oncurve_bounds(self) -> None:
        dx_skel = np.array([-200.0, 150.0, -50.0], dtype=np.float64)
        dx_r = np.array([-10.0, 20.0, 5.0], dtype=np.float64)
        xmin, xmax, sk_min, sk_max = cubic_x_bounds_and_skel(
            dx_skel=dx_skel,
            dx_r=dx_r,
            x_center_new=350.0,
            s_w=0.8,
            oncurve_indices=[0, 1, 2],
            curve_quads=None,
        )
        self.assertAlmostEqual(xmin, 350.0 + 0.8 * (-200.0) - 10.0)
        self.assertAlmostEqual(xmax, 350.0 + 0.8 * 150.0 + 20.0)
        self.assertAlmostEqual(sk_min, -200.0)
        self.assertAlmostEqual(sk_max, 150.0)

    def test_interior_cubic_extremum_and_linear_quadratic_branch(self) -> None:
        # First curve: endpoints at dx_skel=0, control points bulge right (+300) -> extremum at t=0.5 (x = 0.75 * 300 = 225)
        # Second curve: chosen so a = -x0 + 3*x1 - 3*x2 + x3 == 0 (linear derivative branch) with interior minimum at t=0.5
        # For x0=0, x1=-100, x2=-100, x3=0 -> a = 0 - 300 + 300 + 0 = 0, b = 0 + 200 - 100 = 100, c = -100 -> t_lin = 0.5, bx(0.5) = -75
        ops: RecordingOps = [
            ("moveTo", ((0.0, 0.0),)),
            ("curveTo", ((300.0, 100.0), (300.0, 200.0), (0.0, 300.0))),
            ("curveTo", ((-100.0, 400.0), (-100.0, 500.0), (0.0, 600.0))),
            ("closePath", ()),
        ]
        quads = extract_curve_quads(ops)
        self.assertIsNotNone(quads)
        pts = flatten_ops_points(ops)
        dx_skel = pts[:, 0]
        dx_r = np.zeros_like(dx_skel)
        oncurve_indices = [0, 3, 6]
        xmin, xmax, sk_min, sk_max = cubic_x_bounds_and_skel(
            dx_skel=dx_skel,
            dx_r=dx_r,
            x_center_new=500.0,
            s_w=1.0,
            oncurve_indices=oncurve_indices,
            curve_quads=quads,
        )
        self.assertAlmostEqual(xmin, 500.0 - 75.0)
        self.assertAlmostEqual(xmax, 500.0 + 225.0)
        self.assertAlmostEqual(sk_min, -75.0)
        self.assertAlmostEqual(sk_max, 225.0)


class DrawMastersToMultiPenTest(unittest.TestCase):
    def _draw(
        self,
        ops_250: RecordingOps,
        master_pts_lists: list[list[Point2D]],
        closing_drift_tol: float = 1.5,
    ) -> list[list[Point2D]]:
        tt_pens = [
            TTGlyphPen(None, outputImpliedClosingLine=False) for _ in master_pts_lists
        ]
        multi_pen = Cu2QuMultiPen(tt_pens, max_err=1.0, reverse_direction=True)
        draw_masters_to_multi_pen(
            ops_250, master_pts_lists, multi_pen, closing_drift_tol
        )
        return [list(pen.glyph().coordinates) for pen in tt_pens]

    def test_snaps_small_closing_drift_to_start_point(self) -> None:
        ops: RecordingOps = [
            ("moveTo", ((100.0, 100.0),)),
            ("lineTo", ((100.0, 700.0),)),
            ("lineTo", ((600.0, 700.0),)),
            ("lineTo", ((100.5, 100.25),)),
            ("closePath", ()),
        ]
        base_pts: list[Point2D] = [
            (100.0, 100.0),
            (100.0, 700.0),
            (600.0, 700.0),
            (100.5, 100.25),
        ]
        master_pts = [list(base_pts) for _ in range(6)]
        self._draw(ops, master_pts, closing_drift_tol=1.5)
        for pts in master_pts:
            self.assertEqual(pts[-1], (100.0, 100.0))

    def test_emits_explicit_close_line_when_drift_exceeds_tol_in_one_master(
        self,
    ) -> None:
        ops: RecordingOps = [
            ("moveTo", ((100.0, 100.0),)),
            ("lineTo", ((100.0, 700.0),)),
            ("lineTo", ((600.0, 700.0),)),
            ("lineTo", ((100.0, 100.0),)),
            ("closePath", ()),
        ]
        closed_pts: list[Point2D] = [
            (100.0, 100.0),
            (100.0, 700.0),
            (600.0, 700.0),
            (100.0, 100.0),
        ]
        open_pts: list[Point2D] = [
            (100.0, 100.0),
            (100.0, 700.0),
            (600.0, 700.0),
            (110.0, 100.0),
        ]
        # Master 0 (250) is closed; Master 2 (900) has a 10 UPM gap (> closing_drift_tol)
        master_pts = [
            list(closed_pts),
            list(closed_pts),
            list(open_pts),
            list(closed_pts),
            list(closed_pts),
            list(open_pts),
        ]
        coords_per_master = self._draw(ops, master_pts, closing_drift_tol=1.5)
        # All 6 masters remain point-compatible because need_explicit_close_line emits a closing lineTo
        lengths = {len(c) for c in coords_per_master}
        self.assertEqual(lengths, {4})


class TransformCondensedGlyphTest(unittest.TestCase):
    def setUp(self) -> None:
        self.style = STYLES["sans"]
        self.params = self.style.condensation
        self.weights = list(VF_MASTER_WEIGHTS)
        self.avar_t = {250.0: 0.0, 400.0: 0.21, 900.0: 1.0}
        self.ys_scan = np.linspace(
            self.params.scan_y_min,
            self.params.scan_y_max,
            self.params.scan_y_count,
        )

    def _rect_ops_and_pts(
        self,
        xmin_250: float,
        xmax_250: float,
        xmin_900: float,
        xmax_900: float,
    ) -> tuple[RecordingOps, dict[float, np.ndarray], list[int]]:
        ops: RecordingOps = [
            ("moveTo", ((xmin_250, 100.0),)),
            ("lineTo", ((xmin_250, 700.0),)),
            ("lineTo", ((xmax_250, 700.0),)),
            ("lineTo", ((xmax_250, 100.0),)),
            ("closePath", ()),
        ]
        p250 = np.array(
            [
                [xmin_250, 100.0],
                [xmin_250, 700.0],
                [xmax_250, 700.0],
                [xmax_250, 100.0],
            ],
            dtype=np.float64,
        )
        p900 = np.array(
            [
                [xmin_900, 100.0],
                [xmin_900, 700.0],
                [xmax_900, 700.0],
                [xmax_900, 100.0],
            ],
            dtype=np.float64,
        )
        pts_by_w = {w: p250 + self.avar_t[w] * (p900 - p250) for w in self.weights}
        return ops, pts_by_w, [0, 1, 2, 3]

    def test_horizontal_scale_clamped_at_0_50_lower_bound(self) -> None:
        # Wide skeleton with thick stroke expansion so target_span = 700 - 12 = 688
        # would require s_w < 0.50 without the 0.50 clamp.
        ops, pts_by_w, oncurve = self._rect_ops_and_pts(10.0, 990.0, -200.0, 1200.0)
        adv_by_w = {w: 1000 for w in self.weights}
        cls = classify_glyph("漢", 1000, 1000, 1000, 10.0, 10.0, self.params)
        self.assertFalse(cls.is_cell_or_edge_locked)

        _, pts_70_lists, adv_70_by_w = transform_condensed_glyph(
            ops_250=ops,
            pts_by_w=pts_by_w,
            adv_by_w=adv_by_w,
            avar_t=self.avar_t,
            weights=self.weights,
            oncurve_indices=oncurve,
            curve_quads=None,
            cls=cls,
            style=self.style,
            ys_scan=self.ys_scan,
        )
        self.assertEqual(adv_70_by_w[900.0], 700)
        pts_900_70 = np.array(pts_70_lists[self.weights.index(900.0)])
        span_900_70 = float(np.max(pts_900_70[:, 0]) - np.min(pts_900_70[:, 0]))

        skel_900 = pts_by_w[250.0][:, 0] - self.style.gamma_skel * (
            pts_by_w[900.0][:, 0] - pts_by_w[250.0][:, 0]
        )
        r_900 = pts_by_w[900.0][:, 0] - skel_900
        alpha_900 = self.params.cjk_alpha_base - self.params.cjk_alpha_weight_base
        dx_skel_max = float(np.max(skel_900 - 500.0))
        dx_r_max = float(np.max(alpha_900 * r_900))
        expected_span_at_clamp = round(
            350.0 + 0.50 * dx_skel_max + dx_r_max, 2
        ) - round(350.0 - 0.50 * dx_skel_max - dx_r_max, 2)
        self.assertAlmostEqual(span_900_70, expected_span_at_clamp, places=2)
        # Centered when both sidebearings fall below min_single (6.0 UPM)
        self.assertAlmostEqual(
            0.5 * (float(np.min(pts_900_70[:, 0])) + float(np.max(pts_900_70[:, 0]))),
            350.0,
            places=2,
        )

    def test_condensation_stops_at_three_iterations_when_target_span_not_reached(
        self,
    ) -> None:
        # Verify that when cur_span > target_span across all 3 Newton steps (without hitting the 0.50 clamp),
        # the loop runs 3 iterations + 1 final evaluation = 4 calls per weight and uses the 3rd-step s_w.
        ops, pts_by_w, oncurve = self._rect_ops_and_pts(20.0, 980.0, 10.0, 990.0)
        adv_by_w = {w: 1000 for w in [400.0]}
        cls = classify_glyph("漢", 1000, 1000, 1000, 20.0, 20.0, self.params)

        call_s_w: list[float] = []

        def _slow_converging_bounds(
            dx_skel: np.ndarray,
            dx_r: np.ndarray,
            x_center_new: float,
            s_w: float,
            oncurve_indices: list[int],
            curve_quads,
        ) -> tuple[float, float, float, float]:
            call_s_w.append(s_w)
            # Return cur_span = 700.0 (> target_span=688.0) and sk_max - sk_min = 600.0
            # so each iteration decreases s_w by (700 - 688) / 600 = 0.02 without reaching 0.50.
            return (0.0, 700.0, -300.0, 300.0)

        with patch(
            "scripts.build.vf_synthesis.cubic_x_bounds_and_skel",
            side_effect=_slow_converging_bounds,
        ):
            transform_condensed_glyph(
                ops_250=ops,
                pts_by_w=pts_by_w,
                adv_by_w=adv_by_w,
                avar_t=self.avar_t,
                weights=[400.0],
                oncurve_indices=oncurve,
                curve_quads=None,
                cls=cls,
                style=self.style,
                ys_scan=self.ys_scan,
            )

        self.assertEqual(len(call_s_w), 4)
        s0 = self.params.skel_scale_fullwidth
        self.assertAlmostEqual(call_s_w[0], s0)
        self.assertAlmostEqual(call_s_w[1], s0 - 0.02)
        self.assertAlmostEqual(call_s_w[2], s0 - 0.04)
        self.assertAlmostEqual(call_s_w[3], s0 - 0.06)

    def test_kana_proportional_yakumono_zero_adv_and_edge_touch_branches(
        self,
    ) -> None:
        ops, pts_by_w, oncurve = self._rect_ops_and_pts(80.0, 920.0, 60.0, 940.0)
        adv_1000 = {w: 1000 for w in self.weights}

        # Fullwidth kana branch
        cls_kana = classify_glyph("あ", 1000, 1000, 1000, 80.0, 80.0, self.params)
        _, pts_70_kana, adv_70_kana = transform_condensed_glyph(
            ops,
            pts_by_w,
            adv_1000,
            self.avar_t,
            self.weights,
            oncurve,
            None,
            cls_kana,
            self.style,
            self.ys_scan,
        )
        self.assertLessEqual(adv_70_kana[400.0], 700)
        self.assertGreaterEqual(
            float(np.min(np.array(pts_70_kana[1])[:, 0])),
            self.params.kana_min_sb,
        )

        # Tabular digit vs general proportional glyph
        adv_600 = {w: 600 for w in self.weights}
        ops_p, pts_p, oncurve_p = self._rect_ops_and_pts(50.0, 550.0, 40.0, 560.0)
        cls_digit = classify_glyph("0", 600, 600, 600, 50.0, 50.0, self.params)
        _, _, adv_70_digit = transform_condensed_glyph(
            ops_p,
            pts_p,
            adv_600,
            self.avar_t,
            self.weights,
            oncurve_p,
            None,
            cls_digit,
            self.style,
            self.ys_scan,
        )
        self.assertEqual(
            adv_70_digit[400.0],
            round(600 * self.params.tabular_digit_adv_ratio),
        )

        cls_latin = classify_glyph("A", 600, 600, 600, 50.0, 50.0, self.params)
        _, _, adv_70_latin = transform_condensed_glyph(
            ops_p,
            pts_p,
            adv_600,
            self.avar_t,
            self.weights,
            oncurve_p,
            None,
            cls_latin,
            self.style,
            self.ys_scan,
        )
        self.assertLess(adv_70_latin[400.0], 600)

        # Yakumono (opening, closing, centered)
        for ch, lsb, rsb in (
            ("「", 450.0, 100.0),
            ("」", 100.0, 450.0),
            ("・", 400.0, 400.0),
        ):
            cls_y = classify_glyph(ch, 1000, 1000, 1000, lsb, rsb, self.params)
            _, _, adv_70_y = transform_condensed_glyph(
                ops,
                pts_by_w,
                adv_1000,
                self.avar_t,
                self.weights,
                oncurve,
                None,
                cls_y,
                self.style,
                self.ys_scan,
            )
            self.assertLess(adv_70_y[400.0], 1000)

        # Zero-advance combining mark (xmax <= 0 vs xmax > 0)
        adv_0 = {w: 0 for w in self.weights}
        ops_neg, pts_neg, oncurve_neg = self._rect_ops_and_pts(
            -300.0, -100.0, -320.0, -80.0
        )
        cls_zero = classify_glyph("\u0300", 0, 0, 0, -300.0, 100.0, self.params)
        _, _, adv_70_zero = transform_condensed_glyph(
            ops_neg,
            pts_neg,
            adv_0,
            self.avar_t,
            self.weights,
            oncurve_neg,
            None,
            cls_zero,
            self.style,
            self.ys_scan,
        )
        self.assertEqual(adv_70_zero[400.0], 0)

        # Cell-edge touching fullwidth glyph preserves left & right cell contact at wdth=70
        ops_edge, pts_edge, oncurve_edge = self._rect_ops_and_pts(
            0.0, 1000.0, 0.0, 1000.0
        )
        cls_edge = classify_glyph("─", 1000, 1000, 1000, 0.0, 0.0, self.params)
        _, pts_70_edge, adv_70_edge = transform_condensed_glyph(
            ops_edge,
            pts_edge,
            adv_1000,
            self.avar_t,
            self.weights,
            oncurve_edge,
            None,
            cls_edge,
            self.style,
            self.ys_scan,
        )
        self.assertEqual(adv_70_edge[400.0], 700)
        edge_x = np.array(pts_70_edge[1])[:, 0]
        self.assertAlmostEqual(float(np.min(edge_x)), 0.0)
        self.assertAlmostEqual(float(np.max(edge_x)), 700.0)

    def _bulging_cubic_ops_and_pts(
        self,
        x_on_l: float,
        x_ctrl_l: float,
        x_on_r: float,
        x_ctrl_r: float,
    ) -> tuple[RecordingOps, dict[float, np.ndarray], list[int]]:
        # Symmetric cubic bulges: at t=0.5, x(0.5) = 0.25 * x_on + 0.75 * x_ctrl.
        ops: RecordingOps = [
            ("moveTo", ((x_on_l, 100.0),)),
            ("curveTo", ((x_ctrl_l, 300.0), (x_ctrl_l, 500.0), (x_on_l, 700.0))),
            ("lineTo", ((x_on_r, 700.0),)),
            ("curveTo", ((x_ctrl_r, 500.0), (x_ctrl_r, 300.0), (x_on_r, 100.0))),
            ("closePath", ()),
        ]
        pts = flatten_ops_points(ops)
        pts_by_w = {w: np.copy(pts) for w in self.weights}
        oncurve = [0, 3, 4, 7]
        return ops, pts_by_w, oncurve

    def test_non_cjk_and_edge_touch_branches_use_cubic_bezier_extrema(self) -> None:
        # Per .agents/docs/glyph-synthesis-and-metrics.md and scripts/config.py (CondensationParams),
        # horizontal bounding boxes and sidebearings must use analytical cubic Bezier extrema.

        # 1. Zero-advance mark: on-curve x=-50 <= 0, but right cubic apex at t=0.5 is
        # 0.25*(-50) + 0.75*30 = +10.0 > 0, selecting combining_mark_pos_scale (0.80) over target_wdth_ratio (0.70).
        ops_z, pts_z, on_z = self._bulging_cubic_ops_and_pts(-50.0, -50.0, -50.0, 30.0)
        quads_z = extract_curve_quads(ops_z)
        cls_z = classify_glyph("\u0300", 0, 0, 0, -50.0, -10.0, self.params)
        _, pts_70_z, _ = transform_condensed_glyph(
            ops_z,
            pts_z,
            {w: 0 for w in self.weights},
            self.avar_t,
            self.weights,
            on_z,
            quads_z,
            cls_z,
            self.style,
            self.ys_scan,
        )
        self.assertAlmostEqual(
            pts_70_z[1][0][0], round(-50.0 * self.params.combining_mark_pos_scale, 2)
        )

        # 2. Proportional glyph ('O', adv=600): cubic xmin=125.0 (0.25*200+0.75*100),
        # cubic xmax=475.0 (0.25*400+0.75*500), width=350.0.
        # c_width = 0.73 * 350 = 255.5 (round=256); new_lsb = new_rsb = round(0.76 * 125) = 95 -> new_adv = 446.
        ops_p, pts_p, on_p = self._bulging_cubic_ops_and_pts(200.0, 100.0, 400.0, 500.0)
        quads_p = extract_curve_quads(ops_p)
        cls_p = classify_glyph("O", 600, 600, 600, 125.0, 125.0, self.params)
        _, pts_70_p, adv_70_p = transform_condensed_glyph(
            ops_p,
            pts_p,
            {w: 600 for w in self.weights},
            self.avar_t,
            self.weights,
            on_p,
            quads_p,
            cls_p,
            self.style,
            self.ys_scan,
        )
        self.assertEqual(adv_70_p[400.0], 446)
        x70_p = np.array(pts_70_p[1])[:, 0]
        c_xmin_p, c_xmax_p, _, _ = cubic_x_bounds_and_skel(
            x70_p, np.zeros_like(x70_p), 0.0, 1.0, on_p, quads_p
        )
        self.assertAlmostEqual(c_xmin_p, 95.0, places=2)
        self.assertAlmostEqual(c_xmax_p, 350.5, places=2)

        # 3. Opening yakumono ('（', adv=1000): cubic xmin=625.0 (0.25*700+0.75*600),
        # cubic xmax=930.0 (0.25*900+0.75*940), width=305.0.
        # c_width = 0.85 * 305 = 259.25 (round=259), new_lsb = round(0.28*625) = 175,
        # new_rsb = round(0.75*70) = 52 -> new_adv = 175 + 259 + 52 = 486.
        ops_y, pts_y, on_y = self._bulging_cubic_ops_and_pts(700.0, 600.0, 900.0, 940.0)
        quads_y = extract_curve_quads(ops_y)
        cls_y = classify_glyph("（", 1000, 1000, 1000, 625.0, 70.0, self.params)
        _, pts_70_y, adv_70_y = transform_condensed_glyph(
            ops_y,
            pts_y,
            {w: 1000 for w in self.weights},
            self.avar_t,
            self.weights,
            on_y,
            quads_y,
            cls_y,
            self.style,
            self.ys_scan,
        )
        self.assertEqual(adv_70_y[400.0], 486)
        x70_y = np.array(pts_70_y[1])[:, 0]
        c_xmin_y, _, _, _ = cubic_x_bounds_and_skel(
            x70_y, np.zeros_like(x70_y), 0.0, 1.0, on_y, quads_y
        )
        self.assertAlmostEqual(c_xmin_y, 175.0, places=1)

        # 4. Cell-edge touching glyph (adv=1000): cubic xmin = 0.25*60 + 0.75*(-20) = 0.0,
        # cubic xmax = 0.25*940 + 0.75*1020 = 1000.0 -> condensed cubic bounds land on [0.0, 700.0].
        ops_e, pts_e, on_e = self._bulging_cubic_ops_and_pts(60.0, -20.0, 940.0, 1020.0)
        quads_e = extract_curve_quads(ops_e)
        cls_e = classify_glyph("漢", 1000, 1000, 1000, 0.0, 0.0, self.params)
        self.assertTrue(cls_e.touches_left and cls_e.touches_right)
        _, pts_70_e, adv_70_e = transform_condensed_glyph(
            ops_e,
            pts_e,
            {w: 1000 for w in self.weights},
            self.avar_t,
            self.weights,
            on_e,
            quads_e,
            cls_e,
            self.style,
            self.ys_scan,
        )
        self.assertEqual(adv_70_e[400.0], 700)
        x70_e = np.array(pts_70_e[1])[:, 0]
        c_xmin_e, c_xmax_e, _, _ = cubic_x_bounds_and_skel(
            x70_e, np.zeros_like(x70_e), 0.0, 1.0, on_e, quads_e
        )
        self.assertAlmostEqual(c_xmin_e, 0.0, places=1)
        self.assertAlmostEqual(c_xmax_e, 700.0, places=1)

    def test_round_yakumono_scales_isotropically_while_other_yakumono_keep_height(
        self,
    ) -> None:
        adv_1000 = {w: 1000 for w in self.weights}
        # _rect_ops_and_pts spans y in [100, 700] (height 600.0); x in [400, 600] (width 200.0)
        ops, pts_by_w, oncurve = self._rect_ops_and_pts(400.0, 600.0, 400.0, 600.0)
        expected_w = 200.0 * self.params.round_yakumono_scale
        expected_h = 600.0 * self.params.round_yakumono_scale

        for ch, lsb, rsb in (
            ("。", 42.0, 653.0),
            ("・", 400.0, 400.0),
            ("‧", 400.0, 400.0),
            ("．", 100.0, 700.0),
        ):
            cls_r = classify_glyph(ch, 1000, 1000, 1000, lsb, rsb, self.params)
            self.assertIsNotNone(cls_r.yakumono_kind)
            _, pts_70_r, _ = transform_condensed_glyph(
                ops,
                pts_by_w,
                adv_1000,
                self.avar_t,
                self.weights,
                oncurve,
                None,
                cls_r,
                self.style,
                self.ys_scan,
            )
            for m_idx in range(len(self.weights)):
                arr = np.array(pts_70_r[m_idx], dtype=np.float64)
                w_span = float(arr[:, 0].max() - arr[:, 0].min())
                h_span = float(arr[:, 1].max() - arr[:, 1].min())
                self.assertAlmostEqual(w_span, expected_w, places=2)
                self.assertAlmostEqual(h_span, expected_h, places=2)

        # Non-round yakumono ('、') keeps its original 600.0 vertical height
        cls_non_round = classify_glyph("、", 1000, 1000, 1000, 42.0, 653.0, self.params)
        _, pts_70_nr, _ = transform_condensed_glyph(
            ops,
            pts_by_w,
            adv_1000,
            self.avar_t,
            self.weights,
            oncurve,
            None,
            cls_non_round,
            self.style,
            self.ys_scan,
        )
        arr_nr = np.array(pts_70_nr[1], dtype=np.float64)
        self.assertAlmostEqual(
            float(arr_nr[:, 1].max() - arr_nr[:, 1].min()), 600.0, places=2
        )
        self.assertAlmostEqual(
            float(arr_nr[:, 0].max() - arr_nr[:, 0].min()),
            200.0 * self.params.skel_scale_yakumono,
            places=2,
        )


if __name__ == "__main__":
    unittest.main()
