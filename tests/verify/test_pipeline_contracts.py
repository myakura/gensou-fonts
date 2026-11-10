import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

from fontTools.otlLib.builder import buildStatTable
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables import otTables
from fontTools.varLib import build as varLib_build

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.build.export_static import export_instances
from scripts.build.vf_tables import (
    HORIZONTAL_GPOS_FEATURES,
    build_designspace,
    configure_avar_table,
    configure_stat_and_names,
)
from scripts.config import (
    REGIONS,
    STYLES,
    VF_MASTER_WEIGHTS,
    VF_MASTER_WIDTHS,
    VF_NAMED_WEIGHTS,
    VF_NAMED_WIDTHS,
)
from scripts.verify.verify import (
    _check_kanji_sidebearings,
    _check_opentype_table_invariants,
)
from scripts.verify.verify_contracts import (
    verify_pipeline_contracts,
    verify_static_fonts,
)
from tests.font_fixtures import write_tiny_vf


def _build_minimal_vf_for_invariants(tmp_dir: Path) -> TTFont:
    master_keys = [(w, d) for w in VF_MASTER_WEIGHTS for d in VF_MASTER_WIDTHS]
    master_ttfonts: dict[tuple[float, float], TTFont] = {}
    for idx, (w, d) in enumerate(master_keys):
        p = write_tiny_vf(tmp_dir / f"master_{idx}.ttf", advance=round(5.0 * d))
        mf = TTFont(p)
        del mf["fvar"]
        del mf["gvar"]
        master_ttfonts[(w, d)] = mf

    region = REGIONS["jp"]
    style = STYLES["sans"]
    ds = build_designspace(master_keys, master_ttfonts, region, style)
    vf, _, _ = varLib_build(ds, exclude=["STAT", "avar", "gvar"])
    configure_avar_table(vf, {0.0: 0.0, 0.2307739: 0.16, 1.0: 1.0})
    configure_stat_and_names(vf, region, style)

    gdef = newTable("GDEF")
    gdef.table = otTables.GDEF()
    gdef.table.Version = 0x00010003
    vs = otTables.VarStore()
    vs.Format = 1
    vrl = otTables.VarRegionList()
    vrl.RegionAxisCount = 2
    vrl.Region = [otTables.VarRegion(), otTables.VarRegion()]
    vs.VarRegionList = vrl
    vs.VarData = []
    gdef.table.VarStore = vs
    vf["GDEF"] = gdef

    gpos = newTable("GPOS")
    gpos.table = otTables.GPOS()
    gpos.table.Version = 0x00010000

    def _empty_single() -> otTables.Lookup:
        lkp = otTables.Lookup()
        lkp.LookupType = 1
        lkp.LookupFlag = 0
        st = otTables.SinglePos()
        st.Format = 2
        st.ValueFormat = 5
        st.Coverage = otTables.Coverage()
        st.Coverage.glyphs = []
        st.Value = []
        st.ValueCount = 0
        lkp.SubTable = [st]
        lkp.SubTableCount = 1
        return lkp

    def _empty_kern() -> otTables.Lookup:
        lkp = otTables.Lookup()
        lkp.LookupType = 2
        lkp.LookupFlag = 0
        st = otTables.PairPos()
        st.Format = 1
        st.ValueFormat1 = 4
        st.ValueFormat2 = 0
        st.Coverage = otTables.Coverage()
        st.Coverage.glyphs = []
        st.PairSet = []
        st.PairSetCount = 0
        lkp.SubTable = [st]
        lkp.SubTableCount = 1
        return lkp

    def _empty_mark() -> otTables.Lookup:
        lkp = otTables.Lookup()
        lkp.LookupType = 4
        lkp.LookupFlag = 0
        st = otTables.MarkBasePos()
        st.Format = 1
        st.ClassCount = 1
        st.MarkCoverage = otTables.Coverage()
        st.MarkCoverage.glyphs = []
        st.MarkArray = otTables.MarkArray()
        st.MarkArray.MarkRecord = []
        st.MarkArray.MarkCount = 0
        st.BaseCoverage = otTables.Coverage()
        st.BaseCoverage.glyphs = []
        st.BaseArray = otTables.BaseArray()
        st.BaseArray.BaseRecord = []
        st.BaseArray.BaseCount = 0
        lkp.SubTable = [st]
        lkp.SubTableCount = 1
        return lkp

    ll = otTables.LookupList()
    ll.Lookup = [_empty_single(), _empty_kern(), _empty_mark(), _empty_single()]
    ll.LookupCount = len(ll.Lookup)
    gpos.table.LookupList = ll

    lookup_by_tag = {"halt": [0], "kern": [1], "mark": [2], "palt": [3]}
    fl = otTables.FeatureList()
    fl.FeatureRecord = []
    for tag in sorted(HORIZONTAL_GPOS_FEATURES):
        fr = otTables.FeatureRecord()
        fr.FeatureTag = tag
        fr.Feature = otTables.Feature()
        fr.Feature.LookupListIndex = list(lookup_by_tag[tag])
        fr.Feature.LookupCount = 1
        fl.FeatureRecord.append(fr)
    fl.FeatureCount = len(fl.FeatureRecord)
    gpos.table.FeatureList = fl
    vf["GPOS"] = gpos
    return vf


class PipelineContractsTest(unittest.TestCase):
    def test_contracts_hold_for_every_style(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            vf_path = write_tiny_vf(Path(tmp_str) / "Tiny-VF.ttf")
            for style in STYLES.values():
                with (
                    self.subTest(style=style.key),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    self.assertEqual(
                        verify_pipeline_contracts(REGIONS["jp"], style, vf_path), []
                    )

    def test_verify_static_fonts_reports_missing_name_records_without_crashing(
        self,
    ) -> None:
        region = REGIONS["jp"]
        style = STYLES["sans"]
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            dist_dir = Path(tmp_str) / "dist"
            static_dir = dist_dir / "jp" / "static"
            vf_path = write_tiny_vf(Path(tmp_str) / "Tiny-VF.ttf")
            manifest = export_instances(
                vf_path=vf_path,
                region=region,
                style=style,
                wdth_list=[75],
                wght_list=[400],
                out_dir=static_dir,
                workers=1,
            )
            static_ttf = Path(str(manifest[0]["ttf_path"]))
            with TTFont(static_ttf) as sf:
                sf["name"].names = [
                    n for n in sf["name"].names if n.nameID not in (1, 16)
                ]
                sf.save(static_ttf)

            errors = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=manifest,
                expected_wdth=[75],
                expected_wght=[400],
                quiet=True,
            )
            self.assertTrue(
                any("missing required English nameID" in e for e in errors),
                f"Expected missing nameID error, got: {errors}",
            )

    def test_stat_wght_400_and_700_failures_are_both_reported(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            vf_path = write_tiny_vf(Path(tmp_str) / "Tiny-VF.ttf")
            with TTFont(vf_path) as vf:
                avar = newTable("avar")
                avar.segments = {
                    "wght": {-1.0: -1.0, 0.0: 0.0, 1.0: 1.0},
                    "wdth": {-1.0: -1.0, 0.0: 0.0, 1.0: 1.0},
                }
                vf["avar"] = avar
                buildStatTable(
                    vf,
                    [
                        {
                            "tag": "wght",
                            "name": "Weight",
                            "ordering": 0,
                            "values": [
                                {"value": 400, "name": "Regular"},
                                {"value": 700, "name": "Bold", "linkedValue": 400},
                            ],
                        },
                        {
                            "tag": "wdth",
                            "name": "Width",
                            "ordering": 1,
                            "values": [{"value": 100, "name": "Normal"}],
                        },
                    ],
                    macNames=False,
                )
                errors: list[str] = []
                _check_opentype_table_invariants("GenSouSansJP", vf, errors, bail=False)
                self.assertTrue(
                    any("STAT wght=400" in e for e in errors),
                    f"Expected wght=400 STAT error, got: {errors}",
                )
                self.assertTrue(
                    any("STAT wght=700" in e for e in errors),
                    f"Expected wght=700 STAT error, got: {errors}",
                )

    def test_vf_named_widths_includes_narrow_94_in_stat_and_fvar(self) -> None:
        self.assertEqual(VF_NAMED_WIDTHS, [70, 75, 80, 88, 94, 100])
        self.assertEqual(len(VF_NAMED_WIDTHS) * len(VF_NAMED_WEIGHTS), 42)
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            vf = _build_minimal_vf_for_invariants(Path(tmp_str))
            self.assertEqual(len(vf["fvar"].instances), 42)
            narrow_instances = [
                inst
                for inst in vf["fvar"].instances
                if round(float(inst.coordinates["wdth"]), 1) == 94.0
            ]
            self.assertEqual(len(narrow_instances), 7)
            self.assertEqual(
                vf["name"].getDebugName(narrow_instances[2].subfamilyNameID),
                "Narrow Regular",
            )
            self.assertEqual(
                vf["name"].getDebugName(narrow_instances[2].postscriptNameID),
                "GenSouSansJPNarrow-Regular",
            )

            stat_tbl = vf["STAT"].table
            axis_tags = [ax.AxisTag for ax in stat_tbl.DesignAxisRecord.Axis]
            wdth_idx = axis_tags.index("wdth")
            wdth_avs = [
                (
                    round(float(av.Value), 1),
                    vf["name"].getDebugName(av.ValueNameID),
                )
                for av in stat_tbl.AxisValueArray.AxisValue
                if getattr(av, "AxisIndex", None) == wdth_idx
            ]
            self.assertEqual(
                wdth_avs,
                [
                    (70.0, "ExtraCondensed"),
                    (75.0, "Condensed"),
                    (80.0, "MediumCondensed"),
                    (88.0, "SemiCondensed"),
                    (94.0, "Narrow"),
                    (100.0, "Normal"),
                ],
            )

            errors: list[str] = []
            ok = _check_opentype_table_invariants(
                "GenSouSansJP", vf, errors, bail=False
            )
            self.assertTrue(ok)
            self.assertEqual(errors, [])

    def test_opentype_table_invariants_reports_missing_narrow_in_stat_and_fvar(
        self,
    ) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            vf = _build_minimal_vf_for_invariants(Path(tmp_str))
            vf["fvar"].instances = [
                inst
                for inst in vf["fvar"].instances
                if round(float(inst.coordinates["wdth"]), 1) != 94.0
            ]
            stat_tbl = vf["STAT"].table
            axis_tags = [ax.AxisTag for ax in stat_tbl.DesignAxisRecord.Axis]
            wdth_idx = axis_tags.index("wdth")
            stat_tbl.AxisValueArray.AxisValue = [
                av
                for av in stat_tbl.AxisValueArray.AxisValue
                if not (
                    getattr(av, "AxisIndex", None) == wdth_idx
                    and round(float(av.Value), 1) == 94.0
                )
            ]
            errors: list[str] = []
            _check_opentype_table_invariants("GenSouSansJP", vf, errors, bail=False)
            self.assertTrue(
                any("fvar named instances" in e for e in errors),
                f"Expected fvar named instances error, got: {errors}",
            )
            self.assertTrue(
                any("STAT wdth AxisValues" in e for e in errors),
                f"Expected STAT wdth AxisValues error, got: {errors}",
            )

    def test_check_kanji_sidebearings_interpolates_upstream_negative_floor_at_wdth94(
        self,
    ) -> None:
        style = STYLES["serif"]
        kanji_glyphs = ["uni4E00", "uni9FA2"]

        def _make_sums(sb_100: tuple[float, float], sb_70: tuple[float, float]):
            out: list[list[float]] = []
            for wdth in reversed(VF_NAMED_WIDTHS):
                t = (100.0 - float(wdth)) / 30.0
                for wght in (400, 700, 900):
                    if wght == 900:
                        out.append(
                            [
                                (1.0 - t) * sb_100[0] + t * sb_70[0],
                                (1.0 - t) * sb_100[1] + t * sb_70[1],
                            ]
                        )
                    else:
                        out.append([40.0, 20.0])
            return out

        # U+9FA2 has -6.0 UPM at wdth=100, wght=900 in SourceHanSerifJP-VF.otf
        # and condenses to +12.0 UPM at wdth=70 (-2.4 UPM at wdth=94).
        valid_sums = _make_sums((35.0, -6.0), (12.0, 12.0))
        errors: list[str] = []
        with contextlib.redirect_stdout(io.StringIO()):
            ok = _check_kanji_sidebearings(
                style, "GenSouSerifJP", kanji_glyphs, valid_sums, errors, bail=False
            )
        self.assertTrue(ok)
        self.assertEqual(errors, [])

        # A glyph that starts non-negative (+4.0) at wdth=100 and turns negative (-0.5) at wdth=94 must fail.
        bad_newly_neg = _make_sums((35.0, 4.0), (12.0, 12.0))
        idx_94_w900 = list(reversed(VF_NAMED_WIDTHS)).index(94) * 3 + 2
        bad_newly_neg[idx_94_w900][1] = -0.5
        errors_neg: list[str] = []
        with contextlib.redirect_stdout(io.StringIO()):
            _check_kanji_sidebearings(
                style,
                "GenSouSerifJP",
                kanji_glyphs,
                bad_newly_neg,
                errors_neg,
                bail=False,
            )
        self.assertTrue(
            any("wdth=94 wght=900" in e for e in errors_neg),
            f"Expected wdth=94 wght=900 failure, got: {errors_neg}",
        )

    def test_opentype_table_invariants_validates_gpos_lookups_and_halt_wdth70(
        self,
    ) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            vf_empty_li = _build_minimal_vf_for_invariants(Path(tmp_str))
            vf_empty_li["GPOS"].table.FeatureList.FeatureRecord[
                0
            ].Feature.LookupListIndex = []
            errs_empty: list[str] = []
            _check_opentype_table_invariants(
                "GenSouSansJP", vf_empty_li, errs_empty, bail=False
            )
            self.assertTrue(
                any("Invalid GPOS lookup layout" in e for e in errs_empty),
                f"Expected GPOS lookup layout error, got: {errs_empty}",
            )

            # In _build_minimal_vf_for_invariants, glyph 'a' has advance 500 at wdth=100
            # and 350 at wdth=70 (fvar wdth min=70, default=100 -> ratio 0.70).
            # If halt sets XAdvance=-250 at wdth=100 (halt_adv100=250 -> expected halt_adv70=175),
            # leaving XAdvance=-250 without a VarStore delta yields 350 - 250 = 100 != 175 and must fail.
            from fontTools.ttLib.tables.otBase import ValueRecord

            bad_dir = Path(tmp_str) / "bad_halt"
            bad_dir.mkdir(parents=True, exist_ok=True)
            vf_bad_halt = _build_minimal_vf_for_invariants(bad_dir)
            halt_st = vf_bad_halt["GPOS"].table.LookupList.Lookup[0].SubTable[0]
            halt_st.Coverage.glyphs = ["a"]
            vr_bad = ValueRecord(5)
            vr_bad.XPlacement = -250
            vr_bad.XAdvance = -250
            halt_st.Value = [vr_bad]
            halt_st.ValueCount = 1
            errs_halt: list[str] = []
            _check_opentype_table_invariants(
                "GenSouSansJP", vf_bad_halt, errs_halt, bail=False
            )
            self.assertTrue(
                any("halt wdth=70" in e for e in errs_halt),
                f"Expected halt wdth=70 error, got: {errs_halt}",
            )


if __name__ == "__main__":
    unittest.main()
