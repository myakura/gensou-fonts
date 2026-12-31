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
import time
from collections.abc import Mapping
from dataclasses import dataclass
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

from scripts.build.vf_gpos import (
    build_master_gpos_gdef,
    validate_upstream_gpos_gdef_structure,
)
from scripts.build.vf_synthesis import eval_avar_wght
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


def get_upstream_wght_avar_segments(font: TTFont) -> frozendict[float, float]:
    """Return non-empty `wght` segments from the upstream `avar` table, or raise ValueError."""
    if "avar" not in font:
        raise ValueError("Upstream font is missing 'avar' table.")
    wght_segments = frozendict(font["avar"].segments.get("wght", {}))
    if not wght_segments:
        raise ValueError("Upstream 'avar' table is missing 'wght' segments.")
    if not any(k >= 0.0 for k in wght_segments):
        raise ValueError("Upstream 'avar' table has no non-negative 'wght' segments.")
    return wght_segments


@dataclass(frozen=True, slots=True)
class UpstreamVFMetadata:
    wght_avar_segments: frozendict[float, float]
    avar_t: frozendict[float, float]
    horizontal_feature_lookups: dict[str, list[int]] | None


def validate_upstream_vf_structure(font: TTFont) -> UpstreamVFMetadata:
    """
    Validate and parse upstream Source Han Variable OTF metadata required for
    2-master linear centerline extraction, 400-centered avar remapping, and
    horizontal GPOS/GDEF synthesis:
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
    wght_avar_segments = get_upstream_wght_avar_segments(font)
    avar_t = frozendict(
        {w: eval_avar_wght(wght_avar_segments, w) for w in VF_MASTER_WEIGHTS}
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
    horizontal_feature_lookups = (
        validate_upstream_gpos_gdef_structure(font)
        if ("GDEF" in font or "GPOS" in font)
        else None
    )
    return UpstreamVFMetadata(
        wght_avar_segments=wght_avar_segments,
        avar_t=avar_t,
        horizontal_feature_lookups=horizontal_feature_lookups,
    )


def configure_avar_table(vf: TTFont, wght_segments: Mapping[float, float]) -> None:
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


def assemble_master_ttfonts(
    template_f: TTFont,
    glyph_order: list[str],
    master_keys: list[MasterKey],
    hmtx_per_master: dict[MasterKey, dict[str, tuple[int, int]]],
    style: StyleConfig,
    sidebearings_by_glyph: dict[str, dict[float, tuple[float, float, float, float]]],
    upstream: UpstreamVFMetadata,
) -> dict[MasterKey, TTFont]:
    """Assemble the 6 TrueType master TTFont objects from synthesized hmtx dictionaries."""
    gpos_gdef_per_master: dict[MasterKey, tuple[object, object]] | None = None
    if upstream.horizontal_feature_lookups is not None:
        gpos_gdef_per_master = build_master_gpos_gdef(
            template_f,
            glyph_order,
            dict(template_f.getBestCmap()),
            master_keys,
            upstream.avar_t,
            style,
            sidebearings_by_glyph,
            hmtx_per_master,
            upstream.horizontal_feature_lookups,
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
    master_ttfonts: Mapping[MasterKey, TTFont | None],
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
