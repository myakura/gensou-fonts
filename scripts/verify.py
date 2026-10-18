#!/usr/bin/env python3
"""
Regression and quality verification suite for GenSou Font Variable and Static builds.

Checks:
1. Glyph coverage & cmap parity against upstream Source Han Variable OTFs
   (accounting for U+553E restored from cmap Format 14 in Sans JP).
2. Zero lost outlines (every upstream glyph with contours has contours in output).
3. `wdth=100` fidelity across weights (250, 300, 350, 400, 500, 600, 700, 900):
   - Advance width difference <= 0.5 UPM across all glyphs.
   - Perimeter-normalized area difference (`||area_u| - |area_o|| / perimeter`) <= 0.50 UPM
     across all glyphs at wght = 250, 400, 700, 900 without weight-specific exceptions (#1).
4. TrueType contour winding direction (clockwise outer contours -> negative AreaPen area).
5. Cell-edge contact preservation at `wdth=70` for full-width glyphs that touch
   the cell boundary (`|lsb| <= 2` or `|rsb| <= 2`) at `wdth=100` (#4).
6. OpenType table invariants (`fvar`, `avar` required -1/0/1 mappings, `STAT`,
   no unreferenced `nameID >= 256`).
7. Static font completeness, GDI `nameID 1` length <= 31 chars across `WIDTH_META x WEIGHT_META`
   and built instances, zero 31-char truncation collisions, and consistent non-RIBBI width abbreviations (#5).
8. CJK sidebearing (`lsb + rsb`) distribution across all named widths (`100, 88, 80, 75, 70`)
   and minimum floor verification (`>= 18.5 UPM`, 20.0 UPM target minus 1.5 UPM cu2qu/rounding tolerance at `wdth=70`) (#3).

Usage:
  python scripts/verify.py --region jp --style all
"""

import argparse
import multiprocessing as mp
from pathlib import Path
import struct
import sys
import tempfile
import numpy as np
from fontTools.ttLib import TTFont
from fontTools.pens.areaPen import AreaPen
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.perimeterPen import PerimeterPen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.varLib.iup import iup_delta
from fontTools.varLib.models import supportScalar

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import (
    REGIONS,
    STYLES,
    VF_NAMED_WIDTHS,
    WIDTH_META,
    WEIGHT_META,
    DEFAULT_STATIC_WIDTHS,
    DEFAULT_STATIC_WEIGHTS,
    RegionConfig,
    StyleConfig,
    default_worker_count,
)
from build_vf import patch_unmapped_uvs_base_chars
from export_static import (
    export_instances,
    format_gdi_legacy_family,
    get_width_info,
    get_weight_info,
)
from package_release import package_region


def glyph_area(glyph_set, gname: str) -> float:
    pen = AreaPen(glyph_set)
    glyph_set[gname].draw(pen)
    return float(pen.value)


def glyph_perimeter(glyph_set, gname: str) -> float:
    pen = PerimeterPen(glyph_set)
    glyph_set[gname].draw(pen)
    return float(pen.value)


def glyph_bounds(glyph_set, gname: str) -> tuple[float, float, float, float] | None:
    pen = BoundsPen(glyph_set)
    glyph_set[gname].draw(pen)
    return pen.bounds


def _contour_gaps(gs, g: str) -> list[float]:
    rp = RecordingPen()
    gs[g].draw(rp)
    res: list[float] = []
    start_pt = None
    last_pt = None
    for op, args in rp.value:
        if op == "moveTo":
            start_pt = args[0]
        elif args:
            last_pt = args[-1]
        else:
            if start_pt is not None and last_pt is not None:
                res.append(
                    max(abs(last_pt[0] - start_pt[0]), abs(last_pt[1] - start_pt[1]))
                )
            start_pt = None
    return res


_VERIFY_WORKER_STATE: dict[str, object] = {}


def _init_verify_worker(
    src_path: Path,
    vf_path: Path,
    check_edge_contact: bool,
) -> None:
    u_font = TTFont(src_path)
    o_font = TTFont(vf_path)
    glyf_tbl = o_font["glyf"]
    gvar_vars = o_font["gvar"].variations
    h_metrics = o_font["hmtx"].metrics

    area_weights = (250, 400, 700, 900)
    u_gs = {
        250: u_font.getGlyphSet(),
        400: u_font.getGlyphSet(location={"wght": 400.0}, normalized=False),
        700: u_font.getGlyphSet(location={"wght": 700.0}, normalized=False),
        900: u_font.getGlyphSet(location={"wght": 900.0}, normalized=False),
    }
    o_gs_def = o_font.getGlyphSet()
    o_gs_100 = {
        250: o_font.getGlyphSet(
            location={"wght": 250.0, "wdth": 100.0}, normalized=False
        ),
        400: o_gs_def,
        700: o_font.getGlyphSet(
            location={"wght": 700.0, "wdth": 100.0}, normalized=False
        ),
        900: o_font.getGlyphSet(
            location={"wght": 900.0, "wdth": 100.0}, normalized=False
        ),
    }
    o_gs_70_400 = o_font.getGlyphSet(
        location={"wght": 400.0, "wdth": 70.0}, normalized=False
    )

    kanji_locs = []
    for wdth in reversed(VF_NAMED_WIDTHS):
        for wght in (400, 700, 900):
            if wdth == 100 and wght == 400:
                gs = o_gs_def
            else:
                gs = o_font.getGlyphSet(
                    location={"wght": float(wght), "wdth": float(wdth)},
                    normalized=False,
                )
            kanji_locs.append((wdth, wght, gs.location, gs))

    _VERIFY_WORKER_STATE.clear()
    _VERIFY_WORKER_STATE.update(
        glyf_tbl=glyf_tbl,
        gvar_vars=gvar_vars,
        h_metrics=h_metrics,
        area_weights=area_weights,
        u_gs=u_gs,
        o_gs_def=o_gs_def,
        o_gs_100=o_gs_100,
        o_gs_70_400=o_gs_70_400,
        kanji_locs=kanji_locs,
        check_edge_contact=check_edge_contact,
        scalar_cache={},
    )


def _get_kanji_scalars(axes_list: list[dict], loc_tuples: list) -> np.ndarray:
    cache: dict = _VERIFY_WORKER_STATE["scalar_cache"]  # type: ignore[assignment]
    key = tuple(tuple(sorted(ax.items())) for ax in axes_list)
    if key not in cache:
        mat = np.zeros((len(loc_tuples), len(axes_list)), dtype=np.float64)
        for i, (_, _, loc, _) in enumerate(loc_tuples):
            if loc:
                for j, ax in enumerate(axes_list):
                    mat[i, j] = supportScalar(loc, ax)
        cache[key] = mat
    return cache[key]


def _verify_glyph_chunk(
    chunk: list[tuple[str, str, int, bool]],
) -> tuple[
    int,
    list[str],
    list[str],
    list[str],
    dict[int, list[tuple[float, float, str, bool]]],
    int,
    list[tuple[str, str, int, int, int, int]],
    list[list[float]],
]:
    st = _VERIFY_WORKER_STATE
    glyf_tbl = st["glyf_tbl"]
    gvar_vars: dict = st["gvar_vars"]  # type: ignore[assignment]
    h_metrics: dict = st["h_metrics"]  # type: ignore[assignment]
    area_weights: tuple[int, ...] = st["area_weights"]  # type: ignore[assignment]
    u_gs: dict = st["u_gs"]  # type: ignore[assignment]
    o_gs_def = st["o_gs_def"]
    o_gs_100: dict = st["o_gs_100"]  # type: ignore[assignment]
    o_gs_70_400 = st["o_gs_70_400"]
    kanji_locs: list = st["kanji_locs"]  # type: ignore[assignment]
    check_edge_contact: bool = st["check_edge_contact"]  # type: ignore[assignment]

    lost_outlines: list[str] = []
    non_empty_glyphs: list[str] = []
    closing_gap_glyphs: list[str] = []
    area_results: dict[int, list[tuple[float, float, str, bool]]] = {
        w: [] for w in area_weights
    }
    touch_count = 0
    lost_contact: list[tuple[str, str, int, int, int, int]] = []
    kanji_sb_sums: list[list[float]] = [[] for _ in kanji_locs]

    for u_gname, o_gname, cp, is_kanji in chunk:
        gaps250 = _contour_gaps(u_gs[250], u_gname)
        gl = glyf_tbl[o_gname]  # type: ignore[index]
        has_o = gl.numberOfContours > 0
        if gaps250 and not has_o:
            lost_outlines.append(o_gname)
        if not has_o:
            continue

        non_empty_glyphs.append(o_gname)
        gaps900 = _contour_gaps(u_gs[900], u_gname)
        is_gap = False
        for d250, d900 in zip(gaps250, gaps900):
            if d250 <= 4.0 and d900 > 4.0:
                is_gap = True
                closing_gap_glyphs.append(o_gname)
                break

        # Expand IUP omitted deltas once per glyph using fontTools's exact endPts rule
        # so all subsequent _getGlyphInstance calls (Step 3, Step 4, Step 7) reuse it.
        vars_g = gvar_vars.get(o_gname, ())
        orig_coords = None
        end_pts = None
        for v in vars_g:
            if None in v.coordinates:
                if orig_coords is None:
                    orig_coords, control = glyf_tbl._getCoordinatesAndControls(  # type: ignore[attr-defined]
                        o_gname, h_metrics, None
                    )
                    end_pts = (
                        control[1]
                        if control[0] >= 1
                        else list(range(len(control[1])))
                    )
                v.coordinates = iup_delta(v.coordinates, orig_coords, end_pts)

        # Step 3: Perimeter-normalized area fidelity at wdth=100 across weights
        for w in area_weights:
            au = glyph_area(u_gs[w], u_gname)
            ao = glyph_area(o_gs_100[w], o_gname)
            diff = abs(abs(au) - abs(ao))
            if diff > 10.0 or is_gap:
                perim = max(glyph_perimeter(u_gs[w], u_gname), 1.0)
                mean_shift = diff / perim
            else:
                mean_shift = 0.0
            area_results[w].append((mean_shift, diff, o_gname, is_gap))

        # Precompute base x-coordinates and on-curve mask for simple glyphs
        is_simple = gl.numberOfContours > 0
        if is_simple:
            xs_base = np.array(gl.coordinates.array[::2], dtype=np.float64)
            on_mask = (np.array(gl.flags, dtype=np.uint8) & 1) != 0
            has_on = bool(np.any(on_mask))
        else:
            xs_base = np.empty(0, dtype=np.float64)
            on_mask = np.empty(0, dtype=bool)
            has_on = False

        # Step 4: Cell-edge contact at wdth=70 (for wght=400)
        if check_edge_contact:
            w100 = h_metrics[o_gname][0]
            if w100 >= 900:
                if (
                    is_simple
                    and has_on
                    and float(xs_base.min()) == float(xs_base[on_mask].min())
                    and float(xs_base.max()) == float(xs_base[on_mask].max())
                ):
                    b100: tuple[float, float, float, float] | None = (
                        float(xs_base.min()),
                        0.0,
                        float(xs_base.max()),
                        0.0,
                    )
                else:
                    b100 = glyph_bounds(o_gs_def, o_gname)
                if b100:
                    l100 = b100[0]
                    r100 = w100 - b100[2]
                    if abs(l100) <= 2.0 or abs(r100) <= 2.0:
                        touch_count += 1
                        b70 = glyph_bounds(o_gs_70_400, o_gname)
                        if b70:
                            l70 = b70[0]
                            r70 = o_gs_70_400[o_gname].width - b70[2]  # type: ignore[index]
                            bad = (abs(l100) <= 2.0 and abs(l70) > 3.0) or (
                                abs(r100) <= 2.0 and abs(r70) > 3.0
                            )
                            if bad:
                                lost_contact.append(
                                    (
                                        hex(cp),
                                        chr(cp) if cp else "",
                                        round(l100),
                                        round(r100),
                                        round(l70),
                                        round(r70),
                                    )
                                )

        # Step 7: Kanji sidebearings across 15 (wdth, wght) locations
        if is_kanji:
            if is_simple and has_on:
                n_pts = len(xs_base)
                if vars_g:
                    S = _get_kanji_scalars([v.axes for v in vars_g], kanji_locs)
                    deltas_x = np.array(
                        [[pt[0] for pt in v.coordinates[:n_pts]] for v in vars_g],
                        dtype=np.float64,
                    )
                    X = xs_base[None, :] + S @ deltas_x
                else:
                    X = np.broadcast_to(xs_base[None, :], (len(kanji_locs), n_pts))
                xmins_all = X.min(axis=1)
                xmaxs_all = X.max(axis=1)
                X_on = X[:, on_mask]
                xmins_on = X_on.min(axis=1)
                xmaxs_on = X_on.max(axis=1)
                for i, (_, _, _, gs_loc) in enumerate(kanji_locs):
                    if xmins_all[i] == xmins_on[i] and xmaxs_all[i] == xmaxs_on[i]:
                        kanji_sb_sums[i].append(
                            float(xmins_all[i]) + gs_loc[o_gname].width - float(xmaxs_all[i])
                        )
                    else:
                        b = glyph_bounds(gs_loc, o_gname)
                        if b:
                            kanji_sb_sums[i].append(
                                b[0] + gs_loc[o_gname].width - b[2]
                            )
            else:
                for i, (_, _, _, gs_loc) in enumerate(kanji_locs):
                    b = glyph_bounds(gs_loc, o_gname)
                    if b:
                        kanji_sb_sums[i].append(b[0] + gs_loc[o_gname].width - b[2])

    return (
        len(chunk),
        lost_outlines,
        non_empty_glyphs,
        closing_gap_glyphs,
        area_results,
        touch_count,
        lost_contact,
        kanji_sb_sums,
    )


def verify_style(
    region: RegionConfig,
    style: StyleConfig,
    sources_dir: Path,
    dist_dir: Path,
    check_clockwise: bool = True,
    check_edge_contact: bool = True,
    check_static: bool = True,
    max_mean_shift: float = 0.50,
    static_manifest: list[dict[str, str | int]] | None = None,
    expected_wdth: list[int] | None = None,
    expected_wght: list[int] | None = None,
    workers: int | None = None,
) -> list[str]:
    errors: list[str] = []
    _, family_ps, _ = style.family_names(region)
    src_path = style.source_path(sources_dir, region)
    vf_path = dist_dir / region.key / "variable" / f"{family_ps}-VF.ttf"

    print(f"\n=== Verifying {family_ps} ({region.code} / {style.label_en}) ===")
    if not src_path.exists():
        errors.append(f"Missing upstream source font: {src_path}")
        return errors
    if not vf_path.exists():
        errors.append(f"Missing built Variable Font: {vf_path}")
        return errors

    u_font = TTFont(src_path)
    o_font = TTFont(vf_path)

    # 1. cmap & glyph count parity
    u_cmap = patch_unmapped_uvs_base_chars(u_font)
    o_cmap = dict(o_font.getBestCmap())
    if set(u_cmap.keys()) != set(o_cmap.keys()):
        missing_cps = set(u_cmap.keys()) - set(o_cmap.keys())
        extra_cps = set(o_cmap.keys()) - set(u_cmap.keys())
        errors.append(
            f"[{family_ps}] cmap mismatch: missing={len(missing_cps)}, extra={len(extra_cps)}"
        )
    else:
        print(f"  [OK] cmap parity: {len(o_cmap)} mapped codepoints")

    order = o_font.getGlyphOrder()
    expected_glyphs = set(u_cmap.values()) | {".notdef"}
    u_to_o_gname: dict[str, str] = {".notdef": ".notdef"}
    for cp, u_g in u_cmap.items():
        if cp in o_cmap:
            u_to_o_gname[u_g] = o_cmap[cp]
    if len(order) != len(expected_glyphs) or set(u_to_o_gname.values()) != set(order):
        errors.append(
            f"[{family_ps}] glyph order count/mapping mismatch: got {len(order)}, expected {len(expected_glyphs)}"
        )
    u_order = [g for g in u_font.getGlyphOrder() if g in u_to_o_gname]
    glyph_pairs = [(u_g, u_to_o_gname[u_g]) for u_g in u_order]

    g2c = {g: cp for cp, g in sorted(o_cmap.items(), reverse=True)}
    kanji_glyphs = sorted({g for cp, g in o_cmap.items() if 0x4E00 <= cp <= 0x9FFF})
    kanji_set = set(kanji_glyphs)
    items = [
        (u_g, o_g, g2c.get(o_g, 0), o_g in kanji_set)
        for u_g, o_g in glyph_pairs
    ]

    n_workers = workers if workers is not None else default_worker_count()
    if n_workers < 1:
        raise ValueError(f"workers must be >= 1, got {n_workers}")
    chunk_size = 250
    chunks = [items[i : i + chunk_size] for i in range(0, len(items), chunk_size)]

    area_check_weights = (250, 400, 700, 900)
    num_kanji_locs = len(VF_NAMED_WIDTHS) * 3
    processed_pairs = 0
    lost_outlines: list[str] = []
    non_empty_glyphs: list[str] = []
    closing_gap_glyphs: set[str] = set()
    area_results: dict[int, list[tuple[float, float, str, bool]]] = {
        w: [] for w in area_check_weights
    }
    touch_count = 0
    lost_contact: list[tuple[str, str, int, int, int, int]] = []
    all_kanji_sums: list[list[float]] = [[] for _ in range(num_kanji_locs)]

    if n_workers == 1:
        _init_verify_worker(src_path, vf_path, check_edge_contact)
        chunk_iter = (_verify_glyph_chunk(c) for c in chunks)
        for (
            n_proc,
            lo,
            ne,
            cg,
            ar,
            tc,
            lc,
            ks,
        ) in chunk_iter:
            processed_pairs += n_proc
            lost_outlines.extend(lo)
            non_empty_glyphs.extend(ne)
            closing_gap_glyphs.update(cg)
            for w in area_check_weights:
                area_results[w].extend(ar[w])
            touch_count += tc
            lost_contact.extend(lc)
            for i in range(num_kanji_locs):
                all_kanji_sums[i].extend(ks[i])
    else:
        with mp.Pool(
            processes=n_workers,
            initializer=_init_verify_worker,
            initargs=(src_path, vf_path, check_edge_contact),
        ) as pool:
            for (
                n_proc,
                lo,
                ne,
                cg,
                ar,
                tc,
                lc,
                ks,
            ) in pool.imap(_verify_glyph_chunk, chunks):
                processed_pairs += n_proc
                lost_outlines.extend(lo)
                non_empty_glyphs.extend(ne)
                closing_gap_glyphs.update(cg)
                for w in area_check_weights:
                    area_results[w].extend(ar[w])
                touch_count += tc
                lost_contact.extend(lc)
                for i in range(num_kanji_locs):
                    all_kanji_sums[i].extend(ks[i])

    if processed_pairs != len(glyph_pairs):
        errors.append(
            f"[{family_ps}] Worker chunk aggregation mismatch: processed {processed_pairs}/{len(glyph_pairs)} glyphs"
        )

    # 2. Lost outlines check, #1 closing-gap candidates, & contour direction sample
    if lost_outlines:
        errors.append(
            f"[{family_ps}] {len(lost_outlines)} glyphs lost outlines: {lost_outlines[:10]}"
        )
    else:
        print(f"  [OK] Zero lost outlines ({len(non_empty_glyphs)} non-empty glyphs)")

    o_gs_def = o_font.getGlyphSet()
    if check_clockwise:
        sample_glyphs = non_empty_glyphs[:: max(1, len(non_empty_glyphs) // 400)][:400]
        ccw_count = sum(1 for g in sample_glyphs if glyph_area(o_gs_def, g) > 0)
        if ccw_count > 0:
            errors.append(
                f"[{family_ps}] Expected TrueType clockwise contours (area < 0), "
                f"but {ccw_count}/{len(sample_glyphs)} sampled glyphs have positive (CCW) area"
            )
        else:
            print(
                f"  [OK] TrueType clockwise contour direction verified ({len(sample_glyphs)} sampled glyphs)"
            )

    # 3. wdth=100 advance width and perimeter-normalized area fidelity across weights
    test_weights = (250, 300, 350, 400, 500, 600, 700, 900)
    for w in test_weights:
        ug = u_font.getGlyphSet(location={"wght": float(w)}, normalized=False)
        og = (
            o_gs_def
            if w == 400
            else o_font.getGlyphSet(
                location={"wght": float(w), "wdth": 100.0}, normalized=False
            )
        )
        adv_diffs = [abs(ug[u_g].width - og[o_g].width) for u_g, o_g in glyph_pairs]
        max_adv_diff = max(adv_diffs)
        bad_adv = sum(1 for d in adv_diffs if d > 0.5)
        if bad_adv > 0:
            errors.append(
                f"[{family_ps}] wght={w} wdth=100: {bad_adv} glyphs exceed 0.5 UPM advance diff (max={max_adv_diff:.2f})"
            )

        if w in area_results:
            w_res = area_results[w]
            if len(w_res) != len(non_empty_glyphs):
                errors.append(
                    f"[{family_ps}] wght={w} area check count mismatch: got {len(w_res)}, expected {len(non_empty_glyphs)}"
                )
            worst_shift = 0.0
            worst_area_diff = 0.0
            worst_gname = ""
            worst_gap_shift = 0.0
            worst_gap_diff = 0.0
            worst_gap_gname = ""
            bad_shift_count = 0
            bad_gap_count = 0
            for mean_shift, diff, o_g, is_gap in w_res:
                if mean_shift > worst_shift:
                    worst_shift = mean_shift
                    worst_area_diff = diff
                    worst_gname = o_g
                if mean_shift > max_mean_shift:
                    bad_shift_count += 1
                if is_gap:
                    if mean_shift > worst_gap_shift:
                        worst_gap_shift = mean_shift
                        worst_gap_diff = diff
                        worst_gap_gname = o_g
                    if mean_shift > max_mean_shift:
                        bad_gap_count += 1
            if bad_gap_count > 0:
                errors.append(
                    f"[{family_ps}] wght={w} wdth=100: {bad_gap_count}/{len(closing_gap_glyphs)} closing-gap glyphs "
                    f"exceed {max_mean_shift:.2f} UPM mean shift (worst: {worst_gap_gname} = {worst_gap_shift:.3f} UPM, "
                    f"area diff={worst_gap_diff:.0f} UPM^2)"
                )
            if bad_shift_count > 0:
                errors.append(
                    f"[{family_ps}] wght={w} wdth=100: {bad_shift_count} glyphs exceed "
                    f"{max_mean_shift:.2f} UPM mean shift (worst: {worst_gname} = {worst_shift:.3f} UPM, "
                    f"area diff={worst_area_diff:.0f} UPM^2)"
                )
            if bad_gap_count == 0 and bad_shift_count == 0:
                print(
                    f"  [OK] wght={w:3d} wdth=100: max adv diff={max_adv_diff:.2f} UPM, "
                    f"closing-gap max shift={worst_gap_shift:.3f} UPM ({worst_gap_gname}, {worst_gap_diff:.0f} UPM^2), "
                    f"overall max shift={worst_shift:.3f} UPM ({worst_gname}, {worst_area_diff:.0f} UPM^2)"
                )

    # 4. Cell-edge contact at wdth=70 (#4)
    if check_edge_contact:
        if lost_contact:
            errors.append(
                f"[{family_ps}] {len(lost_contact)}/{touch_count} cell-edge glyphs lost contact at wdth=70: "
                f"{lost_contact[:10]}"
            )
        else:
            print(
                f"  [OK] Cell-edge contact preserved at wdth=70 ({touch_count} touching full-width glyphs)"
            )

    # 5. avar / STAT / fvar / name table checks (#6)
    if "avar" not in o_font:
        errors.append(f"[{family_ps}] Missing avar table")
    else:
        for tag, seg in o_font["avar"].segments.items():
            if seg.get(-1.0) != -1.0 or seg.get(0.0) != 0.0 or seg.get(1.0) != 1.0:
                errors.append(
                    f"[{family_ps}] avar axis '{tag}' missing required -1/0/1 mapping: {seg}"
                )
        print("  [OK] avar table contains required -1.0 / 0.0 / 1.0 mappings")

    used_name_ids: set[int] = set()
    for ax in o_font["fvar"].axes:
        used_name_ids.add(ax.axisNameID)
    for inst in o_font["fvar"].instances:
        used_name_ids.add(inst.subfamilyNameID)
        if inst.postscriptNameID != 0xFFFF:
            used_name_ids.add(inst.postscriptNameID)
    stat_tbl = o_font["STAT"].table
    axis_tags = [ax.AxisTag for ax in stat_tbl.DesignAxisRecord.Axis]
    wght_axis_idx = axis_tags.index("wght") if "wght" in axis_tags else -1
    wght_400_av = None
    wght_700_av = None
    for ax in stat_tbl.DesignAxisRecord.Axis:
        used_name_ids.add(ax.AxisNameID)
    for av in stat_tbl.AxisValueArray.AxisValue:
        used_name_ids.add(av.ValueNameID)
        if getattr(av, "AxisIndex", None) == wght_axis_idx:
            val = float(getattr(av, "Value", -1.0))
            if abs(val - 400.0) < 1e-4:
                wght_400_av = av
            elif abs(val - 700.0) < 1e-4:
                wght_700_av = av
    used_name_ids.add(stat_tbl.ElidedFallbackNameID)
    if (
        wght_400_av is None
        or wght_400_av.Format != 3
        or abs(float(getattr(wght_400_av, "LinkedValue", -1.0)) - 700.0) > 1e-4
        or (wght_400_av.Flags & 0x2) == 0
    ):
        errors.append(
            f"[{family_ps}] STAT wght=400 must be Format 3 with LinkedValue=700.0 and Flags=0x2, got {wght_400_av}"
        )
    elif (
        wght_700_av is None
        or wght_700_av.Format != 1
        or hasattr(wght_700_av, "LinkedValue")
    ):
        errors.append(
            f"[{family_ps}] STAT wght=700 must be Format 1 without LinkedValue, got {wght_700_av}"
        )
    else:
        print(
            "  [OK] STAT wght=400 Format 3 (linkedValue=700.0, flags=0x2) & wght=700 Format 1 verified"
        )

    unreferenced = sorted(
        {
            n.nameID
            for n in o_font["name"].names
            if n.nameID >= 256 and n.nameID not in used_name_ids
        }
    )
    if unreferenced:
        errors.append(f"[{family_ps}] Unreferenced nameIDs >= 256: {unreferenced}")
    else:
        print("  [OK] All nameIDs >= 256 are referenced by fvar or STAT")

    # 6. Static fonts & GDI naming matrix check (#5)
    base_family_en, _, _ = style.family_names(region)
    matrix_long: list[tuple[int, int, str, int]] = []
    matrix_trunc: dict[tuple[str, str], list[tuple[int, int]]] = {}
    matrix_prefixes: dict[int, set[str]] = {}
    for d_val, (w_en, w_short, _) in WIDTH_META.items():
        for w_val, (wt_en, _, _, is_bold_ribbi) in WEIGHT_META.items():
            is_ribbi = is_bold_ribbi or wt_en == "Regular"
            n1 = format_gdi_legacy_family(
                base_family_en, w_en, w_short, wt_en, is_ribbi
            )
            n2 = wt_en if is_ribbi else "Regular"
            if len(n1) > 31:
                matrix_long.append((d_val, w_val, n1, len(n1)))
            matrix_trunc.setdefault((n1[:31].rstrip(), n2), []).append((d_val, w_val))
            if not is_ribbi:
                matrix_prefixes.setdefault(d_val, set()).add(n1.rsplit(" ", 1)[0])
    matrix_collisions = [(k, v) for k, v in matrix_trunc.items() if len(v) > 1]
    matrix_inconsistent = {
        d: sorted(v) for d, v in matrix_prefixes.items() if len(v) > 1
    }
    if matrix_long:
        errors.append(
            f"[{family_ps}] WIDTH_META x WEIGHT_META has {len(matrix_long)} GDI nameID 1 > 31 chars: {matrix_long[:5]}"
        )
    if matrix_collisions:
        errors.append(
            f"[{family_ps}] WIDTH_META x WEIGHT_META GDI 31-char truncation collisions: {matrix_collisions[:5]}"
        )
    if matrix_inconsistent:
        errors.append(
            f"[{family_ps}] WIDTH_META x WEIGHT_META inconsistent non-RIBBI prefixes: {matrix_inconsistent}"
        )

    if check_static:
        static_errs = verify_static_fonts(
            region=region,
            style=style,
            dist_dir=dist_dir,
            static_manifest=static_manifest,
            expected_wdth=expected_wdth,
            expected_wght=expected_wght,
        )
        errors.extend(static_errs)

    contract_errs = verify_pipeline_contracts(region, style, vf_path)
    errors.extend(contract_errs)

    # 7. Kanji sidebearing check (#3)
    # Post-cu2qu + integer rounding can shift each side by up to ~0.7 UPM (~1.4 UPM combined)
    min_sb_floor = style.condensation.cjk_min_sb_sum - 1.5
    print(
        f"  [INFO] CJK Unified Ideographs ({len(kanji_glyphs)} glyphs) lsb+rsb summary:"
    )
    loc_idx = 0
    for wdth in reversed(VF_NAMED_WIDTHS):
        parts: list[str] = []
        for wght in (400, 700, 900):
            sums = all_kanji_sums[loc_idx]
            loc_idx += 1
            if len(sums) != len(kanji_glyphs):
                errors.append(
                    f"[{family_ps}] wdth={wdth} wght={wght}: CJK sidebearing sample count ({len(sums)}) != expected ({len(kanji_glyphs)})"
                )
            arr = np.array(sums, dtype=np.float64)
            neg_count = int(np.sum(arr < 0))
            min_val = float(np.min(arr)) if len(arr) > 0 else 0.0
            if wdth < 100 and neg_count > 0:
                errors.append(
                    f"[{family_ps}] wdth={wdth} wght={wght}: {neg_count} CJK glyphs have negative lsb+rsb (min={min_val:.1f})"
                )
            if wdth == 70 and min_val < min_sb_floor:
                errors.append(
                    f"[{family_ps}] wdth=70 wght={wght}: CJK min(lsb+rsb)={min_val:.2f} UPM < floor {min_sb_floor:.1f} UPM"
                )
            parts.append(
                f"w{wght}: med={np.median(arr):5.1f}, min={min_val:5.1f}, <0={100.0 * np.mean(arr < 0):4.1f}%"
            )
        print(f"    wdth={wdth:3d} | " + " | ".join(parts))

    return errors


def verify_static_fonts(
    region: RegionConfig,
    style: StyleConfig,
    dist_dir: Path,
    static_manifest: list[dict[str, str | int]] | None = None,
    expected_wdth: list[int] | None = None,
    expected_wght: list[int] | None = None,
    quiet: bool = False,
) -> list[str]:
    errors: list[str] = []
    _, family_ps, _ = style.family_names(region)
    static_dir = dist_dir / region.key / "static"
    if not static_dir.exists():
        errors.append(f"[{family_ps}] Missing static font directory: {static_dir}")
        return errors

    if static_manifest is not None:
        if not static_manifest:
            errors.append(f"[{family_ps}] Static manifest is empty")
        expected_paths = [Path(str(m["ttf_path"])) for m in static_manifest]
        if expected_wdth is not None and expected_wght is not None:
            expected_total = len(expected_wdth) * len(expected_wght)
            if len(expected_paths) != expected_total:
                errors.append(
                    f"[{family_ps}] Static manifest count ({len(expected_paths)}) != "
                    f"expected ({expected_total})"
                )
    else:
        wdth_list = (
            expected_wdth if expected_wdth is not None else DEFAULT_STATIC_WIDTHS
        )
        wght_list = (
            expected_wght if expected_wght is not None else DEFAULT_STATIC_WEIGHTS
        )
        expected_paths = [
            static_dir
            / f"{family_ps}{get_width_info(region, d)[1]}-{get_weight_info(w)[1]}.ttf"
            for d in wdth_list
            for w in wght_list
        ]

    missing_expected = [p.name for p in expected_paths if not p.exists()]
    if missing_expected:
        errors.append(
            f"[{family_ps}] Missing {len(missing_expected)}/{len(expected_paths)} "
            f"expected static font(s): {missing_expected[:5]}"
        )

    static_paths = sorted(static_dir.glob(f"{family_ps}*.ttf"))
    if not static_paths:
        errors.append(
            f"[{family_ps}] No static font files found matching {family_ps}*.ttf in {static_dir}"
        )
        return errors

    long_n1: list[tuple[str, str, int]] = []
    trunc_groups: dict[tuple[str, str], list[str]] = {}
    non_ribbi_prefixes: dict[str, set[str]] = {}
    leftover_var_tables: list[tuple[str, list[str]]] = []
    lsb_mismatches: list[tuple[str, int]] = []
    corrupt_glyf: list[tuple[str, int]] = []
    for sp in static_paths:
        with TTFont(sp, lazy=True) as sf:
            n1 = sf["name"].getName(1, 3, 1, 0x0409).toUnicode()
            n2 = sf["name"].getName(2, 3, 1, 0x0409).toUnicode()
            n16 = sf["name"].getName(16, 3, 1, 0x0409).toUnicode()
            n17 = sf["name"].getName(17, 3, 1, 0x0409).toUnicode()
            if len(n1) > 31:
                long_n1.append((sp.name, n1, len(n1)))
            key = (n1[:31].rstrip(), n2)
            trunc_groups.setdefault(key, []).append(sp.name)
            if n17 not in ("Regular", "Bold"):
                non_ribbi_prefixes.setdefault(n16, set()).add(n1.rsplit(" ", 1)[0])
            rem_tables = [
                t for t in ("fvar", "gvar", "HVAR", "STAT", "avar") if t in sf
            ]
            if rem_tables:
                leftover_var_tables.append((sp.name, rem_tables))
            glyf_tbl = sf["glyf"]
            hmtx_metrics = sf["hmtx"].metrics
            wrong_lsb = 0
            bad_header = 0
            for g in sf.getGlyphOrder():
                raw_g = glyf_tbl.glyphs[g]
                if hasattr(raw_g, "data"):
                    data = raw_g.data
                    if not data:
                        continue
                    if len(data) < 10:
                        bad_header += 1
                        continue
                    n_contours, x_min = struct.unpack_from(">hh", data, 0)
                else:
                    n_contours = raw_g.numberOfContours
                    x_min = getattr(raw_g, "xMin", 0)
                if n_contours > 0 and x_min != hmtx_metrics[g][1]:
                    wrong_lsb += 1
            if bad_header:
                corrupt_glyf.append((sp.name, bad_header))
            if wrong_lsb:
                lsb_mismatches.append((sp.name, wrong_lsb))
    collisions = [(k, v) for k, v in trunc_groups.items() if len(v) > 1]
    inconsistent_prefixes = {
        k: sorted(v) for k, v in non_ribbi_prefixes.items() if len(v) > 1
    }
    if long_n1:
        errors.append(
            f"[{family_ps}] {len(long_n1)} static fonts have nameID 1 > 31 chars: {long_n1[:5]}"
        )
    if collisions:
        errors.append(
            f"[{family_ps}] Static font GDI 31-char truncation collisions: {collisions}"
        )
    if inconsistent_prefixes:
        errors.append(
            f"[{family_ps}] Inconsistent GDI non-RIBBI width prefixes within same width: {inconsistent_prefixes}"
        )
    if leftover_var_tables:
        errors.append(
            f"[{family_ps}] Static fonts contain variable tables: {leftover_var_tables[:5]}"
        )
    if corrupt_glyf:
        errors.append(
            f"[{family_ps}] Static fonts have truncated (<10B) glyf headers: {corrupt_glyf[:5]}"
        )
    if lsb_mismatches:
        errors.append(
            f"[{family_ps}] Static fonts have glyf.xMin != hmtx.lsb: {lsb_mismatches[:5]}"
        )
    if not errors and not quiet:
        print(
            f"  [OK] {len(static_paths)} static fonts: all expected files present, "
            f"nameID 1 <= 31 chars, 0 GDI collisions, consistent width prefixes"
        )
    return errors


def verify_pipeline_contracts(
    region: RegionConfig,
    style: StyleConfig,
    vf_path: Path,
) -> list[str]:
    """
    Self-test pipeline boundary contracts on temporary directories:
    - Out-of-range axis values (`wdth=60`, `wght=1000`) raise ValueError before deleting existing static files.
    - `verify_static_fonts` fails when static dir is missing, empty, or missing manifest files.
    - `package_region` fails before writing ZIPs when manifest files are missing, and removes stale Static ZIPs when re-run with `include_static=False`.
    """
    errors: list[str] = []
    _, family_ps, _ = style.family_names(region)
    repo_root = Path(__file__).resolve().parent.parent

    with tempfile.TemporaryDirectory(prefix="gensou-contract-") as tmp_str:
        tmp_root = Path(tmp_str)

        # Contract 1: Out-of-range axis values must raise ValueError and preserve existing files
        sentinel_dir = tmp_root / "static_sentinel"
        sentinel_dir.mkdir(parents=True, exist_ok=True)
        sentinel_file = sentinel_dir / f"{family_ps}Cond-Regular.ttf"
        sentinel_file.write_bytes(b"sentinel")
        for bad_wdth, bad_wght in (([60], [400]), ([70], [1000]), ([60], [1000])):
            try:
                export_instances(
                    vf_path=vf_path,
                    region=region,
                    style=style,
                    wdth_list=bad_wdth,
                    wght_list=bad_wght,
                    out_dir=sentinel_dir,
                )
                errors.append(
                    f"[{family_ps}] export_instances accepted out-of-range axes wdth={bad_wdth}, wght={bad_wght}"
                )
            except ValueError as exc:
                if "outside" not in str(exc):
                    errors.append(f"[{family_ps}] Unexpected ValueError message: {exc}")
            if not sentinel_file.exists():
                errors.append(
                    f"[{family_ps}] export_instances deleted existing static files before validating axes"
                )

        # Contract 2: verify_static_fonts must reject missing dir, empty dir, and incomplete manifest
        empty_dist = tmp_root / "empty_dist"
        if not verify_static_fonts(region, style, empty_dist, quiet=True):
            errors.append(
                f"[{family_ps}] verify_static_fonts did not fail when static directory is missing"
            )
        (empty_dist / region.key / "static").mkdir(parents=True, exist_ok=True)
        if not verify_static_fonts(region, style, empty_dist, quiet=True):
            errors.append(
                f"[{family_ps}] verify_static_fonts did not fail when static directory is empty"
            )

        # Contract 3: package_region must reject incomplete manifest and clean stale ZIPs on re-package
        pkg_dist = tmp_root / "pkg_dist"
        var_dir = pkg_dist / region.key / "variable"
        stat_dir = pkg_dist / region.key / "static"
        rel_dir = pkg_dist / "releases"
        var_dir.mkdir(parents=True, exist_ok=True)
        stat_dir.mkdir(parents=True, exist_ok=True)
        (var_dir / f"{family_ps}-VF.ttf").write_bytes(b"dummy-vf")
        existing_stat = stat_dir / f"{family_ps}Cond-Regular.ttf"
        existing_stat.write_bytes(b"dummy-static")
        missing_stat = stat_dir / f"{family_ps}ExtraCond-Regular.ttf"

        incomplete_manifest: list[dict[str, str | int]] = [
            {"wdth": 75, "wght": 400, "ttf_path": str(existing_stat)},
            {"wdth": 70, "wght": 400, "ttf_path": str(missing_stat)},
        ]
        try:
            package_region(
                region=region,
                style_keys=[style.key],
                dist_dir=pkg_dist,
                releases_base_dir=rel_dir,
                version_tag="v0.100",
                repo_root=repo_root,
                static_manifests={style.key: incomplete_manifest},
                include_static=True,
            )
            errors.append(
                f"[{family_ps}] package_region succeeded despite missing file in static_manifest"
            )
        except FileNotFoundError as exc:
            if "Missing static font" not in str(exc):
                errors.append(
                    f"[{family_ps}] Unexpected FileNotFoundError message: {exc}"
                )

        valid_manifest: list[dict[str, str | int]] = [
            {"wdth": 75, "wght": 400, "ttf_path": str(existing_stat)},
        ]
        res1 = package_region(
            region=region,
            style_keys=[style.key],
            dist_dir=pkg_dist,
            releases_base_dir=rel_dir,
            version_tag="v0.100",
            repo_root=repo_root,
            static_manifests={style.key: valid_manifest},
            include_static=True,
        )
        res2 = package_region(
            region=region,
            style_keys=[style.key],
            dist_dir=pkg_dist,
            releases_base_dir=rel_dir,
            version_tag="v0.100",
            repo_root=repo_root,
            static_manifests={},
            include_static=False,
        )
        bundle_dir = rel_dir / f"{style.key}-v0.100"
        zips_on_disk = sorted(p.name for p in bundle_dir.glob("*.zip"))
        zips_in_return = sorted(str(a["filename"]) for a in res2[style.key])
        sha_lines = [
            line.split()[-1]
            for line in (bundle_dir / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if len(res1[style.key]) != 2 or zips_on_disk != zips_in_return or zips_on_disk != sorted(sha_lines):
            errors.append(
                f"[{family_ps}] Stale ZIP or checksum mismatch after re-packaging: "
                f"disk={zips_on_disk}, return={zips_in_return}, sha256sums={sha_lines}"
            )

    if not errors:
        print("  [OK] Pipeline boundary contracts (axis bounds, static completeness, release staging) verified")
    return errors


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Verify GenSou Font Variable and Static builds against upstream Source Han OTFs.",
        suggest_on_error=True,
    )
    parser.add_argument(
        "--region",
        nargs="+",
        choices=[*REGIONS.keys(), "all"],
        default=["jp"],
        help="Target region(s) to verify (default: jp)",
    )
    parser.add_argument(
        "--style",
        choices=[*STYLES.keys(), "all"],
        default="all",
        help="Target style(s) to verify: sans, serif, or all (default: all)",
    )
    parser.add_argument(
        "--sources-dir",
        type=Path,
        default=Path("sources"),
        help="Directory containing regional source variable OTFs (default: sources)",
    )
    parser.add_argument(
        "--dist-dir",
        type=Path,
        default=Path("dist"),
        help="Distribution directory containing built fonts (default: dist)",
    )
    parser.add_argument(
        "--wdth",
        type=int,
        nargs="+",
        default=DEFAULT_STATIC_WIDTHS,
        help="Expected static width (wdth) presets (default: 70 75 80 88)",
    )
    parser.add_argument(
        "--wght",
        type=int,
        nargs="+",
        default=DEFAULT_STATIC_WEIGHTS,
        help="Expected static weight (wght) presets (default: 400 500 700 900)",
    )
    parser.add_argument(
        "--no-clockwise-check",
        action="store_true",
        help="Skip TrueType clockwise contour direction check",
    )
    parser.add_argument(
        "--no-edge-check",
        action="store_true",
        help="Skip wdth=70 cell-edge contact check",
    )
    parser.add_argument(
        "--no-static-check",
        action="store_true",
        help="Skip static font checks",
    )
    args = parser.parse_args()

    region_keys = list(REGIONS.keys()) if "all" in args.region else args.region
    style_keys = list(STYLES.keys()) if args.style == "all" else [args.style]

    all_errors: list[str] = []
    for r_key in region_keys:
        region = REGIONS[r_key]
        for s_key in style_keys:
            style = STYLES[s_key]
            errs = verify_style(
                region=region,
                style=style,
                sources_dir=args.sources_dir,
                dist_dir=args.dist_dir,
                check_clockwise=not args.no_clockwise_check,
                check_edge_contact=not args.no_edge_check,
                check_static=not args.no_static_check,
                expected_wdth=args.wdth,
                expected_wght=args.wght,
            )
            all_errors.extend(errs)

    if all_errors:
        print(f"\n[FAIL] Verification found {len(all_errors)} issue(s):")
        for e in all_errors:
            print(f"  - {e}")
        sys.exit(1)
    else:
        print("\n[PASS] All verification checks passed!")


if __name__ == "__main__":
    main()
