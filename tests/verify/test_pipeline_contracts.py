import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from fontTools.otlLib.builder import buildStatTable
from fontTools.ttLib import TTFont, newTable
from fontTools.varLib import build as varLib_build

from scripts.build.export_static import ManifestEntry, export_instances
from scripts.build.vf_tables import (
    build_designspace,
    configure_avar_table,
    configure_stat_and_names,
)
from scripts.config import (
    FONT_VERSION,
    REGIONS,
    STYLES,
    VF_MASTER_WEIGHTS,
    VF_MASTER_WIDTHS,
    VF_NAMED_WEIGHTS,
    VF_NAMED_WIDTHS,
    compute_sha256,
)
from scripts.tools.package_release import package_region
from scripts.verify.verify import _check_kanji_sidebearings
from scripts.verify.verify_contracts import verify_static_fonts
from scripts.verify.verify_tables import (
    check_gpos_gdef_invariants,
    check_opentype_table_invariants,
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
    return vf


class PipelineContractsTest(unittest.TestCase):
    def test_export_instances_rejects_out_of_range_axes_without_deleting_files(
        self,
    ) -> None:
        region = REGIONS["jp"]
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_root = Path(tmp_str)
            vf_path = write_tiny_vf(tmp_root / "Tiny-VF.ttf")
            for style in STYLES.values():
                _, family_ps, _ = style.family_names(region)
                sentinel_dir = tmp_root / f"static_sentinel_{style.key}"
                sentinel_dir.mkdir(parents=True, exist_ok=True)
                sentinel_file = sentinel_dir / f"{family_ps}Cond-Regular.ttf"
                sentinel_file.write_bytes(b"sentinel")

                for bad_wdth, bad_wght in (
                    ([60], [400]),
                    ([70], [1000]),
                    ([60], [1000]),
                ):
                    with (
                        self.subTest(
                            style=style.key, bad_wdth=bad_wdth, bad_wght=bad_wght
                        ),
                        contextlib.redirect_stdout(io.StringIO()),
                    ):
                        with self.assertRaisesRegex(ValueError, "outside"):
                            export_instances(
                                vf_path, region, style, bad_wdth, bad_wght, sentinel_dir
                            )
                        self.assertTrue(sentinel_file.exists())

    def test_verify_static_fonts_rejects_missing_and_empty_static_dir(self) -> None:
        region = REGIONS["jp"]
        with tempfile.TemporaryDirectory() as tmp_str:
            empty_dist = Path(tmp_str) / "empty_dist"
            for style in STYLES.values():
                with self.subTest(style=style.key, case="missing"):
                    self.assertTrue(
                        verify_static_fonts(region, style, empty_dist, quiet=True)
                    )
            for style in STYLES.values():
                (empty_dist / region.key / "static" / style.key).mkdir(
                    parents=True, exist_ok=True
                )
                with self.subTest(style=style.key, case="empty"):
                    self.assertTrue(
                        verify_static_fonts(region, style, empty_dist, quiet=True)
                    )

    def test_package_region_rejects_missing_static_and_cleans_stale_zips(self) -> None:
        region = REGIONS["jp"]
        repo_root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_root = Path(tmp_str)
            for style in STYLES.values():
                _, family_ps, _ = style.family_names(region)
                pkg_dist = tmp_root / f"pkg_dist_{style.key}"
                var_dir = pkg_dist / region.key / "variable"
                stat_dir = pkg_dist / region.key / "static" / style.key
                rel_dir = pkg_dist / "releases"
                var_dir.mkdir(parents=True, exist_ok=True)
                stat_dir.mkdir(parents=True, exist_ok=True)
                vf_path = var_dir / f"{family_ps}-VF.ttf"
                vf_path.write_bytes(b"dummy-vf")
                vf_sha256 = compute_sha256(vf_path)
                existing_stat = stat_dir / f"{family_ps}Cond-Regular.ttf"
                existing_stat.write_bytes(b"dummy-static")
                missing_stat = stat_dir / f"{family_ps}ExtraCond-Regular.ttf"

                with (
                    self.subTest(style=style.key),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    existing_entry = ManifestEntry(
                        region=region.key,
                        style=style.key,
                        ps_name=f"{family_ps}Cond-Regular",
                        full_name_en=f"{family_ps} Condensed Regular",
                        full_name_local=f"{family_ps} コンデンス Regular",
                        wdth=75,
                        wght=400,
                        ttf_path=existing_stat,
                        ttf_kb=1,
                        vf_sha256=vf_sha256,
                        font_version=FONT_VERSION,
                    )
                    missing_entry = ManifestEntry(
                        region=region.key,
                        style=style.key,
                        ps_name=f"{family_ps}ExtraCond-Regular",
                        full_name_en=f"{family_ps} ExtraCondensed Regular",
                        full_name_local=f"{family_ps} エクストラコンデンス Regular",
                        wdth=70,
                        wght=400,
                        ttf_path=missing_stat,
                        ttf_kb=1,
                        vf_sha256=vf_sha256,
                        font_version=FONT_VERSION,
                    )
                    with self.assertRaisesRegex(
                        FileNotFoundError, "Missing static font"
                    ):
                        package_region(
                            region,
                            [style.key],
                            pkg_dist,
                            rel_dir,
                            "v0.100",
                            repo_root,
                            static_manifests={
                                style.key: [existing_entry, missing_entry]
                            },
                            include_static=True,
                            allow_custom_matrix=True,
                        )

                    valid_manifest: list[ManifestEntry] = [existing_entry]
                    res1 = package_region(
                        region,
                        [style.key],
                        pkg_dist,
                        rel_dir,
                        "v0.100",
                        repo_root,
                        {style.key: valid_manifest},
                        True,
                        allow_custom_matrix=True,
                    )
                    res2 = package_region(
                        region,
                        [style.key],
                        pkg_dist,
                        rel_dir,
                        "v0.100",
                        repo_root,
                        {},
                        False,
                    )
                    bundle_dir = rel_dir / region.key / f"{style.key}-v0.100"
                    zips_on_disk = sorted(p.name for p in bundle_dir.glob("*.zip"))
                    zips_in_return = sorted(a.filename for a in res2[style.key])
                    sha_lines = [
                        line.split()[-1]
                        for line in (bundle_dir / "SHA256SUMS.txt")
                        .read_text(encoding="utf-8")
                        .splitlines()
                        if line.strip()
                    ]
                    self.assertEqual(len(res1[style.key]), 2)
                    self.assertEqual(zips_on_disk, zips_in_return)
                    self.assertEqual(zips_on_disk, sorted(sha_lines))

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
            static_dir = dist_dir / "jp" / "static" / style.key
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
            static_ttf = manifest[0].ttf_path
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
                check_opentype_table_invariants("GenSouSansJP", vf, errors, bail=False)
                self.assertTrue(
                    any("STAT wght=400" in e for e in errors),
                    f"Expected wght=400 STAT error, got: {errors}",
                )
                self.assertTrue(
                    any("STAT wght=700" in e for e in errors),
                    f"Expected wght=700 STAT error, got: {errors}",
                )

    def test_vf_named_widths_matches_35_condensed_instances_in_stat_and_fvar(
        self,
    ) -> None:
        self.assertEqual(VF_NAMED_WIDTHS, [70, 75, 80, 88, 100])
        self.assertEqual(len(VF_NAMED_WIDTHS) * len(VF_NAMED_WEIGHTS), 35)
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            vf = _build_minimal_vf_for_invariants(Path(tmp_str))
            self.assertEqual(len(vf["fvar"].instances), 35)
            semicond_instances = [
                inst
                for inst in vf["fvar"].instances
                if round(float(inst.coordinates["wdth"]), 1) == 88.0
            ]
            self.assertEqual(len(semicond_instances), 7)
            self.assertEqual(
                vf["name"].getDebugName(semicond_instances[2].subfamilyNameID),
                "SemiCondensed Regular",
            )
            self.assertEqual(
                vf["name"].getDebugName(semicond_instances[2].postscriptNameID),
                "GenSouSansJPSemiCond-Regular",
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
                    (100.0, "Normal"),
                ],
            )

            errors: list[str] = []
            ok = check_opentype_table_invariants("GenSouSansJP", vf, errors, bail=False)
            self.assertTrue(ok)
            self.assertEqual(errors, [])

    def test_opentype_table_invariants_reports_missing_width_in_stat_and_fvar(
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
                if round(float(inst.coordinates["wdth"]), 1) != 88.0
            ]
            stat_tbl = vf["STAT"].table
            axis_tags = [ax.AxisTag for ax in stat_tbl.DesignAxisRecord.Axis]
            wdth_idx = axis_tags.index("wdth")
            stat_tbl.AxisValueArray.AxisValue = [
                av
                for av in stat_tbl.AxisValueArray.AxisValue
                if not (
                    getattr(av, "AxisIndex", None) == wdth_idx
                    and round(float(av.Value), 1) == 88.0
                )
            ]
            errors: list[str] = []
            check_opentype_table_invariants("GenSouSansJP", vf, errors, bail=False)
            self.assertTrue(
                any("fvar named instances" in e for e in errors),
                f"Expected fvar named instances error, got: {errors}",
            )
            self.assertTrue(
                any("STAT wdth AxisValues" in e for e in errors),
                f"Expected STAT wdth AxisValues error, got: {errors}",
            )

    def test_gpos_gdef_invariants_reports_missing_tables(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            vf = _build_minimal_vf_for_invariants(Path(tmp_str))
            errors: list[str] = []
            self.assertFalse(
                check_gpos_gdef_invariants("GenSouSansJP", vf, errors, bail=True)
            )
            self.assertIn("[GenSouSansJP] Missing GDEF table", errors)
            self.assertIn("[GenSouSansJP] Missing GPOS table", errors)

    def test_check_kanji_sidebearings_allows_upstream_negative_at_100_and_rejects_condensed_negative(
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
        # and reaches +1.2 UPM at wdth=88 and +12.0 UPM at wdth=70.
        valid_sums = _make_sums((35.0, -6.0), (12.0, 12.0))
        errors: list[str] = []
        with contextlib.redirect_stdout(io.StringIO()):
            ok = _check_kanji_sidebearings(
                style, "GenSouSerifJP", kanji_glyphs, valid_sums, errors, bail=False
            )
        self.assertTrue(ok)
        self.assertEqual(errors, [])

        idx_88_w900 = list(reversed(VF_NAMED_WIDTHS)).index(88) * 3 + 2
        bad_sums = _make_sums((35.0, -6.0), (12.0, 12.0))
        bad_sums[idx_88_w900][1] = -0.5
        errors_neg: list[str] = []
        with contextlib.redirect_stdout(io.StringIO()):
            _check_kanji_sidebearings(
                style, "GenSouSerifJP", kanji_glyphs, bad_sums, errors_neg, bail=False
            )
        self.assertTrue(
            any("wdth=88 wght=900" in e for e in errors_neg),
            f"Expected wdth=88 wght=900 failure, got: {errors_neg}",
        )


if __name__ == "__main__":
    unittest.main()
