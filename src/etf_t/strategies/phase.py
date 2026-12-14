"""Strict causal ETF stage/phase classifier for Intraday T eligibility filtering.

Only ETFs classified as:
1. `MAIN_UPTREND` (主升段)
2. `PRE_UPTREND_CONSOLIDATION` (主升前震荡整理)
3. Or explicitly added by the user into `config/watchlist.json` (自选标的)
are admitted into the active Intraday T trading pool. Weak/downtrending ETFs are automatically filtered out!
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set

import numpy as np
import pandas as pd

from etf_t.strategies.indicators import (
    atr,
    ema,
    overnight_intraday_decomp,
    r2_weighted_slope,
    rolling_percentile,
)

PHASE_MAIN_UPTREND = "MAIN_UPTREND"
PHASE_PRE_CONSOLIDATION = "PRE_UPTREND_CONSOLIDATION"
PHASE_WEAK = "WEAK_DOWNTREND"

PHASE_LABELS: Dict[str, Dict[str, str]] = {
    PHASE_MAIN_UPTREND: {
        "zh": "主升段",
        "t_guidance": "顺势偏多做T（急跌正T优先，逼空防倒T卖飞）",
    },
    PHASE_PRE_CONSOLIDATION: {
        "zh": "主升前震荡整理",
        "t_guidance": "双向高胜率做T（蓄势箱体降本增效黄金区）",
    },
    PHASE_WEAK: {
        "zh": "弱势下跌(已过滤)",
        "t_guidance": "策略已屏蔽日内T（若属自选，谨防接飞刀）",
    },
}


def classify_single_etf_phase(
    df: pd.DataFrame,
    shares_df: Optional[pd.DataFrame] = None,
    code: Optional[str] = None,
    is_custom: bool = False,
) -> Dict[str, Any]:
    """Classify the latest causal market phase of one ETF for Intraday T selection."""
    if df is None or len(df) < 65:
        phase = PHASE_PRE_CONSOLIDATION if is_custom else PHASE_WEAK
        return {
            "phase": phase,
            "phase_zh": PHASE_LABELS[phase]["zh"],
            "t_guidance": PHASE_LABELS[phase]["t_guidance"],
            "eligible_for_intraday_t": is_custom,
            "eligibility_source": "自选强制监控" if is_custom else "样本不足(过滤)",
            "reasons": ["历史日线不足65日"],
            "r2_score20": 0.0,
            "atr_pct_rank60": 0.5,
            "cum_intraday_15_pct": 0.0,
            "smart_accum_15_pct": 0.0,
            "flow_15d_pct": None,
            "ema20": 0.0,
            "ema60": 0.0,
        }

    d = df.sort_values("date").reset_index(drop=True).copy()
    c = d["close"].astype(float)
    o = d["open"].astype(float)
    h = d["high"].astype(float)
    l = d["low"].astype(float)

    e10 = ema(c, 10)
    e20 = ema(c, 20)
    e60 = ema(c, 60)
    atrp = atr(h, l, c, 14) / c.replace(0, np.nan)
    atr_rank = rolling_percentile(atrp, 60)
    s20 = r2_weighted_slope(c, 20)
    decomp = overnight_intraday_decomp(o, c, window=15)

    px = float(c.iloc[-1])
    ema10_v = float(e10.iloc[-1])
    ema20_v = float(e20.iloc[-1])
    ema20_prev5 = float(e20.iloc[-6]) if len(e20) >= 6 and pd.notna(e20.iloc[-6]) else ema20_v
    ema60_v = float(e60.iloc[-1])
    ema60_prev10 = float(e60.iloc[-11]) if len(e60) >= 11 and pd.notna(e60.iloc[-11]) else ema60_v
    r2_score = float(s20["r2_slope_score"].iloc[-1]) if pd.notna(s20["r2_slope_score"].iloc[-1]) else 0.0
    atr_rk = float(atr_rank.iloc[-1]) if pd.notna(atr_rank.iloc[-1]) else 0.5
    cum_id15 = float(decomp["cum_intraday"].iloc[-1]) if pd.notna(decomp["cum_intraday"].iloc[-1]) else 0.0
    smart15 = float(decomp["smart_accum_spread"].iloc[-1]) if pd.notna(decomp["smart_accum_spread"].iloc[-1]) else 0.0
    bias20 = (px / ema20_v - 1.0) if ema20_v > 0 else 0.0
    rng20 = (float(h.tail(20).max()) / float(l.tail(20).min()) - 1.0) if float(l.tail(20).min()) > 0 else 0.1

    # Strictly lagged T-1 official share flow (zero lookahead!)
    flow5: Optional[float] = None
    flow15: Optional[float] = None
    if shares_df is not None and not shares_df.empty and code is not None:
        sub = shares_df[shares_df["code"] == code][["date", "shares"]].drop_duplicates("date").sort_values("date")
        if len(sub) >= 10:
            merged = d[["date"]].merge(sub, on="date", how="left")
            sh_known = merged["shares"].ffill().shift(1)
            if pd.notna(sh_known.iloc[-1]) and len(sh_known) >= 6 and pd.notna(sh_known.iloc[-6]) and sh_known.iloc[-6] > 0:
                flow5 = float(sh_known.iloc[-1] / sh_known.iloc[-6] - 1.0)
            if pd.notna(sh_known.iloc[-1]) and len(sh_known) >= 16 and pd.notna(sh_known.iloc[-16]) and sh_known.iloc[-16] > 0:
                flow15 = float(sh_known.iloc[-1] / sh_known.iloc[-16] - 1.0)

    reasons: List[str] = []

    # 1) MAIN UPTREND: confirmed bullish stack + positive momentum slope / institutional intraday buying
    bull_stack = (px > ema20_v) and (ema20_v > ema60_v) and (ema20_v >= ema20_prev5 * 0.998)
    strong_trend = (r2_score >= 12.0) or (px > ema10_v and cum_id15 > 0.015 and px > ema60_v * 1.015)

    # 2) PRE-UPTREND CONSOLIDATION: structural base intact (near/above EMA60, not crashing) +
    #    at least one accumulation / volatility-compression precursor!
    base_intact = (px >= ema60_v * 0.97) and (ema20_v >= ema60_v * 0.955) and (ema60_v >= ema60_prev10 * 0.985)
    precursor_signals = []
    if atr_rk <= 0.58 or rng20 <= 0.11:
        precursor_signals.append("波动率压缩蓄势")
    if cum_id15 > 0.005 or smart15 > 0.010:
        precursor_signals.append(f"主力盘中吸筹({smart15*100:+.1f}%)")
    if (flow15 is not None and flow15 > 0.003) or (flow5 is not None and flow5 > 0.002):
        precursor_signals.append("T-1份额净申购")
    if -0.035 <= bias20 <= 0.035 and px >= ema20_v * 0.975:
        precursor_signals.append("贴近EMA20箱体整理")

    if bull_stack and strong_trend:
        phase = PHASE_MAIN_UPTREND
        reasons.append("EMA20>EMA60多头主升")
        if r2_score >= 12.0:
            reasons.append(f"R²质量动量{r2_score:.1f}")
        if cum_id15 > 0.01:
            reasons.append(f"15日盘中主力净流入{cum_id15*100:+.1f}%")
        if flow15 is not None and flow15 > 0.003:
            reasons.append(f"15日份额净申购{flow15*100:+.1f}%")
    elif (base_intact and len(precursor_signals) >= 1) or (px >= ema20_v * 0.985 and ema20_v >= ema60_v * 0.98):
        phase = PHASE_PRE_CONSOLIDATION
        reasons.extend(precursor_signals if precursor_signals else ["中期均线走平企稳"])
    else:
        phase = PHASE_WEAK
        if px < ema60_v * 0.97:
            reasons.append("收盘位于EMA60下方")
        if ema20_v < ema60_v * 0.96:
            reasons.append("中期空头排列")
        if not reasons:
            reasons.append("缺乏主升或蓄势结构")

    strategy_eligible = phase in (PHASE_MAIN_UPTREND, PHASE_PRE_CONSOLIDATION)
    eligible = strategy_eligible or is_custom

    if phase == PHASE_MAIN_UPTREND:
        source = "主升段入选" + (" + 自选" if is_custom else "")
    elif phase == PHASE_PRE_CONSOLIDATION:
        source = "主升前蓄势入选" + (" + 自选" if is_custom else "")
    elif is_custom:
        source = "自选强制监控(当前弱势)"
    else:
        source = "已过滤(弱势下跌)"

    return {
        "phase": phase,
        "phase_zh": PHASE_LABELS[phase]["zh"],
        "t_guidance": PHASE_LABELS[phase]["t_guidance"],
        "strategy_eligible": strategy_eligible,
        "eligible_for_intraday_t": eligible,
        "is_custom": is_custom,
        "eligibility_source": source,
        "reasons": reasons,
        "r2_score20": round(r2_score, 2),
        "atr_pct_rank60": round(atr_rk * 100.0, 1),
        "cum_intraday_15_pct": round(cum_id15 * 100.0, 2),
        "smart_accum_15_pct": round(smart15 * 100.0, 2),
        "flow_5d_pct": round(flow5 * 100.0, 2) if flow5 is not None else None,
        "flow_15d_pct": round(flow15 * 100.0, 2) if flow15 is not None else None,
        "ema20": round(ema20_v, 4),
        "ema60": round(ema60_v, 4),
    }


def classify_universe_phases(
    daily_map: Dict[str, pd.DataFrame],
    shares_df: Optional[pd.DataFrame] = None,
    custom_codes: Optional[Set[str]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Classify every ETF in daily_map into MAIN_UPTREND / PRE_UPTREND_CONSOLIDATION / WEAK_DOWNTREND."""
    custom_set = custom_codes or set()
    out: Dict[str, Dict[str, Any]] = {}
    for code, df in daily_map.items():
        out[code] = classify_single_etf_phase(
            df,
            shares_df=shares_df,
            code=code,
            is_custom=(code in custom_set),
        )
    return out


def compute_historical_intraday_eligibility_mask(
    daily_df: pd.DataFrame,
    shares_df: Optional[pd.DataFrame] = None,
    code: Optional[str] = None,
) -> Dict[str, str]:
    """Return strictly T-1 lagged historical phase per trading day for Intraday T backtesting.

    At morning open of day T, we only know day T-1's closing phase (`shift(1)`) — ZERO lookahead!
    """
    if daily_df is None or len(daily_df) < 65:
        return {}
    d = daily_df.sort_values("date").reset_index(drop=True).copy()
    c = d["close"].astype(float)
    o = d["open"].astype(float)
    h = d["high"].astype(float)
    l = d["low"].astype(float)

    e20 = ema(c, 20)
    e60 = ema(c, 60)
    atrp = atr(h, l, c, 14) / c.replace(0, np.nan)
    atr_rk = rolling_percentile(atrp, 60)
    s20 = r2_weighted_slope(c, 20)["r2_slope_score"]
    decomp = overnight_intraday_decomp(o, c, window=15)

    bull_stack = (c > e20) & (e20 > e60) & (e20 >= e20.shift(5) * 0.998)
    strong_trend = (s20 >= 12.0) | ((decomp["cum_intraday"] > 0.015) & (c > e60 * 1.015))
    is_main = bull_stack & strong_trend

    base_intact = (c >= e60 * 0.97) & (e20 >= e60 * 0.955) & (e60 >= e60.shift(10) * 0.985)
    precursor = (
        (atr_rk <= 0.58)
        | (decomp["cum_intraday"] > 0.005)
        | (decomp["smart_accum_spread"] > 0.010)
        | ((c / e20 - 1.0).between(-0.035, 0.035) & (c >= e20 * 0.975))
    )
    is_pre = (~is_main) & ((base_intact & precursor) | ((c >= e20 * 0.985) & (e20 >= e60 * 0.98)))

    raw_phase = np.where(is_main, PHASE_MAIN_UPTREND, np.where(is_pre, PHASE_PRE_CONSOLIDATION, PHASE_WEAK))
    # Shift by +1 trading day so day T uses ONLY day T-1 closing phase!
    phase_known = pd.Series(raw_phase, index=d["date"].astype(str)).shift(1).fillna(PHASE_WEAK)
    return phase_known.to_dict()
