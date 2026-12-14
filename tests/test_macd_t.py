"""Tests for the mature classic MACD intraday T engine and strict A-share T+1 position constraints."""

from __future__ import annotations

import numpy as np
import pandas as pd

from etf_t.analysis.macd_t import (
    _bind_markers_to_position,
    _detect_raw_macd_candidates,
    compute_macd_frame,
    describe_macd_state,
)
from etf_t.data.portfolio import evaluate_t_capability


def _make_synthetic_intraday(n_bars: int = 96) -> pd.DataFrame:
    """Create a 2-day 5m synthetic oscillation series with clear MACD peaks & troughs."""
    rows = []
    days = ["2026-12-11", "2026-12-14"]
    times = []
    for d in days:
        for hh in (9, 10, 11):
            for mm in range(0, 60, 5):
                if hh == 9 and mm < 35:
                    continue
                if hh == 11 and mm > 30:
                    continue
                times.append(f"{d} {hh:02d}:{mm:02d}:00")
        for hh in (13, 14, 15):
            for mm in range(0, 60, 5):
                if hh == 13 and mm == 0:
                    continue
                if hh == 15 and mm > 0:
                    continue
                times.append(f"{d} {hh:02d}:{mm:02d}:00")
    times = times[:n_bars]
    t = np.linspace(0, 6 * np.pi, len(times))
    base = 0.90 + 0.03 * np.sin(t) + 0.008 * np.sin(2.5 * t)
    for idx, ts in enumerate(times):
        c = float(base[idx])
        o = float(base[idx - 1]) if idx > 0 else c
        h = max(o, c) + 0.003
        l = min(o, c) - 0.003
        vol = 10_000_000.0
        rows.append(
            {
                "datetime": ts,
                "day": ts[:10],
                "open": round(o, 4),
                "high": round(h, 4),
                "low": round(l, 4),
                "close": round(c, 4),
                "volume": vol,
                "amount": vol * c,
            }
        )
    return pd.DataFrame(rows)


def test_watch_only_never_emits_sell_markers():
    df = compute_macd_frame(_make_synthetic_intraday(), is_intraday=True)
    raw = _detect_raw_macd_candidates(df, is_intraday=True)
    cap = evaluate_t_capability(None, available_cash=50_000.0)
    assert cap["mode"] == "watch_only"
    markers = _bind_markers_to_position(raw, cap, is_intraday=True, window_start_idx=0)
    assert all(m["type"] != "sell" for m in markers), f"Unexpected sell markers for empty watch item: {markers}"


def test_t1_locked_never_emits_sell_markers():
    df = compute_macd_frame(_make_synthetic_intraday(), is_intraday=True)
    raw = _detect_raw_macd_candidates(df, is_intraday=True)
    cap = evaluate_t_capability({"held_shares": 100_000, "sellable_shares": 0}, available_cash=0.0)
    assert cap["mode"] == "t1_locked"
    markers = _bind_markers_to_position(raw, cap, is_intraday=True, window_start_idx=0)
    assert all(m["type"] != "sell" for m in markers)


def test_full_position_reverse_t_pairs_sell_before_buyback():
    df = compute_macd_frame(_make_synthetic_intraday(), is_intraday=True)
    raw = _detect_raw_macd_candidates(df, is_intraday=True)
    cap = evaluate_t_capability({"held_shares": 225_400, "sellable_shares": 225_400}, available_cash=0.0)
    assert cap["mode"] == "reverse_t_only"
    markers = _bind_markers_to_position(raw, cap, is_intraday=True, window_start_idx=0)
    # Within each trading day, any real 'buy' (反T接回) must follow a 'sell' (反T高抛)
    by_day = {}
    for m in markers:
        by_day.setdefault(m["time"][:10], []).append(m)
    for day, ms in by_day.items():
        sold_first = False
        for m in ms:
            if m["type"] == "sell":
                sold_first = True
                assert "反T高抛" in m["label"]
            elif m["type"] == "buy":
                assert sold_first, f"Full position emitted buy before sell on {day}: {ms}"
                assert "反T接回" in m["label"]
                sold_first = False


def test_daily_no_orphan_sell_without_buy():
    raw = [
        {"idx": 10, "time": "2026-10-15", "price": 0.95, "high": 0.96, "low": 0.94, "side": "sell", "tag": "顶背离", "reason": "test"},
        {"idx": 40, "time": "2026-11-26", "price": 0.72, "high": 0.73, "low": 0.71, "side": "buy", "tag": "底背离", "reason": "test"},
        {"idx": 50, "time": "2026-12-10", "price": 0.99, "high": 1.00, "low": 0.91, "side": "sell", "tag": "红柱缩脚", "reason": "test"},
    ]
    cap_watch = evaluate_t_capability(None, available_cash=200_000.0)
    markers_watch = _bind_markers_to_position(raw, cap_watch, is_intraday=False, window_start_idx=0)
    assert len(markers_watch) == 1 and markers_watch[0]["type"] == "buy"

    cap_held = evaluate_t_capability({"held_shares": 225_400, "sellable_shares": 225_400}, available_cash=0.0)
    markers_held = _bind_markers_to_position(raw, cap_held, is_intraday=False, window_start_idx=0)
    # First orphan sell at idx=10 must be suppressed; buy at idx=40 and subsequent sell at idx=50 are kept
    assert [m["time"] for m in markers_held] == ["2026-11-26", "2026-12-10"]


def test_describe_macd_state_fields():
    df = _make_synthetic_intraday(60)
    st = describe_macd_state(df)
    assert st["dif"] is not None and st["dea"] is not None and st["macd"] is not None
    assert st["bias"] in ("bull", "bear", "caution_high", "caution_low", "neutral")
