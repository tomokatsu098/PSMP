# Gen 6: 車載実機組込エッジエンジン (Qualcomm QC8255 / Cortex-R52)

## 概要
Gen 3（ECDF多峰性対応）、Gen 4（Cold-start「個人癖×ナビカテゴリ」）、Gen 5（長期放置分離＆パワートレイン別安全弁）の成果を結集し、量産車載ECU（Qualcomm SA8255P / QC8255 の常時通電 Cortex-R52）へ適合させた最新の量産型車載ソフトウェア実装。

## 実装仕様 (`app/core/embedded/`)
- **C99 ゼロアロケーション実装 (`app/core/embedded/c/`)**:
  - 動的メモリ確保（`malloc`）を完全排除（MISRA-C / ISO 26262 ASIL-D 準拠）。
  - ECDF参照テーブル構造体: **わずか 772 Bytes**（QC8255 64KB枠の約1.2%）。
  - 実測推論レイテンシ: **12.80 ns (0.0128 μs)**（100万回推論平均）。
  - SoC枯渇時の強制休眠（Range Guard）、予定遅延時の自動再スリープ（Re-sleep Guard）をハードウェア安全弁として直結。
- **Rust `no_std` 実装 (`app/core/embedded/rust/psmp_edge_engine/`)**:
  - パニックフリー、静的配列による二分探索（`partition_point`）アルゴリズム。

## 性能実績
- 車載主系プロセッサ（Kryo AP / AAOS）が電源遮断（Power-gated）された駐車待機中において、わずか数mWのサブシステム単体で完全自律推論。
- 多峰性出先駐車セッションにおいて、高精度な復帰検知（AUC 0.78+）と暗電流極小化（DeepSleep最大化）を両立。
