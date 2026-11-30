#!/usr/bin/env python3
"""
PSMP Vehicle-Specific ROC Curve Generator (`plot_vehicle_roc.py`)
車両IDを指定して、その車両の出先駐車セッションにおけるROC感度特性曲線（ROC-AUC・Brierスコア・動作点閾値スイープ）を出力・可視化するツール。

使用例:
  # 車両 A00001 のROC曲線を生成・画像保存
  python tools/evaluations/plot_vehicle_roc.py --vehicle-id A00001

  # 出力先やサンプルセッション数を指定
  python tools/evaluations/plot_vehicle_roc.py -v B00001 -o outputs/roc_B00001.png -n 50

  # 利用可能な車両ID一覧を確認
  python tools/evaluations/plot_vehicle_roc.py --list-vehicles
"""

import argparse
import os
from pathlib import Path
import sys
from typing import Dict, List, Optional, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

# Core & Tools modules
from psmp.config import DriverPreferenceProfile, POIClusterSpec
from psmp.models.jev_engine import JevDecisionEngine
from psmp.models.lgbm_engine import LightGBMDecisionEngine
from psmp.models.vehicle_devices import VehicleSimulator
from psmp.phase1_collector_learner import Phase1CollectorLearner
from psmp.phase2_ig_off_planner import Phase2IGOffPlanner
from psmp.phase3_parked_monitor import Phase3ParkedMonitor
from psmp.phase4_post_trip_evaluator import Phase4PostTripEvaluator, ROCEvaluationReport
from tools.data_loaders.real_data_loader import RealTripDataLoader


def get_default_data_paths() -> Tuple[Path, Path]:
    """学習データおよび評価データファイルの標準パスを取得"""
    base_dir = Path(__file__).resolve().parents[2]
    train_csv = base_dir / "data" / "syn548_profile_v4_train.csv.gz"
    eval_csv = base_dir / "data" / "syn548_profile_v4_eval.csv.gz"
    return train_csv, eval_csv


def list_available_vehicles(train_csv_path: Path, top_n: int = 20) -> None:
    """データセット内に存在する車両ID一覧と出現頻度を表示"""
    print(f"Loading vehicle list from: {train_csv_path} ...")
    df = pd.read_csv(train_csv_path, usecols=["vehicle_id", "data_group"])
    counts = df.groupby(["vehicle_id", "data_group"]).size().reset_index(name="trip_count")
    total_vehicles = counts["vehicle_id"].nunique()
    print(f"\nTotal Vehicles in dataset: {total_vehicles}")
    print(f"Sample Vehicles (Top {top_n} by trip count):")
    print("-" * 50)
    print(f"{'Vehicle ID':<15} {'Group':<12} {'Trips Count':<12}")
    print("-" * 50)
    for _, row in counts.sort_values("trip_count", ascending=False).head(top_n).iterrows():
        print(f"{row['vehicle_id']:<15} {row['data_group']:<12} {row['trip_count']:<12}")
    print("-" * 50)
    print("Use `--vehicle-id <ID>` to generate ROC curves for any vehicle.\n")


def plot_vehicle_roc_curves(
    report: ROCEvaluationReport,
    vehicle_id: str,
    output_path: Path,
    num_train_sessions: int,
    num_eval_sessions: int,
    dpi: int = 200,
) -> None:
    """指定車両のROC感度特性およびトレードオフ曲線を2パネルでプロット保存"""
    output_path.parent.mkdir(parents=True, exist_ok=True)

    fig, axes = plt.subplots(1, 2, figsize=(14, 5.8), dpi=dpi)
    fig.suptitle(
        f"PSMP Vehicle ROC Performance Report: Vehicle [{vehicle_id}]\n"
        f"(Trained: {num_train_sessions} sessions | Evaluated: {num_eval_sessions} out-of-home sessions)",
        fontsize=13,
        weight="bold",
        y=0.98,
    )

    # -------------------------------------------------------------
    # Panel 1: ROC Curve (EdgeJev vs LightGBM vs Baseline)
    # -------------------------------------------------------------
    ax1 = axes[0]
    ax1.plot(
        report.fpr_curve_jev,
        report.tpr_curve_jev,
        color="#1f77b4",
        lw=2.8,
        label=f"EdgeJev System-1 AI (AUC={report.roc_auc_jev:.4f}, Brier={report.brier_score_jev:.4f})",
    )

    if report.fpr_curve_lgbm and len(report.fpr_curve_lgbm) > 1:
        ax1.plot(
            report.fpr_curve_lgbm,
            report.tpr_curve_lgbm,
            color="#2ca02c",
            lw=2.3,
            linestyle="-.",
            label=f"LightGBM GBDT (AUC={report.roc_auc_lgbm:.4f}, Brier={report.brier_score_lgbm:.4f})",
        )

    if report.fpr_curve_stat and len(report.fpr_curve_stat) > 1:
        ax1.plot(
            report.fpr_curve_stat,
            report.tpr_curve_stat,
            color="#ff7f0e",
            lw=1.8,
            linestyle="--",
            label=f"Coarse Stat Timer (AUC={report.roc_auc_stat_baseline:.4f})",
        )

    # 45度 対角ランダム推測線
    ax1.plot([0, 1], [0, 1], color="gray", lw=1.0, linestyle=":", label="Random Guess (AUC=0.50)")

    # 代表動作点 (θ=0.30, 0.50, 0.70) の散布図プロット
    target_thetas = (0.30, 0.50, 0.70)
    for op in report.operating_points:
        if any(abs(op.theta - t) < 1e-3 for t in target_thetas):
            ax1.scatter([op.fpr_false_alarm], [op.tpr_sensitivity], color="#1f77b4", s=70, zorder=5)
            ax1.annotate(
                f"θ={op.theta:.2f}\n(J={op.youden_j:.2f})",
                (op.fpr_false_alarm, op.tpr_sensitivity),
                textcoords="offset points",
                xytext=(8, -12),
                fontsize=8,
                weight="bold",
                color="#1f77b4",
                bbox=dict(boxstyle="round,pad=0.2", facecolor="white", alpha=0.7, edgecolor="#1f77b4"),
            )

    ax1.set_title("1. ROC Curve (Sensitivity vs False Positive Rate)", fontsize=11, weight="bold")
    ax1.set_xlabel("False Positive Rate (FPR: Premature Wakeup Rate)", fontsize=10)
    ax1.set_ylabel("True Positive Rate (TPR: Ready-on-Return Rate)", fontsize=10)
    ax1.set_xlim(-0.02, 1.02)
    ax1.set_ylim(-0.02, 1.04)
    ax1.grid(True, alpha=0.3)
    ax1.legend(loc="lower right", fontsize=8.5, framealpha=0.9)

    # -------------------------------------------------------------
    # Panel 2: Threshold θ Operating Trade-off (Comfort vs Energy Saving)
    # -------------------------------------------------------------
    ax2 = axes[1]
    sorted_ops = sorted(report.operating_points, key=lambda x: x.theta)
    thetas = [op.theta for op in sorted_ops]
    comforts = [op.avg_comfort_score for op in sorted_ops]
    savings = [op.energy_saving_vs_always_on_pct for op in sorted_ops]
    ready_rates = [op.session_ready_success_rate for op in sorted_ops]

    line1 = ax2.plot(thetas, comforts, "o-", color="#1f77b4", lw=2.4, label="EdgeJev: Avg Comfort Score (0-100)")
    line2 = ax2.plot(thetas, ready_rates, "^--", color="#17becf", lw=1.8, label="EdgeJev: Ready Success Rate (%)")

    ax2_right = ax2.twinx()
    line3 = ax2_right.plot(thetas, savings, "s-", color="#d62728", lw=2.4, label="Power Saving vs Always-On (%)")

    # Youden J 最適点
    best_op = max(sorted_ops, key=lambda x: x.youden_j) if sorted_ops else None
    if best_op:
        ax2.axvline(best_op.theta, color="#2ca02c", linestyle=":", lw=1.8, label=f"Optimal θ*={best_op.theta:.2f}")
        ax2.text(
            best_op.theta,
            20,
            f" Optimal θ*={best_op.theta:.2f}\n (TPR={best_op.tpr_sensitivity:.1%})",
            color="#2ca02c",
            fontsize=8.5,
            weight="bold",
        )

    ax2.set_title("2. Operating Point Trade-off: Comfort vs Power Saving", fontsize=11, weight="bold")
    ax2.set_xlabel("Decision Threshold θ", fontsize=10)
    ax2.set_ylabel("Comfort / Ready Rate (%)", fontsize=10, color="#1f77b4")
    ax2_right.set_ylabel("Energy Saving Rate (%)", fontsize=10, color="#d62728")
    ax2.set_xlim(-0.02, 1.02)
    ax2.set_ylim(0, 105)
    ax2_right.set_ylim(0, 105)
    ax2.grid(True, alpha=0.3)

    # 複合凡例の配置
    lines = line1 + line2 + line3
    labels = [l.get_label() for l in lines]
    ax2.legend(lines, labels, loc="lower left", fontsize=8.0, framealpha=0.9)

    plt.tight_layout(rect=[0, 0, 1, 0.95])
    plt.savefig(output_path, dpi=dpi)
    plt.close()


def run_vehicle_roc_evaluation(
    vehicle_id: str,
    output_path: Optional[Path] = None,
    max_eval_sessions: int = 30,
    max_train_days: int = 365,
    enable_lgbm: bool = True,
    csv_output_path: Optional[Path] = None,
) -> None:
    """指定車両のデータを抽出し、Phase 1〜4 を実行してROC曲線を生成・保存"""
    train_csv, eval_csv = get_default_data_paths()

    if not train_csv.exists() or not eval_csv.exists():
        raise FileNotFoundError(f"Dataset files not found: {train_csv} / {eval_csv}")

    base_dir = Path(__file__).resolve().parents[2]
    if output_path is None:
        output_path = base_dir / "outputs" / f"roc_curve_{vehicle_id}.png"

    print("=" * 70)
    print(f"PSMP Vehicle-Specific ROC Curve Generator: Vehicle [{vehicle_id}]")
    print(f"Train Dataset : {train_csv.name} (Max {max_train_days} days)")
    print(f"Eval Dataset  : {eval_csv.name} (Max {max_eval_sessions} sessions)")
    print(f"Output Plot   : {output_path}")
    print("=" * 70)

    # 1. データロード
    print("\n[Step 1/4] Loading Trip & Parking Data for Vehicle...")
    loader = RealTripDataLoader(str(train_csv), str(eval_csv))

    train_records, train_pois = loader.get_train_records(
        vehicle_ids=[vehicle_id],
        max_train_days=max_train_days,
        out_of_home_only=True,
    )

    eval_records, eval_pois = loader.get_eval_records(
        vehicle_ids=[vehicle_id],
        out_of_home_only=True,
    )

    if not train_records:
        raise ValueError(f"No training records found for vehicle_id='{vehicle_id}'. Use --list-vehicles to check IDs.")

    if not eval_records:
        raise ValueError(f"No evaluation records found for vehicle_id='{vehicle_id}'.")

    # セッション数制限（サンプリング）
    if 0 < max_eval_sessions < len(eval_records):
        eval_records = eval_records[:max_eval_sessions]

    print(f"  -> Extracted {len(train_records)} training parking sessions.")
    print(f"  -> Extracted {len(eval_records)} evaluation parking sessions.")

    # 2. Phase 1 学習 (ECDF & 個人癖プロファイル)
    print("\n[Step 2/4] Fitting Phase 1 Collector & ECDF Distributions...")
    phase1 = Phase1CollectorLearner()
    phase1.poi_clusters.update(train_pois)
    phase1.poi_clusters.update(eval_pois)

    # 該当車両の標準プロファイル生成
    phase1.driver_profiles[vehicle_id] = DriverPreferenceProfile(
        driver_id=vehicle_id,
        name_ja=f"車両_{vehicle_id}",
        description_ja=f"実走行車両 {vehicle_id}",
        home_charge_priority_alpha=0.60,
        comfort_priority_beta=0.60,
        allow_enroute_charging=False,
        roc_threshold_theta=0.50,
        min_home_arrival_soc_pct=15.0,
        battery_capacity_kwh=60.0,
        efficiency_km_per_kwh=6.5,
    )
    phase1.fit(train_records)

    # 3. LightGBM 学習（任意）
    lgbm_engine = None
    if enable_lgbm:
        print("\n[Step 3/4] Fitting LightGBM Benchmark Model...")
        try:
            lgbm_engine = LightGBMDecisionEngine(random_state=42)
            lgbm_engine.fit(train_records, phase1)
            print("  -> LightGBM trained successfully.")
        except Exception as e:
            print(f"  -> [Warning] LightGBM training failed ({e}), continuing with EdgeJev only.")
            lgbm_engine = None
    else:
        print("\n[Step 3/4] Skipping LightGBM benchmark as requested.")

    # 4. Phase 2〜4 構築 & ROC 閾値スイープ評価
    print("\n[Step 4/4] Simulating Parking Sessions & Computing ROC Curves...")
    jev_engine = JevDecisionEngine(backend_mode="calibrated_local")
    vehicle_sim = VehicleSimulator()
    phase2 = Phase2IGOffPlanner(jev_engine, vehicle_sim)
    phase3 = Phase3ParkedMonitor(phase1, jev_engine, vehicle_sim, lgbm_engine=lgbm_engine)
    phase4 = Phase4PostTripEvaluator(phase1, phase2, phase3)

    # 閾値グリッド (0.10 〜 0.90 を 0.05 刻み)
    theta_grid = [round(t, 2) for t in np.linspace(0.10, 0.90, 17)]
    report = phase4.compute_roc_and_threshold_sweep(eval_records, theta_grid=theta_grid)

    # 5. プロット保存
    plot_vehicle_roc_curves(
        report=report,
        vehicle_id=vehicle_id,
        output_path=output_path,
        num_train_sessions=len(train_records),
        num_eval_sessions=len(eval_records),
    )
    print(f"\n[Success] ROC curve image saved to: {output_path}")

    # 6. CSV 保存（要求時）
    if csv_output_path:
        csv_output_path.parent.mkdir(parents=True, exist_ok=True)
        rows = []
        for op in report.operating_points:
            rows.append({
                "vehicle_id": vehicle_id,
                "theta": op.theta,
                "tpr_sensitivity": op.tpr_sensitivity,
                "fpr_false_alarm": op.fpr_false_alarm,
                "youden_j": op.youden_j,
                "session_ready_success_rate": op.session_ready_success_rate,
                "avg_comfort_score": op.avg_comfort_score,
                "avg_energy_wh": op.avg_energy_wh,
                "energy_saving_vs_always_on_pct": op.energy_saving_vs_always_on_pct,
            })
        df_csv = pd.DataFrame(rows)
        df_csv.to_csv(csv_output_path, index=False)
        print(f"[Success] Operating points CSV saved to: {csv_output_path}")

    # 7. コンソール要約表示
    best_op = max(report.operating_points, key=lambda x: x.youden_j) if report.operating_points else None
    op_50 = next((op for op in report.operating_points if abs(op.theta - 0.50) < 1e-3), best_op)

    print("\n" + "=" * 70)
    print(f"Summary for Vehicle [{vehicle_id}]:")
    print(f"  - EdgeJev ROC-AUC : {report.roc_auc_jev:.4f} (Brier Score: {report.brier_score_jev:.4f})")
    if lgbm_engine and report.roc_auc_lgbm > 0:
        print(f"  - LightGBM ROC-AUC: {report.roc_auc_lgbm:.4f} (Brier Score: {report.brier_score_lgbm:.4f})")
    print(f"  - Coarse Stat AUC : {report.roc_auc_stat_baseline:.4f}")
    if best_op:
        print(f"  - Optimal Threshold θ* (Youden J max): θ = {best_op.theta:.2f}")
        print(f"      Sensitivity (TPR) : {best_op.tpr_sensitivity:.1%}")
        print(f"      False Alarm (FPR) : {best_op.fpr_false_alarm:.1%}")
        print(f"      Comfort Score     : {best_op.avg_comfort_score:.1f} / 100")
        print(f"      Power Saving Rate : {best_op.energy_saving_vs_always_on_pct:.1f}%")
    if op_50 and op_50 != best_op:
        print(f"  - Baseline Threshold θ = 0.50:")
        print(f"      Sensitivity (TPR) : {op_50.tpr_sensitivity:.1%}")
        print(f"      Power Saving Rate : {op_50.energy_saving_vs_always_on_pct:.1f}%")
    print("=" * 70 + "\n")


def main():
    parser = argparse.ArgumentParser(
        description="PSMP: Generate ROC Curves and Trade-off Plots for a Specified Vehicle ID."
    )
    parser.add_argument(
        "--vehicle-id",
        "-v",
        type=str,
        help="Target vehicle ID (e.g. A00001, B00001).",
    )
    parser.add_argument(
        "--list-vehicles",
        "-l",
        action="store_true",
        help="List available vehicle IDs in the dataset and exit.",
    )
    parser.add_argument(
        "--output",
        "-o",
        type=str,
        default=None,
        help="Output PNG image path (default: outputs/roc_curve_<vehicle_id>.png).",
    )
    parser.add_argument(
        "--max-eval-sessions",
        "-n",
        type=int,
        default=30,
        help="Max evaluation sessions to evaluate (default: 30, set 0 for all).",
    )
    parser.add_argument(
        "--train-days",
        "-d",
        type=int,
        default=365,
        help="Max training history days (default: 365).",
    )
    parser.add_argument(
        "--no-lgbm",
        action="store_true",
        help="Skip LightGBM benchmark fitting for faster evaluation.",
    )
    parser.add_argument(
        "--csv",
        type=str,
        default=None,
        help="Optional path to save operating points metrics table as CSV.",
    )

    args = parser.parse_args()

    train_csv, _ = get_default_data_paths()

    if args.list_vehicles:
        list_available_vehicles(train_csv)
        return

    if not args.vehicle_id:
        parser.print_help()
        print("\n[Error] Please specify --vehicle-id <ID> (or use --list-vehicles).")
        sys.exit(1)

    out_path = Path(args.output) if args.output else None
    csv_path = Path(args.csv) if args.csv else None

    run_vehicle_roc_evaluation(
        vehicle_id=args.vehicle_id,
        output_path=out_path,
        max_eval_sessions=args.max_eval_sessions,
        max_train_days=args.train_days,
        enable_lgbm=not args.no_lgbm,
        csv_output_path=csv_path,
    )


if __name__ == "__main__":
    main()
