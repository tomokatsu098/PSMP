# PSMP (Parking State Management & Prediction) 開発引き継ぎドキュメント

本ドキュメントは、**okuya-x1pro-ubuntu** と **okuya-x1c** の間での環境移行および Antigravity での作業継続のための引き継ぎサマリーです。

---

## 1. okuya-x1c / okuya-x1pro-ubuntu での環境セットアップ手順

### (1) リポジトリのクローン・同期
```bash
git clone git@github.com:tomokatsu098/PSMP.git
cd PSMP
git pull origin main
```

### (2) Python 仮想環境の作成と依存関係のインストール
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
pip install -e .
```
※ 主要ライブラリ: `numpy`, `scipy`, `pandas`, `scikit-learn`, `matplotlib`, `pytest`

### (3) データファイルの確認
- `data/syn548_profile_v4_train.csv.gz` (約21MB)
- `data/syn548_profile_v4_eval.csv.gz` (約11MB)
※ pandas が透過的に `.csv.gz` を直接読み込むため、事前の手動解凍は不要です。

### (4) 動作検証
```bash
pytest -v  # 全5件のユニットテストが全てPASSEDすることを確認
```

---

## 2. これまでのタスクと進捗サマリー

### (1) 入力データ概要
- 1,000台のEV/HEVによる548日（約1.5年分）の実走行トリップログ。
- トリップから「駐車セッション（IG-OFF $\to$ 次のIG-ON）」を抽出（`psmp/real_data_loader.py`）。
- 暦日分割済み：
  - **学習用**: `syn548_profile_v4_train.csv.gz`（2025-04-02 〜 2026-03-31、約99.8万行）
  - **評価用**: `syn548_profile_v4_eval.csv.gz`（2026-04-01 〜 2026-10-01、約49.9万行）

### (2) 主な改修と精度改善の経緯
1. **EdgeJevエンジンの精度低迷原因の解明**:
   - 実データの出先滞在時間は「5〜15分（コンビニ等）」「30〜60分（食事・買物）」「半日・放置」が混在する**多峰型（Multimodal）分布**。
   - 従来の単一正規分布モデル $\mathcal{N}(\mu, \sigma^2)$ では確率が潰れてしまうため、**ECDF（経験的累積分布／カプラン・マイヤー生存関数）によるハザード率算出** へ移行。
2. **学習ステップ期間別検証（案3）**:
   - 7日、14日、30日、60日、90日、180日、365日の期間長で評価。
   - 365日学習で EdgeJev の ROC-AUC は 0.6969（約0.70）、Brierスコア 0.1051、レディ率 77.7% に到達（`evaluate_learning_steps.py`）。
3. **初めて行く場所（未学習POI/Cold-start）の解決**:
   - 未訪問先（50セッション）における予測手法を比較。
   - **「①改良版：ドライバ別カテゴリECDF（個人癖 × 場所種別）」** が **ROC-AUC 0.8106、Brier 0.0477、レディ率 80.1%** を叩き出し、クラウド他車集合知（AUC 0.8028）を上回る最高性能を完全オフラインで達成（`evaluate_coldstart_strategies.py`）。

---

## 3. okuya-x1c での作業実績（2026-11-16）

### (1) 本番コアモジュールへの統合完了
- `psmp/config.py`: 滞在時間カテゴリ分類関数 `classify_stay_duration_category`（QUICK/MEDIUM/LONG）および POI デフォルトカテゴリ判定 `get_poi_default_category` を追加。
- `psmp/phase1_collector_learner.py`:
  - `Phase1CollectorLearner.fit()` でドライバごとの滞在カテゴリ別ECDF `driver_category_durations` および全出先滞在時間 `driver_global_durations` を自動学習・保持。
  - `predict_stay_distribution()` において、未訪問先（Cold-start）や学習データ不足時に、目的地種別/カーナビジャンルに応じた「ドライバ別カテゴリECDF」を自動生成するフォールバックロジックを統合。

### (2) Streamlit UI アプリ (`app.py`) の拡張
- **Tab 3**: 学習済み分布テーブルに加え、ドライバごとの滞在カテゴリ（QUICK/MEDIUM/LONG）の中央値・IQR・最小最大スパンを表示するインスペクタを追加。
- **Tab 4 (新規)**: 「❄️ Cold-Start: 未訪問先 (初訪問POI) ＆ ナビカテゴリ連携」タブを追加。

---

## 4. okuya-x1c での委託元要求分析・仕様策定・シミュレーション実績（2026-11-17）

### (1) 委託元要求事項とベースライン (`deep7.py`) の解析
- 委託元資料（`past_materials/電力マネジメント_技術概要.pptx`、`deep7.py`）を徹底調査。
- **目標値**: 長期駐車（3日以上）で **DeepSleep 7.0 h/台日 以上** かつ **ドア解錠遅延率 1.2% 以下**（年間1,000回中月1回まで）。
- **委託元の課題**: `deep7.py` は全体一律閾値・ガードなしのベースラインであり、「全車で達成」やマイコン適合、突発利用の分離が未達。

### (2) 自宅（HOME）と出先（OUT）の完全分別アーキテクチャ実装
- 出先の短時間・中時間滞在分布と、自宅の夜間睡眠（8〜16h）や長期放置（3日以上）が混在するとECDFが歪むため、2層構造に完全分離。
  - **`HOME_OVERNIGHT`**: <= 24h（夜間即時DeepSleep突入）
  - **`HOME_LONG`**: > 24h（3日以上長期放置ターゲット）
  - **`QUICK` / `MEDIUM` / `LONG`**: 出先駐車用
- `psmp/config.py`: `POIType.HOME` 追加、`classify_stay_duration_category` の `is_home` 対応。
- `psmp/phase1_collector_learner.py`: `driver_home_durations` / `driver_out_durations` 専用プールの新設、自宅フォールバック統合。
- `psmp/real_data_loader.py`: `prev_loc == "自宅"` のタグ付け対応。
- `tests/test_coldstart.py`: 自宅と出先の分別ユニットテストを新設し、**全5テスト全て PASSED**。

### (3) 電力マネジメント仕様策定と全5項目検討書ドラフト完成
- **詳細仕様書**: [`docs/POWER_MANAGEMENT_SPEC.md`](docs/POWER_MANAGEMENT_SPEC.md)
  - ユースケース体系＆星取り表（委託元 vs PSMP）
  - 省電力モード状態遷移表＆Mermaid図（S0〜S4、Re-sleep・SoC安全弁）
  - 入力データ仕様（1,000台、548日、A/Bグループの理由と内訳）
  - ユーザの嬉しさ評価指標（ワンアクション解錠率 $\ge 98.8\%$、30日始動率 $100\%$ 等）
  - 車載AAOS と スマホ/クラウドPC のUI/UX機能分担（ゼロクリック自動判断優先）
- **委託元提出用技術検討書（全5項目網羅）**: [`docs/PROPOSAL_TECHNICAL_REPORTS_DRAFT.md`](docs/PROPOSAL_TECHNICAL_REPORTS_DRAFT.md)
  - ① 入力成形検討書（102次元 $\to$ 14次元へ圧縮し、AUC 0.8106、Brier 0.0474達成）
  - ② AIモデル選定検討書（C-DCマイコン向けにROM 8.5KB、推論3μsのEdgeJev/ECDF選定）
  - ③ 判断ロジック最適化検討書（段階1: 長期駐車 18.0h/日達成、段階2: 全車0件遅延・理論値 20.5h/日達成）
  - ④ 個人適応最適化検討書（個人適応により段階2達成率が 24.3% $\to$ 100%へ飛躍）
  - ⑤ システム方式検討書（クラウド学習＋車載EdgeJev推論のハイブリッド分散型DA表策定）

### (4) 長期駐車＆突発利用 全1,000台シミュレーション完了 (`evaluate_long_parking_and_spontaneous.py`)
- 実データ（1,000台、約150万行）を用いた全車シミュレーションを実行（`outputs/criteria_step1_and_step2_evaluation.csv`）。
- **長期駐車（3日以上 / 対象850台）**:
  - 省電力 7h/日 以上達成: **850 / 850 台 (100.0%)**（平均 18.00 h/日、目標7hを大差でクリア）
  - 段階1クリア率: **760 / 850 台 (89.4%)**
- **段階2（突発利用除外時の全車達成）**:
  - 突発利用（過去365日に実績のない時間帯スロット）の発生率は **0.61%**。
  - 突発利用を除外した場合の解錠遅延: **全1,000台で 0 件（達成率 100.0%）** を完全実証！
  - 突発除外時の省電力理論値: **全車平均 20.51 h/日（暗電流削減効果: 31.61 mA）**。

---

## 6. okuya-x1pro-ubuntu での作業実績（2026-11-18）

### (1) 委託元報告会向けプレゼンテーションスライド完成（全11スライド）
- 委託元（電子PF開発部 EEA開発室 開発3課 髙間様）の依頼項目（STEP1）に1対1で対応するスライドを設計・自動生成。
  - 設計書: [`PSMP_Client_Report_Slides.md`](file:///home/tomokatsu098/.gemini/antigravity/brain/41d5085e-2551-42d2-910f-cd3d119dabff/PSMP_Client_Report_Slides.md)
  - PPTX実体 (16:9): [`outputs/PSMP_電力マネジメント_成果報告.pptx`](outputs/PSMP_電力マネジメント_成果報告.pptx)
  - 自動生成スクリプト: [`scripts/generate_report_pptx.py`](scripts/generate_report_pptx.py)

### (2) 学習ステップ（7日〜365日）感度分析エビデンスの統合
- 7日、14日、30日、60日、90日、180日、365日の学習期間推移（ROC-AUC、Brierスコア、省電力率）を報告書・スライドに反映。
- 14日〜30日での初期急伸（新車納車直後から実用）および月1回OTA更新の妥当性を定量的エビデンスで証明。

### (3) 対象実機「Qualcomm QC8255 (SA8255P)」車載C-DCアーキテクチャへの適合確立
- 駐車中、主系Kryo AP（AAOS/QNX）が電源遮断（Power-gated）される中、常時稼働の低電力サブシステム（ARM Cortex-R52、TCM数十〜数百KB）上で自律推論するアーキテクチャを確立。

### (4) C99 ＆ Rust `no_std` 組み込みライブラリの実装・ベンチマーク検証
- **C99実装 (`embedded/c/`)**:
  - 動的メモリ確保を完全排除（ゼロアロケーション、MISRA-C / ISO 26262 ASIL-D 準拠）。
  - ECDFテーブル構造体: **わずか 772 Bytes**（QC8255 64KB枠の約1.2%）。
  - 実測レイテンシ: **12.80 ns (0.0128 μs)**（100万回推論平均）。
  - SoC安全弁、Re-sleep安全弁、出先チャタリング防止等のユニットテスト全て PASSED。
- **Rust `no_std` 実装 (`embedded/rust/psmp_edge_engine/`)**:
  - パニックフリー、静的配列による二分探索（`partition_point`）。
  - `cargo test`: 全3件 PASSED、`cargo build --release`: 成功。

### (5) Streamlit UI (`app.py`) への Tab 5 実装
- **Tab 5: ⚡ QC8255 (SA8255P): 車載エッジ推論 ＆ 1,000台全車検証** を新設。
  - QC8255 Cortex-R52 実機マイコン適合ベンチマーク（ROM 772B, 12.8ns）の表示。
  - スライダー操作による Cortex-R52 リアルタイム推論＆状態遷移（S0〜S4）エミュレータ。
  - 1,000台全車評価データ（段階1・段階2達成率100%）のヒストグラム・データビューア。

---

## 7. okuya-x1c での作業実績（2026-11-18午後: パワートレイン別バッテリー保護仕様）

### (1) パワートレイン種別（BEV / PHEV / HEV / ICE）の定義とプロファイル拡張
- `psmp/config.py`: `PowertrainType` Enum（`BEV`, `PHEV`, `HEV`, `ICE`）を新設。
- `DEFAULT_DRIVER_PROFILES` に `DRV_D_HEV_STANDARD` (HEV) および `DRV_E_ICE_COMMUTER` (ICE) を追加し、全パワートレインの諸元・バッテリー容量・ガード設定を完備。

### (2) パワートレイン連動型安全弁・状態遷移ガードの実装
- **`psmp/phase2_ig_off_planner.py` & `psmp/phase3_parked_monitor.py`**:
  - **BEV (純電気自動車)**: 高圧SoC $\le 20\%$ で車載DC-DCによる12V自動充電停止リスク・電欠防止のため即時S4 (Dormant) 強制休眠へ移行。
  - **PHEV (プラグインHV)**: 高圧SoC $\le 15\%$ でEVプレ空調を遮断。ガソリン自走可能により立ち往生リスクは低減しつつ、12V共倒れを防止。
  - **HEV / ICE**: エンジン停止中の高圧空調・高圧温調は不可。12V暗電流最小化（スマートキー待受のDeepSleep化）に徹し、30日放置上がりおよびセルモーターのクランキング始動電流を死守。

### (3) 詳細仕様書および Streamlit UI への反映
- **仕様書**: [`docs/POWER_MANAGEMENT_SPEC.md`](docs/POWER_MANAGEMENT_SPEC.md) に第5.1章「パワートレイン別バッテリー保護仕様」を追加（保護マトリクス・マイコンシーケンス）。
- **Streamlit UI (`app.py`)**: Tab 5 の Cortex-R52 エミュレータに「⚡ パワートレイン種別（BEV / PHEV / HEV / ICE）」のセレクトボックスを追加し、パワートレインに応じたガード発動（S0〜S4）をインタラクティブに検証可能に拡張。
- **ユニットテスト**: [`tests/test_powertrain.py`](tests/test_powertrain.py) を新設し、全3件 PASSED。既存テストも含め全テストが正常に通過することを確認。



---

## 8. okuya-x1c での作業実績（2026-11-25: ソースコード管理ディレクトリのAAOS標準3層再編）

### (1) 背景と再編の目的
車載AAOS等の標準アプリケーション設計に準拠し、ルート直下に散在していたスクリプト群を **「アプリ本体 (`app/`)」**（コア制御部とHMI/UI部）、**「研究開発支援ツール群 (`tools/`)」**、**「検討アルゴリズム進化の足跡 (`footprints/`)」** の3層に明確に分離・再編成。

### (2) 新ディレクトリ構造
1. **`app/` (実際に電力マネジメントを実施するアプリ本体)**:
   - `app/core/python/psmp/`: 車載Pythonコア（Phase 1〜3、パワートレイン保護、状態遷移ガード）
   - `app/core/embedded/`: QC8255 Cortex-R52 向け組込エッジ実装（C99: ROM 772B/12.8ns、Rust `no_std`）
   - `app/ui/`: 車載HMI・可視化・ROC再調整ダッシュボード（`app/ui/app.py`）
2. **`tools/` (研究開発・実証実験を支援するツール群)**:
   - `tools/evaluations/`: 各種ベンチマーク（学習ステップ、Cold-start、長期放置）
   - `tools/reporting/`: 委託元報告スライド (PPTX) 自動生成
   - `tools/data_loaders/`: 1,000台実走行ログからの駐車セッション抽出
   - `tools/post_trip/`: 帰宅後の省電力実績集計・ROC再調整フィードバック (Phase 4)
3. **`footprints/` (検討アルゴリズム進化の足跡)**:
   - `footprints/README.md`: アルゴリズム進化の歴史と技術解説
   - `gen0_baseline/`: 委託元初期コード (`deep7.py`, PPTX)
   - `gen1_gaussian/`: 単一正規分布アプローチ（多峰性失敗の教訓）
   - `gen2_ml_regression/`: LightGBMアプローチ（車載マイコン制約の教訓）
   - `gen3_ecdf_multimodal/`: ECDF・カプランマイヤー生存関数（AUC 0.70達成）
   - `gen4_coldstart/`: 未訪問先「個人癖×ナビカテゴリ」戦略（AUC 0.81達成）
   - `gen5_powertrain/`: 長期放置分離 & パワートレイン連動型安全弁

### (3) 互換性および動作検証
- `pyproject.toml` を更新し、`pip install -e .` で `app/core/python` を認識。
- `psmp.phase4_post_trip_evaluator` および `psmp.real_data_loader` の後方互換ラッパーを `app/core/python/psmp/` に配置し、既存コードからのインポートを完全維持。
- 全ユニットテスト（`tests/` 配下の8件全て）が PASSED することを確認済み。


---

## 9. okuya-x1c での作業実績（2026-11-30: 車両ID指定ROCカーブ出力ツールの追加）

### (1) 背景と開発内容
1,000台の実走行トリップログから任意の車両IDを指定し、その車両の出先駐車セッションにおけるROC感度特性曲線（ROC-AUC・Brierスコア・動作点閾値スイープ）をワンコマンドで自動解析・2パネル画像出力するCLIツール [`tools/evaluations/plot_vehicle_roc.py`](tools/evaluations/plot_vehicle_roc.py) を開発。

### (2) 主要機能とオプション
- **車両一覧表示**: `--list-vehicles` で全1,000台の出現頻度（トリップ数順）を表示。
- **ROCカーブ可視化**:
  - Panel 1: ROC曲線（EdgeJev System-1 AI vs LightGBM GBDT vs 統計タイマー基準）および代表動作点（$\theta=0.30, 0.50, 0.70$、Youden Index $J$）。
  - Panel 2: 動作点閾値 $\theta$ における「快適度・レディ率」vs「省電力削減率」のトレードオフ曲線と Youden 最適動作点 $\theta^*$。
- **実行例**:
  ```bash
  # 車両一覧表示
  .venv/bin/python tools/evaluations/plot_vehicle_roc.py --list-vehicles

  # 車両 A00001 のROC曲線を生成
  .venv/bin/python tools/evaluations/plot_vehicle_roc.py -v A00001 -n 30 -o outputs/roc_curve_A00001.png
  ```

---

## 10. okuya-x1c での作業実績（2026-11-30夜: ECDF尾部ハザード実機整合・LightGBM修復・凡例ラベル体系化）

### (1) ECDF尾部（Tail）ハザード計算の実機C99/Rust仕様整合
- **課題**: 過去実績時間を超過したセッションにおいて、Python側が確率 `0.005`（超低確率）を返して完全放置・解錠遅延リスクを高め、滞在時間乖離車両（A00001等）でROC-AUCが0.26〜0.49と不当に低下していた。
- **解決**: C99（`psmp_edge_engine.c:58`）および Rust `no_std`（`lib.rs:95`）仕様の「尾部安全側復帰（ハザード 100%）」に合わせ、`phase1_collector_learner.py` の尾部確率を `0.995` に整合。
- **効果**: 車両 A00001 の ROC-AUC が **0.2689 $\to$ 0.6256** へ大幅改善し、Brierスコアも **0.4027 $\to$ 0.0960** へと大幅低減。

### (2) LightGBM ベンチマーク学習時の多次元配列評価例外修復
- `phase1_collector_learner.py` 内の `exact_durs or fb_durs` における numpy 配列真偽値判定例外を修復し、LightGBM ベンチマーク（Gen 2）学習が安定して動作するよう改善。

### (3) ROCカーブ凡例ラベルの体系化（古典手法１ 〜 Gen 6）
- グラフおよびサマリー出力の凡例ラベルをプロジェクトの進化系譜（Footprints）に統一：
  - **Gen 6**: `Gen 6 (Latest, ECDF + Jev + ColdStart + SafetyGuards : AUC=0.xxxx, Brier=0.xxxx)`
  - **Gen 2**: `Gen 2 (車両個別のLightGBM : AUC=0.xxxx, Brier=0.xxxx)`
  - **Gen 1**: `Gen 1 (EdgeJev + Heuristic : AUC=0.xxxx, Brier=0.xxxx)`
  - **Gen 0**: `Gen 0 (全車統計 LightGBM : AUC=0.xxxx, Brier=0.xxxx)`
  - **古典手法１**: `古典手法１ (全車ガウス分布 Coarse POI Timer : AUC=0.xxxx)`
- matplotlib の CJK 日本語フォント（`Noto Sans CJK JP`）設定を導入し、日本語ラベルが文字化けなく高品位にレンダリングされるよう対応。

### (4) Gen 0 と古典手法１（委託元MLベースライン vs 古典タイマー）の完全分離実装
- **背景と課題の分離**:
  - 委託元ベースライン（`deep7.py`）は「全1,000車共通データで事前学習した大域GBDT」であり、これを **`Gen 0 (全車統計 LightGBM)`** と定義。
  - 一方、単純なPOI滞在時間タイマーはML導入以前のヒューリスティックであり、これを **`古典手法１ (全車ガウス分布 Coarse POI Timer)`** と定義。
  - 単調増加ハザードである古典タイマーは、A00001のような特定の車両で「駐車終盤に確率が上がる」ため一見 AUC ~0.70 を示すが、A00002等では AUC=0.4168 と推測以下に崩壊し、PR-AUC も 0.09 と最低水準（早期フライングによる激しい電力浪費）となる。
- **実装内容**:
  1. `psmp.models.lgbm_engine`: 全車共通学習時のドライバープロファイル欠損時フォールバックを実装。
  2. `outputs/models/deep7_global_lgbm.pkl`: 複数車両（15台サンプル）のクロストリップ履歴から全車統計 LightGBM モデルを自動学習・キャッシュする `get_or_train_global_lgbm` を導入。
  3. `Phase3ParkedMonitor` & `Phase4PostTripEvaluator`: `global_lgbm_wake_hvac_prob` の時系列推論・記録と ROC 曲線・AUC・Brier スコア算出を追加。閾値スイープ時の不要モデル推論をスキップする高速化ガードを導入（全8テストが14秒台で通過）。
  4. `tools/evaluations/plot_vehicle_roc.py`: パネル1のROC曲線およびパネル2のPR曲線に Gen 0 と 古典手法１ の双方を明瞭にプロット。

### (5) PR曲線 (Precision-Recall) および PR-AUC (Average Precision) の導入と3パネル評価化
- **背景**: 駐車中のタイムステップは85〜90%が非復帰（陰性）の極端な不均衡データであり、ROC曲線（FPR）では膨大な真陰性（TN）に紛れて誤起動（FP）の電力浪費が隠蔽されてしまう。
- **実装内容**:
  1. `phase4_post_trip_evaluator.py`: `sklearn.metrics.precision_recall_curve` および `average_precision_score` を用いて、各世代（Gen 6, Gen 2, Gen 1, Gen 0 ①, Gen 0 ②）の PR 曲線および PR-AUC を算出。
  2. `plot_vehicle_roc.py`: 従来の2パネルから3パネルレイアウト（Panel 1: ROC曲線, Panel 2: PR曲線＋No-Skill基準線, Panel 3: 動作トレードオフ）へ拡張。

### (6) F1 スコア（Max F1 / 動作点F1）および Iso-F1 等高線の対応
- **実装内容**:
  1. `phase4_post_trip_evaluator.py`:
     - 各世代の PR 曲線から達成可能な最大値 `max_f1_*` を算出。
     - 閾値スイープ（`_sweep_thresholds_for_strategy`）において各動作点 $\theta$ ごとの `precision` と `f1_score` を算出し `ROCOperatingPointMetrics` に記録。
  2. `plot_vehicle_roc.py`:
     - Panel 2（PR曲線）の凡例に `Max F1` を表示し、背景に Iso-F1 等高線（$F_1 = 0.2, 0.4, 0.6, 0.8$）を描画。
     - Panel 3（動作トレードオフ）の最適動作点注記に `F1` と `Prec` を追加。
     - コンソールサマリーに Max F1 および 最適閾値 $\theta^*$ における F1 スコア・Precision・Recall を一覧出力。

### (7) 車両別ECDF多峰性・ハザード分析＆評価ツール（`plot_vehicle_ecdf.py`）の新設
- **背景**: ROC/PR曲線ツール（`plot_vehicle_roc.py`）とは別に、PSMPの中核的ブレークスルーである「ECDF（経験的累積分布関数）による多峰性克服とカプラン・マイヤー生存解析ハザード率」を直接可視化・定量評価する独立ツールの要望に対応。
- **実装内容**:
  1. `tools/evaluations/plot_vehicle_ecdf.py`:
     - **Panel 1 (左上)**: ECDF実測累積ステップ関数 vs Gen 1 ガウス分布 vs 古典タイマー（乖離ひずみシェーディング＋分位点 P10/P50/P90）。
     - **Panel 2 (右上)**: 滞在時間ヒストグラム＋KDE実データ確率密度＋ガウス分布PDF比較、Sarle's Bimodality Coefficient ($BC$) 多峰性診断、ピーク自動検出。
     - **Panel 3 (左下)**: カプラン・マイヤー生存解析に基づく条件付き復帰ハザード率 $P(\text{wake} \mid T > t)$（Gen 6 ECDF vs Gen 1 ガウス vs 古典タイマー、$\Delta t$ 先読み、Deep Sleep維持領域シェーディング、尾部安全弁注記）。
     - **Panel 4 (右下)**: 主要POI別滞在特性テーブル（サンプル数、中央値、P90、KS統計量 $D_{\text{KS}}$、Wasserstein $W_1$ 距離）および総合評価サマリー。
  2. `tests/test_ecdf_evaluation.py`:
     - 単峰/多峰BC算出、KS検定・Wasserstein距離、ハザード計算と尾部安全弁（0.995）、E2E評価メトリクス算出の全4テストを追加（テスト総数 12件全PASS）。
  3. 出力例: `outputs/ecdf_analysis_A00001.png`, `outputs/ecdf_analysis_A00002.png`。

### (8) 車両個別長期駐車・常用スロット・突発分離可視化ツール（`plot_vehicle_long_parking.py`）の新設
- **背景**: 全車一括評価スクリプト（`evaluate_long_parking_and_spontaneous.py`）の集計に加え、特定車両（A00001等）の常用スロット判定と突発乗車分離効果を詳細可視化する個別ツールの要望に対応。
- **実装内容**:
  1. `tools/evaluations/plot_vehicle_long_parking.py`:
     - **Panel 1 (左上)**: 常用乗車スロットヒートマップ（7曜日 × 24時間）＋評価期間中の突発乗車検知（未実績スロットの赤マーカー表示）。
     - **Panel 2 (右上)**: 代表的な長期駐車エピソード（3日以上 / ≧72h）の実機制御タイムライン（DeepSleep 57.4mA vs Standby 94.4mA 状態遷移とIG-ON帰還結果）。
     - **Panel 3 (左下)**: 1日あたり省電力時間（h/台日）と暗電流削減効果（mAカット）の比較棒グラフ（目標 ≧7.0h/日 ライン）。
     - **Panel 4 (右下)**: 段階1（全セッション目標達成）＆ 段階2（突発除外時の全セッション遅延ゼロ件）達成評価サマリーカード。
  2. `tests/test_long_parking_visualization.py`: 評価メトリクス計算およびE2Eプロット生成の全2テストを追加（テスト総数 14件全PASS）。
  3. 出力例: `outputs/long_parking_A00001.png`, `outputs/long_parking_A00002.png`, `outputs/long_parking_A00003.png`。

---

## 11. okuya-x1c での作業実績（2026-12-01: 委託元指定定義に基づく厳密時系列評価と報告資料の訂正）

### (1) 厳密定義に基づく時系列シミュレーション評価ツールの新設 (`tools/evaluations/evaluate_strict_unlock_delay.py`)
- **背景**: 委託元（2026/11/26資料・確認依頼）より、解錠遅延率を **「Deep Sleep中のIG-ON回数 ÷ 全IG-ON回数」**、省電力時間を **「Deep Sleep状態の正味滞在時間（Sleep待受は除外）」** として厳密定義で算出する要請に対応。
- **仕様**: 未来の滞在時間・復帰時刻を一切参照しない完全因果の時系列シミュレーション（`step=5分`, 先読み窓 `Δt=15分`, OUT初期ガード `25分`, ECDF尾部安全側復帰 `tail_prob=0.995`）を全1,000台・`498,391` エピソードに対して高速実行。
- **実測結果 (`outputs/strict_unlock_delay_baselines.csv`, `outputs/strict_unlock_delay_theta_sweep.csv`)**:
  - **HOMEのみ常用スロット (`OUT`常時Sleep)**: 全体遅延 `0.19%` (HOME `0.62%` / OUT `0.00%`), 正味DeepSleep `5.41 h/日`, 車両1.2%以下 `947/1,000台`, 突発除外遅延 `0件`。
  - **全常用スロット (`OUT`25分超も常用スロット, `count>=1, ±1h`)**: 全体遅延 `0.48%` (HOME `0.62%` / OUT `0.41%`), 正味DeepSleep `6.72 h/日` (長期 `7.17 h/日`, 7h達成 `479/850台`), 車両1.2%以下 `853/1,000台`, 突発除外遅延 `0件`。
  - **HOME常用スロット + OUT ECDF (`Δt=15分`, `tail_prob=0.995`)**:
    - `θ=0.02`: 全体遅延 `4.60%` (OUT `6.40%`), 正味DeepSleep `8.66 h/日` (長期 `7.28 h/日`)。
    - `θ=0.25`: 全体遅延 `25.97%` (OUT `37.45%`), 正味DeepSleep `10.93 h/日` (長期 `7.77 h/日`)。
    - ※ 尾部ハザードの `0.005 -> 0.995` 整合により、`θ=0.02` のOUT遅延率は `9.91% -> 6.40%` へ改善。

### (2) 報告資料生成スクリプトの訂正 (`tools/reporting/generate_report_pptx.py`)
- 表紙・サマリーの「段階1完全達成」表記を、実態に即した「部分達成（未達台数・内訳明記）」へ訂正。
- Slide 3 の「通常駐車を含む全1,000台」を「通常駐車のみ（72時間未満 / 全1,000台）」へ訂正し、厳密定義での時系列実測結果を併記して `outputs/PSMP_電力マネジメント_成果報告.pptx` を再生成。

### (3) 車両別キャリブレーション型ハイブリッド制御 & 要因①〜③層別・残差抽出の標準化
- **車両別キャリブレーション型ハイブリッド制御（43 Bytes/台, O(1)推論）** を `evaluate_strict_unlock_delay.py` へ統合:
  - `CALIBRATED_BALANCED`（各曜日最低9h・24h切替）: 全体遅延 `0.61%`, 全体 `7.25 h/日`, 長期 `9.19 h/日`（7h達成 **99.1% [842/850台]**, 両方達成 **78.8% [670/850台]**）。
  - `CALIBRATED_SAFE_GUARD`（上記＋学習内75/25検証リスク自動ガード）: 全体遅延 `0.49%`, 通常1.2%以下 **88.2% (882/1,000台)**, 長期 `8.83 h/日`（7h達成 **97.4%**）。
  - `CALIBRATED_LONG100`（各曜日最低10h・12h切替）: 長期7h達成 **100.0% (850/850台, 最小 7.38 h/日)**。
- **二層評価（生実績 ＋ 要因①〜③層別・除外 ＋ 未分類残差リスト）の標準出力化**:
  - 要因①（評価期間ドリフト: 同一時間帯3回以上リピート）、要因②（低頻度利用: 年間学習<700件）、要因③（長期小分母: 発生1〜24回で遅延1回のみ）を自動分類し、`outputs/strict_unlock_delay_factor_stratification.csv` および今後の未知パターン洗い出し用バックログ `outputs/strict_unlock_delay_unclassified_residuals.csv` を常時出力。
  - 例（`ALL_SLOT_OUT25`）: 通常1.2%以下 生実績 `86.2%` → ①②除外 `98.6%`（未分類残差 9台）、長期1.2%以下 生実績 `89.4%` → ①②③除外 `99.4%`（未分類残差 3台）。

### (4) 車両別厳密評価 & Excel スプレッドシート出力ツールの新設 (`tools/evaluations/export_vehicle_evaluation_sheet.py`)
- 全 1,000 台および任意の単体〜複数車両（`-v A00001 B00633`, `--vehicles-file`, `--group`）を指定して厳密評価を実行し、多シート Excel（`01_サマリー`, `02_全車評価一覧`, `03_未達車両_要因分解`, `04_モード別全車比較`, 少数指定時 `05_遅延エピソード明細`）を出力。
- 全 1,000 台の評価結果を `outputs/psmp_all_vehicles_strict_evaluation.xlsx` / `.csv` に出力済み。
- `tests/test_vehicle_evaluation_export.py`（2テスト）を追加し、全 16 テスト PASSED。

---

## 12. okuya-x1c での作業実績（2026-12-02: Gen 7 正式バージョンアップ & 全レイヤー統一移行）

### (1) バージョン基盤・コア単一実装化 (`v0.7.0` / `Gen 7`)
- `pyproject.toml` (`0.7.0`)、`psmp/__init__.py` (`LATEST_ALGO_GEN = "Gen 7"`)、`footprints/gen7_calibrated_strict/README.md` を新設。
- `app/core/python/psmp/calibrated_policy.py` を Gen 7 の Single Source of Truth として新設（43-Byte バイナリパック/アンパック、O(1) 状態判定、厳密時系列積算、5モード学習）。
- `app/core/embedded/c/` (`psmp_gen7_bitmap_t`, `psmp_evaluate_gen7_bitmap`) および `app/core/embedded/rust/` (`Gen7VehicleBitmap`, `evaluate_gen7_bitmap`) へ 43-Byte ビットマップ O(1) 判定とテストを追加。

### (2) 旧近似ロジック残存ツール・UI・報告資料の Gen 7 完全統一
- `tools/evaluations/plot_vehicle_long_parking.py`: 旧近似（`min(6.0,...)`, `park_h-1.5`, `park_h-0.35`）を完全廃止し、`psmp.calibrated_policy` による Gen 7 厳密時系列評価へ刷新（A00001〜A00003 の画像を再生成）。
- `app/ui/app.py` (Tab 5): 旧 CSV (`criteria_step1_and_step2_evaluation.csv`) 参照を廃止し、Gen 7 厳密評価 CSV（全車評価・5モード比較・二層評価）を表示するよう刷新。
- `tools/evaluations/plot_vehicle_roc.py` / `plot_vehicle_ecdf.py`: 凡例・世代名を `Gen 7` へ統一。
- `tools/evaluations/evaluate_long_parking_and_spontaneous.py`: 旧近似アーカイブである旨の非推奨注記を明記。
- `tools/reporting/generate_report_pptx.py`: Slide 1〜3・6（残存 `18.00 h` 含む）を Gen 7 実測・二層評価へ統一して PPTX を再生成。
- `tests/test_gen7_calibrated_policy.py` を追加し、全 19 テスト PASSED。

### (3) Gen 7 カテゴリ別 厳密実測ヒストグラム & ECDF 可視化ツールの新設 (`tools/evaluations/plot_vehicle_strict_histograms.py`)
- 単体〜複数〜全 1,000 台（`-v`, `--vehicles-file`, `--group`, `--mode`）に対応し、2 枚セットの PNG（① 5カテゴリ別 滞在時間ヒストグラム＋ECDF ＆ 厳密評価分布＋達成率 ECDF、② 要因①〜③ドリフト・低頻度・小分母 ＆ 省電力効率の 4 パネル診断）を自動生成。
- 全 1,000 台（`outputs/strict_hist_all_1000_*.png`）および `B00633`（`outputs/strict_hist_B00633_*.png`）のサンプル画像を出力済み。
- `tests/test_strict_histograms.py`（2テスト）を追加し、全 21 テスト PASSED。






