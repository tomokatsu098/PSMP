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
│   └── gen5_powertrain/           #   - [Gen 5] 長期放置分離 & パワートレイン連動型安全弁
│
├── tests/                         # 単体・結合テストスイート
├── data/                          # 評価用データ (.csv.gz)
├── outputs/                       # 実行結果・生成グラフ・レポートPPTX
└── docs/                          # 車載仕様書・論文ドラフト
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

## 🚀 実行方法

```bash
# 1. 依存関係のセットアップ (Editableインストール)
pip install -e .

# 2. 単体・統合テストの実行
.venv/bin/pytest -v

# 3. 車載HMI・ROC再調整ダッシュボード (Streamlit UI) の起動
.venv/bin/streamlit run app/ui/app.py

# 4. 各種精度評価・ベンチマークの実行
.venv/bin/python tools/evaluations/run_evaluation.py
.venv/bin/python tools/evaluations/evaluate_coldstart_strategies.py
.venv/bin/python tools/evaluations/evaluate_long_parking_and_spontaneous.py

# 5. 車両ID指定によるROCカーブ出力ツール
.venv/bin/python tools/evaluations/plot_vehicle_roc.py --list-vehicles
.venv/bin/python tools/evaluations/plot_vehicle_roc.py --vehicle-id A00001
.venv/bin/python tools/evaluations/plot_vehicle_roc.py -v B00741 -o outputs/roc_B00741.png -n 50

# 6. 委託元報告用プレゼンテーションスライド (PPTX) の自動生成
.venv/bin/python tools/reporting/generate_report_pptx.py
```
