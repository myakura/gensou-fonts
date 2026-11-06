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

        res = build_master_gpos_gdef(
            self.font,
            glyph_order,
            cmap,
            self.master_keys,
            self.avar_t,
            self.style,
            sidebearings,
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


if __name__ == "__main__":
    unittest.main()
