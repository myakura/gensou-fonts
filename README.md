# GenSou Font (ゲンソウフォント)

Two-axis (`wght` × `wdth`) variable and condensed static Japanese font families derived from Adobe Source Han Sans (源ノ角ゴシック) and Source Han Serif (源ノ明朝).

- [日本語 README](./README.ja.md)

## Font Families

- **GenSou Sans JP (`ゲンソウゴシック JP`)**: Based on `SourceHanSansJP-VF.otf` (`2.005R`, v2.005)
- **GenSou Serif JP (`ゲンソウ明朝 JP`)**: Based on `SourceHanSerifJP-VF.otf` (`2.003R`, v2.003)

## Packages and Downloads

Each release on [Releases](../../releases) provides the following archives per typeface (Sans / Serif):

- **`*-Variable-*.zip` (Variable Font)**
  - Contains a single `.ttf` file (`GenSouSansJP-VF.ttf` / `GenSouSerifJP-VF.ttf`).
  - Intended for environments that support variable font axes:
    - `wght` (Weight): `250–900` (ExtraLight to Black)
    - `wdth` (Width): `70–100` (ExtraCondensed to Normal)
- **`*-Static-*.zip` (Static Fonts)**
  - Contains 20 pre-instantiated `.ttf` files (5 widths × 4 weights).
  - Intended for applications that do not support the `wdth` variation axis:
    - Widths (5): `ExtraCondensed` (`70`), `Condensed` (`75`), `SemiCondensed` (`80`), `Narrow` (`88`), `SemiNarrow` (`94`)
    - Weights (4): `Regular` (`400`), `Medium` (`500`), `Bold` (`700`), `Black` (`900`)

## License

- **Fonts**: Licensed under the [SIL Open Font License 1.1](./OFL.txt).
- **Build scripts and tooling**: Licensed under the [MIT License](./LICENSE).

