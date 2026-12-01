"""Unit tests for Gen 7 strict histogram & ECDF tool (`plot_vehicle_strict_histograms.py`)."""

from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from tools.evaluations.plot_vehicle_strict_histograms import (
    assign_5_categories,
    generate_strict_histogram_reports,
)


def _make_episodes(vehicle_ids, n_days=25, start_dt=datetime(2025, 4, 1, 7, 0)) -> pd.DataFrame:
    rows = []
    for vid in vehicle_ids:
        grp = "A" if vid.startswith("A") else "B"
        cur = start_dt
        for d in range(n_days):
            off1 = cur + timedelta(hours=1)
            on1 = off1 + timedelta(minutes=(15 if d % 3 == 0 else (60 if d % 3 == 1 else 480)))
            rows.append((vid, grp, off1, on1, "会社" if d % 3 == 2 else "その他"))
            off2 = on1 + timedelta(hours=1)
            on2 = off2 + timedelta(hours=(75.0 if d == 10 else 13.0))
            rows.append((vid, grp, off2, on2, "自宅"))
            cur = on2

    df = pd.DataFrame(rows, columns=["vehicle_id", "data_group", "ig_off_time", "next_on", "location_at_ig_off"])
    df["parking_min"] = (df["next_on"] - df["ig_off_time"]).dt.total_seconds() / 60.0
    df["parking_h"] = df["parking_min"] / 60.0
    df["is_home"] = df["location_at_ig_off"] == "自宅"
    df["is_long"] = df["parking_h"] >= 72.0
    df["off_dow"] = df["ig_off_time"].dt.day_of_week.astype(np.int8)
    df["off_hour"] = df["ig_off_time"].dt.hour.astype(np.int8)
    df["off_min_in_hour"] = df["ig_off_time"].dt.minute.astype(np.float64)
    df["on_dow"] = df["next_on"].dt.day_of_week.astype(np.int8)
    df["on_hour"] = df["next_on"].dt.hour.astype(np.int8)
    return df


def test_assign_5_categories():
    ep = pd.DataFrame([
        {"is_home": True, "parking_h": 10.0},
        {"is_home": True, "parking_h": 48.0},
        {"is_home": False, "parking_h": 0.25},
        {"is_home": False, "parking_h": 1.0},
        {"is_home": False, "parking_h": 5.0},
    ])
    cats = assign_5_categories(ep).tolist()
    assert cats == ["HOME_OVERNIGHT", "HOME_LONG", "OUT_QUICK", "OUT_MEDIUM", "OUT_LONG"]


def test_generate_strict_histogram_single_and_multi(tmp_path: Path):
    vids = ["A00001", "A00002", "B00001"]
    tr = _make_episodes(vids, n_days=30, start_dt=datetime(2025, 4, 1, 7, 0))
    ev = _make_episodes(vids, n_days=15, start_dt=datetime(2026, 4, 1, 7, 0))

    # 単体車両
    c1, d1 = generate_strict_histogram_reports(
        tr, ev, target_vehicles=["A00001"], out_prefix=str(tmp_path / "single"), dpi=100
    )
    assert c1.exists() and c1.stat().st_size > 10_000
    assert d1.exists() and d1.stat().st_size > 10_000

    # 複数車両
    c2, d2 = generate_strict_histogram_reports(
        tr, ev, target_vehicles=["A00001", "B00001"], mode="ALL_SLOT_OUT25", out_prefix=str(tmp_path / "multi"), dpi=100
    )
    assert c2.exists() and c2.stat().st_size > 10_000
    assert d2.exists() and d2.stat().st_size > 10_000
