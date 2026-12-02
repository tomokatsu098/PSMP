#!/usr/bin/env python3
"""
PSMP Phase 2 Dedicated Benchmark Tool (`tools/evaluations/evaluate_phase2_ig_off_planner.py`)

IG-OFF 初期省電力計画モジュール (`Phase2IGOffPlanner`) を単体で切り出し、
実走行データ (`syn548_profile_v4`) 上で以下を定量評価・可視化する専用ベンチマークツール:
  1. 自宅帰還必要電力量 (kWh / SoC%) と駐車中余剰電力バジェットの算出分布
  2. 無充電帰宅保証率（余剰バジェット >= 0% または ICE/HEV 燃料バックアップ）
  3. 4パワートレイン (BEV / PHEV / HEV / ICE) 別の初期ポリシー分布・安全弁作動率
     - BEV: SoC <= 20% で EMERGENCY_SAVE 強制移行
     - PHEV: 中容量高圧 (15kWh) でのバジェット制約・保護遷移
     - HEV / ICE: 高圧プレ空調・バッテリー温調の常時抑止 & Sentry 低消費 PIR 固定
     - ICE: 10分超駐車で IVI 即時 DEEP_SLEEP（セル始動性死守）
  4. 車載 4 機器 (HVAC / IVI / Battery Thermal / Sentry) の初期省電力移行率
  5. 初期 SoC ストレススイープ (15% 〜 85%) における安全弁・ガード発動曲線

使用例:
  # 層化サンプリング 100 台で評価（高速・既定）
  .venv/bin/python tools/evaluations/evaluate_phase2_ig_off_planner.py

  # 全 1,000 台で評価
  .venv/bin/python tools/evaluations/evaluate_phase2_ig_off_planner.py --all

  # 特定車両を指定して評価
  .venv/bin/python tools/evaluations/evaluate_phase2_ig_off_planner.py -v A00001 B00633
"""

from __future__ import annotations

import argparse
from dataclasses import replace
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

from psmp.config import DriverPreferenceProfile, PowertrainType
from psmp.models.jev_engine import JevDecisionEngine
from psmp.models.vehicle_devices import (
    BatteryThermalState,
    HVACState,
    IVIState,
    PowerPolicyMode,
    SentryState,
    VehicleSimulator,
)
from psmp.phase1_collector_learner import ParkingEventRecord, Phase1CollectorLearner
from psmp.phase2_ig_off_planner import Phase2IGOffPlanner
from tools.data_loaders.real_data_loader import RealTripDataLoader


ALL_POWERTRAINS: Tuple[PowertrainType, ...] = (
    PowertrainType.BEV,
    PowertrainType.PHEV,
    PowertrainType.HEV,
    PowertrainType.ICE,
)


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


def build_powertrain_profile(vehicle_id: str, powertrain: PowertrainType) -> DriverPreferenceProfile:
    """パワートレイン種別ごとの標準車両・ドライバ嗜好プロファイルを生成"""
    if powertrain == PowertrainType.BEV:
        return DriverPreferenceProfile(
            driver_id=vehicle_id,
            name_ja=f"{vehicle_id} (BEV)",
            description_ja="純EV (60kWh / DC-DC 12V連動)",
            powertrain_type=PowertrainType.BEV,
            home_charge_priority_alpha=0.75,
            comfort_priority_beta=0.55,
            allow_enroute_charging=False,
            roc_threshold_theta=0.45,
            min_home_arrival_soc_pct=15.0,
            battery_capacity_kwh=60.0,
            efficiency_km_per_kwh=6.5,
            supports_auto_dcdc_charging=True,
        )
    if powertrain == PowertrainType.PHEV:
        return DriverPreferenceProfile(
            driver_id=vehicle_id,
            name_ja=f"{vehicle_id} (PHEV)",
            description_ja="プラグインHV (15kWh + ガソリン)",
            powertrain_type=PowertrainType.PHEV,
            home_charge_priority_alpha=0.55,
            comfort_priority_beta=0.65,
            allow_enroute_charging=False,
            roc_threshold_theta=0.45,
            min_home_arrival_soc_pct=12.0,
            battery_capacity_kwh=15.0,
            efficiency_km_per_kwh=7.2,
            supports_auto_dcdc_charging=True,
        )
    if powertrain == PowertrainType.HEV:
        return DriverPreferenceProfile(
            driver_id=vehicle_id,
            name_ja=f"{vehicle_id} (HEV)",
            description_ja="ストロングHV (1.8kWh + 12V鉛)",
            powertrain_type=PowertrainType.HEV,
            home_charge_priority_alpha=0.50,
            comfort_priority_beta=0.30,
            allow_enroute_charging=False,
            roc_threshold_theta=0.50,
            min_home_arrival_soc_pct=20.0,
            battery_capacity_kwh=1.8,
            efficiency_km_per_kwh=22.0,
            supports_auto_dcdc_charging=False,
        )
    return DriverPreferenceProfile(
        driver_id=vehicle_id,
        name_ja=f"{vehicle_id} (ICE)",
        description_ja="ガソリン車 (12V鉛のみ / 始動性死守)",
        powertrain_type=PowertrainType.ICE,
        home_charge_priority_alpha=0.50,
        comfort_priority_beta=0.20,
        allow_enroute_charging=False,
        roc_threshold_theta=0.50,
        min_home_arrival_soc_pct=40.0,
        battery_capacity_kwh=0.72,
        efficiency_km_per_kwh=15.0,
        supports_auto_dcdc_charging=False,
    )


def sample_realistic_initial_soc(
    n: int,
    seed: int = 42,
    low_soc_ratio: float = 0.12,
) -> np.ndarray:
    """
    実データに SoC 列がないため、通常利用帯 (35%〜88%) に加え、
    低 SoC ストレス帯 (12%〜28%) を一定割合含めた現実的な初期 SoC を決定的に生成する。
    """
    rng = np.random.default_rng(seed)
    is_low = rng.random(n) < low_soc_ratio
    socs = np.where(
        is_low,
        rng.uniform(12.0, 28.0, size=n),
        rng.uniform(35.0, 88.0, size=n),
    )
    return np.round(socs, 2)


def evaluate_phase2_sessions(
    eval_records: Sequence[ParkingEventRecord],
    phase1: Phase1CollectorLearner,
    powertrains: Sequence[PowertrainType] = ALL_POWERTRAINS,
    assign_realistic_soc: bool = True,
    seed: int = 42,
) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """
    Phase 2 (`Phase2IGOffPlanner.create_initial_plan`) を指定セッション群・全パワートレインで評価する。

    Returns:
      - detail_df: セッション × パワートレイン単位の詳細評価 DataFrame
      - summary_df: パワートレイン別の集計 KPI DataFrame
    """
    jev = JevDecisionEngine(backend_mode="calibrated_local")
    sim = VehicleSimulator()
    planner = Phase2IGOffPlanner(jev, sim)

    records_list = list(eval_records)
    socs = sample_realistic_initial_soc(len(records_list), seed=seed) if assign_realistic_soc else None

    # Phase 1 の分布予測はパワートレイン非依存なので事前に1回だけ計算してキャッシュ
    cached_p1 = []
    for idx, rec in enumerate(records_list):
        poi, stay_dist = phase1.predict_stay_distribution(
            driver_id=rec.driver_id,
            lat=rec.lat,
            lon=rec.lon,
            park_start_dt=rec.park_start_dt,
            is_holiday=rec.is_holiday,
            has_passengers=rec.has_passengers,
        )
        ev = replace(rec, initial_soc_pct=float(socs[idx])) if socs is not None else rec
        cached_p1.append((ev, poi, stay_dist))

    rows: List[Dict[str, object]] = []
    for pt in powertrains:
        profiles_cache: Dict[str, DriverPreferenceProfile] = {}
        for ev, poi, stay_dist in cached_p1:
            prof = profiles_cache.get(ev.driver_id)
            if prof is None:
                prof = build_powertrain_profile(ev.driver_id, pt)
                profiles_cache[ev.driver_id] = prof

            plan, _ = planner.create_initial_plan(ev, prof, poi, stay_dist)
            is_extreme = (ev.ambient_temp_c >= 30.0) or (ev.ambient_temp_c <= 5.0)
            is_hv_capable = pt in (PowertrainType.BEV, PowertrainType.PHEV)
            home_feasible = (plan.available_parking_budget_soc_pct > 0.0) if is_hv_capable else True

            rows.append(
                {
                    "vehicle_id": ev.driver_id,
                    "session_id": ev.session_id,
                    "powertrain": pt.value.upper(),
                    "distance_to_home_km": ev.distance_to_home_km,
                    "ambient_temp_c": ev.ambient_temp_c,
                    "is_extreme_temp": is_extreme,
                    "expected_stay_min": stay_dist.mean_minutes,
                    "actual_stay_min": ev.duration_minutes,
                    "initial_soc_pct": ev.initial_soc_pct,
                    "estimated_home_drive_kwh": plan.estimated_home_drive_kwh,
                    "estimated_home_drive_soc_pct": plan.estimated_home_drive_soc_pct,
                    "required_home_soc_pct": plan.required_home_soc_with_margin_pct,
                    "available_budget_kwh": plan.available_parking_budget_kwh,
                    "available_budget_soc_pct": plan.available_parking_budget_soc_pct,
                    "zero_charge_home_feasible": home_feasible,
                    "policy_mode": plan.policy_mode.value,
                    "emergency_save_triggered": plan.policy_mode == PowerPolicyMode.EMERGENCY_SAVE,
                    "home_range_guard_triggered": plan.policy_mode == PowerPolicyMode.HOME_RANGE_GUARD,
                    "initial_hvac_state": plan.initial_hvac_state.value,
                    "initial_ivi_state": plan.initial_ivi_state.value,
                    "initial_batt_state": plan.initial_batt_state.value,
                    "initial_sentry_state": plan.initial_sentry_state.value,
                    "first_wakeup_check_min": plan.scheduled_first_wakeup_check_min,
                    "precon_intensity": plan.initial_precon_intensity,
                }
            )

    detail_df = pd.DataFrame(rows)
    if detail_df.empty:
        return detail_df, pd.DataFrame()

    summary_rows: List[Dict[str, object]] = []
    for pt in powertrains:
        sub = detail_df[detail_df["powertrain"] == pt.value.upper()]
        if sub.empty:
            continue
        n = len(sub)
        summary_rows.append(
            {
                "powertrain": pt.value.upper(),
                "sessions": n,
                "vehicles": int(sub["vehicle_id"].nunique()),
                "avg_dist_home_km": round(float(sub["distance_to_home_km"].mean()), 2),
                "avg_home_drive_kwh": round(float(sub["estimated_home_drive_kwh"].mean()), 3),
                "avg_budget_kwh": round(float(sub["available_budget_kwh"].mean()), 3),
                "avg_budget_soc_pct": round(float(sub["available_budget_soc_pct"].mean()), 2),
                "zero_charge_home_feasible_pct": round(float(sub["zero_charge_home_feasible"].mean() * 100.0), 2),
                "emergency_save_rate_pct": round(float(sub["emergency_save_triggered"].mean() * 100.0), 2),
                "home_range_guard_rate_pct": round(float(sub["home_range_guard_triggered"].mean() * 100.0), 2),
                "hvac_off_rate_pct": round(float((sub["initial_hvac_state"] == HVACState.OFF.value).mean() * 100.0), 2),
                "hvac_eco_hold_rate_pct": round(float((sub["initial_hvac_state"] == HVACState.ECO_HOLD.value).mean() * 100.0), 2),
                "ivi_deep_sleep_rate_pct": round(float((sub["initial_ivi_state"] == IVIState.DEEP_SLEEP.value).mean() * 100.0), 2),
                "ivi_standby_rate_pct": round(float((sub["initial_ivi_state"] == IVIState.STANDBY.value).mean() * 100.0), 2),
                "batt_off_rate_pct": round(float((sub["initial_batt_state"] == BatteryThermalState.OFF.value).mean() * 100.0), 2),
                "sentry_low_pir_rate_pct": round(float((sub["initial_sentry_state"] == SentryState.LOW_POWER_PIR.value).mean() * 100.0), 2),
                "sentry_full_ai_rate_pct": round(float((sub["initial_sentry_state"] == SentryState.FULL_AI_SENTRY.value).mean() * 100.0), 2),
                "avg_first_wakeup_min": round(float(sub["first_wakeup_check_min"].mean()), 2),
            }
        )

    summary_df = pd.DataFrame(summary_rows)
    return detail_df, summary_df


def evaluate_soc_stress_sweep(
    sample_records: Sequence[ParkingEventRecord],
    phase1: Phase1CollectorLearner,
    soc_grid: Sequence[float] = (15.0, 20.0, 25.0, 30.0, 40.0, 55.0, 70.0, 85.0),
) -> pd.DataFrame:
    """初期 SoC 水準ごとの BEV / PHEV 安全弁・保護モード発動率を計測する"""
    jev = JevDecisionEngine(backend_mode="calibrated_local")
    sim = VehicleSimulator()
    planner = Phase2IGOffPlanner(jev, sim)

    subset = list(sample_records)[:80]
    cached = []
    for rec in subset:
        poi, stay_dist = phase1.predict_stay_distribution(
            rec.driver_id, rec.lat, rec.lon, rec.park_start_dt, rec.is_holiday, rec.has_passengers
        )
        cached.append((rec, poi, stay_dist))

    rows = []
    for pt in (PowertrainType.BEV, PowertrainType.PHEV):
        for soc in soc_grid:
            emerg = 0
            guard = 0
            budget_pos = 0
            for rec, poi, stay_dist in cached:
                ev = replace(rec, initial_soc_pct=float(soc))
                prof = build_powertrain_profile(ev.driver_id, pt)
                plan, _ = planner.create_initial_plan(ev, prof, poi, stay_dist)
                if plan.policy_mode == PowerPolicyMode.EMERGENCY_SAVE:
                    emerg += 1
                if plan.policy_mode == PowerPolicyMode.HOME_RANGE_GUARD:
                    guard += 1
                if plan.available_parking_budget_soc_pct > 0.0:
                    budget_pos += 1
            n = max(1, len(cached))
            rows.append(
                {
                    "powertrain": pt.value.upper(),
                    "soc_pct": soc,
                    "emergency_save_pct": round(emerg / n * 100.0, 2),
                    "home_range_guard_pct": round(guard / n * 100.0, 2),
                    "budget_positive_pct": round(budget_pos / n * 100.0, 2),
                }
            )
    return pd.DataFrame(rows)


def plot_phase2_benchmark(
    detail_df: pd.DataFrame,
    summary_df: pd.DataFrame,
    sweep_df: pd.DataFrame,
    out_path: Path,
) -> Path:
    """Phase 2 IG-OFF ベンチマーク結果の 2x2 可視化チャートを出力する"""
    fig, axes = plt.subplots(2, 2, figsize=(15.5, 10.5), dpi=140)
    plt.subplots_adjust(hspace=0.34, wspace=0.26)

    pts = summary_df["powertrain"].tolist()
    x = np.arange(len(pts))

    # Panel 1: Powertrain別 初期ポリシー分布
    ax1 = axes[0, 0]
    policies = [
        (PowerPolicyMode.COMFORT_FIRST.value, "COMFORT_FIRST", "#38bdf8"),
        (PowerPolicyMode.BALANCED.value, "BALANCED", "#10b981"),
        (PowerPolicyMode.HOME_RANGE_GUARD.value, "HOME_RANGE_GUARD", "#f59e0b"),
        (PowerPolicyMode.EMERGENCY_SAVE.value, "EMERGENCY_SAVE", "#ef4444"),
    ]
    bottom = np.zeros(len(pts))
    for pval, plabel, pcol in policies:
        vals = []
        for pt in pts:
            sub = detail_df[detail_df["powertrain"] == pt]
            vals.append((sub["policy_mode"] == pval).mean() * 100.0 if len(sub) else 0.0)
        ax1.bar(x, vals, bottom=bottom, label=plabel, color=pcol, width=0.55)
        bottom += np.array(vals)
    ax1.set_xticks(x)
    ax1.set_xticklabels(pts, fontsize=10, weight="bold")
    ax1.set_ylabel("セッション割合 (%)")
    ax1.set_ylim(0, 105)
    ax1.set_title("1. パワートレイン別 IG-OFF 初期ポリシー分布", fontsize=11.5, weight="bold")
    ax1.legend(loc="upper right", fontsize=8.2)
    ax1.grid(axis="y", alpha=0.3)

    # Panel 2: 車載4機器の初期省電力移行率
    ax2 = axes[0, 1]
    w = 0.2
    ax2.bar(x - 1.5 * w, summary_df["hvac_off_rate_pct"], width=w, label="HVAC OFF", color="#0284c7")
    ax2.bar(x - 0.5 * w, summary_df["ivi_deep_sleep_rate_pct"], width=w, label="IVI DEEP_SLEEP", color="#0f172a")
    ax2.bar(x + 0.5 * w, summary_df["batt_off_rate_pct"], width=w, label="Batt Thermal OFF", color="#10b981")
    ax2.bar(x + 1.5 * w, summary_df["sentry_low_pir_rate_pct"], width=w, label="Sentry LOW_PIR", color="#8b5cf6")
    ax2.set_xticks(x)
    ax2.set_xticklabels(pts, fontsize=10, weight="bold")
    ax2.set_ylabel("省電力モード移行率 (%)")
    ax2.set_ylim(0, 112)
    ax2.set_title("2. 車載4機器の初期省電力移行率（パワートレイン制約反映）", fontsize=11.5, weight="bold")
    ax2.legend(loc="lower right", fontsize=8.2)
    ax2.grid(axis="y", alpha=0.3)

    # Panel 3: 自宅距離 vs 帰還必要電力量 (BEV / 猛暑・厳冬 1.15x 係数可視化)
    ax3 = axes[1, 0]
    bev_df = detail_df[detail_df["powertrain"] == "BEV"]
    if not bev_df.empty:
        norm_t = bev_df[~bev_df["is_extreme_temp"]]
        ext_t = bev_df[bev_df["is_extreme_temp"]]
        if not norm_t.empty:
            ax3.scatter(
                norm_t["distance_to_home_km"],
                norm_t["estimated_home_drive_kwh"],
                alpha=0.45,
                s=22,
                color="#0284c7",
                label="通常外気温 (係数 1.00x)",
            )
        if not ext_t.empty:
            ax3.scatter(
                ext_t["distance_to_home_km"],
                ext_t["estimated_home_drive_kwh"],
                alpha=0.55,
                s=24,
                color="#ef4444",
                marker="^",
                label="猛暑(>=30℃)/厳冬(<=5℃) (係数 1.15x)",
            )
    ax3.set_xlabel("自宅までの直線距離 (km)")
    ax3.set_ylabel("推定帰還必要電力量 (kWh)")
    ax3.set_title("3. BEV 自宅距離 vs 帰還必要電力量（外気温安全係数）", fontsize=11.5, weight="bold")
    ax3.legend(loc="upper left", fontsize=8.5)
    ax3.grid(True, alpha=0.3)

    # Panel 4: SoC ストレススイープ
    ax4 = axes[1, 1]
    if not sweep_df.empty:
        for pt, col, mk in (("BEV", "#ef4444", "o"), ("PHEV", "#f59e0b", "s")):
            sub = sweep_df[sweep_df["powertrain"] == pt]
            if not sub.empty:
                ax4.plot(
                    sub["soc_pct"],
                    sub["emergency_save_pct"],
                    f"{mk}-",
                    color=col,
                    lw=2.2,
                    label=f"{pt}: EMERGENCY_SAVE (%)",
                )
                ax4.plot(
                    sub["soc_pct"],
                    sub["home_range_guard_pct"],
                    f"{mk}--",
                    color=col,
                    lw=1.7,
                    alpha=0.75,
                    label=f"{pt}: HOME_RANGE_GUARD (%)",
                )
    ax4.axvline(20.0, color="#991b1b", linestyle=":", lw=1.4, label="BEV DC-DC 安全弁閾値 (20%)")
    ax4.set_xlabel("駐車開始時 初期 SoC (%)")
    ax4.set_ylabel("発動率 (%)")
    ax4.set_ylim(-3, 108)
    ax4.set_title("4. 初期 SoC ストレス感度（安全弁・帰還保護モード発動曲線）", fontsize=11.5, weight="bold")
    ax4.legend(loc="upper right", fontsize=7.8)
    ax4.grid(True, alpha=0.3)

    n_veh = int(detail_df["vehicle_id"].nunique()) if not detail_df.empty else 0
    n_ses = int(detail_df["session_id"].nunique()) if not detail_df.empty else 0
    fig.suptitle(
        f"PSMP Phase 2 (IG-OFF 初期計画) 専用ベンチマーク評価  [対象: {n_veh} 台 / {n_ses} 出先セッション × 4 パワートレイン]",
        fontsize=13.5,
        weight="bold",
        y=0.98,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)
    return out_path


def _select_vehicles(train_csv: Path, vehicles_arg: Optional[List[str]], sample_n: int, use_all: bool) -> List[str]:
    if vehicles_arg:
        ids: List[str] = []
        for token in vehicles_arg:
            for part in token.split(","):
                v = part.strip()
                if v and v not in ids:
                    ids.append(v)
        return ids

    df = pd.read_csv(train_csv, usecols=["vehicle_id", "data_group"]).drop_duplicates()
    if use_all:
        return sorted(df["vehicle_id"].tolist())

    # Group A / B の比率を保った層化サンプリング
    a_ids = sorted(df[df["data_group"] == "A"]["vehicle_id"].tolist())
    b_ids = sorted(df[df["data_group"] == "B"]["vehicle_id"].tolist())
    n_a = min(len(a_ids), max(1, int(round(sample_n * len(a_ids) / max(1, len(df))))))
    n_b = min(len(b_ids), max(0, sample_n - n_a))
    return a_ids[:n_a] + b_ids[:n_b]


def main() -> None:
    parser = argparse.ArgumentParser(description="PSMP Phase 2 IG-OFF Planner Benchmark Tool")
    parser.add_argument("-v", "--vehicles", nargs="+", default=None, help="評価対象車両 ID (スペース/カンマ区切り)")
    parser.add_argument("--sample", type=int, default=100, help="層化サンプリング台数 (既定: 100)")
    parser.add_argument("--all", action="store_true", help="全 1,000 台を評価")
    parser.add_argument("--max-sessions-per-vehicle", type=int, default=15, help="車両あたり最大評価セッション数 (0=無制限)")
    parser.add_argument("--train-csv", type=str, default=os.path.join(REPO_ROOT, "data", "syn548_profile_v4_train.csv.gz"))
    parser.add_argument("--eval-csv", type=str, default=os.path.join(REPO_ROOT, "data", "syn548_profile_v4_eval.csv.gz"))
    parser.add_argument("--out-dir", type=str, default=os.path.join(REPO_ROOT, "outputs"))
    args = parser.parse_args()

    t0 = time.time()
    train_csv = Path(args.train_csv)
    eval_csv = Path(args.eval_csv)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    target_vehicles = _select_vehicles(train_csv, args.vehicles, args.sample, args.all)
    print(f"=====================================================================")
    print(f"PSMP Phase 2 Benchmark: IG-OFF Initial Planner & Powertrain Guards")
    print(f"Target Vehicles: {len(target_vehicles)} vehicles")
    print(f"=====================================================================")

    loader = RealTripDataLoader(str(train_csv), str(eval_csv))
    train_recs, train_pois = loader.get_train_records(vehicle_ids=target_vehicles, max_train_days=90, out_of_home_only=True)
    eval_recs, eval_pois = loader.get_eval_records(vehicle_ids=target_vehicles, out_of_home_only=True)

    if args.max_sessions_per_vehicle > 0:
        capped: List[ParkingEventRecord] = []
        counts: Dict[str, int] = {}
        for r in eval_recs:
            c = counts.get(r.driver_id, 0)
            if c < args.max_sessions_per_vehicle:
                capped.append(r)
                counts[r.driver_id] = c + 1
        eval_recs = capped

    phase1 = Phase1CollectorLearner()
    phase1.poi_clusters.update(eval_pois)
    phase1.poi_clusters.update(train_pois)
    for vid in target_vehicles:
        phase1.driver_profiles[vid] = build_powertrain_profile(vid, PowertrainType.BEV)
    phase1.fit(train_recs)

    detail_df, summary_df = evaluate_phase2_sessions(eval_recs, phase1, ALL_POWERTRAINS)
    sweep_df = evaluate_soc_stress_sweep(eval_recs, phase1)

    summary_csv = out_dir / "phase2_ig_off_summary.csv"
    detail_csv = out_dir / "phase2_ig_off_details.csv"
    plot_png = out_dir / "phase2_ig_off_benchmark.png"

    summary_df.to_csv(summary_csv, index=False, encoding="utf-8-sig")
    detail_df.to_csv(detail_csv, index=False, encoding="utf-8-sig")
    plot_phase2_benchmark(detail_df, summary_df, sweep_df, plot_png)

    print("\n[Phase 2 Summary by Powertrain]")
    print(summary_df.to_string(index=False))
    print(f"\nSaved summary : {summary_csv}")
    print(f"Saved details : {detail_csv}")
    print(f"Saved chart   : {plot_png}")
    print(f"Elapsed       : {time.time() - t0:.2f}s")


if __name__ == "__main__":
    main()
