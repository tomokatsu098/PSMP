"""Unit tests for Phase 2 dedicated benchmark tool (`evaluate_phase2_ig_off_planner.py`)."""

from datetime import datetime, timedelta
from pathlib import Path

from psmp.config import DEFAULT_POI_CLUSTERS, PowertrainType
from psmp.phase1_collector_learner import ParkingEventRecord, Phase1CollectorLearner
from tools.evaluations.evaluate_phase2_ig_off_planner import (
    ALL_POWERTRAINS,
    build_powertrain_profile,
    evaluate_phase2_sessions,
    evaluate_soc_stress_sweep,
    plot_phase2_benchmark,
)


def _make_sample_records(n_sessions: int = 12):
    poi = DEFAULT_POI_CLUSTERS["POI_SUPER_02"]
    records = []
    base = datetime(2026, 7, 1, 10, 0)
    for i in range(n_sessions):
        start = base + timedelta(days=i)
        dur = 12.0 if i % 3 == 0 else 65.0
        temp = 35.0 if i % 2 == 0 else 20.0
        records.append(
            ParkingEventRecord(
                session_id=f"P2_TEST_{i:03d}",
                driver_id="V_TEST_01",
                poi_id=poi.poi_id,
                lat=poi.lat,
                lon=poi.lon,
                park_start_dt=start,
                departure_dt=start + timedelta(minutes=dur),
                duration_minutes=dur,
                day_of_week=start.weekday(),
                is_holiday=start.weekday() >= 5,
                hour_of_day=start.hour,
                season="summer" if temp >= 30.0 else "spring_autumn",
                ambient_temp_c=temp,
                has_passengers=False,
                initial_soc_pct=18.0 if i == 0 else 72.0,
                distance_to_home_km=poi.distance_to_home_km,
                is_home=False,
            )
        )
    return records


def test_phase2_benchmark_powertrain_invariants(tmp_path: Path):
    records = _make_sample_records(12)
    p1 = Phase1CollectorLearner()
    p1.driver_profiles["V_TEST_01"] = build_powertrain_profile("V_TEST_01", PowertrainType.BEV)
    p1.fit(records)

    detail_df, summary_df = evaluate_phase2_sessions(
        records, p1, ALL_POWERTRAINS, assign_realistic_soc=False
    )

    assert len(summary_df) == 4
    assert len(detail_df) == 12 * 4

    # HEV / ICE は高圧プレ空調・バッテリ温調が 100% OFF、Sentry は 100% LOW_POWER_PIR
    for pt in ("HEV", "ICE"):
        row = summary_df[summary_df["powertrain"] == pt].iloc[0]
        assert row["hvac_off_rate_pct"] == 100.0
        assert row["batt_off_rate_pct"] == 100.0
        assert row["sentry_low_pir_rate_pct"] == 100.0

    # BEV の初期 SoC = 18% セッションは必ず EMERGENCY_SAVE 発動
    bev_low = detail_df[(detail_df["powertrain"] == "BEV") & (detail_df["initial_soc_pct"] <= 20.0)]
    assert len(bev_low) == 1
    assert bool(bev_low.iloc[0]["emergency_save_triggered"]) is True

    # SoC ストレススイープとチャート生成
    sweep_df = evaluate_soc_stress_sweep(records, p1, soc_grid=(15.0, 20.0, 50.0, 80.0))
    bev_15 = sweep_df[(sweep_df["powertrain"] == "BEV") & (sweep_df["soc_pct"] == 15.0)].iloc[0]
    assert bev_15["emergency_save_pct"] == 100.0

    out_png = plot_phase2_benchmark(detail_df, summary_df, sweep_df, tmp_path / "phase2_test.png")
    assert out_png.exists() and out_png.stat().st_size > 1000
