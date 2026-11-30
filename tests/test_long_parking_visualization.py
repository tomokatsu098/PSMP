"""
Unit tests for Long Parking & Regular Slot Analysis Tool (`plot_vehicle_long_parking.py`)
"""

from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import numpy as np
import pandas as pd
import pytest

from tools.evaluations.plot_vehicle_long_parking import (
    VehicleLongParkingMetrics,
    plot_vehicle_long_parking_analysis,
)


def test_vehicle_long_parking_metrics_computation():
    metrics = VehicleLongParkingMetrics(
        vehicle_id="TEST_VEHICLE",
        data_group="A",
        total_eval_episodes=100,
        long_episodes=5,
        long_sleep_hours_per_day=18.0,
        long_unlock_delay_rate=0.0,
        step1_long_pass=True,
        norm_sleep_hours_per_day=14.5,
        norm_unlock_delay_rate=0.5,
        step1_norm_pass=True,
        total_sleep_hours_per_day=19.2,
        total_unlock_delay_rate=0.4,
        spontaneous_episodes=2,
        spontaneous_rate_pct=2.0,
        step2_clean_delay_count=0,
        step2_clean_pass=True,
        step2_theoretical_sleep_hours_per_day=19.2,
        dark_current_reduction_ma=29.6,
        regular_slots_count=45,
        regular_slots_coverage_pct=26.8,
    )

    assert metrics.vehicle_id == "TEST_VEHICLE"
    assert metrics.step1_long_pass is True
    assert metrics.step2_clean_pass is True
    assert metrics.long_sleep_hours_per_day >= 7.0
    assert metrics.step2_clean_delay_count == 0


def test_plot_vehicle_long_parking_analysis_end_to_end():
    metrics = VehicleLongParkingMetrics(
        vehicle_id="TEST_VEHICLE",
        data_group="A",
        total_eval_episodes=50,
        long_episodes=2,
        long_sleep_hours_per_day=18.0,
        long_unlock_delay_rate=0.0,
        step1_long_pass=True,
        norm_sleep_hours_per_day=15.0,
        norm_unlock_delay_rate=0.0,
        step1_norm_pass=True,
        total_sleep_hours_per_day=20.0,
        total_unlock_delay_rate=0.0,
        spontaneous_episodes=1,
        spontaneous_rate_pct=2.0,
        step2_clean_delay_count=0,
        step2_clean_pass=True,
        step2_theoretical_sleep_hours_per_day=20.0,
        dark_current_reduction_ma=30.8,
        regular_slots_count=35,
        regular_slots_coverage_pct=20.8,
    )

    slot_matrix = np.zeros((7, 24), dtype=int)
    slot_matrix[0, 8] = 10  # Mon 8am
    slot_matrix[0, 18] = 8  # Mon 6pm
    slot_matrix[1, 8] = 12  # Tue 8am

    eval_ep = pd.DataFrame([
        {
            "ig_off_time": datetime(2025, 1, 1, 18, 0),
            "next_on": datetime(2025, 1, 4, 18, 0),
            "parking_h": 72.0,
            "on_dow": 5,
            "on_hour": 18,
            "is_long_parking": True,
            "is_spontaneous": False,
            "sleep_h": 54.0,
            "missed_delay": False,
        },
        {
            "ig_off_time": datetime(2025, 1, 5, 20, 0),
            "next_on": datetime(2025, 1, 6, 8, 0),
            "parking_h": 12.0,
            "on_dow": 0,
            "on_hour": 8,
            "is_long_parking": False,
            "is_spontaneous": True,
            "sleep_h": 10.5,
            "missed_delay": True,
        },
    ])

    longest_ep = eval_ep.iloc[0]

    with tempfile.TemporaryDirectory() as tmpdir:
        out_path = Path(tmpdir) / "test_long_parking.png"
        plot_vehicle_long_parking_analysis(
            metrics, slot_matrix, eval_ep, longest_ep, out_path, dpi=100
        )
        assert out_path.exists()
        assert out_path.stat().st_size > 1000
