#!/usr/bin/env python3
"""
Multiprocessing glyph outline and metric verification workers for GenSou Font.

Provides:
- Pen-based glyph geometry helpers (`glyph_area`, `glyph_perimeter`, `glyph_bounds`)
- Multiprocessing worker state and chunk evaluator (`_init_verify_worker`, `_verify_glyph_chunk`)
- Pool runner and structured result container (`GlyphPoolResult`, `run_glyph_verification_pool`)
"""

from dataclasses import dataclass
import multiprocessing as mp
from pathlib import Path
import sys
import numpy as np

from fontTools.pens.areaPen import AreaPen
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.perimeterPen import PerimeterPen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.ttLib import TTFont
from fontTools.varLib.iup import iup_delta
from fontTools.varLib.models import supportScalar

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import VF_NAMED_WIDTHS


@dataclass(frozen=True, slots=True)
class GlyphPoolResult:
    processed_pairs: int
    lost_outlines: list[str]
    non_empty_glyphs: list[str]
    closing_gap_glyphs: set[str]
    area_results: dict[int, list[tuple[float, float, str, bool]]]
    touch_count: int
    lost_contact: list[tuple[str, str, int, int, int, int]]
    all_kanji_sums: list[list[float]]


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


def run_glyph_verification_pool(
    src_path: Path,
    vf_path: Path,
    items: list[tuple[str, str, int, bool]],
    check_edge_contact: bool,
    n_workers: int,
    area_check_weights: tuple[int, ...] = (250, 400, 700, 900),
) -> GlyphPoolResult:
    chunk_size = 250
    chunks = [items[i : i + chunk_size] for i in range(0, len(items), chunk_size)]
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

    def _consume_chunks(chunk_results) -> None:
        nonlocal processed_pairs, touch_count
        for n_proc, lo, ne, cg, ar, tc, lc, ks in chunk_results:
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

    if n_workers == 1:
        _init_verify_worker(src_path, vf_path, check_edge_contact)
        _consume_chunks(_verify_glyph_chunk(c) for c in chunks)
    else:
        with mp.Pool(
            processes=n_workers,
            initializer=_init_verify_worker,
            initargs=(src_path, vf_path, check_edge_contact),
        ) as pool:
            _consume_chunks(pool.imap(_verify_glyph_chunk, chunks))

    return GlyphPoolResult(
        processed_pairs=processed_pairs,
        lost_outlines=lost_outlines,
        non_empty_glyphs=non_empty_glyphs,
        closing_gap_glyphs=closing_gap_glyphs,
        area_results=area_results,
        touch_count=touch_count,
        lost_contact=lost_contact,
        all_kanji_sums=all_kanji_sums,
    )
