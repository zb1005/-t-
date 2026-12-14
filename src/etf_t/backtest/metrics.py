"""Performance, win-rate statistics (with Wilson 95% CI), and risk-adjusted metrics."""

from __future__ import annotations

import math
from dataclasses import dataclass, asdict
from typing import Any, Dict, List, Optional, Sequence

import numpy as np
import pandas as pd


@dataclass
class TradeRecord:
    """Single closed round-trip trade record for win-rate and attribution analytics."""

    symbol: str
    bucket: str           # core / swing / intraday
    strategy: str
    direction: str        # long / pos_t / rev_t
    entry_time: str
    exit_time: str
    shares: int
    entry_price: float
    exit_price: float
    gross_pnl: float
    commission: float
    slippage_cost: float
    net_pnl: float
    return_pct: float     # net_pnl / notional * 100
    hold_bars: int
    exit_reason: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def wilson_lower_bound(wins: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """Return (lower, upper) 95% Wilson confidence interval for win rate in [0, 1]."""
    if total <= 0:
        return 0.0, 0.0
    p = wins / total
    denom = 1.0 + (z * z) / total
    center = p + (z * z) / (2.0 * total)
    margin = z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)
    lo = max(0.0, (center - margin) / denom)
    hi = min(1.0, (center + margin) / denom)
    return lo, hi


def compute_trade_metrics(
    trades: Sequence[TradeRecord],
    equity_curve: Optional[pd.Series] = None,
    initial_capital: float = 200_000.0,
    periods_per_year: int = 242,
) -> Dict[str, Any]:
    """Compute comprehensive trade win-rate, expectancy, and equity risk metrics."""
    n = len(trades)
    if n > 0:
        net_pnls = np.array([t.net_pnl for t in trades], dtype=float)
        rets = np.array([t.return_pct for t in trades], dtype=float)
        wins_mask = net_pnls > 0
        losses_mask = net_pnls < 0
        wins = int(wins_mask.sum())
        losses = int(losses_mask.sum())
        win_rate = wins / n
        ci_lo, ci_hi = wilson_lower_bound(wins, n)

        gross_win = float(net_pnls[wins_mask].sum()) if wins > 0 else 0.0
        gross_loss = float(abs(net_pnls[losses_mask].sum())) if losses > 0 else 0.0
        if gross_loss > 0:
            profit_factor = gross_win / gross_loss
        else:
            profit_factor = float("inf") if gross_win > 0 else 0.0

        avg_win_pct = float(rets[wins_mask].mean()) if wins > 0 else 0.0
        avg_loss_pct = float(rets[losses_mask].mean()) if losses > 0 else 0.0
        payoff_ratio = (
            abs(avg_win_pct / avg_loss_pct)
            if (losses > 0 and avg_loss_pct != 0)
            else (float("inf") if wins > 0 else 0.0)
        )
        expectancy_pct = float(rets.mean())
        expectancy_rmb = float(net_pnls.mean())
        total_net_pnl = float(net_pnls.sum())
        total_commission = float(sum(t.commission for t in trades))
        total_slippage = float(sum(t.slippage_cost for t in trades))
        avg_hold_bars = float(np.mean([t.hold_bars for t in trades]))

        # Max consecutive losses
        max_consec_loss = 0
        cur_loss = 0
        for p in net_pnls:
            if p < 0:
                cur_loss += 1
                max_consec_loss = max(max_consec_loss, cur_loss)
            else:
                cur_loss = 0
    else:
        wins = losses = 0
        win_rate = ci_lo = ci_hi = 0.0
        profit_factor = avg_win_pct = avg_loss_pct = payoff_ratio = 0.0
        expectancy_pct = expectancy_rmb = total_net_pnl = 0.0
        total_commission = total_slippage = avg_hold_bars = 0.0
        max_consec_loss = 0

    # Equity curve metrics
    total_return_pct = (total_net_pnl / initial_capital * 100.0) if initial_capital > 0 else 0.0
    cagr_pct = 0.0
    sharpe = 0.0
    sortino = 0.0
    max_drawdown_pct = 0.0
    calmar = 0.0
    volatility_pct = 0.0

    if equity_curve is not None and len(equity_curve) >= 2:
        eq = equity_curve.dropna().astype(float)
        if len(eq) >= 2 and eq.iloc[0] > 0:
            total_return_pct = (eq.iloc[-1] / eq.iloc[0] - 1.0) * 100.0
            daily_ret = eq.pct_change().dropna()
            n_periods = len(daily_ret)
            if n_periods > 0:
                years = max(n_periods / periods_per_year, 1 / periods_per_year)
                if eq.iloc[-1] > 0:
                    cagr_pct = ((eq.iloc[-1] / eq.iloc[0]) ** (1.0 / years) - 1.0) * 100.0
                std = float(daily_ret.std(ddof=1)) if len(daily_ret) > 1 else 0.0
                if std > 1e-12:
                    volatility_pct = std * math.sqrt(periods_per_year) * 100.0
                    sharpe = (float(daily_ret.mean()) / std) * math.sqrt(periods_per_year)
                downside = daily_ret[daily_ret < 0]
                down_std = float(downside.std(ddof=1)) if len(downside) > 1 else 0.0
                if down_std > 1e-12:
                    sortino = (float(daily_ret.mean()) / down_std) * math.sqrt(periods_per_year)
            rolling_max = eq.cummax()
            dd = (eq / rolling_max - 1.0) * 100.0
            max_drawdown_pct = float(abs(dd.min()))
            if max_drawdown_pct > 1e-9:
                calmar = cagr_pct / max_drawdown_pct

    # High-win-rate composite quality score (penalizes fake high win rate with negative expectancy or tiny N)
    capped_pf = min(profit_factor, 5.0) if math.isfinite(profit_factor) else 5.0
    if n >= 5 and expectancy_pct > 0 and capped_pf > 1.0:
        sample_confidence = min(1.0, math.sqrt(n / 30.0))
        dd_penalty = max(0.3, 1.0 - max_drawdown_pct / 40.0)
        quality_score = round(
            (ci_lo * 100.0) * 0.55
            + min(capped_pf * 12.0, 35.0) * 0.25
            + max(0.0, min(sharpe * 8.0, 20.0)) * 0.20,
            2,
        ) * sample_confidence * dd_penalty
        quality_score = round(quality_score, 2)
    else:
        quality_score = 0.0

    return {
        "num_trades": n,
        "wins": wins,
        "losses": losses,
        "win_rate_pct": round(win_rate * 100.0, 2),
        "wilson_ci_low_pct": round(ci_lo * 100.0, 2),
        "wilson_ci_high_pct": round(ci_hi * 100.0, 2),
        "profit_factor": round(capped_pf, 3) if not math.isfinite(profit_factor) else round(profit_factor, 3),
        "avg_win_pct": round(avg_win_pct, 3),
        "avg_loss_pct": round(avg_loss_pct, 3),
        "payoff_ratio": round(min(payoff_ratio, 99.0), 3) if not math.isfinite(payoff_ratio) else round(payoff_ratio, 3),
        "expectancy_pct": round(expectancy_pct, 4),
        "expectancy_rmb": round(expectancy_rmb, 2),
        "total_net_pnl_rmb": round(total_net_pnl, 2),
        "total_return_pct": round(total_return_pct, 2),
        "cagr_pct": round(cagr_pct, 2),
        "sharpe": round(sharpe, 3),
        "sortino": round(sortino, 3),
        "calmar": round(calmar, 3),
        "max_drawdown_pct": round(max_drawdown_pct, 2),
        "volatility_pct": round(volatility_pct, 2),
        "total_commission_rmb": round(total_commission, 2),
        "total_slippage_rmb": round(total_slippage, 2),
        "avg_hold_bars": round(avg_hold_bars, 2),
        "max_consecutive_losses": max_consec_loss,
        "quality_score": quality_score,
    }
