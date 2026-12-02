"""Unit tests for Phase 4 multi-period closed-loop evaluation tool (`evaluate_phase4_closed_loop.py`)."""

from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from psmp.config import DEFAULT_POI_CLUSTERS
from psmp.phase1_collector_learner import ParkingEventRecord
from tools.evaluations.evaluate_phase4_closed_loop import (
    evaluate_gen7_closed_loop,
    evaluate_theta_closed_loop,
    plot_closed_loop_results,
    split_eval_into_cycles,
)


def _make_drift_episodes(vehicle_id: str, start_dt: datetime, n_days: int, departure_hour: int) -> pd.DataFrame:
    rows = []
    for d in range(n_days):
        off_dt = start_dt + timedelta(days=d)
        on_dt = (off_dt + timedelta(days=1)).replace(hour=departure_hour, minute=0)
        park_min = (on_dt - off_dt).total_seconds() / 60.0
        rows.append(
            {
                "vehicle_id": vehicle_id,
                "data_group": "A",
                "ig_off_time": off_dt,
                "next_on": on_dt,
                "parking_min": park_min,
                "parking_h": park_min / 60.0,
                "is_home": True,
                "is_long": park_min / 60.0 >= 72.0,
                "off_dow": off_dt.weekday(),
                "off_hour": off_dt.hour,
                "off_min_in_hour": float(off_dt.minute),
                "on_dow": on_dt.weekday(),
                "on_hour": on_dt.hour,
                "is_offday": int(off_dt.weekday() >= 5),
            }
        )
    return pd.DataFrame(rows)


def test_gen7_closed_loop_adapts_to_schedule_drift(tmp_path: Path):
    # Train: 毎日 8:00 発進。Eval: 生活リズムがドリフトして毎日 14:00 発進に変化！
    train_ep = _make_drift_episodes("V_DRIFT_01", datetime(2025, 4, 1, 22, 0), n_days=40, departure_hour=8)
    eval_ep = _make_drift_episodes("V_DRIFT_01", datetime(2026, 4, 1, 22, 0), n_days=60, departure_hour=14)

    cycles = split_eval_into_cycles(eval_ep, n_cycles=3)
    assert len(cycles) == 3

    df = evaluate_gen7_closed_loop(
        train_ep, eval_ep, ["V_DRIFT_01"], mode="CALIBRATED_BALANCED", n_cycles=3
    )
    assert len(df) == 3

    # Cycle 1 は Static と同じ（まだ評価実績のフィードバック前）
    assert df.iloc[0]["static_delay_rate_pct"] == df.iloc[0]["online_delay_rate_pct"]
    # Cycle 2 以降は 14:00 発進を学習して閉ループ側が大幅に遅延率を改善すること
    assert df.iloc[1]["online_delay_rate_pct"] < df.iloc[1]["static_delay_rate_pct"]
    assert df.iloc[2]["online_delay_rate_pct"] < df.iloc[2]["static_delay_rate_pct"]

    # 系譜 A (θ* 閉ループ) のスモークテスト
    poi = DEFAULT_POI_CLUSTERS["POI_SUPER_02"]
    train_recs = []
    eval_recs = []
    for i in range(12):
        st = datetime(2025, 6, 1, 10, 0) + timedelta(days=i)
        train_recs.append(
            ParkingEventRecord(
                session_id=f"TR_{i}",
                driver_id="V_DRIFT_01",
                poi_id=poi.poi_id,
                lat=poi.lat,
                lon=poi.lon,
                park_start_dt=st,
                departure_dt=st + timedelta(minutes=50.0),
                duration_minutes=50.0,
                day_of_week=st.weekday(),
                is_holiday=False,
                hour_of_day=10,
                season="summer",
                ambient_temp_c=32.0,
                has_passengers=False,
                initial_soc_pct=70.0,
                distance_to_home_km=18.5,
                is_home=False,
            )
        )
    for i in range(6):
        st = datetime(2026, 6, 1, 10, 0) + timedelta(days=i * 5)
        eval_recs.append(
            ParkingEventRecord(
                session_id=f"EV_{i}",
                driver_id="V_DRIFT_01",
                poi_id=poi.poi_id,
                lat=poi.lat,
                lon=poi.lon,
                park_start_dt=st,
                departure_dt=st + timedelta(minutes=52.0),
                duration_minutes=52.0,
                day_of_week=st.weekday(),
                is_holiday=False,
                hour_of_day=10,
                season="summer",
                ambient_temp_c=33.0,
                has_passengers=False,
                initial_soc_pct=70.0,
                distance_to_home_km=18.5,
                is_home=False,
            )
        )

    theta_df = evaluate_theta_closed_loop(
        train_recs,
        eval_recs,
        {poi.poi_id: poi},
        ["V_DRIFT_01"],
        n_cycles=2,
        max_sessions_per_cycle=3,
    )
    assert len(theta_df) == 2

    out_png = plot_closed_loop_results(df, theta_df, tmp_path / "phase4_cl.png")
    assert out_png.exists() and out_png.stat().st_size > 1000
