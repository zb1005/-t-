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


def test_v24_intraday_t_markers_strict_t1_and_pairing():
    from etf_t.analysis.macd_t import generate_intraday_t_markers

    df = compute_macd_frame(_make_synthetic_intraday(96), is_intraday=True)
    assert "dif15" in df.columns and "atr_pct" in df.columns

    # watch_only and t1_locked must NEVER emit sell markers
    cap_watch = evaluate_t_capability(None, available_cash=50_000.0)
    m_watch = generate_intraday_t_markers(df, cap_watch, window_start_idx=0)
    assert all(m["type"] != "sell" for m in m_watch)

    cap_t1 = evaluate_t_capability({"held_shares": 100_000, "sellable_shares": 0}, available_cash=0.0)
    m_t1 = generate_intraday_t_markers(df, cap_t1, window_start_idx=0)
    assert all(m["type"] != "sell" for m in m_t1)

    # reverse_t_only must always sell before any real buyback on the same day
    cap_rev = evaluate_t_capability({"held_shares": 225_400, "sellable_shares": 225_400}, available_cash=0.0)
    m_rev = generate_intraday_t_markers(df, cap_rev, window_start_idx=0)
    by_day = {}
    for m in m_rev:
        by_day.setdefault(m["time"][:10], []).append(m)
    for day, ms in by_day.items():
        sold_first = False
        for m in ms:
            if m["type"] == "sell":
                sold_first = True
                assert "反T高抛" in m["label"]
                assert m["time"][11:16] <= "14:15"
            elif m["type"] == "buy":
                assert sold_first, f"v2.4 emitted buy before sell on {day}: {ms}"
                assert "反T接回" in m["label"]
                sold_first = False


def test_v24_profit_lock_and_anti_sell_fly_stop():
    """Verify both v2.4.0 profit-lock buyback (signal) and immediate anti-sell-fly stop (stop)."""
    from etf_t.analysis.macd_t import generate_intraday_t_markers

    def _run_day2(day2_tail: list[float]) -> list[dict]:
        df = _make_synthetic_intraday(96)
        closes = df["close"].to_numpy(dtype=float).copy()
        for i in range(0, 48):
            closes[i] = 1.00 - 0.0015 * i
        for k, val in enumerate(day2_tail):
            if 48 + k < len(closes):
                closes[48 + k] = val
        df["close"] = np.round(closes, 4)
        df["open"] = np.r_[closes[0], closes[:-1]].round(4)
        df["high"] = np.maximum(df["open"], df["close"]) + 0.002
        df["low"] = np.minimum(df["open"], df["close"]) - 0.002
        df["amount"] = df["volume"] * df["close"]
        ind = compute_macd_frame(df, is_intraday=True)
        cap_rev = evaluate_t_capability({"held_shares": 200_000, "sellable_shares": 200_000}, available_cash=0.0)
        markers = generate_intraday_t_markers(ind, cap_rev, window_start_idx=0)
        return [m for m in markers if m["time"].startswith("2026-12-14") and m["type"] in ("sell", "buy")]

    # Case 1: Entry followed by drop into profit then bounce -> profit-lock buyback ('signal')
    prefix = (
        [0.940, 0.935, 0.926, 0.916, 0.908, 0.902, 0.898, 0.896]
        + [0.900, 0.905, 0.909, 0.912, 0.913, 0.912]
    )
    profit_tail = prefix + [0.908, 0.904, 0.900, 0.896, 0.893, 0.890] + [0.890 + 0.004 * j for j in range(1, 30)]
    d2_profit = _run_day2(profit_tail)
    assert len(d2_profit) >= 2
    assert d2_profit[0]["type"] == "sell" and "反T高抛" in d2_profit[0]["label"]
    assert d2_profit[1]["type"] == "buy" and d2_profit[1].get("exit_kind") == "signal"

    # Case 2: Entry followed IMMEDIATELY by sharp squeeze up at entry_idx + 1 -> anti-sell-fly stop ('stop')
    entry_offset = d2_profit[0]["idx"] - 48
    entry_val = profit_tail[entry_offset]
    stop_tail = profit_tail[: entry_offset + 1] + [entry_val + 0.012 * j for j in range(1, 48 - entry_offset)]
    d2_stop = _run_day2(stop_tail)
    assert len(d2_stop) >= 2, f"Expected entry + anti-sell-fly stop, got {d2_stop}"
    assert d2_stop[0]["type"] == "sell" and "反T高抛" in d2_stop[0]["label"]
    assert d2_stop[1]["type"] == "buy" and d2_stop[1].get("exit_kind") == "stop"

