"""
OpenType variation metadata and 2-axis GPOS/GDEF layout invariant checks.

Provides:
- `check_opentype_table_invariants`: `avar` -1/0/1 mappings, `fvar` named instances, `STAT` Format 3/1 flags, and `nameID >= 256` references
- `check_gpos_gdef_invariants`: 2-axis `GDEF.VarStore`, horizontal `GPOS` lookup layout, and condensed `halt` half-cell advances
"""

from fontTools.ttLib import TTFont
from fontTools.varLib.varStore import VarStoreInstancer

from scripts.build.vf_gpos import (
    HORIZONTAL_GPOS_FEATURES,
    resolve_horizontal_feature_lookups,
)
from scripts.config import (
    VF_MASTER_WEIGHTS,
    VF_NAMED_WEIGHTS,
    VF_NAMED_WIDTHS,
)
from scripts.verify.verify_contracts import format_capped_glyph_items


def check_opentype_table_invariants(
    family_ps: str,
    o_font: TTFont,
    errors: list[str],
    bail: bool,
) -> bool:
    if "avar" not in o_font:
        errors.append(f"[{family_ps}] Missing avar table")
        if bail:
            return False
    else:
        avar_start = len(errors)
        for tag, seg in o_font["avar"].segments.items():
            if seg.get(-1.0) != -1.0 or seg.get(0.0) != 0.0 or seg.get(1.0) != 1.0:
                errors.append(
                    f"[{family_ps}] avar axis '{tag}' missing required -1/0/1 mapping: {seg}"
                )
                if bail:
                    return False
        if len(errors) == avar_start:
            print("  [OK] avar table contains required -1.0 / 0.0 / 1.0 mappings")

    for req_tbl in ("fvar", "STAT"):
        if req_tbl not in o_font:
            errors.append(f"[{family_ps}] Missing {req_tbl} table")
            return not bail

    used_name_ids: set[int] = set()
    for ax in o_font["fvar"].axes:
        used_name_ids.add(ax.axisNameID)
    actual_fvar_coords: list[tuple[float, float]] = []
    for inst in o_font["fvar"].instances:
        used_name_ids.add(inst.subfamilyNameID)
        if inst.postscriptNameID != 0xFFFF:
            used_name_ids.add(inst.postscriptNameID)
        actual_fvar_coords.append(
            (
                round(float(inst.coordinates.get("wght", -1.0)), 4),
                round(float(inst.coordinates.get("wdth", -1.0)), 4),
            )
        )

    expected_fvar_coords = [
        (float(w), float(d))
        for d in reversed(VF_NAMED_WIDTHS)
        for w in VF_NAMED_WEIGHTS
    ]
    if actual_fvar_coords != expected_fvar_coords:
        errors.append(
            f"[{family_ps}] fvar named instances mismatch: got {len(actual_fvar_coords)} "
            f"({actual_fvar_coords[:5]}), expected {len(expected_fvar_coords)} "
            f"(VF_NAMED_WIDTHS={VF_NAMED_WIDTHS} x VF_NAMED_WEIGHTS={VF_NAMED_WEIGHTS})"
        )
        if bail:
            return False
    else:
        print(
            f"  [OK] fvar contains {len(actual_fvar_coords)} named instances "
            f"({len(VF_NAMED_WIDTHS)} widths x {len(VF_NAMED_WEIGHTS)} weights)"
        )

    stat_tbl = o_font["STAT"].table
    axis_tags = [ax.AxisTag for ax in stat_tbl.DesignAxisRecord.Axis]
    wght_axis_idx = axis_tags.index("wght") if "wght" in axis_tags else -1
    wdth_axis_idx = axis_tags.index("wdth") if "wdth" in axis_tags else -1
    wght_400_av = None
    wght_700_av = None
    wdth_100_av = None
    stat_wght_vals: list[float] = []
    stat_wdth_vals: list[float] = []
    for ax in stat_tbl.DesignAxisRecord.Axis:
        used_name_ids.add(ax.AxisNameID)
    av_list = (
        stat_tbl.AxisValueArray.AxisValue if stat_tbl.AxisValueArray is not None else []
    )
    for av in av_list:
        used_name_ids.add(av.ValueNameID)
        ax_idx = getattr(av, "AxisIndex", None)
        val = round(float(getattr(av, "Value", -1.0)), 4)
        if ax_idx == wght_axis_idx:
            stat_wght_vals.append(val)
            if abs(val - 400.0) < 1e-4:
                wght_400_av = av
            elif abs(val - 700.0) < 1e-4:
                wght_700_av = av
        elif ax_idx == wdth_axis_idx:
            stat_wdth_vals.append(val)
            if abs(val - 100.0) < 1e-4:
                wdth_100_av = av
    used_name_ids.add(stat_tbl.ElidedFallbackNameID)

    stat_start = len(errors)
    expected_stat_wght = [float(w) for w in VF_NAMED_WEIGHTS]
    if stat_wght_vals != expected_stat_wght:
        errors.append(
            f"[{family_ps}] STAT wght AxisValues must match VF_NAMED_WEIGHTS {expected_stat_wght}, got {stat_wght_vals}"
        )
        if bail:
            return False
    expected_stat_wdth = [float(d) for d in VF_NAMED_WIDTHS]
    if stat_wdth_vals != expected_stat_wdth:
        errors.append(
            f"[{family_ps}] STAT wdth AxisValues must match VF_NAMED_WIDTHS {expected_stat_wdth}, got {stat_wdth_vals}"
        )
        if bail:
            return False
    if wdth_100_av is None or (wdth_100_av.Flags & 0x2) == 0:
        errors.append(
            f"[{family_ps}] STAT wdth=100 must have Flags=0x2, got {wdth_100_av}"
        )
        if bail:
            return False
    if (
        wght_400_av is None
        or wght_400_av.Format != 3
        or abs(float(getattr(wght_400_av, "LinkedValue", -1.0)) - 700.0) > 1e-4
        or (wght_400_av.Flags & 0x2) == 0
    ):
        errors.append(
            f"[{family_ps}] STAT wght=400 must be Format 3 with LinkedValue=700.0 and Flags=0x2, got {wght_400_av}"
        )
        if bail:
            return False
    if (
        wght_700_av is None
        or wght_700_av.Format != 1
        or hasattr(wght_700_av, "LinkedValue")
    ):
        errors.append(
            f"[{family_ps}] STAT wght=700 must be Format 1 without LinkedValue, got {wght_700_av}"
        )
        if bail:
            return False
    if len(errors) == stat_start:
        print(
            "  [OK] STAT AxisValues, wght=400 Format 3 (linkedValue=700.0, flags=0x2) & wght=700 Format 1 verified"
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
        if bail:
            return False
    else:
        print("  [OK] All nameIDs >= 256 are referenced by fvar or STAT")

    return True


_GPOS_CHECK_WEIGHTS: tuple[float, ...] = (250.0, 400.0, 700.0, 900.0)


def _eval_device_delta(dev, vsi: VarStoreInstancer) -> int:
    if dev is not None and getattr(dev, "DeltaFormat", 0) == 0x8000:
        var_idx = (dev.StartSize << 16) + dev.EndSize
        return round(vsi[var_idx])
    return 0


def _eval_value_x_advance(vr, vsi: VarStoreInstancer) -> int:
    base = int(getattr(vr, "XAdvance", 0) or 0)
    return base + _eval_device_delta(getattr(vr, "XAdvDevice", None), vsi)


def _check_gpos_feature_values(
    family_ps: str,
    o_font: TTFont,
    gpos_tbl,
    var_store,
    feature_lookups: dict[str, list[int]],
    errors: list[str],
    bail: bool,
) -> bool:
    wdth_axes = [a for a in o_font["fvar"].axes if a.axisTag == "wdth"]
    if not wdth_axes:
        return True
    min_wdth = float(wdth_axes[0].minValue)
    def_wdth = float(wdth_axes[0].defaultValue)
    wdth_ratio = min_wdth / def_wdth

    bad_halt: list[str] = []
    bad_palt: list[str] = []
    bad_kern: list[str] = []
    bad_mark: list[str] = []

    for wght in _GPOS_CHECK_WEIGHTS:
        gs100 = o_font.getGlyphSet(
            location={"wght": wght, "wdth": def_wdth}, normalized=False
        )
        gs70 = o_font.getGlyphSet(
            location={"wght": wght, "wdth": min_wdth}, normalized=False
        )
        vsi100 = VarStoreInstancer(var_store, o_font["fvar"].axes, gs100.location)
        vsi70 = VarStoreInstancer(var_store, o_font["fvar"].axes, gs70.location)

        for li in feature_lookups["halt"]:
            for st_raw in gpos_tbl.LookupList.Lookup[li].SubTable:
                st = getattr(st_raw, "ExtSubTable", st_raw)
                pairs = (
                    zip(st.Coverage.glyphs, st.Value, strict=True)
                    if st.Format == 2
                    else ((g, st.Value) for g in st.Coverage.glyphs)
                )
                for g, vr in pairs:
                    if g not in gs100 or g not in gs70:
                        bad_halt.append(f"{g}@w{wght:g} (missing from hmtx)")
                        continue
                    xa100 = _eval_value_x_advance(vr, vsi100)
                    xa70 = _eval_value_x_advance(vr, vsi70)
                    exp_adv70 = round((round(gs100[g].width) + xa100) * wdth_ratio)
                    got_adv70 = round(gs70[g].width) + xa70
                    if abs(got_adv70 - exp_adv70) > 1:
                        bad_halt.append(
                            f"{g}@w{wght:g} (got {got_adv70}, expected {exp_adv70})"
                        )

        for li in feature_lookups["palt"]:
            for st_raw in gpos_tbl.LookupList.Lookup[li].SubTable:
                st = getattr(st_raw, "ExtSubTable", st_raw)
                pairs = (
                    zip(st.Coverage.glyphs, st.Value, strict=True)
                    if st.Format == 2
                    else ((g, st.Value) for g in st.Coverage.glyphs)
                )
                for g, vr in pairs:
                    if g not in gs100 or g not in gs70:
                        bad_palt.append(f"{g}@w{wght:g} (missing from hmtx)")
                        continue
                    xa100 = _eval_value_x_advance(vr, vsi100)
                    xa70 = _eval_value_x_advance(vr, vsi70)
                    if wght in VF_MASTER_WEIGHTS and xa100 <= 0 and xa70 > 0:
                        bad_palt.append(
                            f"{g}@w{wght:g} (non-positive xa100={xa100} flipped to xa70={xa70})"
                        )
                    elif round(gs70[g].width) + xa70 <= 0:
                        bad_palt.append(
                            f"{g}@w{wght:g} (non-positive post-palt advance {round(gs70[g].width) + xa70})"
                        )

        for li in feature_lookups["kern"]:
            for st_raw in gpos_tbl.LookupList.Lookup[li].SubTable:
                st = getattr(st_raw, "ExtSubTable", st_raw)
                if st.Format == 1:
                    for g1, ps in zip(st.Coverage.glyphs, st.PairSet, strict=True):
                        for pvr in ps.PairValueRecord:
                            if pvr.Value1 is None:
                                continue
                            xa100 = _eval_value_x_advance(pvr.Value1, vsi100)
                            xa70 = _eval_value_x_advance(pvr.Value1, vsi70)
                            if (xa100 < 0 and xa70 > 0) or (xa100 > 0 and xa70 < 0):
                                bad_kern.append(
                                    f"{g1}/{pvr.SecondGlyph}@w{wght:g} (sign flip {xa100}->{xa70})"
                                )
                            elif abs(xa70) > abs(xa100) + 1:
                                bad_kern.append(
                                    f"{g1}/{pvr.SecondGlyph}@w{wght:g} (amplified {xa100}->{xa70})"
                                )
                elif st.Format == 2:
                    for c1_idx, c1r in enumerate(st.Class1Record):
                        for c2_idx, c2r in enumerate(c1r.Class2Record):
                            if c2r.Value1 is None:
                                continue
                            xa100 = _eval_value_x_advance(c2r.Value1, vsi100)
                            xa70 = _eval_value_x_advance(c2r.Value1, vsi70)
                            if (xa100 < 0 and xa70 > 0) or (xa100 > 0 and xa70 < 0):
                                bad_kern.append(
                                    f"c{c1_idx}/c{c2_idx}@w{wght:g} (sign flip {xa100}->{xa70})"
                                )
                            elif abs(xa70) > abs(xa100) + 1:
                                bad_kern.append(
                                    f"c{c1_idx}/c{c2_idx}@w{wght:g} (amplified {xa100}->{xa70})"
                                )

        for li in feature_lookups["mark"]:
            for st_raw in gpos_tbl.LookupList.Lookup[li].SubTable:
                st = getattr(st_raw, "ExtSubTable", st_raw)
                anchors: list[tuple[str, object]] = [
                    (f"mark:{g}", mr.MarkAnchor)
                    for g, mr in zip(
                        st.MarkCoverage.glyphs, st.MarkArray.MarkRecord, strict=True
                    )
                    if mr.MarkAnchor is not None
                ]
                for g, br in zip(
                    st.BaseCoverage.glyphs, st.BaseArray.BaseRecord, strict=True
                ):
                    for cls_i, anc in enumerate(br.BaseAnchor):
                        if anc is not None:
                            anchors.append((f"base:{g}[{cls_i}]", anc))
                for label, anc in anchors:
                    x_base = int(anc.XCoordinate)
                    y_base = int(anc.YCoordinate)
                    x100 = x_base + _eval_device_delta(
                        getattr(anc, "XDeviceTable", None), vsi100
                    )
                    x70 = x_base + _eval_device_delta(
                        getattr(anc, "XDeviceTable", None), vsi70
                    )
                    y100 = y_base + _eval_device_delta(
                        getattr(anc, "YDeviceTable", None), vsi100
                    )
                    y70 = y_base + _eval_device_delta(
                        getattr(anc, "YDeviceTable", None), vsi70
                    )
                    exp_x70 = round(x100 * wdth_ratio)
                    if abs(x70 - exp_x70) > 1:
                        bad_mark.append(
                            f"{label}@w{wght:g} X={x70} (expected {exp_x70})"
                        )
                    if y70 != y100:
                        bad_mark.append(f"{label}@w{wght:g} Y shifted {y100}->{y70}")

    ok = True
    for feat_name, bad_items, desc in (
        ("halt", bad_halt, f"wdth={min_wdth:g} advance mismatch"),
        ("palt", bad_palt, f"wdth={min_wdth:g} invariant mismatch"),
        ("kern", bad_kern, f"wdth={min_wdth:g} scaling mismatch"),
        ("mark", bad_mark, f"wdth={min_wdth:g} anchor mismatch"),
    ):
        if bad_items:
            ok = False
            errors.append(
                f"[{family_ps}] GPOS {feat_name} {desc} on "
                f"{len(bad_items)} entries: {format_capped_glyph_items(bad_items)}"
            )
            if bail:
                return False
    return ok


def check_gpos_gdef_invariants(
    family_ps: str,
    o_font: TTFont,
    errors: list[str],
    bail: bool,
) -> bool:
    missing_otl = [t for t in ("GDEF", "GPOS") if t not in o_font]
    if missing_otl:
        for req_otl in missing_otl:
            errors.append(f"[{family_ps}] Missing {req_otl} table")
        return not bail

    gdef_tbl = o_font["GDEF"].table
    var_store = getattr(gdef_tbl, "VarStore", None)
    var_regions = getattr(var_store, "VarRegionList", None)
    axis_count = getattr(var_regions, "RegionAxisCount", 0)
    region_list = getattr(var_regions, "Region", None) or []
    gdef_ok = (
        gdef_tbl.Version == 0x00010003
        and var_store is not None
        and axis_count == 2
        and len(region_list) >= 2
    )
    if not gdef_ok:
        errors.append(
            f"[{family_ps}] GDEF must be Version 0x00010003 with 2-axis VarStore, "
            f"got version={hex(gdef_tbl.Version)}, axes={axis_count}, regions={len(region_list)}"
        )
        if bail:
            return False

    gpos_tbl = o_font["GPOS"].table
    feat_tags = {fr.FeatureTag for fr in gpos_tbl.FeatureList.FeatureRecord}
    if feat_tags != HORIZONTAL_GPOS_FEATURES:
        errors.append(
            f"[{family_ps}] Unexpected GPOS features: got {sorted(feat_tags)}, expected {sorted(HORIZONTAL_GPOS_FEATURES)}"
        )
        if bail:
            return False

    try:
        feature_lookups = resolve_horizontal_feature_lookups(gpos_tbl)
    except ValueError as exc:
        errors.append(f"[{family_ps}] Invalid GPOS lookup layout: {exc}")
        return not bail

    values_ok = True
    if gdef_ok and "hmtx" in o_font and "fvar" in o_font:
        values_ok = _check_gpos_feature_values(
            family_ps, o_font, gpos_tbl, var_store, feature_lookups, errors, bail
        )
        if not values_ok and bail:
            return False

    if gdef_ok and values_ok:
        print(
            f"  [OK] 2-axis GDEF.VarStore ({len(region_list)} regions) & GPOS ({sorted(feat_tags)}) verified"
        )
    return True
