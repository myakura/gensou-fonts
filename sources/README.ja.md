# 上流ソースフォント仕様

上流のVariable OTFバイナリはGitリポジトリには含めていません。`uv run python scripts/build/fetch_sources.py --region jp --style all`を実行すると、`sources/jp/`へダウンロードしてSHA-256チェックサムを検証します。

* [English](./README.md)


## 固定している上流ファイル（JP）


### Sans（`GenSou Sans JP`・`ゲンソウゴシック JP`）

* `sources/jp/SourceHanSansJP-VF.otf`は、上流リリース`2.005R`のSource Han Sans JP Variable OTF Subset（`CFF2`、`wght` `250-900`）です。
* `nameID=5`のバージョン文字列は`Version 2.005;addfeatures 5.0.0b21`です。
* 17,944グリフを収録し、`cmap` Format 4・Format 12に16,742コードポイント（加えて`cmap` Format 14に`U+553E` `唾`）がマップされています。
* `scripts/build/fetch_sources.py`は`https://github.com/adobe-fonts/source-han-sans/raw/2.005R/Variable/OTF/Subset/SourceHanSansJP-VF.otf`から取得し、SHA-256 `5dbeb03f613a12fa8498bf91df1eb9c13c731f587c637295d2eca9a4c6166deb`を検証します。`scripts/build/build_vf.py`、`scripts/build/build_all.py`、`scripts/verify/verify.py`も実行前にこのSHA-256ピンを検証します。


### Serif（`GenSou Serif JP`・`ゲンソウ明朝 JP`）

* `sources/jp/SourceHanSerifJP-VF.otf`は、上流リリース`2.003R`のSource Han Serif JP Variable OTF Subset（`CFF2`、`wght` `250-900`）です。
* `nameID=5`のバージョン文字列は`Version 2.003;hotconv 1.1.1;makeotfexe 2.6.0`です。
* 17,923グリフを収録し、`cmap` Format 4・Format 12に16,728コードポイントがマップされています。
* `scripts/build/fetch_sources.py`は`https://github.com/adobe-fonts/source-han-serif/raw/2.003R/Variable/OTF/Subset/SourceHanSerifJP-VF.otf`から取得し、SHA-256 `d3166f21403628366adc1c7eeb11ec788217e3384bfaebb48e3a53f798ac3704`を検証します。`scripts/build/build_vf.py`、`scripts/build/build_all.py`、`scripts/verify/verify.py`も実行前にこのSHA-256ピンを検証します。
