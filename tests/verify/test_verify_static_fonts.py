import contextlib
import io
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from fontTools.ttLib import TTFont

from scripts.build.export_static import ManifestEntry, export_instances
from scripts.config import REGIONS, STYLES
from scripts.verify.verify_contracts import verify_static_fonts
from tests.font_fixtures import write_tiny_vf


def _export_tiny_static_matrix(
    tmp_root: Path,
    wdth_list: list[int],
    wght_list: list[int],
) -> tuple[Path, list[ManifestEntry]]:
    region = REGIONS["jp"]
    style = STYLES["sans"]
    dist_dir = tmp_root / "dist"
    static_dir = dist_dir / region.key / "static" / style.key
    vf_path = write_tiny_vf(tmp_root / "Tiny-VF.ttf")
    with contextlib.redirect_stdout(io.StringIO()):
        manifest = export_instances(
            vf_path=vf_path,
            region=region,
            style=style,
            wdth_list=wdth_list,
            wght_list=wght_list,
            out_dir=static_dir,
            workers=1,
        )
    return dist_dir, manifest


class VerifyStaticFontsManifestTest(unittest.TestCase):
    def test_rejects_duplicate_entry_replacing_missing_pair_even_with_valid_font_on_disk(
        self,
    ) -> None:
        region = REGIONS["jp"]
        style = STYLES["sans"]
        with tempfile.TemporaryDirectory() as tmp_str:
            dist_dir, manifest = _export_tiny_static_matrix(
                Path(tmp_str), [70], [400, 700]
            )
            by_coord = {(m.wdth, m.wght): m for m in manifest}
            regular = by_coord[(70, 400)]

            errors = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=[regular, regular],
                expected_wdth=[70],
                expected_wght=[400, 700],
                quiet=True,
            )

        self.assertTrue(
            any("duplicate" in e and "(wdth=70, wght=400) x2" in e for e in errors),
            f"Expected duplicate (70, 400) error, got: {errors}",
        )
        self.assertTrue(
            any("missing" in e and "(wdth=70, wght=700)" in e for e in errors),
            f"Expected missing (70, 700) error, got: {errors}",
        )
        self.assertFalse(
            any("unexpected" in e for e in errors),
            f"Did not expect unexpected-pair error, got: {errors}",
        )

    def test_rejects_equal_count_manifest_with_missing_and_unexpected_pairs(
        self,
    ) -> None:
        region = REGIONS["jp"]
        style = STYLES["sans"]
        with tempfile.TemporaryDirectory() as tmp_str:
            dist_dir, manifest = _export_tiny_static_matrix(
                Path(tmp_str), [70, 75], [400, 700]
            )
            by_coord = {(m.wdth, m.wght): m for m in manifest}

            errors = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=[by_coord[(70, 400)], by_coord[(75, 400)]],
                expected_wdth=[70],
                expected_wght=[400, 700],
                quiet=True,
            )

        self.assertTrue(
            any("missing" in e and "(wdth=70, wght=700)" in e for e in errors),
            f"Expected missing (70, 700) error, got: {errors}",
        )
        self.assertTrue(
            any("unexpected" in e and "(wdth=75, wght=400)" in e for e in errors),
            f"Expected unexpected (75, 400) error, got: {errors}",
        )
        self.assertFalse(
            any("duplicate" in e for e in errors),
            f"Did not expect duplicate-pair error, got: {errors}",
        )

    def test_rejects_duplicate_missing_and_unexpected_pairs_together(self) -> None:
        region = REGIONS["jp"]
        style = STYLES["sans"]
        with tempfile.TemporaryDirectory() as tmp_str:
            dist_dir, manifest = _export_tiny_static_matrix(
                Path(tmp_str), [70, 75], [400, 700]
            )
            by_coord = {(m.wdth, m.wght): m for m in manifest}

            errors = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=[
                    by_coord[(70, 400)],
                    by_coord[(70, 400)],
                    by_coord[(75, 400)],
                ],
                expected_wdth=[70],
                expected_wght=[400, 700],
                quiet=True,
            )

        self.assertTrue(
            any("duplicate" in e and "(wdth=70, wght=400) x2" in e for e in errors),
            f"Expected duplicate (70, 400) error, got: {errors}",
        )
        self.assertTrue(
            any("missing" in e and "(wdth=70, wght=700)" in e for e in errors),
            f"Expected missing (70, 700) error, got: {errors}",
        )
        self.assertTrue(
            any("unexpected" in e and "(wdth=75, wght=400)" in e for e in errors),
            f"Expected unexpected (75, 400) error, got: {errors}",
        )

    def test_accepts_valid_reordered_manifest(self) -> None:
        region = REGIONS["jp"]
        style = STYLES["sans"]
        with tempfile.TemporaryDirectory() as tmp_str:
            dist_dir, manifest = _export_tiny_static_matrix(
                Path(tmp_str), [70, 75], [400, 700]
            )
            by_coord = {(m.wdth, m.wght): m for m in manifest}
            reordered = [
                by_coord[(75, 700)],
                by_coord[(70, 400)],
                by_coord[(75, 400)],
                by_coord[(70, 700)],
            ]

            errors = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=reordered,
                expected_wdth=[70, 75],
                expected_wght=[400, 700],
                quiet=True,
            )

        self.assertEqual(errors, [])

    def test_supports_custom_matrices_and_verification_without_manifest(self) -> None:
        region = REGIONS["jp"]
        style = STYLES["sans"]
        with tempfile.TemporaryDirectory() as tmp_str:
            dist_dir, manifest = _export_tiny_static_matrix(
                Path(tmp_str), [72, 85], [350, 600]
            )

            self.assertEqual(
                verify_static_fonts(
                    region=region,
                    style=style,
                    dist_dir=dist_dir,
                    static_manifest=manifest,
                    expected_wdth=[72, 85],
                    expected_wght=[350, 600],
                    quiet=True,
                ),
                [],
            )
            self.assertEqual(
                verify_static_fonts(
                    region=region,
                    style=style,
                    dist_dir=dist_dir,
                    static_manifest=manifest,
                    quiet=True,
                ),
                [],
            )
            dup_without_matrix = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=[manifest[0], manifest[0]],
                quiet=True,
            )
            self.assertTrue(
                any(
                    "duplicate" in e and "(wdth=72, wght=350) x2" in e
                    for e in dup_without_matrix
                ),
                f"Expected duplicate error without expected matrix, got: {dup_without_matrix}",
            )
            self.assertEqual(
                verify_static_fonts(
                    region=region,
                    style=style,
                    dist_dir=dist_dir,
                    static_manifest=None,
                    expected_wdth=[72, 85],
                    expected_wght=[350, 600],
                    quiet=True,
                ),
                [],
            )
            missing_without_manifest = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=None,
                expected_wdth=[72, 85],
                expected_wght=[350, 600, 700],
                quiet=True,
            )
            self.assertTrue(
                any(
                    "Missing 2/6 expected static font(s)" in e
                    for e in missing_without_manifest
                ),
                f"Expected missing font error without manifest, got: {missing_without_manifest}",
            )

    def test_partial_expected_axes_validate_only_specified_axis_for_manifest(
        self,
    ) -> None:
        region = REGIONS["jp"]
        style = STYLES["sans"]
        with tempfile.TemporaryDirectory() as tmp_str:
            dist_dir, manifest = _export_tiny_static_matrix(
                Path(tmp_str), [70], [400, 700]
            )

            self.assertEqual(
                verify_static_fonts(
                    region=region,
                    style=style,
                    dist_dir=dist_dir,
                    static_manifest=manifest,
                    expected_wdth=[70],
                    expected_wght=None,
                    quiet=True,
                ),
                [],
            )
            self.assertEqual(
                verify_static_fonts(
                    region=region,
                    style=style,
                    dist_dir=dist_dir,
                    static_manifest=manifest,
                    expected_wdth=None,
                    expected_wght=[400, 700],
                    quiet=True,
                ),
                [],
            )

            dup_errors = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=[manifest[0], manifest[0]],
                expected_wdth=[70],
                expected_wght=None,
                quiet=True,
            )
            self.assertTrue(
                any(
                    "duplicate" in e and "(wdth=70, wght=400) x2" in e
                    for e in dup_errors
                ),
                f"Expected duplicate error with partial axis, got: {dup_errors}",
            )
            self.assertFalse(
                any("missing" in e for e in dup_errors),
                f"Did not expect default-weight missing error, got: {dup_errors}",
            )

            wdth_mismatch = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=manifest,
                expected_wdth=[75],
                expected_wght=None,
                quiet=True,
            )
            self.assertTrue(
                any("missing" in e and "wdth=75" in e for e in wdth_mismatch),
                f"Expected missing wdth=75 error, got: {wdth_mismatch}",
            )
            self.assertTrue(
                any("unexpected" in e and "wdth=70" in e for e in wdth_mismatch),
                f"Expected unexpected wdth=70 error, got: {wdth_mismatch}",
            )

            wght_mismatch = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=manifest,
                expected_wdth=None,
                expected_wght=[400, 900],
                quiet=True,
            )
            self.assertTrue(
                any("missing" in e and "wght=900" in e for e in wght_mismatch),
                f"Expected missing wght=900 error, got: {wght_mismatch}",
            )
            self.assertTrue(
                any("unexpected" in e and "wght=700" in e for e in wght_mismatch),
                f"Expected unexpected wght=700 error, got: {wght_mismatch}",
            )

            out_of_range_wght = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=[replace(manifest[0], wght=1000)],
                expected_wdth=[70],
                expected_wght=None,
                quiet=True,
            )
            self.assertTrue(
                any(
                    "out-of-range" in e and "(wdth=70, wght=1000)" in e
                    for e in out_of_range_wght
                ),
                f"Expected out-of-range wght=1000 error, got: {out_of_range_wght}",
            )

            out_of_range_wdth = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=[replace(manifest[0], wdth=60)],
                expected_wdth=None,
                expected_wght=[400],
                quiet=True,
            )
            self.assertTrue(
                any(
                    "out-of-range" in e and "(wdth=60, wght=400)" in e
                    for e in out_of_range_wdth
                ),
                f"Expected out-of-range wdth=60 error, got: {out_of_range_wdth}",
            )

            no_manifest_partial = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=None,
                expected_wdth=[70],
                expected_wght=None,
                quiet=True,
            )
            self.assertTrue(
                any(
                    "Missing 2/4 expected static font(s)" in e
                    for e in no_manifest_partial
                ),
                f"Expected unchanged no-manifest default weights check, got: {no_manifest_partial}",
            )

    def test_bail_stops_after_manifest_checks_and_empty_manifest(self) -> None:
        region = REGIONS["jp"]
        style = STYLES["sans"]
        with tempfile.TemporaryDirectory() as tmp_str:
            dist_dir, manifest = _export_tiny_static_matrix(Path(tmp_str), [70], [400])
            ttf_path = manifest[0].ttf_path
            with TTFont(ttf_path) as sf:
                sf["name"].names = [
                    n for n in sf["name"].names if n.nameID not in (1, 16)
                ]
                sf.save(ttf_path)

            missing_file_entry = replace(
                manifest[0], ttf_path=ttf_path.parent / "DoesNotExist.ttf"
            )
            bad_manifest = [manifest[0], missing_file_entry]

            bail_errors = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=bad_manifest,
                expected_wdth=[70],
                expected_wght=[400, 700],
                quiet=True,
                bail=True,
            )
            full_errors = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=bad_manifest,
                expected_wdth=[70],
                expected_wght=[400, 700],
                quiet=True,
                bail=False,
            )

            empty_bail = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=[],
                expected_wdth=[70],
                expected_wght=[400],
                quiet=True,
                bail=True,
            )
            empty_full = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=[],
                expected_wdth=[70],
                expected_wght=[400],
                quiet=True,
                bail=False,
            )

        self.assertTrue(
            any(
                "duplicate" in e and "(wdth=70, wght=400) x2" in e for e in bail_errors
            ),
            f"Expected duplicate error with bail=True, got: {bail_errors}",
        )
        self.assertTrue(
            any("missing" in e and "(wdth=70, wght=700)" in e for e in bail_errors),
            f"Expected missing error with bail=True, got: {bail_errors}",
        )
        self.assertFalse(
            any(
                "DoesNotExist.ttf" in e or "missing required English nameID" in e
                for e in bail_errors
            ),
            f"Expected bail=True to stop before disk/TTF checks, got: {bail_errors}",
        )

        self.assertTrue(
            any("DoesNotExist.ttf" in e for e in full_errors),
            f"Expected missing file error with bail=False, got: {full_errors}",
        )
        self.assertTrue(
            any("missing required English nameID" in e for e in full_errors),
            f"Expected missing nameID error with bail=False, got: {full_errors}",
        )

        self.assertEqual(empty_bail, ["[GenSouSansJP] Static manifest is empty"])
        self.assertTrue(
            any("Static manifest is empty" in e for e in empty_full),
            f"Expected empty manifest error with bail=False, got: {empty_full}",
        )
        self.assertTrue(
            any("missing" in e and "(wdth=70, wght=400)" in e for e in empty_full),
            f"Expected missing coordinate error with bail=False, got: {empty_full}",
        )

    def test_rejects_swapped_ttf_paths_and_duplicate_paths_against_ttf_metadata(
        self,
    ) -> None:
        region = REGIONS["jp"]
        style = STYLES["sans"]
        with tempfile.TemporaryDirectory() as tmp_str:
            dist_dir, manifest = _export_tiny_static_matrix(
                Path(tmp_str), [70, 80, 88], [400, 900]
            )
            by_coord = {(m.wdth, m.wght): m for m in manifest}

            # Swap wght=400 and wght=900 ttf_path entries (same file set on disk)
            swapped_weight = [
                replace(m, ttf_path=by_coord[(70, 900)].ttf_path)
                if (m.wdth, m.wght) == (70, 400)
                else replace(m, ttf_path=by_coord[(70, 400)].ttf_path)
                if (m.wdth, m.wght) == (70, 900)
                else m
                for m in manifest
            ]
            errs_weight = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=swapped_weight,
                expected_wdth=[70, 80, 88],
                expected_wght=[400, 900],
                quiet=True,
            )
            self.assertTrue(
                any("OS/2.usWeightClass" in e and "nameID 6" in e for e in errs_weight),
                f"Expected weight and nameID 6 mismatch, got: {errs_weight}",
            )

            # Swap wdth=80 and wdth=88 (same usWidthClass=4, caught via nameID 6)
            swapped_width = [
                replace(m, ttf_path=by_coord[(88, 400)].ttf_path)
                if (m.wdth, m.wght) == (80, 400)
                else replace(m, ttf_path=by_coord[(80, 400)].ttf_path)
                if (m.wdth, m.wght) == (88, 400)
                else m
                for m in manifest
            ]
            errs_width = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=swapped_width,
                expected_wdth=[70, 80, 88],
                expected_wght=[400, 900],
                quiet=True,
            )
            self.assertTrue(
                any("nameID 6" in e for e in errs_width),
                f"Expected nameID 6 mismatch for wdth 80/88 swap, got: {errs_width}",
            )

            # All entries pointing to the same TTF
            single_ttf = by_coord[(70, 400)].ttf_path
            aliased = [replace(m, ttf_path=single_ttf) for m in manifest]
            errs_alias = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=aliased,
                expected_wdth=[70, 80, 88],
                expected_wght=[400, 900],
                quiet=True,
            )
            self.assertTrue(
                any("duplicate ttf_path" in e for e in errs_alias),
                f"Expected duplicate ttf_path error, got: {errs_alias}",
            )

    def test_rejects_extra_ttf_files_on_disk(self) -> None:
        region = REGIONS["jp"]
        style = STYLES["sans"]
        with tempfile.TemporaryDirectory() as tmp_str:
            dist_dir, manifest = _export_tiny_static_matrix(
                Path(tmp_str), [70], [400, 700]
            )
            by_coord = {(m.wdth, m.wght): m for m in manifest}
            single_manifest = [by_coord[(70, 400)]]

            errs_with_manifest = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=single_manifest,
                expected_wdth=[70],
                expected_wght=[400],
                quiet=True,
            )
            self.assertTrue(
                any(
                    "Extra static font(s) on disk" in e
                    and "GenSouSansJPExtraCond-Bold.ttf" in e
                    for e in errs_with_manifest
                ),
                f"Expected extra-on-disk error with manifest, got: {errs_with_manifest}",
            )

            errs_without_manifest = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=None,
                expected_wdth=[70],
                expected_wght=[400],
                quiet=True,
            )
            self.assertTrue(
                any(
                    "Extra static font(s) on disk" in e
                    and "GenSouSansJPExtraCond-Bold.ttf" in e
                    for e in errs_without_manifest
                ),
                f"Expected extra-on-disk error without manifest, got: {errs_without_manifest}",
            )

            # An unreadable stray .ttf on disk is reported as extra without crashing TTFont
            stray = dist_dir / region.key / "static" / style.key / "unrelated.ttf"
            stray.write_bytes(b"")
            errs_stray = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=manifest,
                expected_wdth=[70],
                expected_wght=[400, 700],
                quiet=True,
                bail=False,
            )
            self.assertTrue(
                any("unrelated.ttf" in e for e in errs_stray),
                f"Expected stray unrelated.ttf error without TTLibError, got: {errs_stray}",
            )

    def test_rejects_manifest_entry_pointing_outside_static_dir(self) -> None:
        region = REGIONS["jp"]
        style = STYLES["sans"]
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_root = Path(tmp_str)
            dist_dir, manifest = _export_tiny_static_matrix(tmp_root, [70], [400, 700])
            outside_ttf = tmp_root / "elsewhere.ttf"
            manifest[1].ttf_path.replace(outside_ttf)
            shifted_manifest = [manifest[0], replace(manifest[1], ttf_path=outside_ttf)]

            errs = verify_static_fonts(
                region=region,
                style=style,
                dist_dir=dist_dir,
                static_manifest=shifted_manifest,
                expected_wdth=[70],
                expected_wght=[400, 700],
                quiet=True,
            )
            self.assertTrue(
                any("elsewhere.ttf" in e and "Missing 1/2" in e for e in errs),
                f"Expected bidirectional missing-from-dir error, got: {errs}",
            )

    def test_verify_style_loads_manifest_from_disk_when_not_supplied(self) -> None:
        from unittest.mock import patch

        from scripts.verify import verify as verify_mod

        region = REGIONS["jp"]
        style = STYLES["sans"]
        with (
            tempfile.TemporaryDirectory() as tmp_str,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            tmp_root = Path(tmp_str)
            sources_dir = tmp_root / "sources"
            dist_dir, _ = _export_tiny_static_matrix(tmp_root, [70], [400])
            src_path = style.source_path(sources_dir, region)
            src_path.parent.mkdir(parents=True, exist_ok=True)
            vf_path = dist_dir / region.key / "variable" / "GenSouSansJP-VF.ttf"
            vf_path.parent.mkdir(parents=True, exist_ok=True)
            write_tiny_vf(src_path)
            write_tiny_vf(vf_path)

            manifest_file = (
                dist_dir / region.key / "static" / style.key / "manifest-sans.json"
            )
            manifest_file.unlink()

            with (
                patch.object(verify_mod, "verify_source_sha256"),
                patch.object(
                    verify_mod,
                    "_check_cmap_and_glyph_order",
                    return_value=({0x61: "a"}, [("a", "a")], {"a": 0x61}),
                ),
                patch.object(
                    verify_mod, "check_opentype_table_invariants", return_value=True
                ),
                patch.object(
                    verify_mod, "check_gpos_gdef_invariants", return_value=True
                ),
            ):
                errs = verify_mod.verify_style(
                    region=region,
                    style=style,
                    sources_dir=sources_dir,
                    dist_dir=dist_dir,
                    check_static=True,
                    static_manifest=None,
                    expected_wdth=[70],
                    expected_wght=[400],
                    bail=True,
                )

            self.assertTrue(
                any("Missing static manifest" in e for e in errs),
                f"Expected missing static manifest error from verify_style, got: {errs}",
            )

            # With default arguments (static_manifest=None, expected_wdth=None, expected_wght=None),
            # a partial 1-font manifest on disk must fail against the default 16-font matrix.
            d2_root = tmp_root / "d2"
            d2_root.mkdir()
            dist_dir2, _ = _export_tiny_static_matrix(d2_root, [70], [400])
            vf_path2 = style.vf_path(dist_dir2, region)
            vf_path2.parent.mkdir(parents=True, exist_ok=True)
            write_tiny_vf(vf_path2)
            with (
                patch.object(verify_mod, "verify_source_sha256"),
                patch.object(
                    verify_mod,
                    "_check_cmap_and_glyph_order",
                    return_value=({0x61: "a"}, [("a", "a")], {"a": 0x61}),
                ),
                patch.object(
                    verify_mod, "check_opentype_table_invariants", return_value=True
                ),
                patch.object(
                    verify_mod, "check_gpos_gdef_invariants", return_value=True
                ),
            ):
                errs_default = verify_mod.verify_style(
                    region=region,
                    style=style,
                    sources_dir=sources_dir,
                    dist_dir=dist_dir2,
                    check_static=True,
                    bail=True,
                )
            self.assertTrue(
                any("missing expected coordinate pair" in e for e in errs_default),
                f"Expected default 16-font matrix failure from verify_style(), got: {errs_default}",
            )


if __name__ == "__main__":
    unittest.main()
