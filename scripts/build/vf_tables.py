"""
OpenType Variable Font table configuration, upstream source preparation, and DesignSpace assembly.

Provides:
- Upstream cmap UVS base character patching and working font preparation (`patch_unmapped_uvs_base_chars`, `prepare_working_font`)
- Upstream CFF2/fvar/avar structural validation (`validate_upstream_vf_structure`, `get_upstream_wght_avar_segments`)
- 400-centered `avar` remapping (`configure_avar_table`)
- `STAT`, `OS/2`, `head`, and localized `name` table setup (`configure_stat_and_names`)
- TrueType master TTFont and 2-axis DesignSpace assembly (`assemble_master_ttfonts`, `build_designspace`)
"""

import copy
import sys
import time
from pathlib import Path

import numpy as np
from fontTools.designspaceLib import (
    AxisDescriptor,
    DesignSpaceDocument,
    InstanceDescriptor,
    SourceDescriptor,
)
from fontTools.misc.fixedTools import floatToFixedToFloat
from fontTools.otlLib.builder import buildStatTable
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables import otTables as ot
from fontTools.ttLib.tables.otBase import ValueRecord

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.build.vf_synthesis import (
    eval_avar_wght,
    is_fullwidth_kana,
)
from scripts.config import (
    FONT_VERSION,
    OFL_LICENSE_DESCRIPTION,
    OFL_LICENSE_URL,
    VF_MASTER_WEIGHTS,
    VF_MASTER_WIDTHS,
    VF_NAMED_WEIGHTS,
    VF_NAMED_WIDTHS,
    WEIGHT_META,
    WIDTH_META,
    MasterKey,
    RegionConfig,
    StyleConfig,
)

HORIZONTAL_GPOS_FEATURES: frozenset[str] = frozenset({"halt", "kern", "mark", "palt"})


def patch_unmapped_uvs_base_chars(font: TTFont) -> dict[int, str]:
    """
    Restore base codepoints that exist in `cmap` Format 14 (Variation Sequences)
    with an explicit glyph name but were accidentally omitted from the standard
    Format 4 / Format 12 Unicode `cmap` subtables in upstream Source Han releases
    (notably U+553E '唾' -> glyph03714 in SourceHanSansJP-VF.otf v2.005).
    """
    best_cmap = dict(font.getBestCmap())
    for table in font["cmap"].tables:
        if table.format == 14:
            for _, records in sorted(table.uvsDict.items()):
                for cp, gname in records:
                    if cp not in best_cmap and gname is not None:
                        best_cmap[cp] = gname
                        for subtable in font["cmap"].tables:
                            if subtable.format == 12 or (
                                subtable.format == 4 and cp <= 0xFFFF
                            ):
                                subtable.cmap[cp] = gname
    return best_cmap


def prepare_working_font(source_path: Path) -> TTFont:
    t0 = time.time()
    font = TTFont(source_path)
    best_cmap = patch_unmapped_uvs_base_chars(font)
    for tbl in ("BASE", "GSUB", "VORG", "vhea", "vmtx", "VVAR"):
        if tbl in font:
            del font[tbl]
    font["cmap"].tables = [t for t in font["cmap"].tables if t.format in (4, 12)]
    glyph_count = len(set(best_cmap.values()) | {".notdef"})
    print(
        f"[1/3] Prepared {source_path.name}: {len(best_cmap)} chars, "
        f"{glyph_count} glyphs in {time.time() - t0:.2f}s"
    )
    return font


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


def _validate_upstream_gpos_gdef_structure(font: TTFont) -> dict[str, list[int]]:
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


def get_upstream_wght_avar_segments(font: TTFont) -> dict[float, float]:
    """Return non-empty `wght` segments from the upstream `avar` table, or raise ValueError."""
    if "avar" not in font:
        raise ValueError("Upstream font is missing 'avar' table.")
    wght_segments = dict(font["avar"].segments.get("wght", {}))
    if not wght_segments:
        raise ValueError("Upstream 'avar' table is missing 'wght' segments.")
    if not any(k >= 0.0 for k in wght_segments):
        raise ValueError("Upstream 'avar' table has no non-negative 'wght' segments.")
    return wght_segments


def validate_upstream_vf_structure(font: TTFont) -> None:
    """
    Assert that the upstream Source Han Variable OTF satisfies the structural
    assumptions required for 2-master linear centerline extraction, 400-centered
    avar remapping, and horizontal GPOS/GDEF synthesis:
    - `fvar` has `wght` with (minValue, defaultValue, maxValue) == (250.0, 250.0, 900.0)
    - `avar` has non-empty `wght` segments
    - `CFF2` VarStore has a single linear region [(0.0, 1.0, 1.0)]
    - `GDEF` and `GPOS` match the expected horizontal feature lookup layout and VarStore structure
    """
    if "fvar" not in font:
        raise ValueError("Upstream font is missing 'fvar' table.")
    wght_axes = [a for a in font["fvar"].axes if a.axisTag == "wght"]
    if len(wght_axes) != 1:
        raise ValueError(
            f"Expected 1 'wght' axis in upstream fvar, found {len(wght_axes)}."
        )
    ax = wght_axes[0]
    if (ax.minValue, ax.defaultValue, ax.maxValue) != (250.0, 250.0, 900.0):
        raise ValueError(
            f"Unexpected upstream wght axis bounds: "
            f"({ax.minValue}, {ax.defaultValue}, {ax.maxValue}) != (250.0, 250.0, 900.0)"
        )
    get_upstream_wght_avar_segments(font)
    if "CFF2" not in font:
        raise ValueError("Upstream font is missing 'CFF2' table.")
    vs = font["CFF2"].cff.topDictIndex[0].VarStore.otVarStore
    regions = [
        [(r.StartCoord, r.PeakCoord, r.EndCoord) for r in reg.VarRegionAxis]
        for reg in vs.VarRegionList.Region
    ]
    if regions != [[(0.0, 1.0, 1.0)]]:
        raise ValueError(
            f"Expected single linear CFF2 VarStore region [[(0.0, 1.0, 1.0)]], found {regions}."
        )
    if "GDEF" in font or "GPOS" in font:
        _validate_upstream_gpos_gdef_structure(font)


def configure_avar_table(vf: TTFont, wght_segments: dict[float, float]) -> None:
    """
    Remap the upstream Source Han `avar` weight curve (defined over [250 -> 0.0, 900 -> 1.0])
    into GenSou Fonts' 400-centered designspace ([250 -> -1.0, 400 -> 0.0, 900 -> +1.0])
    so intermediate weights (300, 350, 500, 600, 700) match upstream stem weights identically.
    """
    if not wght_segments:
        raise ValueError("Upstream 'avar' table is missing 'wght' segments.")
    t400 = eval_avar_wght(wght_segments, 400.0)
    if not (0.0 < t400 < 1.0):
        raise ValueError(f"Invalid t400={t400} evaluated from upstream avar segments.")

    wght_segs: dict[float, float] = {-1.0: -1.0, 0.0: 0.0, 1.0: 1.0}
    for u_src, t_adobe in sorted(wght_segments.items()):
        if u_src < 0.0:
            continue
        w = round(250.0 + u_src * 650.0)
        if abs(w - 400.0) < 1e-4:
            u_in = 0.0
            u_out = 0.0
        elif w < 400.0:
            u_in = (w - 400.0) / (400.0 - 250.0)
            u_out = (t_adobe / t400) - 1.0
        else:
            u_in = (w - 400.0) / (900.0 - 400.0)
            u_out = (t_adobe - t400) / (1.0 - t400)
        u_in_f = floatToFixedToFloat(float(np.clip(u_in, -1.0, 1.0)), 14)
        u_out_f = floatToFixedToFloat(float(np.clip(u_out, -1.0, 1.0)), 14)
        wght_segs[u_in_f] = u_out_f

    avar_tbl = newTable("avar")
    avar_tbl.segments = {
        "wght": wght_segs,
        "wdth": {-1.0: -1.0, 0.0: 0.0, 1.0: 1.0},
    }
    vf["avar"] = avar_tbl


def configure_stat_and_names(
    vf: TTFont,
    region: RegionConfig,
    style: StyleConfig,
) -> None:
    family_en, family_ps, family_local = style.family_names(region)

    wght_stat_values = []
    for w in VF_NAMED_WEIGHTS:
        w_en, _, _, _ = WEIGHT_META[w]
        entry: dict[str, object] = {"value": w, "name": w_en}
        if w == 400:
            entry["flags"] = 0x2
            entry["linkedValue"] = 700
        wght_stat_values.append(entry)

    wdth_stat_values = []
    for d in VF_NAMED_WIDTHS:
        d_en, _, _ = WIDTH_META[d]
        entry = {"value": d, "name": d_en}
        if d == 100:
            entry["flags"] = 0x2
        wdth_stat_values.append(entry)

    stat_axes = [
        {"tag": "wght", "name": "Weight", "ordering": 0, "values": wght_stat_values},
        {"tag": "wdth", "name": "Width", "ordering": 1, "values": wdth_stat_values},
    ]
    buildStatTable(vf, stat_axes, macNames=False)

    if "head" in vf:
        vf["head"].fontRevision = float(FONT_VERSION)

    if "OS/2" in vf:
        os2 = vf["OS/2"]
        os2.achVendID = "GNSO"
        os2.usWeightClass = 400
        os2.usWidthClass = 5
        os2.fsSelection = (os2.fsSelection & ~((1 << 5) | (1 << 6))) | (1 << 6)
        os2.panose.bWeight = 5
        os2.recalcAvgCharWidth(vf)

    name_tbl = vf["name"]

    en_lang = 0x0409
    local_lang = region.lang_id
    ps_vf_name = f"{family_ps}-VF"

    name_tbl.setName(style.copyright_notice(region), 0, 3, 1, en_lang)
    for nid in (1, 4, 16):
        name_tbl.setName(family_en, nid, 3, 1, en_lang)
        name_tbl.setName(family_local, nid, 3, 1, local_lang)
    for nid in (2, 17):
        name_tbl.setName("Regular", nid, 3, 1, en_lang)
        name_tbl.setName("Regular", nid, 3, 1, local_lang)
    name_tbl.setName(f"{FONT_VERSION};{ps_vf_name}", 3, 3, 1, en_lang)
    name_tbl.setName(style.version_string(region), 5, 3, 1, en_lang)
    name_tbl.setName(ps_vf_name, 6, 3, 1, en_lang)
    name_tbl.setName(OFL_LICENSE_DESCRIPTION, 13, 3, 1, en_lang)
    name_tbl.setName(OFL_LICENSE_URL, 14, 3, 1, en_lang)
    name_tbl.setName(family_ps, 25, 3, 1, en_lang)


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
    from `FeatureList`, filtering to `cmap`-mapped glyphs, scaling `palt`/`kern`/`mark`
    at `wdth=70` by condensed sidebearing/width ratios, and adjusting `halt` at `wdth=70`
    from condensed `hmtx` advance widths to the proportional half-cell target.
    """
    feature_lookups = _validate_upstream_gpos_gdef_structure(src_font)
    params = style.condensation
    mapped_set = set(glyph_order)
    g2id = {g: i for i, g in enumerate(glyph_order)}
    g2cp = {g: cp for cp, g in sorted(cmap.items(), reverse=True)}

    gdef_u = src_font["GDEF"].table
    gpos_u = src_font["GPOS"].table
    vs = gdef_u.VarStore

    def eval_vr(vr: object, val_attr: str, dev_attr: str) -> tuple[int, int]:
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

    mark_lookups_data: dict[int, tuple[int, list, list]] = {}
    for li in feature_lookups["mark"]:
        st = getattr(
            gpos_u.LookupList.Lookup[li].SubTable[0],
            "ExtSubTable",
            gpos_u.LookupList.Lookup[li].SubTable[0],
        )
        m_items = [
            (
                g,
                mr.Class,
                eval_vr(mr.MarkAnchor, "XCoordinate", "XDeviceTable"),
                eval_vr(mr.MarkAnchor, "YCoordinate", "YDeviceTable"),
            )
            for g, mr in zip(
                st.MarkCoverage.glyphs, st.MarkArray.MarkRecord, strict=True
            )
            if g in mapped_set
        ]
        m_items.sort(key=lambda x: g2id[x[0]])
        b_items = []
        for g, br in zip(st.BaseCoverage.glyphs, st.BaseArray.BaseRecord, strict=True):
            if g not in mapped_set:
                continue
            anchors = [
                (
                    eval_vr(anc, "XCoordinate", "XDeviceTable"),
                    eval_vr(anc, "YCoordinate", "YDeviceTable"),
                )
                for anc in br.BaseAnchor
            ]
            b_items.append((g, anchors))
        b_items.sort(key=lambda x: g2id[x[0]])
        mark_lookups_data[li] = (st.ClassCount, m_items, b_items)

    single_lookups_data: dict[int, list] = {}
    for li in (*feature_lookups["halt"], *feature_lookups["palt"]):
        records: dict[str, tuple[tuple[int, int], tuple[int, int]]] = {}
        for st in gpos_u.LookupList.Lookup[li].SubTable:
            rst = getattr(st, "ExtSubTable", st)
            if rst.Format == 2:
                pairs = zip(rst.Coverage.glyphs, rst.Value, strict=True)
            else:
                pairs = ((g, rst.Value) for g in rst.Coverage.glyphs)
            for g, vr in pairs:
                if g in mapped_set and g not in records:
                    records[g] = (
                        eval_vr(vr, "XPlacement", "XPlaDevice"),
                        eval_vr(vr, "XAdvance", "XAdvDevice"),
                    )
        single_lookups_data[li] = sorted(records.items(), key=lambda x: g2id[x[0]])

    kern_lookups_data: dict[int, list] = {}
    for li in feature_lookups["kern"]:
        subtables_data = []
        for st in gpos_u.LookupList.Lookup[li].SubTable:
            rst = getattr(st, "ExtSubTable", st)
            if rst.Format == 1:
                pair_sets = []
                for g1, pset in zip(rst.Coverage.glyphs, rst.PairSet, strict=True):
                    if g1 not in mapped_set:
                        continue
                    pvrs = []
                    for pvr in pset.PairValueRecord:
                        g2 = pvr.SecondGlyph
                        if g2 not in mapped_set:
                            continue
                        xa = eval_vr(pvr.Value1, "XAdvance", "XAdvDevice")
                        is_kana_pair = is_fullwidth_kana(
                            g2cp.get(g1, 0)
                        ) or is_fullwidth_kana(g2cp.get(g2, 0))
                        pvrs.append((g2, xa, is_kana_pair))
                    if pvrs:
                        pvrs.sort(key=lambda x: g2id[x[0]])
                        pair_sets.append((g1, pvrs))
                pair_sets.sort(key=lambda x: g2id[x[0]])
                subtables_data.append((1, pair_sets))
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
                            eval_vr(r2.Value1, "XAdvance", "XAdvDevice"),
                            c1 in c1_kana or c2 in c2_kana,
                        )
                        for c2, r2 in enumerate(r1.Class2Record)
                    ]
                    for c1, r1 in enumerate(rst.Class1Record)
                ]
                subtables_data.append(
                    (
                        2,
                        cov_glyphs,
                        cdef1,
                        cdef2,
                        rst.Class1Count,
                        rst.Class2Count,
                        matrix,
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

    def _lerp_round(x250: int, x900: int, tw: float) -> int:
        return round(x250 + tw * (x900 - x250))

    def _kern_scale(is_kana: bool, is_cond: bool) -> float:
        if not is_cond:
            return 1.0
        return params.kana_sb_scale if is_kana else params.prop_sb_scale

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

        def make_mark_lookup(
            class_cnt: int,
            m_items: list,
            b_items: list,
            tw: float = tw,
            is_cond: bool = is_cond,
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
                anc.XCoordinate = (
                    round(mx * params.target_wdth_ratio) if is_cond else int(mx)
                )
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
                    anc.XCoordinate = (
                        round(bx * params.target_wdth_ratio) if is_cond else int(bx)
                    )
                    anc.YCoordinate = int(by)
                    br.BaseAnchor.append(anc)
                st.BaseArray.BaseRecord.append(br)
            st.BaseArray.BaseCount = len(st.BaseArray.BaseRecord)
            lkp.SubTable = [st]
            lkp.SubTableCount = 1
            return lkp

        def make_single_lookup(
            items: list,
            *,
            is_halt: bool,
            tw: float = tw,
            is_cond: bool = is_cond,
            w: float = w,
            d: float = d,
        ) -> ot.Lookup:
            lkp = ot.Lookup()
            lkp.LookupType = 1
            lkp.LookupFlag = 0
            st = ot.SinglePos()
            st.Format = 2
            st.ValueFormat = 5  # XPlacement (1) | XAdvance (4)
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
                        target_adv = round((adv100 + xa100) * params.target_wdth_ratio)
                        xa_val = target_adv - adv_cond
                        if xa100 != 0:
                            xp_val = round(xa_val * (xp100 / xa100))
                        else:
                            xp_val = round(xp100 * params.target_wdth_ratio)
                    else:
                        lsb100, rsb100, lsb70, rsb70 = sidebearings_by_glyph[g][w]
                        rl = min(1.0, max(0.0, lsb70) / lsb100) if lsb100 > 0.0 else 0.0
                        rr = min(1.0, max(0.0, rsb70) / rsb100) if rsb100 > 0.0 else 0.0
                        dl100 = xp100
                        dr100 = xa100 - xp100
                        dl70 = round(dl100 * rl)
                        dr70 = round(dr100 * rr)
                        if dl100 < 0:
                            dl70 = max(-round(max(0.0, lsb70)), dl70)
                        if dr100 < 0:
                            dr70 = max(-round(max(0.0, rsb70)), dr70)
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

        def make_kern_lookup(
            subtables_data: list,
            tw: float = tw,
            is_cond: bool = is_cond,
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
                if k_entry[0] == 1:
                    _, pair_sets = k_entry
                    st.Format = 1
                    st.Coverage = ot.Coverage()
                    st.Coverage.glyphs = [g1 for g1, _ in pair_sets]
                    st.PairSet = []
                    for _, pvrs in pair_sets:
                        ps = ot.PairSet()
                        ps.PairValueRecord = []
                        for g2, (xa250, xa900), is_kana in pvrs:
                            xa100 = _lerp_round(xa250, xa900, tw)
                            scale = _kern_scale(is_kana, is_cond)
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
                    _, cov_glyphs, cdef1, cdef2, c1_cnt, c2_cnt, matrix = k_entry
                    st.Format = 2
                    st.Coverage = ot.Coverage()
                    st.Coverage.glyphs = list(cov_glyphs)
                    st.ClassDef1 = ot.ClassDef()
                    st.ClassDef1.classDefs = dict(cdef1)
                    st.ClassDef2 = ot.ClassDef()
                    st.ClassDef2.classDefs = dict(cdef2)
                    st.Class1Count = c1_cnt
                    st.Class2Count = c2_cnt
                    st.Class1Record = []
                    for row in matrix:
                        c1r = ot.Class1Record()
                        c1r.Class2Record = []
                        for (xa250, xa900), is_kana in row:
                            xa100 = _lerp_round(xa250, xa900, tw)
                            scale = _kern_scale(is_kana, is_cond)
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

        lookups = []
        for old_li in appended_lookup_order:
            tag = owner_by_lookup[old_li]
            if tag == "mark":
                class_cnt, m_items, b_items = mark_lookups_data[old_li]
                lookups.append(make_mark_lookup(class_cnt, m_items, b_items))
            elif tag == "halt":
                lookups.append(
                    make_single_lookup(single_lookups_data[old_li], is_halt=True)
                )
            elif tag == "kern":
                lookups.append(make_kern_lookup(kern_lookups_data[old_li]))
            elif tag == "palt":
                lookups.append(
                    make_single_lookup(single_lookups_data[old_li], is_halt=False)
                )

        gpos_ot.LookupList = ot.LookupList()
        gpos_ot.LookupList.Lookup = lookups
        gpos_ot.LookupList.LookupCount = len(lookups)
        gpos_tbl.table = gpos_ot

        result[(w, d)] = (gdef_tbl, gpos_tbl)
    return result


def assemble_master_ttfonts(
    template_f: TTFont,
    glyph_order: list[str],
    master_keys: list[MasterKey],
    hmtx_per_master: dict[MasterKey, dict[str, tuple[int, int]]],
    style: StyleConfig | None = None,
    sidebearings_by_glyph: (
        dict[str, dict[float, tuple[float, float, float, float]]] | None
    ) = None,
) -> dict[MasterKey, TTFont]:
    """Assemble the 6 TrueType master TTFont objects from synthesized hmtx dictionaries."""
    gpos_gdef_per_master: dict[MasterKey, tuple[object, object]] | None = None
    if style is not None and "GPOS" in template_f and "GDEF" in template_f:
        if sidebearings_by_glyph is None:
            raise ValueError(
                "sidebearings_by_glyph is required when synthesizing GPOS/GDEF masters."
            )
        wght_segs = get_upstream_wght_avar_segments(template_f)
        avar_t = {w: eval_avar_wght(wght_segs, w) for w in VF_MASTER_WEIGHTS}
        gpos_gdef_per_master = build_master_gpos_gdef(
            template_f,
            glyph_order,
            dict(template_f.getBestCmap()),
            master_keys,
            avar_t,
            style,
            sidebearings_by_glyph,
            hmtx_per_master,
        )

    for tbl in ("CFF2", "fvar", "avar", "HVAR", "STAT", "GDEF", "GPOS"):
        if tbl in template_f:
            del template_f[tbl]
    template_f.setGlyphOrder(glyph_order)
    template_f["hmtx"] = newTable("hmtx")
    template_f["name"].names = []
    template_f["name"].setName("Regular", 2, 3, 1, 0x0409)
    template_f.sfntVersion = "\x00\x01\x00\x00"

    maxp = newTable("maxp")
    maxp.tableVersion = 0x00010000
    maxp.numGlyphs = len(glyph_order)
    maxp.maxZones = 1
    maxp.maxTwilightPoints = 0
    maxp.maxStorage = 0
    maxp.maxFunctionDefs = 0
    maxp.maxInstructionDefs = 0
    maxp.maxStackElements = 0
    maxp.maxSizeOfInstructions = 0
    maxp.maxComponentElements = 0
    maxp.maxComponentDepth = 0
    template_f["maxp"] = maxp
    template_f["post"].formatType = 3.0

    master_ttfonts: dict[MasterKey, TTFont] = {}
    for k in master_keys:
        base_f = copy.deepcopy(template_f)
        glyf_tbl = newTable("glyf")
        glyf_tbl.glyphs = {}
        glyf_tbl.glyphOrder = glyph_order
        base_f["glyf"] = glyf_tbl
        base_f["loca"] = newTable("loca")
        if k == (400.0, 100.0):
            gasp = newTable("gasp")
            gasp.version = 1
            gasp.gaspRange = {0xFFFF: 0x000F}
            base_f["gasp"] = gasp
        base_f["hmtx"].metrics = hmtx_per_master[k]
        if gpos_gdef_per_master is not None:
            base_f["GDEF"], base_f["GPOS"] = gpos_gdef_per_master[k]
        if "OS/2" in base_f:
            scale_d = k[1] / 100.0
            base_f["OS/2"].ySubscriptXSize = round(
                base_f["OS/2"].ySubscriptXSize * scale_d
            )
            base_f["OS/2"].ySuperscriptXSize = round(
                base_f["OS/2"].ySuperscriptXSize * scale_d
            )
        master_ttfonts[k] = base_f
    return master_ttfonts


def build_designspace(
    master_keys: list[MasterKey],
    master_ttfonts: dict[MasterKey, TTFont],
    region: RegionConfig,
    style: StyleConfig,
) -> DesignSpaceDocument:
    """Create the 2-axis (wght x wdth) DesignSpaceDocument with sources and named instances."""
    ds = DesignSpaceDocument()

    ax_wght = AxisDescriptor()
    ax_wght.tag = "wght"
    ax_wght.name = "Weight"
    ax_wght.minimum = min(VF_MASTER_WEIGHTS)
    ax_wght.default = 400.0
    ax_wght.maximum = max(VF_MASTER_WEIGHTS)
    ds.addAxis(ax_wght)

    ax_wdth = AxisDescriptor()
    ax_wdth.tag = "wdth"
    ax_wdth.name = "Width"
    ax_wdth.minimum = min(VF_MASTER_WIDTHS)
    ax_wdth.default = 100.0
    ax_wdth.maximum = max(VF_MASTER_WIDTHS)
    ds.addAxis(ax_wdth)

    for k in master_keys:
        w, d = k
        src = SourceDescriptor()
        src.font = master_ttfonts[k]
        src.location = {"Weight": w, "Width": d}
        if w == 400.0 and d == 100.0:
            src.copyLib = True
            src.copyInfo = True
            src.copyGroups = True
            src.copyFeatures = True
        ds.addSource(src)

    family_en, family_ps, _ = style.family_names(region)
    for d_int in reversed(VF_NAMED_WIDTHS):
        d_en, d_ps_short, _ = WIDTH_META[d_int]
        d_label = "" if d_int == 100 else f"{d_en} "
        d_ps = "" if d_int == 100 else d_ps_short
        for w_int in VF_NAMED_WEIGHTS:
            w_en, w_ps, _, _ = WEIGHT_META[w_int]
            inst = InstanceDescriptor()
            inst.familyName = family_en
            inst.styleName = f"{d_label}{w_en}".strip()
            inst.postScriptFontName = f"{family_ps}{d_ps}-{w_ps}"
            inst.location = {"Weight": float(w_int), "Width": float(d_int)}
            ds.addInstance(inst)

    return ds
