#!/usr/bin/env python3
"""
PSMP Vehicle-Specific ROC Curve Generator (`plot_vehicle_roc.py`)
車両IDを指定して、その車両の出先駐車セッションにおける最新アルゴリズム (PSMP_Gen7) および
歴代検討アルゴリズム (LightGBM Gen2, Jev System-1 Gen1, Coarse Stat Gen0) の
ROC感度特性曲線（ROC-AUC・Brierスコア・動作点閾値スイープ）を出力・可視化するツール。

使用例:
  # 車両 A00001 のROC曲線を生成・画像保存
  python tools/evaluations/plot_vehicle_roc.py --vehicle-id A00001

  # 出力先やサンプルセッション数を指定
  python tools/evaluations/plot_vehicle_roc.py -v B00741 -o outputs/roc_B00741.png -n 50

  # 利用可能な車両ID一覧を確認
  python tools/evaluations/plot_vehicle_roc.py --list-vehicles
"""

import argparse
from pathlib import Path
import pickle
import sys
from typing import Dict, List, Optional, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

# 日本語フォント設定
plt.rcParams["font.sans-serif"] = ["Noto Sans CJK JP", "DejaVu Sans", "Arial"]
plt.rcParams["axes.unicode_minus"] = False

# Core & Tools modules
from psmp import LATEST_ALGO_FULL_NAME, LATEST_ALGO_GEN
from psmp.config import DriverPreferenceProfile, POIClusterSpec
from psmp.models.jev_engine import JevDecisionEngine
from psmp.models.lgbm_engine import LightGBMDecisionEngine
from psmp.models.vehicle_devices import VehicleSimulator
from psmp.phase1_collector_learner import Phase1CollectorLearner
from psmp.phase2_ig_off_planner import Phase2IGOffPlanner
from psmp.phase3_parked_monitor import Phase3ParkedMonitor
from psmp.phase4_post_trip_evaluator import Phase4PostTripEvaluator, ROCEvaluationReport
from tools.data_loaders.real_data_loader import RealTripDataLoader


# 最新 Footprint 世代名 (Gen 7 = 最新)
LATEST_GEN_FULL_NAME = LATEST_ALGO_FULL_NAME
LATEST_GEN_SHORT_NAME = LATEST_ALGO_GEN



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


def get_or_train_global_lgbm(
    train_csv_path: Path,
    cache_path: Optional[Path] = None,
    sample_vehicle_count: int = 15,
) -> Optional[LightGBMDecisionEngine]:
    """
    全車統計 LightGBM モデル (Gen 0 deep7 Baseline 相当) を取得または学習・キャッシュする。
    15台程度のクロストリップ履歴から共通GBDTモデルを構築し、車両非依存のベースラインとして機能する。
    """
    if cache_path is None:
        base_dir = Path(__file__).resolve().parents[2]
        cache_path = base_dir / "outputs" / "models" / "deep7_global_lgbm.pkl"

    if cache_path.exists():
        try:
            with open(cache_path, "rb") as f:
                model = pickle.load(f)
            print(f"  -> Loaded cached Gen 0 (deep7 Global LightGBM) from: {cache_path}")
            return model
        except Exception as e:
            print(f"  -> [Warning] Failed to load cached global LGBM ({e}), retraining...")

    print(f"  -> Training Gen 0 (deep7 Global LightGBM) on {sample_vehicle_count} vehicles sample...")
    try:
        loader = RealTripDataLoader(str(train_csv_path))
        sample_vids = [f"A{i:05d}" for i in range(1, sample_vehicle_count + 1)]
        records, pois = loader.get_train_records(
            vehicle_ids=sample_vids, max_train_days=90, out_of_home_only=True
        )
        if not records:
            return None
        phase1_global = Phase1CollectorLearner()
        phase1_global.poi_clusters.update(pois)
        for vid in sample_vids:
            phase1_global.driver_profiles[vid] = DriverPreferenceProfile(
                driver_id=vid,
                name_ja=f"車両_{vid}",
                description_ja="全車モデル用プロファイル",
            )
        phase1_global.fit(records)
        model = LightGBMDecisionEngine(random_state=42)
        model.fit(records, phase1_global)

        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with open(cache_path, "wb") as f:
            pickle.dump(model, f)
        print(f"  -> Gen 0 (deep7 Global LightGBM) trained & cached to: {cache_path}")
        return model
    except Exception as e:
        print(f"  -> [Warning] Global LightGBM training failed ({e}), continuing without it.")
        return None


def plot_vehicle_roc_curves(
    report: ROCEvaluationReport,
    vehicle_id: str,
    output_path: Path,
    num_train_sessions: int,
    num_eval_sessions: int,
    dpi: int = 200,
) -> None:
    """指定車両のROC感度特性、PR曲線、およびトレードオフ曲線を3パネルでプロット保存"""
    output_path.parent.mkdir(parents=True, exist_ok=True)

    fig, axes = plt.subplots(1, 3, figsize=(20, 5.8), dpi=dpi)
    fig.suptitle(
        f"PSMP Vehicle Performance Report: Vehicle [{vehicle_id}]\n"
        f"(Trained: {num_train_sessions} sessions | Evaluated: {num_eval_sessions} out-of-home sessions)",
        fontsize=13,
        weight="bold",
        y=0.98,
    )

    # -------------------------------------------------------------
    # Panel 1: ROC Curve (PSMP_Gen6 vs LightGBM Gen2 vs Jev Gen1 vs Stat Gen0)
    # -------------------------------------------------------------
    ax1 = axes[0]

    # ① PSMP Gen 6 (最新アルゴ: ECDF Hazard + EdgeJev + ColdStart + SafetyGuards)
    if report.fpr_curve_gen6 and len(report.fpr_curve_gen6) > 1:
        ax1.plot(
            report.fpr_curve_gen6,
            report.tpr_curve_gen6,
            color="#1f77b4",
            lw=3.0,
            label=f"{LATEST_GEN_FULL_NAME} : AUC={report.roc_auc_gen6:.4f}, Brier={report.brier_score_gen6:.4f}",
            zorder=5,
        )

    # ② Gen 2: 車両個別のLightGBM (機械学習ベンチマーク)
    if report.fpr_curve_lgbm and len(report.fpr_curve_lgbm) > 1:
        ax1.plot(
            report.fpr_curve_lgbm,
            report.tpr_curve_lgbm,
            color="#2ca02c",
            lw=2.3,
            linestyle="-.",
            label=f"Gen 2 (車両個別のLightGBM : AUC={report.roc_auc_lgbm:.4f}, Brier={report.brier_score_lgbm:.4f})",
            zorder=4,
        )

    # ③ Gen 1: EdgeJev + Heuristic
    if report.fpr_curve_jev and len(report.fpr_curve_jev) > 1:
        ax1.plot(
            report.fpr_curve_jev,
            report.tpr_curve_jev,
            color="#9467bd",
            lw=1.8,
            linestyle="--",
            label=f"Gen 1 (EdgeJev + Heuristic : AUC={report.roc_auc_jev:.4f}, Brier={report.brier_score_jev:.4f})",
            zorder=3,
        )

    # ④ Gen 0: 全車統計 LightGBM (deep7 Baseline)
    if report.fpr_curve_deep7_global and len(report.fpr_curve_deep7_global) > 1:
        ax1.plot(
            report.fpr_curve_deep7_global,
            report.tpr_curve_deep7_global,
            color="#8c564b",
            lw=1.8,
            linestyle=":",
            label=f"Gen 0 (全車統計 LightGBM : AUC={report.roc_auc_deep7_global:.4f}, Brier={report.brier_score_deep7_global:.4f})",
            zorder=2,
        )

    # ⑤ 古典手法１: 全車ガウス分布 Coarse POI Timer
    if report.fpr_curve_stat and len(report.fpr_curve_stat) > 1:
        ax1.plot(
            report.fpr_curve_stat,
            report.tpr_curve_stat,
            color="#ff7f0e",
            lw=1.5,
            linestyle=":",
            label=f"古典手法１ (全車ガウス分布 Coarse POI Timer : AUC={report.roc_auc_stat_baseline:.4f})",
            zorder=1,
        )

    # 45度 対角ランダム推測線
    ax1.plot([0, 1], [0, 1], color="gray", lw=1.0, linestyle=":", label="Random Guess (AUC=0.50)", zorder=0)

    # Gen 6 の代表動作点 (θ=0.30, 0.50, 0.70) の散布図プロット
    target_ops = report.operating_points_gen6 if report.operating_points_gen6 else report.operating_points
    target_thetas = (0.30, 0.50, 0.70)
    for op in target_ops:
        if any(abs(op.theta - t) < 1e-3 for t in target_thetas):
            ax1.scatter([op.fpr_false_alarm], [op.tpr_sensitivity], color="#1f77b4", s=70, zorder=5)
            ax1.annotate(
                f"{LATEST_GEN_SHORT_NAME}\nθ={op.theta:.2f} (J={op.youden_j:.2f})",
                (op.fpr_false_alarm, op.tpr_sensitivity),
                textcoords="offset points",
                xytext=(8, -12),
                fontsize=8,
                weight="bold",
                color="#1f77b4",
                bbox=dict(boxstyle="round,pad=0.2", facecolor="white", alpha=0.8, edgecolor="#1f77b4"),
            )

    ax1.set_title(f"1. ROC Curve: {LATEST_GEN_SHORT_NAME} vs Benchmarks", fontsize=11, weight="bold")
    ax1.set_xlabel("False Positive Rate (FPR: Premature Wakeup Rate)", fontsize=10)
    ax1.set_ylabel("True Positive Rate (TPR: Ready-on-Return Rate)", fontsize=10)
    ax1.set_xlim(-0.02, 1.02)
    ax1.set_ylim(-0.02, 1.04)
    ax1.grid(True, alpha=0.3)
    ax1.legend(loc="lower right", fontsize=7.5, framealpha=0.9)

    # -------------------------------------------------------------
    # Panel 2: Precision-Recall (PR) Curve
    # -------------------------------------------------------------
    ax2 = axes[1]

    # Iso-F1 等高線 (F1 = 0.2, 0.4, 0.6, 0.8)
    for f_score in [0.2, 0.4, 0.6, 0.8]:
        x_vals = np.linspace(0.01, 1.0, 100)
        denom = 2 * x_vals - f_score
        valid = denom > 1e-4
        y_vals = np.zeros_like(x_vals)
        y_vals[valid] = (f_score * x_vals[valid]) / denom[valid]
        mask = valid & (y_vals <= 1.0) & (y_vals >= 0.0)
        if np.any(mask):
            ax2.plot(x_vals[mask], y_vals[mask], color="gray", alpha=0.25, linestyle=":", lw=0.9, zorder=0)
            last_x = x_vals[mask][-1]
            last_y = y_vals[mask][-1]
            if last_x > 0.35 and last_y > 0.05:
                ax2.text(last_x - 0.04, min(0.98, last_y + 0.015), f"F1={f_score:.1f}", color="gray", alpha=0.55, fontsize=7)

    # ① PSMP Gen 6
    if report.recall_curve_gen6 and len(report.recall_curve_gen6) > 1:
        ax2.plot(
            report.recall_curve_gen6,
            report.precision_curve_gen6,
            color="#1f77b4",
            lw=3.0,
            label=f"{LATEST_GEN_SHORT_NAME} : PR-AUC={report.pr_auc_gen6:.4f}, Max F1={report.max_f1_gen6:.3f}",
            zorder=5,
        )

    # ② Gen 2: 車両個別のLightGBM
    if report.recall_curve_lgbm and len(report.recall_curve_lgbm) > 1:
        ax2.plot(
            report.recall_curve_lgbm,
            report.precision_curve_lgbm,
            color="#2ca02c",
            lw=2.3,
            linestyle="-.",
            label=f"Gen 2 (個別LightGBM) : PR-AUC={report.pr_auc_lgbm:.4f}, Max F1={report.max_f1_lgbm:.3f}",
            zorder=4,
        )

    # ③ Gen 1: EdgeJev + Heuristic
    if report.recall_curve_jev and len(report.recall_curve_jev) > 1:
        ax2.plot(
            report.recall_curve_jev,
            report.precision_curve_jev,
            color="#9467bd",
            lw=1.8,
            linestyle="--",
            label=f"Gen 1 (EdgeJev) : PR-AUC={report.pr_auc_jev:.4f}, Max F1={report.max_f1_jev:.3f}",
            zorder=3,
        )

    # ④ Gen 0: 全車統計 LightGBM [deep7]
    if report.recall_curve_deep7_global and len(report.recall_curve_deep7_global) > 1:
        ax2.plot(
            report.recall_curve_deep7_global,
            report.precision_curve_deep7_global,
            color="#8c564b",
            lw=1.8,
            linestyle=":",
            label=f"Gen 0 (全車統計 LightGBM) : PR-AUC={report.pr_auc_deep7_global:.4f}, Max F1={report.max_f1_deep7_global:.3f}",
            zorder=2,
        )

    # ⑤ 古典手法１: 全車ガウス分布 Coarse POI Timer
    if report.recall_curve_stat and len(report.recall_curve_stat) > 1:
        ax2.plot(
            report.recall_curve_stat,
            report.precision_curve_stat,
            color="#ff7f0e",
            lw=1.5,
            linestyle=":",
            label=f"古典手法１ (全車ガウス分布 Coarse POI Timer) : PR-AUC={report.pr_auc_stat:.4f}, Max F1={report.max_f1_stat:.3f}",
            zorder=1,
        )

    # No Skill 水平基準線 (陽性率 prevalence)
    ax2.axhline(
        report.positive_ratio,
        color="gray",
        lw=1.0,
        linestyle=":",
        label=f"No Skill (Prevalence={report.positive_ratio:.1%})",
        zorder=0,
    )

    ax2.set_title("2. Precision-Recall Curve (PR)", fontsize=11, weight="bold")
    ax2.set_xlabel("Recall (TPR: Ready-on-Return Rate)", fontsize=10)
    ax2.set_ylabel("Precision (Positive Predictive Value)", fontsize=10)
    ax2.set_xlim(-0.02, 1.02)
    ax2.set_ylim(-0.02, 1.04)
    ax2.grid(True, alpha=0.3)
    ax2.legend(loc="upper right", fontsize=7.5, framealpha=0.9)

    # -------------------------------------------------------------
    # Panel 3: Threshold θ Operating Trade-off (Gen 6)
    # -------------------------------------------------------------
    ax3 = axes[2]
    sorted_ops = sorted(target_ops, key=lambda x: x.theta)
    thetas = [op.theta for op in sorted_ops]
    comforts = [op.avg_comfort_score for op in sorted_ops]
    savings = [op.energy_saving_vs_always_on_pct for op in sorted_ops]
    ready_rates = [op.session_ready_success_rate for op in sorted_ops]

    line1 = ax3.plot(thetas, comforts, "o-", color="#1f77b4", lw=2.4, label=f"{LATEST_GEN_SHORT_NAME}: Comfort Score (0-100)")
    line2 = ax3.plot(thetas, ready_rates, "^--", color="#17becf", lw=1.8, label=f"{LATEST_GEN_SHORT_NAME}: Ready Rate (%)")

    ax3_right = ax3.twinx()
    line3 = ax3_right.plot(thetas, savings, "s-", color="#d62728", lw=2.4, label=f"{LATEST_GEN_SHORT_NAME}: Power Saving Rate (%)")

    # Youden J 最適動作点
    best_op = max(sorted_ops, key=lambda x: x.youden_j) if sorted_ops else None
    if best_op:
        ax3.axvline(best_op.theta, color="#2ca02c", linestyle=":", lw=2.0, label=f"Optimal θ* = {best_op.theta:.2f}")
        ax3.text(
            best_op.theta + 0.02,
            20,
            f" Optimal θ* = {best_op.theta:.2f}\n"
            f" TPR = {best_op.tpr_sensitivity:.1%}\n"
            f" Prec = {best_op.precision:.1%}\n"
            f" F1 = {best_op.f1_score:.3f}\n"
            f" Saving = {best_op.energy_saving_vs_always_on_pct:.1f}%",
            color="#2ca02c",
            fontsize=8.0,
            weight="bold",
            bbox=dict(boxstyle="round,pad=0.2", facecolor="white", alpha=0.85, edgecolor="#2ca02c"),
        )

    ax3.set_title(f"3. {LATEST_GEN_SHORT_NAME}: Comfort vs Power Saving", fontsize=11, weight="bold")
    ax3.set_xlabel("Decision Threshold θ", fontsize=10)
    ax3.set_ylabel("Comfort / Ready Rate (%)", fontsize=10, color="#1f77b4")
    ax3_right.set_ylabel("Power Saving vs Always-On (%)", fontsize=10, color="#d62728")
    ax3.set_xlim(-0.02, 1.02)
    ax3.set_ylim(0, 105)
    ax3_right.set_ylim(0, 105)
    ax3.grid(True, alpha=0.3)

    # 複合凡例の配置
    lines = line1 + line2 + line3
    labels = [l.get_label() for l in lines]
    ax3.legend(lines, labels, loc="lower left", fontsize=8.0, framealpha=0.9)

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

    print("=" * 75)
    print(f"PSMP Vehicle ROC Performance Evaluator: Vehicle [{vehicle_id}]")
    print(f"Latest Engine : {LATEST_GEN_FULL_NAME}")
    print(f"Train Dataset : {train_csv.name} (Max {max_train_days} days)")
    print(f"Eval Dataset  : {eval_csv.name} (Max {max_eval_sessions} sessions)")
    print(f"Output Plot   : {output_path}")
    print("=" * 75)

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
    global_lgbm_engine = None
    if enable_lgbm:
        print("\n[Step 3/4] Fitting LightGBM Benchmark Models (Gen 2 Personal & Gen 0 Global)...")
        try:
            lgbm_engine = LightGBMDecisionEngine(random_state=42)
            lgbm_engine.fit(train_records, phase1)
            print("  -> Gen 2 (車両個別のLightGBM) trained successfully.")
        except Exception as e:
            print(f"  -> [Warning] Personal LightGBM training failed ({e}), continuing without it.")
            lgbm_engine = None
        global_lgbm_engine = get_or_train_global_lgbm(train_csv)
    else:
        print("\n[Step 3/4] Skipping LightGBM benchmark as requested.")

    # 4. Phase 2〜4 構築 & ROC 閾値スイープ評価
    print("\n[Step 4/4] Simulating Parking Sessions & Computing ROC Curves...")
    jev_engine = JevDecisionEngine(backend_mode="calibrated_local")
    vehicle_sim = VehicleSimulator()
    phase2 = Phase2IGOffPlanner(jev_engine, vehicle_sim)
    phase3 = Phase3ParkedMonitor(
        phase1,
        jev_engine,
        vehicle_sim,
        lgbm_engine=lgbm_engine,
        global_lgbm_engine=global_lgbm_engine,
    )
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
    target_ops = report.operating_points_gen6 if report.operating_points_gen6 else report.operating_points
    if csv_output_path:
        csv_output_path.parent.mkdir(parents=True, exist_ok=True)
        rows = []
        for op in target_ops:
            rows.append({
                "vehicle_id": vehicle_id,
                "strategy": op.model_name,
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
    best_op = max(target_ops, key=lambda x: x.youden_j) if target_ops else None
    op_50 = next((op for op in target_ops if abs(op.theta - 0.50) < 1e-3), best_op)

    print("\n" + "=" * 75)
    print(f"Summary for Vehicle [{vehicle_id}]:")
    print(f"  ★ {LATEST_GEN_FULL_NAME}:")
    print(f"      ROC-AUC           : {report.roc_auc_gen6:.4f} (Brier Score: {report.brier_score_gen6:.4f})")
    print(f"      PR-AUC (AP)       : {report.pr_auc_gen6:.4f} (No-Skill Baseline: {report.positive_ratio:.1%})")
    print(f"      Max F1 Score      : {report.max_f1_gen6:.4f}")
    if best_op:
        print(f"      Optimal Threshold : θ* = {best_op.theta:.2f} (Youden J = {best_op.youden_j:.2f})")
        print(f"        Sensitivity(TPR): {best_op.tpr_sensitivity:.1%}")
        print(f"        Precision       : {best_op.precision:.1%}")
        print(f"        F1 Score        : {best_op.f1_score:.4f}")
        print(f"        False Alarm(FPR): {best_op.fpr_false_alarm:.1%}")
        print(f"        Comfort Score   : {best_op.avg_comfort_score:.1f} / 100 (Ready: {best_op.session_ready_success_rate:.1f}%)")
        print(f"        Power Saving    : {best_op.energy_saving_vs_always_on_pct:.1f}%")
    if op_50 and op_50 != best_op:
        print(f"      Baseline θ = 0.50 : TPR={op_50.tpr_sensitivity:.1%}, Prec={op_50.precision:.1%}, F1={op_50.f1_score:.4f}, Power Saving={op_50.energy_saving_vs_always_on_pct:.1f}%")

    print(f"\n  [Historical & Benchmark Comparisons (ROC-AUC / PR-AUC / Max F1)]")
    if lgbm_engine and report.roc_auc_lgbm > 0:
        print(f"  - Gen 2 (車両個別のLightGBM)                      : ROC-AUC = {report.roc_auc_lgbm:.4f}, PR-AUC = {report.pr_auc_lgbm:.4f}, Max F1 = {report.max_f1_lgbm:.4f} (Brier = {report.brier_score_lgbm:.4f})")
    print(f"  - Gen 1 (EdgeJev + Heuristic)                     : ROC-AUC = {report.roc_auc_jev:.4f}, PR-AUC = {report.pr_auc_jev:.4f}, Max F1 = {report.max_f1_jev:.4f} (Brier = {report.brier_score_jev:.4f})")
    if global_lgbm_engine and report.roc_auc_deep7_global > 0:
        print(f"  - Gen 0 (全車統計 LightGBM)                       : ROC-AUC = {report.roc_auc_deep7_global:.4f}, PR-AUC = {report.pr_auc_deep7_global:.4f}, Max F1 = {report.max_f1_deep7_global:.4f} (Brier = {report.brier_score_deep7_global:.4f})")
    print(f"  - 古典手法１ (全車ガウス分布 Coarse POI Timer)    : ROC-AUC = {report.roc_auc_stat_baseline:.4f}, PR-AUC = {report.pr_auc_stat:.4f}, Max F1 = {report.max_f1_stat:.4f}")
    print("=" * 75 + "\n")


def main():
    parser = argparse.ArgumentParser(
        description=f"PSMP: Generate ROC Curves for Vehicle ID comparing {LATEST_GEN_SHORT_NAME} vs Historical Benchmarks."
    )
    parser.add_argument(
        "--vehicle-id",
        "-v",
        type=str,
        help="Target vehicle ID (e.g. A00001, B00741).",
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
