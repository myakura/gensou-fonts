# GenSou Fonts (ゲンソウフォント)

Two-axis (`wght` x `wdth`) variable and condensed static Japanese font families derived from Adobe Source Han Sans (源ノ角ゴシック) and Source Han Serif (源ノ明朝).

* [日本語 README](./README.ja.md)


## Font families

* `GenSou Sans JP` (`ゲンソウゴシック JP`) is built from `SourceHanSansJP-VF.otf` (`2.005R`, v2.005).
* `GenSou Serif JP` (`ゲンソウ明朝 JP`) is built from `SourceHanSerifJP-VF.otf` (`2.003R`, v2.003).


## Packages and downloads

Each release on [Releases](https://github.com/myakura/gensou-fonts/releases) provides two archives per typeface (Sans and Serif):

* `*-Variable-*.zip` contains a single variable `.ttf` file (`GenSouSansJP-VF.ttf` or `GenSouSerifJP-VF.ttf`) for environments that support OpenType variation axes.
  * The `wght` (Weight) axis ranges from `250` (ExtraLight) to `900` (Black).
  * The `wdth` (Width) axis ranges from `70` (ExtraCondensed) to `100` (Normal).
* `*-Static-*.zip` contains 16 pre-instantiated `.ttf` files (4 widths by 4 weights) for applications that do not support variable fonts.
  * The 4 widths are `ExtraCondensed` (`70`, narrowest), `Condensed` (`75`, matching CSS `condensed`), `MediumCondensed` (`80`, intermediate), and `SemiCondensed` (`88`, matching CSS `semi-condensed`).
  * The 4 weights are `Regular` (`400`), `Medium` (`500`), `Bold` (`700`), and `Black` (`900`).
  * Because the static packages cover condensed styles only, normal width (`wdth=100`) and `ExtraLight` (`250`), `Light` (`300`), and `SemiBold` (`600`) are omitted; use the variable font if you need them.
  * Each width is registered as its own font family (for example, `GenSou Sans JP Condensed` / `ゲンソウゴシック JP コンデンス`), so static fonts can be installed alongside the variable font (`GenSou Sans JP` / `ゲンソウゴシック JP`) without family-name conflicts.
  * In GDI-based Windows applications, `Medium` and `Black` appear as separate legacy families (for example, `GenSou Sans JP Cond Medium`).


## Documentation

* [Upstream source fonts](./sources/README.md) lists the pinned Source Han Variable OTF download URLs and SHA-256 checksums.
* [Differences from Source Han in v0.100](./docs/limitations.md) documents the omitted OpenType tables and conversion tolerances.


## License

* The fonts are licensed under the [SIL Open Font License 1.1](./OFL.txt).
* The build scripts and tooling are licensed under the [MIT License](./LICENSE).
