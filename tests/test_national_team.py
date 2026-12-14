"""Tests for the National Team (Central Huijin) 5D objective tracker helpers."""

from __future__ import annotations

import pandas as pd

from etf_t.analysis.national_team import (
    ALGORITHM_SPEC,
    _compute_share_flow_for_code,
    _compute_tail_metrics,
    _intraday_elapsed_fraction,
)


def test_algorithm_weights_sum_to_100():
    assert sum(ALGORITHM_SPEC["weights"].values()) == 100


def test_elapsed_fraction_bounds():
    assert _intraday_elapsed_fraction("2026-12-14 09:30:00") == 0.08
    assert abs(_intraday_elapsed_fraction("2026-12-14 11:30:00") - 0.5) < 1e-6
    assert _intraday_elapsed_fraction("2026-12-14 15:00:00") == 1.0
    assert _intraday_elapsed_fraction("2026-12-14 16:15:00") == 1.0


def test_tail_surge_detection():
    rows = []
    # 5 historical normal days: uniform 1e7 per 5m bar across 48 bars -> tail30 (6 bars) = 12.5%
    for day in ("2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"):
        for i in range(48):
            hh = 9 + (35 + i * 5) // 60 if i < 24 else 13 + ((i - 24) * 5 + 5) // 60
            mm = (35 + i * 5) % 60 if i < 24 else ((i - 24) * 5 + 5) % 60
            rows.append({"day": day, "datetime": f"{day} {hh:02d}:{mm:02d}:00", "amount": 1e7})
    # Today: massive tail-30m spike (10x in last 6 bars -> ~58%)
    for i in range(48):
        hh = 9 + (35 + i * 5) // 60 if i < 24 else 13 + ((i - 24) * 5 + 5) // 60
        mm = (35 + i * 5) % 60 if i < 24 else ((i - 24) * 5 + 5) % 60
        amt = 1e8 if i >= 42 else 1e7
        rows.append({"day": "2026-12-14", "datetime": f"2026-12-14 {hh:02d}:{mm:02d}:00", "amount": amt})

    df = pd.DataFrame(rows)
    res = _compute_tail_metrics(df, "2026-12-14")
    assert res["tail30_pct"] > 50.0
    assert res["tail30_norm_pct"] < 20.0
    assert res["tail_is_abnormal"] is True


def test_share_flow_calculation():
    df = pd.DataFrame(
        [
            {"date": "2026-12-08", "code": "588080", "shares": 600e8},
            {"date": "2026-12-09", "code": "588080", "shares": 610e8},
            {"date": "2026-12-10", "code": "588080", "shares": 630e8},
            {"date": "2026-12-11", "code": "588080", "shares": 650e8},
        ]
    )
    out = _compute_share_flow_for_code("588080", df, price=1.40, rt_shares=650e8)
    assert out["latest_share_date"] == "2026-12-11"
    assert out["chg_1d_yi_shares"] == 20.0
    assert out["flow_1d_yi"] == 28.0
