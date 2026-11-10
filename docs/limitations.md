# Differences from Source Han in v0.100

`GenSou Sans JP` and `GenSou Serif JP` `v0.100` remove layout tables and unmapped glyphs from upstream `SourceHanSansJP-VF.otf` and `SourceHanSerifJP-VF.otf` during the build. Because of this, several upstream OpenType features do not operate even at normal width (`wdth=100`). This document records the tables and features omitted from `v0.100`.

* [日本語](./limitations.ja.md)


## Which OpenType tables and features the build omits

`prepare_working_font()` in [`scripts/build/vf_tables.py`](../scripts/build/vf_tables.py) deletes six vertical and substitution tables (`BASE`, `GSUB`, `VORG`, `vhea`, `vmtx`, and `VVAR`) from the upstream OTF, retains horizontal `GPOS` and `GDEF`, and filters `cmap` down to the Unicode Format 4 and Format 12 subtables.


### `GPOS` and `GDEF` kerning and punctuation spacing

The upstream `GPOS` table contains eight features across 10 lookups, along with a single-axis `GDEF` `ItemVariationStore` (`VarStore`) that interpolates positioning deltas across weights. GenSou Fonts retain the four horizontal features (`palt`, `halt`, `kern`, and `mark` across five lookups) and omit the four vertical features (`vert`, `vpal`, `vhal`, and `vkrn`):

* Four horizontal features are rebuilt over two axes (`wght` and `wdth`) in `GDEF.VarStore`:
  * `palt` trims left and right sidebearings on 309 mapped kana, full-width punctuation, and symbol glyphs in Sans (316 in Serif) for proportional setting.
  * `halt` removes the half-em blank space from 42 mapped punctuation (`、。`), bracket (`「」（）`), and middle dot glyphs in Sans (43 in Serif) so they occupy `0.5 em` (`500 UPM`) at `wdth=100` and `350 UPM` at `wdth=70`.
  * `kern` adjusts pair spacing across specific glyph pairs and glyph classes for Latin, digits, kana, and punctuation (552 mapped glyphs in Sans, 612 in Serif).
  * `mark` attaches 6 combining diacritical marks (Bopomofo tone marks `U+02EA`, `U+02EB`, `U+0300`, `U+0301`, `U+0307`, and `U+030C`) to 47 mapped Bopomofo base glyph anchors.
* Four vertical features (`vert`, `vpal`, `vhal`, and `vkrn`) are omitted along with the vertical metric tables.

In [`scripts/build/vf_synthesis.py`](../scripts/build/vf_synthesis.py), `classify_yakumono()`, `is_fullwidth_kana()`, and `transform_condensed_glyph()` scale the sidebearings of full-width brackets and punctuation (`0.28` / `0.75` for opening and closing punctuation, `0.48` for centered punctuation) and trim excess sidebearings on full-width kana down to `35%` (with a `10 UPM` per-side floor) at `wdth=70`, writing the resulting widths directly into the glyph outlines, `hmtx`, and `HVAR`. `build_master_gpos_gdef()` in [`scripts/build/vf_tables.py`](../scripts/build/vf_tables.py) resolves horizontal lookup indices dynamically from `FeatureList` and builds a two-axis `GDEF.VarStore` (5 regions) so `palt`, `halt`, `kern`, and `mark` match upstream at `wdth=100` and scale at `wdth=70` by feature:

* `palt` (`SinglePos`, LookupType 1) measures each glyph's normal and condensed sidebearings (`lsb100`, `rsb100`, `lsb70`, `rsb70`) from `transform_condensed_glyph()` at each master weight, scales the left and right adjustments (`dl100 = xp100` and `dr100 = xa100 - xp100`) by `min(1.0, max(0.0, lsb70) / lsb100)` and `min(1.0, max(0.0, rsb70) / rsb100)` (or `0.0` when the `wdth=100` sidebearing is `<= 0.0`), clamps negative adjustments to `-round(max(0.0, lsb70))` and `-round(max(0.0, rsb70))`, and sets `XPlacement = dl70` and `XAdvance = dl70 + dr70`.
* `halt` (`SinglePos`, LookupType 1) sets `XAdvance = round((adv100 + xa100) * target_wdth_ratio) - adv_cond` from the master `hmtx` advance widths (`adv100`, `adv_cond`) so condensed yakumono reach the proportional half-cell target (`350 UPM` at `wdth=70`) without double-attenuating the base sidebearing trim, and sets `XPlacement = round(XAdvance * (xp100 / xa100))` (or `round(xp100 * target_wdth_ratio)` when `xa100 == 0`).
* `mark` (`MarkBasePos`, LookupType 4) scales mark and base anchor `XCoordinate` values at `wdth=70` by `target_wdth_ratio` (`0.70`) while keeping `YCoordinate` unchanged.
* `kern` (`PairPos`, LookupType 2 wrapped in `ExtensionPos` LookupType 9) scales Format 1 glyph-pair `Value1.XAdvance` adjustments at `wdth=70` by `kana_sb_scale` (`0.35`) when either glyph matches `is_fullwidth_kana()` and by `prop_sb_scale` (`0.76`) otherwise; Format 2 class-pair subtables scale `Value1.XAdvance` by `kana_sb_scale` (`0.35`) when either class contains a glyph matching `is_fullwidth_kana()` and by `prop_sb_scale` (`0.76`) otherwise.


### `GSUB` glyph substitutions and unmapped glyphs

Upstream `SourceHanSansJP-VF.otf` (17,944 glyphs) and `SourceHanSerifJP-VF.otf` (17,923 glyphs) map 16,100 base glyphs in Sans (after restoring `U+553E`) and 16,090 base glyphs in Serif through Unicode `cmap` Format 4 and Format 12. The remaining 1,844 glyphs in Sans and 1,833 glyphs in Serif are unmapped glyphs referenced only by `GSUB` lookups or `cmap` Format 14 variation sequences.

`build_variable_font()` in [`scripts/build/build_vf.py`](../scripts/build/build_vf.py) synthesizes only `cmap`-mapped glyphs and drops `GSUB`, so 16 upstream `GSUB` features do not operate (counts below are measured on `SourceHanSansJP-VF.otf`):

* Four features switch between JIS kanji glyph standards:
  * `jp78` substitutes 585 glyphs (373 unmapped) with JIS C 6226-1978 forms such as 丈, 交, 使, 侠, and 侭.
  * `jp83` substitutes 386 glyphs (373 unmapped) with JIS X 0208-1983 forms.
  * `jp90` substitutes 160 glyphs (160 unmapped) with JIS X 0208-1990 forms such as 倦, 僅, 儲, 兎, and 冤.
  * `nlck` substitutes 215 glyphs (0 unmapped) with National Language Council (2000) printed standard forms such as `剥` to `剝`, `叱` to `𠮟`, and `侠` to `俠`. The target codepoints themselves are mapped in `cmap` and remain available directly.
* Three features substitute glyph width variants:
  * `pwid` replaces 220 full-width kana, punctuation, and alphanumeric glyphs (22 unmapped) with dedicated proportional glyphs.
  * `fwid` replaces 254 half-width ASCII characters and spaces (6 unmapped) with full-width glyphs such as `！`, `＂`, `＃`, and `U+2003`.
  * `hwid` replaces 222 full-width alphanumeric, punctuation, and katakana glyphs (113 unmapped) with dedicated `500 UPM` half-width glyphs.
* Three features handle ligatures and glyph composition:
  * `liga` replaces 5 ASCII sequences (`ff`, `fi`, `fl`, `ffi`, and `ffl`) with Latin ligatures (`ﬀ`, `ﬁ`, `ﬂ`, `ﬃ`, and `ﬄ`). The precomposed ligature codepoints `U+FB00..U+FB04` remain mapped in `cmap`.
  * `dlig` replaces 295 character sequences (0 unmapped) with discretionary ligatures and squared CJK words such as `!!` to `‼`, `!?` to `⁉`, `0点` to `㍘`, `10日` to `㏩`, `株式会社` to `㍿`, and `令和` to `㋿`. The target Unicode codepoints remain mapped in `cmap`.
  * `ccmp` precomposes 40 sequences (34 unmapped), including three consecutive em dashes into a three-em dash (`⸻`) and accented Latin letters such as `M̀` and `Ê̄`.
* Two features (`vert` and `vrt2`) substitute 380 glyphs (343 unmapped) with vertical punctuation, rotated brackets, vertical prolonged sound marks, and right-aligned small kana.
* Four features provide ruby, locale, historical, and alternate lookups:
  * `ruby` substitutes 5 Bopomofo tone marks (0 unmapped) in the upstream JP subset.
  * `locl` substitutes 28 locale-specific glyphs (27 unmapped), including regional quotation marks (`"` and `'`) and tabular digits.
  * `hist` substitutes 1 Bopomofo character (`ㄧ`, 1 unmapped) with its vertical stroke form.
  * `aalt` exposes 1,121 alternates (634 unmapped) to glyph palettes in desktop publishing applications.


### Vertical layout tables and features

The build removes all vertical metric tables (`vhea`, `vmtx`, `VORG`, and `VVAR`) and all vertical `GSUB` and `GPOS` features (`vert`, `vrt2`, `vpal`, `vhal`, and `vkrn`).

* The `wdth` axis scales horizontal advance widths (`hmtx`) from `1000 UPM` to `700 UPM` while keeping vertical stem thickness balanced for horizontal lines. Applying `wdth` directly to vertical text narrows the column width without condensing the `1000 UPM` vertical advance height along the inline direction.
* Because `GSUB` `vert` and the 343 unmapped vertical glyphs are absent, setting `writing-mode: vertical-rl` in CSS leaves periods and commas (`、。`) in their bottom-left horizontal positions and leaves brackets (`「」（）`) and prolonged sound marks (`ー`) unrotated in several environments.


### Ideographic Variation Sequences in `cmap` Format 14

* The upstream `cmap` Format 14 (Unicode Variation Sequences) subtable defines 14,795 mappings across 17 variation selectors (`U+E0100..U+E0110`), including 1,473 non-default glyph variants and 1,220 unmapped glyphs referenced only from Format 14.
* GenSou Fonts retain only `cmap` Format 4 (BMP) and Format 12 (UCS-4), so characters followed by a variation selector render with their base glyph.
* Upstream `SourceHanSansJP-VF.otf` (`v2.005`) omits the Jōyō and JIS Level 1 kanji `唾` (`U+553E`) from `cmap` Format 4 and Format 12 and maps it only in Format 14 (`U+553E U+E0100` to `glyph03714`). `patch_unmapped_uvs_base_chars()` in [`scripts/build/vf_tables.py`](../scripts/build/vf_tables.py) copies `U+553E` into Format 4 and Format 12 before deleting Format 14.


### The `BASE` table

* Upstream `BASE` defines horizontal and vertical baseline coordinates for `icfb` and `icft` (CJK ideographic face bottom and top), `ideo` (ideographic em-box bottom and left at `-120 UPM`), and `romn` (Latin baseline at `0 UPM`).
* Web browsers and standard applications calculate baselines from `hhea` and `OS/2` (`sTypoAscender = 880`, `sTypoDescender = -120`), so rendering is unaffected there. Desktop publishing applications such as Adobe InDesign cannot reference `icfb` and `icft` when aligning mixed typefaces by ideographic face bounds.


### `CFF2` to TrueType `glyf` conversion and hinting

* Upstream Source Han VF stores cubic Bezier outlines in `CFF2` with fixed-point interpolation deltas. GenSou Fonts convert outlines to quadratic TrueType `glyf` and `gvar` splines using `Cu2QuMultiPen(max_err=1.0)` and round control points to integer `1 UPM` coordinates. Even at `wdth=100, wght=400`, converted curve points and interpolated positions can differ from upstream `CFF2` by up to $\pm 1\text{ UPM}$ (`1/1000 em`).
* Converting from `CFF2` to `glyf` drops PostScript stem hints (`BlueValues`, `StemSnapH`, and `StemSnapV`), and the build does not add TrueType bytecode instructions. Instead, `assemble_master_ttfonts()` writes a `gasp` table (`{0xFFFF: 0x000F}`) that enables symmetric grid-fitting and symmetric grayscale antialiasing in DirectWrite, GDI, and FreeType, and `_synthesize_glyph_chunk()` sets `OVERLAP_SIMPLE` (`0x40`) on every non-empty glyph to prevent fill dropouts on overlapping strokes.
