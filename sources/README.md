# Upstream Source Fonts

Upstream Variable OTF binaries are not committed to Git to keep the repository lightweight.
Run `python scripts/fetch_sources.py` to download and verify them automatically into `sources/<region>/`.

## Pinned Upstream Specifications (JP)

| Style | File Path | Upstream Product & Variant | Release Tag | Font `nameID=5` Version String | Glyphs / Codepoints | SHA-256 Checksum |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Sans**<br>(`ゲンソウゴシック JP` / `GenSou Sans JP`) | `sources/jp/SourceHanSansJP-VF.otf` | **Source Han Sans JP VF**<br>Variable OTF Subset (`CFF2`, `wght` 250–900) | `2.005R` | `Version 2.005;addfeatures 5.0.0b21` | 17,944 glyphs<br>16,742 codepoints (+ `U+553E` in Format 14) | `5dbeb03f613a12fa8498bf91df1eb9c13c731f587c637295d2eca9a4c6166deb` |
| **Serif**<br>(`ゲンソウ明朝 JP` / `GenSou Serif JP`) | `sources/jp/SourceHanSerifJP-VF.otf` | **Source Han Serif JP VF**<br>Variable OTF Subset (`CFF2`, `wght` 250–900) | `2.003R` | `Version 2.003;hotconv 1.1.1;makeotfexe 2.6.0` | 17,923 glyphs<br>16,728 codepoints | `d3166f21403628366adc1c7eeb11ec788217e3384bfaebb48e3a53f798ac3704` |

## Upstream Download URLs (Tag-Pinned)

- **Sans (JP)**: `https://github.com/adobe-fonts/source-han-sans/raw/2.005R/Variable/OTF/Subset/SourceHanSansJP-VF.otf`
- **Serif (JP)**: `https://github.com/adobe-fonts/source-han-serif/raw/2.003R/Variable/OTF/Subset/SourceHanSerifJP-VF.otf`
