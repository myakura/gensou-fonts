import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from scripts.tools.preview import (
    MAX_GLYPH_CANVAS_SIZE,
    MAX_SPECIMEN_PRESETS,
    apply_gpos_layout,
    parse_codepoint,
    parse_features,
    parse_presets,
    render_glyph_diff,
    render_line_specimen,
    write_png_atomic,
)
from tests.font_fixtures import write_tiny_vf


class PreviewValidationTest(unittest.TestCase):
    def test_parse_presets_rejects_empty_elements(self) -> None:
        for bad in ("", "100:400,", ",100:400", "100:400,,70:700"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_presets(bad)

    def test_parse_presets_rejects_too_many_presets(self) -> None:
        too_many_spec = ",".join(["100:400"] * (MAX_SPECIMEN_PRESETS + 1))
        with self.assertRaisesRegex(ValueError, "Too many presets"):
            parse_presets(too_many_spec)

    def test_render_glyph_diff_and_line_specimen_reject_out_of_range_dimensions(
        self,
    ) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_root = Path(tmp_str)
            for bad_size in (16, MAX_GLYPH_CANVAS_SIZE + 1):
                with (
                    self.subTest(bad_size=bad_size),
                    self.assertRaisesRegex(ValueError, "Canvas size"),
                ):
                    render_glyph_diff(
                        "jp",
                        "sans",
                        0x5F23,
                        900.0,
                        100.0,
                        bad_size,
                        tmp_root / "out.png",
                        repo_root / "sources",
                        tmp_root,
                    )
            with self.assertRaisesRegex(ValueError, "Specimen dimensions"):
                render_line_specimen(
                    "jp",
                    "sans",
                    "a",
                    [(100.0, 400.0)],
                    5.0,
                    tmp_root / "tall.png",
                    tmp_root,
                )

            vf_path = tmp_root / "jp" / "variable" / "GenSouSansJP-VF.ttf"
            vf_path.parent.mkdir(parents=True, exist_ok=True)
            write_tiny_vf(vf_path, advance=500)
            with self.assertRaisesRegex(ValueError, "Specimen dimensions"):
                render_line_specimen(
                    "jp",
                    "sans",
                    "a" * 40,
                    [(100.0, 400.0)],
                    1.0,
                    tmp_root / "wide.png",
                    tmp_root,
                )

            for bad_scale in (0.0, -0.5, float("nan"), float("inf")):
                with (
                    self.subTest(bad_scale=bad_scale),
                    self.assertRaisesRegex(ValueError, "Scale"),
                ):
                    render_line_specimen(
                        "jp",
                        "sans",
                        "a",
                        [(100.0, 400.0)],
                        bad_scale,
                        tmp_root / "bad_scale.png",
                        tmp_root,
                    )

    def test_parse_codepoint_enforces_unicode_range(self) -> None:
        self.assertEqual(parse_codepoint("弣"), 0x5F23)
        self.assertEqual(parse_codepoint("U+0000"), 0)
        self.assertEqual(parse_codepoint("U+10FFFF"), 0x10FFFF)
        for bad in ("", "U+", "0x", "U+110000", "0x110000", "110000", "U+-1", "-1"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_codepoint(bad)

    def test_render_glyph_diff_resolves_upstream_format14_uvs_base_char(self) -> None:
        from fontTools.fontBuilder import FontBuilder
        from fontTools.pens.ttGlyphPen import TTGlyphPen
        from fontTools.ttLib import newTable
        from fontTools.ttLib.tables._c_m_a_p import CmapSubtable

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_root = Path(tmp_str)
            sources_dir = tmp_root / "sources"
            dist_dir = tmp_root / "dist"
            src_path = sources_dir / "jp" / "SourceHanSansJP-VF.otf"
            vf_path = dist_dir / "jp" / "variable" / "GenSouSansJP-VF.ttf"
            src_path.parent.mkdir(parents=True, exist_ok=True)
            vf_path.parent.mkdir(parents=True, exist_ok=True)

            pen = TTGlyphPen(None)
            pen.moveTo((100, 0))
            pen.lineTo((100, 700))
            pen.lineTo((800, 700))
            pen.lineTo((800, 0))
            pen.closePath()
            rect = pen.glyph()

            # Upstream maps U+553E only via cmap Format 14 to 'glyph03714',
            # while the built VF maps U+553E in Format 4 to 'uni553E'.
            fb_u = FontBuilder(unitsPerEm=1000, isTTF=True)
            fb_u.setupGlyphOrder([".notdef", "glyph03714"])
            fb_u.setupCharacterMap({})
            fb_u.setupGlyf({".notdef": TTGlyphPen(None).glyph(), "glyph03714": rect})
            fb_u.setupHorizontalMetrics(
                {".notdef": (500, 0), "glyph03714": (1000, 100)}
            )
            fb_u.setupHorizontalHeader(ascent=880, descent=-120)
            fb_u.setupNameTable({"familyName": "Upstream", "styleName": "Regular"})
            fb_u.setupOS2()
            fb_u.setupPost()
            fb_u.setupFvar(axes=[("wght", 250, 400, 900, "Weight")], instances=[])
            gvar_u = newTable("gvar")
            gvar_u.variations = {".notdef": [], "glyph03714": []}
            fb_u.font["gvar"] = gvar_u
            uvs = CmapSubtable.newSubtable(14)
            uvs.platformID = 0
            uvs.platEncID = 5
            uvs.language = 0
            uvs.cmap = {}
            uvs.uvsDict = {0xE0100: [(0x553E, "glyph03714")]}
            fb_u.font["cmap"].tables.append(uvs)
            fb_u.save(str(src_path))

            fb_o = FontBuilder(unitsPerEm=1000, isTTF=True)
            fb_o.setupGlyphOrder([".notdef", "uni553E"])
            fb_o.setupCharacterMap({0x553E: "uni553E"})
            fb_o.setupGlyf({".notdef": TTGlyphPen(None).glyph(), "uni553E": rect})
            fb_o.setupHorizontalMetrics({".notdef": (500, 0), "uni553E": (1000, 100)})
            fb_o.setupHorizontalHeader(ascent=880, descent=-120)
            fb_o.setupNameTable({"familyName": "Output", "styleName": "Regular"})
            fb_o.setupOS2()
            fb_o.setupPost()
            fb_o.setupFvar(
                axes=[
                    ("wght", 250, 400, 900, "Weight"),
                    ("wdth", 70, 100, 100, "Width"),
                ],
                instances=[],
            )
            gvar_o = newTable("gvar")
            gvar_o.variations = {".notdef": [], "uni553E": []}
            fb_o.font["gvar"] = gvar_o
            fb_o.save(str(vf_path))

            out_png = tmp_root / "u553e.png"
            u_only, o_only = render_glyph_diff(
                "jp", "sans", 0x553E, 400.0, 100.0, 64, out_png, sources_dir, dist_dir
            )
            self.assertEqual((u_only, o_only), (0, 0))
            self.assertTrue(out_png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

    def test_render_line_specimen_sizes_width_from_shaped_advance_for_wide_glyphs(
        self,
    ) -> None:
        from fontTools.fontBuilder import FontBuilder
        from fontTools.pens.ttGlyphPen import TTGlyphPen
        from fontTools.ttLib import newTable

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_root = Path(tmp_str)
            vf_path = tmp_root / "jp" / "variable" / "GenSouSansJP-VF.ttf"
            vf_path.parent.mkdir(parents=True, exist_ok=True)

            pen = TTGlyphPen(None)
            pen.moveTo((100, 300))
            pen.lineTo((100, 500))
            pen.lineTo((2400, 500))
            pen.lineTo((2400, 300))
            pen.closePath()
            wide_dash = pen.glyph()

            fb = FontBuilder(unitsPerEm=1000, isTTF=True)
            fb.setupGlyphOrder([".notdef", "threeemdash"])
            fb.setupCharacterMap({0x2E3B: "threeemdash"})
            fb.setupGlyf(
                {".notdef": TTGlyphPen(None).glyph(), "threeemdash": wide_dash}
            )
            fb.setupHorizontalMetrics({".notdef": (500, 0), "threeemdash": (2459, 100)})
            fb.setupHorizontalHeader(ascent=880, descent=-120)
            fb.setupNameTable({"familyName": "Wide", "styleName": "Regular"})
            fb.setupOS2()
            fb.setupPost()
            fb.setupFvar(
                axes=[
                    ("wght", 250, 400, 900, "Weight"),
                    ("wdth", 70, 100, 100, "Width"),
                ],
                instances=[],
            )
            gvar = newTable("gvar")
            gvar.variations = {".notdef": [], "threeemdash": []}
            fb.font["gvar"] = gvar
            fb.save(str(vf_path))

            out_png = tmp_root / "wide_dash.png"
            render_line_specimen(
                "jp", "sans", "⸻", [(100.0, 400.0)], 0.12, out_png, tmp_root
            )
            png_data = out_png.read_bytes()
            self.assertTrue(png_data.startswith(b"\x89PNG\r\n\x1a\n"))
            width_px, _ = struct.unpack(">II", png_data[16:24])
            # 2459 UPM * 0.12 = 295.08 px (+ 10 px margin -> 306 px), never clipped to 130 px
            self.assertGreaterEqual(width_px, 305)

    def test_write_png_atomic_cleans_up_tmp_file_on_replace_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            out_path = Path(tmp_str) / "preview.png"
            rgb = np.full((8, 8, 3), 255, dtype=np.uint8)
            with (
                patch.object(Path, "replace", side_effect=OSError("disk full")),
                self.assertRaisesRegex(OSError, "disk full"),
            ):
                write_png_atomic(out_path, rgb)
            self.assertFalse(out_path.exists())
            self.assertEqual(list(Path(tmp_str).glob("*.tmp")), [])

    def test_parse_features_rejects_empty_and_unknown_tags(self) -> None:
        self.assertEqual(parse_features(""), ())
        self.assertEqual(parse_features("palt, kern"), ("palt", "kern"))
        for bad in ("palt,", ",kern", "palt,,kern", "unknown", "palt,vert"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_features(bad)

    def test_apply_gpos_layout_shapes_positions_and_advances_with_uharfbuzz(
        self,
    ) -> None:
        from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
        from fontTools.ttLib import TTFont

        with tempfile.TemporaryDirectory() as tmp_str:
            vf_path = write_tiny_vf(Path(tmp_str) / "Tiny-VF.ttf", advance=500)
            with TTFont(vf_path) as vf:
                addOpenTypeFeaturesFromString(
                    vf,
                    "feature palt { pos a <-40 15 -80 0>; } palt;\n"
                    "feature kern { pos a a -30; } kern;\n",
                )
                vf.save(vf_path)

            loc = {"wght": 400.0, "wdth": 100.0}
            font_bytes = vf_path.read_bytes()

            # Default-on HarfBuzz features such as `kern` remain disabled when not requested.
            expected_base = ([1, 1], [0.0, 0.0], [0.0, 0.0], [500.0, 500.0])
            self.assertEqual(
                apply_gpos_layout(font_bytes, loc, "aa", features=()), expected_base
            )

            self.assertEqual(
                apply_gpos_layout(font_bytes, loc, "aa", features=("palt",)),
                ([1, 1], [-40.0, -40.0], [15.0, 15.0], [420.0, 420.0]),
            )
            self.assertEqual(
                apply_gpos_layout(font_bytes, loc, "aa", features=("kern",)),
                ([1, 1], [0.0, 0.0], [0.0, 0.0], [470.0, 500.0]),
            )
            self.assertEqual(
                apply_gpos_layout(font_bytes, loc, "aa", features=("palt", "kern")),
                ([1, 1], [-40.0, -40.0], [15.0, 15.0], [390.0, 420.0]),
            )

    def test_render_line_specimen_renders_png_via_uharfbuzz(self) -> None:
        from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
        from fontTools.ttLib import TTFont

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_root = Path(tmp_str)
            vf_path = tmp_root / "jp" / "variable" / "GenSouSansJP-VF.ttf"
            vf_path.parent.mkdir(parents=True, exist_ok=True)
            write_tiny_vf(vf_path, advance=500)
            with TTFont(vf_path) as vf:
                addOpenTypeFeaturesFromString(
                    vf,
                    "feature palt { pos a <-40 0 -80 0>; } palt;\n"
                    "feature kern { pos a a -30; } kern;\n",
                )
                vf.save(vf_path)

            out_plain = tmp_root / "plain.png"
            out_shaped = tmp_root / "shaped.png"
            presets = [(100.0, 400.0), (70.0, 900.0)]
            render_line_specimen(
                "jp", "sans", "aa", presets, 0.1, out_plain, tmp_root, features=()
            )
            render_line_specimen(
                "jp",
                "sans",
                "aa",
                presets,
                0.1,
                out_shaped,
                tmp_root,
                features=("palt", "kern"),
            )

            plain_bytes = out_plain.read_bytes()
            shaped_bytes = out_shaped.read_bytes()
            self.assertTrue(plain_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertTrue(shaped_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertNotEqual(plain_bytes, shaped_bytes)

    def test_cli_converts_parse_value_errors_into_parser_error(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        preview_script = str(repo_root / "scripts" / "tools" / "preview.py")
        with tempfile.TemporaryDirectory() as tmp_str:
            empty_dir = Path(tmp_str) / "empty"
            cases = [
                ["glyph", "--char", "not-a-hex", "-o", "out.png"],
                ["glyph", "--char", "U+110000", "-o", "out.png"],
                ["glyph", "--char", "a", "--size", "10", "-o", "out.png"],
                ["glyph", "--char", "a", "--wdth", "60", "-o", "out.png"],
                [
                    "glyph",
                    "--char",
                    "a",
                    "--sources-dir",
                    str(empty_dir),
                    "--dist-dir",
                    str(empty_dir),
                    "-o",
                    "out.png",
                ],
                ["line", "--text", "あ", "--presets", "100:400,", "-o", "out.png"],
                ["line", "--text", "あ", "--presets", "bad", "-o", "out.png"],
                ["line", "--text", "あ", "--features", "unknown", "-o", "out.png"],
                ["line", "--text", "あ", "--scale", "nan", "-o", "out.png"],
                ["line", "--text", "あ", "--scale", "inf", "-o", "out.png"],
                [
                    "line",
                    "--text",
                    "あ",
                    "--dist-dir",
                    str(empty_dir),
                    "-o",
                    "out.png",
                ],
            ]
            for argv in cases:
                with self.subTest(argv=argv):
                    res = subprocess.run(
                        [sys.executable, preview_script, *argv],
                        cwd=repo_root,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(res.returncode, 2, msg=res.stderr)
                    self.assertNotIn("Traceback", res.stderr)


class PreviewOutputCollisionTest(unittest.TestCase):
    PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

    def _make_disposable_inputs(self, tmp_root: Path) -> tuple[Path, Path, Path, Path]:
        sources_dir = tmp_root / "sources"
        dist_dir = tmp_root / "dist"
        src_path = sources_dir / "jp" / "SourceHanSansJP-VF.otf"
        vf_path = dist_dir / "jp" / "variable" / "GenSouSansJP-VF.ttf"
        src_path.parent.mkdir(parents=True, exist_ok=True)
        vf_path.parent.mkdir(parents=True, exist_ok=True)
        write_tiny_vf(src_path, advance=500)
        write_tiny_vf(vf_path, advance=450)
        return sources_dir, dist_dir, src_path, vf_path

    def _collect_alias_paths(
        self, tmp_root: Path, target: Path, prefix: str
    ) -> list[tuple[str, Path, Path | None]]:
        """Build `(label, output_path, missing_dir_that_must_not_be_created)` cases."""
        symlink_file = tmp_root / f"{prefix}-symlink.png"
        symlink_file.symlink_to(target)

        symlink_dir = tmp_root / f"{prefix}-dir-link"
        symlink_dir.symlink_to(target.parent)

        hardlink_file = tmp_root / f"{prefix}-hardlink.png"
        os.link(target, hardlink_file)

        missing_dir = target.parent / f"missing-{prefix}"
        cases: list[tuple[str, Path, Path | None]] = [
            ("direct", target, None),
            (
                "dotdot-existing",
                target.parent / ".." / target.parent.name / target.name,
                None,
            ),
            ("dotdot-missing", missing_dir / ".." / target.name, missing_dir),
            ("relative", Path(os.path.relpath(target)), None),
            ("symlink-file", symlink_file, None),
            ("symlink-dir", symlink_dir / target.name, None),
            ("hardlink", hardlink_file, None),
        ]

        lower_variant = target.with_name(target.name.lower())
        if (
            lower_variant != target
            and lower_variant.exists()
            and lower_variant.samefile(target)
        ):
            missing_case_dir = target.parent / f"missing-case-{prefix}"
            cases.append(("case-alias", lower_variant, None))
            cases.append(
                (
                    "case-alias-dotdot-missing",
                    missing_case_dir / ".." / lower_variant.name,
                    missing_case_dir,
                )
            )
        return cases

    def test_line_rejects_output_targeting_input_vf_and_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_root = Path(tmp_str)
            _, dist_dir, _, vf_path = self._make_disposable_inputs(tmp_root)
            expected_bytes = vf_path.read_bytes()

            for label, bad_out, missing_dir in self._collect_alias_paths(
                tmp_root, vf_path, "line-vf"
            ):
                with self.subTest(case=label):
                    with self.assertRaisesRegex(
                        ValueError, "must not overwrite input font"
                    ):
                        render_line_specimen(
                            "jp",
                            "sans",
                            "a",
                            [(100.0, 400.0)],
                            0.1,
                            bad_out,
                            dist_dir,
                        )
                    self.assertEqual(vf_path.read_bytes(), expected_bytes)
                    if missing_dir is not None:
                        self.assertFalse(missing_dir.exists())
                    self.assertEqual(list(vf_path.parent.glob("*.tmp")), [])

    def test_glyph_rejects_output_targeting_upstream_or_vf_and_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_root = Path(tmp_str)
            sources_dir, dist_dir, src_path, vf_path = self._make_disposable_inputs(
                tmp_root
            )
            expected_src = src_path.read_bytes()
            expected_vf = vf_path.read_bytes()

            targets = [
                ("upstream", src_path),
                ("vf", vf_path),
            ]
            for target_label, target_path in targets:
                for alias_label, bad_out, missing_dir in self._collect_alias_paths(
                    tmp_root, target_path, f"glyph-{target_label}"
                ):
                    with self.subTest(target=target_label, case=alias_label):
                        with self.assertRaisesRegex(
                            ValueError, "must not overwrite input font"
                        ):
                            render_glyph_diff(
                                "jp",
                                "sans",
                                ord("a"),
                                400.0,
                                100.0,
                                64,
                                bad_out,
                                sources_dir,
                                dist_dir,
                            )
                        self.assertEqual(src_path.read_bytes(), expected_src)
                        self.assertEqual(vf_path.read_bytes(), expected_vf)
                        if missing_dir is not None:
                            self.assertFalse(missing_dir.exists())

    def test_rejects_output_targeting_real_file_behind_symlinked_input(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_root = Path(tmp_str)
            store_dir = tmp_root / "store"
            store_dir.mkdir()
            real_src = write_tiny_vf(store_dir / "real-src.otf", advance=500)
            real_vf = write_tiny_vf(store_dir / "real-vf.ttf", advance=450)
            expected_src = real_src.read_bytes()
            expected_vf = real_vf.read_bytes()

            sources_dir = tmp_root / "sources"
            dist_dir = tmp_root / "dist"
            src_link = sources_dir / "jp" / "SourceHanSansJP-VF.otf"
            vf_link = dist_dir / "jp" / "variable" / "GenSouSansJP-VF.ttf"
            src_link.parent.mkdir(parents=True)
            vf_link.parent.mkdir(parents=True)
            src_link.symlink_to(real_src)
            vf_link.symlink_to(real_vf)

            for bad_out in (real_src, src_link, real_vf, vf_link):
                with (
                    self.subTest(command="glyph", out=bad_out.name),
                    self.assertRaisesRegex(ValueError, "must not overwrite input font"),
                ):
                    render_glyph_diff(
                        "jp",
                        "sans",
                        ord("a"),
                        400.0,
                        100.0,
                        64,
                        bad_out,
                        sources_dir,
                        dist_dir,
                    )
            for bad_out in (real_vf, vf_link):
                with (
                    self.subTest(command="line", out=bad_out.name),
                    self.assertRaisesRegex(ValueError, "must not overwrite input font"),
                ):
                    render_line_specimen(
                        "jp",
                        "sans",
                        "a",
                        [(100.0, 400.0)],
                        0.1,
                        bad_out,
                        dist_dir,
                    )

            self.assertEqual(real_src.read_bytes(), expected_src)
            self.assertEqual(real_vf.read_bytes(), expected_vf)
            self.assertTrue(src_link.is_symlink())
            self.assertTrue(vf_link.is_symlink())

    def test_ordinary_png_output_and_atomic_replace_are_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_root = Path(tmp_str)
            sources_dir, dist_dir, src_path, vf_path = self._make_disposable_inputs(
                tmp_root
            )
            expected_src = src_path.read_bytes()
            expected_vf = vf_path.read_bytes()

            nested_glyph_out = tmp_root / "nested" / "diff.png"
            render_glyph_diff(
                "jp",
                "sans",
                ord("a"),
                400.0,
                100.0,
                64,
                nested_glyph_out,
                sources_dir,
                dist_dir,
            )
            self.assertTrue(
                nested_glyph_out.read_bytes().startswith(self.PNG_SIGNATURE)
            )

            sibling_png = vf_path.parent / "existing-preview.png"
            sibling_png.write_bytes(b"previous-content")
            old_ino = sibling_png.stat().st_ino

            render_line_specimen(
                "jp",
                "sans",
                "a",
                [(100.0, 400.0)],
                0.1,
                sibling_png,
                dist_dir,
            )
            self.assertTrue(sibling_png.read_bytes().startswith(self.PNG_SIGNATURE))
            self.assertNotEqual(sibling_png.stat().st_ino, old_ino)
            self.assertEqual(list(vf_path.parent.glob("*.tmp")), [])
            self.assertEqual(src_path.read_bytes(), expected_src)
            self.assertEqual(vf_path.read_bytes(), expected_vf)

    def test_cli_rejects_input_overwrite_and_allows_ordinary_output(self) -> None:
        repo_root = Path(__file__).resolve().parents[2]
        preview_script = str(repo_root / "scripts" / "tools" / "preview.py")
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_root = Path(tmp_str)
            sources_dir, dist_dir, src_path, vf_path = self._make_disposable_inputs(
                tmp_root
            )
            expected_src = src_path.read_bytes()
            expected_vf = vf_path.read_bytes()

            rejected_cases = [
                (
                    "line-direct",
                    [
                        "line",
                        "--style",
                        "sans",
                        "--text",
                        "a",
                        "--presets",
                        "100:400",
                        "--dist-dir",
                        str(dist_dir),
                        "-o",
                        str(vf_path),
                    ],
                ),
                (
                    "line-relative",
                    [
                        "line",
                        "--style",
                        "sans",
                        "--text",
                        "a",
                        "--presets",
                        "100:400",
                        "--dist-dir",
                        "dist",
                        "-o",
                        "dist/jp/variable/GenSouSansJP-VF.ttf",
                    ],
                ),
                (
                    "glyph-vf",
                    [
                        "glyph",
                        "--style",
                        "sans",
                        "--char",
                        "a",
                        "--wght",
                        "400",
                        "--size",
                        "64",
                        "--sources-dir",
                        str(sources_dir),
                        "--dist-dir",
                        str(dist_dir),
                        "-o",
                        str(vf_path),
                    ],
                ),
                (
                    "glyph-upstream",
                    [
                        "glyph",
                        "--style",
                        "sans",
                        "--char",
                        "a",
                        "--wght",
                        "400",
                        "--size",
                        "64",
                        "--sources-dir",
                        str(sources_dir),
                        "--dist-dir",
                        str(dist_dir),
                        "-o",
                        str(src_path),
                    ],
                ),
            ]
            for label, argv in rejected_cases:
                with self.subTest(case=label):
                    res = subprocess.run(
                        [sys.executable, preview_script, *argv],
                        cwd=tmp_root,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(res.returncode, 2, msg=res.stderr)
                    self.assertNotIn("Traceback", res.stderr)
                    self.assertIn("must not overwrite input font", res.stderr)
                    self.assertEqual(src_path.read_bytes(), expected_src)
                    self.assertEqual(vf_path.read_bytes(), expected_vf)

            ok_line_out = tmp_root / "ok-line.png"
            ok_glyph_out = tmp_root / "ok-glyph.png"
            for label, argv, out_file in (
                (
                    "line-ok",
                    [
                        "line",
                        "--style",
                        "sans",
                        "--text",
                        "a",
                        "--presets",
                        "100:400",
                        "--dist-dir",
                        str(dist_dir),
                        "-o",
                        str(ok_line_out),
                    ],
                    ok_line_out,
                ),
                (
                    "glyph-ok",
                    [
                        "glyph",
                        "--style",
                        "sans",
                        "--char",
                        "a",
                        "--wght",
                        "400",
                        "--size",
                        "64",
                        "--sources-dir",
                        str(sources_dir),
                        "--dist-dir",
                        str(dist_dir),
                        "-o",
                        str(ok_glyph_out),
                    ],
                    ok_glyph_out,
                ),
            ):
                with self.subTest(case=label):
                    res = subprocess.run(
                        [sys.executable, preview_script, *argv],
                        cwd=tmp_root,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(res.returncode, 0, msg=res.stderr)
                    self.assertTrue(
                        out_file.read_bytes().startswith(self.PNG_SIGNATURE)
                    )
            self.assertEqual(src_path.read_bytes(), expected_src)
            self.assertEqual(vf_path.read_bytes(), expected_vf)


if __name__ == "__main__":
    unittest.main()
