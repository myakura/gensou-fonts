# Upstream source fonts

Upstream Variable OTF binaries are not committed to Git. Run `uv run python scripts/build/fetch_sources.py --region jp --style all` to download them into `sources/jp/` and verify their SHA-256 checksums.

* [日本語](./README.ja.md)


## Pinned upstream files for JP


### Sans (`GenSou Sans JP` / `ゲンソウゴシック JP`)

* `sources/jp/SourceHanSansJP-VF.otf` is the Source Han Sans JP Variable OTF Subset (`CFF2`, `wght` `250-900`) from upstream release `2.005R`.
* The font `nameID=5` version string is `Version 2.005;addfeatures 5.0.0b21`.
* The file contains 17,944 glyphs and maps 16,742 Unicode codepoints in `cmap` Format 4 and Format 12, plus `U+553E` (`唾`) in `cmap` Format 14.
* `scripts/build/fetch_sources.py` downloads `https://github.com/adobe-fonts/source-han-sans/raw/2.005R/Variable/OTF/Subset/SourceHanSansJP-VF.otf` and checks SHA-256 `5dbeb03f613a12fa8498bf91df1eb9c13c731f587c637295d2eca9a4c6166deb`. `scripts/build/build_vf.py`, `scripts/build/build_all.py`, and `scripts/verify/verify.py` also verify this SHA-256 pin before running.


### Serif (`GenSou Serif JP` / `ゲンソウ明朝 JP`)

* `sources/jp/SourceHanSerifJP-VF.otf` is the Source Han Serif JP Variable OTF Subset (`CFF2`, `wght` `250-900`) from upstream release `2.003R`.
* The font `nameID=5` version string is `Version 2.003;hotconv 1.1.1;makeotfexe 2.6.0`.
* The file contains 17,923 glyphs and maps 16,728 Unicode codepoints in `cmap` Format 4 and Format 12.
* `scripts/build/fetch_sources.py` downloads `https://github.com/adobe-fonts/source-han-serif/raw/2.003R/Variable/OTF/Subset/SourceHanSerifJP-VF.otf` and checks SHA-256 `d3166f21403628366adc1c7eeb11ec788217e3384bfaebb48e3a53f798ac3704`. `scripts/build/build_vf.py`, `scripts/build/build_all.py`, and `scripts/verify/verify.py` also verify this SHA-256 pin before running.
