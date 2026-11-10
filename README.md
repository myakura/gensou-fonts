# GenSou Fonts (ゲンソウフォント)

Two-axis (`wght` x `wdth`) variable and condensed static Japanese font families derived from Adobe Source Han Sans (源ノ角ゴシック) and Source Han Serif (源ノ明朝).

* [日本語 README](./README.ja.md)


## Font families

* `GenSou Sans JP` (`ゲンソウゴシック JP`) is built from `SourceHanSansJP-VF.otf` (`2.005R`, v2.005).
* `GenSou Serif JP` (`ゲンソウ明朝 JP`) is built from `SourceHanSerifJP-VF.otf` (`2.003R`, v2.003).


## Packages and downloads

Each release on [Releases](../../releases) provides two archives per typeface (Sans and Serif):

* `*-Variable-*.zip` contains a single variable `.ttf` file (`GenSouSansJP-VF.ttf` or `GenSouSerifJP-VF.ttf`, with 42 named instances across 6 widths by 7 weights) for environments that support OpenType variation axes.
  * The `wght` (Weight) axis ranges from `250` (ExtraLight) to `900` (Black), with 7 named weights: `ExtraLight` (`250`), `Light` (`300`), `Regular` (`400`), `Medium` (`500`), `SemiBold` (`600`), `Bold` (`700`), and `Black` (`900`).
  * The `wdth` (Width) axis ranges from `70` (ExtraCondensed) to `100` (Normal), with 6 named widths: `ExtraCondensed` (`70`), `Condensed` (`75`), `MediumCondensed` (`80`), `SemiCondensed` (`88`), `Narrow` (`94`), and `Normal` (`100`).
* `*-Static-*.zip` contains 16 pre-instantiated `.ttf` files (4 widths by 4 weights) for applications that do not support variable fonts.
  * The 4 widths are `ExtraCondensed` (`70`), `Condensed` (`75`), `MediumCondensed` (`80`), and `SemiCondensed` (`88`).
  * The 4 weights are `Regular` (`400`), `Medium` (`500`), `Bold` (`700`), and `Black` (`900`).


## Condensed spacing

* At `wdth=70`, horizontal skeleton scaling preserves a target minimum total sidebearing (`lsb + rsb`) of `12 UPM` on CJK ideographs so dense characters do not collide at `Black` (`900`). After TrueType quadratic spline conversion and integer rounding, the verified floor is `10.5 UPM` (`11.7 UPM` in Sans and `11.0 UPM` in Serif at `wdth=70, wght=900`).
* The build retains and synthesizes horizontal `GPOS` features (`palt`, `halt`, `kern`, and `mark`) across both axes (`wght` and `wdth`). As a separate, additional change so condensed text has balanced spacing even when OpenType features are not enabled, full-width brackets (`「」（）`), punctuation (`、。`), middle dots (`・`), and full-width kana also trim their excess whitespace directly in `hmtx` and `HVAR` as `wdth` decreases. At `wdth=70`, punctuation and brackets narrow to `402-682 UPM` and full-width kana narrow to `483-700 UPM` instead of keeping a uniform `700 UPM` cell.


## Documentation

* [Upstream source fonts](./sources/README.md) lists the pinned Source Han Variable OTF download URLs and SHA-256 checksums.
* [Differences from Source Han in v0.100](./docs/limitations.md) documents the omitted OpenType tables and conversion tolerances.


## License

* The fonts are licensed under the [SIL Open Font License 1.1](./OFL.txt).
* The build scripts and tooling are licensed under the [MIT License](./LICENSE).
