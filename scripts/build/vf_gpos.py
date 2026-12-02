"""
Two-axis (`wght` x `wdth`) horizontal OpenType Layout (`GPOS` / `GDEF`) validation and synthesis.

Provides:
- Dynamic horizontal lookup resolution and structural validation (`HORIZONTAL_GPOS_FEATURES`,
  `resolve_horizontal_feature_lookups`, `validate_upstream_gpos_gdef_structure`)
- Six-master `(GDEF, GPOS)` synthesis for `halt`, `kern`, `mark`, and `palt`
  (`build_master_gpos_gdef`)
"""

import copy
from dataclasses import dataclass

from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables import otTables as ot
from fontTools.ttLib.tables.otBase import ValueRecord

from scripts.build.vf_synthesis import is_fullwidth_kana
from scripts.config import CondensationParams, MasterKey, StyleConfig

HORIZONTAL_GPOS_FEATURES: frozenset[str] = frozenset({"halt", "kern", "mark", "palt"})
VALUE_FORMAT_X_PLACEMENT = 1
VALUE_FORMAT_X_ADVANCE = 4

type _Endpoints = tuple[int, int]
type _MarkItem = tuple[str, int, _Endpoints, _Endpoints]
type _BaseItem = tuple[str, list[tuple[_Endpoints, _Endpoints]]]
type _SingleItem = tuple[str, tuple[_Endpoints, _Endpoints]]
type _KernPairRecord = tuple[str, _Endpoints, bool]


@dataclass(frozen=True, slots=True)
class _KernPairSubtable:
    pair_sets: list[tuple[str, list[_KernPairRecord]]]


@dataclass(frozen=True, slots=True)
class _KernClassSubtable:
    cov_glyphs: list[str]
    class_def1: dict[str, int]
    class_def2: dict[str, int]
    class1_count: int
    class2_count: int
    matrix: list[list[tuple[_Endpoints, bool]]]


type _KernSubtable = _KernPairSubtable | _KernClassSubtable


def resolve_horizontal_feature_lookups(gpos_u: object) -> dict[str, list[int]]:
    """
    Resolve and validate LookupList indices for the 4 horizontal GPOS features
    (`halt`, `kern`, `mark`, `palt`) dynamically from `gpos_u.FeatureList`.
    """
    feat_list = getattr(gpos_u, "FeatureList", None)
    lkp_list = getattr(gpos_u, "LookupList", None)
    if feat_list is None or lkp_list is None:
        raise ValueError("GPOS table is missing FeatureList or LookupList.")

    feature_lookups: dict[str, list[int]] = {
        tag: [] for tag in HORIZONTAL_GPOS_FEATURES
    }
    seen_features: set[str] = set()
    for fr in feat_list.FeatureRecord:
        tag = fr.FeatureTag
        if tag not in HORIZONTAL_GPOS_FEATURES:
            continue
        seen_features.add(tag)
        indices = list(fr.Feature.LookupListIndex) if fr.Feature is not None else []
        if not indices:
            raise ValueError(
                f"Feature '{tag}' in GPOS FeatureList has empty LookupListIndex."
            )
        for li in indices:
            if li not in feature_lookups[tag]:
                feature_lookups[tag].append(li)

    missing_features = sorted(HORIZONTAL_GPOS_FEATURES - seen_features)
    if missing_features:
        raise ValueError(
            f"GPOS FeatureList is missing expected horizontal feature(s): {missing_features}."
        )

    lookups = lkp_list.Lookup
    owner_by_lookup: dict[int, str] = {}
    for tag in sorted(HORIZONTAL_GPOS_FEATURES):
        for li in feature_lookups[tag]:
            if li < 0 or li >= len(lookups):
                raise ValueError(
                    f"Lookup[{li}] for feature '{tag}' is out of range (LookupCount={len(lookups)})."
                )
            if li in owner_by_lookup and owner_by_lookup[li] != tag:
                raise ValueError(
                    f"Lookup[{li}] is shared by incompatible horizontal features "
                    f"'{owner_by_lookup[li]}' and '{tag}'."
                )
            owner_by_lookup[li] = tag
            lkp = lookups[li]
            if lkp.LookupFlag != 0:
                raise ValueError(
                    f"Unsupported non-zero LookupFlag={lkp.LookupFlag} on Lookup[{li}] for feature '{tag}'."
                )
            if not lkp.SubTable:
                raise ValueError(f"Lookup[{li}] for feature '{tag}' has no subtables.")
            if tag == "mark" and len(lkp.SubTable) != 1:
                raise ValueError(
                    f"Expected 1 subtable in Lookup[{li}] for feature 'mark', found {len(lkp.SubTable)}."
                )
            for st_idx, st in enumerate(lkp.SubTable):
                rst = getattr(st, "ExtSubTable", st)
                eff_type = getattr(st, "ExtensionLookupType", lkp.LookupType)
                if tag == "mark":
                    if eff_type != 4 or getattr(rst, "Format", None) != 1:
                        raise ValueError(
                            f"Unexpected Lookup[{li}].SubTable[{st_idx}] for feature 'mark': "
                            f"type={eff_type}, format={getattr(rst, 'Format', None)}."
                        )
                elif tag in ("halt", "palt"):
                    if eff_type != 1 or getattr(rst, "Format", None) not in (1, 2):
                        raise ValueError(
                            f"Unexpected Lookup[{li}].SubTable[{st_idx}] for feature '{tag}': "
                            f"type={eff_type}, format={getattr(rst, 'Format', None)}."
                        )
                elif tag == "kern" and (
                    eff_type != 2 or getattr(rst, "Format", None) not in (1, 2)
                ):
                    raise ValueError(
                        f"Unexpected Lookup[{li}].SubTable[{st_idx}] for feature 'kern': "
                        f"type={eff_type}, format={getattr(rst, 'Format', None)}."
                    )
    return feature_lookups


def validate_upstream_gpos_gdef_structure(font: TTFont) -> dict[str, list[int]]:
    """Validate upstream Source Han 1-axis `GDEF.VarStore` and horizontal `GPOS` lookups."""
    if "GDEF" not in font:
        raise ValueError("Upstream font is missing 'GDEF' table.")
    if "GPOS" not in font:
        raise ValueError("Upstream font is missing 'GPOS' table.")
    gdef_u = font["GDEF"].table
    gpos_u = font["GPOS"].table
    vs = getattr(gdef_u, "VarStore", None)
    if vs is None:
        raise ValueError("Upstream GDEF table is missing VarStore.")
    gdef_regions = [
        [(r.StartCoord, r.PeakCoord, r.EndCoord) for r in reg.VarRegionAxis]
        for reg in vs.VarRegionList.Region
    ]
    if gdef_regions != [[(0.0, 1.0, 1.0)]]:
        raise ValueError(
            f"Expected single linear GDEF VarStore region [[(0.0, 1.0, 1.0)]], found {gdef_regions}."
        )
    for vd_idx, vd in enumerate(vs.VarData):
        if list(vd.VarRegionIndex) != [0]:
            raise ValueError(
                f"Expected GDEF VarStore VarData[{vd_idx}] VarRegionIndex == [0], found {list(vd.VarRegionIndex)}."
            )
    return resolve_horizontal_feature_lookups(gpos_u)


def _lerp_round(x250: int, x900: int, tw: float) -> int:
    return round(x250 + tw * (x900 - x250))


def _kern_scale(params: CondensationParams, is_kana: bool, is_cond: bool) -> float:
    if not is_cond:
        return 1.0
    return params.kana_sb_scale if is_kana else params.prop_sb_scale


def _eval_varstore_endpoints(
    vs: object, vr: object, val_attr: str, dev_attr: str
) -> tuple[int, int]:
    if vr is None:
        return 0, 0
    base = getattr(vr, val_attr, 0) or 0
    dev = getattr(vr, dev_attr, None)
    d900 = 0
    if dev is not None:
        fmt = getattr(dev, "DeltaFormat", 0)
        if fmt != 0x8000:
            raise ValueError(
                f"Unsupported Device.DeltaFormat={fmt:#x} on {dev_attr} (expected 0x8000 VariationIndex)."
            )
        item = vs.VarData[dev.StartSize].Item[dev.EndSize]
        if len(item) != 1:
            raise ValueError(
                f"Expected 1 delta in GDEF VarStore VarData[{dev.StartSize}].Item[{dev.EndSize}], found {len(item)}."
            )
        d900 = item[0]
    return int(base), int(base + d900)


def _build_mark_lookup(
    class_cnt: int,
    m_items: list[_MarkItem],
    b_items: list[_BaseItem],
    tw: float,
    is_cond: bool,
    target_wdth_ratio: float,
) -> ot.Lookup:
    lkp = ot.Lookup()
    lkp.LookupType = 4
    lkp.LookupFlag = 0
    st = ot.MarkBasePos()
    st.Format = 1
    st.ClassCount = class_cnt
    st.MarkCoverage = ot.Coverage()
    st.MarkCoverage.glyphs = [g for g, _, _, _ in m_items]
    st.MarkArray = ot.MarkArray()
    st.MarkArray.MarkRecord = []
    for _, m_cls, (mx250, mx900), (my250, my900) in m_items:
        mr = ot.MarkRecord()
        mr.Class = m_cls
        anc = ot.Anchor()
        anc.Format = 1
        mx = _lerp_round(mx250, mx900, tw)
        my = _lerp_round(my250, my900, tw)
        anc.XCoordinate = round(mx * target_wdth_ratio) if is_cond else int(mx)
        anc.YCoordinate = int(my)
        mr.MarkAnchor = anc
        st.MarkArray.MarkRecord.append(mr)
    st.MarkArray.MarkCount = len(st.MarkArray.MarkRecord)

    st.BaseCoverage = ot.Coverage()
    st.BaseCoverage.glyphs = [g for g, _ in b_items]
    st.BaseArray = ot.BaseArray()
    st.BaseArray.BaseRecord = []
    for _, anchors in b_items:
        br = ot.BaseRecord()
        br.BaseAnchor = []
        for (bx250, bx900), (by250, by900) in anchors:
            anc = ot.Anchor()
            anc.Format = 1
            bx = _lerp_round(bx250, bx900, tw)
            by = _lerp_round(by250, by900, tw)
            anc.XCoordinate = round(bx * target_wdth_ratio) if is_cond else int(bx)
            anc.YCoordinate = int(by)
            br.BaseAnchor.append(anc)
        st.BaseArray.BaseRecord.append(br)
    st.BaseArray.BaseCount = len(st.BaseArray.BaseRecord)
    lkp.SubTable = [st]
    lkp.SubTableCount = 1
    return lkp


def _build_single_lookup(
    items: list[_SingleItem],
    *,
    is_halt: bool,
    tw: float,
    is_cond: bool,
    w: float,
    d: float,
    target_wdth_ratio: float,
    sidebearings_by_glyph: dict[str, dict[float, tuple[float, float, float, float]]],
    hmtx_per_master: dict[MasterKey, dict[str, tuple[int, int]]],
) -> ot.Lookup:
    lkp = ot.Lookup()
    lkp.LookupType = 1
    lkp.LookupFlag = 0
    st = ot.SinglePos()
    st.Format = 2
    st.ValueFormat = VALUE_FORMAT_X_PLACEMENT | VALUE_FORMAT_X_ADVANCE
    st.Coverage = ot.Coverage()
    st.Coverage.glyphs = [g for g, _ in items]
    st.Value = []
    for g, ((xp250, xp900), (xa250, xa900)) in items:
        xp100 = _lerp_round(xp250, xp900, tw)
        xa100 = _lerp_round(xa250, xa900, tw)
        if is_cond:
            if is_halt:
                adv100 = hmtx_per_master[(w, 100.0)][g][0]
                adv_cond = hmtx_per_master[(w, d)][g][0]
                target_adv = round((adv100 + xa100) * target_wdth_ratio)
                xa_val = target_adv - adv_cond
                if xa100 != 0:
                    xp_val = round(xa_val * (xp100 / xa100))
                else:
                    xp_val = round(xp100 * target_wdth_ratio)
            else:
                lsb100, rsb100, lsb70, rsb70 = sidebearings_by_glyph[g][w]
                dl100 = xp100
                dr100 = xa100 - xp100
                if dl100 < 0:
                    target_lsb70 = (lsb100 + dl100) * target_wdth_ratio
                    dl70 = min(0, round(target_lsb70 - lsb70))
                    dl70 = max(-round(max(0.0, lsb70)), dl70)
                elif dl100 > 0:
                    rl = min(1.0, max(0.0, lsb70) / lsb100) if lsb100 > 0.0 else 0.0
                    dl70 = round(dl100 * rl)
                else:
                    dl70 = 0
                if dr100 < 0:
                    target_rsb70 = (rsb100 + dr100) * target_wdth_ratio
                    dr70 = min(0, round(target_rsb70 - rsb70))
                    dr70 = max(-round(max(0.0, rsb70)), dr70)
                elif dr100 > 0:
                    rr = min(1.0, max(0.0, rsb70) / rsb100) if rsb100 > 0.0 else 0.0
                    dr70 = round(dr100 * rr)
                else:
                    dr70 = 0
                if xa100 <= 0 and dl70 + dr70 > 0:
                    if dl70 > 0:
                        dl70 = max(0, -dr70)
                    if dr70 > 0:
                        dr70 = max(0, -dl70)
                xp_val = dl70
                xa_val = dl70 + dr70
        else:
            xp_val = xp100
            xa_val = xa100
        vr = ValueRecord(5)
        vr.XPlacement = xp_val
        vr.XAdvance = xa_val
        st.Value.append(vr)
    st.ValueCount = len(st.Value)
    lkp.SubTable = [st]
    lkp.SubTableCount = 1
    return lkp


def _build_kern_lookup(
    subtables_data: list[_KernSubtable],
    tw: float,
    is_cond: bool,
    params: CondensationParams,
) -> ot.Lookup:
    lkp_kern = ot.Lookup()
    lkp_kern.LookupType = 9
    lkp_kern.LookupFlag = 0
    lkp_kern.SubTable = []
    for k_entry in subtables_data:
        ext = ot.ExtensionPos()
        ext.Format = 1
        ext.ExtensionLookupType = 2
        st = ot.PairPos()
        st.ValueFormat1 = 4
        st.ValueFormat2 = 0
        if isinstance(k_entry, _KernPairSubtable):
            st.Format = 1
            st.Coverage = ot.Coverage()
            st.Coverage.glyphs = [g1 for g1, _ in k_entry.pair_sets]
            st.PairSet = []
            for _, pvrs in k_entry.pair_sets:
                ps = ot.PairSet()
                ps.PairValueRecord = []
                for g2, (xa250, xa900), is_kana in pvrs:
                    xa100 = _lerp_round(xa250, xa900, tw)
                    scale = _kern_scale(params, is_kana, is_cond)
                    pvr = ot.PairValueRecord()
                    pvr.SecondGlyph = g2
                    vr1 = ValueRecord(4)
                    vr1.XAdvance = round(xa100 * scale)
                    pvr.Value1 = vr1
                    pvr.Value2 = None
                    ps.PairValueRecord.append(pvr)
                ps.PairValueCount = len(ps.PairValueRecord)
                st.PairSet.append(ps)
            st.PairSetCount = len(st.PairSet)
        else:
            st.Format = 2
            st.Coverage = ot.Coverage()
            st.Coverage.glyphs = list(k_entry.cov_glyphs)
            st.ClassDef1 = ot.ClassDef()
            st.ClassDef1.classDefs = dict(k_entry.class_def1)
            st.ClassDef2 = ot.ClassDef()
            st.ClassDef2.classDefs = dict(k_entry.class_def2)
            st.Class1Count = k_entry.class1_count
            st.Class2Count = k_entry.class2_count
            st.Class1Record = []
            for row in k_entry.matrix:
                c1r = ot.Class1Record()
                c1r.Class2Record = []
                for (xa250, xa900), is_kana in row:
                    xa100 = _lerp_round(xa250, xa900, tw)
                    scale = _kern_scale(params, is_kana, is_cond)
                    c2r = ot.Class2Record()
                    vr1 = ValueRecord(4)
                    vr1.XAdvance = round(xa100 * scale)
                    c2r.Value1 = vr1
                    c2r.Value2 = None
                    c1r.Class2Record.append(c2r)
                st.Class1Record.append(c1r)
        ext.ExtSubTable = st
        lkp_kern.SubTable.append(ext)
    lkp_kern.SubTableCount = len(lkp_kern.SubTable)
    return lkp_kern


def build_master_gpos_gdef(
    src_font: TTFont,
    glyph_order: list[str],
    cmap: dict[int, str],
    master_keys: list[MasterKey],
    avar_t: dict[float, float],
    style: StyleConfig,
    sidebearings_by_glyph: dict[str, dict[float, tuple[float, float, float, float]]],
    hmtx_per_master: dict[MasterKey, dict[str, tuple[int, int]]],
) -> dict[MasterKey, tuple[object, object]]:
    """
    Build static `(GDEF, GPOS)` table pairs for each of the 6 `(wght, wdth)` masters,
    resolving the 4 horizontal features (`halt`, `kern`, `mark`, `palt`) dynamically
    from `FeatureList`, filtering to `cmap`-mapped glyphs, scaling `kern`/`mark`
    at `wdth=70`, targeting `target_wdth_ratio`-scaled post-`palt` sidebearings
    without double-compressing already condensed glyphs, and adjusting `halt` at
    `wdth=70` from condensed `hmtx` advance widths to the proportional half-cell target.
    """
    feature_lookups = validate_upstream_gpos_gdef_structure(src_font)
    params = style.condensation
    mapped_set = set(glyph_order)
    g2id = {g: i for i, g in enumerate(glyph_order)}
    g2cp = {g: cp for cp, g in sorted(cmap.items(), reverse=True)}

    gdef_u = src_font["GDEF"].table
    gpos_u = src_font["GPOS"].table
    vs = gdef_u.VarStore

    mark_lookups_data: dict[int, tuple[int, list[_MarkItem], list[_BaseItem]]] = {}
    for li in feature_lookups["mark"]:
        st = getattr(
            gpos_u.LookupList.Lookup[li].SubTable[0],
            "ExtSubTable",
            gpos_u.LookupList.Lookup[li].SubTable[0],
        )
        m_items: list[_MarkItem] = [
            (
                g,
                mr.Class,
                _eval_varstore_endpoints(
                    vs, mr.MarkAnchor, "XCoordinate", "XDeviceTable"
                ),
                _eval_varstore_endpoints(
                    vs, mr.MarkAnchor, "YCoordinate", "YDeviceTable"
                ),
            )
            for g, mr in zip(
                st.MarkCoverage.glyphs, st.MarkArray.MarkRecord, strict=True
            )
            if g in mapped_set
        ]
        m_items.sort(key=lambda x: g2id[x[0]])
        b_items: list[_BaseItem] = []
        for g, br in zip(st.BaseCoverage.glyphs, st.BaseArray.BaseRecord, strict=True):
            if g not in mapped_set:
                continue
            anchors = [
                (
                    _eval_varstore_endpoints(vs, anc, "XCoordinate", "XDeviceTable"),
                    _eval_varstore_endpoints(vs, anc, "YCoordinate", "YDeviceTable"),
                )
                for anc in br.BaseAnchor
            ]
            b_items.append((g, anchors))
        b_items.sort(key=lambda x: g2id[x[0]])
        mark_lookups_data[li] = (st.ClassCount, m_items, b_items)

    single_lookups_data: dict[int, list[_SingleItem]] = {}
    for li in (*feature_lookups["halt"], *feature_lookups["palt"]):
        records: dict[str, tuple[_Endpoints, _Endpoints]] = {}
        for st in gpos_u.LookupList.Lookup[li].SubTable:
            rst = getattr(st, "ExtSubTable", st)
            if rst.Format == 2:
                pairs = zip(rst.Coverage.glyphs, rst.Value, strict=True)
            else:
                pairs = ((g, rst.Value) for g in rst.Coverage.glyphs)
            for g, vr in pairs:
                if g in mapped_set and g not in records:
                    records[g] = (
                        _eval_varstore_endpoints(vs, vr, "XPlacement", "XPlaDevice"),
                        _eval_varstore_endpoints(vs, vr, "XAdvance", "XAdvDevice"),
                    )
        single_lookups_data[li] = sorted(records.items(), key=lambda x: g2id[x[0]])

    kern_lookups_data: dict[int, list[_KernSubtable]] = {}
    for li in feature_lookups["kern"]:
        subtables_data: list[_KernSubtable] = []
        for st in gpos_u.LookupList.Lookup[li].SubTable:
            rst = getattr(st, "ExtSubTable", st)
            if rst.Format == 1:
                pair_sets: list[tuple[str, list[_KernPairRecord]]] = []
                for g1, pset in zip(rst.Coverage.glyphs, rst.PairSet, strict=True):
                    if g1 not in mapped_set:
                        continue
                    pvrs: list[_KernPairRecord] = []
                    for pvr in pset.PairValueRecord:
                        g2 = pvr.SecondGlyph
                        if g2 not in mapped_set:
                            continue
                        xa = _eval_varstore_endpoints(
                            vs, pvr.Value1, "XAdvance", "XAdvDevice"
                        )
                        is_kana_pair = is_fullwidth_kana(
                            g2cp.get(g1, 0)
                        ) or is_fullwidth_kana(g2cp.get(g2, 0))
                        pvrs.append((g2, xa, is_kana_pair))
                    if pvrs:
                        pvrs.sort(key=lambda x: g2id[x[0]])
                        pair_sets.append((g1, pvrs))
                pair_sets.sort(key=lambda x: g2id[x[0]])
                subtables_data.append(_KernPairSubtable(pair_sets=pair_sets))
            elif rst.Format == 2:
                cov_glyphs = sorted(
                    [g for g in rst.Coverage.glyphs if g in mapped_set],
                    key=lambda g: g2id[g],
                )
                cdef1 = {
                    g: c for g, c in rst.ClassDef1.classDefs.items() if g in mapped_set
                }
                cdef2 = {
                    g: c for g, c in rst.ClassDef2.classDefs.items() if g in mapped_set
                }
                c1_kana = {
                    cdef1.get(g, 0)
                    for g in cov_glyphs
                    if is_fullwidth_kana(g2cp.get(g, 0))
                }
                c2_kana = {
                    c for g, c in cdef2.items() if is_fullwidth_kana(g2cp.get(g, 0))
                }
                matrix = [
                    [
                        (
                            _eval_varstore_endpoints(
                                vs, r2.Value1, "XAdvance", "XAdvDevice"
                            ),
                            c1 in c1_kana or c2 in c2_kana,
                        )
                        for c2, r2 in enumerate(r1.Class2Record)
                    ]
                    for c1, r1 in enumerate(rst.Class1Record)
                ]
                subtables_data.append(
                    _KernClassSubtable(
                        cov_glyphs=cov_glyphs,
                        class_def1=cdef1,
                        class_def2=cdef2,
                        class1_count=rst.Class1Count,
                        class2_count=rst.Class2Count,
                        matrix=matrix,
                    )
                )
        kern_lookups_data[li] = subtables_data

    owner_by_lookup = {li: tag for tag, lis in feature_lookups.items() for li in lis}
    appended_lookup_order = sorted(owner_by_lookup)
    horizontal_lookup_map = {
        old_li: new_li for new_li, old_li in enumerate(appended_lookup_order)
    }

    old_to_new_feat: dict[int, int] = {}
    new_feat_records = []
    for old_idx, fr in enumerate(gpos_u.FeatureList.FeatureRecord):
        if fr.FeatureTag in HORIZONTAL_GPOS_FEATURES:
            new_idx = len(new_feat_records)
            old_to_new_feat[old_idx] = new_idx
            new_fr = ot.FeatureRecord()
            new_fr.FeatureTag = fr.FeatureTag
            new_fr.Feature = ot.Feature()
            new_fr.Feature.FeatureParams = None
            new_fr.Feature.LookupListIndex = [
                horizontal_lookup_map[li]
                for li in fr.Feature.LookupListIndex
                if li in horizontal_lookup_map
            ]
            new_fr.Feature.LookupCount = len(new_fr.Feature.LookupListIndex)
            new_feat_records.append(new_fr)

    script_list = copy.deepcopy(gpos_u.ScriptList)
    for sr in script_list.ScriptRecord:
        if sr.Script.DefaultLangSys:
            dls = sr.Script.DefaultLangSys
            dls.FeatureIndex = [
                old_to_new_feat[i] for i in dls.FeatureIndex if i in old_to_new_feat
            ]
            dls.FeatureCount = len(dls.FeatureIndex)
        for lsr in sr.Script.LangSysRecord:
            ls = lsr.LangSys
            ls.FeatureIndex = [
                old_to_new_feat[i] for i in ls.FeatureIndex if i in old_to_new_feat
            ]
            ls.FeatureCount = len(ls.FeatureIndex)

    gdef_class_defs = {
        g: c
        for g, c in (
            gdef_u.GlyphClassDef.classDefs.items() if gdef_u.GlyphClassDef else ()
        )
        if g in mapped_set
    }

    result: dict[MasterKey, tuple[object, object]] = {}
    for w, d in master_keys:
        tw = avar_t[w]
        is_cond = d < 100.0

        gdef_tbl = newTable("GDEF")
        gdef_ot = ot.GDEF()
        gdef_ot.Version = 0x00010000
        gdef_ot.GlyphClassDef = ot.GlyphClassDef()
        gdef_ot.GlyphClassDef.classDefs = dict(gdef_class_defs)
        gdef_ot.AttachList = None
        gdef_ot.LigCaretList = None
        gdef_ot.MarkAttachClassDef = None
        gdef_ot.MarkGlyphSetsDef = None
        gdef_tbl.table = gdef_ot

        gpos_tbl = newTable("GPOS")
        gpos_ot = ot.GPOS()
        gpos_ot.Version = 0x00010000
        gpos_ot.ScriptList = copy.deepcopy(script_list)
        gpos_ot.FeatureList = ot.FeatureList()
        gpos_ot.FeatureList.FeatureRecord = copy.deepcopy(new_feat_records)
        gpos_ot.FeatureList.FeatureCount = len(new_feat_records)

        lookups = []
        for old_li in appended_lookup_order:
            tag = owner_by_lookup[old_li]
            if tag == "mark":
                class_cnt, m_items, b_items = mark_lookups_data[old_li]
                lookups.append(
                    _build_mark_lookup(
                        class_cnt,
                        m_items,
                        b_items,
                        tw,
                        is_cond,
                        params.target_wdth_ratio,
                    )
                )
            elif tag == "halt":
                lookups.append(
                    _build_single_lookup(
                        single_lookups_data[old_li],
                        is_halt=True,
                        tw=tw,
                        is_cond=is_cond,
                        w=w,
                        d=d,
                        target_wdth_ratio=params.target_wdth_ratio,
                        sidebearings_by_glyph=sidebearings_by_glyph,
                        hmtx_per_master=hmtx_per_master,
                    )
                )
            elif tag == "kern":
                lookups.append(
                    _build_kern_lookup(kern_lookups_data[old_li], tw, is_cond, params)
                )
            elif tag == "palt":
                lookups.append(
                    _build_single_lookup(
                        single_lookups_data[old_li],
                        is_halt=False,
                        tw=tw,
                        is_cond=is_cond,
                        w=w,
                        d=d,
                        target_wdth_ratio=params.target_wdth_ratio,
                        sidebearings_by_glyph=sidebearings_by_glyph,
                        hmtx_per_master=hmtx_per_master,
                    )
                )

        gpos_ot.LookupList = ot.LookupList()
        gpos_ot.LookupList.Lookup = lookups
        gpos_ot.LookupList.LookupCount = len(lookups)
        gpos_tbl.table = gpos_ot

        result[(w, d)] = (gdef_tbl, gpos_tbl)
    return result
