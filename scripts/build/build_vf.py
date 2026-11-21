"""
Build 2-axis (wght x wdth) TrueType Variable Fonts for GenSou Sans and GenSou Serif
from official Adobe Source Han Sans / Source Han Serif Variable OTF subsets.

Algorithm overview:
1. Instantiate the 2 exact CFF2 endpoint masters (wght=250 and wght=900) from the
   upstream Variable OTF, guaranteeing 100% point-count and contour-order compatibility.
2. Read the upstream `avar` weight curve to evaluate intermediate master coordinates
   analytically with zero CFF2 rounding drift.
3. Extract the Virtual Centerline (Skeleton) C_i = P_{i,250} - gamma * (P_{i,900} - P_{i,250})
   and the Stroke Thickness Offset Vector R_i(w) = P_i(w) - C_i (`vf_synthesis.py`).
4. Measure per-glyph horizontal stroke crossing density via vectorized scanlines and
   apply optical horizontal stem compensation so condensed glyphs retain open counters.
5. Handle proportional Latin/digits (with weight-specific HVAR advance widths and
   sidebearing preservation) and full-width CJK punctuation (yakumono) with asymmetric
   blank-side compression.
6. Convert cubic CFF2 masters to quadratic TrueType (`glyf`/`gvar`) simultaneously via
   Cu2QuMultiPen, build `fvar`, `avar`, `HVAR`, `STAT`, and localized `name` tables (`vf_tables.py`),
   and synthesize two-axis `GPOS`/`GDEF` tables (`vf_gpos.py`).
"""

import argparse
import multiprocessing as mp
import sys
import time
from functools import partial
from pathlib import Path

import numpy as np
from fontTools.pens.cu2quPen import Cu2QuMultiPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables._g_l_y_f import GlyphCoordinates
from fontTools.ttLib.tables._g_v_a_r import TupleVariation
from fontTools.varLib import build as varLib_build
from fontTools.varLib import load_designspace, models

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.build.vf_synthesis import (
    classify_glyph,
    cubic_x_bounds_and_skel,
    draw_masters_to_multi_pen,
    eval_avar_wght,
    extract_curve_quads,
    extract_recording,
    flatten_ops_points,
    transform_condensed_glyph,
)
from scripts.build.vf_tables import (
    assemble_master_ttfonts,
    build_designspace,
    configure_avar_table,
    configure_stat_and_names,
    get_upstream_wght_avar_segments,
    prepare_working_font,
    validate_upstream_vf_structure,
)
from scripts.config import (
    REGIONS,
    STYLES,
    VF_MASTER_WEIGHTS,
    VF_MASTER_WIDTHS,
    CondensationParams,
    MasterKey,
    RegionConfig,
    StyleConfig,
    default_worker_count,
    ensure_source_date_epoch,
    ensure_supported_region,
    parse_region_tokens,
    verify_source_sha256,
)

_VF_WORKER_STATE: dict[str, object] = {}


def _init_vf_worker(
    source_path: Path,
    style: StyleConfig,
    normalized_master_locs: list[dict[str, float]],
    axis_tags: list[str],
) -> None:
    font = TTFont(source_path)
    params = style.condensation
    gset250 = font.getGlyphSet(location={"wght": 250.0}, normalized=False)
    gset900 = font.getGlyphSet(location={"wght": 900.0}, normalized=False)
    wght_avar_segments = get_upstream_wght_avar_segments(font)
    weights = list(VF_MASTER_WEIGHTS)
    avar_t = {w: eval_avar_wght(wght_avar_segments, w) for w in weights}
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
    var_model = models.VariationModel(normalized_master_locs, axisOrder=axis_tags)
    round_func = partial(GlyphCoordinates.__round__, round=round)

    _VF_WORKER_STATE.clear()
    _VF_WORKER_STATE.update(
        gset250=gset250,
        gset900=gset900,
        style=style,
        params=params,
        weights=weights,
        avar_t=avar_t,
        master_keys=master_keys,
        ys_scan=ys_scan,
        tt_pens=tt_pens,
        multi_pen=multi_pen,
        worker_glyf=worker_glyf,
        var_model=var_model,
        round_func=round_func,
    )


def _build_glyph_gvar_variations(
    gname: str,
    master_keys: list[MasterKey],
    master_glyphs: dict[MasterKey, object],
    hmtx_g: dict[MasterKey, tuple[int, int]],
    worker_glyf,
    var_model: models.VariationModel,
    round_func,
) -> list[TupleVariation]:
    """
    Build optimized `gvar` TupleVariations for a single glyph using fontTools's own
    `_getCoordinatesAndControls` and `VariationModel` (identical to `varLib._add_gvar`).
    """
    default_master_idx = var_model.reverseMapping[0]
    all_data = []
    for k in master_keys:
        worker_glyf.glyphs[gname] = master_glyphs[k]
        all_data.append(
            worker_glyf._getCoordinatesAndControls(gname, {gname: hmtx_g[k]}, None)
        )
    worker_glyf.glyphs.pop(gname, None)

    if all_data[default_master_idx][1].numberOfContours != 0:
        all_data = [
            d if d is not None and d[1].numberOfContours != 0 else None
            for d in all_data
        ]

    sub_model, all_data = var_model.getSubModel(all_data)
    all_coords = [d[0] for d in all_data]
    all_controls = [d[1] for d in all_data]
    control = all_controls[0]
    if not models.allEqual(all_controls):
        raise ValueError(f"Glyph {gname} has incompatible master controls across axes.")

    deltas = sub_model.getDeltas(all_coords, round=round_func)
    supports = sub_model.supports
    orig_coords = deltas[0]
    end_pts = control.endPts

    gvar_list: list[TupleVariation] = []
    for delta, support in zip(deltas[1:], supports[1:]):
        if all(v == 0 for v in delta.array):
            continue
        var = TupleVariation(support, delta)
        var.optimize(orig_coords, end_pts, tolerance=0.5)
        gvar_list.append(var)
    return gvar_list


def _synthesize_glyph_chunk(
    chunk: list[tuple[str, str]],
) -> list[
    tuple[
        str,
        object,
        dict[MasterKey, tuple[int, int]],
        list[TupleVariation],
        dict[float, tuple[float, float, float, float]],
    ]
]:
    st = _VF_WORKER_STATE
    gset250 = st["gset250"]
    gset900 = st["gset900"]
    style: StyleConfig = st["style"]  # type: ignore[assignment]
    params: CondensationParams = st["params"]  # type: ignore[assignment]
    weights: list[float] = st["weights"]  # type: ignore[assignment]
    avar_t: dict[float, float] = st["avar_t"]  # type: ignore[assignment]
    master_keys: list[MasterKey] = st["master_keys"]  # type: ignore[assignment]
    ys_scan: np.ndarray = st["ys_scan"]  # type: ignore[assignment]
    tt_pens: list[TTGlyphPen] = st["tt_pens"]  # type: ignore[assignment]
    multi_pen: Cu2QuMultiPen = st["multi_pen"]  # type: ignore[assignment]
    worker_glyf = st["worker_glyf"]
    var_model: models.VariationModel = st["var_model"]  # type: ignore[assignment]
    round_func = st["round_func"]
    base_key: MasterKey = (400.0, 100.0)

    results: list[
        tuple[
            str,
            object,
            dict[MasterKey, tuple[int, int]],
            list[TupleVariation],
            dict[float, tuple[float, float, float, float]],
        ]
    ] = []
    for gname, ch_glyph in chunk:
        g250 = gset250[gname]  # type: ignore[index]
        g900 = gset900[gname]  # type: ignore[index]
        ops_250 = extract_recording(g250)
        ops_900 = extract_recording(g900)
        pts_250 = flatten_ops_points(ops_250)
        pts_900 = flatten_ops_points(ops_900)

        adv_250 = round(g250.width)
        adv_900 = round(g900.width)
        adv_by_w = {
            w: round(adv_250 + avar_t[w] * (adv_900 - adv_250)) for w in weights
        }
        adv_w = adv_by_w[400.0]

        hmtx_g: dict[MasterKey, tuple[int, int]] = {}
        master_glyphs: dict[MasterKey, object] = {}
        sb_g: dict[float, tuple[float, float, float, float]] = {}

        if len(pts_250) != len(pts_900):
            raise ValueError(
                f"Glyph {gname!r} has mismatched point counts between wght=250 ({len(pts_250)}) and wght=900 ({len(pts_900)})."
            )
        if len(pts_250) == 0:
            empty_cls = classify_glyph(
                ch_glyph, adv_250, adv_w, adv_900, 0.0, float(adv_w), params
            )
            cond_ratio = (
                0.0
                if empty_cls.is_zero_adv
                else (
                    params.empty_prop_adv_ratio
                    if empty_cls.is_proportional
                    else params.target_wdth_ratio
                )
            )
            for w in weights:
                aw = adv_by_w[w]
                hmtx_g[(w, 100.0)] = (aw, 0)
                hmtx_g[(w, 70.0)] = (round(aw * cond_ratio), 0)
                empty_g_100 = tt_pens[0].glyph()
                empty_g_100.xMin = 0
                empty_g_70 = tt_pens[0].glyph()
                empty_g_70.xMin = 0
                master_glyphs[(w, 100.0)] = empty_g_100
                master_glyphs[(w, 70.0)] = empty_g_70
                sb_g[w] = (0.0, 0.0, 0.0, 0.0)
        else:
            delta_250_900 = pts_900 - pts_250
            pts_400 = pts_250 + avar_t[400.0] * delta_250_900
            pts_by_w = {250.0: pts_250, 400.0: pts_400, 900.0: pts_900}

            oncurve_indices = [
                idx_pt - 1
                for idx_pt in np.cumsum([len(args) for _, args in ops_250 if args])
            ]
            curve_quads = extract_curve_quads(ops_250)
            zero_r = np.zeros(len(pts_250), dtype=np.float64)
            xmin_400, xmax_400, _, _ = cubic_x_bounds_and_skel(
                pts_400[:, 0], zero_r, 0.0, 1.0, oncurve_indices, curve_quads
            )
            cls = classify_glyph(
                ch_glyph,
                adv_250,
                adv_w,
                adv_900,
                xmin_400,
                adv_w - xmax_400,
                params,
            )

            pts_100_lists, pts_70_lists, adv_70_by_w = transform_condensed_glyph(
                ops_250,
                pts_by_w,
                adv_by_w,
                avar_t,
                weights,
                oncurve_indices,
                cls,
                style,
                ys_scan,
            )
            for idx, w in enumerate(weights):
                hmtx_g[(w, 100.0)] = (adv_by_w[w], 0)
                hmtx_g[(w, 70.0)] = (adv_70_by_w[w], 0)
                x100 = np.array([pt[0] for pt in pts_100_lists[idx]], dtype=np.float64)
                x70 = np.array([pt[0] for pt in pts_70_lists[idx]], dtype=np.float64)
                xmin100, xmax100, _, _ = cubic_x_bounds_and_skel(
                    x100, zero_r, 0.0, 1.0, oncurve_indices, curve_quads
                )
                xmin70, xmax70, _, _ = cubic_x_bounds_and_skel(
                    x70, zero_r, 0.0, 1.0, oncurve_indices, curve_quads
                )
                sb_g[w] = (
                    xmin100,
                    float(adv_by_w[w]) - xmax100,
                    xmin70,
                    float(adv_70_by_w[w]) - xmax70,
                )

            draw_masters_to_multi_pen(
                ops_250,
                pts_100_lists + pts_70_lists,
                multi_pen,
                closing_drift_tol=params.closing_drift_tol,
            )

            for k, pen in zip(master_keys, tt_pens):
                g = pen.glyph()
                if g.numberOfContours > 0 and len(g.flags) > 0:
                    g.flags[0] |= 0x40  # OVERLAP_SIMPLE
                g.xMin = 0
                master_glyphs[k] = g

        base_g = master_glyphs[base_key]
        base_g.recalcBounds(worker_glyf)  # type: ignore[attr-defined]
        if base_g.numberOfContours > 0:  # type: ignore[attr-defined]
            hmtx_g[base_key] = (hmtx_g[base_key][0], base_g.xMin)  # type: ignore[attr-defined]

        gvar_list = _build_glyph_gvar_variations(
            gname,
            master_keys,
            master_glyphs,
            hmtx_g,
            worker_glyf,
            var_model,
            round_func,
        )
        results.append((gname, base_g, hmtx_g, gvar_list, sb_g))

    return results


def build_variable_font(
    subset_font: TTFont,
    region: RegionConfig,
    style: StyleConfig,
    out_ttf: Path,
    workers: int | None = None,
) -> TTFont:
    t0 = time.time()
    ensure_supported_region(region)
    ensure_source_date_epoch()
    validate_upstream_vf_structure(subset_font)
    cmap = subset_font.getBestCmap()
    mapped_gnames = set(cmap.values()) | {".notdef"}
    glyph_order = [g for g in subset_font.getGlyphOrder() if g in mapped_gnames]

    wght_avar_segments = get_upstream_wght_avar_segments(subset_font)
    master_keys: list[MasterKey] = [
        (w, d) for d in VF_MASTER_WIDTHS for w in VF_MASTER_WEIGHTS
    ]

    spec_ds = build_designspace(
        master_keys, {k: None for k in master_keys}, region, style
    )  # type: ignore[arg-type]
    ds_loaded = load_designspace(spec_ds)
    normalized_master_locs = [
        {ds_loaded.axes[k].tag: v for k, v in loc.items()}
        for loc in ds_loaded.normalized_master_locs
    ]
    axis_tags = [axis.tag for axis in spec_ds.axes]

    gname_to_char = {v: chr(k) for k, v in sorted(cmap.items(), reverse=True)}
    total_glyphs = len(glyph_order)
    items = [(gname, gname_to_char.get(gname, "")) for gname in glyph_order]

    n_workers = workers if workers is not None else default_worker_count()
    if n_workers < 1:
        raise ValueError(f"workers must be >= 1, got {n_workers}")
    chunk_size = 250
    chunks = [items[i : i + chunk_size] for i in range(0, total_glyphs, chunk_size)]

    source_path = Path(subset_font.reader.file.name)
    base_glyphs: dict[str, object] = {}
    hmtx_per_master: dict[MasterKey, dict[str, tuple[int, int]]] = {
        k: {} for k in master_keys
    }
    gvar_variations: dict[str, list[TupleVariation]] = {}
    sidebearings_by_glyph: dict[
        str, dict[float, tuple[float, float, float, float]]
    ] = {}

    processed = 0
    next_report = 2500

    def _consume(chunk_iterable) -> None:
        nonlocal processed, next_report
        for chunk_res in chunk_iterable:
            for gname, base_g, hmtx_g, gvar_list, sb_g in chunk_res:
                base_glyphs[gname] = base_g
                for k, mval in hmtx_g.items():
                    hmtx_per_master[k][gname] = mval
                gvar_variations[gname] = gvar_list
                sidebearings_by_glyph[gname] = sb_g
            processed += len(chunk_res)
            if processed >= next_report and processed < total_glyphs:
                print(
                    f"      Processed {processed}/{total_glyphs} glyphs ({time.time() - t0:.1f}s)..."
                )
                next_report += 2500

    if n_workers == 1:
        _init_vf_worker(source_path, style, normalized_master_locs, axis_tags)
        _consume(_synthesize_glyph_chunk(c) for c in chunks)
    else:
        with mp.Pool(
            processes=n_workers,
            initializer=_init_vf_worker,
            initargs=(source_path, style, normalized_master_locs, axis_tags),
        ) as pool:
            _consume(pool.imap(_synthesize_glyph_chunk, chunks))

    if len(base_glyphs) != total_glyphs or len(gvar_variations) != total_glyphs:
        raise RuntimeError(
            f"Incomplete glyph synthesis: got {len(base_glyphs)}/{total_glyphs} base glyphs "
            f"and {len(gvar_variations)}/{total_glyphs} gvar entries."
        )

    print(
        f"[2/3] Synthesized 6 masters + gvar ({total_glyphs} glyphs, {n_workers} workers) in {time.time() - t0:.2f}s"
    )

    t1 = time.time()
    master_ttfonts = assemble_master_ttfonts(
        subset_font,
        glyph_order,
        master_keys,
        hmtx_per_master,
        style=style,
        sidebearings_by_glyph=sidebearings_by_glyph,
    )
    ds = build_designspace(master_keys, master_ttfonts, region, style)

    vf, _, _ = varLib_build(ds, exclude=["STAT", "avar", "gvar"])
    vf["glyf"].glyphs = base_glyphs
    vf["glyf"].glyphOrder = glyph_order
    gvar_tbl = newTable("gvar")
    gvar_tbl.version = 1
    gvar_tbl.reserved = 0
    gvar_tbl.variations = gvar_variations
    vf["gvar"] = gvar_tbl

    configure_avar_table(vf, wght_avar_segments)
    configure_stat_and_names(vf, region, style)

    out_ttf.parent.mkdir(parents=True, exist_ok=True)
    vf.flavor = None
    tmp_ttf = out_ttf.with_name(f".{out_ttf.name}.tmp")
    vf.save(tmp_ttf)
    tmp_ttf.replace(out_ttf)
    ttf_kb = out_ttf.stat().st_size // 1024

    print(
        f"[3/3] Built Variable Font ({total_glyphs} glyphs): "
        f"{out_ttf} ({ttf_kb} KB) in {time.time() - t1:.2f}s"
    )
    return vf


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Build 2-axis (wght x wdth) Variable Fonts for GenSou Sans and GenSou Serif.",
        suggest_on_error=True,
    )
    parser.add_argument(
        "--region",
        default="jp",
        help="Target supported region(s), comma-separated or 'all' (default: jp)",
    )
    parser.add_argument(
        "--style",
        choices=[*STYLES.keys(), "all"],
        default="all",
        help="Target style(s) (default: all)",
    )
    parser.add_argument(
        "--sources-dir",
        type=Path,
        default=Path("sources"),
        help="Upstream OTF directory (default: sources)",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("dist"),
        help="Output base directory (default: dist)",
    )
    args = parser.parse_args()
    ensure_source_date_epoch()

    try:
        region_keys = parse_region_tokens(args.region)
    except ValueError as exc:
        parser.error(str(exc))
    style_keys = list(STYLES.keys()) if args.style == "all" else [args.style]

    for r_key in region_keys:
        region = REGIONS[r_key]
        for s_key in style_keys:
            style = STYLES[s_key]
            src_path = style.source_path(args.sources_dir, region)
            if not src_path.exists():
                raise FileNotFoundError(
                    f"Missing source font: {src_path}. Run `python scripts/build/fetch_sources.py --region {region.key}` first."
                )
            verify_source_sha256(src_path, style, region)
            _, family_ps, _ = style.family_names(region)
            out_ttf = args.out_dir / region.key / "variable" / f"{family_ps}-VF.ttf"
            build_variable_font(prepare_working_font(src_path), region, style, out_ttf)


if __name__ == "__main__":
    main()
