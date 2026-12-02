#!/usr/bin/env python3
"""
PSMP Phase 4 Multi-Period Closed-Loop Adaptation Evaluation Tool
(`tools/evaluations/evaluate_phase4_closed_loop.py`)

Phase 4（帰宅後評価・フィードバック）で更新されたモデル・閾値 θ*・リスクモードを
翌期の Phase 1 / Phase 3 へ反映した際の多期間オンライン適応効果を、
未来情報リークなしの完全因果ローリングウィンドウで定量評価・可視化するツール。

2つの評価系譜を統合検証:
  1. 系譜 B（Gen 7 43B ビットマップ・月次閉ループ適応）:
     - Static (Train のみ凍結) vs Closed-Loop Online (サイクル毎に実績をフィードバックして 43B OTA 再生成)
     - 季節・生活リズム変化（ドリフト: 要因①）に対する解錠遅延率低減と正味 Deep Sleep 推移を計測
  2. 系譜 A（Phase 4 推奨閾値 θ* フィードバック閉ループ）:
     - Static (既定 θ=0.45 固定) vs Closed-Loop θ* Feedback (`Phase4PostTripEvaluator` → `Phase1.update_driver_preference`)
     - 翌期セッションにおける入車時快適度・省電力削減率・総合効用スコアの推移を計測

使用例:
  # 層化サンプリング 100 台 × 6 サイクル（月次・既定）
  .venv/bin/python tools/evaluations/evaluate_phase4_closed_loop.py

  # 全 1,000 台で系譜 B 閉ループ評価を実行
  .venv/bin/python tools/evaluations/evaluate_phase4_closed_loop.py --all

  # 特定車両を指定して評価
  .venv/bin/python tools/evaluations/evaluate_phase4_closed_loop.py -v A00001 B00633 --cycles 6
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
from typing import Dict, List, Optional, Sequence, Tuple

import matplotlib
matplotlib.use("Agg")
from matplotlib import font_manager
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from psmp.calibrated_policy import (
    GEN7_MODES,
    RISK_MODE_FULL,
    fit_gen7_vehicle_bitmap,
)
from psmp.config import DriverPreferenceProfile, PowertrainType
from psmp.models.jev_engine import JevDecisionEngine
from psmp.models.vehicle_devices import VehicleSimulator
from psmp.phase1_collector_learner import ParkingEventRecord, Phase1CollectorLearner
from psmp.phase2_ig_off_planner import Phase2IGOffPlanner
from psmp.phase3_parked_monitor import Phase3ParkedMonitor
from tools.data_loaders.real_data_loader import RealTripDataLoader
from tools.evaluations.evaluate_strict_unlock_delay import load_episodes
from tools.post_trip.phase4_post_trip_evaluator import Phase4PostTripEvaluator


def configure_japanese_font() -> None:
    """Linux (Noto Sans CJK) または WSL (Windows 日本語フォント) を自動設定"""
    installed = {f.name for f in font_manager.fontManager.ttflist}
    for cand in ("Noto Sans CJK JP", "IPAGothic", "IPAexGothic", "TakaoPGothic"):
        if cand in installed:
            plt.rcParams["font.sans-serif"] = [cand, "DejaVu Sans", "Arial"]
            plt.rcParams["axes.unicode_minus"] = False
            return
    for win_font in (
        "/mnt/c/Windows/Fonts/YuGothR.ttc",
        "/mnt/c/Windows/Fonts/meiryo.ttc",
        "/mnt/c/Windows/Fonts/msgothic.ttc",
    ):
        if os.path.exists(win_font):
            cache_dir = Path(tempfile.gettempdir()) / "psmp_font_cache"
            cache_dir.mkdir(parents=True, exist_ok=True)
            local_f = cache_dir / os.path.basename(win_font)
            if not local_f.exists():
                shutil.copyfile(win_font, local_f)
            font_manager.fontManager.addfont(str(local_f))
            prop = font_manager.FontProperties(fname=str(local_f))
            plt.rcParams["font.sans-serif"] = [prop.get_name(), "DejaVu Sans", "Arial"]
            plt.rcParams["axes.unicode_minus"] = False
            return
    plt.rcParams["font.sans-serif"] = ["Noto Sans CJK JP", "DejaVu Sans", "Arial"]
    plt.rcParams["axes.unicode_minus"] = False


configure_japanese_font()


def split_eval_into_cycles(eval_ep: pd.DataFrame, n_cycles: int = 6) -> List[Tuple[int, pd.Timestamp, pd.Timestamp, pd.DataFrame]]:
    """評価期間エピソードを時系列順に等間隔 n_cycles 個のサイクルへ厳密分割する"""
    if eval_ep.empty or n_cycles < 1:
        return []
    t_min = eval_ep["ig_off_time"].min()
    t_max = eval_ep["ig_off_time"].max()
    total_span = max(pd.Timedelta(days=1), t_max - t_min)
    step = total_span / n_cycles

    cycles = []
    for c in range(n_cycles):
        c_start = t_min + step * c
        c_end = t_min + step * (c + 1)
        if c == n_cycles - 1:
            sub = eval_ep[(eval_ep["ig_off_time"] >= c_start) & (eval_ep["ig_off_time"] <= c_end)]
        else:
            sub = eval_ep[(eval_ep["ig_off_time"] >= c_start) & (eval_ep["ig_off_time"] < c_end)]
        cycles.append((c + 1, c_start, c_end, sub))
    return cycles


def _eval_bitmap_on_episodes(bm, ep_df: pd.DataFrame) -> Tuple[float, int, int]:
    """単一車両のエピソード群に対して正味 Deep Sleep 時間 [h] と遅延回数・総回数を算出"""
    if ep_df.empty:
        return 0.0, 0, 0
    total_dh = 0.0
    delays = 0
    for off_dow, off_hour, off_min, dur_min, is_home in zip(
        ep_df["off_dow"].to_numpy(),
        ep_df["off_hour"].to_numpy(),
        ep_df["off_min_in_hour"].to_numpy(),
        ep_df["parking_min"].to_numpy(),
        ep_df["is_home"].to_numpy(),
    ):
        dh, delayed = bm.simulate_episode(
            int(off_dow), int(off_hour), float(off_min), float(dur_min), bool(is_home)
        )
        total_dh += dh
        if delayed:
            delays += 1
    return total_dh, delays, len(ep_df)


def evaluate_gen7_closed_loop(
    train_ep: pd.DataFrame,
    eval_ep: pd.DataFrame,
    vehicle_ids: Sequence[str],
    mode: str = "CALIBRATED_SAFE_GUARD",
    n_cycles: int = 6,
) -> pd.DataFrame:
    """
    系譜 B（Gen 7 43B ビットマップ）の多期間閉ループ適応評価。
    - Static: 学習期間のみで 43B ビットマップを構築し、全サイクルで固定運用
    - Closed-Loop: サイクル c の終了時に実測エピソードを Phase 1 へフィードバックし、
                   サイクル c+1 用の 43B ビットマップ + risk_mode を再生成（OTA更新相当）
    """
    if mode not in GEN7_MODES:
        raise ValueError(f"Unsupported Gen 7 mode: {mode}")

    vids = list(vehicle_ids)
    train_sub = train_ep[train_ep["vehicle_id"].isin(vids)]
    eval_sub = eval_ep[eval_ep["vehicle_id"].isin(vids)]
    cycles = split_eval_into_cycles(eval_sub, n_cycles=n_cycles)

    train_by_veh: Dict[str, pd.DataFrame] = {v: g for v, g in train_sub.groupby("vehicle_id")}
    # 初期（Static 用）ビットマップを構築
    static_bms = {}
    online_history: Dict[str, List[pd.DataFrame]] = {}
    for v in vids:
        t_df = train_by_veh.get(v)
        if t_df is None or t_df.empty:
            continue
        static_bms[v] = fit_gen7_vehicle_bitmap(t_df, v, mode=mode)
        online_history[v] = [t_df]

    active_vids = list(static_bms.keys())
    online_bms = dict(static_bms)

    rows: List[Dict[str, object]] = []
    for cycle_idx, c_start, c_end, c_df in cycles:
        cycle_days = max(1.0, (c_end - c_start).total_seconds() / 86400.0)
        c_by_veh = {v: g for v, g in c_df.groupby("vehicle_id")}

        st_dh = on_dh = 0.0
        st_del = on_del = 0
        tot_ep = 0
        guarded_online = 0

        for v in active_vids:
            v_ep = c_by_veh.get(v)
            if v_ep is not None and not v_ep.empty:
                dh_s, d_s, n_s = _eval_bitmap_on_episodes(static_bms[v], v_ep)
                dh_o, d_o, _ = _eval_bitmap_on_episodes(online_bms[v], v_ep)
                st_dh += dh_s
                st_del += d_s
                on_dh += dh_o
                on_del += d_o
                tot_ep += n_s

            if online_bms[v].risk_mode != RISK_MODE_FULL:
                guarded_online += 1

        n_v = max(1, len(active_vids))
        st_delay_pct = (st_del / max(1, tot_ep)) * 100.0
        on_delay_pct = (on_del / max(1, tot_ep)) * 100.0
        st_sleep_h = st_dh / (n_v * cycle_days)
        on_sleep_h = on_dh / (n_v * cycle_days)

        rows.append(
            {
                "cycle": cycle_idx,
                "period_start": c_start.strftime("%Y-%m-%d"),
                "period_end": c_end.strftime("%Y-%m-%d"),
                "vehicles": len(active_vids),
                "episodes": tot_ep,
                "static_delay_rate_pct": round(st_delay_pct, 3),
                "online_delay_rate_pct": round(on_delay_pct, 3),
                "delay_reduction_pp": round(st_delay_pct - on_delay_pct, 3),
                "static_deep_sleep_h_per_day": round(st_sleep_h, 3),
                "online_deep_sleep_h_per_day": round(on_sleep_h, 3),
                "online_risk_guarded_pct": round(guarded_online / n_v * 100.0, 2),
                "mode": mode,
            }
        )

        # サイクル終了後フィードバック: 観測済みエピソードを蓄積し次サイクル用 43B ビットマップを再学習
        if cycle_idx < len(cycles):
            for v in active_vids:
                v_ep = c_by_veh.get(v)
                if v_ep is not None and not v_ep.empty:
                    online_history[v].append(v_ep)
                    merged = pd.concat(online_history[v], ignore_index=True)
                    online_bms[v] = fit_gen7_vehicle_bitmap(merged, v, mode=mode)

    return pd.DataFrame(rows)


def evaluate_theta_closed_loop(
    train_records: Sequence[ParkingEventRecord],
    eval_records: Sequence[ParkingEventRecord],
    poi_clusters: Dict[str, object],
    vehicle_ids: Sequence[str],
    n_cycles: int = 4,
    max_sessions_per_cycle: int = 12,
    initial_theta: float = 0.45,
) -> pd.DataFrame:
    """
    系譜 A（Phase 4 閾値 θ* フィードバック閉ループ）の多期間評価。
    サイクル c の実測から Phase4PostTripEvaluator で推奨 θ* を算出し、
    Phase1.update_driver_preference() 経由で翌期サイクル c+1 に適用した改善推移を計測する。
    """
    target_set = set(vehicle_ids)
    sorted_eval = sorted(
        [r for r in eval_records if r.driver_id in target_set],
        key=lambda r: r.park_start_dt,
    )
    if len(sorted_eval) < n_cycles * 2:
        return pd.DataFrame()

    chunks = np.array_split(np.arange(len(sorted_eval)), n_cycles)
    cycle_lists = [
        [sorted_eval[int(i)] for i in ch[:max_sessions_per_cycle]]
        for ch in chunks
        if len(ch) > 0
    ]

    def _make_stack(theta_init: float) -> Tuple[Phase1CollectorLearner, Phase2IGOffPlanner, Phase3ParkedMonitor, Phase4PostTripEvaluator]:
        p1 = Phase1CollectorLearner()
        p1.poi_clusters.update(poi_clusters)  # type: ignore[arg-type]
        for v in vehicle_ids:
            p1.driver_profiles[v] = DriverPreferenceProfile(
                driver_id=v,
                name_ja=v,
                description_ja="Closed-Loop Evaluation Driver",
                powertrain_type=PowertrainType.BEV,
                home_charge_priority_alpha=0.75,
                comfort_priority_beta=0.45,
                allow_enroute_charging=False,
                roc_threshold_theta=theta_init,
                min_home_arrival_soc_pct=15.0,
                battery_capacity_kwh=60.0,
                efficiency_km_per_kwh=6.5,
            )
        p1.fit([r for r in train_records if r.driver_id in target_set])
        jev = JevDecisionEngine(backend_mode="calibrated_local")
        sim = VehicleSimulator()
        p2 = Phase2IGOffPlanner(jev, sim)
        p3 = Phase3ParkedMonitor(p1, jev, sim)
        p4 = Phase4PostTripEvaluator(p1, p2, p3)
        return p1, p2, p3, p4

    p1_st, _, _, p4_st = _make_stack(initial_theta)
    p1_cl, _, _, p4_cl = _make_stack(initial_theta)
    cl_history = [r for r in train_records if r.driver_id in target_set]

    theta_grid = [0.25, 0.35, 0.45, 0.55, 0.65, 0.75]
    rows: List[Dict[str, object]] = []

    for c_idx, c_events in enumerate(cycle_lists, start=1):
        if not c_events:
            continue

        # 現在の設定 θ でサイクル c を評価
        cur_theta_cl = float(np.mean([p1_cl.driver_profiles[v].roc_threshold_theta for v in vehicle_ids]))
        rep_st = p4_st.compute_roc_and_threshold_sweep(c_events, theta_grid=[initial_theta])
        rep_cl = p4_cl.compute_roc_and_threshold_sweep(c_events, theta_grid=sorted(set(theta_grid + [round(cur_theta_cl, 2)])))

        op_st = rep_st.operating_points[0]
        # 現在の θ に最も近い動作点を取得
        op_cl = min(rep_cl.operating_points, key=lambda op: abs(op.theta - cur_theta_cl))

        # サイクル終了後フィードバック: Phase 4 推奨 θ* と当期実績を Phase 1 へ反映
        rec_thetas = rep_cl.recommended_theta_by_driver
        for v in vehicle_ids:
            if v in rec_thetas:
                p1_cl.update_driver_preference(v, new_theta=rec_thetas[v])
        cl_history.extend(c_events)
        p1_cl.fit(cl_history)
        next_theta_cl = float(np.mean([p1_cl.driver_profiles[v].roc_threshold_theta for v in vehicle_ids]))

        rows.append(
            {
                "cycle": c_idx,
                "sessions": len(c_events),
                "static_theta": round(initial_theta, 2),
                "closed_loop_theta_used": round(cur_theta_cl, 3),
                "closed_loop_theta_next": round(next_theta_cl, 3),
                "static_ready_rate_pct": op_st.session_ready_success_rate,
                "closed_loop_ready_rate_pct": op_cl.session_ready_success_rate,
                "static_energy_saving_pct": op_st.energy_saving_vs_always_on_pct,
                "closed_loop_energy_saving_pct": op_cl.energy_saving_vs_always_on_pct,
                "static_utility": op_st.utility_score,
                "closed_loop_utility": op_cl.utility_score,
                "closed_loop_roc_auc": rep_cl.roc_auc_jev,
            }
        )

    return pd.DataFrame(rows)


def plot_closed_loop_results(
    gen7_df: pd.DataFrame,
    theta_df: pd.DataFrame,
    out_path: Path,
) -> Path:
    """Phase 4 多期間閉ループ適応評価の 2x2 可視化チャートを生成"""
    fig, axes = plt.subplots(2, 2, figsize=(15.5, 10.2), dpi=140)
    plt.subplots_adjust(hspace=0.34, wspace=0.26)

    c_x = gen7_df["cycle"].to_numpy()
    c_labels = [f"Cycle {c}\n({s[5:]})" for c, s in zip(gen7_df["cycle"], gen7_df["period_start"])]

    # Panel 1: 解錠遅延率推移 (Static vs Closed-Loop)
    ax1 = axes[0, 0]
    ax1.plot(c_x, gen7_df["static_delay_rate_pct"], "o--", color="#64748b", lw=2.1, label="Static (Train凍結)")
    ax1.plot(c_x, gen7_df["online_delay_rate_pct"], "s-", color="#0284c7", lw=2.6, label="Closed-Loop Online (月次OTA更新)")
    ax1.axhline(1.2, color="#ef4444", linestyle=":", lw=1.4, label="委託元目標上限 (1.2%)")
    ax1.set_xticks(c_x)
    ax1.set_xticklabels(c_labels, fontsize=8.5)
    ax1.set_ylabel("解錠遅延率 (%)")
    ax1.set_title("1. 系譜B (Gen 7): サイクル別 解錠遅延率の推移", fontsize=11.5, weight="bold")
    ax1.legend(loc="upper right", fontsize=8.5)
    ax1.grid(True, alpha=0.3)

    # Panel 2: 正味 Deep Sleep 時間推移
    ax2 = axes[0, 1]
    ax2.plot(c_x, gen7_df["static_deep_sleep_h_per_day"], "o--", color="#64748b", lw=2.1, label="Static (Train凍結)")
    ax2.plot(c_x, gen7_df["online_deep_sleep_h_per_day"], "s-", color="#10b981", lw=2.6, label="Closed-Loop Online (月次OTA更新)")
    ax2.axhline(7.0, color="#f59e0b", linestyle=":", lw=1.4, label="長期省電力目標 (7.0 h/日)")
    ax2.set_xticks(c_x)
    ax2.set_xticklabels(c_labels, fontsize=8.5)
    ax2.set_ylabel("正味 Deep Sleep [h/台日]")
    ax2.set_title("2. 系譜B (Gen 7): サイクル別 正味省電力時間の推移", fontsize=11.5, weight="bold")
    ax2.legend(loc="lower right", fontsize=8.5)
    ax2.grid(True, alpha=0.3)

    # Panel 3: 遅延率改善幅 [pt] & 自動リスクガード割合
    ax3 = axes[1, 0]
    bar_cols = ["#10b981" if v >= 0 else "#ef4444" for v in gen7_df["delay_reduction_pp"]]
    ax3.bar(c_x, gen7_df["delay_reduction_pp"], color=bar_cols, width=0.52, alpha=0.85, label="遅延率改善幅 (Static - Online) [pt]")
    ax3.axhline(0.0, color="#0f172a", lw=0.9)
    ax3.set_xticks(c_x)
    ax3.set_xticklabels(c_labels, fontsize=8.5)
    ax3.set_ylabel("遅延率改善幅 [pt]（正=改善）")
    ax3_r = ax3.twinx()
    ax3_r.plot(c_x, gen7_df["online_risk_guarded_pct"], "^-", color="#8b5cf6", lw=2.0, label="自動リスクガード適用率 (%)")
    ax3_r.set_ylabel("自動リスクガード車両率 (%)", color="#8b5cf6")
    ax3.set_title("3. 閉ループ適応による遅延削減幅 ＆ リスク自動ガード推移", fontsize=11.5, weight="bold")
    h1, l1 = ax3.get_legend_handles_labels()
    h2, l2 = ax3_r.get_legend_handles_labels()
    ax3.legend(h1 + h2, l1 + l2, loc="upper left", fontsize=8.0)
    ax3.grid(axis="y", alpha=0.3)

    # Panel 4: 系譜 A (Phase 4 θ* 閉ループ収束 & 効用推移)
    ax4 = axes[1, 1]
    if not theta_df.empty:
        tx = theta_df["cycle"].to_numpy()
        ax4.plot(tx, theta_df["static_utility"], "o--", color="#64748b", lw=2.0, label="Static θ=0.45 総合効用")
        ax4.plot(tx, theta_df["closed_loop_utility"], "s-", color="#0284c7", lw=2.5, label="Closed-Loop θ* 総合効用")
        ax4.set_xticks(tx)
        ax4.set_xticklabels([f"Cycle {c}" for c in tx], fontsize=9)
        ax4.set_ylabel("総合効用スコア")
        ax4_r = ax4.twinx()
        ax4_r.step(tx, theta_df["closed_loop_theta_used"], where="mid", color="#f59e0b", lw=2.2, label="適用閾値 θ*")
        ax4_r.set_ylabel("適用閾値 θ*", color="#d97706")
        ax4_r.set_ylim(0.15, 0.85)
        h1, l1 = ax4.get_legend_handles_labels()
        h2, l2 = ax4_r.get_legend_handles_labels()
        ax4.legend(h1 + h2, l1 + l2, loc="lower right", fontsize=8.2)
    else:
        ax4.text(0.5, 0.5, "系譜A (θ* 閉ループ) データなし", ha="center", va="center", fontsize=11)
    ax4.set_title("4. 系譜A (Phase 4): 推奨閾値 θ* フィードバック収束 ＆ 効用推移", fontsize=11.5, weight="bold")
    ax4.grid(True, alpha=0.3)

    n_veh = int(gen7_df["vehicles"].iloc[0]) if not gen7_df.empty else 0
    mode_name = str(gen7_df["mode"].iloc[0]) if not gen7_df.empty else ""
    fig.suptitle(
        f"PSMP Phase 4 多期間閉ループ（オンライン適応）評価  [対象: {n_veh} 台 / {len(gen7_df)} サイクル / {mode_name}]",
        fontsize=13.5,
        weight="bold",
        y=0.98,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)
    return out_path


def _select_vehicles(train_ep: pd.DataFrame, vehicles_arg: Optional[List[str]], sample_n: int, use_all: bool) -> List[str]:
    if vehicles_arg:
        ids: List[str] = []
        for token in vehicles_arg:
            for part in token.split(","):
                v = part.strip()
                if v and v not in ids:
                    ids.append(v)
        return ids

    meta = train_ep[["vehicle_id", "data_group"]].drop_duplicates()
    if use_all:
        return sorted(meta["vehicle_id"].tolist())
    a_ids = sorted(meta[meta["data_group"] == "A"]["vehicle_id"].tolist())
    b_ids = sorted(meta[meta["data_group"] == "B"]["vehicle_id"].tolist())
    n_a = min(len(a_ids), max(1, int(round(sample_n * len(a_ids) / max(1, len(meta))))))
    n_b = min(len(b_ids), max(0, sample_n - n_a))
    return a_ids[:n_a] + b_ids[:n_b]


def main() -> None:
    parser = argparse.ArgumentParser(description="PSMP Phase 4 Multi-Period Closed-Loop Adaptation Evaluator")
    parser.add_argument("-v", "--vehicles", nargs="+", default=None, help="評価対象車両 ID")
    parser.add_argument("--sample", type=int, default=100, help="層化サンプリング台数 (既定: 100)")
    parser.add_argument("--all", action="store_true", help="全 1,000 台で系譜 B 閉ループ評価")
    parser.add_argument("--cycles", type=int, default=6, help="評価サイクル数 (既定: 6 = 月次)")
    parser.add_argument("--mode", type=str, default="CALIBRATED_SAFE_GUARD", choices=GEN7_MODES, help="Gen 7 制御モード")
    parser.add_argument("--skip-theta", action="store_true", help="系譜 A (θ* 閉ループ) 評価をスキップして高速実行")
    parser.add_argument("--train-csv", type=str, default=os.path.join(REPO_ROOT, "data", "syn548_profile_v4_train.csv.gz"))
    parser.add_argument("--eval-csv", type=str, default=os.path.join(REPO_ROOT, "data", "syn548_profile_v4_eval.csv.gz"))
    parser.add_argument("--out-dir", type=str, default=os.path.join(REPO_ROOT, "outputs"))
    args = parser.parse_args()

    t0 = time.time()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    train_ep = load_episodes(args.train_csv)
    eval_ep = load_episodes(args.eval_csv)
    target_vids = _select_vehicles(train_ep, args.vehicles, args.sample, args.all)

    print("=====================================================================")
    print("PSMP Phase 4 Multi-Period Closed-Loop Adaptation Evaluation")
    print(f"Target Vehicles: {len(target_vids)} | Cycles: {args.cycles} | Mode: {args.mode}")
    print("=====================================================================")

    gen7_df = evaluate_gen7_closed_loop(train_ep, eval_ep, target_vids, mode=args.mode, n_cycles=args.cycles)

    theta_df = pd.DataFrame()
    if not args.skip_theta:
        theta_vids = target_vids[: min(4, len(target_vids))]
        loader = RealTripDataLoader(args.train_csv, args.eval_csv)
        tr_recs, tr_pois = loader.get_train_records(vehicle_ids=theta_vids, max_train_days=90, out_of_home_only=True)
        ev_recs, ev_pois = loader.get_eval_records(vehicle_ids=theta_vids, out_of_home_only=True)
        merged_pois = dict(ev_pois)
        merged_pois.update(tr_pois)
        theta_df = evaluate_theta_closed_loop(
            tr_recs,
            ev_recs,
            merged_pois,
            theta_vids,
            n_cycles=min(args.cycles, 4),
            max_sessions_per_cycle=10,
        )

    gen7_csv = out_dir / "phase4_closed_loop_gen7_cycles.csv"
    theta_csv = out_dir / "phase4_closed_loop_theta_cycles.csv"
    plot_png = out_dir / "phase4_closed_loop_adaptation.png"

    gen7_df.to_csv(gen7_csv, index=False, encoding="utf-8-sig")
    if not theta_df.empty:
        theta_df.to_csv(theta_csv, index=False, encoding="utf-8-sig")
    plot_closed_loop_results(gen7_df, theta_df, plot_png)

    print("\n[Lineage B: Gen 7 Closed-Loop Cycles]")
    print(gen7_df.to_string(index=False))
    if not theta_df.empty:
        print("\n[Lineage A: Phase 4 Theta* Closed-Loop Cycles]")
        print(theta_df.to_string(index=False))
    print(f"\nSaved Gen7 CSV  : {gen7_csv}")
    if not theta_df.empty:
        print(f"Saved Theta CSV : {theta_csv}")
    print(f"Saved chart     : {plot_png}")
    print(f"Elapsed         : {time.time() - t0:.2f}s")


if __name__ == "__main__":
    main()
