"""Main Uptrend (主升段) strategy family: Baseline + High-WR Pullback + Original Share-Flow & Smart-Intraday."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from etf_t.strategies.indicators import (
    atr,
    ema,
    overnight_intraday_decomp,
    r2_weighted_slope,
    rolling_percentile,
    rsi,
)


@dataclass
class DailySignalEvent:
    """Strictly causal daily signal produced at close of `signal_date` -> execute on next trading day open."""

    code: str
    signal_date: str
    action: str          # "BUY" / "SELL"
    bucket: str          # "core" / "swing"
    strategy: str
    score: float         # Higher = stronger conviction for capital ranking
    reason: str


def _prepare_daily_features(
    df: pd.DataFrame,
    shares_df: Optional[pd.DataFrame] = None,
    code: Optional[str] = None,
) -> pd.DataFrame:
    """Compute strictly causal daily indicators + T-1 lagged ETF share flows."""
    d = df.sort_values("date").reset_index(drop=True).copy()
    c = d["close"].astype(float)
    o = d["open"].astype(float)
    h = d["high"].astype(float)
    l = d["low"].astype(float)
    amt = d["amount"].astype(float)

    d["ema5"] = ema(c, 5)
    d["ema10"] = ema(c, 10)
    d["ema20"] = ema(c, 20)
    d["ema60"] = ema(c, 60)
    d["ema120"] = ema(c, 120)
    d["atr14"] = atr(h, l, c, 14)
    d["atr_pct"] = d["atr14"] / c.replace(0, np.nan)
    d["atr_pct_rank60"] = rolling_percentile(d["atr_pct"], 60)
    d["rsi2"] = rsi(c, 2)
    d["rsi6"] = rsi(c, 6)
    d["vol_ma20"] = amt.rolling(20, min_periods=10).mean()
    d["vol_ratio"] = amt / d["vol_ma20"].replace(0, np.nan)
    d["high20_prev"] = h.rolling(20, min_periods=20).max().shift(1)
    d["bias20"] = c / d["ema20"].replace(0, np.nan) - 1.0
    d["bias20_rank"] = rolling_percentile(d["bias20"], 180)

    s20 = r2_weighted_slope(c, 20)
    s60 = r2_weighted_slope(c, 60)
    d["r2_score20"] = s20["r2_slope_score"]
    d["r2_score60"] = s60["r2_slope_score"]
    d["r2_combo"] = d["r2_score20"].fillna(0) * 0.6 + d["r2_score60"].fillna(0) * 0.4
    d["r2_20"] = s20["r2"]

    decomp = overnight_intraday_decomp(o, c, window=15)
    d["r_overnight"] = decomp["r_overnight"]
    d["r_intraday"] = decomp["r_intraday"]
    d["cum_overnight_15"] = decomp["cum_overnight"]
    d["cum_intraday_15"] = decomp["cum_intraday"]
    d["smart_accum_15"] = decomp["smart_accum_spread"]

    # Merge strictly lagged (t-1 published!) ETF shares if available
    d["flow_5d"] = np.nan
    d["flow_15d"] = np.nan
    if shares_df is not None and not shares_df.empty and code is not None:
        sub = shares_df[shares_df["code"] == code][["date", "shares"]].drop_duplicates("date").sort_values("date")
        if len(sub) >= 10:
            merged = d[["date"]].merge(sub, on="date", how="left")
            sh_s = merged["shares"].ffill()
            # CRITICAL ZERO-LOOKAHEAD: exchange shares for day T are published before open of T+1,
            # so at close of day T we only know shares up to T-1!
            sh_known = sh_s.shift(1)
            d["flow_5d"] = sh_known / sh_known.shift(5) - 1.0
            d["flow_15d"] = sh_known / sh_known.shift(15) - 1.0

    return d


def generate_main_uptrend_signals(
    strategy_name: str,
    daily_map: Dict[str, pd.DataFrame],
    shares_df: Optional[pd.DataFrame] = None,
    regime_df: Optional[pd.DataFrame] = None,
) -> Dict[str, pd.DataFrame]:
    """Generate per-ETF strictly causal `entry_signal`, `exit_signal`, `score`, `stop_atr_mult`, `tp_atr_mult`.

    Supported `strategy_name`:
    - `MU_Baseline_R2Momentum`: Classic R2-weighted slope + 20d breakout + Chandelier exit
    - `MU_HighWR_PullbackIgnition`: High-win-rate pullback-in-uptrend ignition + staged profit lock
    - `MU_Original_ShareFlowIgnition`: Original #1 - ETF institutional share creation + vol compression breakout
    - `MU_Original_SmartIntradayLeader`: Original #4 - Stealth intraday institutional accumulation leader
    """
    feat_map: Dict[str, pd.DataFrame] = {}
    for code, df in daily_map.items():
        if df is None or len(df) < 80:
            continue
        feat_map[code] = _prepare_daily_features(df, shares_df=shares_df, code=code)

    if not feat_map:
        return {}

    # Cross-sectional rank of r2_combo and smart_accum_15 on each date (strictly same-day causal)
    r2_panel = pd.DataFrame(
        {c: f.set_index("date")["r2_combo"] for c, f in feat_map.items()}
    ).sort_index()
    r2_rank_pct = r2_panel.rank(axis=1, pct=True)

    r2_panel20 = pd.DataFrame(
        {c: f.set_index("date")["r2_score20"] for c, f in feat_map.items()}
    ).sort_index()

    accum_panel = pd.DataFrame(
        {c: f.set_index("date")["smart_accum_15"] for c, f in feat_map.items()}
    ).sort_index()
    accum_rank_pct = accum_panel.rank(axis=1, pct=True)

    # Relative strength vs universe median 20d return
    ret20_panel = pd.DataFrame(
        {c: f.set_index("date")["close"].pct_change(20) for c, f in feat_map.items()}
    ).sort_index()
    univ_med_ret20 = ret20_panel.median(axis=1)

    regime_map: Dict[str, str] = {}
    if regime_df is not None and not regime_df.empty:
        regime_map = dict(zip(regime_df["date"].astype(str), regime_df["regime"].astype(str)))

    out: Dict[str, pd.DataFrame] = {}
    for code, f in feat_map.items():
        f = f.copy()
        dates = f["date"].astype(str)
        r2_pct = dates.map(r2_rank_pct[code]).fillna(0.0)
        acc_pct = dates.map(accum_rank_pct[code]).fillna(0.0)
        rel_str = (f["close"].pct_change(20) - dates.map(univ_med_ret20)).fillna(0.0)
        reg = (
            dates.map(regime_map).astype("object").fillna("ROTATION_RANGE")
            if regime_map
            else pd.Series("ROTATION_RANGE", index=f.index)
        )

        entry = pd.Series(False, index=f.index)
        exit_sig = pd.Series(False, index=f.index)
        score = pd.Series(0.0, index=f.index)
        reason = pd.Series("", index=f.index)

        # Default risk management parameters (passed to backtest engine)
        stop_mult = 2.4
        tp_mult = 0.0        # 0 = pure trailing stop; >0 = take-profit cap (boosts win rate!)
        trail_mult = 2.6
        max_hold = 45

        if strategy_name == "MU_Baseline_R2Momentum":
            entry = (
                (f["close"] > f["ema20"])
                & (f["ema20"] > f["ema60"])
                & (f["ema20"] > f["ema20"].shift(5))
                & (r2_pct >= 0.70)
                & (f["r2_combo"] > 12.0)
                & (f["close"] >= f["high20_prev"] * 0.996)
                & (f["vol_ratio"].between(1.1, 3.6))
                & (reg != "DEFENSIVE_ICE")
            )
            exit_sig = (f["close"] < f["ema20"] * 0.985) | (
                (f["bias20_rank"] > 0.96) & (f["vol_ratio"] > 2.8) & (f["close"] < f["open"])
            )
            score = f["r2_combo"].fillna(0.0)
            reason = pd.Series("R²动量+20日放量突破主升", index=f.index)
            stop_mult, tp_mult, trail_mult, max_hold = 2.2, 0.0, 2.6, 50

        elif strategy_name == "MU_HighWR_PullbackIgnition":
            # HIGH-WIN-RATE STAGE-2 MAIN UPTREND (Weinstein Stage-2 + Institutional Intraday Flow):
            # 1) Strict Stage-2 bull stack (EMA20 > EMA60 > EMA120, EMA60 rising) avoids 2022-2023 bear traps!
            # 2) Institutional intraday accumulation (smart_accum_15 > 0.015 & cum_intraday_15 > 0.015)
            # 3) Enter on short-term dip / cooling below EMA5 (never chase overheated gaps!), lock wins cleanly
            uptrend_leader = (
                (f["ema20"] > f["ema60"])
                & (f["ema60"] > f["ema120"])
                & (f["ema60"] > f["ema60"].shift(10))
                & (f["close"] > f["ema60"] * 1.005)
                & (f["cum_intraday_15"] > 0.015)
                & (f["smart_accum_15"] > 0.015)
                & (reg != "DEFENSIVE_ICE")
            )
            pulled_back = (
                (f["close"] < f["ema5"])
                | (f["low"] <= f["ema10"] * 1.005)
                | (f["rsi2"] < 32.0)
            )
            not_overheated = (f["bias20"] < 0.05) & (f["vol_ratio"] < 2.6)
            entry = uptrend_leader & pulled_back & not_overheated
            exit_sig = (
                (f["close"] < f["ema20"] * 0.975)
                | (f["cum_intraday_15"] < -0.005)
            )
            score = (
                f["smart_accum_15"].fillna(0.0) * 500.0
                + f["r2_combo"].fillna(0.0) * 0.4
                + (100.0 - f["rsi2"].fillna(50.0)) * 0.25
            )
            reason = pd.Series("Stage-2多头+主力吸筹+回踩EMA5高胜率主升", index=f.index)
            stop_mult, tp_mult, trail_mult, max_hold = 2.6, 2.2, 1.8, 22

        elif strategy_name == "MU_Original_ShareFlowIgnition":
            # ORIGINAL #1: Institutional ETF Share Creation + Volatility Compression Ignition
            has_flow = f["flow_5d"].notna() | f["flow_15d"].notna()
            stealth_inflow = (f["flow_15d"].fillna(0.0) > 0.008) | (f["flow_5d"].fillna(0.0) > 0.004)
            vol_quiet_or_normal = f["atr_pct_rank60"].fillna(0.5) <= 0.70
            price_confirm = (
                (f["close"] > f["ema20"] * 0.99)
                & (f["cum_intraday_15"] > 0.01)
                & (f["smart_accum_15"] > 0.01)
                & (f["close"] < f["ema5"] * 1.01)
            )
            entry = has_flow & stealth_inflow & vol_quiet_or_normal & price_confirm & (reg != "DEFENSIVE_ICE")
            exit_sig = (
                ((f["flow_5d"].fillna(0.0) < -0.015) & (f["bias20"] > 0.02))
                | (f["close"] < f["ema20"] * 0.975)
            )
            score = f["flow_15d"].fillna(0.0) * 1000.0 + f["flow_5d"].fillna(0.0) * 1500.0 + f["r2_combo"].fillna(0.0) * 0.3
            reason = pd.Series("份额持续净申购+缩波点火(原创#1)", index=f.index)
            stop_mult, tp_mult, trail_mult, max_hold = 2.5, 2.0, 1.8, 18

        elif strategy_name == "MU_Original_SmartIntradayLeader":
            # ORIGINAL #4 (Main Uptrend Rider): Top-2 R2-Momentum + Institutional Intraday Positive Flow
            # Rides genuine A-share Stage-2 main waves (2022煤炭/红利 -> 2023AI/通信 -> 2024银行 -> 2024.09-2026科技)
            # without tight whipsaw stops; exits only when dropping out of Top-5 or breaking EMA20!
            r2_rank_desc = dates.map(r2_panel20.rank(axis=1, ascending=False)[code]).fillna(99.0)
            entry = (
                (r2_rank_desc <= 2.0)
                & (f["r2_score20"] > 20.0)
                & (f["close"] > f["ema20"])
                & (f["ema20"] > f["ema60"])
                & (f["cum_intraday_15"] > 0.01)
            )
            exit_sig = (r2_rank_desc > 5.0) | (f["close"] < f["ema20"] * 0.99)
            score = f["r2_score20"].fillna(0.0)
            reason = pd.Series("Top2 R²主升轮动+主力日内正流入(原创#4)", index=f.index)
            stop_mult, tp_mult, trail_mult, max_hold = 4.0, 0.0, 0.0, 120
        else:
            raise ValueError(f"Unknown main uptrend strategy: {strategy_name}")

        f["entry_signal"] = entry.fillna(False)
        f["exit_signal"] = exit_sig.fillna(False)
        f["signal_score"] = score.fillna(0.0)
        f["signal_reason"] = reason
        f["stop_atr_mult"] = stop_mult
        f["tp_atr_mult"] = tp_mult
        f["trail_atr_mult"] = trail_mult
        f["max_hold_days"] = max_hold
        out[code] = f

    return out
