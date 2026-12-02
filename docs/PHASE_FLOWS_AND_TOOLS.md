# PSMP 評価ツール体系 ＆ 各フェーズ処理フローチャート

本ドキュメントでは、PSMP（Power-Saving Management for Parked Vehicles）の4フェーズ構成（Phase 1〜4）に基づき、以下を体系化・可視化します。

1. **評価ツール体系マップ**：既存ツール群がどのフェーズ・どの評価系譜を担うかの対応整理
2. **各フェーズの処理フローチャート**：実コード（`app/core/python/psmp/`・`tools/post_trip/`・`app/core/embedded/`）に準拠した処理フロー

---

## 第1部：評価ツール体系マップ

PSMP の評価ツールは、**「4フェーズ（Phase 1〜4）」** と **「2つの評価系譜」** の2軸で整理できます。

- **系譜 A（4機器・ROC / 快適性・電費系）**: 空調（HVAC）・IVI・バッテリー温調・Sentry の4機器シミュレーションを通じ、ROC-AUC・Brier Score・入車時快適度・消費電力量（Wh）・無充電帰宅率を評価する系統。
- **系譜 B（Gen 7 厳密・解錠遅延 / 暗電流系）**: 未来情報リークなしの完全因果時系列で、委託元厳密定義の「解錠遅延率（Deep Sleep 中 IG-ON ÷ 全 IG-ON）」と「正味 Deep Sleep 時間 [h/日]」を 1,000 台全車で評価する系統。

### 1.1 フェーズ別カバレッジ・マトリクス

| ツール / モジュール | 主対象フェーズ | 副対象 | 評価系譜 | ステータス |
| :--- | :---: | :---: | :---: | :---: |
| `tools/data_loaders/real_data_loader.py` | **共通基盤** | Phase 1 入力 | A / B 共通 | 現役 |
| `tools/evaluations/plot_vehicle_ecdf.py` | **Phase 1** | Phase 3（ハザード曲線） | A（ECDF 適合度） | 現役 |
| `tools/evaluations/evaluate_learning_steps.py` | **Phase 1** | Phase 2〜4（学習曲線） | A（ROC / Brier / Wh） | 現役 |
| `tools/evaluations/evaluate_coldstart_strategies.py` | **Phase 1** | Phase 2〜4（未訪問 POI） | A（ROC / Brier / Wh） | 現役 |
| `tools/evaluations/verify_integrated_coldstart.py` | **Phase 1** | Phase 3・4（ナビ連携） | A（再現検証） | 現役 |
| `tools/evaluations/evaluate_phase2_ig_off_planner.py` | **Phase 2** | パワートレイン 4 種安全弁 | A（IG-OFF 初期計画） | **現役（新規）** |
| `tools/evaluations/evaluate_strict_unlock_delay.py` | **Phase 3** | Phase 1（スロット / ECDF） | **B（Gen 7 厳密）** | 現役（中核） |
| `tools/evaluations/export_vehicle_evaluation_sheet.py` | **Phase 3** | Phase 4（Excel 集計） | **B（Gen 7 厳密）** | 現役（中核） |
| `tools/evaluations/plot_vehicle_long_parking.py` | **Phase 3** | Phase 1（常用スロット） | **B（Gen 7 厳密）** | 現役 |
| `tools/evaluations/plot_vehicle_strict_histograms.py` | **Phase 3** | Phase 1（要因①〜③診断） | **B（Gen 7 厳密）** | 現役 |
| `tools/evaluations/evaluate_long_parking_and_spontaneous.py` | **Phase 3** | Phase 1 | B（旧近似） | **非推奨（Gen 5-6）** |
| `tools/post_trip/phase4_post_trip_evaluator.py` | **Phase 4** | Phase 1（θ フィードバック） | A（ROC / PR / θ 最適化） | 現役（中核） |
| `tools/evaluations/evaluate_phase4_closed_loop.py` | **Phase 4** | Phase 1 / 3（多期間閉ループ） | **A + B（オンライン適応）** | **現役（新規）** |
| `tools/evaluations/plot_vehicle_roc.py` | **Phase 4** | Phase 1〜3（実車通し） | A（歴代 Gen 比較） | 現役 |
| `tools/evaluations/run_evaluation.py` | **全フェーズ E2E** | Phase 1 → 2 → 3 → 4 | A（3ペルソナ合成） | 現役 |
| `app/ui/app.py`（Streamlit UI） | **横断（Tab 1〜5）** | P1 / P3（Edge）/ P4 | A + B 統合 | 現役 |
| `tools/reporting/generate_report_pptx.py` | **報告出力** | 全フェーズ成果まとめ | B 中心 | 現役 |
| `app/core/embedded/c/tests/test_psmp_c.c` / `rust/.../src/lib.rs` | **Phase 3（Edge）** | 43B 互換・レイテンシ | B（組込実機検証） | 現役 |

### 1.2 フェーズ別の詳細と全 4 フェーズ完全網羅

- **Phase 1（学習・分布推定・Cold-Start）**: `plot_vehicle_ecdf.py`, `evaluate_learning_steps.py`, `evaluate_coldstart_strategies.py`, `verify_integrated_coldstart.py` により、多峰性適合度・データ蓄積曲線・未訪問 POI 補完を多角的に評価可能。
- **Phase 2（IG-OFF 初期計画）**: `evaluate_phase2_ig_off_planner.py` により、実データ上の BEV/PHEV/HEV/ICE 4 パワートレイン別の帰還電費バジェット精度・安全弁作動率・初期 SoC ストレス感度を単体ベンチマーク可能。
- **Phase 3（駐車中監視・Sleep / Deep Sleep 制御）**: `evaluate_strict_unlock_delay.py` を筆頭に、Excel 出力・長期駐車タイムライン・5カテゴリ診断ヒストグラム・C99/Rust 組込検証まで完備。
- **Phase 4（帰宅後評価・ROC 再調整・閉ループ適応）**: `phase4_post_trip_evaluator.py`, `plot_vehicle_roc.py`, Streamlit UI（Tab 1〜2）に加え、`evaluate_phase4_closed_loop.py` で月次ローリング閉ループ（系譜 B の 43B OTA 更新 + 系譜 A の $\theta^*$ フィードバック）の継続改善を検証可能。
- **関連手引きドキュメント**:
  - 委託元・評価ツール利用者向け: `docs/TOOLS_USER_GUIDE.md`
  - 製品搭載・車載 ECU / OTA 開発者向け: `docs/PRODUCT_INTEGRATION_GUIDE.md`
  - プロジェクト共通用語辞書: `docs/GLOSSARY.md`

---

## 第2部：各フェーズの処理フローチャート

### 0. 全体ライフサイクル（Phase 1 〜 Phase 4 閉ループ）

```mermaid
flowchart LR
    DATA["走行・駐車ログ\n(IG-OFF / IG-ON / GPS / 環境)"] --> P1

    subgraph P1 ["Phase 1: 収集・学習"]
        P1A["履歴蓄積・POIクラスタリング\nECDF分布 & 43Bビットマップ学習"]
    end

    subgraph P2 ["Phase 2: IG-OFF 初期計画"]
        P2A["帰還電費バジェット計算\n初期ポリシー & 4機器初期状態決定"]
    end

    subgraph P3 ["Phase 3: 駐車中監視・制御"]
        P3A["経過時間・SoC・環境監視\nP(wake) / 43B O(1) 判定\n安全弁 & Re-sleep制御"]
    end

    subgraph P4 ["Phase 4: 帰宅後評価・再調整"]
        P4A["省電力・快適性・遅延率集計\nROC/PR解析 & 推奨 θ* 算出"]
    end

    P1 -->|"滞在分布 / 43Bマップ\nドライバ嗜好プロファイル"| P2
    P2 -->|"初期計画 & 4機器初期状態\n初回起床チェック時刻"| P3
    P3 -->|"駐車セッション結果\n時系列ログ / IG-ON実績"| P4
    P4 -->|"再調整パラメータ\n(θ*, α, β, 充電許容)"| P1
```

---

### 1. Phase 1：収集・滞在分布学習 ＆ Gen 7 43B ビットマップ学習

実コード: `app/core/python/psmp/phase1_collector_learner.py` / `app/core/python/psmp/calibrated_policy.py`

#### 1-A. ECDF 滞在分布の学習・予測フロー（階層フォールバック＆Cold-Start）

```mermaid
flowchart TD
    START(["駐車イベント入力\n(DriverID, GPS座標, 日時, 休日, 同乗者)"]) --> FIT_OR_PRED{"処理フェーズ"}

    FIT_OR_PRED -->|"学習: fit()"| F1["各セッションをキー集計\n1. 詳細キー (Driver, POI, 休日, 時間帯, 同乗者)\n2. POIキー (Driver, POI)\n3. カテゴリ別 (自宅/出先 × QUICK/MEDIUM/LONG)\n4. 自宅全体 / 出先全体 / 全履歴"]
    F1 --> F2["ソート済み配列 (raw_durations) 生成\n中央値 p50 / ロバスト分散 IQR / p10 / p90 算出"]
    F2 --> F3(["学習済み ECDF テーブル更新完了"])

    FIT_OR_PRED -->|"予測: predict_stay_distribution()"| P1["最寄り POI クラスタ解決\nresolve_nearest_poi(lat, lon)"]
    P1 --> P2["時間帯バケット変換\n(morning / daytime / evening / night)"]
    P2 --> P3{"詳細キー統計 exact_dist かつ\nPOI全体統計 fb_dist が存在?"}

    P3 -->|"Yes"| P4["ベイズ縮小推定 (Empirical Bayes)\nmean/std を信頼度重み w でブレンド\n(exact >= 5件なら詳細ECDF優先)"]
    P3 -->|"No"| P5{"fb_dist が存在 かつ\nサンプル数 >= 3?"}

    P5 -->|"Yes"| P6["POI 全体 ECDF (fb_dist) を採用"]
    P5 -->|"No (Cold-Start / 未訪問POI)"| P7["ナビ指定またはPOI既定カテゴリ取得\n(QUICK / MEDIUM / LONG / HOME)"]
    P7 --> P8{"ドライバ別カテゴリ ECDF\nサンプル数 >= 2?"}
    P8 -->|"Yes"| P9["ドライバ別カテゴリ ECDF を採用\n(confidence = 0.80)"]
    P8 -->|"No"| P10{"自宅全体 / 出先全体 / 全履歴に\nサンプル数 >= 2?"}
    P10 -->|"Yes"| P11["ドライバ広域 ECDF へフォールバック"]
    P10 -->|"No (完全初期状態)"| P12["POI 基本スペックを返却\n(raw_durations = None, 正規分布フォールバック)"]

    P4 --> OUT(["LearnedStayDistribution 出力"])
    P6 --> OUT
    P9 --> OUT
    P11 --> OUT
    P12 --> OUT
```

#### 1-B. Gen 7 43-Byte キャリブレーション済みビットマップ学習フロー

```mermaid
flowchart TD
    G0(["単一車両の学習エピソード (train のみ)"]) --> G1["IG-ON 実績 (曜日 × 時刻) を集計\n±1 時間展開した基本マスク base_mask (168 bit) 構築"]
    G1 --> G2["学習内 75/25 時系列分割検証\n前半75%マスクで後半25%の解錠遅延率 val_miss_rate 算出"]
    G2 --> G3{"制御モード判定"}

    G3 -->|"ALL_SLOT_OUT25 / HOME_ONLY_SLOT"| G4["normal_slots = long_slots = base_mask\n切替時間 = ∞ (risk_mode = FULL または OUT_SUPPRESSED)"]
    G3 -->|"CALIBRATED 系 3 モード"| G5["val_miss_rate と閾値 (thr_out, thr_norm) 比較\nrisk_mode 決定 (FULL / OUT_SUPPRESSED / NORM_SLEEP_ONLY)"]

    G5 --> G6["通常スロット構築\nNORM_SLEEP_ONLY なら全 Sleep\nそれ以外は base_mask"]
    G6 --> G7["長期スコア算出 (168h 巡回平滑化)\n3*long24_cnt + 2*home_cnt + 1*all_cnt"]
    G7 --> G8["曜日均一化ループ (月〜日 各曜日)\nDeep Sleep < min_daily_h (9h or 10h) の曜日は\nスコア下位スロットを Deep Sleep (False) へ強制割当"]
    G8 --> G9["43-Byte パック形式へシリアライズ\nnormal 21B + long 21B + risk_mode 1B"]
    G4 --> G9
    G9 --> G10(["Gen7VehicleBitmap 出力\n(QC8255 Cortex-R52 OTA 配信可能)"])
```

---

### 2. Phase 2：IG-OFF 初期計画・帰還バジェット・4機器初期状態決定

実コード: `app/core/python/psmp/phase2_ig_off_planner.py`

```mermaid
flowchart TD
    S0(["IG-OFF イベント発生\n(駐車イベント, 嗜好プロファイル, POI, 滞在分布)"]) --> S1["帰還電費・余剰バジェット計算\n猛暑(>=30C)/厳冬(<=5C)は電費係数 1.15 倍\nreq_home_soc = 帰還必要SoC + 最低到着マージン\nbudget_soc = max(0, 現在SoC - req_home_soc)"]
    S1 --> S2["Jev ローカルAI (system_one) 1-Pass 推論\n・power_policy_mode (4択)\n・sentry_mode_choice (2択)\n・precon_intensity_level (0〜4スコア)"]
    S2 --> S3{"BEV かつ 初期SoC <= 20% ?"}
    S3 -->|"Yes (12V DC-DC補充電停止リスク)"| S4["policy_mode を\nEMERGENCY_SAVE へ強制上書き"]
    S3 -->|"No"| S5["Jev 判定ポリシーを採用"]
    S4 --> S6
    S5 --> S6

    S6["4機器の初期省電力モード決定\n(パワートレイン制約を反映)"] --> D1
    S6 --> D2
    S6 --> D3
    S6 --> D4

    subgraph DEV ["車載4機器 初期状態分岐"]
        D1{"1. 空調 (HVAC)\nBEV/PHEV かつ 平均滞在<=16分\nかつ 極端気温 かつ budget>=4%?"}
        D1 -->|"Yes"| D1Y["ECO_HOLD (省電力室温維持)"]
        D1 -->|"No"| D1N["OFF"]

        D2{"2. IVI / ナビ / 通信\n滞在<=20分 (ICEは<=10分)\nかつ 非 EMERGENCY_SAVE?"}
        D2 -->|"Yes"| D2Y["STANDBY (RAM保持)"]
        D2 -->|"No"| D2N["DEEP_SLEEP"]

        D3["3. 駆動用バッテリー温調\n走行直後で温まっているため OFF"]

        D4{"4. 監視カメラ (Sentry)\nBEV/PHEV かつ 非保護モード\nかつ Jev=full_ai かつ budget>=6%?"}
        D4 -->|"Yes"| D4Y["FULL_AI_SENTRY"]
        D4 -->|"No"| D4N["LOW_POWER_PIR (低消費PIR)"]
    end

    D1Y & D1N & D2Y & D2N & D3 & D4Y & D4N --> S7["初回起床チェック予定時刻を算出\nmax(2分, p10 - 最大リードタイム - 4分)"]
    S7 --> S8(["IGOffInitialPlan & 初期環境状態出力\n→ Phase 3 へ引き渡し"])
```

---

### 3. Phase 3：駐車中監視・動的省電力制御

Phase 3 には、**4機器・確率推論モード（系譜 A）** と **Gen 7 43B ビットマップ O(1) 厳密制御モード（系譜 B / 車載エッジ実機）** の2つの実行パスがあります。

#### 3-A. 車載4機器・動的確率推論ループ（`phase3_parked_monitor.py`）

```mermaid
flowchart TD
    M0(["Phase 3 開始 (t = 0)\n初期計画・初期環境状態・基本閾値 θ"]) --> LOOP{"t < 実滞在時間\n(IG-ON まで dt 刻みループ)?"}

    LOOP -->|"No (IG-ON 発生)"| END1["発進時レディ度・快適度評価\n帰宅到着SoC予測・無充電帰宅成否判定"]
    END1 --> END2(["ParkingSessionSimulationResult 出力\n→ Phase 4 へ"])

    LOOP -->|"Yes"| M1["条件付き帰還確率 P(wake | t, Δt) 算出\n・ECDF ハザード (n_surv=0 時は安全側 0.995)\n・EdgeJev / LightGBM / 統計ベースライン推論"]
    M1 --> M2["実効閾値 eff_theta の動的補正\n・猛暑/厳冬 or 同乗者あり (SoC余裕あり): θ - 0.08\n・SoCマージン<=2% & 無充電希望: θ + 0.25 (HOME_RANGE_GUARD)"]
    M2 --> M3["pred_wake_hvac = (P_active >= eff_theta)\nクールダウン中か判定 (t < re_sleep_cooldown_until)"]
    M3 --> M4{"緊急安全弁トリガ?\nBEV SoC<=20% / PHEV SoC<=15%\n/ 無充電希望でマージン<=0.3%"}

    M4 -->|"Yes (緊急遮断)"| M5["EMERGENCY_SAVE 移行\nHVAC=OFF / Batt=OFF / Sentry=PIR\nIVI=DEEP_SLEEP (BEV遮断時)"]
    M4 -->|"No"| M6{"パワートレイン種別"}

    M6 -->|"ICE / HEV"| M7["HVAC=OFF / Batt=OFF / Sentry=PIR 固定\n12V系 IVI/スマートキー待受のみ\nハザード確率で WARM_BOOT / READY 制御"]
    M6 -->|"BEV / PHEV (通常SoC)"| M8["4機器の個別動的制御\n1. HVAC: 最大ホールド超過 → Re-sleep Guard (10分クールダウン)\n   未超過 & wake予測 → PRE_CONDITIONING / READY_MAINTAIN\n2. IVI: 確率 >= eff_theta-0.05 で WARM_BOOT → READY\n3. Batt温調: 低温/高温時のみ PRE_HEAT_COOL (最大ホールド制限)\n4. Sentry: SoCマージン < 5% で LOW_POWER_PIR へ降格"]

    M5 --> M9["物理シミュレータ更新 step_physics(dt)\n室温・バッテリー温度・消費電力 Wh・SoC 更新\nTimeStepLog 記録"]
    M7 --> M9
    M8 --> M9
    M9 --> LOOP
```

#### 3-B. Gen 7 43-Byte ビットマップ O(1) 厳密制御（`calibrated_policy.py` / C99 / Rust）

```mermaid
flowchart TD
    E0(["定期ウェイクアップ / 監視ステップ\n(経過時間 t_min, 現在曜日 dow, 時刻 hour, 自宅フラグ is_home)"]) --> E1["初期ガード時間取得\n自宅: home_guard_min (既定 0分)\n出先: out_guard_min (既定 25分)"]
    E1 --> E2{"t_min <= guard_min ?"}
    E2 -->|"Yes (短時間チャタリング防止)"| SLEEP(["Sleep 維持\n(即時解錠可能)"])

    E2 -->|"No"| E3["スロット番号計算\nslot = (dow % 7) * 24 + (hour % 24)"]
    E3 --> E4{"t_min <= long_switch_h * 60 ?\n(既定 24h / LONG100 は 12h)"}

    E4 -->|"Yes (通常駐車フェーズ)"| E5{"risk_mode 判定"}
    E5 -->|"NORM_SLEEP_ONLY"| SLEEP
    E5 -->|"OUT_SUPPRESSED かつ 出先"| SLEEP
    E5 -->|"FULL (または自宅)"| E6{"normal_slots[slot] == 1 ?"}
    E6 -->|"True"| SLEEP
    E6 -->|"False"| DEEP(["Deep Sleep 移行\n(暗電流最小化)"])

    E4 -->|"No (長期駐車フェーズ)"| E7{"long_slots[slot] == 1 ?"}
    E7 -->|"True (常用乗車スロット)"| SLEEP
    E7 -->|"False (非利用時間帯)"| DEEP
```

---

### 4. Phase 4：帰宅後評価・ROC/PR 感度解析・閾値 $\theta^*$ 再調整フィードバック

実コード: `tools/post_trip/phase4_post_trip_evaluator.py` / `app/ui/app.py`

```mermaid
flowchart TD
    R0(["評価対象駐車セッション群入力"]) --> R1["各セッションで Phase 1 → Phase 2 実行\n(滞在分布と初期計画をキャッシュ)"]
    R1 --> R2["5制御方式を同一条件で Phase 3 実行\n・psmp_jev (EdgeJev)\n・psmp_lightgbm (LightGBM)\n・stat_baseline (統計タイマー)\n・always_on (快適性上限)\n・no_precon (省電力上限)"]
    R2 --> R3["全タイムステップの正解ラベルと予測確率を収集\nGT = (残り時間 <= HVACリードタイム + 4分)"]
    R3 --> R4["確率評価指標を算出\n・ROC曲線 / ROC-AUC\n・PR曲線 / PR-AUC / 最大F1\n・Brier Score (確率較正精度)"]
    R4 --> R5["閾値 θ スイープ (0.10 〜 0.90)\n各 θ で TP / FP / TN / FN を集計\nTPR, FPR, Youden J, 快適度, 省電力率(%), 無充電帰宅率 算出"]
    R5 --> R6["ドライバ別 推奨動作点 θ* 導出\ntarget_θ = 0.45 + 0.35 * (α - β)\n効用 = 0.55*(TPR - FPR) - 0.95*(θ - target_θ)^2 を最大化"]
    R6 --> R7["UI 可視化 & レポート出力\n・Streamlit UI (Tab 1〜2)\n・plot_vehicle_roc.py / Excel / PPTX"]
    R7 --> R8["ドライバ嗜好プロファイル更新\nPhase1.update_driver_preference(new_theta, α, β, 充電許容)"]
    R8 --> R9(["次回駐車セッションの Phase 1 / 2 / 3 へ反映"])
```

---

## 第3部：評価ツールの接続点（計測ポイント）オーバーレイ図

各ツールが **どのフェーズのどの処理・データ出力にフックし、何を計測しているか** を処理フロー上に重ねた図です（点線矢印 `-.->` が評価・観測の接続点、赤破線枠が未整備の空白領域を示します）。

### 3.1 全体フロー × 全評価ツール接続マップ

```mermaid
flowchart TB
    CSV["実走行データ CSV\n(syn548_profile_v4_train / eval)"]
    T_LOAD["real_data_loader.py\n(駐車セッション & POI抽出)"]
    CSV --> T_LOAD

    subgraph CORE ["PSMP 4フェーズ 実行パイプライン"]
        direction LR
        P1["Phase 1: 収集・学習\n・ECDF滞在分布\n・Cold-Start補完\n・43Bビットマップ"]
        P2["Phase 2: IG-OFF 初期計画\n・帰還電費バジェット\n・初期ポリシー / 4機器状態"]
        P3A["Phase 3-A: 4機器 動的監視\n・P(wake) / θ制御\n・安全弁 / Re-sleep"]
        P3B["Phase 3-B: Gen 7 43B O(1)\n・25分ガード / 24h切替\n・Sleep / DeepSleep"]
        P4["Phase 4: 帰宅後評価\n・ROC / PR / Brier\n・推奨 θ* フィードバック"]

        P1 --> P2
        P2 --> P3A
        P1 -->|"43B パック"| P3B
        P3A --> P4
        P4 -.->|"θ*, α, β 再調整"| P1
    end

    T_LOAD --> P1

    subgraph TOOLS_P1 ["Phase 1 評価ツール群"]
        direction TB
        TP1_1["plot_vehicle_ecdf.py\n(多峰性BC / KS検定 / Wasserstein / ハザード曲線)"]
        TP1_2["evaluate_learning_steps.py\n(学習日数 7〜365日 学習曲線)"]
        TP1_3["evaluate_coldstart_strategies.py\nverify_integrated_coldstart.py\n(未訪問POI 4戦略 & ナビカテゴリ検証)"]
    end

    subgraph TOOLS_P2 ["Phase 2 評価ツール群"]
        TP2_1["evaluate_phase2_ig_off_planner.py\n(4パワートレイン初期計画 & SoCストレススイープ)"]
    end

    subgraph TOOLS_P3 ["Phase 3 (Gen 7 厳密・系譜B) 評価ツール群"]
        direction TB
        TP3_1["evaluate_strict_unlock_delay.py\n(1,000台 厳密遅延率 & 正味DeepSleep)"]
        TP3_2["export_vehicle_evaluation_sheet.py\n(5モード比較 Excel & 遅延明細)"]
        TP3_3["plot_vehicle_long_parking.py\n(常用スロット / 72h長期タイムライン)"]
        TP3_4["plot_vehicle_strict_histograms.py\n(5カテゴリ別 ECDF & 要因①〜③診断)"]
        TP3_5["C99 test_psmp_c.c / Rust lib.rs\n(43B互換性・12.8ns 推論検証)"]
    end

    subgraph TOOLS_P4 ["Phase 4 & E2E / UI / 報告ツール群"]
        direction TB
        TP4_1["phase4_post_trip_evaluator.py\n(ROC/PR/Brier & 最適 θ* 算出)"]
        TP4_2["plot_vehicle_roc.py\n(実車別 Gen 0〜7 ROC比較)"]
        TP4_3["run_evaluation.py\n(3ペルソナ 4フェーズE2E)"]
        TP4_4["app/ui/app.py (Streamlit Tab 1〜5)\ngenerate_report_pptx.py (報告PPTX)"]
        TP4_CL["evaluate_phase4_closed_loop.py\n(月次43B OTA更新 & θ* 閉ループ適応)"]
    end

    P1 -.->|"ECDF / ハザード"| TP1_1
    P1 -.->|"期間別モデル"| TP1_2
    P1 -.->|"未訪問POI推定"| TP1_3

    P2 -.->|"バジェット / 初期状態"| TP2_1

    P3B -.->|"全ステップ因果判定"| TP3_1
    P3B -.->|"モード別集計"| TP3_2
    P3B -.->|"長期駐車・スロット"| TP3_3
    P3B -.->|"カテゴリ別遅延要因"| TP3_4
    P3B -.->|"43B バイナリ"| TP3_5

    P4 -.->|"ステップ確率・GT"| TP4_1
    P4 -.->|"世代別ROC"| TP4_2
    P4 -.->|"E2Eパレート"| TP4_3
    P4 -.->|"UI / スライド"| TP4_4
    P4 -.->|"次期フィードバック検証"| TP4_CL

    style TP2_1 fill:#ecfdf5,stroke:#10b981
    style TP4_CL fill:#ecfdf5,stroke:#10b981
```

### 3.2 計測ポイント対応一覧（どこで何を測っているか）

| 接続ポイント（処理境界） | 観測しているデータ・状態 | 接続されている評価ツール |
| :--- | :--- | :--- |
| **Phase 1 出力：ECDF 分布** | 滞在時間配列、多峰性、条件付きハザード $P(\text{wake} \mid t, \Delta t)$ | `plot_vehicle_ecdf.py`, Streamlit Tab 3 |
| **Phase 1 出力：学習期間別モデル** | 7〜365日蓄積ごとの AUC / Brier / 快適度 / 省電力率 | `evaluate_learning_steps.py` |
| **Phase 1 出力：未訪問 POI 補完** | 初訪問セッションでのカテゴリ ECDF / フリート事前分布の精度 | `evaluate_coldstart_strategies.py`, `verify_integrated_coldstart.py`, Streamlit Tab 4 |
| **Phase 2 出力：初期計画・バジェット** | 帰還必要 SoC、余剰バジェット、BEV/PHEV/HEV/ICE 初期4機器状態・SoCストレス感度 | `evaluate_phase2_ig_off_planner.py`, `run_evaluation.py`, `tests/test_powertrain.py` |
| **Phase 3-A ループ：時系列ステップ** | 各ステップの $P(\text{wake})$、`eff_theta`、4機器状態、Re-sleep、SoC ガード、消費 Wh | `phase4_post_trip_evaluator.py`, `plot_vehicle_roc.py`, `run_evaluation.py`, Streamlit Tab 1〜2 |
| **Phase 3-B ループ：43B O(1) 判定** | 経過時間・曜日時刻に対する `Sleep` / `Deep Sleep` 遷移、IG-ON 瞬間の遅延有無、正味 Deep Sleep 時間 | `evaluate_strict_unlock_delay.py`, `export_vehicle_evaluation_sheet.py`, `plot_vehicle_long_parking.py`, `plot_vehicle_strict_histograms.py`, C99/Rust テスト, Streamlit Tab 5 |
| **Phase 4 出力：ROC / PR / 推奨 $\theta^*$** | TP/FP/TN/FN、ROC-AUC、PR-AUC、Brier Score、嗜好 $(\alpha, \beta)$ 適合 $\theta^*$ | `phase4_post_trip_evaluator.py`, `plot_vehicle_roc.py`, Streamlit Tab 2, `generate_report_pptx.py` |
| **Phase 4 → Phase 1 フィードバック** | 更新後 43B ビットマップ・$\theta^*$・リスクモードを次期間へ適用した際の改善推移 | `evaluate_phase4_closed_loop.py` |

