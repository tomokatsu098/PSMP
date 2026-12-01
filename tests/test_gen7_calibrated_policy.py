"""Unit tests for PSMP Gen 7 core (`psmp.calibrated_policy`)."""

from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from psmp import LATEST_ALGO_GEN, __version__
from psmp.calibrated_policy import (
    GEN7_MODES,
    RISK_MODE_FULL,
    RISK_MODE_OUT_SUPPRESSED,
    Gen7VehicleBitmap,
    fit_gen7_vehicle_bitmap,
)


def test_gen7_version_constants():
    assert __version__ == "0.7.0"
    assert LATEST_ALGO_GEN == "Gen 7"


def test_gen7_43byte_pack_roundtrip_and_o1_eval():
    norm = np.zeros(168, dtype=bool)
    long_m = np.zeros(168, dtype=bool)
    norm[0 * 24 + 8] = True   # Mon 08:00 -> Sleep
    long_m[0 * 24 + 8] = True

    bm = Gen7VehicleBitmap(
        vehicle_id="A00001",
        mode="CALIBRATED_SAFE_GUARD",
        normal_slots=norm,
        long_slots=long_m,
        risk_mode=RISK_MODE_OUT_SUPPRESSED,
        long_switch_h=24.0,
    )
    packed = bm.to_packed_bytes()
    assert len(packed) == 43

    restored = Gen7VehicleBitmap.from_packed_bytes("A00001", packed, mode=bm.mode)
    assert np.array_equal(restored.normal_slots, norm)
    assert np.array_equal(restored.long_slots, long_m)
    assert restored.risk_mode == RISK_MODE_OUT_SUPPRESSED

    # Home Mon 8:00 -> Sleep, Tue 3:00 -> DeepSleep
    assert restored.should_stay_sleep(60.0, 0, 8, is_home=True) is True
    assert restored.should_stay_sleep(60.0, 1, 3, is_home=True) is False
    # Out <= 25m -> Sleep guard
    assert restored.should_stay_sleep(20.0, 1, 3, is_home=False) is True
    # Risk OUT_SUPPRESSED: <= 24h out stays Sleep, > 24h uses long bitmap
    assert restored.should_stay_sleep(120.0, 1, 3, is_home=False) is True
    assert restored.should_stay_sleep(1500.0, 1, 3, is_home=False) is False


def test_fit_gen7_all_modes_and_strict_episode_sim():
    rows = []
    cur = datetime(2025, 4, 1, 7, 0)
    for d in range(60):
        off1 = cur + timedelta(hours=1)
        on1 = off1 + timedelta(hours=8)
        rows.append((off1, on1, "会社"))
        off2 = on1 + timedelta(hours=1)
        on2 = off2 + timedelta(hours=(75.0 if d == 20 else 14.0))
        rows.append((off2, on2, "自宅"))
        cur = on2

    df = pd.DataFrame(rows, columns=["ig_off_time", "next_on", "location_at_ig_off"])
    df["parking_min"] = (df["next_on"] - df["ig_off_time"]).dt.total_seconds() / 60.0
    df["parking_h"] = df["parking_min"] / 60.0
    df["is_home"] = df["location_at_ig_off"] == "自宅"
    df["on_dow"] = df["next_on"].dt.day_of_week
    df["on_hour"] = df["next_on"].dt.hour

    for mode in GEN7_MODES:
        bm = fit_gen7_vehicle_bitmap(df, vehicle_id="TEST01", mode=mode)
        assert len(bm.to_packed_bytes()) == 43
        # 長期エピソード (72h) の厳密積算
        dh, delayed = bm.simulate_episode(off_dow=0, off_hour=18, off_min_in_hour=0.0, dur_min=72 * 60.0, is_home=True)
        assert 0.0 <= dh <= 72.0
        assert isinstance(delayed, bool)
        if mode == "CALIBRATED_LONG100":
            # 各曜日最低 10h 保証 -> 72h (3日) で最低 20h 以上（初日12h後切替）
            assert dh >= 20.0
