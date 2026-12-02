# PSMP 製品搭載向け 実装解説 ＆ 利用手引き（車載組込・ECU / OTA 開発者向け）

本ドキュメントは、PSMP（Parking State Management & Prediction）を **量産車載 ECU（Qualcomm QC8255 / SA8255P Cortex-R52 リアルタイムサブシステム等）およびクラウド OTA 基盤へ搭載する開発エンジニア向け** の実装仕様・統合手引きです（専門用語の定義は [用語辞書 (GLOSSARY.md)](GLOSSARY.md) を参照）。

---

## 1. 製品搭載アーキテクチャ（ハイブリッド分散構成）

PSMP は、**「クラウド側での学習・キャリブレーション（43-Byte 生成）」** と **「車載低消費電力マイコンでの完全オフライン O(1) 自律判定」** を分離したハイブリッド分散アーキテクチャを採用しています。

```mermaid
flowchart LR
    subgraph CLOUD ["クラウド / コネクティッド基盤 (月次・イベント駆動)"]
        C1["トリップログ蓄積\n(IG-OFF / IG-ON / 自宅フラグ)"]
        C2["Gen 7 学習・75/25検証\nfit_gen7_vehicle_bitmap()"]
        C3["43-Byte バイナリ生成\n+ CRC32 / 電子署名"]
        C1 --> C2 --> C3
    end

    subgraph AP ["車載 AP / AAOS (IG-ON 時のみ稼働)"]
        A1["OTA クライアント\n署名検証・43B受信"]
        A2["車載 HMI (Phase 4)\n省電力実績表示 / 嗜好設定"]
        A3["NVM / 共有メモリ\nダブルバッファ書込み"]
        A1 --> A3
        A2 -.->|"嗜好(α, β) / フィードバック"| C1
    end

    subgraph R52 ["QC8255 Cortex-R52 / AON MCU (駐車中も稼働)"]
        R1["CAN / 電源管理 BSW\nSoC / 12V電圧 / ドア / RTC"]
        R2["PSMP Edge Engine\nC99 または Rust no_std\nO(1) 判定 / ゼロアロケーション"]
        R3["電力状態コントローラ\nS0 Ready / S1 / S2 DeepSleep\nS3 Guarded / S4 Dormant"]
        R1 --> R2 --> R3
    end

    C3 -->|"OTA 配信 (43 Bytes / 車両)"| A1
    A3 -->|"原子的スワップ参照"| R2
```

### 設計上の最重要特性
- **オフライン完結**: 地下駐車場・圏外でも通信ゼロで 100% 自律推論。
- **超軽量フットプリント**: 車両固有パラメータは **わずか 43 Bytes**（OTA 通信負荷・RAM 占有ほぼゼロ）。
- **決定論的リアルタイム実行**: 動的メモリ確保 (`malloc` / `free` / ヒープ) 一切なし。C99 / Rust `no_std` で **O(1) ビット参照**（ECDF 併用モードでも O(log N)、実測数 10 ns〜数 μs）。

---

## 2. Gen 7 43-Byte OTA バイナリ仕様（Single Source of Truth）

Python 学習器（`app/core/python/psmp/calibrated_policy.py`）、C99（`psmp_gen7_bitmap_t`）、Rust（`#[repr(C)] Gen7VehicleBitmap`）の 3 言語間で **1 ビットの差異もないバイナリ互換** を保証します。

### 2.1 メモリレイアウト（合計 43 Bytes / パディングなし）

| Byte Offset | サイズ | フィールド名 | 内容・エンコーディング |
| :---: | :---: | :--- | :--- |
| `0 .. 20` | 21 Bytes (168 bit) | `normal_slots[21]` | 通常駐車用 7曜日×24時間ビットマップ（`1` = Sleep 待受 / `0` = Deep Sleep） |
| `21 .. 41` | 21 Bytes (168 bit) | `long_slots[21]` | 長期駐車用 7曜日×24時間ビットマップ（各曜日最低 9h/10h の Deep Sleep 保証） |
| `42` | 1 Byte (`uint8_t`) | `risk_mode` | `0`: `FULL` / `1`: `OUT_SUPPRESSED` / `2`: `NORM_SLEEP_ONLY` |

### 2.2 スロット番号・ビット位置計算式（Little-Endian Bit Order）

- 曜日 `dow`: `0 = 月曜`, `1 = 火曜`, ..., `6 = 日曜`（Python `datetime.weekday()` 準拠）
- 時刻 `hour`: `0 .. 23`（ローカル標準時）
- スロットインデックス `slot` (`0 .. 167`):

```c
uint16_t slot = (uint16_t)(cur_dow % 7U) * 24U + (uint16_t)(cur_hour % 24U);
bool is_sleep = ((slots[slot >> 3U] >> (slot & 7U)) & 1U) != 0U;
```

- `byte_index = slot >> 3` (`0 .. 20`)
- `bit_offset = slot & 7` (`0 .. 7`, LSB ファースト)

### 2.3 Python 側での 43B シリアライズ（クラウド OTA パッケージ生成）

```python
from psmp.calibrated_policy import fit_gen7_vehicle_bitmap

# 学習エピソード DataFrame から車両別 43B ビットマップを学習
bm = fit_gen7_vehicle_bitmap(train_veh_ep, vehicle_id="A00001", mode="CALIBRATED_BALANCED")
payload: bytes = bm.to_packed_bytes()  # 必ず len(payload) == 43
```

---

## 3. 状態定義と 3 重安全弁の判定優先順位

C99 (`psmp_evaluate_gen7_bitmap`) と Rust (`evaluate_gen7_bitmap`) は以下の厳密な優先順位で電力状態を決定します。

| 優先順位 | 判定条件 | 出力状態 (`psmp_power_state_t`) | 意図・フェイルセーフ |
| :---: | :--- | :--- | :--- |
| **1 (最優先)** | `current_soc_pct <= 20` | `PSMP_STATE_S4_DORMANT` (`4`) | 致命的低 SoC 時の完全休眠（12V DC-DC 共倒れ・電欠防止） |
| **2** | `current_soc_pct <= 30` | `PSMP_STATE_S3_DEEPSLEEP_GUARDED` (`3`) | 低 SoC 警戒時の強制 Deep Sleep |
| **3** | `!door_unlocked && minutes_since_wake >= 15` | `PSMP_STATE_S2_DEEPSLEEP` (`2`) | **Re-sleep Guard**：起床後 15 分未乗車で強制再スリープ（空振り防止） |
| **4** | `!is_home && elapsed_min <= 25` | `PSMP_STATE_S0_ACTIVE_READY` (`0`) | 外出先 25 分以内のチャタリング防止（コンビニ・送迎等） |
| **5** | `elapsed_min <= long_switch_min` (既定 `1440` 分) | `risk_mode` 判定後、`normal_slots[slot]` 参照 | `RISK_NORM_SLEEP_ONLY` または出先 `RISK_OUT_SUPPRESSED` なら `S0`、それ以外は `1→S0 / 0→S2` |
| **6** | `elapsed_min > long_switch_min` | `long_slots[slot]` 参照 | 長期駐車モードへ自動遷移（`1→S0 / 0→S2`） |

> **補足**: 従来の ECDF 二分探索モード（`psmp_evaluate_state_transition` / `evaluate_state_transition`）も同一ライブラリ内に併設されており、Q15 固定小数点（`0 .. 32767`）での O(log N) ハザード推論も利用可能です。

---

## 4. C99 組込実装の解説 ＆ 利用手引き

### 4.1 ファイル構成
- ヘッダ: `app/core/embedded/c/include/psmp_edge_engine.h`
- 実装: `app/core/embedded/c/src/psmp_edge_engine.c`
- 単体テスト＆ベンチマーク: `app/core/embedded/c/tests/test_psmp_c.c`

### 4.2 ビルド ＆ 単体テスト・レイテンシ検証手順

```bash
# ホスト環境 (Linux / WSL) でのコンパイル＆テスト・100万回レイテンシベンチマーク
gcc -std=c99 -O3 -Wall -Wextra -Werror -pedantic \
    -I app/core/embedded/c/include \
    app/core/embedded/c/src/psmp_edge_engine.c \
    app/core/embedded/c/tests/test_psmp_c.c \
    -o /tmp/test_psmp_c && /tmp/test_psmp_c

# ARM Cortex-R52 向けクロスコンパイル例（オブジェクトサイズ確認）
arm-none-eabi-gcc -std=c99 -Os -mcpu=cortex-r52 -mfpu=none -mthumb \
    -Wall -Wextra -Werror \
    -I app/core/embedded/c/include \
    -c app/core/embedded/c/src/psmp_edge_engine.c -o /tmp/psmp_edge_engine.o
arm-none-eabi-size /tmp/psmp_edge_engine.o
```

### 4.3 車載 ECU 周期タスクへの組込コード例（C99）

```c
#include "psmp_edge_engine.h"
#include <string.h>

/* NVM/OTA 受信バッファからロードした 43-Byte ビットマップ（静的配置） */
static psmp_gen7_bitmap_t g_vehicle_bitmap;

/* OTA 受信・検証完了時の更新関数（割り込み禁止区間またはダブルバッファで原子更新） */
int psmp_ota_apply_43byte_payload(const uint8_t raw_payload[43]) {
    if (!raw_payload) {
        return -1;
    }
    /* risk_mode の範囲検証 (0..2 のみ許容) */
    if (raw_payload[42] > PSMP_GEN7_RISK_NORM_SLEEP_ONLY) {
        return -2;
    }
    memcpy(g_vehicle_bitmap.normal_slots, &raw_payload[0],  PSMP_GEN7_BITMAP_BYTES);
    memcpy(g_vehicle_bitmap.long_slots,   &raw_payload[21], PSMP_GEN7_BITMAP_BYTES);
    g_vehicle_bitmap.risk_mode = raw_payload[42];
    return 0;
}

/* 駐車中の周期ウェイクアップ（例: 5分〜15分間隔の RTC タイマ割り込み）で呼出す */
psmp_power_state_t psmp_periodic_parked_task(
    uint32_t elapsed_min,
    uint8_t  cur_dow,         /* 0=Mon..6=Sun */
    uint8_t  cur_hour,        /* 0..23 */
    uint8_t  soc_pct,         /* CAN/BMS 取得値 */
    int8_t   ambient_temp_c,  /* 外気温センサ値 */
    bool     is_home,         /* 自宅ジオフェンス判定結果 */
    uint16_t minutes_since_wake,
    bool     door_unlocked
) {
    psmp_parking_context_t ctx = {
        .elapsed_min         = elapsed_min,
        .category            = is_home ? PSMP_CAT_HOME_OVERNIGHT : PSMP_CAT_MEDIUM,
        .current_soc_pct     = soc_pct,
        .ambient_temp_c      = ambient_temp_c,
        .is_home             = is_home,
        .is_spontaneous_slot = false,
        .minutes_since_wake  = minutes_since_wake,
        .door_unlocked       = door_unlocked
    };
    psmp_decision_result_t res;

    if (psmp_evaluate_gen7_bitmap(
            &ctx,
            &g_vehicle_bitmap,
            cur_dow,
            cur_hour,
            PSMP_GEN7_DEFAULT_LONG_SWITCH_MIN,
            &res) != 0) {
        /* 異常時は安全側（即時解錠可能）へフォールバック */
        return PSMP_STATE_S0_ACTIVE_READY;
    }
    return res.recommended_state;
}
```

---

## 5. Rust `no_std` 組込実装の解説 ＆ 利用手引き

### 5.1 クレート構成
- クレートパス: `app/core/embedded/rust/psmp_edge_engine/`
- `Cargo.toml`: 外部依存クレートゼロ、`opt-level = 3`, `lto = true`, `panic = "abort"`
- `src/lib.rs`: `#![cfg_attr(not(test), no_std)]`、メモリ安全性・境界チェック保証

### 5.2 テスト・ビルドコマンド

```bash
cd app/core/embedded/rust/psmp_edge_engine

# 単体テスト実行（43Bサイズ検証・Gen 7 判定・安全弁・ECDFハザード検証）
cargo test

# リリースビルド（組み込み向け LTO 最適化）
cargo build --release
```

### 5.3 Rust 利用コード例（`no_std` ファームウェア内）

```rust
use psmp_edge_engine::{
    evaluate_gen7_bitmap, Gen7VehicleBitmap, ParkingContext, PoiCategory, PowerState,
};

pub fn decide_power_state(
    ota_bytes: &[u8; 43],
    ctx: &ParkingContext,
    cur_dow: u8,
    cur_hour: u8,
) -> PowerState {
    let mut normal = [0u8; 21];
    let mut long = [0u8; 21];
    normal.copy_from_slice(&ota_bytes[0..21]);
    long.copy_from_slice(&ota_bytes[21..42]);

    let bitmap = Gen7VehicleBitmap {
        normal_slots: normal,
        long_slots: long,
        risk_mode: ota_bytes[42],
    };
    evaluate_gen7_bitmap(ctx, &bitmap, cur_dow, cur_hour, 1440).recommended_state
}
```

---

## 6. パワートレイン別 CAN 信号連携 ＆ フェイルセーフ仕様

ECU 統合時は、PSMP エンジンの出力状態（`S0`〜`S4`）を各パワートレインのハードウェア制約と組み合わせてアクチュエータ制御層へ渡します。

| パワートレイン | 必須入力信号（CAN / BSW） | 固有ハード制約・安全弁 |
| :--- | :--- | :--- |
| **BEV** | 高圧 SoC、12V 電圧、外気温、自宅距離、RTC | 高圧 `SoC <= 20%` で DC-DC 12V 補充電停止リスクのため即 `S4_DORMANT` 移行（全高圧・キー待受遮断） |
| **PHEV** | 高圧 SoC、12V 電圧、外気温、RTC | 高圧 `SoC <= 15%` で EV プレ空調遮断（ガソリン自走可能だが 12V 枯渇防止を優先） |
| **HEV** | 12V 電圧 / 12V SoC、ドア状態、RTC | エンジン停止中の高圧空調・温調コマンドは常時抑止。12V キー待受（37mA）の `S2_DEEPSLEEP` 化に専念 |
| **ICE** | 12V 鉛 SoC / 電圧、ドア状態、RTC | 12V 鉛 `SoC <= 40%` または `電圧 < 11.8V` で即 `S4_DORMANT`。10 分超駐車で IVI 即時 Deep Sleep |

### 異常系フェイルセーフ原則（ISO 26262 観点）
1. **OTA 未受信・CRC エラー・バージョン不一致**: 既定マスクを全ビット `1`（全時間帯 `S0_ACTIVE_READY`）とし、解錠遅延を絶対発生させない。
2. **RTC 時刻未同期（バッテリ交換直後等）**: ビットマップ参照をスキップし、`S1_LIGHT_STANDBY` へフォールバック（ただし 12V 低電圧 `< 11.8V` のハード安全弁は常に有効）。
3. **ドアハンドル静電/スイッチ割り込み**: 状態に関わらずハードウェア割り込みで即座に `S0_ACTIVE_READY` へ復帰し、解錠を最優先実行する。
4. **プラグイン充電接続時**: 商用電源給電中フラグが立っている間は、低 SoC 安全弁・Deep Sleep 強制移行を一時解除する。

---

## 7. 製品出荷前の品質検証チェックリスト

| # | 検証項目 | 検証コマンド / 方法 | 合格基準 |
| :---: | :--- | :--- | :--- |
| 1 | Python コア・評価ツール回帰テスト | `.venv/bin/pytest tests/ -v` | 全テスト PASS |
| 2 | C99 構造体サイズ・安全弁・レイテンシ | `gcc ... test_psmp_c.c && /tmp/test_psmp_c` | `sizeof(psmp_gen7_bitmap_t) == 43`、推論平均 `< 5 μs` |
| 3 | Rust `no_std` テスト | `cargo test` (`app/core/embedded/rust/psmp_edge_engine`) | `size_of == 43`、全テスト PASS |
| 4 | Python ↔ C99 ↔ Rust 168 スロット一致検証 | `bm.to_packed_bytes()` を C99/Rust へ投入し全 168 スロット比較 | 全スロット・全 `risk_mode` で 100% 一致 |
| 5 | 静的解析（MISRA-C / Compiler Warnings） | `-Wall -Wextra -Werror -pedantic` + 商用 MISRA チェッカ | 警告 0 件、動的メモリ確保 0 箇所 |
| 6 | 実機 Cortex-R52 消費電流・復帰時間計測 | ベンチ環境にて `S0→S2→S0` 遷移と 12V 暗電流を実測 | `S2` 時暗電流削減目標（平均 ≧ 5.0mA 削減）クリア |

### 参考：実機判定ロジック検証用 GUI エミュレータ（Streamlit Tab 5）

実機ボードが手元にない段階でも、`.venv/bin/streamlit run app/ui/app.py` の **Tab 5** を用いることで、C99 / Rust と同等のパワートレイン別安全弁・Re-sleep Guard・状態遷移（`S0`〜`S4`）および 1,000 台全車検証結果を画面上で対話確認できます（詳細操作は `docs/TOOLS_USER_GUIDE.md` 第 5.6 節を参照）。

![QC8255 車載エッジ推論エミュレータ画面](images/ui_tab5_qc8255_edge.png)
![Gen 7 1,000台全車検証ダッシュボード画面](images/ui_tab5_gen7_dashboard.png)
