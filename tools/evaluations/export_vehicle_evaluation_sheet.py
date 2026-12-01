#!/usr/bin/env python3
"""
PSMP 車両別厳密評価 & Excel スプレッドシート出力ツール
(`tools/evaluations/export_vehicle_evaluation_sheet.py`)

単体車両〜複数車両〜全 1,000 台を指定して、委託元指定の厳密定義
  - 解錠遅延率 = Deep Sleep 中の IG-ON 回数 ÷ 全 IG-ON 回数
  - 省電力時間 = Deep Sleep 状態の正味滞在時間（Sleep 待受は除外）
  - 未来情報リークなしの完全因果時系列評価
を実行し、見やすい複数シート構成の Excel スプレッドシート (.xlsx) に出力する。

使用例:
  # 全 1,000 台を評価して Excel 出力
  .venv/bin/python tools/evaluations/export_vehicle_evaluation_sheet.py

  # 単体車両を指定して評価（遅延エピソード明細シート付き）
  .venv/bin/python tools/evaluations/export_vehicle_evaluation_sheet.py -v A00001 -o outputs/eval_A00001.xlsx

  # 複数車両を指定（スペース区切り・カンマ区切り両対応）
  .venv/bin/python tools/evaluations/export_vehicle_evaluation_sheet.py -v B00633 A00035,B00533 -o outputs/eval_selected.xlsx

  # 制御モード指定（既定: CALIBRATED_BALANCED）
  .venv/bin/python tools/evaluations/export_vehicle_evaluation_sheet.py --mode ALL_SLOT_OUT25
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

# リポジトリルートをパスに追加（直接実行対応）
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from tools.evaluations.evaluate_strict_unlock_delay import (
    compute_slot_deep_sleep_hours,
    load_episodes,
)

AVAILABLE_MODES = (
    "ALL_SLOT_OUT25",
    "HOME_ONLY_SLOT",
    "CALIBRATED_BALANCED",
    "CALIBRATED_SAFE_GUARD",
    "CALIBRATED_LONG100",
)

MODE_DESCRIPTIONS = {
    "ALL_SLOT_OUT25": "全常用スロット (HOME・OUT25分超 / count>=1, ±1h / 段階2=0件優先)",
    "HOME_ONLY_SLOT": "HOMEのみ常用スロット (OUTは常時Sleep / 最小遅延)",
    "CALIBRATED_BALANCED": "車両別曜日均一長期ビットマップ (各曜日最低9h・24h切替 / バランス型)",
    "CALIBRATED_SAFE_GUARD": "上記 + 学習内75/25検証リスク自動ガード (通常遅延抑制強化)",
    "CALIBRATED_LONG100": "車両別曜日均一長期ビットマップ (各曜日最低10h・12h切替 / 長期7h 100%保証)",
}


def parse_vehicle_ids(
    vehicles_args: Optional[Sequence[str]],
    vehicles_file: Optional[str],
) -> Optional[List[str]]:
    """コマンドライン引数およびファイルから車両 ID リストを正規化する"""
    ids: List[str] = []
    if vehicles_args:
        for token in vehicles_args:
            for part in token.split(","):
                v = part.strip()
                if v:
                    ids.append(v)
    if vehicles_file:
        with open(vehicles_file, "r", encoding="utf-8") as f:
            for line in f:
                v = line.strip()
                if v and not v.startswith("#"):
                    for part in v.split(","):
                        p = part.strip()
                        if p:
                            ids.append(p)
    if not ids:
        return None
    # 順序を保って重複排除
    seen = set()
    unique_ids = []
    for v in ids:
        if v not in seen:
            seen.add(v)
            unique_ids.append(v)
    return unique_ids


def _smooth_168(arr: np.ndarray) -> np.ndarray:
    return arr + 0.35 * (np.roll(arr, 1) + np.roll(arr, -1)) + 0.05 * (np.roll(arr, 2) + np.roll(arr, -2))


def _integ_168(t_h: float, mask_168: np.ndarray, cs_169: np.ndarray) -> float:
    w = int(t_h // 168.0)
    rem = t_h - w * 168.0
    idx = int(rem)
    frac = rem - idx
    return w * float(cs_169[168]) + float(cs_169[idx]) + (0.0 if mask_168[idx] else frac)


def evaluate_vehicles(
    train_ep: pd.DataFrame,
    eval_ep: pd.DataFrame,
    target_vehicles: Optional[List[str]] = None,
    group_filter: Optional[str] = None,
    out_guard_min: float = 25.0,
    home_guard_min: float = 0.0,
    eval_days: float = 184.0,
) -> Tuple[Dict[str, pd.DataFrame], Dict[str, pd.DataFrame], pd.DataFrame, List[str]]:
    """
    指定車両（または全車）に対して全 5 モードの厳密時系列評価を実施する。

    Returns:
      per_mode_veh_dfs: mode -> 車両単位の詳細 DataFrame
      per_mode_ep_dfs : mode -> 評価エピソード結果 DataFrame（遅延明細抽出用）
      mode_summary_df : 全 5 モードの横断サマリー DataFrame
      selected_vids   : 実際に評価された車両 ID リスト
    """
    all_eval_vids = pd.unique(eval_ep["vehicle_id"]).tolist()

    if group_filter:
        grp_vids = set(eval_ep.loc[eval_ep["data_group"] == group_filter, "vehicle_id"].unique())
        all_eval_vids = [v for v in all_eval_vids if v in grp_vids]

    if target_vehicles is not None:
        eval_vid_set = set(all_eval_vids)
        missing = [v for v in target_vehicles if v not in eval_vid_set]
        if missing:
            raise ValueError(f"指定された車両IDが評価データに存在しません: {missing}")
        selected_vids = target_vehicles
    else:
        selected_vids = all_eval_vids

    selected_set = set(selected_vids)
    tr_sub = train_ep[train_ep["vehicle_id"].isin(selected_set)].reset_index(drop=True)
    ev_sub = eval_ep[eval_ep["vehicle_id"].isin(selected_set)].reset_index(drop=True)

    # ------------------------------------------------------------------
    # 学習データのみから車両別モデルを構築（未来情報ゼロ）
    # ------------------------------------------------------------------
    tr_vids = tr_sub["vehicle_id"].to_numpy()
    tr_home = tr_sub["is_home"].to_numpy()
    tr_on_dow = tr_sub["on_dow"].to_numpy(dtype=np.int32)
    tr_on_hr = tr_sub["on_hour"].to_numpy(dtype=np.int32)
    tr_on_slot = tr_on_dow * 24 + tr_on_hr
    tr_ph = tr_sub["parking_h"].to_numpy(dtype=np.float64)
    tr_dm = tr_sub["parking_min"].to_numpy(dtype=np.float64)

    # 全履歴 ±1h 常用スロット
    slot_active_mask: Dict[str, np.ndarray] = {}
    raw_mask_7x24: Dict[str, np.ndarray] = {}
    all_cnt_168: Dict[str, np.ndarray] = {}
    home_cnt_168: Dict[str, np.ndarray] = {}
    long24_cnt_168: Dict[str, np.ndarray] = {}

    for vid, ih, d, h, s, ph in zip(tr_vids, tr_home, tr_on_dow, tr_on_hr, tr_on_slot, tr_ph):
        rm = raw_mask_7x24.get(vid)
        if rm is None:
            rm = np.zeros((7, 24), dtype=bool)
            raw_mask_7x24[vid] = rm
        rm[d, (h - 1) % 24] = True
        rm[d, h] = True
        rm[d, (h + 1) % 24] = True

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

    deep_cumsum_map: Dict[str, np.ndarray] = {}
    for vid, rm in raw_mask_7x24.items():
        m168 = rm.reshape(168)
        slot_active_mask[vid] = m168
        df = (~m168).astype(np.float64)
        c = np.zeros(337, dtype=np.float64)
        c[1:169] = np.cumsum(df)
        c[169:] = c[168] + np.cumsum(df)
        deep_cumsum_map[vid] = c

    default_mask = np.zeros(168, dtype=bool)
    default_cumsum = np.arange(337, dtype=np.float64)

    # 学習内 75% -> 25% 時系列検証（車両ごとの検証遅延率）
    # 全車共通のカットオフ基準を使うため train_ep 全体の 75% 点を使用
    cutoff_dt = train_ep["ig_off_time"].quantile(0.75)
    tr_is_early = (tr_sub["ig_off_time"] < cutoff_dt).to_numpy()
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
    tr_ep_counts = tr_sub.groupby("vehicle_id", sort=False).size().to_dict()

    # 評価データ配列
    n_eval = len(ev_sub)
    vids = ev_sub["vehicle_id"].to_numpy()
    is_home_arr = ev_sub["is_home"].to_numpy()
    is_long_arr = ev_sub["is_long"].to_numpy()
    dur_min_arr = ev_sub["parking_min"].to_numpy(dtype=np.float64)
    off_dow_arr = ev_sub["off_dow"].to_numpy(dtype=np.int32)
    off_hour_arr = ev_sub["off_hour"].to_numpy(dtype=np.int32)
    off_min_arr = ev_sub["off_min_in_hour"].to_numpy(dtype=np.float64)
    on_dow_arr = ev_sub["on_dow"].to_numpy(dtype=np.int32)
    on_hour_arr = ev_sub["on_hour"].to_numpy(dtype=np.int32)

    is_spont_arr = np.zeros(n_eval, dtype=bool)
    for i in range(n_eval):
        m = slot_active_mask.get(vids[i])
        is_spont_arr[i] = True if m is None else (not bool(m[on_dow_arr[i] * 24 + on_hour_arr[i]]))

    # --- 1) HOME_ONLY_SLOT & ALL_SLOT_OUT25 ---
    home_deep = np.zeros(n_eval, dtype=np.float64)
    home_delay = np.zeros(n_eval, dtype=bool)
    out_deep = np.zeros(n_eval, dtype=np.float64)
    out_delay = np.zeros(n_eval, dtype=bool)

    for i in range(n_eval):
        vid = vids[i]
        m = slot_active_mask.get(vid, default_mask)
        c = deep_cumsum_map.get(vid, default_cumsum)
        s_slot = int(off_dow_arr[i]) * 24 + int(off_hour_arr[i])
        if is_home_arr[i]:
            dh, dl = compute_slot_deep_sleep_hours(
                s_slot, float(off_min_arr[i]), float(dur_min_arr[i]), m, c, guard_min=home_guard_min
            )
            home_deep[i] = dh
            home_delay[i] = dl
        else:
            dh, dl = compute_slot_deep_sleep_hours(
                s_slot, float(off_min_arr[i]), float(dur_min_arr[i]), m, c, guard_min=out_guard_min
            )
            out_deep[i] = dh
            out_delay[i] = dl

    # --- 2) CALIBRATED 系 3 モード ---
    def _run_calibrated(
        min_daily_long_h: int, long_switch_h: float, thr_out_off: float, thr_norm_off: float
    ) -> Tuple[np.ndarray, np.ndarray]:
        norm_masks: Dict[str, np.ndarray] = {}
        norm_cs: Dict[str, np.ndarray] = {}
        long_masks: Dict[str, np.ndarray] = {}
        long_cs: Dict[str, np.ndarray] = {}
        veh_mode: Dict[str, int] = {}

        for vid in selected_vids:
            a = all_cnt_168.get(vid, np.zeros(168))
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

        r_deep = np.zeros(n_eval, dtype=np.float64)
        r_delay = np.zeros(n_eval, dtype=bool)
        for i in range(n_eval):
            ih = bool(is_home_arr[i])
            d_m = float(dur_min_arr[i])
            guard_m = home_guard_min if ih else out_guard_min
            if d_m <= guard_m:
                continue
            vid = vids[i]
            mode = veh_mode.get(vid, 0)
            t0_h = float(off_dow_arr[i]) * 24.0 + float(off_hour_arr[i]) + float(off_min_arr[i]) / 60.0
            d_h = d_m / 60.0
            g_h = guard_m / 60.0
            nm, nc = norm_masks[vid], norm_cs[vid]
            lm, lc = long_masks[vid], long_cs[vid]
            t_s = t0_h + g_h
            t_e = t0_h + d_h
            if d_h <= long_switch_h:
                if mode == 1 and (not ih):
                    continue
                r_deep[i] = max(0.0, _integ_168(t_e, nm, nc) - _integ_168(t_s, nm, nc))
                r_delay[i] = not bool(nm[int(t_e) % 168])
            else:
                t_sw = t0_h + max(g_h, long_switch_h)
                dh1 = 0.0 if (mode == 1 and (not ih)) else max(0.0, _integ_168(t_sw, nm, nc) - _integ_168(t_s, nm, nc))
                dh2 = max(0.0, _integ_168(t_e, lm, lc) - _integ_168(t_sw, lm, lc))
                r_deep[i] = dh1 + dh2
                r_delay[i] = not bool(lm[int(t_e) % 168])
        return r_deep, r_delay

    cal_bal_d, cal_bal_l = _run_calibrated(9, 24.0, 99.0, 99.0)
    cal_safe_d, cal_safe_l = _run_calibrated(9, 24.0, 0.8, 1.8)
    cal_l100_d, cal_l100_l = _run_calibrated(10, 12.0, 99.0, 99.0)

    mode_results = {
        "ALL_SLOT_OUT25": (home_deep + out_deep, home_delay | out_delay),
        "HOME_ONLY_SLOT": (home_deep, home_delay),
        "CALIBRATED_BALANCED": (cal_bal_d, cal_bal_l),
        "CALIBRATED_SAFE_GUARD": (cal_safe_d, cal_safe_l),
        "CALIBRATED_LONG100": (cal_l100_d, cal_l100_l),
    }

    ev_group_map = ev_sub.groupby("vehicle_id", sort=False)["data_group"].first().to_dict()
    per_mode_veh_dfs: Dict[str, pd.DataFrame] = {}
    per_mode_ep_dfs: Dict[str, pd.DataFrame] = {}
    mode_summary_rows = []

    for m_name in AVAILABLE_MODES:
        m_deep, m_delay = mode_results[m_name]

        ep_df = ev_sub[
            [
                "vehicle_id",
                "data_group",
                "ig_off_time",
                "next_on",
                "location_at_ig_off",
                "parking_h",
                "is_home",
                "is_long",
                "on_dow",
                "on_hour",
            ]
        ].copy()
        ep_df["deep_sleep_h"] = m_deep
        ep_df["is_delay"] = m_delay
        ep_df["is_spontaneous"] = is_spont_arr

        # 要因①: 同一時間帯 3 回以上リピート（エピソード単位では 2 回目以降をリピート扱い）
        repeat_flag = np.zeros(n_eval, dtype=bool)
        veh_f1: Dict[str, bool] = {}
        for vid_d, gd in ep_df[ep_df["is_delay"]].groupby("vehicle_id", sort=False):
            hr_cnts = gd["on_hour"].value_counts()
            veh_f1[vid_d] = bool((hr_cnts >= 3).any())
            seen_hr: Dict[int, int] = {}
            for r_idx, hr_v in zip(gd.index.to_numpy(), gd["on_hour"].to_numpy()):
                hi = int(hr_v)
                seen_hr[hi] = seen_hr.get(hi, 0) + 1
                if seen_hr[hi] >= 2:
                    repeat_flag[r_idx] = True
        ep_df["is_repeat_delay"] = repeat_flag
        ep_df["delay_ex_repeat"] = ep_df["is_delay"] & (~ep_df["is_repeat_delay"])
        per_mode_ep_dfs[m_name] = ep_df

        veh_rows = []
        grouped = {vid_k: g_k for vid_k, g_k in ep_df.groupby("vehicle_id", sort=False)}
        for vid in selected_vids:
            g = grouped[vid]
            gl = g[g["is_long"]]
            gn = g[~g["is_long"]]
            gh = g[g["is_home"]]
            go = g[~g["is_home"]]

            tr_n = int(tr_ep_counts.get(vid, 0))
            n_tot = len(g)
            n_long = len(gl)
            n_norm = len(gn)
            n_home = len(gh)
            n_out = len(go)

            tot_d = int(g["is_delay"].sum())
            tot_rate = tot_d / n_tot * 100.0
            tot_sleep_day = float(g["deep_sleep_h"].sum()) / eval_days

            home_rate = float(gh["is_delay"].mean() * 100.0) if n_home > 0 else np.nan
            out_rate = float(go["is_delay"].mean() * 100.0) if n_out > 0 else np.nan

            if n_long > 0:
                long_days = float(gl["parking_h"].sum()) / 24.0
                long_sleep_day = float(gl["deep_sleep_h"].sum()) / max(1.0, long_days)
                long_d = int(gl["is_delay"].sum())
                long_rate = long_d / n_long * 100.0
                st1_long_7h = "PASS" if long_sleep_day >= 7.0 else "FAIL"
                st1_long_delay = "PASS" if long_rate <= 1.2 else "FAIL"
                st1_long_both = "PASS" if (long_sleep_day >= 7.0 and long_rate <= 1.2) else "FAIL"
            else:
                long_sleep_day = np.nan
                long_d = 0
                long_rate = np.nan
                st1_long_7h = "N/A"
                st1_long_delay = "N/A"
                st1_long_both = "N/A"

            norm_d = int(gn["is_delay"].sum())
            norm_rate = (norm_d / n_norm * 100.0) if n_norm > 0 else 0.0
            norm_rate_ex_rep = float(gn["delay_ex_repeat"].mean() * 100.0) if n_norm > 0 else 0.0
            norm_sleep_day = float(gn["deep_sleep_h"].sum()) / eval_days
            st1_norm_delay = "PASS" if norm_rate <= 1.2 else "FAIL"

            # 段階1総合判定: 対象となる全条件を満たせば PASS
            st1_overall = "PASS" if (st1_norm_delay == "PASS" and st1_long_both in ("PASS", "N/A")) else "FAIL"

            # 段階2判定: 突発利用除外時の遅延 0 件
            clean_delays = int((g["is_delay"] & (~g["is_spontaneous"])).sum())
            st2_judge = "PASS" if clean_delays == 0 else "FAIL"

            # 要因①〜③分類タグ
            f1 = bool(veh_f1.get(vid, False))
            f2 = tr_n < 700
            f3 = (n_long > 0) and (n_long <= 83) and (long_d == 1)

            tags = []
            if f1:
                tags.append("①ドリフト")
            if f2:
                tags.append("②低頻度(<700)")
            if f3:
                tags.append("③長期小分母(1回)")
            factor_summary = " / ".join(tags) if tags else "なし"

            # 未分類残差判定: 遅延1.2%超過（通常または長期）なのに該当要因に当てはまらない
            uncls_norm = (norm_rate > 1.2) and (not f1) and (not f2)
            uncls_long = (n_long > 0) and (long_rate > 1.2) and (not f1) and (not f2) and (not f3)
            is_unclassified = uncls_norm or uncls_long

            veh_rows.append(
                {
                    "車両ID": vid,
                    "グループ": ev_group_map.get(vid, ""),
                    "学習件数": tr_n,
                    "評価件数": n_tot,
                    "長期件数": n_long,
                    "通常件数": n_norm,
                    "HOME件数": n_home,
                    "OUT件数": n_out,
                    "全体遅延率(%)": round(tot_rate, 3),
                    "全体遅延件数": tot_d,
                    "全体省電力(h/日)": round(tot_sleep_day, 3),
                    "HOME遅延率(%)": round(home_rate, 3) if not np.isnan(home_rate) else np.nan,
                    "OUT遅延率(%)": round(out_rate, 3) if not np.isnan(out_rate) else np.nan,
                    "長期省電力(h/日)": round(long_sleep_day, 3) if not np.isnan(long_sleep_day) else np.nan,
                    "長期遅延率(%)": round(long_rate, 3) if not np.isnan(long_rate) else np.nan,
                    "長期遅延件数": long_d,
                    "通常省電力(h/日)": round(norm_sleep_day, 3),
                    "通常遅延率(%)": round(norm_rate, 3),
                    "通常遅延件数": norm_d,
                    "通常遅延率_リピート除外(%)": round(norm_rate_ex_rep, 3),
                    "段階1_長期7h判定": st1_long_7h,
                    "段階1_長期遅延判定": st1_long_delay,
                    "段階1_長期両方判定": st1_long_both,
                    "段階1_通常遅延判定": st1_norm_delay,
                    "段階1_総合判定": st1_overall,
                    "突発除外遅延件数(段階2)": clean_delays,
                    "段階2_判定": st2_judge,
                    "要因1_ドリフト": f1,
                    "要因2_低頻度": f2,
                    "要因3_長期小分母1回": f3,
                    "要因タグ": factor_summary,
                    "未分類残差(要調査)": is_unclassified,
                }
            )

        vdf = pd.DataFrame(veh_rows)
        per_mode_veh_dfs[m_name] = vdf

        # モードサマリー集計
        hl = vdf[vdf["長期件数"] > 0]
        n_v = len(vdf)
        n_hl = len(hl)
        norm_ex12 = vdf[(~vdf["要因1_ドリフト"]) & (~vdf["要因2_低頻度"])]
        long_ex123 = hl[(~hl["要因1_ドリフト"]) & (~hl["要因2_低頻度"]) & (~hl["要因3_長期小分母1回"])]

        st1_all_pass = int((vdf["段階1_総合判定"] == "PASS").sum())
        st1_long_7h_pass = int((hl["段階1_長期7h判定"] == "PASS").sum())
        st1_long_d_pass = int((hl["段階1_長期遅延判定"] == "PASS").sum())
        st1_long_both_pass = int((hl["段階1_長期両方判定"] == "PASS").sum())
        st1_norm_pass = int((vdf["段階1_通常遅延判定"] == "PASS").sum())
        st2_pass = int((vdf["段階2_判定"] == "PASS").sum())

        mode_summary_rows.append(
            {
                "制御モード": m_name,
                "説明": MODE_DESCRIPTIONS[m_name],
                "対象台数": n_v,
                "長期対象台数": n_hl,
                "全体遅延率_合算(%)": round(float(m_delay.mean() * 100.0), 4),
                "HOME遅延率_合算(%)": round(float(m_delay[is_home_arr].mean() * 100.0), 4) if is_home_arr.any() else np.nan,
                "OUT遅延率_合算(%)": round(float(m_delay[~is_home_arr].mean() * 100.0), 4) if (~is_home_arr).any() else np.nan,
                "全体省電力_平均(h/日)": round(float(vdf["全体省電力(h/日)"].mean()), 3),
                "長期省電力_平均(h/日)": round(float(hl["長期省電力(h/日)"].mean()), 3) if n_hl > 0 else np.nan,
                "段階1_長期7h達成": f"{st1_long_7h_pass}/{n_hl} ({st1_long_7h_pass/max(1,n_hl)*100:.1f}%)" if n_hl > 0 else "N/A",
                "段階1_長期遅延達成": f"{st1_long_d_pass}/{n_hl} ({st1_long_d_pass/max(1,n_hl)*100:.1f}%)" if n_hl > 0 else "N/A",
                "段階1_長期両方達成": f"{st1_long_both_pass}/{n_hl} ({st1_long_both_pass/max(1,n_hl)*100:.1f}%)" if n_hl > 0 else "N/A",
                "段階1_通常遅延達成": f"{st1_norm_pass}/{n_v} ({st1_norm_pass/max(1,n_v)*100:.1f}%)",
                "段階1_全条件総合達成": f"{st1_all_pass}/{n_v} ({st1_all_pass/max(1,n_v)*100:.1f}%)",
                "段階1_合否(全車100%)": "達成" if st1_all_pass == n_v else "未達",
                "段階1_通常(①②除外)": (
                    f"{int((norm_ex12['段階1_通常遅延判定']=='PASS').sum())}/{len(norm_ex12)} "
                    f"({(norm_ex12['段階1_通常遅延判定']=='PASS').mean()*100:.1f}%)"
                    if len(norm_ex12) > 0
                    else "N/A"
                ),
                "段階1_長期遅延(①②③除外)": (
                    f"{int((long_ex123['段階1_長期遅延判定']=='PASS').sum())}/{len(long_ex123)} "
                    f"({(long_ex123['段階1_長期遅延判定']=='PASS').mean()*100:.1f}%)"
                    if len(long_ex123) > 0
                    else "N/A"
                ),
                "未分類残差台数": int(vdf["未分類残差(要調査)"].sum()),
                "段階2_0件達成": f"{st2_pass}/{n_v} ({st2_pass/max(1,n_v)*100:.1f}%)",
                "段階2_非突発遅延総件数": int(vdf["突発除外遅延件数(段階2)"].sum()),
                "段階2_合否(全車0件)": "達成" if st2_pass == n_v else "未達",
            }
        )

    mode_summary_df = pd.DataFrame(mode_summary_rows)
    return per_mode_veh_dfs, per_mode_ep_dfs, mode_summary_df, selected_vids


def _auto_fit_columns(worksheet, df: pd.DataFrame, max_width: int = 38) -> None:
    for idx, col in enumerate(df.columns):
        # 日本語文字幅を考慮して推定
        header_len = sum(2 if ord(ch) > 127 else 1 for ch in str(col))
        sample_vals = ["" if pd.isna(v) else str(v) for v in df[col].head(200).tolist()]
        max_val_len = max((sum(2 if ord(ch) > 127 else 1 for ch in s) for s in sample_vals), default=0)
        width = min(max_width, max(header_len, max_val_len) + 3)
        worksheet.set_column(idx, idx, width)


def export_to_excel(
    output_xlsx: str,
    primary_mode: str,
    per_mode_veh_dfs: Dict[str, pd.DataFrame],
    per_mode_ep_dfs: Dict[str, pd.DataFrame],
    mode_summary_df: pd.DataFrame,
    selected_vids: List[str],
    include_episodes: bool = False,
) -> None:
    """複数シート構成のフォーマット済み Excel (.xlsx) を出力する"""
    os.makedirs(os.path.dirname(os.path.abspath(output_xlsx)), exist_ok=True)
    primary_vdf = per_mode_veh_dfs[primary_mode]
    primary_ep = per_mode_ep_dfs[primary_mode]

    # Sheet 3: 未達車両・要因分解（未分類残差を最上位に表示）
    fail_df = primary_vdf[
        (primary_vdf["段階1_総合判定"] == "FAIL") | (primary_vdf["段階2_判定"] == "FAIL")
    ].copy()
    fail_df = fail_df.sort_values(
        by=["未分類残差(要調査)", "段階1_総合判定", "通常遅延率(%)", "長期遅延率(%)"],
        ascending=[False, True, False, False],
    ).reset_index(drop=True)

    # Sheet 4: モード別全車比較
    comp_df = primary_vdf[["車両ID", "グループ", "学習件数", "評価件数", "長期件数"]].copy()
    for m_name in AVAILABLE_MODES:
        mdf = per_mode_veh_dfs[m_name]
        short = {
            "ALL_SLOT_OUT25": "全スロット",
            "HOME_ONLY_SLOT": "HOMEのみ",
            "CALIBRATED_BALANCED": "BALANCED",
            "CALIBRATED_SAFE_GUARD": "SAFE_GUARD",
            "CALIBRATED_LONG100": "LONG100",
        }[m_name]
        comp_df[f"{short}_長期省電力(h/日)"] = mdf["長期省電力(h/日)"].to_numpy()
        comp_df[f"{short}_長期遅延(%)"] = mdf["長期遅延率(%)"].to_numpy()
        comp_df[f"{short}_通常遅延(%)"] = mdf["通常遅延率(%)"].to_numpy()
        comp_df[f"{short}_段階1総合"] = mdf["段階1_総合判定"].to_numpy()
        comp_df[f"{short}_段階2"] = mdf["段階2_判定"].to_numpy()

    # Sheet 1 用のメインサマリー表（生実績 vs 要因①〜③除外の二層構成）
    hl = primary_vdf[primary_vdf["長期件数"] > 0]
    n_v = len(primary_vdf)
    n_hl = len(hl)
    norm_ex_rep_pass = int((primary_vdf["通常遅延率_リピート除外(%)"] <= 1.2).sum())
    norm_ex12 = primary_vdf[(~primary_vdf["要因1_ドリフト"]) & (~primary_vdf["要因2_低頻度"])]
    long_ex3 = hl[~hl["要因3_長期小分母1回"]]
    long_ex123 = hl[(~hl["要因1_ドリフト"]) & (~hl["要因2_低頻度"]) & (~hl["要因3_長期小分母1回"])]

    st1_rows = [
        {
            "区分": "段階1（生実績・除外なし）",
            "評価項目": "長期駐車: 省電力 >= 7.0 h/日",
            "達成台数": int((hl["段階1_長期7h判定"] == "PASS").sum()),
            "対象台数": n_hl,
            "達成率(%)": round(float((hl["段階1_長期7h判定"] == "PASS").mean() * 100.0), 1) if n_hl > 0 else np.nan,
            "合否(全車100%)": ("達成" if int((hl["段階1_長期7h判定"] == "PASS").sum()) == n_hl else "未達") if n_hl > 0 else "N/A",
            "補足": f"平均 {hl['長期省電力(h/日)'].mean():.2f} h/日, 最小 {hl['長期省電力(h/日)'].min():.2f} h/日" if n_hl > 0 else "-",
        },
        {
            "区分": "段階1（生実績・除外なし）",
            "評価項目": "長期駐車: 解錠遅延 <= 1.2%",
            "達成台数": int((hl["段階1_長期遅延判定"] == "PASS").sum()),
            "対象台数": n_hl,
            "達成率(%)": round(float((hl["段階1_長期遅延判定"] == "PASS").mean() * 100.0), 1) if n_hl > 0 else np.nan,
            "合否(全車100%)": ("達成" if int((hl["段階1_長期遅延判定"] == "PASS").sum()) == n_hl else "未達") if n_hl > 0 else "N/A",
            "補足": f"平均 {hl['長期遅延率(%)'].mean():.2f}%, 最大 {hl['長期遅延率(%)'].max():.2f}%" if n_hl > 0 else "-",
        },
        {
            "区分": "段階1（生実績・除外なし）",
            "評価項目": "長期駐車: 両方達成 (7h以上 かつ 1.2%以下)",
            "達成台数": int((hl["段階1_長期両方判定"] == "PASS").sum()),
            "対象台数": n_hl,
            "達成率(%)": round(float((hl["段階1_長期両方判定"] == "PASS").mean() * 100.0), 1) if n_hl > 0 else np.nan,
            "合否(全車100%)": ("達成" if int((hl["段階1_長期両方判定"] == "PASS").sum()) == n_hl else "未達") if n_hl > 0 else "N/A",
            "補足": f"未達 {n_hl - int((hl['段階1_長期両方判定'] == 'PASS').sum())} 台",
        },
        {
            "区分": "段階1（生実績・除外なし）",
            "評価項目": "通常駐車: 解錠遅延 <= 1.2%",
            "達成台数": int((primary_vdf["段階1_通常遅延判定"] == "PASS").sum()),
            "対象台数": n_v,
            "達成率(%)": round(float((primary_vdf["段階1_通常遅延判定"] == "PASS").mean() * 100.0), 1),
            "合否(全車100%)": "達成" if int((primary_vdf["段階1_通常遅延判定"] == "PASS").sum()) == n_v else "未達",
            "補足": f"平均 {primary_vdf['通常遅延率(%)'].mean():.2f}%, 最大 {primary_vdf['通常遅延率(%)'].max():.2f}%",
        },
        {
            "区分": "段階1（生実績・除外なし）",
            "評価項目": "★ 段階1 総合 (長期両方 & 通常すべて達成)",
            "達成台数": int((primary_vdf["段階1_総合判定"] == "PASS").sum()),
            "対象台数": n_v,
            "達成率(%)": round(float((primary_vdf["段階1_総合判定"] == "PASS").mean() * 100.0), 1),
            "合否(全車100%)": "達成" if int((primary_vdf["段階1_総合判定"] == "PASS").sum()) == n_v else "未達",
            "補足": f"未達 {int((primary_vdf['段階1_総合判定'] == 'FAIL').sum())} 台",
        },
        {
            "区分": "段階1（要因①〜③層別・除外）",
            "評価項目": "通常駐車: 要因①リピート2回目以降を除外",
            "達成台数": norm_ex_rep_pass,
            "対象台数": n_v,
            "達成率(%)": round(norm_ex_rep_pass / max(1, n_v) * 100.0, 1),
            "合否(全車100%)": "達成" if norm_ex_rep_pass == n_v else "未達",
            "補足": "同一時間帯リピート遅延のオンライン自己修復相当",
        },
        {
            "区分": "段階1（要因①〜③層別・除外）",
            "評価項目": "通常駐車: 要因①(ドリフト)＆②(低頻度<700)を除外",
            "達成台数": int((norm_ex12["段階1_通常遅延判定"] == "PASS").sum()),
            "対象台数": len(norm_ex12),
            "達成率(%)": round(float((norm_ex12["段階1_通常遅延判定"] == "PASS").mean() * 100.0), 1) if len(norm_ex12) > 0 else np.nan,
            "合否(全車100%)": ("達成" if int((norm_ex12["段階1_通常遅延判定"] == "PASS").sum()) == len(norm_ex12) else "未達") if len(norm_ex12) > 0 else "N/A",
            "補足": f"未分類残差(通常): {int((norm_ex12['段階1_通常遅延判定'] == 'FAIL').sum())} 台",
        },
        {
            "区分": "段階1（要因①〜③層別・除外）",
            "評価項目": "長期駐車: 要因③(小分母で遅延1回のみ)を除外",
            "達成台数": int((long_ex3["段階1_長期遅延判定"] == "PASS").sum()),
            "対象台数": len(long_ex3),
            "達成率(%)": round(float((long_ex3["段階1_長期遅延判定"] == "PASS").mean() * 100.0), 1) if len(long_ex3) > 0 else np.nan,
            "合否(全車100%)": ("達成" if int((long_ex3["段階1_長期遅延判定"] == "PASS").sum()) == len(long_ex3) else "未達") if len(long_ex3) > 0 else "N/A",
            "補足": "半年1〜24回の小分母で1回遅延した車両を除外",
        },
        {
            "区分": "段階1（要因①〜③層別・除外）",
            "評価項目": "長期駐車: 要因①②③をすべて除外",
            "達成台数": int((long_ex123["段階1_長期遅延判定"] == "PASS").sum()),
            "対象台数": len(long_ex123),
            "達成率(%)": round(float((long_ex123["段階1_長期遅延判定"] == "PASS").mean() * 100.0), 1) if len(long_ex123) > 0 else np.nan,
            "合否(全車100%)": ("達成" if int((long_ex123["段階1_長期遅延判定"] == "PASS").sum()) == len(long_ex123) else "未達") if len(long_ex123) > 0 else "N/A",
            "補足": f"未分類残差(長期): {int((long_ex123['段階1_長期遅延判定'] == 'FAIL').sum())} 台",
        },
        {
            "区分": "段階2（突発利用除外）",
            "評価項目": "★ 突発除外時の遅延 0 件（全対象車両）",
            "達成台数": int((primary_vdf["段階2_判定"] == "PASS").sum()),
            "対象台数": n_v,
            "達成率(%)": round(float((primary_vdf["段階2_判定"] == "PASS").mean() * 100.0), 1),
            "合否(全車100%)": "達成" if int((primary_vdf["段階2_判定"] == "PASS").sum()) == n_v else "未達",
            "補足": f"非突発遅延総件数: {int(primary_vdf['突発除外遅延件数(段階2)'].sum())} 件",
        },
    ]
    st1_df = pd.DataFrame(st1_rows)

    with pd.ExcelWriter(output_xlsx, engine="xlsxwriter") as writer:
        wb = writer.book
        fmt_title = wb.add_format({"bold": True, "font_size": 14, "font_color": "#1E293B"})
        fmt_sub = wb.add_format({"font_size": 10, "font_color": "#475569"})
        fmt_sec = wb.add_format({"bold": True, "font_size": 11, "font_color": "#0F172A", "bg_color": "#E2E8F0"})
        fmt_hdr = wb.add_format({
            "bold": True, "font_color": "#FFFFFF", "bg_color": "#1E3A5F",
            "border": 1, "align": "center", "valign": "vcenter", "text_wrap": True,
        })
        fmt_pass = wb.add_format({"bg_color": "#DCFCE7", "font_color": "#166534", "bold": True, "align": "center"})
        fmt_fail = wb.add_format({"bg_color": "#FEE2E2", "font_color": "#991B1B", "bold": True, "align": "center"})
        fmt_warn = wb.add_format({"bg_color": "#FEF3C7", "font_color": "#92400E", "bold": True, "align": "center"})

        # --- Sheet 1: サマリー ---
        ws1 = wb.add_worksheet("01_サマリー")
        writer.sheets["01_サマリー"] = ws1
        scope_label = f"全 {n_v} 台" if n_v >= 1000 else f"指定 {n_v} 台 ({', '.join(selected_vids[:8])}{'...' if n_v > 8 else ''})"
        ws1.write(0, 0, f"PSMP 車両別厳密評価レポート（主モード: {primary_mode}）", fmt_title)
        ws1.write(1, 0, f"評価対象: {scope_label} | 定義: 解錠遅延率 = Deep Sleep中IG-ON回数 ÷ 全IG-ON回数 | 省電力 = 正味Deep Sleep時間（未来情報なし）", fmt_sub)
        ws1.write(2, 0, f"モード説明: {MODE_DESCRIPTIONS[primary_mode]}", fmt_sub)

        ws1.write(4, 0, f"■ 主モード ({primary_mode}) 段階1・段階2 達成状況（生実績 vs 要因①〜③層別・除外）", fmt_sec)
        st1_df.to_excel(writer, sheet_name="01_サマリー", startrow=5, index=False)
        for c_idx, col_name in enumerate(st1_df.columns):
            ws1.write(5, c_idx, col_name, fmt_hdr)
        ws1.conditional_format(6, 5, 6 + len(st1_df) - 1, 5, {"type": "cell", "criteria": "==", "value": '"達成"', "format": fmt_pass})
        ws1.conditional_format(6, 5, 6 + len(st1_df) - 1, 5, {"type": "cell", "criteria": "==", "value": '"未達"', "format": fmt_fail})

        comp_start = 5 + len(st1_df) + 3
        ws1.write(comp_start - 1, 0, "■ 全 5 制御モード横断比較（同一評価対象車両）", fmt_sec)
        mode_summary_df.to_excel(writer, sheet_name="01_サマリー", startrow=comp_start, index=False)
        for c_idx, col_name in enumerate(mode_summary_df.columns):
            ws1.write(comp_start, c_idx, col_name, fmt_hdr)
        _auto_fit_columns(ws1, mode_summary_df, max_width=40)
        ws1.set_column(0, 0, 26)
        ws1.set_column(1, 1, 44)
        ws1.set_column(6, 6, 44)

        # --- Sheet 2: 全車評価一覧 ---
        primary_vdf.to_excel(writer, sheet_name="02_全車評価一覧", index=False)
        ws2 = writer.sheets["02_全車評価一覧"]
        for c_idx, col_name in enumerate(primary_vdf.columns):
            ws2.write(0, c_idx, col_name, fmt_hdr)
        ws2.freeze_panes(1, 2)
        ws2.autofilter(0, 0, len(primary_vdf), len(primary_vdf.columns) - 1)
        _auto_fit_columns(ws2, primary_vdf, max_width=28)

        # PASS / FAIL / 未分類残差の条件付き書式
        for col_name in ["段階1_長期7h判定", "段階1_長期遅延判定", "段階1_長期両方判定", "段階1_通常遅延判定", "段階1_総合判定", "段階2_判定"]:
            ci = primary_vdf.columns.get_loc(col_name)
            ws2.conditional_format(1, ci, len(primary_vdf), ci, {"type": "cell", "criteria": "==", "value": '"PASS"', "format": fmt_pass})
            ws2.conditional_format(1, ci, len(primary_vdf), ci, {"type": "cell", "criteria": "==", "value": '"FAIL"', "format": fmt_fail})
        ci_uncls = primary_vdf.columns.get_loc("未分類残差(要調査)")
        ws2.conditional_format(1, ci_uncls, len(primary_vdf), ci_uncls, {"type": "cell", "criteria": "==", "value": "TRUE", "format": fmt_warn})

        # --- Sheet 3: 未達車両・要因分解 ---
        fail_df.to_excel(writer, sheet_name="03_未達車両_要因分解", index=False)
        ws3 = writer.sheets["03_未達車両_要因分解"]
        for c_idx, col_name in enumerate(fail_df.columns):
            ws3.write(0, c_idx, col_name, fmt_hdr)
        ws3.freeze_panes(1, 2)
        if len(fail_df) > 0:
            ws3.autofilter(0, 0, len(fail_df), len(fail_df.columns) - 1)
            for col_name in ["段階1_長期7h判定", "段階1_長期遅延判定", "段階1_長期両方判定", "段階1_通常遅延判定", "段階1_総合判定", "段階2_判定"]:
                ci = fail_df.columns.get_loc(col_name)
                ws3.conditional_format(1, ci, len(fail_df), ci, {"type": "cell", "criteria": "==", "value": '"PASS"', "format": fmt_pass})
                ws3.conditional_format(1, ci, len(fail_df), ci, {"type": "cell", "criteria": "==", "value": '"FAIL"', "format": fmt_fail})
            ci_u3 = fail_df.columns.get_loc("未分類残差(要調査)")
            ws3.conditional_format(1, ci_u3, len(fail_df), ci_u3, {"type": "cell", "criteria": "==", "value": "TRUE", "format": fmt_warn})
        _auto_fit_columns(ws3, fail_df, max_width=28)

        # --- Sheet 4: モード別全車比較 ---
        comp_df.to_excel(writer, sheet_name="04_モード別全車比較", index=False)
        ws4 = writer.sheets["04_モード別全車比較"]
        for c_idx, col_name in enumerate(comp_df.columns):
            ws4.write(0, c_idx, col_name, fmt_hdr)
        ws4.freeze_panes(1, 2)
        ws4.autofilter(0, 0, len(comp_df), len(comp_df.columns) - 1)
        for c_idx, col_name in enumerate(comp_df.columns):
            if "段階" in col_name:
                ws4.conditional_format(1, c_idx, len(comp_df), c_idx, {"type": "cell", "criteria": "==", "value": '"PASS"', "format": fmt_pass})
                ws4.conditional_format(1, c_idx, len(comp_df), c_idx, {"type": "cell", "criteria": "==", "value": '"FAIL"', "format": fmt_fail})
        _auto_fit_columns(ws4, comp_df, max_width=24)

        # --- Sheet 5: 遅延エピソード明細（少数車両時または --include-episodes 指定時） ---
        if include_episodes or len(selected_vids) <= 20:
            delay_ep_df = primary_ep[primary_ep["is_delay"]].copy()
            delay_ep_df = delay_ep_df.rename(
                columns={
                    "vehicle_id": "車両ID",
                    "data_group": "グループ",
                    "ig_off_time": "IG-OFF時刻",
                    "next_on": "次IG-ON時刻",
                    "location_at_ig_off": "駐車場所",
                    "parking_h": "駐車時間(h)",
                    "is_home": "自宅フラグ",
                    "is_long": "長期(>=72h)",
                    "on_dow": "復帰曜日(0=月)",
                    "on_hour": "復帰時刻(時)",
                    "deep_sleep_h": "正味DeepSleep(h)",
                    "is_spontaneous": "突発利用",
                    "is_repeat_delay": "同一時間帯リピート",
                }
            )[
                [
                    "車両ID",
                    "グループ",
                    "IG-OFF時刻",
                    "次IG-ON時刻",
                    "駐車場所",
                    "駐車時間(h)",
                    "正味DeepSleep(h)",
                    "長期(>=72h)",
                    "復帰曜日(0=月)",
                    "復帰時刻(時)",
                    "突発利用",
                    "同一時間帯リピート",
                ]
            ]
            delay_ep_df["駐車時間(h)"] = delay_ep_df["駐車時間(h)"].round(2)
            delay_ep_df["正味DeepSleep(h)"] = delay_ep_df["正味DeepSleep(h)"].round(2)
            delay_ep_df.to_excel(writer, sheet_name="05_遅延エピソード明細", index=False)
            ws5 = writer.sheets["05_遅延エピソード明細"]
            for c_idx, col_name in enumerate(delay_ep_df.columns):
                ws5.write(0, c_idx, col_name, fmt_hdr)
            ws5.freeze_panes(1, 2)
            if len(delay_ep_df) > 0:
                ws5.autofilter(0, 0, len(delay_ep_df), len(delay_ep_df.columns) - 1)
            _auto_fit_columns(ws5, delay_ep_df, max_width=26)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="PSMP 車両別厳密評価 & Excel スプレッドシート出力ツール（単体〜複数〜全車対応）"
    )
    parser.add_argument("--train", default="data/syn548_profile_v4_train.csv.gz", help="学習データ CSV(.gz)")
    parser.add_argument("--eval", default="data/syn548_profile_v4_eval.csv.gz", help="評価データ CSV(.gz)")
    parser.add_argument(
        "-v",
        "--vehicles",
        nargs="+",
        default=None,
        help="評価対象の車両ID（単体〜複数可。スペース区切り・カンマ区切り両対応。未指定で全車）",
    )
    parser.add_argument("--vehicles-file", default=None, help="評価対象の車両IDを列挙したテキストファイル")
    parser.add_argument("--group", choices=["A", "B"], default=None, help="データグループで絞り込み (A / B)")
    parser.add_argument(
        "--mode",
        choices=list(AVAILABLE_MODES),
        default="CALIBRATED_BALANCED",
        help="メイン表示する制御モード（全5モード比較シートも併出力）",
    )
    parser.add_argument(
        "-o",
        "--out",
        default=None,
        help="出力 Excel (.xlsx) ファイルパス（未指定時は対象に応じて自動命名）",
    )
    parser.add_argument("--csv", action="store_true", help="同名の車両別評価 CSV も併せて出力する")
    parser.add_argument(
        "--include-episodes",
        action="store_true",
        help="21台以上でも『05_遅延エピソード明細』シートを含める",
    )
    args = parser.parse_args()

    t0 = time.time()
    target_vids = parse_vehicle_ids(args.vehicles, args.vehicles_file)

    print(f"Loading train: {args.train}")
    train_ep = load_episodes(args.train)
    print(f"Loading eval : {args.eval}")
    eval_ep = load_episodes(args.eval)

    per_mode_veh_dfs, per_mode_ep_dfs, mode_summary_df, selected_vids = evaluate_vehicles(
        train_ep=train_ep,
        eval_ep=eval_ep,
        target_vehicles=target_vids,
        group_filter=args.group,
    )

    if args.out:
        out_xlsx = args.out
    else:
        if len(selected_vids) == 1:
            out_xlsx = f"outputs/vehicle_eval_{selected_vids[0]}.xlsx"
        elif len(selected_vids) <= 5:
            out_xlsx = f"outputs/vehicle_eval_{'_'.join(selected_vids)}.xlsx"
        elif args.group:
            out_xlsx = f"outputs/vehicle_eval_group_{args.group}.xlsx"
        else:
            out_xlsx = "outputs/psmp_all_vehicles_strict_evaluation.xlsx"

    export_to_excel(
        output_xlsx=out_xlsx,
        primary_mode=args.mode,
        per_mode_veh_dfs=per_mode_veh_dfs,
        per_mode_ep_dfs=per_mode_ep_dfs,
        mode_summary_df=mode_summary_df,
        selected_vids=selected_vids,
        include_episodes=args.include_episodes,
    )

    if args.csv:
        csv_path = os.path.splitext(out_xlsx)[0] + ".csv"
        per_mode_veh_dfs[args.mode].to_csv(csv_path, index=False, encoding="utf-8-sig")
        print(f"Saved CSV  : {csv_path}")

    print("\n======================================================================")
    print(f" 評価完了: 対象 {len(selected_vids):,} 台 | 主モード: {args.mode}")
    print("======================================================================")
    show_cols = [
        "制御モード",
        "全体遅延率_合算(%)",
        "全体省電力_平均(h/日)",
        "段階1_長期両方達成",
        "段階1_通常遅延達成",
        "段階1_全条件総合達成",
        "段階1_合否(全車100%)",
        "段階2_0件達成",
        "段階2_合否(全車0件)",
    ]
    print(mode_summary_df[show_cols].to_string(index=False))
    print(f"\nSaved Excel: {out_xlsx} ({time.time() - t0:.1f}s)")


if __name__ == "__main__":
    main()
