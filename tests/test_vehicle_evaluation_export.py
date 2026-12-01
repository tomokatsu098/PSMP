"""Unit tests for vehicle evaluation spreadsheet exporter (`export_vehicle_evaluation_sheet.py`)."""

from datetime import datetime, timedelta
from pathlib import Path
import zipfile

import numpy as np
import pandas as pd
import pytest

from tools.evaluations.export_vehicle_evaluation_sheet import (
    evaluate_vehicles,
    export_to_excel,
    parse_vehicle_ids,
)


def _make_synthetic_episodes(vehicle_ids, n_days=30, start_dt=datetime(2025, 4, 1, 7, 0)) -> pd.DataFrame:
    rows = []
    for vid in vehicle_ids:
        grp = "A" if vid.startswith("A") else "B"
        cur = start_dt
        for d in range(n_days):
            # 1) 会社駐車 (8h)
            off1 = cur + timedelta(hours=1)
            on1 = off1 + timedelta(hours=8)
            rows.append((vid, grp, off1, on1, "会社"))
            # 2) 自宅夜間駐車 (14h) or 3日おき長期(75h)
            off2 = on1 + timedelta(hours=1)
            park_h = 75.0 if (d == 10) else 14.0
            on2 = off2 + timedelta(hours=park_h)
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


def test_parse_vehicle_ids_formats(tmp_path: Path):
    f = tmp_path / "vids.txt"
    f.write_text("# comment\nA00003\nB00010, A00001\n", encoding="utf-8")
    parsed = parse_vehicle_ids(["A00001", "A00002,A00001"], str(f))
    assert parsed == ["A00001", "A00002", "A00003", "B00010"]


def test_evaluate_and_export_single_multi_all(tmp_path: Path):
    vids = ["A00001", "A00002", "B00001"]
    train_ep = _make_synthetic_episodes(vids, n_days=40, start_dt=datetime(2025, 4, 1, 7, 0))
    eval_ep = _make_synthetic_episodes(vids, n_days=20, start_dt=datetime(2026, 4, 1, 7, 0))

    # 単体指定
    per_mode, per_ep, summary, selected = evaluate_vehicles(train_ep, eval_ep, target_vehicles=["A00001"])
    assert selected == ["A00001"]
    assert len(per_mode["CALIBRATED_BALANCED"]) == 1
    out_single = tmp_path / "single.xlsx"
    export_to_excel(str(out_single), "CALIBRATED_BALANCED", per_mode, per_ep, summary, selected)
    assert out_single.exists() and out_single.stat().st_size > 1000
    with zipfile.ZipFile(out_single) as zf:
        wb_xml = zf.read("xl/workbook.xml").decode("utf-8")
        assert "01_サマリー" in wb_xml
        assert "02_全車評価一覧" in wb_xml
        assert "05_遅延エピソード明細" in wb_xml

    # 複数指定 & 存在しないIDのエラー検証
    per_mode_m, _, _, selected_m = evaluate_vehicles(train_ep, eval_ep, target_vehicles=["A00002", "B00001"])
    assert selected_m == ["A00002", "B00001"]
    assert len(per_mode_m["ALL_SLOT_OUT25"]) == 2

    with pytest.raises(ValueError):
        evaluate_vehicles(train_ep, eval_ep, target_vehicles=["UNKNOWN_999"])
