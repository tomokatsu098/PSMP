# PSMP 評価ツール解説 ＆ 利用手引き（委託元・評価担当者向け）

本ドキュメントは、PSMP（Power-Saving Management for Parked Vehicles）の評価・分析ツール群を利用される **委託元担当者・データ分析者・技術レビュー担当者向け** の実用マニュアルです。
環境構築から「目的に応じたツールの選び方」、各ツールの実行コマンド・**実際の PNG 出力結果サンプルと読み方**、**Streamlit 対話 GUI の全画面解説（実画面スクリーンショット付き）** までを網羅しています。
専門用語（未来情報・厳密定義・要因①〜③・43B ビットマップ等）の定義は [用語辞書 (GLOSSARY.md)](GLOSSARY.md) を参照してください。

---

## 1. 全体像：2つの評価系譜と 4 フェーズ対応

PSMP のツール群は、評価目的に応じて **2つの系譜** に分かれています。

1. **系譜 B（Gen 7 厳密定義・暗電流 / 解錠遅延系）** ― *委託元クライテリア検証の中核*
   - **定義**: 未来情報リークなしの完全因果時系列シミュレーション
     - **解錠遅延率** ＝ Deep Sleep 中の IG-ON 回数 ÷ 全 IG-ON 回数（目標: ≦ 1.2%）
     - **正味省電力時間** ＝ Deep Sleep 状態の正味滞在時間合計（Sleep 待受は一切含めない / 長期目標: ≧ 7.0 h/日）
   - **対象規模**: 単体車両〜全 1,000 台（約 150 万トリップ）
2. **系譜 A（4機器・ROC / 快適性 / 電費系）** ― *Phase 1・2・4 およびアルゴリズム世代比較*
   - **対象機器**: 空調 (HVAC) / IVI・通信 / 駆動用バッテリー温調 / 監視カメラ (Sentry)
   - **主要指標**: ROC-AUC、PR-AUC、Brier Score、入車時快適度スコア、消費電力量 (Wh)、無充電帰宅保証率、パワートレイン安全弁作動率

---

## 2. 環境セットアップ（初回のみ）

```bash
# 1. リポジトリ取得・最新化
git fetch origin && git pull origin main

# 2. Python 仮想環境の作成と依存インストール（構築済みの場合は省略可）
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pip install -e .

# 3. データファイルの配置確認
ls -lh data/syn548_profile_v4_train.csv.gz data/syn548_profile_v4_eval.csv.gz

# 4. 動作健全性チェック（全テストが PASS することを確認）
.venv/bin/pytest tests/ -v
```

> **補足**: 出力ファイル（PNG / CSV / Excel / PPTX）は既定で `outputs/` ディレクトリに保存されます。

---

## 3. 目的別クイック選択ガイド（やりたいことから逆引き）

| 知りたいこと・やりたい作業 | 使うツール | 対象フェーズ | 出力形式 |
| :--- | :--- | :---: | :---: |
| **全 1,000 台（または指定車両）の厳密評価を一覧表で確認したい** | `export_vehicle_evaluation_sheet.py` | Phase 3 | Excel (`.xlsx`) |
| **未達車両の原因（ドリフト・低頻度・小分母）をグラフで診断したい** | `plot_vehicle_strict_histograms.py` | Phase 3 / 1 | PNG (2枚) |
| **特定車両の長期駐車（≧72h）タイムラインと常用スロットを見たい** | `plot_vehicle_long_parking.py` | Phase 3 / 1 | PNG |
| **全 1,000 台の厳密シミュレーション基礎 CSV を出力・閾値検証したい** | `evaluate_strict_unlock_delay.py` | Phase 3 | CSV 群 |
| **滞在時間の多峰性 (ECDF) とガウス分布の適合度差を確認したい** | `plot_vehicle_ecdf.py` | Phase 1 | PNG |
| **学習日数 (7日〜365日) による精度の立ち上がり曲線を見たい** | `evaluate_learning_steps.py` | Phase 1 | PNG / CSV |
| **初訪問・未学習 POI（Cold-Start）での補完戦略を比較したい** | `evaluate_coldstart_strategies.py` | Phase 1 | PNG / CSV |
| **BEV / PHEV / HEV / ICE 別の IG-OFF 初期計画・安全弁を評価したい** | `evaluate_phase2_ig_off_planner.py` | **Phase 2** | PNG / CSV |
| **月次 OTA 更新による閉ループ適応（ドリフト抑制・θ* 収束）を検証したい** | `evaluate_phase4_closed_loop.py` | **Phase 4** | PNG / CSV |
| **任意車両で歴代世代 (Gen 0〜Gen 7) の ROC / PR 曲線を比較したい** | `plot_vehicle_roc.py` | Phase 4 | PNG |
| **ブラウザ上で対話的にパラメータ (θ, α, β) や実機エミュレータを試したい** | `streamlit run app/ui/app.py` | 横断 UI | Web UI |
| **委託元報告会用のプレゼン資料 (`.pptx`) を最新状態で再生成したい** | `generate_report_pptx.py` | 報告出力 | PPTX |

---

## 4. ツール別 詳細リファレンス ＆ PNG 出力結果の読み方

### 4.1 【Phase 3 中核】厳密評価 Excel 出力 (`export_vehicle_evaluation_sheet.py`)

単体車両・複数車両・全 1,000 台を指定して、Gen 7 の **5 つの制御モード** を一括評価し、見やすい複数シート構成の Excel を出力します。

```bash
# 全 1,000 台を評価して Excel 出力（所要時間目安: 約 25〜40 秒）
.venv/bin/python tools/evaluations/export_vehicle_evaluation_sheet.py

# 単体車両を指定（遅延エピソード明細シート付き）
.venv/bin/python tools/evaluations/export_vehicle_evaluation_sheet.py -v A00001 -o outputs/eval_A00001.xlsx

# 複数車両を指定（スペース区切り・カンマ区切り両対応）
.venv/bin/python tools/evaluations/export_vehicle_evaluation_sheet.py -v B00633 A00035,B00533 -o outputs/eval_selected.xlsx

# 制御モードを指定（既定: CALIBRATED_BALANCED）
.venv/bin/python tools/evaluations/export_vehicle_evaluation_sheet.py --mode CALIBRATED_SAFE_GUARD
```

#### 選択できる 5 つの制御モード
| モード名 | 特徴・使い分け |
| :--- | :--- |
| `CALIBRATED_BALANCED` *(推奨既定)* | 各曜日最低 9h の Deep Sleep を確保する 24h 切替バランス型 |
| `CALIBRATED_SAFE_GUARD` | 上記に加え、学習内 75/25 検証で不規則度が高い車両を自動リスクガード（遅延抑制強化） |
| `CALIBRATED_LONG100` | 各曜日最低 10h・12h 切替で長期駐車 ≧7.0h/日 の 100% 達成を最優先 |
| `ALL_SLOT_OUT25` | 学習実績スロットのみ Sleep（段階 2 = 突発除外 0 件遅延を優先） |
| `HOME_ONLY_SLOT` | 自宅のみ Deep Sleep、外出先は常時 Sleep（最小遅延ベースライン） |

#### Excel 出力プレビュー（`outputs/psmp_all_vehicles_strict_evaluation.xlsx`）
![Excel スプレッドシート出力プレビュー](images/excel_strict_eval_preview.png)

#### シート構成と各シートの読み方（全 4 シート ＋ 少数車両時は第 5 シート自動追加）

| シート名 | 行数（全車時） | 内容・見るべきポイント |
| :--- | :---: | :--- |
| **`01_サマリー`** | 約 24 行 | 主モードの **段階 1（生実績 vs 要因①〜③層別・除外）・段階 2** 達成状況と、**全 5 制御モード横断比較表** |
| **`02_全車評価一覧`** | 1,001 行 (32 列) | 全車両の学習/評価件数、長期/通常別の遅延率・正味 Deep Sleep 時間、各 `PASS` / `FAIL` 判定、`要因タグ`、`未分類残差(要調査)` |
| **`03_未達車両_要因分解`** | 未達台数分 | 段階 1 または段階 2 が `FAIL` の車両のみを抽出し、`要因1_ドリフト` / `要因2_低頻度` / `要因3_長期小分母1回` で原因別に優先調査可能 |
| **`04_モード別全車比較`** | 1,001 行 | 同一車両に対して全 5 制御モードの長期省電力・遅延率・合否判定を横並び比較 |
| **`05_遅延エピソード明細`** | 遅延件数分 | 20 台以下（`-v` 指定時）または `--include-episodes` 指定時に自動追加。遅延した個別駐車の開始/終了時刻・場所・滞在時間を 1 件ずつ確認可能 |

#### 出力テーブル例：`01_サマリー`（主モード `CALIBRATED_BALANCED` 実測値抜粋）

| 区分 | 評価項目 | 達成台数 | 対象台数 | 達成率 | 補足 |
| :--- | :--- | :---: | :---: | :---: | :--- |
| **段階 1（生実績・除外なし）** | 長期駐車：省電力 ≧ 7.0 h/日 | 842 | 850 | **99.1%** | 平均 9.19 h/日、最小 5.11 h/日 |
| **段階 1（生実績・除外なし）** | 長期駐車：解錠遅延 ≦ 1.2% | 677 | 850 | **79.6%** | 平均 4.50% |
| **段階 1（生実績・除外なし）** | 通常駐車：解錠遅延 ≦ 1.2% | 824 | 1,000 | **82.4%** | 平均 0.71% |
| **段階 1（要因①〜③層別）** | 通常駐車：要因①(ドリフト)＆②(低頻度<700)除外 | 608 | 620 | **98.1%** | 未分類残差（通常）: 12 台 |
| **段階 1（要因①〜③層別）** | 長期駐車：要因①②③すべて除外 | 446 | 455 | **98.0%** | 未分類残差（長期）: 9 台 |
| **段階 2（突発利用除外）** | 突発除外時の遅延 0 件（全対象車両） | 669 | 1,000 | **66.9%** | `ALL_SLOT_OUT25` / `HOME_ONLY_SLOT` では **100.0%（0 件）** |

> **実務での見方**: まず `01_サマリー` で 5 モードのトレードオフを俯瞰し、次に `03_未達車両_要因分解` で `要因タグ = なし` かつ `未分類残差 = 1` の車両（真のアルゴリズム改善対象）を抽出、`plot_vehicle_strict_histograms.py -v <ID>` で深掘りするのが効率的です。

---

### 4.2 【Phase 3 診断】5 カテゴリ別ヒストグラム ＆ 要因診断 (`plot_vehicle_strict_histograms.py`)

「どの駐車カテゴリで遅延が起きているか」「未達車両の原因は何か（ドリフト / 低頻度 / 小分母）」を 2 枚の PNG チャートで可視化します。

```bash
# 全 1,000 台の分布と診断チャートを生成
.venv/bin/python tools/evaluations/plot_vehicle_strict_histograms.py

# 単体車両（例: B00633）を深掘り診断
.venv/bin/python tools/evaluations/plot_vehicle_strict_histograms.py -v B00633

# グループ A のみ絞り込み
.venv/bin/python tools/evaluations/plot_vehicle_strict_histograms.py --group A -o outputs/hist_group_A
```

#### 出力サンプル①：全 1,000 台 5 カテゴリ別 実測ヒストグラム ＆ ECDF
![全1,000台 5カテゴリ別ヒストグラム＆ECDF](images/strict_hist_all_1000_category_ecdf_hist.png)

- **上段の読み方**: 5 カテゴリ（`HOME_OVERNIGHT`, `HOME_LONG`, `OUT_QUICK`, `OUT_MEDIUM`, `OUT_LONG`）ごとに、青＝正常解錠、赤＝遅延発生の積上げ棒グラフと累積分布曲線（ECDF）を表示。`OUT_QUICK`（≦25分）は初期ガードにより遅延 0 件であることが確認できます。
- **下段の読み方**: 車両別の長期正味 Deep Sleep [h/日]（赤破線 7.0h 目標）、長期遅延率 [%]、通常遅延率 [%]（赤破線 1.2% 目標）の分布と達成率 ECDF を表示します。

#### 出力サンプル②：全 1,000 台 未達要因①〜③ ＆ 省電力効率 診断チャート
![全1,000台 要因①〜③ 診断チャート](images/strict_hist_all_1000_diagnostics_hist.png)

- **左上（要因① ドリフト診断）**: 学習期間の復帰時刻分布と評価期間の遅延発生時刻のズレを比較。
- **右上（要因② 低頻度診断）**: 学習トリップ数が少ない車両に未達が偏っていないかを判定。
- **左下（要因③ 小分母診断）**: 長期駐車回数が極端に少ない（1〜2回中1回遅延で 50% になる）統計的小分母影響を可視化。
- **右下（正味 Deep Sleep 効率）**: カテゴリ別の「正味 Deep Sleep ÷ 駐車時間 (%)」分布。

#### 出力サンプル③：単体車両 深掘り診断例（車両 `B00633`：カテゴリ分布 ＋ 要因診断の 2 枚組）
![単体車両 B00633 カテゴリ別実測ヒストグラム](images/strict_hist_B00633_category_ecdf_hist.png)
![単体車両 B00633 要因診断チャート](images/strict_hist_B00633_diagnostics_hist.png)

- **単体診断の読み方（`B00633` の実例）**:
  - **2 枚目・左上（要因①ドリフト診断）**: 学習期間（青棒）は **朝 8:00 台発進** が中心で 6:00 台は実績ゼロだったのに対し、評価期間では **朝 6:00 台に 31 件（全遅延 38 件中）が集中（赤棒）** しており、生活リズムの 2 時間前倒しシフトが原因と一目で特定できます。
  - **2 枚目・右上（曜日別遅延）**: 遅延が月・木・金に集中しており、平日出勤パターンの変化であることが裏付けられます（このようなドリフト車両には 4.7 節の月次閉ループ OTA 更新が有効です）。
  - **2 枚目・左下（駐車時間 vs 正味 Deep Sleep）**: 各エピソードの赤 `×` 位置から、どの滞在時間帯で遅延したかを確認できます。

---

### 4.3 【Phase 3 長期可視化】長期駐車・常用スロット分析 (`plot_vehicle_long_parking.py`)

```bash
# 利用可能な車両 ID 一覧を確認
.venv/bin/python tools/evaluations/plot_vehicle_long_parking.py --list-vehicles

# 車両 A00001 の常用スロット・長期駐車タイムラインを生成
.venv/bin/python tools/evaluations/plot_vehicle_long_parking.py -v A00001 -o outputs/long_parking_A00001.png
```

#### 出力サンプル（車両 `A00001`）
![車両 A00001 長期駐車・常用スロット分析](images/long_parking_A00001.png)

- **読み方**:
  - **7曜日 × 24時間ヒートマップ**: 濃色スロットが「常用乗車時間帯（Sleep 待受）」、淡色/空白が「非利用時間帯（Deep Sleep）」。突発利用の発生位置も重ねて表示。
  - **長期駐車タイムライン（≧72h）**: 実際の複数日駐車エピソード上で、1日あたり何時間 Deep Sleep に入り、常用スロット前後にどう自動復帰したかを時系列で確認できます。

---

### 4.4 【Phase 3 基礎ベンチマーク】1,000 台厳密シミュレータ (`evaluate_strict_unlock_delay.py`)

```bash
.venv/bin/python tools/evaluations/evaluate_strict_unlock_delay.py
```

#### 出力される 4 種類の CSV ファイル

| 出力ファイル（`outputs/` 配下） | 役割・主な列 |
| :--- | :--- |
| `strict_unlock_delay_baselines.csv` | Gen 7 全 5 制御モードの合算（micro）/ 車両平均（macro）遅延率・正味省電力時間・段階1/2達成台数 |
| `strict_unlock_delay_factor_stratification.csv` | 二層評価（全体生実績 vs 要因①リピート除外・要因①②除外・要因③除外・未分類残差台数） |
| `strict_unlock_delay_theta_sweep.csv` | ECDF ハザード閾値 $\theta$ スイープ（`0.02 〜 0.25`）時の遅延率・省電力時間推移 |
| `strict_unlock_delay_unclassified_residuals.csv` | 要因①〜③のいずれにも該当しない未分類残差車両のリスト（アルゴリズム改良のターゲット一覧） |

#### 出力例①：`strict_unlock_delay_baselines.csv`（主要列抜粋）

| mode | 全体遅延率 (micro) | HOME遅延 | OUT遅延 | 全体省電力 (h/日) | 長期省電力 (h/日) | 長期7h達成 | 通常≦1.2%達成 | 段階2 非突発遅延 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `HOME_ONLY_SLOT` | 0.19% | 0.62% | 0.00% | 5.41 | 5.77 | 311/850 | 956/1,000 | **0 件** |
| `ALL_SLOT_OUT25` | 0.48% | 0.62% | 0.41% | 6.72 | 7.17 | 479/850 | 862/1,000 | **0 件** |
| **`CALIBRATED_BALANCED`** | **0.61%** | **0.93%** | **0.47%** | **7.25** | **9.19** | **842/850** | **824/1,000** | 699 件 |
| `CALIBRATED_SAFE_GUARD` | 0.49% | 0.87% | 0.32% | 6.32 | 8.83 | 828/850 | 882/1,000 | 699 件 |
| `CALIBRATED_LONG100` | 1.09% | 1.67% | 0.83% | 7.88 | 10.09 | **850/850** | 662/1,000 | 3,098 件 |

#### 出力例②：`strict_unlock_delay_theta_sweep.csv`（ECDF 単独 $\theta$ スイープ抜粋）

| theta | 全体遅延率 (micro) | OUT遅延率 | 全体省電力 (h/日) | 通常≦1.2%達成台数 | 解説 |
| :---: | :---: | :---: | :---: | :---: | :--- |
| `0.02` | 4.60% | 6.40% | 8.66 | 21 / 1,000 | 閾値を極小にしても外出先遅延が 6.4% 残存 |
| `0.05` | 10.38% | 14.80% | 9.80 | 0 / 1,000 | 省電力は増えるが解錠遅延が急増 |
| `0.10` | 15.84% | 22.74% | 10.46 | 0 / 1,000 | 厳密定義では Gen 7 43B スロット制御の優位性が明確 |

- **注意**: 旧スクリプト `tools/evaluations/evaluate_long_parking_and_spontaneous.py` は Gen 5-6 時代の近似試算用（非推奨）です。公式評価には必ず本ツールまたは `export_vehicle_evaluation_sheet.py` を使用してください。

---

### 4.5 【Phase 1 学習評価】ECDF 多峰性・学習曲線・Cold-Start ツール群

```bash
# 1. 車両別の滞在時間 ECDF・多峰性・ガウス適合度比較
.venv/bin/python tools/evaluations/plot_vehicle_ecdf.py -v A00001 -o outputs/ecdf_analysis_A00001.png

# 2. 学習期間 (7日〜365日) に対する精度・快適性・省電力の立ち上がり曲線
.venv/bin/python tools/evaluations/evaluate_learning_steps.py

# 3. 初訪問・未学習 POI (Cold-Start) に対する 4 戦略比較
.venv/bin/python tools/evaluations/evaluate_coldstart_strategies.py

# 4. コア統合済みナビカテゴリ連携 (QUICK/MEDIUM/LONG) の再現検証
.venv/bin/python tools/evaluations/verify_integrated_coldstart.py
```

#### 出力サンプル①：ECDF 分布・多峰性・条件付きハザード分析（車両 `A00001`）
![車両 A00001 ECDF・多峰性・ハザード分析](images/ecdf_analysis_A00001.png)

- **読み方**: **Sarle's Bimodality Coefficient (BC > 0.555 で多峰性あり)**、KS 検定統計量、Wasserstein 距離により「単一ガウス分布（Gen 1）では捉えきれない多峰的な滞在分布を、ECDF 生存関数が正確にフィットできていること」を確認できます。

#### 出力サンプル②：学習期間ステップ感度曲線（7日〜365日）
![学習期間 7〜365日 学習曲線](images/learning_curve_steps.png)

- **読み方**: 横軸（対数軸）が学習日数。左から ROC-AUC、Brier Score（低いほど高較正精度）、入車時レディ率＆省電力率の推移を示し、納車後 14〜30 日で実用精度へ立ち上がる特性を確認できます。

#### CSV 出力例：`outputs/learning_step_evaluation_results.csv`（抜粋）

| train_days | 学習件数 | ROC-AUC (Jev) | Brier (Jev) | ROC-AUC (LGBM) | 快適スコア (Jev) | 省電力率 (Jev) |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 7 日 | 27 | 0.5024 | 0.1633 | 0.4344 | 76.8% | 60.8% |
| **14 日** | **74** | **0.6075** | **0.1332** | **0.6157** | 73.7% | 65.8% |
| 90 日 | 492 | 0.5734 | 0.1250 | 0.4935 | 76.3% | 60.4% |
| 180 日 | 995 | **0.6523** | **0.1103** | 0.6390 | 73.7% | 65.7% |

#### 出力サンプル③：未訪問 POI（Cold-Start）4 戦略比較
![未訪問POI Cold-Start 4戦略比較](images/coldstart_unvisited_comparison.png)

#### CSV 出力例：`outputs/coldstart_unvisited_comparison.csv`

| 戦略 (Strategy) | ROC-AUC | Brier Score | レディ快適率 (%) | 省電力率 (%) | 平均消費電力 (Wh) |
| :--- | :---: | :---: | :---: | :---: | :---: |
| 0. 現状ベースライン (一律POIスペック) | 0.4959 | 0.1243 | 75.0% | 41.2% | 2,006.2 |
| ① ドライバ広域ECDF (個人出先全体) | 0.7721 | 0.0655 | 55.3% | 52.7% | 1,613.5 |
| ② ナビ・ジャンル連携 (カテゴリ事前分布) | 0.6679 | 0.1223 | 77.4% | 41.1% | 2,011.3 |
| **★ ①改良版: 個人別カテゴリECDF (個人癖×場所種別)** | **0.8106** | **0.0477** | **80.1%** | **47.8%** | **1,782.9** |
| ③ クラウド・フリート集合知 (他車OTA統計) | 0.8028 | 0.0649 | 55.9% | 53.4% | 1,588.8 |

- **読み方**: 一律ベースライン（AUC 0.4959）に対し、**個人別カテゴリ ECDF** が AUC `0.8106`・Brier `0.0477`・レディ快適率 `80.1%` を完全オフラインで達成する根拠を数値で確認できます。

---

### 4.6 【Phase 2 専用ベンチマーク】IG-OFF 初期計画 ＆ パワートレイン安全弁 (`evaluate_phase2_ig_off_planner.py`)

```bash
# 層化サンプリング 100 台 × 4 パワートレイン (BEV / PHEV / HEV / ICE) で高速評価
.venv/bin/python tools/evaluations/evaluate_phase2_ig_off_planner.py

# 全 1,000 台で評価
.venv/bin/python tools/evaluations/evaluate_phase2_ig_off_planner.py --all

# 特定車両のみ評価
.venv/bin/python tools/evaluations/evaluate_phase2_ig_off_planner.py -v A00001 B00633
```

#### 出力サンプル（`outputs/phase2_ig_off_benchmark.png`）
![Phase 2 IG-OFF 初期計画ベンチマーク](images/phase2_ig_off_benchmark.png)

- **パネルの読み方**:
  1. **左上（初期ポリシー分布）**: BEV / PHEV / HEV / ICE ごとの `COMFORT_FIRST` / `BALANCED` / `HOME_RANGE_GUARD` / `EMERGENCY_SAVE` 選択割合。ICE は 12V 鉛始動性保護のため安全側遷移が多いことが分かります。
  2. **右上（4機器 初期省電力移行率）**: HEV / ICE では高圧プレ空調・バッテリ温調が 100% OFF、Sentry が 100% 低消費 PIR、ICE は 10 分超駐車で IVI が 100% `DEEP_SLEEP` へ移行する仕様を検証できます。
  3. **左下（自宅距離 vs 帰還必要電力量）**: 自宅までの距離に対する帰還必要電力量（kWh）と、猛暑（≧30℃）/厳冬（≦5℃）時の 1.15 倍安全係数の効き方を確認できます。
  4. **右下（初期 SoC ストレス感度曲線）**: 初期 SoC 15%〜85% スイープで、BEV の `SoC <= 20%` DC-DC 安全弁（赤実線）が確実に 100% `EMERGENCY_SAVE` を発動することを確認できます。

#### CSV 出力例：`outputs/phase2_ig_off_summary.csv`（50 台・750 セッション × 4 パワートレイン実測）

| powertrain | sessions | 帰還必要 (kWh) | 余剰バジェット (kWh) | 無充電帰宅余裕率 | EMERGENCY_SAVE率 | HVAC OFF率 | IVI DEEP_SLEEP率 | Sentry LOW_PIR率 |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **BEV** | 750 | 0.638 | 23.906 | 96.53% | 6.40% | 100.0% | 92.27% | 30.93% |
| **PHEV** | 750 | 0.576 | 6.014 | 97.47% | 4.00% | 100.0% | 92.13% | 30.27% |
| **HEV** | 750 | 0.188 | 0.490 | 100.00% | 14.67% | **100.0%** | 93.07% | **100.00%** |
| **ICE** | 750 | 0.276 | 0.055 | 100.00% | 68.13% | **100.0%** | **100.00%** | **100.00%** |

- **詳細明細 CSV**: `outputs/phase2_ig_off_details.csv` には全セッション × 4 パワートレイン（3,000 行）の個別バジェット・初期 4 機器状態・初回起床予定時刻が出力されます。

---

### 4.7 【Phase 4 閉ループ評価】多期間オンライン適応評価 (`evaluate_phase4_closed_loop.py`)

月次（6 サイクル）の完全因果ローリングウィンドウで、**凍結モデル (Static)** と **閉ループ月次更新 (Closed-Loop Online)** の差を評価します。

```bash
# 層化サンプリング 100 台 × 6 サイクル（系譜 B + 系譜 A θ* 両方を評価）
.venv/bin/python tools/evaluations/evaluate_phase4_closed_loop.py

# 全 1,000 台で系譜 B (Gen 7 43B 月次 OTA 更新) を評価
.venv/bin/python tools/evaluations/evaluate_phase4_closed_loop.py --all --skip-theta

# 特定車両・制御モードを指定
.venv/bin/python tools/evaluations/evaluate_phase4_closed_loop.py -v A00001 B00633 --mode CALIBRATED_SAFE_GUARD --cycles 6
```

#### 出力サンプル（`outputs/phase4_closed_loop_adaptation.png`）
![Phase 4 多期間閉ループオンライン適応評価](images/phase4_closed_loop_adaptation.png)

- **パネルの読み方**:
  1. **左上（系譜 B：解錠遅延率推移）**: 灰破線（Static 凍結）が半年後に季節ドリフトで上昇する局面（Cycle 6）でも、青実線（Closed-Loop 月次 OTA 更新）は遅延率を大幅に抑制します。
  2. **右上（系譜 B：正味 Deep Sleep 時間推移）**: 閉ループ更新により、遅延を抑えつつ正味省電力時間 [h/台日] も同時に底上げされることを確認できます。
  3. **左下（遅延削減幅 ＆ 自動リスクガード率）**: 緑棒が Static 比の遅延改善幅 [pt]、紫線が `CALIBRATED_SAFE_GUARD` 発動車両率（学習蓄積に伴い過剰保護が段階的に解除される挙動）。
  4. **右下（系譜 A：Phase 4 推奨 $\theta^*$ フィードバック収束）**: 橙ステップ線が各サイクルで自動更新された閾値 $\theta^*$、青実線が Static 比の総合効用推移。

#### CSV 出力例①：`outputs/phase4_closed_loop_gen7_cycles.csv`（系譜 B・月次 6 サイクル実測）

| cycle | 評価期間 | エピソード数 | Static 遅延率 | Online 遅延率 | 遅延改善幅 (pt) | Static 省電力 (h/日) | Online 省電力 (h/日) | 自動リスクガード率 |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 1 | 2026-04-01〜05-01 | 4,438 | 0.180% | 0.180% | 0.000 | 6.757 | 6.757 | 42.0% |
| 2 | 2026-05-01〜06-01 | 4,233 | 0.236% | **0.165%** | **+0.071** | 6.175 | **6.469** | 22.0% |
| 3 | 2026-06-01〜07-02 | 4,251 | 0.353% | 0.353% | 0.000 | 6.576 | **6.984** | 10.0% |
| 4 | 2026-07-02〜08-01 | 4,410 | 0.272% | 0.272% | 0.000 | 6.377 | **6.597** | 16.0% |
| 5 | 2026-08-01〜09-01 | 4,257 | 0.235% | 0.235% | 0.000 | 6.485 | **6.698** | 16.0% |
| **6** | **2026-09-01〜10-01** | **4,309** | 0.441% | **0.255%** | **+0.186** | 6.143 | **6.403** | **12.0%** |

#### CSV 出力例②：`outputs/phase4_closed_loop_theta_cycles.csv`（系譜 A・$\theta^*$ フィードバック実測）

| cycle | sessions | Static $\theta$ | 適用 $\theta^*$ | 次期 $\theta^*$ | Static Ready率 | Online Ready率 | Static 効用 | Online 効用 | ROC-AUC |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| 1 | 10 | 0.45 | 0.45 | 0.25 | 40.0% | 40.0% | 0.6309 | 0.6309 | 0.8697 |
| **2** | **10** | 0.45 | **0.25** | 0.45 | 50.0% | **60.0%** | 0.7428 | **0.7708** | **0.9242** |
| 3 | 10 | 0.45 | 0.45 | 0.45 | 10.0% | 10.0% | 0.4680 | 0.4680 | 0.4511 |
| 4 | 10 | 0.45 | 0.45 | 0.25 | 0.0% | 0.0% | 0.3642 | 0.3642 | 0.7932 |

---

### 4.8 【Phase 4 / E2E】歴代 ROC 比較・フルシミュレーション・報告 PPTX

```bash
# 車両別の歴代世代 (Gen 0〜Gen 7) ROC / PR 感度特性曲線
.venv/bin/python tools/evaluations/plot_vehicle_roc.py -v A00001 -o outputs/roc_curve_A00001.png

# 3 ペルソナによる Phase 1〜4 フル E2E シミュレーション
.venv/bin/python tools/evaluations/run_evaluation.py

# 成果報告プレゼンテーションスライド (全 13 スライド) の自動生成
.venv/bin/python tools/reporting/generate_report_pptx.py
```

#### 出力サンプル①：実車別 歴代アルゴリズム ROC / PR 比較（車両 `A00001`）
![車両 A00001 歴代世代 ROC曲線比較](images/roc_curve_A00001.png)

- **読み方**: 左パネルが ROC 曲線（AUC・Brier 比較）、中央パネルが Precision-Recall 曲線（PR-AUC・最大 F1 比較）、右パネルが閾値 $\theta$ スイープ特性。Gen 0〜Gen 7 の世代進化を単一車両で比較できます。

#### 出力サンプル②：4 フェーズ E2E パレートフロント比較（`run_evaluation.py`）
![4フェーズ E2E ROC・閾値スイープ・パレートフロント比較](images/psmp_roc_and_pareto_evaluation.png)

#### 出力サンプル③：予定遅延時の動的タイムライン（`outputs/psmp_timeline_SES_0098.png`）
![予定遅延時の動的タイムライン SES_0098](images/psmp_timeline_SES_0098.png)

- **読み方**: 予想滞在 12.3 分に対して実際は 32.8 分へ遅延した異常ケース（`unexpected_delay`）。26 分経過時点で EdgeJev 側が待機電力へ落とし（総消費 `582 Wh` vs LightGBM `619 Wh`）、室温も目標 23.5℃ 付近（24.4℃）を維持できていることが分かります。

#### CSV 出力例：`outputs/strategy_comparison.csv`（5 方式総合比較）

| Strategy | ROC_AUC | Brier Loss | 平均消費 (Wh) | 常時比削減率 | 総合レディ度 | 無充電帰宅率 | 平均室温誤差 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **PSMP (EdgeJev Local AI)** | **0.8759** | **0.1156** | 687.9 | **50.9%** | **71.8** | **100.0%** | 5.06℃ |
| PSMP (LightGBM GBDT) | 0.8455 | 0.1305 | 671.6 | 52.1% | 71.5 | 100.0% | 5.16℃ |
| Statistical Timer Baseline | 0.8434 | - | 584.0 | 58.3% | 63.7 | 100.0% | 6.78℃ |
| Always-On (省電力なし) | - | - | 1,401.7 | 0.0% | 100.0 | 92.0% | 0.03℃ |
| No Pre-conditioning (完全放置) | - | - | 31.9 | 97.7% | 27.8 | 100.0% | 12.82℃ |

> あわせて出力される `outputs/roc_operating_points.csv`（34 行）には、EdgeJev / LightGBM 各モデルの $\theta = 0.10 \sim 0.90$ 全 17 動作点の `TPR`, `FPR`, `Youden J`, 快適度, 消費 Wh, 効用スコアが記録されます。

#### PPTX 出力構成：`outputs/PSMP_電力マネジメント_成果報告.pptx`（全 13 スライド）

| Slide | タイトル・収録内容 |
| :---: | :--- |
| 1〜3 | 表紙 / エグゼクティブサマリー（Gen 7 厳密定義 1,000 台検証） / 全体ゴール達成状況（旧近似 vs 厳密実測） |
| 4〜8 | 委託元 STEP1 検討書 ①入力成形 (14次元) / ②AIモデル選定 (QC8255) / ③判断ロジック・安全弁 / ④個人適応 / 学習ステップ感度分析 |
| 9〜10 | ⑤システム方式検討 (QCD DA表・OTA仕様) / UI/UX 機能分担（ゼロクリック自動判断） |
| **11〜12** | **4フェーズ処理フロー（閉ループ & Gen 7 O(1) 判定） / 評価ツール体系マップ（Phase 1〜4 × 2系譜完備 & 2種手引き）** |
| 13 | まとめと今後のロードマップ（STEP2 に向けて） |

---

## 5. Streamlit 対話 GUI ダッシュボード (`app/ui/app.py`) 画面解説＆操作手引き

ブラウザ上でスライダーやプルダウンを操作しながら、PSMP の 4 フェーズ動作と QC8255 車載エッジ推論をリアルタイムに体験・検証できる対話 GUI です。

```bash
# ダッシュボード起動（起動後、ブラウザで http://localhost:8501 を開く）
.venv/bin/streamlit run app/ui/app.py
```

### 5.1 共通左サイドバー（ドライバ設定 ＆ ROC 感度再調整コントロール）

画面左側に常時表示され、ここで変更した設定は全 5 タブへリアルタイムに反映されます。

| コントロール名 | 役割・操作のヒント |
| :--- | :--- |
| **対象ドライバ ID を選択** | 5 種類の代表ペルソナ（BEV 電費優先 / BEV 快適優先 / PHEV バランス / HEV / ICE）を切替 |
| **比較・主表示モデルの選択** | Tab 1 の KPI カードの主表示を `EdgeJev` / `LightGBM` で切替 |
| **復帰トリガー閾値 $\theta$** (`0.10 〜 0.90`) | 左（低い値）＝早めに復帰（快適・即時解錠優先）、右（高い値）＝確実な時のみ復帰（省電力優先） |
| **自宅無充電帰還こだわり度 $\alpha$** (`0.0 〜 1.0`) | 高いほど自宅帰還マージンを厳守し、出先での無駄な消費を抑制 |
| **車内快適性優先度 $\beta$** (`0.0 〜 1.0`) | 高いほど猛暑・厳冬時の事前空調（プリコンディショニング）を積極実行 |
| **途中充電許容チェックボックス** | ON の場合、SoC ガードによる空調強制カットを緩和 |
| **💾 Phase 1 プロファイルへ保存** | 調整した $(\theta, \alpha, \beta)$ を Phase 1 プロファイルへ書き戻す（Phase 4 フィードバック操作） |

---

### 5.2 Tab 1：Phase 4 帰宅後の効果可視化（時系列比較）

![Tab 1: 帰宅後の効果可視化 GUI 画面](images/ui_tab1_post_trip.png)

- **画面構成と読み方**:
  1. **セッション選択ドロップダウン（上段左）**: 振り返りたい出先駐車セッションを選択（季節・外気温・実滞在時間・異常種別 `[early_return]` / `[unexpected_delay]` を確認可能）。
  2. **Phase 2 初期判定サマリー（上段右）**: IG-OFF 直後に選択された初期ポリシー（`COMFORT_FIRST` 等）、Phase 1 / LightGBM の滞在予測、初期 SoC、自宅距離を表示。
  3. **4 つの帰宅後 KPI カード（中段）**: 駐車中消費電力量 (Wh・常時稼働比の削減率)、入車時車内温度 (℃)、入車時トータル快適・レディ度 (0〜100)、自宅無充電帰還の成否＆予想到着 SoC。
  4. **3 段 Plotly 時系列チャート（下段）**:
     - ① 事前復帰確率 $P(\text{wake})$（EdgeJev / LightGBM / 統計ベースライン）と実効 ROC 閾値 $\theta$ の交差タイミング
     - ② 車内温度（℃）と目標快適温度の推移
     - ③ 車載 4 機器の合計消費電力 (W) のステップ推移（Re-sleep 発動時の電力カットも視覚化）

---

### 5.3 Tab 2：EdgeJev vs LightGBM ROC 感度特性曲線 ＆ パレートトレードオフ比較

![Tab 2: ROC感度曲線＆パレートトレードオフ GUI 画面](images/ui_tab2_roc_pareto.png)

- **画面構成と読み方**:
  1. **上段 3 指標カード**: `EdgeJev`・`LightGBM`・`Statistical Baseline` の ROC-AUC と Brier Score（確率較正誤差：低いほど優秀）を並列表示。
  2. **左チャート（ROC 曲線）**: 横軸＝空振り稼働率 (FPR)、縦軸＝レディ感度 (TPR)。サイドバーの閾値 $\theta$ を動かすと、曲線上の動作点マーカー（赤星＝EdgeJev、緑ひし形＝LightGBM）が連動して移動します。
  3. **右チャート（パレートフロント曲線）**: 横軸＝平均消費電力量 (Wh、左ほど省電力)、縦軸＝入車時快適・レディスコア（上ほど快適）。左上に位置するほど優れたトレードオフ特性を示します。
  4. **下段比較表（スクロール表示）**: 5 方式（EdgeJev / LightGBM / Stat Baseline / Always-On / No-Precon）の総合ベンチマーク一覧。

---

### 5.4 Tab 3：Phase 1 学習済み滞在時間分布 ＆ ドライバ別カテゴリ ECDF

![Tab 3: Phase 1 学習済み滞在時間分布 GUI 画面](images/ui_tab3_phase1_ecdf.png)

- **画面構成と読み方**:
  1. **左ペイン（LightGBM 特徴量重要度 %）**: 予測に効いている特徴量ランキング（`remaining_est_minutes`, `soc_margin_pct`, `stat_cond_hazard_prob`, `ambient_temp_c` 等）を確認できます。
  2. **右ペイン上（条件別の学習済み分布テーブル）**: `Driver × POI × 平日/休日 × 時間帯 × 同乗者` ごとに学習された中央値 (`Mean_Stay_Min`)、ロバスト標準偏差 (`Std_Min`)、サンプル数を検索・ソート可能。
  3. **右ペイン下（ドライバ別カテゴリ ECDF）**: Cold-Start 補完に使用される `QUICK` / `MEDIUM` / `LONG` 別の個人癖統計（中央値 p50、IQR、最小〜最大、サンプル数）を確認できます。

---

### 5.5 Tab 4：Cold-Start 未訪問先（初訪問 POI） ＆ ナビカテゴリ連携

![Tab 4: Cold-Start 未訪問POIシミュレーション GUI 画面](images/ui_tab4_coldstart.png)

- **画面構成と読み方**:
  1. **左ペイン（初訪問セッション設定）**: 初めて行く場所の「カーナビジャンル（`QUICK` / `MEDIUM` / `LONG`）」「実際の滞在時間」「外気温」「同乗者有無」「初期 SoC」をスライダーで自由に設定。
  2. **右ペイン（制御比較サマリー）**: 従来の「一律 45 分正規分布ベースライン」と提案方式「ドライバ別カテゴリ ECDF」のレディ度・入車時室温・消費電力量・予想滞在中央値をリアルタイム比較。
  3. **下段（スクロール表示）**: 両方式の $P(\text{wake})$・室温推移比較グラフおよび実データ 50 セッションでの 4 戦略ベンチマーク表（`coldstart_unvisited_comparison.csv`）を表示。

---

### 5.6 Tab 5：QC8255 (SA8255P) 車載エッジ推論 ＆ 1,000 台全車検証

#### 上段：実機マイコン適合ベンチマーク ＆ リアルタイム推論エミュレータ
![Tab 5 上段: QC8255 マイコン適合指標＆エミュレータ GUI 画面](images/ui_tab5_qc8255_edge.png)

- **実機マイコン適合 4 指標**: ROM/SRAM `772 Bytes`、実測推論レイテンシ `12.80 ns`、動的確保 `0 Bytes`、Kryo AP `Power-Gated` を一望可能。
- **リアルタイム推論エミュレータ**:
  - 左欄で **パワートレイン種別（BEV/PHEV/HEV/ICE）**、**滞在カテゴリ**、**経過時間**、**現在 SoC**、**起床後経過時間（Re-sleep Guard 用）**、**ドア解錠検知**、**突発フラグ** を操作すると、右欄に C99 / Rust 実機ロジックと同一の推奨電力状態（`S0`〜`S4`）と判定理由コード（例: `GUARD_BEV_DCDC_CUTOFF`, `GUARD_RESLEEP_TIMEOUT_RETREAT`）が即座に表示されます。

#### 下段：Gen 7 1,000 台 × 548 日実データ 厳密時系列検証ダッシュボード
![Tab 5 下段: Gen 7 1,000台全車検証ダッシュボード GUI 画面](images/ui_tab5_gen7_dashboard.png)

- **4 つの Gen 7 厳密 KPI カード**: 段階 1（長期 7h/日達成率・長期両方達成率・通常遅延 ≦1.2% 達成率）および段階 2（突発除外 0 件達成率）を 1,000 台実測値で表示。
- **2 枚の全車分布ヒストグラム**: 左＝長期駐車（≧72h）正味 Deep Sleep 分布（赤破線 7.0h 目標）、右＝通常駐車 解錠遅延率分布（赤破線 1.2% 目標）。
- **下段 3 つの展開テーブル（Expander）**: クリックすると「Gen 7 全 5 制御モード横断比較」「二層評価（要因①〜③層別・残差）」「1,000 台全車一覧テーブル」を展開して詳細検索・CSV ダウンロードが可能です。

---

## 6. よくある質問・トラブルシューティング (FAQ)

- **Q. グラフの日本語が文字化け（豆腐 □□□）する**
  - A. Linux 環境では `fonts-noto-cjk` をインストールしてください（WSL 環境では Windows の `YuGothR.ttc` / `meiryo.ttc` を自動検出します）。
- **Q. 全 1,000 台の評価にどれくらい時間がかかるか？**
  - A. Gen 7 厳密系（`export_vehicle_evaluation_sheet.py`, `evaluate_phase4_closed_loop.py --all --skip-theta`）は約 20〜60 秒で完了します。まずは `-v A00001` や `--sample 100` で数秒確認してから `--all` を実行するのがおすすめです。
- **Q. 車両 ID にどんな値があるか知りたい**
  - A. グループ A は `A00001`〜`A00103`（103 台）、グループ B は `B00001`〜`B00897`（897 台）です。`plot_vehicle_roc.py --list-vehicles` でも一覧表示できます。
- **Q. Streamlit UI の起動が重い場合は？**
  - A. 初回起動時のみ LightGBM 学習と Tab 2 の ROC スイープを `@st.cache_resource` でキャッシュ計算するため数秒〜十数秒かかりますが、2 回目以降のタブ切替やスライダー操作は即座に応答します。
