# PSMP 用語辞書（プロジェクト共通語彙リファレンス）

本ドキュメントは、PSMP（Power-Saving Management for Parked Vehicles）の設計・評価・製品搭載に関わる **委託元・データ分析者・組込 ECU 開発者** 間で認識のズレを防ぐための共通用語辞書です。

- **関連ドキュメント**:
  - [評価ツール解説 ＆ 利用手引き](TOOLS_USER_GUIDE.md)
  - [製品搭載向け 実装解説 ＆ 利用手引き](PRODUCT_INTEGRATION_GUIDE.md)
  - [評価ツール体系 ＆ 4フェーズ処理フローチャート](PHASE_FLOWS_AND_TOOLS.md)

---

## 1. 4フェーズ ＆ 予測タイミングに関する用語

| 用語（日本語） | 英語 / コード表記 | 定義・PSMP での具体的な意味 |
| :--- | :--- | :--- |
| **4フェーズ構成** | Phase 1 〜 Phase 4 | PSMP のライフサイクル分割。**P1**: 収集・学習 → **P2**: IG-OFF 初期計画 → **P3**: 駐車中監視・制御 → **P4**: 帰宅後評価・再調整の閉ループ。 |
| **事前予測（静的／ワンショット予測）** | A-priori / Initial Stay Prediction | **Phase 2（IG-OFF 直後, $t=0$）** に、駐車開始時点の情報（場所・曜日時刻・外気温・SoC）だけで滞在時間分布を予測し、初期状態と初回起床予定時刻を決めること。 |
| **RTC ウェイクアップ予約** | RTC Wake-up Scheduling (`scheduled_first_wakeup_check_min`) | Phase 2 でマイコンがスリープへ入る際、下位 10% 点（`p10`）からリードタイムを逆算して「次にマイコンを起こす時刻」をハードウェアタイマー（RTC）にセットすること。 |
| **動的予測（条件付きハザード予測）** | Dynamic / Conditional Hazard Prediction | **Phase 3（駐車中, $t>0$）** に、任意の間隔（例：2分 / 5分 / 15分 / 60分）で「すでに $t$ 分経過してまだ戻っていない」という条件を加えて帰還確率 $P(\text{wake} \mid T > t)$ を更新し続けること。 |
| **閉ループ（オンライン適応）** | Closed-Loop / Online Adaptation | Phase 4 の実測結果（遅延履歴や推奨閾値 $\theta^*$）を次期間の Phase 1 学習・43B OTA 更新へ戻し、季節変化や生活リズムの変化へ継続的に追従させる運用サイクル。 |

---

## 2. 評価定義・因果律・委託元クライテリアに関する用語

| 用語（日本語） | 英語 / コード表記 | 定義・PSMP での具体的な意味 |
| :--- | :--- | :--- |
| **未来情報（未来情報リーク）** | Future Information / Data Leakage | 駐車中の時刻 $t$ に実車マイコンが知り得ない「未来の答え」（例：実滞在時間 `parking_h`、次回 IG-ON 時刻 `next_on`、評価期間の履歴）。これを判定に使うと実機再現性のない過大評価（因果律違反）になる。 |
| **完全因果時系列評価** | Strict Causal Evaluation | **未来情報を一切禁止**し、過去の学習データと「現在までの経過時間 $t$・現在時刻・場所」のみで逐次判定する Gen 7 の公式評価方式。 |
| **解錠遅延率（厳密定義）** | Unlock Delay Rate | $\text{Deep Sleep 中の IG-ON 回数} \div \text{全 IG-ON 回数}$。委託元目標は **≦ 1.2%**（ワンアクション即時解錠率 ≧ 98.8%）。 |
| **正味省電力時間** | Net Deep Sleep Hours [h/台日] | **Deep Sleep 状態の正味滞在時間のみ**を合算し、1 台 1 日あたりに換算した値。Sleep（待受）時間は一切含まない。長期駐車目標は **≧ 7.0 h/日**。 |
| **段階 1 / 段階 2** | Step 1 / Step 2 Criteria | 委託元の 2 段階達成目標。**段階 1**: 全セッション（突発込み）で長期省電力 ≧7.0h/日 かつ 解錠遅延 ≦1.2% を達成。**段階 2**: 突発利用を除外した際の解錠遅延を 0 件にすること。 |
| **突発利用** | Spontaneous Trip | 過去 1 年の学習期間に一度も乗車実績がない曜日×時間帯（±1 時間枠外）で発生した予測不能な乗車。 |
| **二層評価** | Two-Tier Reporting | 全車生実績（除外なし）を第一層として正直に開示しつつ、未達要因①〜③を層別・除外した技術性能を第二層として併記する報告方式。 |
| **未達要因①（ドリフト）** | Factor 1: Schedule Drift | 学習期間と評価期間で生活リズム（出勤時刻や行動時間帯）が変化し、過去実績のない時間帯へ発進がシフトする現象（例：朝 8 時 → 朝 6 時）。月次閉ループ OTA 更新で緩和可能。 |
| **未達要因②（低頻度）** | Factor 2: Low Trip Frequency | 学習期間のトリップ総数が少ない（例：< 700 件/年）ため、常用スロットの網羅率が統計的に不足する現象。 |
| **未達要因③（長期小分母）** | Factor 3: Small Denominator | 半年間の長期駐車（≧72h）回数が 1〜数回しかない車両で、わずか 1 回の突発遅延でも遅延率が 25%〜100% へ跳ね上がる統計的現象。 |
| **未分類残差** | Unclassified Residuals | 要因①〜③のいずれにも該当しない未達車両。純粋なアルゴリズム改善の優先ターゲット。 |
| **micro 平均 / macro 平均** | Micro / Macro Delay Rate | **micro**: 全車両の全エピソードを合算して算出（`総遅延件数 ÷ 総IG-ON件数`）。**macro**: 車両ごとの遅延率を算出してから 1,000 台で単純平均した値。 |
| **系譜 A / 系譜 B** | Evaluation Lineage A / B | **系譜 A**: 車載 4 機器（HVAC/IVI/温調/Sentry）の快適度・消費 Wh・ROC/Brier を評価する系統。**系譜 B**: Gen 7 厳密定義の解錠遅延率・正味 Deep Sleep・43B ビットマップを 1,000 台で評価する系統。 |

---

## 3. アルゴリズム・統計・機械学習に関する用語

| 用語（日本語） | 英語 / コード表記 | 定義・PSMP での具体的な意味 |
| :--- | :--- | :--- |
| **ECDF（経験的累積分布関数）** | Empirical Cumulative Distribution Function | 過去の滞在時間実績をそのまま昇順ソートして作るノンパラメトリック分布。正規分布のような単峰仮定を置かず、実データの多峰性を忠実に表現できる。 |
| **多峰性** | Multimodality | 滞在時間分布にピークが複数ある性質（例：同じスーパーでも「ちょっと買い物 15 分」と「週末まとめ買い 60 分」の 2 山がある）。Sarle の二峰性係数 `BC > 0.555` で定量判定する。 |
| **条件付き復帰ハザード率** | Conditional Wake Hazard $P(\text{wake} \mid T > t)$ | 「現在まで $t$ 分間戻っていない（生存している）」という条件下で、今後リードタイム $\Delta t$ 以内にドライバが帰還する確率。 |
| **尾部ハザード（安全側復帰）** | Tail Hazard Fallback | 経過時間 $t$ が過去実績の最大滞在時間を超えて生存件数が 0 になった際、放置による解錠遅延を防ぐため確率を最大値（Python: `0.995` / C99・Rust Q15: `32767`）として安全側へ復帰する仕様。 |
| **ベイズ縮小推定** | Empirical Bayes Shrinkage | 詳細条件（POI×休日×時間帯×同乗者）のサンプル数が少ない場合、信頼度重み $w$ で POI 全体統計とブレンドして過学習を防ぐ推定手法。 |
| **コールドスタート（未訪問 POI）** | Cold-Start / Unvisited POI | 過去に一度も駐車したことがない初訪問先での予測問題。PSMP では「ドライバ別カテゴリ ECDF（個人癖 × ナビジャンル）」でオフライン対応する。 |
| **Gen 0 〜 Gen 7** | Algorithm Generations | PSMP のアルゴリズム進化世代（`footprints/` に記録）。Gen 0（委託元 LightGBM）→ Gen 1（ガウス）→ Gen 2（個別 LGBM）→ Gen 3（ECDF）→ Gen 4（Cold-Start）→ Gen 5（パワートレイン安全弁）→ Gen 6（QC8255 組込）→ **Gen 7（43B ビットマップ＋厳密因果評価）**。 |
| **ROC 曲線 / ROC-AUC** | Receiver Operating Characteristic / AUC | 復帰閾値 $\theta$ を変化させたときの「真陽性率 (TPR: 入車時レディ感度)」と「偽陽性率 (FPR: 空振り稼働率)」の曲線と面積（1.0 に近いほど高精度）。 |
| **PR 曲線 / PR-AUC / F1** | Precision-Recall / Average Precision | 陽性（帰還直前ステップ）が少数派の不均衡データで重要な「適合率 (Precision)」と「再現率 (Recall)」のトレードオフ評価。 |
| **Brier Score** | Brier Calibration Loss | 予測確率と実際の 0/1 結果の二乗誤差平均。**値が低いほど**予測確率の較正精度（確率の確かさ）が高い。 |
| **動作点閾値 $\theta$ / 推奨 $\theta^*$** | ROC Threshold $\theta$ / Optimal $\theta^*$ | 予測確率 $P(\text{wake}) \ge \theta$ で機器を起床させる判定閾値。低いほど快適・即時解錠寄り、高いほど省電力寄り。Phase 4 がドライバ嗜好 $(\alpha, \beta)$ に合う最適点 $\theta^*$ を算出する。 |
| **パレートフロント** | Pareto Frontier | 「消費電力量（Wh）の削減」と「入車時快適度・レディ度」のトレードオフにおいて、一方を犠牲にせず他方を改善できる最良境界線。 |
| **学習内 75/25 分割検証** | In-Train 75/25 Holdout Validation | 評価データを一切見ず（リークなし）、学習期間の前半 75% で作ったマスクを後半 25% で自己検証して、車両ごとの生活不規則度（`val_miss_rate`）を推定する手法。 |

---

## 4. Gen 7 43-Byte ビットマップ ＆ 制御モードに関する用語

| 用語（日本語） | 英語 / コード表記 | 定義・PSMP での具体的な意味 |
| :--- | :--- | :--- |
| **常用乗車スロット** | Regular Usage Slot (168 slots) | 1 週間（7 曜日 × 24 時間 = 168 スロット）のうち、過去に乗車実績がある時間帯（±1 時間展開）。この時間帯は `1`（Sleep 待受）として即時解錠を保証する。 |
| **43-Byte ビットマップ** | Gen 7 43-Byte Calibrated Bitmap | 車両 1 台分の学習済み制御モデルを **わずか 43 バイト** に圧縮したバイナリ形式（`normal_slots` 21B ＋ `long_slots` 21B ＋ `risk_mode` 1B）。Python / C99 / Rust で完全ビット互換。 |
| **曜日均一長期ビットマップ** | Day-Uniform Long Bitmap (`long_slots`) | 長期駐車時にどの曜日を跨いでも確実に省電力時間を稼げるよう、月〜日の各曜日で最低 `9h`（または `10h`）の Deep Sleep スロットを低スコア順に保証した 168-bit マスク。 |
| **長期切替時間** | Long-Switch Horizon (`long_switch_h`) | 経過時間 $t$ がこの閾値を超えると `normal_slots` から `long_slots` へ自動切替する時間（既定 **24 時間**、`CALIBRATED_LONG100` は **12 時間**）。 |
| **初期ガード時間** | Initial Guard (`out_guard_min` / `home_guard_min`) | 駐車直後の短時間離脱でスリープ/復帰のチャタリング（突入電流ロス・解錠遅延）を防ぐため、無条件で Sleep を維持する時間（外出先 既定 **25 分**、自宅 **0 分**）。 |
| **リスクモード** | `risk_mode` (1 Byte) | 学習内 75/25 検証で不規則度が高いと判定された車両に対する自動安全ガード設定。`0: FULL`（通常制御）、`1: OUT_SUPPRESSED`（出先通常駐車は Sleep 固定）、`2: NORM_SLEEP_ONLY`（通常駐車は全 Sleep）。 |
| **Gen 7 の 5 制御モード** | `GEN7_MODES` | `CALIBRATED_BALANCED`（推奨バランス型）、`CALIBRATED_SAFE_GUARD`（リスク自動ガード付き）、`CALIBRATED_LONG100`（長期 7h 100% 保証）、`ALL_SLOT_OUT25`（段階 2 = 0 件優先）、`HOME_ONLY_SLOT`（最小遅延ベースライン）。 |

---

## 5. 車載電力状態・安全弁・パワートレイン・組込 ECU に関する用語

| 用語（日本語） | 英語 / コード表記 | 定義・PSMP での具体的な意味 |
| :--- | :--- | :--- |
| **暗電流** | Dark Current / Quiescent Current | IG-OFF（駐車中）に車載 ECU・スマートキー待受・通信モジュール等が消費し続ける待機電流。2030 年世代の成り行き 94.4 mA を平均 **5.0 mA 以上削減** し、補機バッテリ大型化（+2,000 円/台）を回避するのが目標。 |
| **電力状態 S0 〜 S4** | `psmp_power_state_t` (`S0`..`S4`) | 車載電源の 5 段階状態。**S0**: Active Ready（即時解錠 ~35mA）／**S1**: Light Standby（~15mA）／**S2**: Deep Sleep（AP 電源遮断 ~3.5mA）／**S3**: Deep Sleep Guarded（低 SoC 強制監視）／**S4**: Dormant（完全休眠 <1mA）。 |
| **Sleep（待受）vs Deep Sleep** | Sleep vs Deep Sleep | **Sleep**: スマートキー探索や即時ワンアクション解錠が可能な待受状態（省電力時間には計上しない）。**Deep Sleep**: AP/主要 ECU を電源遮断し暗電流を最小化する状態（この最中にドアを引くと 1〜2 秒の解錠遅延が発生）。 |
| **3 重安全弁ガード** | Triple Safety Guards | 誤予測や異常事態でも致命的リスクを防ぐ保護機構。① **SoC Guard**（低残量時の強制休眠・帰還電力死守）、② **Re-sleep Guard**（起床後 15 分未乗車で強制再スリープ）、③ **チャタリング防止ガード**（出先 25 分以内の不要な Deep Sleep 抑止）。 |
| **帰還電費バジェット** | Return-Home Energy Budget | Phase 2 で算出する「現在 SoC から自宅までの帰還必要電力量（猛暑/厳冬は 1.15 倍係数）と最低到着マージンを引いた、駐車中に使ってよい余剰電力量」。 |
| **個人嗜好パラメータ ($\alpha, \beta$)** | `home_charge_priority_alpha` / `comfort_priority_beta` | **$\alpha$**: 自宅無充電帰還こだわり度（0〜1、高いほど電費優先）。**$\beta$**: 車内快適性優先度（0〜1、高いほど事前空調優先）。Phase 4 UI から再調整可能。 |
| **パワートレイン 4 種** | `BEV` / `PHEV` / `HEV` / `ICE` | **BEV**: 高圧 SoC ≦20% で DC-DC 12V 補充電停止リスクのため即 S4。**PHEV**: 高圧 SoC ≦15% で EV 空調遮断。**HEV**: エンジン停止中の高圧空調不可、12V 保護に専念。**ICE**: 12V 鉛のみ、SoC ≦40% で即 S4（クランキング始動性死守）。 |
| **QC8255 (SA8255P)** | Qualcomm Snapdragon Ride / Cockpit SoC | PSMP の車載ターゲット SoC。駐車中は高消費電力の **Kryo AP（AAOS）を電源遮断（Power-Gated）** し、低消費電力リアルタイムサブシステム（**ARM Cortex-R52**）上で C99 / Rust エンジンを自律動作させる。 |
| **Q15 固定小数点** | Q15 Fixed-Point (`0 .. 32767`) | 浮動小数点演算器（FPU）を使わずに確率 `0.0 〜 1.0` を 16 bit 整数（`32768 = 1.0`）で表現する組込手法。C99 / Rust の ECDF ハザード計算に使用。 |
| **ゼロアロケーション / `no_std`** | Zero-Allocation / Bare-Metal Rust | `malloc` / `free` 等の動的メモリ確保や OS 標準ライブラリを一切使わず、固定長配列のみで決定論的に動作させる車載機能安全（MISRA-C / ISO 26262）適合設計。 |
| **OTA 配信** | Over-The-Air Update | クラウド側で学習・生成した 43-Byte ビットマップ（+ 署名/CRC）を月次等で車両へ無線配信し、NVM ダブルバッファで原子更新する仕組み。 |
| **5 標準滞在カテゴリ** | `HOME_OVERNIGHT`, `HOME_LONG`, `OUT_QUICK`, `OUT_MEDIUM`, `OUT_LONG` | 場所と滞在時間による PSMP 標準分類。自宅（≦24h / >24h）と出先（≦25分 / 25〜120分 or 90分 / それ超）。ヒストグラム診断や Cold-Start 補完の共通軸。 |
