"""Original Strategy #5: Cross-sectional Meta-Regime Allocator (电风扇 vs 主线抱团 vs 冰点防御)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Any

import numpy as np
import pandas as pd

from etf_t.strategies.indicators import ema, rolling_percentile


REGIME_TREND = "TREND_LEADERS"
REGIME_ROTATION = "ROTATION_RANGE"
REGIME_DEFENSIVE = "DEFENSIVE_ICE"

REGIME_ALLOCATION_PROFILES: Dict[str, Dict[str, Any]] = {
    REGIME_TREND: {
        "label_zh": "主线抱团市",
        "description": "放量且领涨板块持续性强，资金聚焦主线；重配主升段核心仓，关闭常规逆势倒T防止卖飞。",
        "core_weight": 0.65,
        "swing_weight": 0.20,
        "intraday_cash_weight": 0.15,
        "allow_reverse_t": False,
        "allow_pos_t": True,
        "total_exposure_cap": 0.90,
    },
    REGIME_ROTATION: {
        "label_zh": "电风扇震荡市",
        "description": "板块快速轮动、追高易吃面；收紧主升段追涨门槛，主仓切入高胜率波段T与双向日内T。",
        "core_weight": 0.25,
        "swing_weight": 0.45,
        "intraday_cash_weight": 0.30,
        "allow_reverse_t": True,
        "allow_pos_t": True,
        "total_exposure_cap": 0.70,
    },
    REGIME_DEFENSIVE: {
        "label_zh": "冰点防御期",
        "description": "市场宽度低迷且中期趋势普遍破位；大幅压低总仓位，仅允许极端超跌/份额吸筹高胜率轻仓博弈。",
        "core_weight": 0.15,
        "swing_weight": 0.15,
        "intraday_cash_weight": 0.70,
        "allow_reverse_t": True,
        "allow_pos_t": False,
        "total_exposure_cap": 0.30,
    },
}


def compute_meta_regime_series(daily_map: Dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Compute daily cross-sectional Meta-Regime indicators & regime label (strictly causal).

    Factors:
    - breadth_ma20: share of ETFs above EMA20
    - breadth_ma60: share of ETFs above EMA60
    - turnover_pctile: 60d rolling percentile of aggregate ETF turnover
    - leader_persistence: fraction of Top-5 5d winners from 5 days ago still in Top-8 today
    - dispersion_5d: 5d smoothed cross-sectional std of daily returns
    """
    close_cols = {}
    amt_cols = {}
    above20_cols = {}
    above60_cols = {}
    ret5_cols = {}
    ret1_cols = {}

    for code, df in daily_map.items():
        if df is None or len(df) < 70:
            continue
        s = df.set_index("date").sort_index()
        c = s["close"].astype(float)
        a = s["amount"].astype(float)
        e20 = ema(c, 20)
        e60 = ema(c, 60)
        close_cols[code] = c
        amt_cols[code] = a
        above20_cols[code] = (c > e20).astype(float)
        above60_cols[code] = (c > e60).astype(float)
        ret5_cols[code] = c.pct_change(5)
        ret1_cols[code] = c.pct_change(1)

    if not close_cols:
        return pd.DataFrame()

    above20_df = pd.DataFrame(above20_cols).sort_index()
    above60_df = pd.DataFrame(above60_cols).sort_index()
    amt_df = pd.DataFrame(amt_cols).sort_index()
    ret5_df = pd.DataFrame(ret5_cols).sort_index()
    ret1_df = pd.DataFrame(ret1_cols).sort_index()

    # Drop partial/incomplete dates (e.g. during live market hours when only a subset of ETFs has today's row)
    min_valid = max(1, int(len(close_cols) * 0.5))
    valid_dates_mask = above20_df.notna().sum(axis=1) >= min_valid
    above20_df = above20_df.loc[valid_dates_mask]
    above60_df = above60_df.loc[valid_dates_mask]
    amt_df = amt_df.loc[valid_dates_mask]
    ret5_df = ret5_df.loc[valid_dates_mask]
    ret1_df = ret1_df.loc[valid_dates_mask]

    breadth_ma20 = above20_df.mean(axis=1)
    breadth_ma60 = above60_df.mean(axis=1)
    total_amt = amt_df.sum(axis=1)
    turnover_pctile = rolling_percentile(total_amt, window=60)
    dispersion_5d = ret1_df.std(axis=1).rolling(5, min_periods=3).mean() * 100.0

    # Leader persistence: overlap of Top-5 5d winners at t-5 with Top-8 5d winners at t
    dates = ret5_df.index
    persistence = np.full(len(dates), np.nan)
    vals = ret5_df.to_numpy()
    for i in range(5, len(dates)):
        prev_row = vals[i - 5]
        curr_row = vals[i]
        valid_prev = np.where(~np.isnan(prev_row))[0]
        valid_curr = np.where(~np.isnan(curr_row))[0]
        if len(valid_prev) < 8 or len(valid_curr) < 8:
            continue
        top_prev = set(valid_prev[np.argsort(prev_row[valid_prev])[-5:]])
        top_curr = set(valid_curr[np.argsort(curr_row[valid_curr])[-8:]])
        persistence[i] = len(top_prev & top_curr) / 5.0

    pers_s = pd.Series(persistence, index=dates).rolling(3, min_periods=1).mean().fillna(0.4)

    regimes = []
    for d in dates:
        b20 = float(breadth_ma20.loc[d]) if pd.notna(breadth_ma20.loc[d]) else 0.5
        b60 = float(breadth_ma60.loc[d]) if pd.notna(breadth_ma60.loc[d]) else 0.5
        tp = float(turnover_pctile.loc[d]) if pd.notna(turnover_pctile.loc[d]) else 0.5
        lp = float(pers_s.loc[d]) if pd.notna(pers_s.loc[d]) else 0.4

        if b20 < 0.25 and b60 < 0.38:
            regimes.append(REGIME_DEFENSIVE)
        elif b20 >= 0.55 and (lp >= 0.40 or tp >= 0.60):
            regimes.append(REGIME_TREND)
        else:
            regimes.append(REGIME_ROTATION)

    out = pd.DataFrame(
        {
            "date": dates,
            "breadth_ma20": (breadth_ma20 * 100.0).round(2).values,
            "breadth_ma60": (breadth_ma60 * 100.0).round(2).values,
            "turnover_yi": (total_amt / 1e8).round(2).values,
            "turnover_pctile": (turnover_pctile * 100.0).round(1).values,
            "leader_persistence": (pers_s * 100.0).round(1).values,
            "dispersion_5d": dispersion_5d.round(3).values,
            "regime": regimes,
        }
    )
    return out


def summarize_latest_regime(regime_df: pd.DataFrame, total_capital: float = 200_000.0) -> Dict[str, Any]:
    """Return latest market meta-regime diagnosis and concrete RMB allocation for user's account."""
    if regime_df.empty:
        prof = REGIME_ALLOCATION_PROFILES[REGIME_ROTATION]
        return {"regime": REGIME_ROTATION, **prof}

    last = regime_df.iloc[-1]
    reg = str(last["regime"])
    prof = REGIME_ALLOCATION_PROFILES[reg]
    return {
        "date": str(last["date"]),
        "regime": reg,
        "label_zh": prof["label_zh"],
        "description": prof["description"],
        "breadth_ma20": float(last["breadth_ma20"]),
        "breadth_ma60": float(last["breadth_ma60"]),
        "turnover_yi": float(last["turnover_yi"]),
        "turnover_pctile": float(last["turnover_pctile"]),
        "leader_persistence": float(last["leader_persistence"]),
        "dispersion_5d": float(last["dispersion_5d"]),
        "allow_reverse_t": prof["allow_reverse_t"],
        "allow_pos_t": prof["allow_pos_t"],
        "total_exposure_cap": prof["total_exposure_cap"],
        "allocation_rmb": {
            "core_rmb": round(total_capital * prof["core_weight"], 0),
            "swing_rmb": round(total_capital * prof["swing_weight"], 0),
            "intraday_cash_rmb": round(total_capital * prof["intraday_cash_weight"], 0),
        },
        "allocation_pct": {
            "core_pct": round(prof["core_weight"] * 100, 1),
            "swing_pct": round(prof["swing_weight"] * 100, 1),
            "intraday_cash_pct": round(prof["intraday_cash_weight"] * 100, 1),
        },
    }
