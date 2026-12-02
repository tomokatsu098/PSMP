# PSMP 評価ツール解説 ＆ 利用手引き（委託元・評価担当者向け）

本ドキュメントは、PSMP（Power-Saving Management for Parked Vehicles）の評価・分析ツール群を利用される **委託元担当者・データ分析者・技術レビュー担当者向け** の実用マニュアルです。
環境構築から「目的に応じたツールの選び方」、各ツールの実行コマンド・出力結果の読み方、Streamlit 対話 UI の操作方法までを網羅しています。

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

## 4. ツール別 詳細リファレンス＆出力の読み方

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

#### Excel シートの読み方
- **サマリーシート**: 5 モード比較、長期駐車（≧72h）/ 通常駐車（＜72h）別の達成率・平均正味 Deep Sleep 時間・解錠遅延率
- **車両別一覧シート**: 車両 ID ごとの達成フラグ（PASS / FAIL）、グループ（A/B）、学習トリップ数、遅延回数
- **遅延エピソード明細シート**（少数車両指定時）: 解錠遅延が発生した個別エピソードの日時・場所・滞在時間を確認可能

---

### 4.2 【Phase 3 診断】5 カテゴリ別ヒストグラム ＆ 要因診断 (`plot_vehicle_strict_histograms.py`)

「なぜその車両で遅延が発生したのか？」を視覚的に特定するための診断ツールです。

```bash
# 全 1,000 台の分布と診断チャートを生成
.venv/bin/python tools/evaluations/plot_vehicle_strict_histograms.py

# 単体車両（例: B00633）を深掘り診断
.venv/bin/python tools/evaluations/plot_vehicle_strict_histograms.py -v B00633

# グループ A のみ絞り込み
.venv/bin/python tools/evaluations/plot_vehicle_strict_histograms.py --group A -o outputs/hist_group_A
```

#### 出力される 2 枚のチャートの読み方
1. **`<prefix>_category_ecdf_hist.png`（結果・分布メインチャート）**
   - 上段: 5 カテゴリ（`HOME_OVERNIGHT`, `HOME_LONG`, `OUT_QUICK`, `OUT_MEDIUM`, `OUT_LONG`）の滞在時間ヒストグラム（正常 vs 遅延の色分け）＋実測 ECDF
   - 下段: 長期正味 Deep Sleep [h/日]・長期遅延率 [%]・通常遅延率 [%] の分布と目標線（7.0h / 1.2%）
2. **`<prefix>_diagnostics_hist.png`（未達要因①〜③ 診断チャート）**
   - **要因① ドリフト診断**: 学習実績の復帰時間帯 vs 評価時に遅延が発生した時間帯のズレを確認
   - **要因② 低頻度診断**: 学習トリップ数不足によるスロット未カバー有無を確認
   - **要因③ 小分母診断**: 長期駐車回数が極端に少ない（例: 1〜2回中1回遅延で 50% になる）現象を判別
   - **正味 Deep Sleep 効率**: 駐車時間に対する正味省電力比率の分布

---

### 4.3 【Phase 3 長期可視化】長期駐車・常用スロット分析 (`plot_vehicle_long_parking.py`)

```bash
# 利用可能な車両 ID 一覧を確認
.venv/bin/python tools/evaluations/plot_vehicle_long_parking.py --list-vehicles

# 車両 A00001 の常用スロット・長期駐車タイムラインを生成
.venv/bin/python tools/evaluations/plot_vehicle_long_parking.py -v A00001 -o outputs/long_parking_A00001.png
```

- **読み方**: 7 曜日 × 24 時間のヒートマップで「常用乗車スロット（Sleep）」と「非利用時間帯（Deep Sleep）」が一目で分かり、代表的な 72 時間以上の長期駐車エピソードでいつ Sleep/Deep Sleep が切り替わったかを時系列で確認できます。

---

### 4.4 【Phase 3 基礎ベンチマーク】1,000 台厳密シミュレータ (`evaluate_strict_unlock_delay.py`)

```bash
.venv/bin/python tools/evaluations/evaluate_strict_unlock_delay.py
```

- `outputs/strict_unlock_delay_*.csv`（ベースライン比較、閾値スイープ、要因層別化、残差分析）を一括生成します。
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

- **読み方**: `plot_vehicle_ecdf.py` では **Sarle's Bimodality Coefficient (BC > 0.555 で多峰性あり)**、KS 統計量、Wasserstein 距離により「なぜ単一ガウス分布ではなく ECDF が必須か」を定量的に確認できます。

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

- **出力ファイル**:
  - `outputs/phase2_ig_off_summary.csv`（パワートレイン別の無充電帰宅余裕率、EMERGENCY_SAVE 発動率、4機器初期省電力移行率）
  - `outputs/phase2_ig_off_details.csv`（セッション × パワートレイン別明細）
  - `outputs/phase2_ig_off_benchmark.png`（初期ポリシー分布、4機器初期省電力率、外気温 1.15 倍係数散布図、初期 SoC 15〜85% ストレススイープ曲線）

---

### 4.7 【Phase 4 閉ループ評価】多期間オンライン適応評価 (`evaluate_phase4_closed_loop.py`)

月次（6 サイクル）のローリングウィンドウで、**凍結モデル (Static)** と **閉ループ月次更新 (Closed-Loop Online)** の差を完全因果で評価します。

```bash
# 層化サンプリング 100 台 × 6 サイクル（系譜 B + 系譜 A θ* 両方を評価）
.venv/bin/python tools/evaluations/evaluate_phase4_closed_loop.py

# 全 1,000 台で系譜 B (Gen 7 43B 月次 OTA 更新) を評価
.venv/bin/python tools/evaluations/evaluate_phase4_closed_loop.py --all --skip-theta

# 特定車両・制御モードを指定
.venv/bin/python tools/evaluations/evaluate_phase4_closed_loop.py -v A00001 B00633 --mode CALIBRATED_SAFE_GUARD --cycles 6
```

- **出力ファイル**:
  - `outputs/phase4_closed_loop_gen7_cycles.csv`（サイクル別の Static vs Online 遅延率・改善幅 [pt]・正味 Deep Sleep 時間・自動リスクガード率）
  - `outputs/phase4_closed_loop_theta_cycles.csv`（系譜 A の推奨 $\theta^*$ 収束と総合効用推移）
  - `outputs/phase4_closed_loop_adaptation.png`（4 パネル可視化チャート）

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

---

## 5. Streamlit 対話ダッシュボード (`app/ui/app.py`) 利用ガイド

```bash
.venv/bin/streamlit run app/ui/app.py
```

起動後、ブラウザで `http://localhost:8501` を開くと左サイドバーでドライバ嗜好（$\theta$, $\alpha$, $\beta$, 途中充電許容）を調整でき、以下の 5 タブでリアルタイムに挙動を確認できます。

| タブ | 対応フェーズ | 主な操作・確認できる内容 |
| :--- | :---: | :--- |
| **Tab 1**: 帰宅後の効果可視化 | Phase 4 | 個別駐車セッションの室温・SoC・4機器状態・消費電力量 (Wh) の時系列比較 |
| **Tab 2**: ROC 感度曲線 ＆ パレート比較 | Phase 4 | $\theta$ スライダー変更に伴う快適度 vs 省電力率のトレードオフ確認、推奨 $\theta^*$ 適用 |
| **Tab 3**: 学習済み滞在時間分布 | Phase 1 | ドライバ×POI 別 ECDF とカテゴリ別滞在時間分布の閲覧 |
| **Tab 4**: Cold-Start 未訪問先 | Phase 1 | 初訪問 POI におけるナビカテゴリ連携の予測分布と精度確認 |
| **Tab 5**: QC8255 車載エッジ推論 | Phase 3 | Cortex-R52 実機エミュレータ（経過時間・SoC・曜日時刻入力に対する即時判定）＆ 1,000 台検証サマリー |

---

## 6. よくある質問・トラブルシューティング (FAQ)

- **Q. グラフの日本語が文字化け（豆腐 □□□）する**
  - A. Linux 環境では `fonts-noto-cjk` をインストールしてください（WSL 環境では Windows の `YuGothR.ttc` / `meiryo.ttc` を自動検出します）。
- **Q. 全 1,000 台の評価にどれくらい時間がかかるか？**
  - A. Gen 7 厳密系（`export_vehicle_evaluation_sheet.py`, `evaluate_phase4_closed_loop.py --all --skip-theta`）は約 20〜60 秒で完了します。まずは `-v A00001` や `--sample 100` で数秒確認してから `--all` を実行するのがおすすめです。
- **Q. 車両 ID にどんな値があるか知りたい**
  - A. グループ A は `A00001`〜`A00103`（103 台）、グループ B は `B00001`〜`B00897`（897 台）です。`plot_vehicle_roc.py --list-vehicles` でも一覧表示できます。
