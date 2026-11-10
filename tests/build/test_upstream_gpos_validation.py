import copy
import sys
import types
import unittest
from pathlib import Path

from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables import otTables as ot
from fontTools.ttLib.tables.otBase import ValueRecord

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.build.vf_synthesis import eval_avar_wght
from scripts.build.vf_tables import (
    assemble_master_ttfonts,
    build_master_gpos_gdef,
    validate_upstream_vf_structure,
)
from scripts.config import STYLES, VF_MASTER_WEIGHTS, VF_MASTER_WIDTHS, MasterKey


def _make_synthetic_upstream_font() -> TTFont:
    font = TTFont()

    fvar = newTable("fvar")
    ax = types.SimpleNamespace(
        axisTag="wght", minValue=250.0, defaultValue=250.0, maxValue=900.0
    )
    fvar.axes = [ax]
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
        ext = ot.ExtensionPos()
        ext.Format = 1
        ext.ExtensionLookupType = 2
        st = ot.PairPos()
        st.Format = 1
        st.ValueFormat1 = 4
        st.ValueFormat2 = 0
        st.Coverage = ot.Coverage()
        st.Coverage.glyphs = ["a"]
        ps = ot.PairSet()
        pvr = ot.PairValueRecord()
        pvr.SecondGlyph = "a"
        vr1 = ValueRecord(4)
        vr1.XAdvance = -20
        dev = ot.Device()
        dev.DeltaFormat = 0x8000
        dev.StartSize = 0
        dev.EndSize = 0
        vr1.XAdvDevice = dev
        pvr.Value1 = vr1
        pvr.Value2 = None
        ps.PairValueRecord = [pvr]
        ps.PairValueCount = 1
        st.PairSet = [ps]
        st.PairSetCount = 1
        ext.ExtSubTable = st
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

    feat_specs = [
        ("halt", [4]),
        ("kern", [5]),
        ("mark", [0, 1]),
        ("palt", [6]),
        ("vert", [2, 3]),
    ]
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
    gpos_ot.FeatureList.FeatureCount = len(gpos_ot.FeatureList.FeatureRecord)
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

    def test_valid_upstream_font_passes_validation_and_build(self) -> None:
        validate_upstream_vf_structure(self.font)
        res = build_master_gpos_gdef(
            self.font,
            [".notdef", "a"],
            {0x61: "a"},
            self.master_keys,
            self.avar_t,
            self.style,
            self.sidebearings,
            self.hmtx_per_master,
        )
        self.assertEqual(len(res), len(self.master_keys))

    def test_moved_kern_lookup_raises_error_with_feature_tag(self) -> None:
        for fr in self.font["GPOS"].table.FeatureList.FeatureRecord:
            if fr.FeatureTag == "kern":
                fr.Feature.LookupListIndex = [2]
        with self.assertRaisesRegex(ValueError, "kern"):
            validate_upstream_vf_structure(self.font)
        with self.assertRaisesRegex(ValueError, "kern"):
            build_master_gpos_gdef(
                self.font,
                [".notdef", "a"],
                {0x61: "a"},
                self.master_keys,
                self.avar_t,
                self.style,
                self.sidebearings,
                self.hmtx_per_master,
            )

    def test_second_mark_subtable_raises_error_with_feature_tag(self) -> None:
        mark_lookup = self.font["GPOS"].table.LookupList.Lookup[0]
        mark_lookup.SubTable.append(copy.deepcopy(mark_lookup.SubTable[0]))
        mark_lookup.SubTableCount = len(mark_lookup.SubTable)
        with self.assertRaisesRegex(ValueError, "mark"):
            validate_upstream_vf_structure(self.font)
        with self.assertRaisesRegex(ValueError, "mark"):
            build_master_gpos_gdef(
                self.font,
                [".notdef", "a"],
                {0x61: "a"},
                self.master_keys,
                self.avar_t,
                self.style,
                self.sidebearings,
                self.hmtx_per_master,
            )

    def test_nonzero_lookup_flag_raises_error_with_lookup_flag(self) -> None:
        self.font["GPOS"].table.LookupList.Lookup[5].LookupFlag = 8
        with self.assertRaisesRegex(ValueError, "LookupFlag"):
            validate_upstream_vf_structure(self.font)
        with self.assertRaisesRegex(ValueError, "LookupFlag"):
            build_master_gpos_gdef(
                self.font,
                [".notdef", "a"],
                {0x61: "a"},
                self.master_keys,
                self.avar_t,
                self.style,
                self.sidebearings,
                self.hmtx_per_master,
            )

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
            build_master_gpos_gdef(
                self.font,
                [".notdef", "a"],
                {0x61: "a"},
                self.master_keys,
                self.avar_t,
                self.style,
                self.sidebearings,
                self.hmtx_per_master,
            )

    def test_multi_item_varstore_delta_raises_error_in_eval_vr(self) -> None:
        vs = self.font["GDEF"].table.VarStore
        vs.VarData[0].Item[0].append(10)
        with self.assertRaisesRegex(ValueError, "VarStore"):
            build_master_gpos_gdef(
                self.font,
                [".notdef", "a"],
                {0x61: "a"},
                self.master_keys,
                self.avar_t,
                self.style,
                self.sidebearings,
                self.hmtx_per_master,
            )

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

        ext1 = ot.ExtensionPos()
        ext1.Format = 1
        ext1.ExtensionLookupType = 2
        st1 = ot.PairPos()
        st1.Format = 1
        st1.ValueFormat1 = 4
        st1.ValueFormat2 = 0
        st1.Coverage = ot.Coverage()
        st1.Coverage.glyphs = ["ff", "a_small_hira", "prolonged"]
        ps_ff = ot.PairSet()
        pvr_ff = ot.PairValueRecord()
        pvr_ff.SecondGlyph = "adieresis"
        pvr_ff.Value1 = ValueRecord(4)
        pvr_ff.Value1.XAdvance = -100
        pvr_ff.Value2 = None
        ps_ff.PairValueRecord = [pvr_ff]
        ps_ff.PairValueCount = 1
        ps_kana = ot.PairSet()
        pvr_kana = ot.PairValueRecord()
        pvr_kana.SecondGlyph = "a_hira"
        pvr_kana.Value1 = ValueRecord(4)
        pvr_kana.Value1.XAdvance = -100
        pvr_kana.Value2 = None
        ps_kana.PairValueRecord = [pvr_kana]
        ps_kana.PairValueCount = 1
        ps_prolonged = ot.PairSet()
        pvr_prolonged = ot.PairValueRecord()
        pvr_prolonged.SecondGlyph = "comma_jp"
        pvr_prolonged.Value1 = ValueRecord(4)
        pvr_prolonged.Value1.XAdvance = -100
        pvr_prolonged.Value2 = None
        ps_prolonged.PairValueRecord = [pvr_prolonged]
        ps_prolonged.PairValueCount = 1
        st1.PairSet = [ps_ff, ps_kana, ps_prolonged]
        st1.PairSetCount = 3
        ext1.ExtSubTable = st1

        ext2 = ot.ExtensionPos()
        ext2.Format = 1
        ext2.ExtensionLookupType = 2
        st2 = ot.PairPos()
        st2.Format = 2
        st2.ValueFormat1 = 4
        st2.ValueFormat2 = 0
        st2.Coverage = ot.Coverage()
        st2.Coverage.glyphs = ["a_hira", "prolonged"]
        st2.ClassDef1 = ot.ClassDef()
        st2.ClassDef1.classDefs = {"a_hira": 1, "prolonged": 2}
        st2.ClassDef2 = ot.ClassDef()
        st2.ClassDef2.classDefs = {"a_small_hira": 1, "comma_jp": 2}
        st2.Class1Count = 3
        st2.Class2Count = 3
        st2.Class1Record = []
        for _ in range(3):
            c1r = ot.Class1Record()
            c1r.Class2Record = []
            for _ in range(3):
                c2r = ot.Class2Record()
                c2r.Value1 = ValueRecord(4)
                c2r.Value1.XAdvance = -100
                c2r.Value2 = None
                c1r.Class2Record.append(c2r)
            st2.Class1Record.append(c1r)
        ext2.ExtSubTable = st2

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
        )
        _, gpos_70 = res[(400.0, 70.0)]
        out_kern_subtables = [
            ext.ExtSubTable for ext in gpos_70.table.LookupList.Lookup[3].SubTable
        ]
        out_st1, out_st2 = out_kern_subtables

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
                out_st2.Class1Record[1].Class2Record[1].Value1.XAdvance,
                -35,
            )
        with self.subTest("Format 2 one class contains kana"):
            self.assertEqual(
                out_st2.Class1Record[1].Class2Record[2].Value1.XAdvance,
                -35,
            )
        with self.subTest("Format 2 neither class contains kana (prolonged + comma)"):
            self.assertEqual(
                out_st2.Class1Record[2].Class2Record[2].Value1.XAdvance,
                -76,
            )

    def test_halt_wdth70_reaches_half_cell_target_without_double_attenuation(
        self,
    ) -> None:
        # Metrics and upstream halt/palt records taken from issue #43 and docs/limitations.md:
        # SourceHanSansJP-VF.otf maps full-width yakumono (adv100=1000) to 0.5 em (500 UPM,
        # XAdvance=-500) at wdth=100, with XPlacement=-500 (opening), 0 (closing), or -250
        # (centered). At wdth=70 (target_wdth_ratio=0.70 -> 350 UPM half-cell target),
        # transform_condensed_glyph has already trimmed base hmtx advances to 455/543/566/479.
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
        adv_100_map = {
            ".notdef": 500,
            "a": 1000,
            "uniFF08": 1000,
            "uniFF09": 1000,
            "uniFF1A": 1000,
            "uni2027": 1000,
            "uni300C": 1000,
        }
        hmtx_per_master = {
            (w, d): {
                g: (adv_100_map[g] if d == 100.0 else adv_70_map[g], 0)
                for g in glyph_order
            }
            for w, d in self.master_keys
        }

        halt_specs = [
            ("uniFF08", -500, -500),
            ("uniFF09", 0, -500),
            ("uniFF1A", -250, -500),
            ("uni2027", -250, -500),
            ("uni300C", -500, -500),
        ]
        st_halt = ot.SinglePos()
        st_halt.Format = 2
        st_halt.ValueFormat = 5
        st_halt.Coverage = ot.Coverage()
        st_halt.Coverage.glyphs = [g for g, _, _ in halt_specs]
        st_halt.Value = []
        for _, xp, xa in halt_specs:
            vr = ValueRecord(5)
            vr.XPlacement = xp
            vr.XAdvance = xa
            st_halt.Value.append(vr)
        st_halt.ValueCount = len(st_halt.Value)
        self.font["GPOS"].table.LookupList.Lookup[4].SubTable = [st_halt]

        # Also configure palt on uniFF08 (-649, -649) to confirm palt still scales by rl/rr
        # per docs/limitations.md: round(-649 * (195.0 / 695.0)) == -182.
        st_palt = ot.SinglePos()
        st_palt.Format = 2
        st_palt.ValueFormat = 5
        st_palt.Coverage = ot.Coverage()
        st_palt.Coverage.glyphs = ["uniFF08"]
        vr_palt = ValueRecord(5)
        vr_palt.XPlacement = -649
        vr_palt.XAdvance = -649
        st_palt.Value = [vr_palt]
        st_palt.ValueCount = 1
        self.font["GPOS"].table.LookupList.Lookup[6].SubTable = [st_palt]

        template = copy.deepcopy(self.font)
        cmap_tbl = newTable("cmap")
        cmap_sub = ot.cmap_format_4(4) if hasattr(ot, "cmap_format_4") else None
        from fontTools.ttLib.tables._c_m_a_p import CmapSubtable

        cmap_sub = CmapSubtable.newSubtable(4)
        cmap_sub.platformID = 3
        cmap_sub.platEncID = 1
        cmap_sub.language = 0
        cmap_sub.cmap = dict(cmap)
        cmap_tbl.tableVersion = 0
        cmap_tbl.tables = [cmap_sub]
        template["cmap"] = cmap_tbl
        template["name"] = newTable("name")
        template["name"].names = []
        template["post"] = newTable("post")

        masters = assemble_master_ttfonts(
            template,
            glyph_order,
            self.master_keys,
            hmtx_per_master,
            style=self.style,
            sidebearings_by_glyph=sidebearings,
        )
        m70 = masters[(400.0, 70.0)]
        gpos70 = m70["GPOS"].table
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
                self.assertEqual(
                    adv_70_map[g] + xa_got,
                    350,
                    f"{g}: expected 350 UPM halt advance at wdth=70, got {adv_70_map[g] + xa_got}",
                )
                self.assertEqual((xp_got, xa_got), (exp_xp, exp_xa))

        palt_st = gpos70.LookupList.Lookup[palt_li].SubTable[0]
        palt_vr = palt_st.Value[0]
        self.assertEqual((palt_vr.XPlacement, palt_vr.XAdvance), (-182, -182))

    def test_non_jp_horizontal_lookup_indices_succeed_and_reject_invalid_layouts(
        self,
    ) -> None:
        # Reorder LookupList to non-JP indices (including 2 kern lookups and vertical
        # lookups interspersed) so FeatureList drives lookup resolution dynamically:
        #   0: palt (SinglePos), 1: vpal (SinglePos, vertical), 2: halt (SinglePos),
        #   3: kern #1 (PairPos), 4: vkrn (PairPos, vertical), 5: kern #2 (PairPos),
        #   6: mark #1 (MarkBasePos), 7: mark #2 (MarkBasePos)
        orig_lookups = self.font["GPOS"].table.LookupList.Lookup
        lkp_mark0 = copy.deepcopy(orig_lookups[0])
        lkp_mark1 = copy.deepcopy(orig_lookups[1])
        lkp_halt = copy.deepcopy(orig_lookups[4])
        lkp_kern0 = copy.deepcopy(orig_lookups[5])
        lkp_kern1 = copy.deepcopy(orig_lookups[5])
        lkp_palt = copy.deepcopy(orig_lookups[6])
        lkp_vpal = copy.deepcopy(orig_lookups[2])
        lkp_vkrn = copy.deepcopy(orig_lookups[5])

        gpos_ot = self.font["GPOS"].table
        gpos_ot.LookupList.Lookup = [
            lkp_palt,  # 0
            lkp_vpal,  # 1
            lkp_halt,  # 2
            lkp_kern0,  # 3
            lkp_vkrn,  # 4
            lkp_kern1,  # 5
            lkp_mark0,  # 6
            lkp_mark1,  # 7
        ]
        gpos_ot.LookupList.LookupCount = 8

        feat_specs = [
            ("palt", [0]),
            ("palt", [0]),  # duplicate FeatureRecord for a second Script/LangSys
            ("halt", [2]),
            ("kern", [3, 5]),
            ("mark", [6, 7]),
            ("vpal", [1]),
            ("vkrn", [4]),
        ]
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

        validate_upstream_vf_structure(self.font)

        template = copy.deepcopy(self.font)
        from fontTools.ttLib.tables._c_m_a_p import CmapSubtable

        cmap_tbl = newTable("cmap")
        cmap_sub = CmapSubtable.newSubtable(4)
        cmap_sub.platformID = 3
        cmap_sub.platEncID = 1
        cmap_sub.language = 0
        cmap_sub.cmap = {0x61: "a"}
        cmap_tbl.tableVersion = 0
        cmap_tbl.tables = [cmap_sub]
        template["cmap"] = cmap_tbl
        template["name"] = newTable("name")
        template["name"].names = []
        template["post"] = newTable("post")
        hmtx_per_master = {
            (w, d): {
                ".notdef": (500 if d == 100.0 else 350, 0),
                "a": (1000 if d == 100.0 else 700, 0),
            }
            for w, d in self.master_keys
        }
        masters = assemble_master_ttfonts(
            template,
            [".notdef", "a"],
            self.master_keys,
            hmtx_per_master,
            style=self.style,
            sidebearings_by_glyph=self.sidebearings,
        )
        out_gpos = masters[(400.0, 100.0)]["GPOS"].table
        # Upstream LookupList order [0 (palt), 2 (halt), 3 (kern), 5 (kern), 6 (mark), 7 (mark)]
        # maps 1:1 to synthesized LookupList indices [0, 1, 2, 3, 4, 5].
        self.assertEqual(len(out_gpos.LookupList.Lookup), 6)
        by_tag = {}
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

        # Empty LookupListIndex on a horizontal feature must be rejected.
        bad_empty = copy.deepcopy(self.font)
        bad_empty["GPOS"].table.FeatureList.FeatureRecord[
            2
        ].Feature.LookupListIndex = []
        with self.assertRaisesRegex(ValueError, "halt"):
            validate_upstream_vf_structure(bad_empty)

        # Sharing a lookup index between halt and palt must be rejected.
        bad_shared = copy.deepcopy(self.font)
        bad_shared["GPOS"].table.FeatureList.FeatureRecord[
            2
        ].Feature.LookupListIndex = [0]
        with self.assertRaisesRegex(ValueError, "halt|palt"):
            validate_upstream_vf_structure(bad_shared)


if __name__ == "__main__":
    unittest.main()
