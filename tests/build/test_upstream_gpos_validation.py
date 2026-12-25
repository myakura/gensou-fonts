import contextlib
import copy
import io
import types
import unittest

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables import otTables as ot
from fontTools.ttLib.tables._c_m_a_p import CmapSubtable
from fontTools.ttLib.tables.otBase import ValueRecord
from fontTools.varLib import build as varLib_build

from scripts.build.vf_gpos import (
    build_master_gpos_gdef,
    validate_upstream_gpos_gdef_structure,
)
from scripts.build.vf_synthesis import eval_avar_wght
from scripts.build.vf_tables import (
    assemble_master_ttfonts,
    build_designspace,
    validate_upstream_vf_structure,
)
from scripts.config import (
    REGIONS,
    STYLES,
    VF_MASTER_WEIGHTS,
    VF_MASTER_WIDTHS,
    MasterKey,
)
from scripts.verify.verify_tables import check_gpos_gdef_invariants


def _set_cmap(font: TTFont, cmap: dict[int, str]) -> None:
    cmap_tbl = newTable("cmap")
    cmap_sub = CmapSubtable.newSubtable(4)
    cmap_sub.platformID = 3
    cmap_sub.platEncID = 1
    cmap_sub.language = 0
    cmap_sub.cmap = dict(cmap)
    cmap_tbl.tableVersion = 0
    cmap_tbl.tables = [cmap_sub]
    font["cmap"] = cmap_tbl


def _make_single_pos_fmt2(specs: list[tuple[str, int, int]]) -> ot.SinglePos:
    st = ot.SinglePos()
    st.Format = 2
    st.ValueFormat = 5
    st.Coverage = ot.Coverage()
    st.Coverage.glyphs = [g for g, _, _ in specs]
    st.Value = []
    for _, xp, xa in specs:
        vr = ValueRecord(5)
        vr.XPlacement = xp
        vr.XAdvance = xa
        st.Value.append(vr)
    st.ValueCount = len(st.Value)
    return st


def _make_ext_pair_pos_fmt1(pairs: list[tuple[str, str, int]]) -> ot.ExtensionPos:
    ext = ot.ExtensionPos()
    ext.Format = 1
    ext.ExtensionLookupType = 2
    st = ot.PairPos()
    st.Format = 1
    st.ValueFormat1 = 4
    st.ValueFormat2 = 0
    st.Coverage = ot.Coverage()
    st.Coverage.glyphs = [g1 for g1, _, _ in pairs]
    st.PairSet = []
    for _, g2, xa in pairs:
        ps = ot.PairSet()
        pvr = ot.PairValueRecord()
        pvr.SecondGlyph = g2
        pvr.Value1 = ValueRecord(4)
        pvr.Value1.XAdvance = xa
        pvr.Value2 = None
        ps.PairValueRecord = [pvr]
        ps.PairValueCount = 1
        st.PairSet.append(ps)
    st.PairSetCount = len(st.PairSet)
    ext.ExtSubTable = st
    return ext


def _make_ext_pair_pos_fmt2(
    cov_glyphs: list[str],
    cdef1: dict[str, int],
    cdef2: dict[str, int],
    c1_cnt: int,
    c2_cnt: int,
    xa: int,
) -> ot.ExtensionPos:
    ext = ot.ExtensionPos()
    ext.Format = 1
    ext.ExtensionLookupType = 2
    st = ot.PairPos()
    st.Format = 2
    st.ValueFormat1 = 4
    st.ValueFormat2 = 0
    st.Coverage = ot.Coverage()
    st.Coverage.glyphs = list(cov_glyphs)
    st.ClassDef1 = ot.ClassDef()
    st.ClassDef1.classDefs = dict(cdef1)
    st.ClassDef2 = ot.ClassDef()
    st.ClassDef2.classDefs = dict(cdef2)
    st.Class1Count = c1_cnt
    st.Class2Count = c2_cnt
    st.Class1Record = []
    for _ in range(c1_cnt):
        c1r = ot.Class1Record()
        c1r.Class2Record = []
        for _ in range(c2_cnt):
            c2r = ot.Class2Record()
            c2r.Value1 = ValueRecord(4)
            c2r.Value1.XAdvance = xa
            c2r.Value2 = None
            c1r.Class2Record.append(c2r)
        st.Class1Record.append(c1r)
    ext.ExtSubTable = st
    return ext


def _set_feature_records(
    gpos_ot: ot.GPOS, feat_specs: list[tuple[str, list[int]]]
) -> None:
    gpos_ot.FeatureList = ot.FeatureList()
    gpos_ot.FeatureList.FeatureRecord = []
    for tag, indices in feat_specs:
        fr = ot.FeatureRecord()
        fr.FeatureTag = tag
        fr.Feature = ot.Feature()
        fr.Feature.FeatureParams = None
        fr.Feature.LookupListIndex = list(indices)
        fr.Feature.LookupCount = len(indices)
        gpos_ot.FeatureList.FeatureRecord.append(fr)
    gpos_ot.FeatureList.FeatureCount = len(feat_specs)


def _make_synthetic_upstream_font() -> TTFont:
    fb = FontBuilder(unitsPerEm=1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "a"])
    fb.setupCharacterMap({0x61: "a"})
    fb.setupGlyf({".notdef": TTGlyphPen(None).glyph(), "a": TTGlyphPen(None).glyph()})
    fb.setupHorizontalMetrics({".notdef": (500, 0), "a": (1000, 0)})
    fb.setupHorizontalHeader(ascent=880, descent=-120)
    fb.setupNameTable({"familyName": "Tiny", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    font = fb.font

    fvar = newTable("fvar")
    fvar.axes = [
        types.SimpleNamespace(
            axisTag="wght", minValue=250.0, defaultValue=250.0, maxValue=900.0
        )
    ]
    font["fvar"] = fvar

    avar = newTable("avar")
    avar.segments = {"wght": {-1.0: -1.0, 0.0: 0.0, 0.2308: 0.39, 1.0: 1.0}}
    font["avar"] = avar

    def _make_var_store() -> ot.VarStore:
        vs = ot.VarStore()
        vs.Format = 1
        axis_coord = ot.VarRegionAxis()
        axis_coord.StartCoord = 0.0
        axis_coord.PeakCoord = 1.0
        axis_coord.EndCoord = 1.0
        reg = ot.VarRegion()
        reg.VarRegionAxis = [axis_coord]
        vs.VarRegionList = ot.VarRegionList()
        vs.VarRegionList.RegionAxisCount = 1
        vs.VarRegionList.Region = [reg]
        vs.VarRegionList.RegionCount = 1
        vd = ot.VarData()
        vd.VarRegionIndex = [0]
        vd.VarRegionCount = 1
        vd.Item = [[-10]]
        vd.ItemCount = 1
        vs.VarData = [vd]
        vs.VarDataCount = 1
        return vs

    cff2 = newTable("CFF2")
    cff2.cff = types.SimpleNamespace(
        topDictIndex=[
            types.SimpleNamespace(
                VarStore=types.SimpleNamespace(otVarStore=_make_var_store())
            )
        ]
    )
    font["CFF2"] = cff2

    gdef_tbl = newTable("GDEF")
    gdef_ot = ot.GDEF()
    gdef_ot.Version = 0x00010003
    gdef_ot.GlyphClassDef = ot.GlyphClassDef()
    gdef_ot.GlyphClassDef.classDefs = {"a": 1}
    gdef_ot.VarStore = _make_var_store()
    gdef_tbl.table = gdef_ot
    font["GDEF"] = gdef_tbl

    def _make_mark_lookup() -> ot.Lookup:
        lkp = ot.Lookup()
        lkp.LookupType = 4
        lkp.LookupFlag = 0
        st = ot.MarkBasePos()
        st.Format = 1
        st.ClassCount = 1
        st.MarkCoverage = ot.Coverage()
        st.MarkCoverage.glyphs = ["a"]
        mr = ot.MarkRecord()
        mr.Class = 0
        anc = ot.Anchor()
        anc.Format = 1
        anc.XCoordinate = 100
        anc.YCoordinate = 200
        dev = ot.Device()
        dev.DeltaFormat = 0x8000
        dev.StartSize = 0
        dev.EndSize = 0
        anc.XDeviceTable = dev
        mr.MarkAnchor = anc
        st.MarkArray = ot.MarkArray()
        st.MarkArray.MarkRecord = [mr]
        st.MarkArray.MarkCount = 1
        st.BaseCoverage = ot.Coverage()
        st.BaseCoverage.glyphs = ["a"]
        br = ot.BaseRecord()
        br.BaseAnchor = [copy.deepcopy(anc)]
        st.BaseArray = ot.BaseArray()
        st.BaseArray.BaseRecord = [br]
        st.BaseArray.BaseCount = 1
        lkp.SubTable = [st]
        lkp.SubTableCount = 1
        return lkp

    def _make_single_lookup() -> ot.Lookup:
        lkp = ot.Lookup()
        lkp.LookupType = 1
        lkp.LookupFlag = 0
        st = ot.SinglePos()
        st.Format = 1
        st.ValueFormat = 4
        st.Coverage = ot.Coverage()
        st.Coverage.glyphs = ["a"]
        vr = ValueRecord(4)
        vr.XAdvance = -50
        st.Value = vr
        lkp.SubTable = [st]
        lkp.SubTableCount = 1
        return lkp

    def _make_kern_lookup() -> ot.Lookup:
        lkp = ot.Lookup()
        lkp.LookupType = 9
        lkp.LookupFlag = 0
        ext = _make_ext_pair_pos_fmt1([("a", "a", -20)])
        dev = ot.Device()
        dev.DeltaFormat = 0x8000
        dev.StartSize = 0
        dev.EndSize = 0
        ext.ExtSubTable.PairSet[0].PairValueRecord[0].Value1.XAdvDevice = dev
        lkp.SubTable = [ext]
        lkp.SubTableCount = 1
        return lkp

    gpos_tbl = newTable("GPOS")
    gpos_ot = ot.GPOS()
    gpos_ot.Version = 0x00010000
    gpos_ot.ScriptList = ot.ScriptList()
    gpos_ot.ScriptList.ScriptRecord = []
    gpos_ot.ScriptList.ScriptCount = 0

    gpos_ot.LookupList = ot.LookupList()
    gpos_ot.LookupList.Lookup = [
        _make_mark_lookup(),  # 0: mark
        _make_mark_lookup(),  # 1: mark
        _make_single_lookup(),  # 2: vert
        _make_mark_lookup(),  # 3: vert
        _make_single_lookup(),  # 4: halt
        _make_kern_lookup(),  # 5: kern
        _make_single_lookup(),  # 6: palt
    ]
    gpos_ot.LookupList.LookupCount = len(gpos_ot.LookupList.Lookup)
    _set_feature_records(
        gpos_ot,
        [
            ("halt", [4]),
            ("kern", [5]),
            ("mark", [0, 1]),
            ("palt", [6]),
            ("vert", [2, 3]),
        ],
    )
    gpos_tbl.table = gpos_ot
    font["GPOS"] = gpos_tbl
    return font


class UpstreamGposValidationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.font = _make_synthetic_upstream_font()
        self.style = STYLES["sans"]
        self.master_keys: list[MasterKey] = [
            (w, d) for d in VF_MASTER_WIDTHS for w in VF_MASTER_WEIGHTS
        ]
        self.avar_t = {250.0: 0.0, 400.0: 0.21, 900.0: 1.0}
        self.sidebearings = {
            ".notdef": {w: (0.0, 0.0, 0.0, 0.0) for w in VF_MASTER_WEIGHTS},
            "a": {w: (50.0, 50.0, 35.0, 35.0) for w in VF_MASTER_WEIGHTS},
        }
        self.hmtx_per_master = {
            (w, d): {
                ".notdef": (500 if d == 100.0 else 350, 0),
                "a": (1000 if d == 100.0 else 700, 0),
            }
            for w, d in self.master_keys
        }

    def _build_default(self) -> dict[MasterKey, tuple[object, object]]:
        return build_master_gpos_gdef(
            self.font,
            [".notdef", "a"],
            {0x61: "a"},
            self.master_keys,
            self.avar_t,
            self.style,
            self.sidebearings,
            self.hmtx_per_master,
            validate_upstream_gpos_gdef_structure(self.font),
        )

    def test_valid_upstream_font_passes_validation_and_build(self) -> None:
        validate_upstream_vf_structure(self.font)
        self.assertEqual(len(self._build_default()), len(self.master_keys))

    def test_moved_kern_lookup_raises_error_with_feature_tag(self) -> None:
        for fr in self.font["GPOS"].table.FeatureList.FeatureRecord:
            if fr.FeatureTag == "kern":
                fr.Feature.LookupListIndex = [2]
        with self.assertRaisesRegex(ValueError, "kern"):
            validate_upstream_vf_structure(self.font)

    def test_second_mark_subtable_raises_error_with_feature_tag(self) -> None:
        mark_lookup = self.font["GPOS"].table.LookupList.Lookup[0]
        mark_lookup.SubTable.append(copy.deepcopy(mark_lookup.SubTable[0]))
        mark_lookup.SubTableCount = len(mark_lookup.SubTable)
        with self.assertRaisesRegex(ValueError, "mark"):
            validate_upstream_vf_structure(self.font)

    def test_nonzero_lookup_flag_raises_error_with_lookup_flag(self) -> None:
        self.font["GPOS"].table.LookupList.Lookup[5].LookupFlag = 8
        with self.assertRaisesRegex(ValueError, "LookupFlag"):
            validate_upstream_vf_structure(self.font)

    def test_extra_gdef_varstore_region_raises_error(self) -> None:
        vs = self.font["GDEF"].table.VarStore
        vs.VarRegionList.Region.append(copy.deepcopy(vs.VarRegionList.Region[0]))
        vs.VarRegionList.RegionCount = len(vs.VarRegionList.Region)
        with self.assertRaisesRegex(ValueError, "GDEF"):
            validate_upstream_vf_structure(self.font)

    def test_missing_or_empty_avar_wght_segments_raises_error(self) -> None:
        del self.font["avar"]
        with self.assertRaisesRegex(ValueError, "avar"):
            validate_upstream_vf_structure(self.font)

        avar = newTable("avar")
        avar.segments = {"wght": {}}
        self.font["avar"] = avar
        with self.assertRaisesRegex(ValueError, "wght"):
            validate_upstream_vf_structure(self.font)

    def test_eval_avar_wght_without_positive_segments_raises_error(self) -> None:
        with self.assertRaisesRegex(ValueError, "wght"):
            eval_avar_wght({}, 400.0)
        with self.assertRaisesRegex(ValueError, "wght"):
            eval_avar_wght({-1.0: -1.0}, 400.0)

    def test_mismatched_coverage_and_records_raises_value_error(self) -> None:
        st = self.font["GPOS"].table.LookupList.Lookup[0].SubTable[0]
        st.MarkCoverage.glyphs.append("extra_glyph")
        with self.assertRaises(ValueError):
            self._build_default()

    def test_multi_item_varstore_delta_raises_error_in_eval_vr(self) -> None:
        vs = self.font["GDEF"].table.VarStore
        vs.VarData[0].Item[0].append(10)
        with self.assertRaisesRegex(ValueError, "VarStore"):
            self._build_default()

    def test_kern_condensation_scale_uses_is_fullwidth_kana_across_formats_1_and_2(
        self,
    ) -> None:
        glyph_order = [
            ".notdef",
            "a",
            "ff",
            "adieresis",
            "a_hira",
            "a_small_hira",
            "prolonged",
            "comma_jp",
        ]
        cmap = {
            0x0061: "a",
            0xFB00: "ff",
            0x00E4: "adieresis",
            0x3042: "a_hira",
            0x3041: "a_small_hira",
            0x30FC: "prolonged",
            0x3001: "comma_jp",
        }
        sidebearings = {
            g: {w: (50.0, 50.0, 35.0, 35.0) for w in VF_MASTER_WEIGHTS}
            for g in glyph_order
        }
        ext1 = _make_ext_pair_pos_fmt1(
            [
                ("ff", "adieresis", -100),
                ("a_small_hira", "a_hira", -100),
                ("prolonged", "comma_jp", -100),
            ]
        )
        ext2 = _make_ext_pair_pos_fmt2(
            ["a_hira", "prolonged"],
            {"a_hira": 1, "prolonged": 2},
            {"a_small_hira": 1, "comma_jp": 2},
            3,
            3,
            -100,
        )
        kern_lkp = self.font["GPOS"].table.LookupList.Lookup[5]
        kern_lkp.SubTable = [ext1, ext2]
        kern_lkp.SubTableCount = 2

        hmtx_per_master = {
            (w, d): {g: (1000 if d == 100.0 else 700, 0) for g in glyph_order}
            for w, d in self.master_keys
        }
        res = build_master_gpos_gdef(
            self.font,
            glyph_order,
            cmap,
            self.master_keys,
            self.avar_t,
            self.style,
            sidebearings,
            hmtx_per_master,
            validate_upstream_gpos_gdef_structure(self.font),
        )
        _, gpos_70 = res[(400.0, 70.0)]
        out_st1, out_st2 = [
            ext.ExtSubTable for ext in gpos_70.table.LookupList.Lookup[3].SubTable
        ]

        fmt1_by_first = {
            g1: {pvr.SecondGlyph: pvr.Value1.XAdvance for pvr in ps.PairValueRecord}
            for g1, ps in zip(out_st1.Coverage.glyphs, out_st1.PairSet, strict=True)
        }
        with self.subTest("Format 1 Latin ligature ff + adieresis"):
            self.assertEqual(fmt1_by_first["ff"]["adieresis"], -76)
        with self.subTest("Format 1 kana pair"):
            self.assertEqual(fmt1_by_first["a_small_hira"]["a_hira"], -35)
        with self.subTest("Format 1 prolonged + comma"):
            self.assertEqual(fmt1_by_first["prolonged"]["comma_jp"], -76)
        with self.subTest("Format 2 both classes contain kana"):
            self.assertEqual(
                out_st2.Class1Record[1].Class2Record[1].Value1.XAdvance, -35
            )
        with self.subTest("Format 2 one class contains kana"):
            self.assertEqual(
                out_st2.Class1Record[1].Class2Record[2].Value1.XAdvance, -35
            )
        with self.subTest("Format 2 neither class contains kana (prolonged + comma)"):
            self.assertEqual(
                out_st2.Class1Record[2].Class2Record[2].Value1.XAdvance, -76
            )

    def test_halt_wdth70_reaches_half_cell_target_and_passes_gpos_gdef_invariants(
        self,
    ) -> None:
        glyph_order = [
            ".notdef",
            "a",
            "uniFF08",
            "uniFF09",
            "uniFF1A",
            "uni2027",
            "uni300C",
        ]
        cmap = {
            0x0061: "a",
            0xFF08: "uniFF08",
            0xFF09: "uniFF09",
            0xFF1A: "uniFF1A",
            0x2027: "uni2027",
            0x300C: "uni300C",
        }
        sb_400 = {
            ".notdef": (0.0, 0.0, 0.0, 0.0),
            "a": (50.0, 50.0, 35.0, 35.0),
            "uniFF08": (695.0, 46.0, 195.0, 34.0),
            "uniFF09": (46.0, 695.0, 34.0, 195.0),
            "uniFF1A": (425.0, 424.0, 204.0, 204.0),
            "uni2027": (394.0, 394.0, 189.0, 189.0),
            "uni300C": (650.0, 35.0, 182.0, 26.0),
        }
        sidebearings = {
            g: dict.fromkeys(VF_MASTER_WEIGHTS, sb_400[g]) for g in glyph_order
        }
        adv_70_map = {
            ".notdef": 350,
            "a": 700,
            "uniFF08": 455,
            "uniFF09": 455,
            "uniFF1A": 543,
            "uni2027": 566,
            "uni300C": 479,
        }
        adv_100_map = {g: (500 if g == ".notdef" else 1000) for g in glyph_order}
        hmtx_per_master = {
            (w, d): {
                g: (adv_100_map[g] if d == 100.0 else adv_70_map[g], 0)
                for g in glyph_order
            }
            for w, d in self.master_keys
        }

        self.font["GPOS"].table.LookupList.Lookup[4].SubTable = [
            _make_single_pos_fmt2(
                [
                    ("uniFF08", -500, -500),
                    ("uniFF09", 0, -500),
                    ("uniFF1A", -250, -500),
                    ("uni2027", -250, -500),
                    ("uni300C", -500, -500),
                ]
            )
        ]
        self.font["GPOS"].table.LookupList.Lookup[6].SubTable = [
            _make_single_pos_fmt2([("uniFF08", -649, -649)])
        ]

        template = copy.deepcopy(self.font)
        _set_cmap(template, cmap)

        masters = assemble_master_ttfonts(
            template,
            glyph_order,
            self.master_keys,
            hmtx_per_master,
            style=self.style,
            sidebearings_by_glyph=sidebearings,
            upstream=validate_upstream_vf_structure(template),
        )
        empty_glyph = TTGlyphPen(None).glyph()
        for mf in masters.values():
            mf["glyf"].glyphs = dict.fromkeys(glyph_order, empty_glyph)

        gpos70 = masters[(400.0, 70.0)]["GPOS"].table
        halt_li = next(
            fr.Feature.LookupListIndex[0]
            for fr in gpos70.FeatureList.FeatureRecord
            if fr.FeatureTag == "halt"
        )
        palt_li = next(
            fr.Feature.LookupListIndex[0]
            for fr in gpos70.FeatureList.FeatureRecord
            if fr.FeatureTag == "palt"
        )
        halt_st = gpos70.LookupList.Lookup[halt_li].SubTable[0]
        halt_by_glyph = {
            g: (vr.XPlacement, vr.XAdvance)
            for g, vr in zip(halt_st.Coverage.glyphs, halt_st.Value, strict=True)
        }
        expected_halt_70 = {
            "uniFF08": (-105, -105),
            "uniFF09": (0, -105),
            "uniFF1A": (-96, -193),
            "uni2027": (-108, -216),
            "uni300C": (-129, -129),
        }
        for g, (exp_xp, exp_xa) in expected_halt_70.items():
            with self.subTest(glyph=g):
                xp_got, xa_got = halt_by_glyph[g]
                self.assertEqual(adv_70_map[g] + xa_got, 350)
                self.assertEqual((xp_got, xa_got), (exp_xp, exp_xa))

        palt_vr = gpos70.LookupList.Lookup[palt_li].SubTable[0].Value[0]
        # Target remaining LSB = (695 - 649) * 0.70 = 32.2 -> dl70 = round(32.2 - 195) = -163
        self.assertEqual((palt_vr.XPlacement, palt_vr.XAdvance), (-163, -163))

        # Verify the real varLib-merged 2-axis GDEF.VarStore + GPOS through check_gpos_gdef_invariants.
        ds = build_designspace(self.master_keys, masters, REGIONS["jp"], self.style)
        vf, _, _ = varLib_build(ds, exclude=["STAT", "avar", "gvar"])
        errs_ok: list[str] = []
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(
                check_gpos_gdef_invariants("GenSouSansJP", vf, errs_ok, bail=False)
            )
        self.assertEqual(errs_ok, [])

        vf_bad_halt = copy.deepcopy(vf)
        vf_bad_halt["GPOS"].table.LookupList.Lookup[halt_li].SubTable[0].Value[
            0
        ].XAdvDevice = None
        errs_halt: list[str] = []
        check_gpos_gdef_invariants("GenSouSansJP", vf_bad_halt, errs_halt, bail=False)
        self.assertTrue(any("halt wdth=70" in e for e in errs_halt), errs_halt)
        self.assertTrue(any("@w900" in e for e in errs_halt), errs_halt)

        # Corrupt halt only at wght=900 (leaving wght=400 intact) by appending a
        # (wght=+1, wdth=-1) region delta to uniFF08's halt VarData item.
        vf_bad_halt_w900 = copy.deepcopy(vf)
        dev_halt0 = (
            vf_bad_halt_w900["GPOS"]
            .table.LookupList.Lookup[halt_li]
            .SubTable[0]
            .Value[0]
            .XAdvDevice
        )
        vs_bad = vf_bad_halt_w900["GDEF"].table.VarStore
        vd = vs_bad.VarData[dev_halt0.StartSize]
        regions = vs_bad.VarRegionList.Region
        w900_wdth70_reg_idx = next(
            (
                i
                for i, reg in enumerate(regions)
                if reg.VarRegionAxis[0].PeakCoord == 1.0
                and reg.VarRegionAxis[1].PeakCoord == -1.0
            ),
            None,
        )
        if w900_wdth70_reg_idx is None:
            new_reg = copy.deepcopy(regions[0])
            new_reg.VarRegionAxis[0].StartCoord = 0.0
            new_reg.VarRegionAxis[0].PeakCoord = 1.0
            new_reg.VarRegionAxis[0].EndCoord = 1.0
            new_reg.VarRegionAxis[1].StartCoord = -1.0
            new_reg.VarRegionAxis[1].PeakCoord = -1.0
            new_reg.VarRegionAxis[1].EndCoord = 0.0
            regions.append(new_reg)
            vs_bad.VarRegionList.RegionCount = len(regions)
            w900_wdth70_reg_idx = len(regions) - 1
        if w900_wdth70_reg_idx not in vd.VarRegionIndex:
            vd.VarRegionIndex.append(w900_wdth70_reg_idx)
            vd.VarRegionCount = len(vd.VarRegionIndex)
            for row in vd.Item:
                row.append(0)
        w900_wdth70_col = vd.VarRegionIndex.index(w900_wdth70_reg_idx)
        vd.Item[dev_halt0.EndSize][w900_wdth70_col] += 50
        errs_halt_w900: list[str] = []
        check_gpos_gdef_invariants(
            "GenSouSansJP", vf_bad_halt_w900, errs_halt_w900, bail=False
        )
        self.assertTrue(
            any("halt wdth=70" in e and "@w900" in e for e in errs_halt_w900),
            errs_halt_w900,
        )
        self.assertFalse(
            any("@w400" in e for e in errs_halt_w900),
            errs_halt_w900,
        )

        # Corrupt palt so a non-positive wdth=100 XAdvance flips positive at wdth=70
        vf_bad_palt = copy.deepcopy(vf)
        palt_vr0 = (
            vf_bad_palt["GPOS"].table.LookupList.Lookup[palt_li].SubTable[0].Value[0]
        )
        palt_dev = palt_vr0.XAdvDevice
        palt_vd = vf_bad_palt["GDEF"].table.VarStore.VarData[palt_dev.StartSize]
        palt_regions = vf_bad_palt["GDEF"].table.VarStore.VarRegionList.Region
        wdth70_col = next(
            col
            for col, reg_idx in enumerate(palt_vd.VarRegionIndex)
            if palt_regions[reg_idx].VarRegionAxis[0].PeakCoord == 0.0
            and palt_regions[reg_idx].VarRegionAxis[1].PeakCoord == -1.0
        )
        palt_vd.Item[palt_dev.EndSize][wdth70_col] += 1000
        errs_palt: list[str] = []
        check_gpos_gdef_invariants("GenSouSansJP", vf_bad_palt, errs_palt, bail=False)
        self.assertTrue(any("GPOS palt wdth=70" in e for e in errs_palt), errs_palt)

        # Corrupt mark anchor XDeviceTable so X is no longer scaled by 0.70 at wdth=70
        vf_bad_mark = copy.deepcopy(vf)
        mark_li = next(
            fr.Feature.LookupListIndex[0]
            for fr in vf_bad_mark["GPOS"].table.FeatureList.FeatureRecord
            if fr.FeatureTag == "mark"
        )
        vf_bad_mark["GPOS"].table.LookupList.Lookup[mark_li].SubTable[
            0
        ].MarkArray.MarkRecord[0].MarkAnchor.XDeviceTable = None
        errs_mark: list[str] = []
        check_gpos_gdef_invariants("GenSouSansJP", vf_bad_mark, errs_mark, bail=False)
        self.assertTrue(any("GPOS mark wdth=70" in e for e in errs_mark), errs_mark)

        # Corrupt kern XAdvDevice so wdth=70 loses condensation scaling (xa70 == xa100)
        vf_bad_kern = copy.deepcopy(vf)
        kern_li = next(
            fr.Feature.LookupListIndex[0]
            for fr in vf_bad_kern["GPOS"].table.FeatureList.FeatureRecord
            if fr.FeatureTag == "kern"
        )
        kern_st = vf_bad_kern["GPOS"].table.LookupList.Lookup[kern_li].SubTable[0]
        kern_st = getattr(kern_st, "ExtSubTable", kern_st)
        kern_st.PairSet[0].PairValueRecord[0].Value1.XAdvDevice = None
        errs_kern: list[str] = []
        check_gpos_gdef_invariants("GenSouSansJP", vf_bad_kern, errs_kern, bail=False)
        self.assertTrue(any("GPOS kern wdth=70" in e for e in errs_kern), errs_kern)

        vf_bad_li = copy.deepcopy(vf)
        vf_bad_li["GPOS"].table.FeatureList.FeatureRecord[
            0
        ].Feature.LookupListIndex = []
        errs_li: list[str] = []
        check_gpos_gdef_invariants("GenSouSansJP", vf_bad_li, errs_li, bail=False)
        self.assertTrue(
            any("Invalid GPOS lookup layout" in e for e in errs_li), errs_li
        )

    def test_non_jp_horizontal_lookup_indices_succeed_and_reject_invalid_layouts(
        self,
    ) -> None:
        orig = self.font["GPOS"].table.LookupList.Lookup
        gpos_ot = self.font["GPOS"].table
        gpos_ot.LookupList.Lookup = [
            copy.deepcopy(orig[6]),  # 0: palt
            copy.deepcopy(orig[2]),  # 1: vpal
            copy.deepcopy(orig[4]),  # 2: halt
            copy.deepcopy(orig[5]),  # 3: kern #1
            copy.deepcopy(orig[5]),  # 4: vkrn
            copy.deepcopy(orig[5]),  # 5: kern #2
            copy.deepcopy(orig[0]),  # 6: mark #1
            copy.deepcopy(orig[1]),  # 7: mark #2
        ]
        gpos_ot.LookupList.LookupCount = 8
        _set_feature_records(
            gpos_ot,
            [
                ("palt", [0]),
                ("palt", [0]),
                ("halt", [2]),
                ("kern", [3, 5]),
                ("mark", [6, 7]),
                ("vpal", [1]),
                ("vkrn", [4]),
            ],
        )

        upstream = validate_upstream_vf_structure(self.font)
        masters = assemble_master_ttfonts(
            copy.deepcopy(self.font),
            [".notdef", "a"],
            self.master_keys,
            self.hmtx_per_master,
            style=self.style,
            sidebearings_by_glyph=self.sidebearings,
            upstream=upstream,
        )
        out_gpos = masters[(400.0, 100.0)]["GPOS"].table
        self.assertEqual(len(out_gpos.LookupList.Lookup), 6)
        by_tag: dict[str, list[list[int]]] = {}
        for fr in out_gpos.FeatureList.FeatureRecord:
            by_tag.setdefault(fr.FeatureTag, []).append(
                list(fr.Feature.LookupListIndex)
            )
        self.assertEqual(by_tag["palt"], [[0], [0]])
        self.assertEqual(by_tag["halt"], [[1]])
        self.assertEqual(by_tag["kern"], [[2, 3]])
        self.assertEqual(by_tag["mark"], [[4, 5]])
        self.assertNotIn("vpal", by_tag)
        self.assertNotIn("vkrn", by_tag)

        bad_empty = copy.deepcopy(self.font)
        bad_empty["GPOS"].table.FeatureList.FeatureRecord[
            2
        ].Feature.LookupListIndex = []
        with self.assertRaisesRegex(ValueError, "halt"):
            validate_upstream_vf_structure(bad_empty)

        bad_shared = copy.deepcopy(self.font)
        bad_shared["GPOS"].table.FeatureList.FeatureRecord[
            2
        ].Feature.LookupListIndex = [0]
        with self.assertRaisesRegex(ValueError, "halt|palt"):
            validate_upstream_vf_structure(bad_shared)

    def test_palt_wdth70_avoids_double_compression_and_expansion(self):
        glyph_order = [".notdef", "a", "uni3002", "uni3042", "uni304B"]
        cmap = {
            0x0061: "a",
            0x3002: "uni3002",
            0x3042: "uni3042",
            0x304B: "uni304B",
        }
        sb_400 = {
            ".notdef": (50.0, 50.0, 35.0, 35.0),
            "a": (50.0, 50.0, 35.0, 35.0),
            "uni3002": (42.0, 653.0, 31.0, 183.0),
            "uni3042": (110.0, 90.0, 38.0, 33.0),
            "uni304B": (78.0, 40.0, 27.0, 7.0),
        }
        sidebearings = {
            g: dict.fromkeys(VF_MASTER_WEIGHTS, sb_400[g]) for g in glyph_order
        }
        hmtx_per_master = {
            (w, d): {
                g: (500 if g == ".notdef" else (1000 if d == 100.0 else 700), 0)
                for g in glyph_order
            }
            for w, d in self.master_keys
        }
        template = copy.deepcopy(self.font)
        template["GPOS"].table.LookupList.Lookup[6].SubTable = [
            _make_single_pos_fmt2(
                [
                    ("uni3002", 11, -500),
                    ("uni3042", -12, -23),
                    ("uni304B", 8, -24),
                ]
            )
        ]
        _set_cmap(template, cmap)

        masters = assemble_master_ttfonts(
            template,
            glyph_order,
            self.master_keys,
            hmtx_per_master,
            style=self.style,
            sidebearings_by_glyph=sidebearings,
            upstream=validate_upstream_vf_structure(template),
        )
        gpos70 = masters[(400.0, 70.0)]["GPOS"].table
        palt_li = next(
            fr.Feature.LookupListIndex[0]
            for fr in gpos70.FeatureList.FeatureRecord
            if fr.FeatureTag == "palt"
        )
        palt_st = gpos70.LookupList.Lookup[palt_li].SubTable[0]
        palt_by_glyph = {
            g: (vr.XPlacement, vr.XAdvance)
            for g, vr in zip(palt_st.Coverage.glyphs, palt_st.Value, strict=True)
        }
        # uni3002: dl70=round(11*31/42)=8, dr70=round((653-511)*0.70-183)=-84 -> (8, -76)
        self.assertEqual(palt_by_glyph["uni3002"], (8, -76))
        # uni3042: already tighter than 0.70 * palt_sb100 on both sides -> no double compression or expansion
        self.assertEqual(palt_by_glyph["uni3042"], (0, 0))
        # uni304B: xa100 <= 0 must not flip to positive XAdvance when negative side clamps near 0
        self.assertEqual(palt_by_glyph["uni304B"], (1, 0))


if __name__ == "__main__":
    unittest.main()
