# Source Hanとの機能差分（v0.100）

ゲンソウフォント（`GenSou Sans JP`・`GenSou Serif JP`）の`v0.100`では、上流の`SourceHanSansJP-VF.otf`および`SourceHanSerifJP-VF.otf`からレイアウトテーブルと未マップグリフを除外してビルドしている。そのため、標準幅（`wdth=100`）であっても上流の一部のOpenType機能は動作しない。この文書では、上流から省いたテーブルと機能を記録する。

* [English](./limitations.md)


## Source Hanからどのテーブルと機能を省いたか

[`scripts/build/vf_tables.py`](../scripts/build/vf_tables.py)の`prepare_working_font()`は、上流のOTFから6個のレイアウト・縦書き関連テーブル（`BASE`・`GSUB`・`VORG`・`vhea`・`vmtx`・`VVAR`）を削除し、横書きの`GPOS`・`GDEF`とUnicode `cmap`のFormat 4・Format 12サブテーブルのみを残す。


### `GPOS`と`GDEF`（文字詰め・カーニング・マーク位置合わせ）

上流の`GPOS`テーブルには8つのフィーチャー（10個のLookup）と、ウエイトに応じて位置調整量を補間する`GDEF`内の`ItemVariationStore`（`VarStore`）が収録されている。ゲンソウフォントでは横書き用の4フィーチャー（`palt`・`halt`・`kern`・`mark`、計5個のLookup）を2軸対応に再構築して収録し、縦書き用の4フィーチャー（`vert`・`vpal`・`vhal`・`vkrn`）のみを省いている。

* 横書き用の4種のフィーチャーは、`wght`と`wdth`の2軸`GDEF.VarStore`（5 Region）で補間される。
  * `palt`（プロポーショナルメトリクス）は、仮名・全角約物・記号などSansで309グリフ（Serifで316グリフ）の左右余白を詰める。
  * `halt`（字幅半角メトリクス）は、句読点（`、。`）・括弧類（`「」（）`）・中黒などSansで42グリフ（Serifで43グリフ）の二分アキを削り、`wdth=100`で半角幅（`0.5 em`、`500 UPM`）、`wdth=70`で比例半角幅（`350 UPM`）に詰める。
  * `kern`（ペアカーニング）は、欧文・数字・仮名・約物のペア（Sansで552グリフ、Serifで612グリフ）の文字間アキを調整する。
  * `mark`（マーク位置合わせ）は、注音符号の声調記号（`U+02EA`・`U+02EB`・`U+0300`・`U+0301`・`U+0307`・`U+030C`の計6グリフ）を47個の注音符号基底グリフのアンカー位置に配置する。
* 縦書き用の`vert`、`vpal`、`vhal`、`vkrn`の4種のフィーチャーは、縦書きメトリクステーブルとあわせて省いている。

[`scripts/build/vf_synthesis.py`](../scripts/build/vf_synthesis.py)の`classify_yakumono()`、`is_fullwidth_kana()`、`transform_condensed_glyph()`では、`wdth=70`に向けて全角の括弧・句読点のサイドベアリングを縮め（始まり・終わり約物は`0.28` / `0.75`、中黒類は`0.48`）、全角仮名の余剰サイドベアリングを`35%`（片側下限`10 UPM`）まで削る処理をグリフの輪郭座標と`hmtx`・`HVAR`に直接書き込んでいる。[`scripts/build/vf_tables.py`](../scripts/build/vf_tables.py)の`build_master_gpos_gdef()`は、`FeatureList`から横書き用Lookupインデックスを動的に解決し、`wdth=100`では上流の`GPOS`と一致しつつ、`wdth=70`マスターにおける`GPOS`補正量をフィーチャーごとに次のようにスケーリングして2軸`GDEF.VarStore`（5 Region）を生成する。

* `palt`（`SinglePos`、LookupType 1）は、`transform_condensed_glyph()`で合成した各ウエイトの輪郭から標準幅と長体のサイドベアリング（`lsb100`、`rsb100`、`lsb70`、`rsb70`）を計測し、左右の補正量（`dl100 = xp100`、`dr100 = xa100 - xp100`）にグリフごとの実測比`min(1.0, max(0.0, lsb70) / lsb100)`と`min(1.0, max(0.0, rsb70) / rsb100)`（`wdth=100`側のサイドベアリングが`<= 0.0`のときは`0.0`）を掛け、負の補正量は`-round(max(0.0, lsb70))`および`-round(max(0.0, rsb70))`を下限としてクランプしたうえで`XPlacement = dl70`、`XAdvance = dl70 + dr70`を設定する。
* `halt`（`SinglePos`、LookupType 1）は、各マスターの`hmtx`字送り幅（`adv100`、`adv_cond`）から`XAdvance = round((adv100 + xa100) * target_wdth_ratio) - adv_cond`を算出し、基底`hmtx`で既に詰めた約物のサイドベアリングを二重減衰させずに比例半角ターゲット（`wdth=70`で`350 UPM`）へ合わせ、`XPlacement`を`round(XAdvance * (xp100 / xa100))`（`xa100 == 0`のときは`round(xp100 * target_wdth_ratio)`）で配分する。
* `mark`（`MarkBasePos`、LookupType 4）は、`wdth=70`においてマークと基底グリフのアンカーの`XCoordinate`を`target_wdth_ratio`（`0.70`）倍にスケーリングし、`YCoordinate`はそのまま維持する。
* `kern`（`PairPos`、`ExtensionPos` LookupType 9内のLookupType 2）は、Format 1（グリフペア）ではペアのいずれかのグリフが`is_fullwidth_kana()`を満たすときに`kana_sb_scale`（`0.35`）、それ以外のときに`prop_sb_scale`（`0.76`）を`Value1.XAdvance`に掛ける。Format 2（クラスペア）でも、いずれかのクラスに`is_fullwidth_kana()`を満たすグリフが含まれるときに`kana_sb_scale`（`0.35`）、それ以外のときに`prop_sb_scale`（`0.76`）を`Value1.XAdvance`に掛ける。


### `GSUB`と未マップグリフ（字形置換・異体字・合字）

上流の`SourceHanSansJP-VF.otf`（17,944グリフ）と`SourceHanSerifJP-VF.otf`（17,923グリフ）には、Unicode `cmap`（Format 4・12）から直接参照される基底グリフ（Sansは`U+553E`復元後16,100個、Serifは16,090個）のほかに、`GSUB`や異体字セレクタ（IVS）からのみ参照される未マップグリフがSansに1,844個、Serifに1,833個含まれている。

[`scripts/build/build_vf.py`](../scripts/build/build_vf.py)の`build_variable_font()`は`cmap`にマップされたグリフのみを合成して`GSUB`テーブルを省くため、次の16種類の`GSUB`フィーチャーは動作しない（件数は`SourceHanSansJP-VF.otf`での計測値）。

* JIS字形規格を切り替える4種のフィーチャーがある。
  * `jp78`（585件、うち未マップ専用373個）は、JIS C 6226-1978（78互換字形）へ置換する（丈・交・使・侠・侭など）。
  * `jp83`（386件、うち未マップ専用373個）は、JIS X 0208-1983（83字形）へ置換する。
  * `jp90`（160件、うち未マップ専用160個）は、JIS X 0208-1990（90字形）へ置換する（倦・僅・儲・兎・冤など）。
  * `nlck`（215件、未マップ専用0個）は、国語審議会「表外漢字字体表」（印刷標準字体）へ置換する（`剥`から`剝`、`叱`から`𠮟`、`侠`から`俠`など）。置換先の文字自体はUnicode基底文字として収録されている。
* 字幅バリエーションを置換する3種のフィーチャーがある。
  * `pwid`（220件、うち未マップ専用22個）は、全角の仮名・約物・英数字をプロポーショナル幅専用グリフへ置換する。
  * `fwid`（254件、うち未マップ専用6個）は、半角ASCII英数字・スペースを全角グリフ（`！`、`＂`、`＃`、`U+2003`など）へ置換する。
  * `hwid`（222件、うち未マップ専用113個）は、全角英数字・約物・カタカナを半角幅（`500 UPM`）専用グリフへ置換する。
* 合字・組文字・事前合成を行う3種のフィーチャーがある。
  * `liga`（5件、未マップ専用0個）は、欧文合字（`ff`、`fi`、`fl`、`ffi`、`ffl`から`ﬀ`、`ﬁ`、`ﬂ`、`ﬃ`、`ﬄ`）へ置換する。合字コードポイント`U+FB00..U+FB04`自体は収録されているが、ASCII文字列からの自動置換は行われない。
  * `dlig`（295件、未マップ専用0個）は、任意の合字・組文字（`!!`から`‼`、`!?`から`⁉`、`0点`から`㍘`、`10日`から`㏩`、`株式会社`から`㍿`、`令和`から`㋿`など）へ置換する。合成後の組文字コードポイント自体は収録されている。
  * `ccmp`（40件、うち未マップ専用34個）は、em dash 3連続から3倍ダッシュ（`⸻`）への合成や、声調記号付きラテン文字（`M̀`、`Ê̄`など）の事前合成を行う。
* 縦書き字形へ置換する`vert`・`vrt2`（380件、うち未マップ専用343個）は、縦書き用の句読点・括弧・長音符・小書き仮名へ置換する。
* ルビ・言語別・歴史的字形・代替字形を参照する4種のフィーチャーがある。
  * `ruby`（5件、未マップ専用0個）は、ルビ用字形へ置換する（上流のJPサブセット版では注音符号のトーンマーク5件のみ）。
  * `locl`（28件、うち未マップ専用27個）は、言語タグに応じて引用符（`"`、`'`）の地域別グリフや等幅数字へ切り替える。
  * `hist`（1件、うち未マップ専用1個）は、注音符号`ㄧ`を縦線字形へ切り替える。
  * `aalt`（1,121件、うち未マップ専用634個）は、DTPアプリの字形パネルから代替字形を参照するための統合フィーチャーである。


### 縦書き関連テーブルとフィーチャー

上流が持つ縦書き用テーブル（`vhea`、`vmtx`、`VORG`、`VVAR`）と、`GSUB`・`GPOS`の縦書き関連フィーチャー（`vert`、`vrt2`、`vpal`、`vhal`、`vkrn`）はすべて省いている。

* `wdth`軸は、横組みで縦画の太さを保ちながら横方向の字幅と字送り（`hmtx`）を`1000 UPM`から`700 UPM`へ縮める。そのまま縦書きに流用すると、文字の進行方向（縦の高さ`1000 UPM`）は詰まらずに行の横幅だけが細くなる。
* `GSUB`の`vert`フィーチャーと343個の未マップ縦書き専用グリフを省いているため、`writing-mode: vertical-rl`を指定しても句読点（`、。`）の右上移動や括弧類（`「」（）`）・長音符（`ー`）の90度回転が行われない箇所がある。


### 異体字セレクタ（IVS / UVS: `cmap` Format 14）

* 上流の`cmap` Format 14（Unicode Variation Sequences）サブテーブルには、17種類の異体字セレクタ（`U+E0100..U+E0110`）に対して14,795件のマッピング（うち基底字形と異なる非デフォルト異体字が1,473件、Format 14からのみ参照される未マップグリフが1,220個）が定義されている。
* ゲンソウフォントでは`cmap`をFormat 4（BMP）とFormat 12（UCS-4）に絞っているため、異体字セレクタ付きの文字は基底字形で表示される。
* 上流の`SourceHanSansJP-VF.otf`（`v2.005`）では、常用漢字・JIS第1水準の`唾`（`U+553E`）がFormat 4・12から漏れており、Format 14（`U+553E U+E0100`から`glyph03714`へのマッピング）にしか登録されていなかった。[`scripts/build/vf_tables.py`](../scripts/build/vf_tables.py)の`patch_unmapped_uvs_base_chars()`では、Format 14を削除する前に`U+553E`をFormat 4・12へ復元している。


### `BASE`（ベースライン）テーブル

* 上流の`BASE`テーブルには、水平・垂直それぞれの軸に対して`icfb`・`icft`（CJK字面枠の下端・上端）、`ideo`（仮想ボディの下端・左端、`-120 UPM`）、`romn`（欧文ベースライン、`0 UPM`）の4種類のベースライン座標が定義されている。
* Webブラウザや一般的なアプリケーションは`hhea`と`OS/2`のメトリクス（`sTypoAscender = 880`、`sTypoDescender = -120`）からベースラインを算出するため表示に影響しないが、Adobe InDesignなどで「文字揃え: 字面（`icfb` / `icft`）」を指定して他書体と揃える際の参照情報は含まれない。


### アウトライン形式（`CFF2`からTrueType `glyf`への変換）とヒンティング

* 上流のSource Han VFはOpenType `CFF2`（3次ベジェ曲線）で、補間座標も固定小数点で保持できる。ゲンソウフォントは`Cu2QuMultiPen(max_err=1.0)`でTrueTypeの`glyf`＋`gvar`（2次ベジェ曲線）に変換し、制御点座標を`1 UPM`単位の整数に丸めているため、`wdth=100, wght=400`でも曲線上の制御点や補間位置に最大$\pm 1\text{ UPM}$（`1/1000 em`）の差がある。
* `CFF2`内のPostScriptステムヒント（`BlueValues`、`StemSnapH`、`StemSnapV`など）は`glyf`への変換時に消え、TrueTypeインストラクションは付与していない。代わりに、DirectWrite・GDI・FreeTypeでの小サイズ描画時に対称グリッドフィットと対称グレースケールアンチエイリアスを指示する`gasp`テーブル（`{0xFFFF: 0x000F}`）と、重複輪郭の塗りつぶし抜けを防ぐ`OVERLAP_SIMPLE`（`0x40`）フラグを設定している。
