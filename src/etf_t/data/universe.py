"""ETF universe metadata, liquidity filtering, and strategy-role profiling."""

from __future__ import annotations

from typing import Dict, List

import numpy as np
import pandas as pd

from etf_t.config import DEFAULT_ETF_UNIVERSE, ETFMeta
from etf_t.strategies.indicators import atr_pct, efficiency_ratio, r2_weighted_slope, variance_ratio_proxy


def get_default_universe() -> List[ETFMeta]:
    return list(DEFAULT_ETF_UNIVERSE)


def get_sina_symbol(meta: ETFMeta) -> str:
    return f"{meta.exchange}{meta.code}"


def get_leader_sina_symbols(meta: ETFMeta) -> List[str]:
    out = []
    for c in meta.leaders:
        prefix = "sh" if c.startswith(("5", "6", "9")) else "sz"
        out.append(f"{prefix}{c}")
    return out


def profile_universe(daily_map: Dict[str, pd.DataFrame], min_avg_amount_yi: float = 2.0) -> pd.DataFrame:
    """Compute liquidity, volatility, trend efficiency, and mean-reversion profile for each ETF.

    Returns a DataFrame ranking each ETF's suitability for Main Uptrend vs Swing T vs Intraday T.
    """
    rows = []
    for meta in DEFAULT_ETF_UNIVERSE:
        df = daily_map.get(meta.code)
        if df is None or len(df) < 65:
            continue
        df = df.sort_values("date").reset_index(drop=True)
        close = df["close"].astype(float)
        high = df["high"].astype(float)
        low = df["low"].astype(float)
        amt = df["amount"].astype(float)

        avg_amt_20_yi = float(amt.tail(20).mean()) / 1e8 if len(amt) >= 20 else 0.0
        atrp_20 = float(atr_pct(high, low, close, 20).iloc[-1]) * 100.0
        er_20 = float(efficiency_ratio(close, 20).iloc[-1])
        vr_40 = float(variance_ratio_proxy(close, 40).iloc[-1])
        slope_df = r2_weighted_slope(close, 20)
        r2_score = float(slope_df["r2_slope_score"].iloc[-1])
        ret_20 = float(close.iloc[-1] / close.iloc[-21] - 1.0) * 100.0 if len(close) >= 21 else 0.0
        ret_5 = float(close.iloc[-1] / close.iloc[-6] - 1.0) * 100.0 if len(close) >= 6 else 0.0

        liquid_ok = avg_amt_20_yi >= min_avg_amount_yi
        intraday_ok = liquid_ok and meta.intraday_suitable and atrp_20 >= 1.35

        # Determine primary recommended role
        if r2_score >= 25.0 and er_20 >= 0.35:
            role = "主升段优先"
        elif intraday_ok and (np.isnan(vr_40) or vr_40 <= 1.05):
            role = "波段T + 日内T优选"
        elif liquid_ok:
            role = "波段T / 轮动观察"
        else:
            role = "流动性偏低(过滤)"

        rows.append(
            {
                "code": meta.code,
                "name": meta.name,
                "category": meta.category,
                "last_date": str(df["date"].iloc[-1]),
                "close": round(float(close.iloc[-1]), 4),
                "ret_5d_pct": round(ret_5, 2),
                "ret_20d_pct": round(ret_20, 2),
                "avg_amount_20d_yi": round(avg_amt_20_yi, 2),
                "atr20_pct": round(atrp_20, 2),
                "efficiency_ratio": round(er_20 if not np.isnan(er_20) else 0.0, 3),
                "variance_ratio": round(vr_40 if not np.isnan(vr_40) else 1.0, 3),
                "r2_momentum_score": round(r2_score if not np.isnan(r2_score) else 0.0, 2),
                "liquid_ok": liquid_ok,
                "intraday_ok": intraday_ok,
                "recommended_role": role,
            }
        )

    out = pd.DataFrame(rows)
    if not out.empty:
        out = out.sort_values("r2_momentum_score", ascending=False).reset_index(drop=True)
    return out
