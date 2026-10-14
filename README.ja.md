# ゲンソウフォント（GenSou Font）

Adobe「源ノ角ゴシック（Source Han Sans）」および「源ノ明朝（Source Han Serif）」をベースにした、2軸（`wght` × `wdth`）のバリアブルフォントと長体スタティックフォントの日本語フォントファミリー。

- [README](./README.md)

## 書体構成

- **ゲンソウゴシック JP (`GenSou Sans JP`)**: `SourceHanSansJP-VF.otf`（`2.005R`, v2.005）ベース
- **ゲンソウ明朝 JP (`GenSou Serif JP`)**: `SourceHanSerifJP-VF.otf`（`2.003R`, v2.003）ベース

## パッケージとダウンロード

[Releases](../../releases) では書体（Sans / Serif）ごとに以下のアーカイブを提供しています。

- **`*-Variable-*.zip`（バリアブルフォント）**
  - 単一の `.ttf` ファイル（`GenSouSansJP-VF.ttf` / `GenSouSerifJP-VF.ttf`）を収録。
  - バリアブルフォントの軸設定に対応した環境向け。
    - `wght`（太さ）: `250–900`（ExtraLight〜Black）
    - `wdth`（字幅）: `70–100`（ExtraCondensed〜標準）
- **`*-Static-*.zip`（スタティックフォント）**
  - 字幅と太さを固定した 20 個の `.ttf` ファイル（5字幅 × 4ウエイト）を収録。
  - バリアブルフォントの `wdth` 軸に対応していないアプリケーション向け。
    - 字幅（5段階）: `ExtraCondensed` (`70`), `Condensed` (`75`), `SemiCondensed` (`80`), `Narrow` (`88`), `SemiNarrow` (`94`)
    - ウエイト（4段階）: `Regular` (`400`), `Medium` (`500`), `Bold` (`700`), `Black` (`900`)

## ライセンス

- **フォント**: [SIL Open Font License 1.1](./OFL.txt) のもとで提供されます。
- **ビルドスクリプト・ツール群**: [MIT License](./LICENSE) のもとで提供されます。

