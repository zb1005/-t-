"""Zero-lookahead and indicator sanity tests for strategies."""

from __future__ import annotations

import numpy as np
import pandas as pd

from etf_t.strategies.indicators import connors_rsi, r2_weighted_slope, rsi
from etf_t.strategies.main_uptrend import generate_main_uptrend_signals
from etf_t.strategies.swing_t import generate_swing_t_signals


def _make_synthetic_daily(n: int = 200, seed: int = 42) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2024-01-02", periods=n).strftime("%Y-%m-%d")
    rets = rng.normal(0.0005, 0.015, size=n)
    close = 2.0 * np.exp(np.cumsum(rets))
    open_ = close * (1.0 + rng.normal(0.0, 0.004, size=n))
    high = np.maximum(open_, close) * (1.0 + np.abs(rng.normal(0.005, 0.004, size=n)))
    low = np.minimum(open_, close) * (1.0 - np.abs(rng.normal(0.005, 0.004, size=n)))
    vol = rng.uniform(5e7, 2e8, size=n)
    return pd.DataFrame(
        {
            "date": dates,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": vol,
            "amount": vol * close,
        }
    )


def test_indicators_strictly_causal_no_future_leak():
    df = _make_synthetic_daily(180)
    prefix = df.iloc[:130].copy()

    # Modifying future prices after bar 130 MUST NOT change bar 129 indicators!
    df_mut = df.copy()
    df_mut.loc[130:, "close"] *= 3.5

    r_orig = rsi(df["close"], 2).iloc[129]
    r_mut = rsi(df_mut["close"], 2).iloc[129]
    assert abs(r_orig - r_mut) < 1e-12

    cr_orig = connors_rsi(df["close"]).iloc[129]
    cr_mut = connors_rsi(df_mut["close"]).iloc[129]
    assert abs(cr_orig - cr_mut) < 1e-12

    sl_orig = r2_weighted_slope(df["close"], 20)["r2_slope_score"].iloc[129]
    sl_mut = r2_weighted_slope(df_mut["close"], 20)["r2_slope_score"].iloc[129]
    assert abs(sl_orig - sl_mut) < 1e-12

    # Strategy signals at bar 129 must be identical whether future bars exist or not
    sig_full = generate_swing_t_signals("SW_HighWR_ConnorsDoubleDip", {"510300": df})["510300"]
    sig_pref = generate_swing_t_signals("SW_HighWR_ConnorsDoubleDip", {"510300": prefix})["510300"]
    assert bool(sig_full["entry_signal"].iloc[129]) == bool(sig_pref["entry_signal"].iloc[129])


def test_share_flow_lagged_no_same_day_leak():
    df = _make_synthetic_daily(140)
    dates = df["date"].tolist()
    shares = pd.DataFrame({"date": dates, "code": "510300", "shares": np.linspace(1e9, 1.5e9, len(dates))})
    # Spike shares on day 120 ONLY; on day 120 flow_5d must NOT see day 120's spike!
    shares_spiked = shares.copy()
    shares_spiked.loc[120, "shares"] = 5e9

    out_base = generate_main_uptrend_signals("MU_Original_ShareFlowIgnition", {"510300": df}, shares_df=shares)["510300"]
    out_spike = generate_main_uptrend_signals("MU_Original_ShareFlowIgnition", {"510300": df}, shares_df=shares_spiked)["510300"]
    assert abs(out_base["flow_5d"].iloc[120] - out_spike["flow_5d"].iloc[120]) < 1e-12
    # And day 121 SHOULD see day 120's disclosed spike!
    assert out_spike["flow_5d"].iloc[121] > out_base["flow_5d"].iloc[121] + 1.0


def test_split_auto_repair():
    from etf_t.data.fetcher import _repair_unadjusted_splits

    df = pd.DataFrame(
        {
            "date": ["2025-07-03", "2025-07-04", "2025-07-07", "2025-07-08"],
            "open": [1.742, 1.742, 0.888, 0.893],
            "high": [1.756, 1.788, 0.894, 0.896],
            "low": [1.733, 1.741, 0.884, 0.884],
            "close": [1.746, 1.777, 0.894, 0.891],
            "volume": [100.0, 100.0, 200.0, 200.0],
            "amount": [174.6, 177.7, 178.8, 178.2],
        }
    )
    repaired = _repair_unadjusted_splits(df)
    # 2025-07-04 close should be scaled by ~0.5 to match 2025-07-07 open (0.888), zero fake -50% crash!
    jump = abs(repaired["close"].iloc[2] / repaired["close"].iloc[1] - 1.0)
    assert jump < 0.02
    assert repaired["volume"].iloc[1] > 195.0


def test_phase_classifier_and_custom_override():
    from etf_t.strategies.phase import (
        PHASE_MAIN_UPTREND,
        PHASE_WEAK,
        classify_single_etf_phase,
        compute_historical_intraday_eligibility_mask,
    )

    dates = pd.bdate_range("2025-01-02", periods=100).strftime("%Y-%m-%d")
    # Smooth strong uptrend -> MAIN_UPTREND (eligible)
    up_c = np.linspace(1.0, 1.55, 100)
    df_up = pd.DataFrame(
        {
            "date": dates,
            "open": up_c * 0.996,
            "high": up_c * 1.006,
            "low": up_c * 0.993,
            "close": up_c,
            "volume": 1e8,
            "amount": 1e8 * up_c,
        }
    )
    ph_up = classify_single_etf_phase(df_up, is_custom=False)
    assert ph_up["phase"] == PHASE_MAIN_UPTREND
    assert ph_up["eligible_for_intraday_t"] is True

    # Smooth downtrend -> WEAK_DOWNTREND (blocked unless custom watchlist!)
    dn_c = np.linspace(1.6, 1.0, 100)
    df_dn = pd.DataFrame(
        {
            "date": dates,
            "open": dn_c * 1.004,
            "high": dn_c * 1.006,
            "low": dn_c * 0.994,
            "close": dn_c,
            "volume": 1e8,
            "amount": 1e8 * dn_c,
        }
    )
    ph_dn = classify_single_etf_phase(df_dn, is_custom=False)
    assert ph_dn["phase"] == PHASE_WEAK
    assert ph_dn["eligible_for_intraday_t"] is False

    ph_dn_custom = classify_single_etf_phase(df_dn, is_custom=True)
    assert ph_dn_custom["phase"] == PHASE_WEAK
    assert ph_dn_custom["eligible_for_intraday_t"] is True

    # Zero-lookahead check on historical mask: mutating day 95 must NOT change day 95's known morning phase
    df_mut = df_up.copy()
    df_mut.loc[95:, "close"] *= 0.4
    df_mut.loc[95:, "open"] *= 0.4
    m_orig = compute_historical_intraday_eligibility_mask(df_up)
    m_mut = compute_historical_intraday_eligibility_mask(df_mut)
    assert m_orig[dates[95]] == m_mut[dates[95]]


