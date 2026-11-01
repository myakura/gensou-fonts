import copy
import sys
import types
import unittest
from pathlib import Path

from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables import otTables as ot
from fontTools.ttLib.tables.otBase import ValueRecord

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from config import STYLES, VF_MASTER_WEIGHTS, VF_MASTER_WIDTHS, MasterKey
from vf_tables import build_master_gpos_gdef, validate_upstream_vf_structure


def _make_synthetic_upstream_font() -> TTFont:
    font = TTFont()

    fvar = newTable("fvar")
    ax = types.SimpleNamespace(
        axisTag="wght", minValue=250.0, defaultValue=250.0, maxValue=900.0
    )
    fvar.axes = [ax]
    font["fvar"] = fvar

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


if __name__ == "__main__":
    unittest.main()
