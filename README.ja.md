# ゲンソウフォント（GenSou Fonts）

Adobe「源ノ角ゴシック（Source Han Sans）」および「源ノ明朝（Source Han Serif）」から派生した、2軸（`wght` x `wdth`）のバリアブルフォントと長体スタティックフォントの日本語フォントファミリーです。

* [English README](./README.md)


## 書体構成

* `ゲンソウゴシック JP`（`GenSou Sans JP`）は`SourceHanSansJP-VF.otf`（`2.005R`, v2.005）をベースにしています。
* `ゲンソウ明朝 JP`（`GenSou Serif JP`）は`SourceHanSerifJP-VF.otf`（`2.003R`, v2.003）をベースにしています。


## パッケージとダウンロード

[Releases](https://github.com/myakura/gensou-fonts/releases)では書体（Sans・Serif）ごとに2種類のZIPアーカイブを提供しています。

* `*-Variable-*.zip`は、バリアブルフォントの軸設定に対応した環境向けに単一の`.ttf`ファイル（`GenSouSansJP-VF.ttf`または`GenSouSerifJP-VF.ttf`）を収録しています。
  * `wght`（太さ）軸の範囲は`250`（ExtraLight）から`900`（Black）です。
  * `wdth`（字幅）軸の範囲は`70`（ExtraCondensed）から`100`（標準）です。
* `*-Static-*.zip`は、バリアブルフォントに対応していないアプリケーション向けに16個の`.ttf`ファイル（4字幅x4ウエイト）を収録しています。
  * 字幅は`ExtraCondensed`（`70`、最小幅）、`Condensed`（`75`、CSSの`condensed`相当）、`MediumCondensed`（`80`、中間幅）、`SemiCondensed`（`88`、CSSの`semi-condensed`相当）の4段階です。
  * ウエイトは`Regular`（`400`）、`Medium`（`500`）、`Bold`（`700`）、`Black`（`900`）の4段階です。
  * 長体専用のため、標準幅（`wdth=100`）と`ExtraLight`（`250`）、`Light`（`300`）、`SemiBold`（`600`）は収録していません。これらが必要な場合はバリアブル版を使用してください。
  * 字幅ごとに別のファミリーとして登録されるため（例: `ゲンソウゴシック JP コンデンス` / `GenSou Sans JP Condensed`）、バリアブル版（`ゲンソウゴシック JP` / `GenSou Sans JP`）と同時にインストールしても衝突しません。
  * WindowsのGDIベースのアプリケーションでは、`Medium`と`Black`が別ファミリー（例: `GenSou Sans JP Cond Medium`）として表示されます。


## ドキュメント

* [上流ソースフォント仕様](./sources/README.ja.md)には、取得元のSource Han Variable OTFのURLとSHA-256チェックサムを記載しています。
* [Source Hanとの機能差分（v0.100）](./docs/limitations.ja.md)には、省いたOpenTypeテーブルと変換時の許容誤差を記載しています。


## ライセンス

* フォント本体は[SIL Open Font License 1.1](./OFL.txt)の下で提供しています。
* ビルドスクリプトとツール群は[MIT License](./LICENSE)の下で提供しています。
