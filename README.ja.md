# ゲンソウフォント（GenSou Fonts）

Adobe「源ノ角ゴシック（Source Han Sans）」および「源ノ明朝（Source Han Serif）」から派生した、2軸（`wght` x `wdth`）のバリアブルフォントと長体スタティックフォントの日本語フォントファミリーです。

* [English README](./README.md)


## 書体構成

* `ゲンソウゴシック JP`（`GenSou Sans JP`）は`SourceHanSansJP-VF.otf`（`2.005R`, v2.005）をベースにしています。
* `ゲンソウ明朝 JP`（`GenSou Serif JP`）は`SourceHanSerifJP-VF.otf`（`2.003R`, v2.003）をベースにしています。


## パッケージとダウンロード

[Releases](../../releases)では書体（Sans・Serif）ごとに2種類のZIPアーカイブを提供しています。

* `*-Variable-*.zip`は、バリアブルフォントの軸設定に対応した環境向けに単一の`.ttf`ファイル（`GenSouSansJP-VF.ttf`または`GenSouSerifJP-VF.ttf`、6字幅x7ウエイトの42名前付きインスタンス）を収録しています。
  * `wght`（太さ）軸の範囲は`250`（ExtraLight）から`900`（Black）で、名前付きウエイトは`ExtraLight`（`250`）、`Light`（`300`）、`Regular`（`400`）、`Medium`（`500`）、`SemiBold`（`600`）、`Bold`（`700`）、`Black`（`900`）の7段階です。
  * `wdth`（字幅）軸の範囲は`70`（ExtraCondensed）から`100`（標準）で、名前付き字幅は`ExtraCondensed`（`70`）、`Condensed`（`75`）、`MediumCondensed`（`80`）、`SemiCondensed`（`88`）、`Narrow`（`94`）、`Normal`（`100`）の6段階です。
* `*-Static-*.zip`は、バリアブルフォントに対応していないアプリケーション向けに16個の`.ttf`ファイル（4字幅x4ウエイト）を収録しています。
  * 字幅は`ExtraCondensed`（`70`）、`Condensed`（`75`）、`MediumCondensed`（`80`）、`SemiCondensed`（`88`）の4段階です。
  * ウエイトは`Regular`（`400`）、`Medium`（`500`）、`Bold`（`700`）、`Black`（`900`）の4段階です。


## 長体時の字送り・余白

* 長体時（`wdth=70`）でも`Black`（`900`）で隣接する漢字が接触しないよう、漢字の左右余白の合計（`lsb + rsb`）が目標`12 UPM`残る範囲に骨格倍率を抑えています。2次ベジェ曲線への変換と整数丸め後の検証下限は`10.5 UPM`です（`wdth=70, wght=900`での実測最小値はSansが`11.7 UPM`、Serifが`11.0 UPM`）。
* 横書きの`GPOS`フィーチャー（`palt`・`halt`・`kern`・`mark`）は2軸（`wght`・`wdth`）対応で合成・収録しています。これとは別の追加調整として、OpenType機能が有効でない環境でも長体時の字間が整うよう、括弧類（`「」（）`）・句読点（`、。`）・中黒（`・`）および全角仮名は`wdth`縮小時に余白を削り、`hmtx`と`HVAR`の字送り幅自体を`wdth=70`で約物は`402-682 UPM`、全角仮名は`483-700 UPM`に詰めています。


## ドキュメント

* [上流ソースフォント仕様](./sources/README.ja.md)には、取得元のSource Han Variable OTFのURLとSHA-256チェックサムを記載しています。
* [Source Hanとの機能差分（v0.100）](./docs/limitations.ja.md)には、省いたOpenTypeテーブルと変換時の許容誤差を記載しています。


## ライセンス

* フォント本体は[SIL Open Font License 1.1](./OFL.txt)の下で提供しています。
* ビルドスクリプトとツール群は[MIT License](./LICENSE)の下で提供しています。
