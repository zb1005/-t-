"""Vectorized, strictly causal technical & microstructure indicators for A-share ETFs."""

from __future__ import annotations

import numpy as np
import pandas as pd


def ema(s: pd.Series, span: int) -> pd.Series:
    return s.ewm(span=span, adjust=False, min_periods=span).mean()


def sma(s: pd.Series, window: int) -> pd.Series:
    return s.rolling(window=window, min_periods=window).mean()


def true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr


def atr(high: pd.Series, low: pd.Series, close: pd.Series, window: int = 14) -> pd.Series:
    tr = true_range(high, low, close)
    return tr.ewm(alpha=1.0 / window, adjust=False, min_periods=window).mean()


def atr_pct(high: pd.Series, low: pd.Series, close: pd.Series, window: int = 14) -> pd.Series:
    return atr(high, low, close, window) / close.replace(0, np.nan)


def rsi(close: pd.Series, window: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / window, adjust=False, min_periods=window).mean()
    avg_loss = loss.ewm(alpha=1.0 / window, adjust=False, min_periods=window).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    out = 100.0 - (100.0 / (1.0 + rs))
    out = out.where(avg_loss > 0, 100.0)
    out = out.where(~((avg_gain == 0) & (avg_loss == 0)), 50.0)
    return out


def up_down_streak(close: pd.Series) -> pd.Series:
    """Signed consecutive up (+k) or down (-k) closes."""
    diff = close.diff().fillna(0.0).to_numpy()
    streak = np.zeros(len(diff), dtype=float)
    cur = 0.0
    for i in range(1, len(diff)):
        if diff[i] > 0:
            cur = cur + 1.0 if cur > 0 else 1.0
        elif diff[i] < 0:
            cur = cur - 1.0 if cur < 0 else -1.0
        else:
            cur = 0.0
        streak[i] = cur
    return pd.Series(streak, index=close.index)


def connors_rsi(
    close: pd.Series,
    rsi_len: int = 3,
    streak_len: int = 2,
    rank_len: int = 60,
) -> pd.Series:
    """Connors RSI: high-win-rate short-horizon mean-reversion oscillator."""
    r1 = rsi(close, rsi_len)
    streak = up_down_streak(close)
    r2 = rsi(streak, streak_len)
    ret1 = close.pct_change()
    pct_rank = ret1.rolling(rank_len, min_periods=max(10, rank_len // 3)).apply(
        lambda x: (x[:-1] < x[-1]).mean() * 100.0 if len(x) > 1 else 50.0,
        raw=True,
    )
    return (r1 + r2 + pct_rank) / 3.0


def keltner_channel(
    high: pd.Series,
    low: pd.Series,
    close: pd.Series,
    ema_len: int = 20,
    atr_len: int = 20,
    mult: float = 1.6,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    mid = ema(close, ema_len)
    band = atr(high, low, close, atr_len) * mult
    return mid - band, mid, mid + band


def r2_weighted_slope(close: pd.Series, window: int = 20) -> pd.DataFrame:
    """Rolling OLS of log(close) vs time index -> slope (annualized), r2, and score = slope * r2.

    Strictly causal: window at index t uses [t - window + 1, ..., t].
    """
    y = np.log(close.replace(0, np.nan).to_numpy(dtype=float))
    n = len(y)
    slopes = np.full(n, np.nan)
    r2s = np.full(n, np.nan)
    x = np.arange(window, dtype=float)
    x_mean = x.mean()
    x_dev = x - x_mean
    sxx = float(np.dot(x_dev, x_dev))

    for i in range(window - 1, n):
        yw = y[i - window + 1 : i + 1]
        if np.isnan(yw).any():
            continue
        y_mean = yw.mean()
        y_dev = yw - y_mean
        syy = float(np.dot(y_dev, y_dev))
        sxy = float(np.dot(x_dev, y_dev))
        beta = sxy / sxx
        r2 = (sxy * sxy) / (sxx * syy) if syy > 1e-18 else 0.0
        slopes[i] = (np.exp(beta * 242.0) - 1.0) * 100.0  # annualized %
        r2s[i] = min(max(r2, 0.0), 1.0)

    slope_s = pd.Series(slopes, index=close.index)
    r2_s = pd.Series(r2s, index=close.index)
    return pd.DataFrame(
        {
            "ann_slope": slope_s,
            "r2": r2_s,
            "r2_slope_score": slope_s * r2_s,
        },
        index=close.index,
    )


def efficiency_ratio(close: pd.Series, window: int = 20) -> pd.Series:
    """Kaufman Efficiency Ratio in [0, 1]: high = smooth trend, low = choppy range."""
    net = (close - close.shift(window)).abs()
    path = close.diff().abs().rolling(window, min_periods=window).sum()
    return (net / path.replace(0, np.nan)).clip(0.0, 1.0)


def variance_ratio_proxy(close: pd.Series, window: int = 40) -> pd.Series:
    """Rolling 2-day vs 1-day variance ratio: < 1 indicates mean-reversion (good for T)."""
    r1 = np.log(close / close.shift(1))
    r2 = np.log(close / close.shift(2))
    var1 = r1.rolling(window, min_periods=window).var()
    var2 = r2.rolling(window, min_periods=window).var()
    return var2 / (2.0 * var1.replace(0, np.nan))


def overnight_intraday_decomp(open_: pd.Series, close: pd.Series, window: int = 10) -> pd.DataFrame:
    """Decompose daily returns into overnight (prev_close -> open) and intraday (open -> close).

    In A-share ETFs:
    - Overnight return is heavily driven by retail/headline auction emotions.
    - Intraday return reflects institutional / active money absorption.
    - High `smart_accum_spread` (cum_intraday - cum_overnight) flags stealth institutional buying!
    """
    r_overnight = open_ / close.shift(1) - 1.0
    r_intraday = close / open_.replace(0, np.nan) - 1.0
    cum_on = r_overnight.rolling(window, min_periods=window).sum()
    cum_id = r_intraday.rolling(window, min_periods=window).sum()
    return pd.DataFrame(
        {
            "r_overnight": r_overnight,
            "r_intraday": r_intraday,
            "cum_overnight": cum_on,
            "cum_intraday": cum_id,
            "smart_accum_spread": cum_id - cum_on,
        },
        index=close.index,
    )


def rolling_percentile(s: pd.Series, window: int = 120) -> pd.Series:
    """Strictly causal rolling percentile rank in [0, 1]."""
    return s.rolling(window, min_periods=max(20, window // 3)).apply(
        lambda x: float((x[:-1] <= x[-1]).mean()) if len(x) > 1 else 0.5,
        raw=True,
    )


def compute_intraday_vwap(df: pd.DataFrame) -> pd.Series:
    """Compute strictly causal intraday VWAP reset each trading day.

    Expects columns: `day` (YYYY-MM-DD), `high`, `low`, `close`, `volume` (and optional `amount`).
    """
    typical = (df["high"] + df["low"] + df["close"]) / 3.0
    vol = df["volume"].astype(float).clip(lower=0.0)
    if "amount" in df.columns and (df["amount"].fillna(0) > 0).any():
        amt = df["amount"].astype(float).clip(lower=0.0)
        # Check scale consistency between amount/volume and typical price
        valid = (vol > 0) & (amt > 0)
        if valid.any():
            ratio = (amt[valid] / vol[valid]).median() / typical[valid].median()
            if 0.5 < ratio < 2.0:
                pv = amt
            else:
                pv = typical * vol
        else:
            pv = typical * vol
    else:
        pv = typical * vol

    cum_pv = pv.groupby(df["day"]).cumsum()
    cum_vol = vol.groupby(df["day"]).cumsum()
    vwap = cum_pv / cum_vol.replace(0, np.nan)
    return vwap.fillna(df["close"])
