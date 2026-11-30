"""
Unit tests for ECDF Evaluation & Visualization Tool (`plot_vehicle_ecdf.py`)
"""

from datetime import datetime
import numpy as np
import pytest

from psmp.phase1_collector_learner import ParkingEventRecord
from tools.evaluations.plot_vehicle_ecdf import (
    compute_bimodality_coefficient,
    compute_hazard_curve_ecdf,
    compute_hazard_curve_gaussian,
    compute_ks_and_wasserstein,
    evaluate_vehicle_ecdf,
)


def test_bimodality_coefficient():
    # 1. 単峰性データ (正規分布) -> BC < 0.555
    rng = np.random.default_rng(42)
    unimodal_data = rng.normal(loc=60.0, scale=10.0, size=500)
    bc_unimodal = compute_bimodality_coefficient(unimodal_data)
    assert bc_unimodal < 0.555, f"Expected unimodal BC < 0.555, got {bc_unimodal}"

    # 2. 顕著な多峰性データ (2峰混合: 短時間20分 + 長時間80分) -> BC > 0.555
    mode1 = rng.normal(loc=20.0, scale=4.0, size=250)
    mode2 = rng.normal(loc=80.0, scale=4.0, size=250)
    bimodal_data = np.concatenate([mode1, mode2])
    bc_bimodal = compute_bimodality_coefficient(bimodal_data)
    assert bc_bimodal > 0.555, f"Expected bimodal BC > 0.555, got {bc_bimodal}"


def test_ks_and_wasserstein():
    rng = np.random.default_rng(42)
    data = rng.normal(loc=50.0, scale=10.0, size=300)
    ks_stat, pval, w1 = compute_ks_and_wasserstein(data, mu=50.0, sigma=10.0)
    assert 0.0 <= ks_stat <= 0.15
    assert pval > 0.05
    assert w1 >= 0.0


def test_ecdf_hazard_curve_and_tail_guard():
    durations = np.array([10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 120.0, 180.0])
    t_grid = np.array([0.0, 15.0, 45.0, 100.0, 200.0])

    hazards = compute_hazard_curve_ecdf(durations, t_grid, horizon_minutes=20.0)
    assert len(hazards) == len(t_grid)
    assert np.all(hazards >= 0.005)
    assert np.all(hazards <= 0.995)

    # 実績最大値 (180分) を超えた t=200分では、C99/Rust仕様の尾部安全弁 (0.995) が発動することを確認
    assert hazards[-1] == 0.995


def test_evaluate_vehicle_ecdf_end_to_end():
    sample_records = [
        ParkingEventRecord(
            session_id=f"SES_{i}",
            driver_id="TEST_VEHICLE",
            poi_id=f"POI_{(i % 3) + 1}",
            lat=35.68,
            lon=139.76,
            park_start_dt=datetime(2025, 1, 1, 10, 0),
            departure_dt=datetime(2025, 1, 1, 10, 30),
            duration_minutes=float(15.0 if (i % 2 == 0) else 120.0),
            day_of_week=0,
            is_holiday=False,
            hour_of_day=10,
            season="spring_autumn",
            ambient_temp_c=20.0,
            has_passengers=False,
            initial_soc_pct=60.0,
            distance_to_home_km=5.0,
        )
        for i in range(50)
    ]

    metrics, sorted_durs, ecdf_y, t_grid, ecdf_h, gauss_h, coarse_h = evaluate_vehicle_ecdf(
        "TEST_VEHICLE", sample_records, horizon_minutes=20.0
    )

    assert metrics.vehicle_id == "TEST_VEHICLE"
    assert metrics.total_sessions == 50
    assert metrics.duration_min == 15.0
    assert metrics.duration_max == 120.0
    assert metrics.is_multimodal is True  # 15分と120分の2極化
    assert len(metrics.poi_summaries) == 3
    assert len(sorted_durs) == 50
    assert len(ecdf_y) == 50
    assert len(ecdf_h) == len(t_grid)
