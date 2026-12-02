# PSMP (Power-Saving Management for Parked Vehicles)

出先の駐車場に駐車した際、車載機器を適切に省電力モードへ移行させ、ドライバが戻ってくる時間を予測して事前に必要な機器を復帰・レディ状態にし、スムーズな発進と電費（自宅無充電帰還）のトレードオフを最適化する省電力マネジメント機構のプロトタイプ、実機マイコン組込エンジン、および研究開発評価フレームワークです。

---

## 📂 ディレクトリ構成（AAOS/車載アプリ標準 3層アーキテクチャ）

本リポジトリは、車載AAOS等の標準的アプリケーション設計に準拠し、**「アプリ本体 (`app/`)」**（コア制御部とUI部）、**「研究開発支援ツール群 (`tools/`)」**、**「アルゴリズム進化の足跡 (`footprints/`)」** の3層に明確に分離して管理されています。

```text
PSMP/
├── app/                           # 🚗 実際に電力マネジメントを実施するアプリ本体
│   ├── core/                      #   【コア部】判断・制御・エッジ推論
│   │   ├── python/psmp/           #     - 車載Pythonロジック (Phase 1〜3 / パワートレイン保護 / ガード)
│   │   └── embedded/              #     - Qualcomm QC8255 (SA8255P) Cortex-R52 実機組込
│   │       ├── c/                 #       - C99 ゼロアロケーション実装 (ROM 772B, 12.8ns)
│   │       └── rust/              #       - Rust no_std 実装
│   └── ui/                        #   【UI部】可視化・ROC再調整ダッシュボード (車載HMI)
│       └── app.py                 #     - Streamlit UI本体 (Tab 1〜5)
│
├── tools/                         # 🔬 研究開発・実証実験を支援するツール群
│   ├── evaluations/               #   - 精度検証・ベンチマーク (学習ステップ, Cold-start, 長期放置)
│   ├── data_loaders/              #   - 1,000台実走行ログからの駐車セッション抽出
│   ├── reporting/                 #   - 成果報告スライド (PPTX) 自動生成
│   └── post_trip/                 #   - 帰宅後の効果集計・ROC再調整ロジック (Phase 4)
│
├── footprints/                     # 📜 現在まで進化してきた検討アルゴの足跡
│   ├── README.md                  #   - アルゴリズム進化の歴史と技術解説
│   ├── gen0_baseline/             #   - [Gen 0] 委託元初期ベースライン (deep7.py)
│   ├── gen1_gaussian/             #   - [Gen 1] 単一正規分布モデル (多峰性失敗の教訓)
│   ├── gen2_ml_regression/        #   - [Gen 2] LightGBMモデル (車載マイコン制約の教訓)
│   ├── gen3_ecdf_multimodal/      #   - [Gen 3] ECDF・カプランマイヤー生存関数 (AUC 0.70達成)
│   ├── gen4_coldstart/            #   - [Gen 4] 未訪問先「個人癖×ナビカテゴリ」戦略 (AUC 0.81)
│   ├── gen5_powertrain/           #   - [Gen 5] 長期放置分離 & パワートレイン連動型安全弁
│   ├── gen6_embedded_edge/        #   - [Gen 6] QC8255 Cortex-R52 C99 / Rust no_std 組込エッジ
│   └── gen7_calibrated_strict/    #   - [Gen 7] 43B キャリブレーション済みビットマップ & 厳密因果評価
│
├── tests/                         # 単体・結合テストスイート
├── data/                          # 評価用データ (.csv.gz)
├── outputs/                       # 実行結果・生成グラフ・レポートPPTX
└── docs/                          # 車載仕様書・論文ドラフト・各種手引き＆フローチャート
    ├── PHASE_FLOWS_AND_TOOLS.md   #   - 評価ツール体系マップ & Phase 1〜4 Mermaid フローチャート
    ├── TOOLS_USER_GUIDE.md        #   - 【委託元向け】評価ツール解説 ＆ 利用手引き
    ├── PRODUCT_INTEGRATION_GUIDE.md # - 【製品搭載向け】QC8255 C99 / Rust / 43B OTA 実装解説＆手引き
    └── GLOSSARY.md                #   - プロジェクト共通用語辞書（因果律・43B・安全弁・評価指標）
```

---

## 4フェーズ (Phase 1 〜 Phase 4) アーキテクチャ

1. **Phase 1: 学習すべき情報を収集するフェーズ (`app/core/python/psmp/phase1_collector_learner.py`)**
   - ドライバIDごとの駐車開始タイミング (`IG-OFF`) と発進タイミング (`IG-ON`)、座標、日時、同乗者有無を収集し、多峰性ECDF分布と個人癖プロファイルを学習・保持します。
2. **Phase 2: 駐車してIG-OFFしてから省電力マネジメントを実施するフェーズ (`app/core/python/psmp/phase2_ig_off_planner.py`)**
   - `IG-OFF` 直後に自宅までの帰還必要電力量と現在SoCから余剰電力バジェットを算出し、初期ポリシーモードと車載4機器（空調HVAC、IVI/ナビ/通信、バッテリー温調、監視Sentry）の初期省電力状態を決定します。
3. **Phase 3: 駐車中、ドライバが戻ってくるまで監視・待機・省電力モード調整するフェーズ (`app/core/python/psmp/phase3_parked_monitor.py`)**
   - 駐車中に環境・経過時間・SoCを監視し、リードタイム内の帰還確率 $P(\text{wake})$ を1パス推論。
   - パワートレイン別安全弁（BEV 20%遮断、PHEV 15%遮断、HEV/ICE暗電流最小化）、予定遅延時の再スリープ (`Re-sleep Guard`)、猛暑・厳冬・同乗者あり時の優先復帰を動的に実行します。
4. **Phase 4: 帰宅後、効果を可視化し、かつ、次回に向けて再調整できるUIフェーズ (`app/ui/` & `tools/post_trip/`)**
   - 帰宅後に省電力削減量 (Wh)、入車時快適度・レディ達成率、無充電帰宅の成否を可視化します。
   - ROC動作点閾値 $\theta$ や個人嗜好バランス（自宅充電こだわり度 vs 車内快適性）を再調整し、Phase 1 プロファイルへフィードバックします。

---

## 🧭 評価ツール体系（Phase 1〜4 完全網羅マトリクス）

ツール群は **4フェーズ** と **2つの評価系譜（系譜 A: 4機器・ROC/快適性系 / 系譜 B: Gen 7 厳密・解錠遅延/暗電流系）** で体系化されています。

- **詳細フローチャート・体系マップ**: [docs/PHASE_FLOWS_AND_TOOLS.md](docs/PHASE_FLOWS_AND_TOOLS.md)
- **委託元・ツール利用者向け手引き**: [docs/TOOLS_USER_GUIDE.md](docs/TOOLS_USER_GUIDE.md)
- **製品搭載・車載 ECU / OTA 開発者向け手引き**: [docs/PRODUCT_INTEGRATION_GUIDE.md](docs/PRODUCT_INTEGRATION_GUIDE.md)
- **プロジェクト共通用語辞書**: [docs/GLOSSARY.md](docs/GLOSSARY.md)

| 対象フェーズ | 主なツール | 評価内容・役割 | 系譜 |
| :--- | :--- | :--- | :---: |
| **共通基盤** | `tools/data_loaders/real_data_loader.py` | 1,000台走行ログからの駐車セッション抽出 | A / B |
| **Phase 1**<br>(収集・学習) | `plot_vehicle_ecdf.py`<br>`evaluate_learning_steps.py`<br>`evaluate_coldstart_strategies.py`<br>`verify_integrated_coldstart.py` | ECDF適合度・多峰性・ハザード分析<br>学習期間 7〜365日の学習曲線<br>未訪問POIの4戦略比較・ナビ連携検証 | A |
| **Phase 2**<br>(IG-OFF計画) | `evaluate_phase2_ig_off_planner.py` | 4パワートレイン (BEV/PHEV/HEV/ICE) 初期計画・帰還電費バジェット・SoCストレス安全弁ベンチマーク | A |
| **Phase 3**<br>(駐車中制御) | `evaluate_strict_unlock_delay.py`<br>`export_vehicle_evaluation_sheet.py`<br>`plot_vehicle_long_parking.py`<br>`plot_vehicle_strict_histograms.py`<br>*(旧 `evaluate_long_parking_and_spontaneous.py` は非推奨)* | Gen 7 完全因果・解錠遅延率 & 正味DeepSleep時間評価<br>5モード比較 Excel シート出力<br>常用スロット・長期駐車タイムライン可視化<br>5カテゴリ別ヒストグラム & 未達要因①〜③診断 | **B** |
| **Phase 4**<br>(帰宅後評価) | `tools/post_trip/phase4_post_trip_evaluator.py`<br>`evaluate_phase4_closed_loop.py`<br>`plot_vehicle_roc.py` | ROC/PR曲線・AUC・Brier算出、$\theta^*$ 最適化<br>月次43B OTA更新 & $\theta^*$ 多期間閉ループ適応評価<br>実車別・歴代世代 (Gen 0〜7) ROC比較 | A + B |
| **横断・E2E**<br>(UI / 報告) | `run_evaluation.py`<br>`app/ui/app.py` (Streamlit Tab 1〜5)<br>`tools/reporting/generate_report_pptx.py` | 4フェーズ通しシミュレーション<br>対話ダッシュボード (P1 / P3 Edge / P4)<br>成果報告スライド (`.pptx`) 自動生成 | A + B |

---

## 🚀 実行方法

```bash
# 1. 依存関係のセットアップ (Editableインストール)
pip install -e .

# 2. 単体・統合テストの実行
.venv/bin/pytest -v

# 3. 車載HMI・ROC再調整ダッシュボード (Streamlit UI) の起動
.venv/bin/streamlit run app/ui/app.py

# 4. Phase 1 / Phase 2 / Phase 4 評価ツール (系譜 A + 閉ループ)
.venv/bin/python tools/evaluations/run_evaluation.py
.venv/bin/python tools/evaluations/evaluate_learning_steps.py
.venv/bin/python tools/evaluations/evaluate_coldstart_strategies.py
.venv/bin/python tools/evaluations/plot_vehicle_ecdf.py -v A00001
.venv/bin/python tools/evaluations/evaluate_phase2_ig_off_planner.py
.venv/bin/python tools/evaluations/evaluate_phase4_closed_loop.py
.venv/bin/python tools/evaluations/plot_vehicle_roc.py --list-vehicles
.venv/bin/python tools/evaluations/plot_vehicle_roc.py -v A00001

# 5. Phase 3 厳密評価ツール (系譜 B: Gen 7 43Bビットマップ・1,000台全車)
.venv/bin/python tools/evaluations/evaluate_strict_unlock_delay.py
.venv/bin/python tools/evaluations/export_vehicle_evaluation_sheet.py            # 全1,000台 -> Excel
.venv/bin/python tools/evaluations/export_vehicle_evaluation_sheet.py -v A00001  # 単体車両 -> Excel
.venv/bin/python tools/evaluations/plot_vehicle_long_parking.py -v A00001
.venv/bin/python tools/evaluations/plot_vehicle_strict_histograms.py -v B00633

# 6. 委託元報告用プレゼンテーションスライド (PPTX) の自動生成
.venv/bin/python tools/reporting/generate_report_pptx.py
```
