# Differences from Source Han in v0.100

`GenSou Sans JP` and `GenSou Serif JP` `v0.100` remove layout tables and unmapped glyphs from upstream `SourceHanSansJP-VF.otf` and `SourceHanSerifJP-VF.otf` during the build. Because of this, several upstream OpenType features do not operate even at normal width (`wdth=100`). This document records the tables and features omitted from `v0.100`.

* [日本語](./limitations.ja.md)


## Which OpenType tables and features the build omits

`prepare_working_font()` in [`scripts/vf_tables.py`](../scripts/vf_tables.py) deletes eight layout and vertical tables from the upstream OTF and keeps only Unicode `cmap` Format 4 and Format 12 subtables:

```python
for tbl in ("BASE", "GPOS", "GSUB", "GDEF", "VORG", "vhea", "vmtx", "VVAR"):
	if tbl in font:
		del font[tbl]
font["cmap"].tables = [t for t in font["cmap"].tables if t.format in (4, 12)]
```


### `GPOS` and `GDEF` kerning and punctuation spacing

The upstream `GPOS` table contains eight features across 10 lookups, along with a `GDEF` `ItemVariationStore` (`VarStore`) that interpolates positioning deltas across weights.

* Four horizontal features adjust inline spacing and mark attachment:
  * `palt` trims left and right sidebearings on 348 kana, full-width punctuation, and symbol glyphs for proportional setting.
  * `halt` removes the half-em blank space from 54 punctuation (`、。`), bracket (`「」（）`), and middle dot glyphs so they occupy `0.5 em` (`500 UPM`).
  * `kern` adjusts pair spacing across 142 specific glyph pairs and 363 glyph classes for Latin, digits, kana, and punctuation.
  * `mark` attaches 6 combining diacritical marks (including combining voiced marks `U+3099` and `U+309A` and tone marks) to base glyph anchors.
* Four vertical features (`vert`, `vpal`, `vhal`, and `vkrn`) adjust mark positions, proportional spacing, half-height punctuation spacing, and pair kerning in vertical writing.

In [`scripts/vf_synthesis.py`](../scripts/vf_synthesis.py), `classify_yakumono()`, `is_fullwidth_kana()`, and `transform_condensed_glyph()` compress the blank side of full-width brackets and punctuation down to `28%` and trim excess sidebearings on full-width kana down to `35%` (with a `10 UPM` per-side floor) at `wdth=70`, writing the resulting widths directly into the glyph outlines, `hmtx`, and `HVAR`. Keeping the upstream `wdth=100` `GPOS` adjustments (such as `-500 UPM` in `halt` and `palt`) would subtract from an already condensed advance width and cause adjacent glyphs to overlap. Retaining `GPOS` requires rebuilding `GDEF.VarStore` over two axes so `palt`, `halt`, and `kern` attenuate toward `wdth=70`.

Because horizontal advance widths live entirely in `hmtx` and `HVAR` without `GPOS` or `GSUB`, splitting the font into `unicode-range` web font subsets never breaks kerning across subset boundaries.


### `GSUB` glyph substitutions and unmapped glyphs

Upstream `SourceHanSansJP-VF.otf` (17,944 glyphs) and `SourceHanSerifJP-VF.otf` (17,923 glyphs) map 16,100 base glyphs in Sans (after restoring `U+553E`) and 16,090 base glyphs in Serif through Unicode `cmap` Format 4 and Format 12. The remaining 1,844 glyphs in Sans and 1,833 glyphs in Serif are unmapped glyphs referenced only by `GSUB` lookups or `cmap` Format 14 variation sequences.

`build_variable_font()` in [`scripts/build_vf.py`](../scripts/build_vf.py) synthesizes only `cmap`-mapped glyphs and drops `GSUB`, so 16 upstream `GSUB` features do not operate (counts below are measured on `SourceHanSansJP-VF.otf`):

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
* Upstream `SourceHanSansJP-VF.otf` (`v2.005`) omits the Jōyō and JIS Level 1 kanji `唾` (`U+553E`) from `cmap` Format 4 and Format 12 and maps it only in Format 14 (`U+553E U+E0100` to `glyph03714`). `patch_unmapped_uvs_base_chars()` in [`scripts/vf_tables.py`](../scripts/vf_tables.py) copies `U+553E` into Format 4 and Format 12 before deleting Format 14.


### The `BASE` table

* Upstream `BASE` defines horizontal and vertical baseline coordinates for `icfb` and `icft` (CJK ideographic face bottom and top), `ideo` (ideographic em-box bottom and left at `-120 UPM`), and `romn` (Latin baseline at `0 UPM`).
* Web browsers and standard applications calculate baselines from `hhea` and `OS/2` (`sTypoAscender = 880`, `sTypoDescender = -120`), so rendering is unaffected there. Desktop publishing applications such as Adobe InDesign cannot reference `icfb` and `icft` when aligning mixed typefaces by ideographic face bounds.


### `CFF2` to TrueType `glyf` conversion and hinting

* Upstream Source Han VF stores cubic Bezier outlines in `CFF2` with fixed-point interpolation deltas. GenSou Fonts convert outlines to quadratic TrueType `glyf` and `gvar` splines using `Cu2QuMultiPen(max_err=1.0)` and round control points to integer `1 UPM` coordinates. Even at `wdth=100, wght=400`, converted curve points and interpolated positions can differ from upstream `CFF2` by up to $\pm 1\text{ UPM}$ (`1/1000 em`).
* Converting from `CFF2` to `glyf` drops PostScript stem hints (`BlueValues`, `StemSnapH`, and `StemSnapV`), and the build does not add TrueType bytecode instructions. Instead, `assemble_master_ttfonts()` writes a `gasp` table (`{0xFFFF: 0x000F}`) that enables symmetric grid-fitting and symmetric grayscale antialiasing in DirectWrite, GDI, and FreeType, and `_synthesize_glyph_chunk()` sets `OVERLAP_SIMPLE` (`0x40`) on every non-empty glyph to prevent fill dropouts on overlapping strokes.
