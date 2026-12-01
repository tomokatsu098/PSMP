"""
委託元指定の厳密定義に基づく時系列シミュレーション評価スクリプト
(`tools/evaluations/evaluate_strict_unlock_delay.py`)

【厳密評価定義（未来情報リークなし・時系列ステップ逐次判定）】
1. 解錠遅延率:
     Deep Sleep 中の IG-ON 回数 ÷ 全 IG-ON 回数
   - 各駐車エピソード（IG-OFF -> 次 IG-ON）を離散ステップ（既定 5 分刻み）で進め、
     IG-ON 瞬間の状態が Deep Sleep であった場合のみ「解錠遅延 = True」とカウント。
2. 省電力時間:
     Deep Sleep 状態の正味滞在時間合計（Sleep 待受時間は一切含めない）
3. 因果律の厳守:
   - 駐車開始時点および現在経過時間 t までに得られる情報のみを使用。
   - 実際の滞在時間（parking_h）や次の IG-ON 時刻は一切判定に用いない。

【HOME / OUT 別の制御ロジック】
- HOME（自宅）:
  - 学習期間（365日）から構築した車両ごとの常用乗車スロット（曜日 × 時間帯、±1時間展開）を使用。
  - 現在時刻 (dow, hour) が常用スロット内 -> Sleep（待受）、それ以外 -> Deep Sleep。
  - 24時間超・72時間超になっても同一ロジックでシームレスに動作（事前知識不要）。
  - オプションで「自宅 ECDF 併用」や「初期ガード時間」の比較も可能。
- OUT（外出先: 会社 / その他）:
  - 経過時間 t <= 25分: Sleep 維持（チャタリング防止ガード）
  - 経過時間 t > 25分: 4段階フォールバック ECDF（詳細 -> 地点 -> 出先全体 -> 全履歴）で
    条件付きハザード P(wake | t, Δt) を計算。
      P(wake) >= θ -> Sleep（待受）
      P(wake) <  θ -> Deep Sleep
  - 経過時間 t が過去最大滞在時間を超えた場合（生存件数 = 0）:
    - 24時間超に突入した場合は常用スロット制御へフォールバック（長期放置対応）
    - それ以外は C99/Rust および phase1_collector_learner.py 最新仕様に合わせ、尾部安全側復帰（tail_prob=0.995 -> Sleep）を適用。
"""

from __future__ import annotations

import argparse
import os
import time
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd


def time_bucket(hour: int) -> int:
    if 6 <= hour < 11:
        return 0  # morning
    elif 11 <= hour < 16:
        return 1  # daytime
    elif 16 <= hour < 21:
        return 2  # evening
    return 3  # night


def load_episodes(csv_path: str) -> pd.DataFrame:
    """走行ログ CSV から駐車エピソード（IG-OFF -> 次 IG-ON）を抽出する"""
    df = pd.read_csv(
        csv_path,
        usecols=[
            "vehicle_id",
            "data_group",
            "ig_on_time",
            "ig_off_time",
            "location_at_ig_off",
            "is_weekend",
            "is_holiday",
            "end_lat",
            "end_lon",
        ],
    )
    df["ig_on_time"] = pd.to_datetime(df["ig_on_time"])
    df["ig_off_time"] = pd.to_datetime(df["ig_off_time"])
    df = df.sort_values(["vehicle_id", "ig_off_time"]).reset_index(drop=True)

    df["next_on"] = df.groupby("vehicle_id")["ig_on_time"].shift(-1)
    df["parking_min"] = (df["next_on"] - df["ig_off_time"]).dt.total_seconds() / 60.0
    ep = df.dropna(subset=["parking_min"]).copy()
    ep = ep[ep["parking_min"] > 0.0].reset_index(drop=True)

    ep["parking_h"] = ep["parking_min"] / 60.0
    ep["is_home"] = ep["location_at_ig_off"] == "自宅"
    ep["is_long"] = ep["parking_h"] >= 72.0
    ep["off_dow"] = ep["ig_off_time"].dt.day_of_week.astype(np.int8)
    ep["off_hour"] = ep["ig_off_time"].dt.hour.astype(np.int8)
    ep["off_min_in_hour"] = (
        ep["ig_off_time"].dt.minute.astype(np.float64)
        + ep["ig_off_time"].dt.second.astype(np.float64) / 60.0
    )
    ep["on_dow"] = ep["next_on"].dt.day_of_week.astype(np.int8)
    ep["on_hour"] = ep["next_on"].dt.hour.astype(np.int8)
    ep["is_offday"] = ((ep["is_weekend"] == 1) | (ep["is_holiday"] == 1)).astype(np.int8)

    # time_bucket vectorized
    h = ep["off_hour"].to_numpy()
    tb = np.full(len(ep), 3, dtype=np.int8)
    tb[(h >= 6) & (h < 11)] = 0
    tb[(h >= 11) & (h < 16)] = 1
    tb[(h >= 16) & (h < 21)] = 2
    ep["time_bucket"] = tb

    # POI key: 自宅 / 会社 / 緯度経度0.01度丸め（real_data_loader.py 準拠）
    loc = ep["location_at_ig_off"].to_numpy()
    lat_r = np.round(ep["end_lat"].fillna(0.0).to_numpy(), 2)
    lon_r = np.round(ep["end_lon"].fillna(0.0).to_numpy(), 2)
    poi_keys = np.where(
        loc == "自宅",
        "HOME",
        np.where(loc == "会社", "WORK", [f"{a:.2f}_{b:.2f}" for a, b in zip(lat_r, lon_r)]),
    )
    ep["poi_key"] = poi_keys
    return ep


def build_vehicle_models(train_ep: pd.DataFrame) -> Tuple[
    Dict[str, np.ndarray],
    Dict[Tuple[str, str, int, int], np.ndarray],
    Dict[Tuple[str, str], np.ndarray],
    Dict[str, np.ndarray],
    Dict[str, np.ndarray],
    Dict[str, np.ndarray],
]:
    """
    学習データ（365日）から車両ごとの以下を構築:
      1. slot_active_mask[vid]: shape (168,) bool — (dow*24 + hour) の ±1h に過去乗車実績があれば True
      2. ecdf_detail[(vid, poi_key, is_offday, tb)]: sorted durations (min)
      3. ecdf_poi[(vid, poi_key)]: sorted durations (min)
      4. ecdf_out[vid]: sorted durations (min) for OUT
      5. ecdf_home[vid]: sorted durations (min) for HOME
      6. ecdf_all[vid]: sorted durations (min) for all
    """
    # 1. 常用乗車スロット（168時間周期、±1時間展開）
    slot_active_mask: Dict[str, np.ndarray] = {}
    vids = train_ep["vehicle_id"].to_numpy()
    on_dow = train_ep["on_dow"].to_numpy(dtype=np.int32)
    on_hour = train_ep["on_hour"].to_numpy(dtype=np.int32)
    slot_idx = on_dow * 24 + on_hour

    # 既存コード準拠: 同一曜日内で (hr + dh) % 24（dh in -1, 0, 1）を展開
    raw_mask: Dict[str, np.ndarray] = {}
    for vid, dow, hr in zip(vids, on_dow, on_hour):
        m = raw_mask.get(vid)
        if m is None:
            m = np.zeros((7, 24), dtype=bool)
            raw_mask[vid] = m
        m[dow, (hr - 1) % 24] = True
        m[dow, hr] = True
        m[dow, (hr + 1) % 24] = True

    for vid, m in raw_mask.items():
        slot_active_mask[vid] = m.reshape(168)

    # 2〜6. ECDF テーブル（ソート済み滞在時間 [分]）
    ecdf_detail: Dict[Tuple[str, str, int, int], np.ndarray] = {}
    ecdf_poi: Dict[Tuple[str, str], np.ndarray] = {}
    ecdf_out: Dict[str, np.ndarray] = {}
    ecdf_home: Dict[str, np.ndarray] = {}
    ecdf_all: Dict[str, np.ndarray] = {}

    for key, grp in train_ep.groupby(["vehicle_id", "poi_key", "is_offday", "time_bucket"], sort=False):
        arr = np.sort(grp["parking_min"].to_numpy(dtype=np.float64))
        if len(arr) >= 3:
            ecdf_detail[key] = arr

    for key, grp in train_ep.groupby(["vehicle_id", "poi_key"], sort=False):
        arr = np.sort(grp["parking_min"].to_numpy(dtype=np.float64))
        if len(arr) >= 3:
            ecdf_poi[key] = arr

    for vid, grp in train_ep[~train_ep["is_home"]].groupby("vehicle_id", sort=False):
        ecdf_out[vid] = np.sort(grp["parking_min"].to_numpy(dtype=np.float64))

    for vid, grp in train_ep[train_ep["is_home"]].groupby("vehicle_id", sort=False):
        ecdf_home[vid] = np.sort(grp["parking_min"].to_numpy(dtype=np.float64))

    for vid, grp in train_ep.groupby("vehicle_id", sort=False):
        ecdf_all[vid] = np.sort(grp["parking_min"].to_numpy(dtype=np.float64))

    return slot_active_mask, ecdf_detail, ecdf_poi, ecdf_out, ecdf_home, ecdf_all


def compute_slot_deep_sleep_hours(
    start_slot_168: int,
    start_min_in_hour: float,
    dur_min: float,
    active_mask_168: np.ndarray,
    deep_cumsum_336: np.ndarray,
    guard_min: float = 0.0,
) -> Tuple[float, bool]:
    """
    常用スロット制御（active_mask_168[s] == True -> Sleep, False -> Deep Sleep）のもとで、
    時刻 start から dur_min 分間の:
      - 正味 Deep Sleep 時間 [h]（guard_min 以前は Sleep 維持）
      - 終了瞬間（IG-ON 時刻）が Deep Sleep かどうか (bool)
    を O(1) で厳密計算する。
    """
    if dur_min <= guard_min:
        return 0.0, False

    # Deep Sleep 対象区間 [t_start_eff, t_end] （時間単位、0 = 週の先頭月曜 0:00）
    t0_h = start_slot_168 + start_min_in_hour / 60.0
    t_eff_start_h = t0_h + guard_min / 60.0
    t_end_h = t0_h + dur_min / 60.0

    # 終了瞬間のスロット（IG-ON 瞬間）
    end_slot = int(np.floor(t_end_h)) % 168
    is_deep_at_ig_on = not bool(active_mask_168[end_slot])

    # [t_eff_start_h, t_end_h) 内の正味 Deep Sleep 時間（168時間周期の累積和で厳密計算）
    def integral_deep_hours(t_abs_h: float) -> float:
        weeks = int(t_abs_h // 168.0)
        rem = t_abs_h - weeks * 168.0
        idx = int(rem)
        frac = rem - idx
        deep_per_week = float(deep_cumsum_336[168])
        return weeks * deep_per_week + float(deep_cumsum_336[idx]) + (
            0.0 if active_mask_168[idx] else frac
        )

    deep_h = integral_deep_hours(t_end_h) - integral_deep_hours(t_eff_start_h)
    return max(0.0, deep_h), is_deep_at_ig_on


def compute_hazard_curve_on_grid(
    raw_durs: np.ndarray,
    grid_min: np.ndarray,
    window_min: float,
    smoothing_num: float = 0.15,
    smoothing_den: float = 1.0,
    tail_prob: float = 0.995,
) -> np.ndarray:
    """
    ECDF 配列 `raw_durs`（ソート済み [分]）に対し、離散ステップ配列 `grid_min` 上の
    条件付きハザード P(wake | t, window_min) を一括計算する。
    式: (N(t < D <= t + window_min) + smoothing_num) / (N(D > t) + smoothing_den)
    """
    n = len(raw_durs)
    surv_idx = np.searchsorted(raw_durs, grid_min, side="right")
    n_surv = n - surv_idx
    ret_idx = np.searchsorted(raw_durs, grid_min + window_min, side="right")
    n_ret = ret_idx - surv_idx

    probs = np.full(len(grid_min), tail_prob, dtype=np.float64)
    valid = n_surv > 0
    probs[valid] = np.clip(
        (n_ret[valid] + smoothing_num) / (n_surv[valid] + smoothing_den),
        0.005,
        0.995,
    )
    return probs


def run_strict_simulation(
    train_path: str,
    eval_path: str,
    step_min: float = 5.0,
    window_min: float = 15.0,
    out_guard_min: float = 25.0,
    home_guard_min: float = 0.0,
    thetas: List[float] = None,
    out_dir: str = "outputs",
) -> None:
    if thetas is None:
        thetas = [0.02, 0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.40, 0.50]

    t_start = time.time()
    print(f"Loading train: {train_path}")
    train_ep = load_episodes(train_path)
    print(f"Loading eval : {eval_path}")
    eval_ep = load_episodes(eval_path)
    print(f"Train episodes: {len(train_ep):,} | Eval episodes: {len(eval_ep):,} ({time.time() - t_start:.1f}s)")

    print("Building per-vehicle models (usage slots & 4-level ECDF tables)...")
    slot_active_mask, ecdf_detail, ecdf_poi, ecdf_out, ecdf_home, ecdf_all = build_vehicle_models(train_ep)

    # 車両ごとの deep_cumsum_336（168h 周期の Deep Sleep 累積時間）を事前計算
    default_mask = np.zeros(168, dtype=bool)
    deep_cumsum_map: Dict[str, np.ndarray] = {}
    for vid, mask in slot_active_mask.items():
        deep_flags = (~mask).astype(np.float64)
        c = np.zeros(337, dtype=np.float64)
        c[1:169] = np.cumsum(deep_flags)
        c[169:] = c[168] + np.cumsum(deep_flags)
        deep_cumsum_map[vid] = c
    default_cumsum = np.arange(337, dtype=np.float64)

    # 評価エピソードの突発利用ラベル（比較・段階2集計用。制御判定の未来リークには使わない）
    n_eval = len(eval_ep)
    vids = eval_ep["vehicle_id"].to_numpy()
    groups = eval_ep["data_group"].to_numpy()
    is_home_arr = eval_ep["is_home"].to_numpy()
    is_long_arr = eval_ep["is_long"].to_numpy()
    dur_min_arr = eval_ep["parking_min"].to_numpy(dtype=np.float64)
    off_dow_arr = eval_ep["off_dow"].to_numpy(dtype=np.int32)
    off_hour_arr = eval_ep["off_hour"].to_numpy(dtype=np.int32)
    off_min_in_hour_arr = eval_ep["off_min_in_hour"].to_numpy(dtype=np.float64)
    on_dow_arr = eval_ep["on_dow"].to_numpy(dtype=np.int32)
    on_hour_arr = eval_ep["on_hour"].to_numpy(dtype=np.int32)
    is_offday_arr = eval_ep["is_offday"].to_numpy(dtype=np.int8)
    tb_arr = eval_ep["time_bucket"].to_numpy(dtype=np.int8)
    poi_arr = eval_ep["poi_key"].to_numpy()

    # 突発利用フラグ（過去365日に on_dow, on_hour±1h 実績なし）
    is_spont_arr = np.zeros(n_eval, dtype=bool)
    for i in range(n_eval):
        m = slot_active_mask.get(vids[i])
        if m is None:
            is_spont_arr[i] = True
        else:
            is_spont_arr[i] = not bool(m[on_dow_arr[i] * 24 + on_hour_arr[i]])

    # ------------------------------------------------------------------
    # 1. HOME エピソードの厳密時系列シミュレーション（θに依存しない）
    # ------------------------------------------------------------------
    print("Simulating HOME episodes (strict causal usage-slot control)...")
    home_deep_h = np.zeros(n_eval, dtype=np.float64)
    home_delay = np.zeros(n_eval, dtype=bool)

    home_indices = np.flatnonzero(is_home_arr)
    for idx in home_indices:
        vid = vids[idx]
        m = slot_active_mask.get(vid, default_mask)
        c = deep_cumsum_map.get(vid, default_cumsum)
        s_slot = int(off_dow_arr[idx]) * 24 + int(off_hour_arr[idx])
        dh, delayed = compute_slot_deep_sleep_hours(
            s_slot,
            float(off_min_in_hour_arr[idx]),
            float(dur_min_arr[idx]),
            m,
            c,
            guard_min=home_guard_min,
        )
        home_deep_h[idx] = dh
        home_delay[idx] = delayed

    # ------------------------------------------------------------------
    # 0. 参考ベースライン & 車両別キャリブレーション型ハイブリッド制御（因果・厳密定義）
    #    - HOME_ONLY_SLOT        : HOMEは常用スロット、OUTは常時Sleep（Deep Sleep 0h）
    #    - ALL_SLOT_OUT25        : HOME・OUT(25分超)とも常用スロット（count>=1, ±1h）
    #    - CALIBRATED_BALANCED   : 曜日均一長期ビットマップ (各曜日最低9h, 24h切替)
    #    - CALIBRATED_SAFE_GUARD : 上記 + 学習内時系列検証による不規則車両リスク自動ガード
    #    - CALIBRATED_LONG100    : 曜日均一長期ビットマップ (各曜日最低10h, 12h切替 / 長期7h 100%保証)
    # ------------------------------------------------------------------
    out_slot_deep_h = np.zeros(n_eval, dtype=np.float64)
    out_slot_delay = np.zeros(n_eval, dtype=bool)
    out_indices_all = np.flatnonzero(~is_home_arr)
    for idx in out_indices_all:
        vid = vids[idx]
        m = slot_active_mask.get(vid, default_mask)
        c = deep_cumsum_map.get(vid, default_cumsum)
        s_slot = int(off_dow_arr[idx]) * 24 + int(off_hour_arr[idx])
        dh, delayed = compute_slot_deep_sleep_hours(
            s_slot,
            float(off_min_in_hour_arr[idx]),
            float(dur_min_arr[idx]),
            m,
            c,
            guard_min=out_guard_min,
        )
        out_slot_deep_h[idx] = dh
        out_slot_delay[idx] = delayed

    # 車両別キャリブレーション用統計（すべて train_ep のみから構築）
    tr_vids = train_ep["vehicle_id"].to_numpy()
    tr_home = train_ep["is_home"].to_numpy()
    tr_on_slot = train_ep["on_dow"].to_numpy(dtype=np.int32) * 24 + train_ep["on_hour"].to_numpy(dtype=np.int32)
    tr_ph = train_ep["parking_h"].to_numpy(dtype=np.float64)
    tr_dm = train_ep["parking_min"].to_numpy(dtype=np.float64)

    # 学習内 75% -> 25% 時系列検証による車両別不規則度（検証遅延率）
    cutoff_dt = train_ep["ig_off_time"].quantile(0.75)
    tr_is_early = (train_ep["ig_off_time"] < cutoff_dt).to_numpy()
    early_raw: Dict[str, np.ndarray] = {}
    for vid, s in zip(tr_vids[tr_is_early], tr_on_slot[tr_is_early]):
        a = early_raw.get(vid)
        if a is None:
            a = np.zeros(168, dtype=bool)
            early_raw[vid] = a
        a[s] = True
    early_act = {vid: (b | np.roll(b, 1) | np.roll(b, -1)) for vid, b in early_raw.items()}
    val_tot: Dict[str, int] = {}
    val_miss: Dict[str, int] = {}
    for vid, s, ih, dm in zip(
        tr_vids[~tr_is_early], tr_on_slot[~tr_is_early], tr_home[~tr_is_early], tr_dm[~tr_is_early]
    ):
        val_tot[vid] = val_tot.get(vid, 0) + 1
        if (not ih) and dm <= out_guard_min:
            continue
        em = early_act.get(vid)
        if em is None or not em[s]:
            val_miss[vid] = val_miss.get(vid, 0) + 1
    veh_val_miss_rate = {vid: val_miss.get(vid, 0) / max(1, cnt) * 100.0 for vid, cnt in val_tot.items()}

    all_cnt_168: Dict[str, np.ndarray] = {}
    home_cnt_168: Dict[str, np.ndarray] = {}
    long24_cnt_168: Dict[str, np.ndarray] = {}
    for vid, ih, s, ph in zip(tr_vids, tr_home, tr_on_slot, tr_ph):
        a = all_cnt_168.get(vid)
        if a is None:
            a = np.zeros(168, dtype=np.float64)
            all_cnt_168[vid] = a
        a[s] += 1.0
        if ih:
            hc = home_cnt_168.get(vid)
            if hc is None:
                hc = np.zeros(168, dtype=np.float64)
                home_cnt_168[vid] = hc
            hc[s] += 1.0
        if ph >= 24.0:
            l2 = long24_cnt_168.get(vid)
            if l2 is None:
                l2 = np.zeros(168, dtype=np.float64)
                long24_cnt_168[vid] = l2
            l2[s] += 1.0

    def _smooth_168(arr: np.ndarray) -> np.ndarray:
        return arr + 0.35 * (np.roll(arr, 1) + np.roll(arr, -1)) + 0.05 * (np.roll(arr, 2) + np.roll(arr, -2))

    def _integ_168(t_h: float, mask_168: np.ndarray, cs_169: np.ndarray) -> float:
        w = int(t_h // 168.0)
        rem = t_h - w * 168.0
        idx = int(rem)
        frac = rem - idx
        return w * float(cs_169[168]) + float(cs_169[idx]) + (0.0 if mask_168[idx] else frac)

    def _simulate_calibrated_policy(
        min_daily_long_h: int,
        long_switch_h: float,
        thr_out_off: float,
        thr_norm_off: float,
    ) -> Tuple[np.ndarray, np.ndarray]:
        norm_masks: Dict[str, np.ndarray] = {}
        norm_cs: Dict[str, np.ndarray] = {}
        long_masks: Dict[str, np.ndarray] = {}
        long_cs: Dict[str, np.ndarray] = {}
        veh_mode: Dict[str, int] = {}

        for vid, a in all_cnt_168.items():
            vr = veh_val_miss_rate.get(vid, 0.0)
            if vr >= thr_norm_off:
                veh_mode[vid] = 2
            elif vr >= thr_out_off:
                veh_mode[vid] = 1
            else:
                veh_mode[vid] = 0

            base_m = slot_active_mask.get(vid, default_mask)
            nm = np.ones(168, dtype=bool) if veh_mode[vid] == 2 else base_m.copy()
            nc = np.zeros(169, dtype=np.float64)
            nc[1:] = np.cumsum((~nm).astype(np.float64))
            norm_masks[vid], norm_cs[vid] = nm, nc

            hc = home_cnt_168.get(vid, np.zeros(168))
            l2 = long24_cnt_168.get(vid, np.zeros(168))
            score = 3.0 * _smooth_168(l2) + 2.0 * _smooth_168(hc) + 1.0 * _smooth_168(a)
            lm = base_m.copy()
            for dow in range(7):
                s0, s1 = dow * 24, (dow + 1) * 24
                if int((~lm[s0:s1]).sum()) < min_daily_long_h:
                    order = np.argsort(score[s0:s1], kind="mergesort")
                    new_day = np.ones(24, dtype=bool)
                    new_day[order[:min_daily_long_h]] = False
                    lm[s0:s1] = new_day
            lc = np.zeros(169, dtype=np.float64)
            lc[1:] = np.cumsum((~lm).astype(np.float64))
            long_masks[vid], long_cs[vid] = lm, lc

        res_deep = np.zeros(n_eval, dtype=np.float64)
        res_delay = np.zeros(n_eval, dtype=bool)
        for i in range(n_eval):
            ih = bool(is_home_arr[i])
            d_m = float(dur_min_arr[i])
            guard_m = home_guard_min if ih else out_guard_min
            if d_m <= guard_m:
                continue
            vid = vids[i]
            mode = veh_mode.get(vid, 0)
            t0_h = float(off_dow_arr[i]) * 24.0 + float(off_hour_arr[i]) + float(off_min_in_hour_arr[i]) / 60.0
            d_h = d_m / 60.0
            g_h = guard_m / 60.0
            nm = norm_masks.get(vid, default_mask)
            nc = norm_cs.get(vid, default_cumsum[:169])
            lm = long_masks.get(vid, default_mask)
            lc = long_cs.get(vid, default_cumsum[:169])
            t_s = t0_h + g_h
            t_e = t0_h + d_h
            if d_h <= long_switch_h:
                if mode == 1 and (not ih):
                    continue
                res_deep[i] = max(0.0, _integ_168(t_e, nm, nc) - _integ_168(t_s, nm, nc))
                res_delay[i] = not bool(nm[int(t_e) % 168])
            else:
                t_sw = t0_h + max(g_h, long_switch_h)
                dh1 = 0.0 if (mode == 1 and (not ih)) else max(0.0, _integ_168(t_sw, nm, nc) - _integ_168(t_s, nm, nc))
                dh2 = max(0.0, _integ_168(t_e, lm, lc) - _integ_168(t_sw, lm, lc))
                res_deep[i] = dh1 + dh2
                res_delay[i] = not bool(lm[int(t_e) % 168])
        return res_deep, res_delay

    cal_bal_deep, cal_bal_delay = _simulate_calibrated_policy(9, 24.0, 99.0, 99.0)
    cal_safe_deep, cal_safe_delay = _simulate_calibrated_policy(9, 24.0, 0.8, 1.8)
    cal_l100_deep, cal_l100_delay = _simulate_calibrated_policy(10, 12.0, 99.0, 99.0)

    tr_ep_counts = train_ep.groupby("vehicle_id", sort=False).size().to_dict()
    ev_group_by_vid = eval_ep.groupby("vehicle_id", sort=False)["data_group"].first().to_dict()

    baseline_rows = []
    factor_strat_rows = []
    residual_rows = []

    for b_name, b_deep, b_delay in [
        ("HOME_ONLY_SLOT", home_deep_h, home_delay),
        ("ALL_SLOT_OUT25", home_deep_h + out_slot_deep_h, home_delay | out_slot_delay),
        ("CALIBRATED_BALANCED", cal_bal_deep, cal_bal_delay),
        ("CALIBRATED_SAFE_GUARD", cal_safe_deep, cal_safe_delay),
        ("CALIBRATED_LONG100", cal_l100_deep, cal_l100_delay),
    ]:
        h_mask = is_home_arr
        o_mask = ~is_home_arr
        l_mask = is_long_arr
        n_mask = ~is_long_arr
        c_mask = ~is_spont_arr
        b_df = pd.DataFrame({
            "vehicle_id": vids,
            "deep_h": b_deep,
            "delay": b_delay.astype(np.int8),
            "is_long": l_mask,
            "parking_h": dur_min_arr / 60.0,
            "on_hour": on_hour_arr,
        })
        bg = b_df.groupby("vehicle_id", sort=False)
        v_tot_sleep = bg["deep_h"].sum() / 184.0
        v_tot_miss = bg["delay"].mean() * 100.0
        bgl = b_df[b_df["is_long"]].groupby("vehicle_id", sort=False)
        v_long_sleep = bgl["deep_h"].sum() / (bgl["parking_h"].sum() / 24.0).clip(lower=1.0)
        v_long_miss = bgl["delay"].mean() * 100.0
        bgn = b_df[~b_df["is_long"]].groupby("vehicle_id", sort=False)
        v_norm_sleep = bgn["deep_h"].sum() / 184.0
        v_norm_miss = bgn["delay"].mean() * 100.0
        baseline_rows.append({
            "mode": b_name,
            "total_micro_delay_pct": round(float(b_delay.mean()) * 100.0, 4),
            "home_micro_delay_pct": round(float(b_delay[h_mask].mean()) * 100.0, 4),
            "out_micro_delay_pct": round(float(b_delay[o_mask].mean()) * 100.0, 4),
            "long_micro_delay_pct": round(float(b_delay[l_mask].mean()) * 100.0, 4),
            "norm_micro_delay_pct": round(float(b_delay[n_mask].mean()) * 100.0, 4),
            "total_macro_delay_pct": round(float(v_tot_miss.mean()), 4),
            "norm_macro_delay_pct": round(float(v_norm_miss.mean()), 4),
            "long_macro_delay_pct": round(float(v_long_miss.mean()), 4),
            "total_sleep_h_per_day": round(float(v_tot_sleep.mean()), 3),
            "norm_sleep_h_per_day": round(float(v_norm_sleep.mean()), 3),
            "long_sleep_h_per_day": round(float(v_long_sleep.mean()), 3),
            "total_veh_pass_1_2pct": int((v_tot_miss <= 1.2).sum()),
            "norm_veh_pass_1_2pct": int((v_norm_miss <= 1.2).sum()),
            "long_sleep_pass_7h": int((v_long_sleep >= 7.0).sum()),
            "long_miss_pass_1_2pct": int((v_long_miss <= 1.2).sum()),
            "long_both_pass": int(((v_long_sleep >= 7.0) & (v_long_miss <= 1.2)).sum()),
            "clean_total_delays": int(b_delay[c_mask].sum()),
        })

        # --- 要因①〜③の客観的自動層別と未分類残差の抽出 ---
        # 要因①(ドリフト): 同一時間帯(on_hour)で遅延が評価期間中に 3回以上リピートした車両
        #                 (エピソード単位では同一時間帯の2回目以降の遅延をリピート事象として識別)
        # 要因②(低頻度疎): 年間学習トリップ数 < 700
        # 要因③(長期小分母): 長期駐車発生回数 <= 83 (1回でも1.2%超過) かつ 長期遅延がわずか 1回のみ
        drift_ep_flag = np.zeros(n_eval, dtype=bool)
        veh_f1_drift: Dict[str, bool] = {}
        delayed_df = b_df[b_df["delay"] == 1]
        for vid_d, gd in delayed_df.groupby("vehicle_id", sort=False):
            hr_cnts = gd["on_hour"].value_counts()
            veh_f1_drift[vid_d] = bool((hr_cnts >= 3).any())
            seen_hr: Dict[int, int] = {}
            for row_idx, hr_v in zip(gd.index.to_numpy(), gd["on_hour"].to_numpy()):
                h_int = int(hr_v)
                seen_hr[h_int] = seen_hr.get(h_int, 0) + 1
                if seen_hr[h_int] >= 2:
                    drift_ep_flag[row_idx] = True

        b_df["delay_ex_repeat"] = ((b_df["delay"] == 1) & (~drift_ep_flag)).astype(np.int8)

        fs_veh = []
        for vid_s, gs in b_df.groupby("vehicle_id", sort=False):
            gs_n = gs[~gs["is_long"]]
            gs_l = gs[gs["is_long"]]
            tr_n_v = int(tr_ep_counts.get(vid_s, 0))
            f1 = bool(veh_f1_drift.get(vid_s, False))
            f2 = tr_n_v < 700
            l_n = len(gs_l)
            l_d = int(gs_l["delay"].sum())
            f3 = (l_n > 0) and (l_n <= 83) and (l_d == 1)
            n_rate = float(gs_n["delay"].mean() * 100.0) if len(gs_n) > 0 else 0.0
            n_rate_ex_rep = float(gs_n["delay_ex_repeat"].mean() * 100.0) if len(gs_n) > 0 else 0.0
            l_rate = float(gs_l["delay"].mean() * 100.0) if l_n > 0 else np.nan
            l_rate_ex_rep = float(gs_l["delay_ex_repeat"].mean() * 100.0) if l_n > 0 else np.nan
            fs_veh.append({
                "vehicle_id": vid_s,
                "data_group": ev_group_by_vid.get(vid_s, ""),
                "tr_n": tr_n_v,
                "norm_n": len(gs_n),
                "norm_delays": int(gs_n["delay"].sum()),
                "norm_rate": n_rate,
                "norm_rate_ex_repeat": n_rate_ex_rep,
                "long_n": l_n,
                "long_delays": l_d,
                "long_rate": l_rate,
                "long_rate_ex_repeat": l_rate_ex_rep,
                "f1_drift": f1,
                "f2_sparse": f2,
                "f3_small_denom_1miss": f3,
            })
        fvdf = pd.DataFrame(fs_veh)
        f_hl = fvdf[fvdf["long_n"] > 0]

        norm_ex12 = fvdf[(~fvdf["f1_drift"]) & (~fvdf["f2_sparse"])]
        long_ex3 = f_hl[~f_hl["f3_small_denom_1miss"]]
        long_ex123 = f_hl[(~f_hl["f1_drift"]) & (~f_hl["f2_sparse"]) & (~f_hl["f3_small_denom_1miss"])]

        uncls_norm = norm_ex12[norm_ex12["norm_rate"] > 1.2]
        uncls_long = long_ex123[long_ex123["long_rate"] > 1.2]

        factor_strat_rows.append({
            "mode": b_name,
            "norm_all_pass": int((fvdf["norm_rate"] <= 1.2).sum()),
            "norm_all_total": len(fvdf),
            "norm_all_pass_pct": round(float((fvdf["norm_rate"] <= 1.2).mean() * 100.0), 1),
            "norm_ex_repeat_pass": int((fvdf["norm_rate_ex_repeat"] <= 1.2).sum()),
            "norm_ex_repeat_pass_pct": round(float((fvdf["norm_rate_ex_repeat"] <= 1.2).mean() * 100.0), 1),
            "norm_ex_f1_f2_pass": int((norm_ex12["norm_rate"] <= 1.2).sum()),
            "norm_ex_f1_f2_total": len(norm_ex12),
            "norm_ex_f1_f2_pass_pct": round(float((norm_ex12["norm_rate"] <= 1.2).mean() * 100.0), 1) if len(norm_ex12) > 0 else 0.0,
            "norm_unclassified_fail_cnt": len(uncls_norm),
            "long_all_pass": int((f_hl["long_rate"] <= 1.2).sum()),
            "long_all_total": len(f_hl),
            "long_all_pass_pct": round(float((f_hl["long_rate"] <= 1.2).mean() * 100.0), 1),
            "long_ex_f3_pass": int((long_ex3["long_rate"] <= 1.2).sum()),
            "long_ex_f3_total": len(long_ex3),
            "long_ex_f3_pass_pct": round(float((long_ex3["long_rate"] <= 1.2).mean() * 100.0), 1) if len(long_ex3) > 0 else 0.0,
            "long_ex_f1_f2_f3_pass": int((long_ex123["long_rate"] <= 1.2).sum()),
            "long_ex_f1_f2_f3_total": len(long_ex123),
            "long_ex_f1_f2_f3_pass_pct": round(float((long_ex123["long_rate"] <= 1.2).mean() * 100.0), 1) if len(long_ex123) > 0 else 0.0,
            "long_unclassified_fail_cnt": len(uncls_long),
        })

        for _, r_u in uncls_norm.sort_values("norm_rate", ascending=False).iterrows():
            residual_rows.append({
                "mode": b_name,
                "category": "normal",
                "vehicle_id": r_u["vehicle_id"],
                "data_group": r_u["data_group"],
                "train_episodes": int(r_u["tr_n"]),
                "eval_episodes": int(r_u["norm_n"]),
                "delays": int(r_u["norm_delays"]),
                "delay_rate_pct": round(float(r_u["norm_rate"]), 3),
                "delay_rate_ex_repeat_pct": round(float(r_u["norm_rate_ex_repeat"]), 3),
            })
        for _, r_u in uncls_long.sort_values("long_rate", ascending=False).iterrows():
            residual_rows.append({
                "mode": b_name,
                "category": "long",
                "vehicle_id": r_u["vehicle_id"],
                "data_group": r_u["data_group"],
                "train_episodes": int(r_u["tr_n"]),
                "eval_episodes": int(r_u["long_n"]),
                "delays": int(r_u["long_delays"]),
                "delay_rate_pct": round(float(r_u["long_rate"]), 3),
                "delay_rate_ex_repeat_pct": round(float(r_u["long_rate_ex_repeat"]), 3),
            })

    # ------------------------------------------------------------------
    # 2. OUT エピソードの厳密時系列シミュレーション（複数 θ を一括評価）
    #    - t <= out_guard_min (25分): Sleep 維持
    #    - 25分 < t <= 1440分 (24h): ECDF P(wake | t, window_min) vs θ
    #    - t > 1440分 (24h超の長期外出放置): 常用スロット制御へシームレス移行
    # ------------------------------------------------------------------
    print(f"Simulating OUT episodes (step={step_min}m, window={window_min}m, guard={out_guard_min}m, thetas={thetas})...")
    max_ecdf_horizon_min = 1440.0  # 24h までは ECDF、24h 超は常用スロットへ移行
    n_grid = int(max_ecdf_horizon_min // step_min)  # 288 steps (step=5m)
    grid_min = np.arange(n_grid, dtype=np.float64) * step_min
    guard_steps = int(np.ceil(out_guard_min / step_min))

    # 4段階フォールバックで各 OUT エピソードの参照 ECDF キーを解決
    out_indices = np.flatnonzero(~is_home_arr)
    table_cache: Dict[Tuple, np.ndarray] = {}
    ep_table_keys: List[Optional[Tuple]] = [None] * len(out_indices)
    fallback_counts = {1: 0, 2: 0, 3: 0, 4: 0, 0: 0}

    for pos, idx in enumerate(out_indices):
        vid = vids[idx]
        pk = poi_arr[idx]
        od = int(is_offday_arr[idx])
        tb = int(tb_arr[idx])

        k1 = (vid, pk, od, tb)
        if k1 in ecdf_detail:
            ck = (1, k1)
            fallback_counts[1] += 1
            if ck not in table_cache:
                table_cache[ck] = compute_hazard_curve_on_grid(ecdf_detail[k1], grid_min, window_min)
            ep_table_keys[pos] = ck
            continue

        k2 = (vid, pk)
        if k2 in ecdf_poi:
            ck = (2, k2)
            fallback_counts[2] += 1
            if ck not in table_cache:
                table_cache[ck] = compute_hazard_curve_on_grid(ecdf_poi[k2], grid_min, window_min)
            ep_table_keys[pos] = ck
            continue

        if vid in ecdf_out and len(ecdf_out[vid]) >= 3:
            ck = (3, vid)
            fallback_counts[3] += 1
            if ck not in table_cache:
                table_cache[ck] = compute_hazard_curve_on_grid(ecdf_out[vid], grid_min, window_min)
            ep_table_keys[pos] = ck
            continue

        if vid in ecdf_all and len(ecdf_all[vid]) >= 3:
            ck = (4, vid)
            fallback_counts[4] += 1
            if ck not in table_cache:
                table_cache[ck] = compute_hazard_curve_on_grid(ecdf_all[vid], grid_min, window_min)
            ep_table_keys[pos] = ck
            continue

        fallback_counts[0] += 1
        ep_table_keys[pos] = None

    print(
        f"OUT ECDF fallback distribution: "
        f"L1(detail)={fallback_counts[1]:,}, L2(poi)={fallback_counts[2]:,}, "
        f"L3(out)={fallback_counts[3]:,}, L4(all)={fallback_counts[4]:,}, none={fallback_counts[0]:,} "
        f"| unique ECDF curves={len(table_cache):,}"
    )

    # 24h 超の OUT エピソード分だけ常用スロットの追加 Deep Sleep 時間と終了瞬間状態を事前計算
    out_over24_deep_h = np.zeros(len(out_indices), dtype=np.float64)
    out_over24_delay = np.zeros(len(out_indices), dtype=bool)
    out_is_over24 = dur_min_arr[out_indices] > max_ecdf_horizon_min

    for pos in np.flatnonzero(out_is_over24):
        idx = out_indices[pos]
        vid = vids[idx]
        m = slot_active_mask.get(vid, default_mask)
        c = deep_cumsum_map.get(vid, default_cumsum)
        s_slot = int(off_dow_arr[idx]) * 24 + int(off_hour_arr[idx])
        dh_tail, delayed_tail = compute_slot_deep_sleep_hours(
            s_slot,
            float(off_min_in_hour_arr[idx]),
            float(dur_min_arr[idx]),
            m,
            c,
            guard_min=max_ecdf_horizon_min,
        )
        out_over24_deep_h[pos] = dh_tail
        out_over24_delay[pos] = delayed_tail

    # 各 θ に対してシミュレーション集計を実行
    eval_days = 184.0
    summary_rows = []
    best_theta_veh_df: Optional[pd.DataFrame] = None
    best_theta_val: Optional[float] = None

    # 車両メタ（1,000台）
    veh_ids_unique = pd.unique(vids)
    # 評価期間の車両ごとのエピソードマスクを事前にまとめるため groupby 用インデックス
    veh_to_indices: Dict[str, np.ndarray] = {}
    for vid, g in eval_ep.groupby("vehicle_id", sort=False):
        veh_to_indices[vid] = g.index.to_numpy()
    veh_group_map = eval_ep.groupby("vehicle_id", sort=False)["data_group"].first().to_dict()

    for theta in thetas:
        # キャッシュ済みハザード曲線から「Deep Sleep 状態フラグ配列 & 累積 Deep Sleep 分配列」を作成
        deep_state_cache: Dict[Tuple, Tuple[np.ndarray, np.ndarray]] = {}
        for ck, probs in table_cache.items():
            # P(wake) < theta -> Deep Sleep (True), ただし t <= out_guard_min は False (Sleep維持)
            is_deep = probs < theta
            is_deep[:guard_steps] = False
            # ステップ k の開始時点までの累積 Deep Sleep 時間 [min]
            cum_deep_min = np.zeros(n_grid + 1, dtype=np.float64)
            cum_deep_min[1:] = np.cumsum(is_deep.astype(np.float64)) * step_min
            deep_state_cache[ck] = (is_deep, cum_deep_min)

        deep_h_all = home_deep_h.copy()
        delay_all = home_delay.copy()

        # OUT エピソードの評価
        for pos, idx in enumerate(out_indices):
            d_min = float(dur_min_arr[idx])
            if d_min <= out_guard_min:
                deep_h_all[idx] = 0.0
                delay_all[idx] = False
                continue

            ck = ep_table_keys[pos]
            if ck is None:
                # 履歴なし -> 安全側 Sleep
                deep_h_all[idx] = 0.0
                delay_all[idx] = False
                continue

            is_deep_arr, cum_deep_min = deep_state_cache[ck]
            if not out_is_over24[pos]:
                # [0, d_min) を ECDF ステップで厳密積分
                k = int(d_min // step_min)
                if k >= n_grid:
                    k = n_grid - 1
                    rem = d_min - k * step_min
                else:
                    rem = d_min - k * step_min
                deep_min_ep = float(cum_deep_min[k]) + (rem if is_deep_arr[k] else 0.0)
                deep_h_all[idx] = deep_min_ep / 60.0
                delay_all[idx] = bool(is_deep_arr[k])
            else:
                # 最初の 24h は ECDF、24h 超は常用スロット制御
                deep_min_24h = float(cum_deep_min[n_grid])
                deep_h_all[idx] = deep_min_24h / 60.0 + float(out_over24_deep_h[pos])
                delay_all[idx] = bool(out_over24_delay[pos])

        # 全体・HOME・OUT・長期・通常のマイクロ平均（総遅延 ÷ 総IG-ON）
        total_delay_cnt = int(delay_all.sum())
        total_micro_rate = total_delay_cnt / n_eval * 100.0

        home_mask = is_home_arr
        out_mask = ~is_home_arr
        long_mask = is_long_arr
        norm_mask = ~is_long_arr

        home_micro_rate = float(delay_all[home_mask].sum()) / int(home_mask.sum()) * 100.0
        out_micro_rate = float(delay_all[out_mask].sum()) / int(out_mask.sum()) * 100.0
        long_micro_rate = float(delay_all[long_mask].sum()) / int(long_mask.sum()) * 100.0
        norm_micro_rate = float(delay_all[norm_mask].sum()) / int(norm_mask.sum()) * 100.0

        # 突発除外（段階2）での遅延件数
        clean_mask = ~is_spont_arr
        clean_total_delays = int(delay_all[clean_mask].sum())
        clean_home_delays = int(delay_all[clean_mask & home_mask].sum())
        clean_out_delays = int(delay_all[clean_mask & out_mask].sum())

        # 車両単位メトリクス集計
        veh_rows = []
        for vid in veh_ids_unique:
            idxs = veh_to_indices[vid]
            d_v = delay_all[idxs]
            s_v = deep_h_all[idxs]
            l_v = is_long_arr[idxs]
            h_v = is_home_arr[idxs]
            p_v = dur_min_arr[idxs] / 60.0
            sp_v = is_spont_arr[idxs]

            n_tot = len(idxs)
            tot_miss_rate = float(d_v.sum()) / n_tot * 100.0
            tot_sleep_day = float(s_v.sum()) / eval_days

            # 長期駐車
            n_long = int(l_v.sum())
            if n_long > 0:
                long_days = float(p_v[l_v].sum()) / 24.0
                long_sleep_day = float(s_v[l_v].sum()) / max(1.0, long_days)
                long_miss_rate = float(d_v[l_v].sum()) / n_long * 100.0
                long_clean_miss = int(d_v[l_v & (~sp_v)].sum())
            else:
                long_sleep_day = np.nan
                long_miss_rate = np.nan
                long_clean_miss = 0

            # 通常駐車
            n_norm = n_tot - n_long
            norm_miss_rate = float(d_v[~l_v].sum()) / max(1, n_norm) * 100.0
            norm_sleep_day = float(s_v[~l_v].sum()) / eval_days

            # HOME / OUT 別
            n_home = int(h_v.sum())
            n_out = n_tot - n_home
            home_miss_rate = float(d_v[h_v].sum()) / max(1, n_home) * 100.0
            out_miss_rate = float(d_v[~h_v].sum()) / max(1, n_out) * 100.0

            veh_rows.append(
                {
                    "vehicle_id": vid,
                    "data_group": veh_group_map[vid],
                    "total_episodes": n_tot,
                    "long_episodes": n_long,
                    "norm_episodes": n_norm,
                    "home_episodes": n_home,
                    "out_episodes": n_out,
                    "total_delays": int(d_v.sum()),
                    "total_miss_rate": tot_miss_rate,
                    "total_sleep_per_day": tot_sleep_day,
                    "long_sleep_per_day": long_sleep_day,
                    "long_miss_rate": long_miss_rate,
                    "long_clean_delays": long_clean_miss,
                    "norm_sleep_per_day": norm_sleep_day,
                    "norm_miss_rate": norm_miss_rate,
                    "home_miss_rate": home_miss_rate,
                    "out_miss_rate": out_miss_rate,
                    "total_clean_delays": int(d_v[~sp_v].sum()),
                }
            )

        vdf = pd.DataFrame(veh_rows)
        has_long = vdf[vdf["long_episodes"] > 0]

        tot_veh_pass = int((vdf["total_miss_rate"] <= 1.2).sum())
        norm_veh_pass = int((vdf["norm_miss_rate"] <= 1.2).sum())
        long_sleep_pass = int((has_long["long_sleep_per_day"] >= 7.0).sum())
        long_miss_pass = int((has_long["long_miss_rate"] <= 1.2).sum())
        long_both_pass = int(
            ((has_long["long_sleep_per_day"] >= 7.0) & (has_long["long_miss_rate"] <= 1.2)).sum()
        )

        row_summary = {
            "theta": theta,
            "total_micro_delay_pct": round(total_micro_rate, 4),
            "home_micro_delay_pct": round(home_micro_rate, 4),
            "out_micro_delay_pct": round(out_micro_rate, 4),
            "long_micro_delay_pct": round(long_micro_rate, 4),
            "norm_micro_delay_pct": round(norm_micro_rate, 4),
            "total_macro_delay_pct": round(float(vdf["total_miss_rate"].mean()), 4),
            "norm_macro_delay_pct": round(float(vdf["norm_miss_rate"].mean()), 4),
            "long_macro_delay_pct": round(float(has_long["long_miss_rate"].mean()), 4),
            "total_sleep_h_per_day": round(float(vdf["total_sleep_per_day"].mean()), 3),
            "norm_sleep_h_per_day": round(float(vdf["norm_sleep_per_day"].mean()), 3),
            "long_sleep_h_per_day": round(float(has_long["long_sleep_per_day"].mean()), 3),
            "total_veh_pass_1_2pct": tot_veh_pass,
            "norm_veh_pass_1_2pct": norm_veh_pass,
            "long_sleep_pass_7h": long_sleep_pass,
            "long_miss_pass_1_2pct": long_miss_pass,
            "long_both_pass": long_both_pass,
            "clean_total_delays": clean_total_delays,
            "clean_home_delays": clean_home_delays,
            "clean_out_delays": clean_out_delays,
        }
        summary_rows.append(row_summary)

        # 代表点（マイクロ遅延率 <= 1.2% の中で最大省電力、または最小遅延の θ）を保存
        if total_micro_rate <= 1.2:
            if best_theta_veh_df is None or row_summary["total_sleep_h_per_day"] > max(
                r["total_sleep_h_per_day"] for r in summary_rows[:-1] if r["total_micro_delay_pct"] <= 1.2
            ) if any(r["total_micro_delay_pct"] <= 1.2 for r in summary_rows[:-1]) else True:
                best_theta_veh_df = vdf
                best_theta_val = theta

    sdf = pd.DataFrame(summary_rows)
    bdf = pd.DataFrame(baseline_rows)
    fsdf = pd.DataFrame(factor_strat_rows)
    resdf = pd.DataFrame(residual_rows)
    os.makedirs(out_dir, exist_ok=True)
    sweep_csv = os.path.join(out_dir, "strict_unlock_delay_theta_sweep.csv")
    base_csv = os.path.join(out_dir, "strict_unlock_delay_baselines.csv")
    strat_csv = os.path.join(out_dir, "strict_unlock_delay_factor_stratification.csv")
    resid_csv = os.path.join(out_dir, "strict_unlock_delay_unclassified_residuals.csv")
    sdf.to_csv(sweep_csv, index=False)
    bdf.to_csv(base_csv, index=False)
    fsdf.to_csv(strat_csv, index=False)
    resdf.to_csv(resid_csv, index=False)

    if best_theta_veh_df is None:
        best_theta_val = thetas[0]
    else:
        veh_csv = os.path.join(out_dir, f"strict_unlock_delay_vehicles_theta_{best_theta_val:.2f}.csv")
        best_theta_veh_df.to_csv(veh_csv, index=False)

    print("\n=======================================================================================")
    print(" 厳密時系列シミュレーション結果（定義: Deep Sleep中IG-ON回数 ÷ 全IG-ON回数）")
    print(f" 設定: step={step_min}分, 先読み窓Δt={window_min}分, OUTガード={out_guard_min}分, HOMEガード={home_guard_min}分")
    print("=======================================================================================")
    print("\n--- [A] 常用スロット因果ベースライン & 車両別キャリブレーション ---")
    print(
        bdf[
            [
                "mode",
                "total_micro_delay_pct",
                "home_micro_delay_pct",
                "out_micro_delay_pct",
                "total_sleep_h_per_day",
                "long_sleep_h_per_day",
                "total_veh_pass_1_2pct",
                "long_sleep_pass_7h",
                "long_both_pass",
                "clean_total_delays",
            ]
        ].to_string(index=False)
    )
    print("\n--- [B] 全体（生実績） vs 要因①〜③層別・除外 ＆ 未分類残差（今後の洗い出し対象） ---")
    print(
        fsdf[
            [
                "mode",
                "norm_all_pass_pct",
                "norm_ex_repeat_pass_pct",
                "norm_ex_f1_f2_pass_pct",
                "norm_unclassified_fail_cnt",
                "long_all_pass_pct",
                "long_ex_f3_pass_pct",
                "long_ex_f1_f2_f3_pass_pct",
                "long_unclassified_fail_cnt",
            ]
        ].to_string(index=False)
    )
    print("\n--- [C] HOME=常用スロット / OUT=ECDF (θスイープ) ---")
    cols_show = [
        "theta",
        "total_micro_delay_pct",
        "home_micro_delay_pct",
        "out_micro_delay_pct",
        "total_sleep_h_per_day",
        "long_sleep_h_per_day",
        "total_veh_pass_1_2pct",
        "long_both_pass",
        "clean_home_delays",
        "clean_out_delays",
    ]
    print(sdf[cols_show].to_string(index=False))
    print(f"\nSaved sweep CSV         : {sweep_csv}")
    print(f"Saved baseline CSV      : {base_csv}")
    print(f"Saved stratification CSV: {strat_csv}")
    print(f"Saved residuals CSV     : {resid_csv}")
    if best_theta_veh_df is not None:
        print(f"Best theta (micro delay <= 1.2%, max sleep): theta={best_theta_val:.2f}")
        print(f"Saved vehicle CSV: {veh_csv}")
    print(f"Total elapsed: {time.time() - t_start:.1f}s")


def main() -> None:
    parser = argparse.ArgumentParser(description="Strict causal time-step simulation for unlock delay rate")
    parser.add_argument("--train", default="data/syn548_profile_v4_train.csv.gz")
    parser.add_argument("--eval", default="data/syn548_profile_v4_eval.csv.gz")
    parser.add_argument("--step-min", type=float, default=5.0)
    parser.add_argument("--window-min", type=float, default=15.0)
    parser.add_argument("--out-guard-min", type=float, default=25.0)
    parser.add_argument("--home-guard-min", type=float, default=0.0)
    parser.add_argument("--out-dir", default="outputs")
    args = parser.parse_args()

    run_strict_simulation(
        train_path=args.train,
        eval_path=args.eval,
        step_min=args.step_min,
        window_min=args.window_min,
        out_guard_min=args.out_guard_min,
        home_guard_min=args.home_guard_min,
        out_dir=args.out_dir,
    )


if __name__ == "__main__":
    main()
