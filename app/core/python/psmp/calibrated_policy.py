"""
PSMP Gen 7 Core: Per-Vehicle 43-Byte Calibrated Bitmap & Strict Causal Policy
(`app/core/python/psmp/calibrated_policy.py`)

Gen 7 の Single Source of Truth（単一コア実装）。
すべての評価スクリプト・可視化ツール・Streamlit UI・C99/Rust 組み込みエンジンと
完全に同一のロジックを提供する。

【車両あたりフットプリント: 43 Bytes】
  - normal_slots : 168 bits = 21 Bytes (通常駐車用 7曜日×24時間、1=Sleep待受 / 0=DeepSleep)
  - long_slots   : 168 bits = 21 Bytes (長期駐車用 7曜日×24時間、各曜日最低保証付き)
  - risk_mode    :   8 bits =  1 Byte  (0=FULL, 1=OUT_SUPPRESSED, 2=NORM_SLEEP_ONLY)
  合計: 43 Bytes / 車両（QC8255 Cortex-R52 への OTA 配信・O(1) 推論に直結）
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd


RISK_MODE_FULL = 0
RISK_MODE_OUT_SUPPRESSED = 1
RISK_MODE_NORM_SLEEP_ONLY = 2

GEN7_MODES = (
    "ALL_SLOT_OUT25",
    "HOME_ONLY_SLOT",
    "CALIBRATED_BALANCED",
    "CALIBRATED_SAFE_GUARD",
    "CALIBRATED_LONG100",
)

GEN7_MODE_DESCRIPTIONS: Dict[str, str] = {
    "ALL_SLOT_OUT25": "全常用スロット (HOME・OUT25分超 / count>=1, ±1h / 段階2=0件優先)",
    "HOME_ONLY_SLOT": "HOMEのみ常用スロット (OUTは常時Sleep / 最小遅延)",
    "CALIBRATED_BALANCED": "Gen 7 車両別曜日均一長期ビットマップ (各曜日最低9h・24h切替 / バランス推奨)",
    "CALIBRATED_SAFE_GUARD": "Gen 7 上記 + 学習内75/25検証リスク自動ガード (通常遅延抑制強化)",
    "CALIBRATED_LONG100": "Gen 7 車両別曜日均一長期ビットマップ (各曜日最低10h・12h切替 / 長期7h 100%保証)",
}


def _smooth_168(arr: np.ndarray) -> np.ndarray:
    """週巡回 168 時間スロットのカーネル平滑化（中心 1.0, ±1h 0.35, ±2h 0.05）"""
    return arr + 0.35 * (np.roll(arr, 1) + np.roll(arr, -1)) + 0.05 * (np.roll(arr, 2) + np.roll(arr, -2))


def _integ_168(t_h: float, active_mask_168: np.ndarray, deep_cs_169: np.ndarray) -> float:
    """168 時間周期ビットマップ（False=DeepSleep）の連続時間積分 [h]"""
    w = int(t_h // 168.0)
    rem = t_h - w * 168.0
    idx = int(rem)
    frac = rem - idx
    return w * float(deep_cs_169[168]) + float(deep_cs_169[idx]) + (0.0 if active_mask_168[idx] else frac)


@dataclass
class Gen7VehicleBitmap:
    """
    車両 1 台分の Gen 7 キャリブレーション済み 43-Byte ビットマップ表現。
    - `normal_slots[s] == True`  -> Sleep（待受）
    - `normal_slots[s] == False` -> Deep Sleep（最深省電力）
    """

    vehicle_id: str
    mode: str
    normal_slots: np.ndarray  # shape (168,) bool
    long_slots: np.ndarray    # shape (168,) bool
    risk_mode: int = RISK_MODE_FULL
    long_switch_h: float = 24.0
    out_guard_min: float = 25.0
    home_guard_min: float = 0.0
    val_miss_rate_pct: float = 0.0

    def __post_init__(self) -> None:
        self.normal_slots = np.asarray(self.normal_slots, dtype=bool).reshape(168)
        self.long_slots = np.asarray(self.long_slots, dtype=bool).reshape(168)
        self._norm_cs = np.zeros(169, dtype=np.float64)
        self._norm_cs[1:] = np.cumsum((~self.normal_slots).astype(np.float64))
        self._long_cs = np.zeros(169, dtype=np.float64)
        self._long_cs[1:] = np.cumsum((~self.long_slots).astype(np.float64))

    def to_packed_bytes(self) -> bytes:
        """C99 / Rust 組込エンジンと完全互換な 43-Byte パック形式へシリアライズする"""
        norm_bytes = np.packbits(self.normal_slots.astype(np.uint8), bitorder="little").tobytes()
        long_bytes = np.packbits(self.long_slots.astype(np.uint8), bitorder="little").tobytes()
        assert len(norm_bytes) == 21 and len(long_bytes) == 21
        return norm_bytes + long_bytes + bytes([int(self.risk_mode) & 0xFF])

    @classmethod
    def from_packed_bytes(
        cls,
        vehicle_id: str,
        payload: bytes,
        mode: str = "CALIBRATED_BALANCED",
        long_switch_h: float = 24.0,
        out_guard_min: float = 25.0,
        home_guard_min: float = 0.0,
    ) -> "Gen7VehicleBitmap":
        if len(payload) != 43:
            raise ValueError(f"Gen 7 bitmap payload must be 43 bytes, got {len(payload)}")
        norm_bits = np.unpackbits(np.frombuffer(payload[:21], dtype=np.uint8), bitorder="little").astype(bool)
        long_bits = np.unpackbits(np.frombuffer(payload[21:42], dtype=np.uint8), bitorder="little").astype(bool)
        risk_mode = int(payload[42])
        return cls(
            vehicle_id=vehicle_id,
            mode=mode,
            normal_slots=norm_bits,
            long_slots=long_bits,
            risk_mode=risk_mode,
            long_switch_h=long_switch_h,
            out_guard_min=out_guard_min,
            home_guard_min=home_guard_min,
        )

    def should_stay_sleep(self, elapsed_min: float, cur_dow: int, cur_hour: int, is_home: bool) -> bool:
        """
        車載マイコン O(1) 判定（C99/Rust と完全一致）。
        Returns:
          True  -> Sleep (待受 / 即時解錠可能)
          False -> Deep Sleep (省電力)
        """
        guard_min = self.home_guard_min if is_home else self.out_guard_min
        if elapsed_min <= guard_min:
            return True

        slot = (int(cur_dow) % 7) * 24 + (int(cur_hour) % 24)
        if elapsed_min <= self.long_switch_h * 60.0:
            if self.risk_mode == RISK_MODE_NORM_SLEEP_ONLY:
                return True
            if self.risk_mode == RISK_MODE_OUT_SUPPRESSED and (not is_home):
                return True
            return bool(self.normal_slots[slot])
        return bool(self.long_slots[slot])

    def simulate_episode(
        self,
        off_dow: int,
        off_hour: int,
        off_min_in_hour: float,
        dur_min: float,
        is_home: bool,
    ) -> Tuple[float, bool]:
        """
        未来情報を使わず、エピソード開始〜終了までの厳密な:
          - 正味 Deep Sleep 時間 [h]（Sleep 待受時間は一切含まない）
          - IG-ON 瞬間の解錠遅延有無 (bool: True = Deep Sleep 中に IG-ON)
        を O(1) で厳密算出する。
        """
        guard_m = self.home_guard_min if is_home else self.out_guard_min
        if dur_min <= guard_m:
            return 0.0, False

        t0_h = float(off_dow) * 24.0 + float(off_hour) + float(off_min_in_hour) / 60.0
        d_h = dur_min / 60.0
        g_h = guard_m / 60.0
        t_s = t0_h + g_h
        t_e = t0_h + d_h
        end_slot = int(t_e) % 168

        if d_h <= self.long_switch_h:
            if self.risk_mode == RISK_MODE_NORM_SLEEP_ONLY:
                return 0.0, False
            if self.risk_mode == RISK_MODE_OUT_SUPPRESSED and (not is_home):
                return 0.0, False
            dh = max(0.0, _integ_168(t_e, self.normal_slots, self._norm_cs) - _integ_168(t_s, self.normal_slots, self._norm_cs))
            return dh, (not bool(self.normal_slots[end_slot]))

        t_sw = t0_h + max(g_h, self.long_switch_h)
        if self.risk_mode == RISK_MODE_NORM_SLEEP_ONLY or (self.risk_mode == RISK_MODE_OUT_SUPPRESSED and (not is_home)):
            dh1 = 0.0
        else:
            dh1 = max(0.0, _integ_168(t_sw, self.normal_slots, self._norm_cs) - _integ_168(t_s, self.normal_slots, self._norm_cs))
        dh2 = max(0.0, _integ_168(t_e, self.long_slots, self._long_cs) - _integ_168(t_sw, self.long_slots, self._long_cs))
        return dh1 + dh2, (not bool(self.long_slots[end_slot]))


def fit_gen7_vehicle_bitmap(
    train_veh_ep: pd.DataFrame,
    vehicle_id: str,
    mode: str = "CALIBRATED_BALANCED",
    val_cutoff_dt: Optional[pd.Timestamp] = None,
    out_guard_min: float = 25.0,
    home_guard_min: float = 0.0,
) -> Gen7VehicleBitmap:
    """
    単一車両の学習エピソード DataFrame（train のみ）から Gen 7 の 43B ビットマップを学習する。
    """
    if mode not in GEN7_MODES:
        raise ValueError(f"Unsupported Gen 7 mode: {mode}. Choose from {GEN7_MODES}")

    raw_7x24 = np.zeros((7, 24), dtype=bool)
    all_cnt = np.zeros(168, dtype=np.float64)
    home_cnt = np.zeros(168, dtype=np.float64)
    long24_cnt = np.zeros(168, dtype=np.float64)

    on_dow = train_veh_ep["on_dow"].to_numpy(dtype=np.int32)
    on_hr = train_veh_ep["on_hour"].to_numpy(dtype=np.int32)
    on_slot = on_dow * 24 + on_hr
    is_home = train_veh_ep["is_home"].to_numpy(dtype=bool)
    park_h = train_veh_ep["parking_h"].to_numpy(dtype=np.float64)
    park_min = train_veh_ep["parking_min"].to_numpy(dtype=np.float64)

    for d, h, s, ih, ph in zip(on_dow, on_hr, on_slot, is_home, park_h):
        raw_7x24[d, (h - 1) % 24] = True
        raw_7x24[d, h] = True
        raw_7x24[d, (h + 1) % 24] = True
        all_cnt[s] += 1.0
        if ih:
            home_cnt[s] += 1.0
        if ph >= 24.0:
            long24_cnt[s] += 1.0

    base_mask = raw_7x24.reshape(168)

    # 学習内 75/25 検証による不規則度推定（完全リークフリー）
    val_miss_rate = 0.0
    if len(train_veh_ep) >= 10 and "ig_off_time" in train_veh_ep.columns:
        cutoff = val_cutoff_dt if val_cutoff_dt is not None else train_veh_ep["ig_off_time"].quantile(0.75)
        is_early = (train_veh_ep["ig_off_time"] < cutoff).to_numpy()
        if is_early.any() and (~is_early).any():
            e_raw = np.zeros(168, dtype=bool)
            for s in on_slot[is_early]:
                e_raw[s] = True
            e_act = e_raw | np.roll(e_raw, 1) | np.roll(e_raw, -1)
            v_tot = int((~is_early).sum())
            v_miss = 0
            for s, ih, dm in zip(on_slot[~is_early], is_home[~is_early], park_min[~is_early]):
                if (not ih) and dm <= out_guard_min:
                    continue
                if not e_act[s]:
                    v_miss += 1
            val_miss_rate = v_miss / max(1, v_tot) * 100.0

    # モード別パラメータ構築
    if mode == "ALL_SLOT_OUT25":
        return Gen7VehicleBitmap(
            vehicle_id=vehicle_id,
            mode=mode,
            normal_slots=base_mask.copy(),
            long_slots=base_mask.copy(),
            risk_mode=RISK_MODE_FULL,
            long_switch_h=1e6,
            out_guard_min=out_guard_min,
            home_guard_min=home_guard_min,
            val_miss_rate_pct=val_miss_rate,
        )

    if mode == "HOME_ONLY_SLOT":
        return Gen7VehicleBitmap(
            vehicle_id=vehicle_id,
            mode=mode,
            normal_slots=base_mask.copy(),
            long_slots=base_mask.copy(),
            risk_mode=RISK_MODE_OUT_SUPPRESSED,
            long_switch_h=1e6,
            out_guard_min=out_guard_min,
            home_guard_min=home_guard_min,
            val_miss_rate_pct=val_miss_rate,
        )

    # CALIBRATED 系 3 モード
    if mode == "CALIBRATED_BALANCED":
        min_daily_h, sw_h, thr_out, thr_norm = 9, 24.0, 99.0, 99.0
    elif mode == "CALIBRATED_SAFE_GUARD":
        min_daily_h, sw_h, thr_out, thr_norm = 9, 24.0, 0.8, 1.8
    else:  # CALIBRATED_LONG100
        min_daily_h, sw_h, thr_out, thr_norm = 10, 12.0, 99.0, 99.0

    if val_miss_rate >= thr_norm:
        risk_mode = RISK_MODE_NORM_SLEEP_ONLY
    elif val_miss_rate >= thr_out:
        risk_mode = RISK_MODE_OUT_SUPPRESSED
    else:
        risk_mode = RISK_MODE_FULL

    norm_slots = np.ones(168, dtype=bool) if risk_mode == RISK_MODE_NORM_SLEEP_ONLY else base_mask.copy()

    # 曜日均一長期ビットマップ: 7曜日それぞれ最低 min_daily_h 時間の Deep Sleep を確保
    score = 3.0 * _smooth_168(long24_cnt) + 2.0 * _smooth_168(home_cnt) + 1.0 * _smooth_168(all_cnt)
    long_slots = base_mask.copy()
    for dow in range(7):
        s0, s1 = dow * 24, (dow + 1) * 24
        if int((~long_slots[s0:s1]).sum()) < min_daily_h:
            order = np.argsort(score[s0:s1], kind="mergesort")
            new_day = np.ones(24, dtype=bool)
            new_day[order[:min_daily_h]] = False
            long_slots[s0:s1] = new_day

    return Gen7VehicleBitmap(
        vehicle_id=vehicle_id,
        mode=mode,
        normal_slots=norm_slots,
        long_slots=long_slots,
        risk_mode=risk_mode,
        long_switch_h=sw_h,
        out_guard_min=out_guard_min,
        home_guard_min=home_guard_min,
        val_miss_rate_pct=val_miss_rate,
    )
