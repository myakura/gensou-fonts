#!/usr/bin/env python3
"""
OpenType Variable Font table configuration, upstream source preparation, and DesignSpace assembly.

Provides:
- Upstream cmap UVS base character patching and working font preparation (`patch_unmapped_uvs_base_chars`, `prepare_working_font`)
- Upstream CFF2/fvar structural validation (`validate_upstream_vf_structure`)
- 400-centered `avar` remapping (`configure_avar_table`)
- `STAT`, `OS/2`, `head`, and localized `name` table setup (`configure_stat_and_names`)
- TrueType master TTFont and 2-axis DesignSpace assembly (`assemble_master_ttfonts`, `build_designspace`)
"""

import copy
from pathlib import Path
import sys
import time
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import (
    FONT_VERSION,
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
from vf_synthesis import eval_avar_wght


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
                            if subtable.format == 12 or (subtable.format == 4 and cp <= 0xFFFF):
                                subtable.cmap[cp] = gname
    return best_cmap


def prepare_working_font(source_path: Path) -> TTFont:
    t0 = time.time()
    font = TTFont(source_path)
    best_cmap = patch_unmapped_uvs_base_chars(font)
    for tbl in ("BASE", "GPOS", "GSUB", "GDEF", "VORG", "vhea", "vmtx", "VVAR"):
        if tbl in font:
            del font[tbl]
    font["cmap"].tables = [t for t in font["cmap"].tables if t.format in (4, 12)]
    glyph_count = len(set(best_cmap.values()) | {".notdef"})
    print(
        f"[1/3] Prepared {source_path.name}: {len(best_cmap)} chars, "
        f"{glyph_count} glyphs in {time.time() - t0:.2f}s"
    )
    return font


def validate_upstream_vf_structure(font: TTFont) -> None:
    """
    Assert that the upstream Source Han Variable OTF satisfies the structural
    assumptions required for 2-master linear centerline extraction and 400-centered
    avar remapping:
    - `fvar` has `wght` with (minValue, defaultValue, maxValue) == (250.0, 250.0, 900.0)
    - `CFF2` VarStore has a single linear region [(0.0, 1.0, 1.0)]
    """
    if "fvar" not in font:
        raise ValueError("Upstream font is missing 'fvar' table.")
    wght_axes = [a for a in font["fvar"].axes if a.axisTag == "wght"]
    if len(wght_axes) != 1:
        raise ValueError(f"Expected 1 'wght' axis in upstream fvar, found {len(wght_axes)}.")
    ax = wght_axes[0]
    if (ax.minValue, ax.defaultValue, ax.maxValue) != (250.0, 250.0, 900.0):
        raise ValueError(
            f"Unexpected upstream wght axis bounds: "
            f"({ax.minValue}, {ax.defaultValue}, {ax.maxValue}) != (250.0, 250.0, 900.0)"
        )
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


def configure_avar_table(vf: TTFont, wght_segments: dict[float, float]) -> None:
    """
    Remap the upstream Source Han `avar` weight curve (defined over [250 -> 0.0, 900 -> 1.0])
    into GenSou Font's 400-centered designspace ([250 -> -1.0, 400 -> 0.0, 900 -> +1.0])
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
        dict(tag="wght", name="Weight", ordering=0, values=wght_stat_values),
        dict(tag="wdth", name="Width", ordering=1, values=wdth_stat_values),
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
    name_tbl.setName(
        "This Font Software is licensed under the SIL Open Font License, Version 1.1.",
        13,
        3,
        1,
        en_lang,
    )
    name_tbl.setName("https://openfontlicense.org", 14, 3, 1, en_lang)
    name_tbl.setName(family_ps, 25, 3, 1, en_lang)


def assemble_master_ttfonts(
    template_f: TTFont,
    glyph_order: list[str],
    master_keys: list[MasterKey],
    tt_glyphs_per_master: dict[MasterKey, dict],
    hmtx_per_master: dict[MasterKey, dict[str, tuple[int, int]]],
) -> dict[MasterKey, TTFont]:
    """Assemble the 6 TrueType master TTFont objects from synthesized glyf and hmtx dictionaries."""
    for tbl in ("CFF2", "fvar", "avar", "HVAR", "STAT"):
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
        is_base_master = k == (400.0, 100.0)
        base_f = copy.deepcopy(template_f)

        glyf_tbl = newTable("glyf")
        glyf_tbl.glyphs = tt_glyphs_per_master[k]
        glyf_tbl.glyphOrder = glyph_order
        base_f["glyf"] = glyf_tbl
        base_f["loca"] = newTable("loca")

        hmetrics = hmtx_per_master[k]
        if is_base_master:
            for gname, g in glyf_tbl.glyphs.items():
                g.recalcBounds(glyf_tbl)
                if g.numberOfContours > 0:
                    hmetrics[gname] = (hmetrics[gname][0], g.xMin)
            gasp = newTable("gasp")
            gasp.version = 1
            gasp.gaspRange = {0xFFFF: 0x000F}
            base_f["gasp"] = gasp
        base_f["hmtx"].metrics = hmetrics

        if "OS/2" in base_f:
            _, d = k
            scale_d = d / 100.0
            base_f["OS/2"].ySubscriptXSize = int(round(base_f["OS/2"].ySubscriptXSize * scale_d))
            base_f["OS/2"].ySuperscriptXSize = int(round(base_f["OS/2"].ySuperscriptXSize * scale_d))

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
