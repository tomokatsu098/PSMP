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
    # 0. 参考ベースライン（因果・厳密定義）:
    #    - HOME_ONLY_SLOT: HOMEは常用スロット、OUTは常時Sleep（Deep Sleep 0h）
    #    - ALL_SLOT_OUT25: HOME・OUT(25分超)とも常用スロット（count>=1, ±1h）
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

    baseline_rows = []
    for b_name, b_deep, b_delay in [
        ("HOME_ONLY_SLOT", home_deep_h, home_delay),
        ("ALL_SLOT_OUT25", home_deep_h + out_slot_deep_h, home_delay | out_slot_delay),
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
    os.makedirs(out_dir, exist_ok=True)
    sweep_csv = os.path.join(out_dir, "strict_unlock_delay_theta_sweep.csv")
    base_csv = os.path.join(out_dir, "strict_unlock_delay_baselines.csv")
    sdf.to_csv(sweep_csv, index=False)
    bdf.to_csv(base_csv, index=False)

    if best_theta_veh_df is None:
        best_theta_val = thetas[0]
    else:
        veh_csv = os.path.join(out_dir, f"strict_unlock_delay_vehicles_theta_{best_theta_val:.2f}.csv")
        best_theta_veh_df.to_csv(veh_csv, index=False)

    print("\n=======================================================================================")
    print(" 厳密時系列シミュレーション結果（定義: Deep Sleep中IG-ON回数 ÷ 全IG-ON回数）")
    print(f" 設定: step={step_min}分, 先読み窓Δt={window_min}分, OUTガード={out_guard_min}分, HOMEガード={home_guard_min}分")
    print("=======================================================================================")
    print("\n--- [A] 常用スロット因果ベースライン ---")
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
    print("\n--- [B] HOME=常用スロット / OUT=ECDF (θスイープ) ---")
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
    print(f"\nSaved sweep CSV   : {sweep_csv}")
    print(f"Saved baseline CSV: {base_csv}")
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
