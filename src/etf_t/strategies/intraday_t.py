"""Intraday T (日内T, strict T+1 EOD-neutral) strategies on 5m bars & live snapshots.

Strategies:
1. `IT_Baseline_VWAP_Filtered`: VWAP dynamic ATR bands + Opening-30m trend-day filter
2. `IT_HighWR_ExhaustionRevert`: High-win-rate double confirmation (VWAP extreme + 5m RSI + reversal bar)
3. `IT_Original_OpeningGapFade`: Original #4 intraday - Opening gap exhaustion fade / reclaim
4. `IT_Original_LeaderLeadLag`: Original #3 - Top constituent leader basket 5m Lead-Lag spread
5. `IT_Original_IOPV_SynthSpread`: Original #2 - Synthetic IOPV / cross-benchmark premium pulse reversion
   (In live Web monitor, switches directly to exchange real-time IOPV & premium_pct!)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from etf_t.backtest.ledger import T1AccountLedger
from etf_t.backtest.metrics import TradeRecord
from etf_t.config import AccountConfig, DEFAULT_ACCOUNT
from etf_t.strategies.indicators import compute_intraday_vwap, ema, rsi


@dataclass
class IntradayTConfig:
    """Risk & sizing parameters for EOD-neutral T+1 Intraday T within the 200k account."""

    base_position_rmb: float = 55_000.0   # Existing T+1 sellable base holding per active ETF
    tranche_rmb: float = 20_000.0         # Per-T-trade size (with 万0.5 免5 -> 2 RMB round-trip commission!)
    force_flat_hhmm: str = "14:50"        # Mandatory EOD delta-neutral close time
    last_entry_hhmm: str = "14:20"        # No new intraday T opens after 14:20
    max_trades_per_day: int = 2           # Prevent overtrading whipsaws
    daily_loss_limit_pct: float = 0.0045  # Daily circuit breaker per ETF (0.45% of tranche)


def _estimate_daily_atr_pct(daily_df: Optional[pd.DataFrame], intraday_df: pd.DataFrame) -> Dict[str, float]:
    """Return strictly causal previous-day 20d ATR% per trading day for dynamic intraday thresholds."""
    if daily_df is not None and len(daily_df) >= 25:
        d = daily_df.sort_values("date").copy()
        prev_c = d["close"].shift(1)
        tr = pd.concat(
            [d["high"] - d["low"], (d["high"] - prev_c).abs(), (d["low"] - prev_c).abs()],
            axis=1,
        ).max(axis=1)
        atrp = (tr.rolling(20, min_periods=10).mean() / d["close"]).shift(1).bfill().fillna(0.018)
        return dict(zip(d["date"].astype(str), atrp.clip(0.009, 0.045)))

    # Fallback from intraday days themselves (strictly lagged by 1 day)
    g = intraday_df.groupby("day").agg(h=("high", "max"), l=("low", "min"), c=("close", "last"))
    rng = ((g["h"] - g["l"]) / g["c"]).rolling(10, min_periods=3).mean().shift(1).bfill().fillna(0.018)
    return dict(zip(g.index.astype(str), rng.clip(0.009, 0.045)))


def _prepare_intraday_frame(
    df: pd.DataFrame,
    daily_df: Optional[pd.DataFrame] = None,
    leader_bars: Optional[List[pd.DataFrame]] = None,
    bench_bars: Optional[pd.DataFrame] = None,
) -> pd.DataFrame:
    """Add strictly causal intraday VWAP, 5m RSI, trend-day flags, leader basket & synth IOPV spread."""
    d = df.sort_values("datetime").reset_index(drop=True).copy()
    d["hhmm"] = d["datetime"].str.slice(11, 16)
    d["vwap"] = compute_intraday_vwap(d)
    d["vwap_dev"] = d["close"] / d["vwap"].replace(0, np.nan) - 1.0
    d["rsi6"] = rsi(d["close"], 6)
    d["ema3"] = ema(d["close"], 3)
    d["vol_ma6"] = d["volume"].rolling(6, min_periods=3).mean()

    # Strictly causal previous-day close for opening gap computation
    day_closes = d.groupby("day")["close"].last().shift(1)
    d["prev_day_close"] = d["day"].map(day_closes)
    day_opens = d.groupby("day")["open"].first()
    d["day_open"] = d["day"].map(day_opens)
    d["open_gap"] = d["day_open"] / d["prev_day_close"].replace(0, np.nan) - 1.0

    atr_map = _estimate_daily_atr_pct(daily_df, d)
    d["daily_atr_pct"] = d["day"].map(atr_map).ffill().fillna(0.018)

    # Opening 30m range (09:30 - 10:00) strictly used only AFTER 10:00
    or_mask = d["hhmm"] <= "10:00"
    or_stats = d[or_mask].groupby("day").agg(or_high=("high", "max"), or_low=("low", "min"))
    d["or_high"] = d["day"].map(or_stats["or_high"])
    d["or_low"] = d["day"].map(or_stats["or_low"])

    # Causal intraday return from today's open
    d["intraday_ret"] = d["close"] / d["day_open"].replace(0, np.nan) - 1.0
    d["ret_15m"] = d.groupby("day")["close"].pct_change(3).fillna(0.0)

    # Leader stock basket return (Original Strategy #3)
    d["leader_ret_15m"] = np.nan
    d["leader_intraday_ret"] = np.nan
    if leader_bars:
        l_ret15 = []
        l_idret = []
        for lb in leader_bars:
            if lb is None or lb.empty:
                continue
            tmp = lb[["datetime", "day", "open", "close"]].drop_duplicates("datetime").sort_values("datetime")
            tmp["l_open"] = tmp.groupby("day")["open"].transform("first")
            tmp["l_idret"] = tmp["close"] / tmp["l_open"].replace(0, np.nan) - 1.0
            tmp["l_r15"] = tmp.groupby("day")["close"].pct_change(3)
            m = d[["datetime"]].merge(tmp[["datetime", "l_r15", "l_idret"]], on="datetime", how="left")
            l_ret15.append(m["l_r15"])
            l_idret.append(m["l_idret"])
        if l_ret15:
            d["leader_ret_15m"] = pd.concat(l_ret15, axis=1).mean(axis=1)
            d["leader_intraday_ret"] = pd.concat(l_idret, axis=1).mean(axis=1)

    # Synthetic IOPV / benchmark spread (Original Strategy #2 historical proxy)
    d["synth_spread"] = np.nan
    d["synth_spread_z"] = np.nan
    if d["leader_intraday_ret"].notna().any():
        # Combine leader basket (70%) + broad benchmark (30%) when available
        ref_ret = d["leader_intraday_ret"]
        if bench_bars is not None and not bench_bars.empty:
            btmp = bench_bars[["datetime", "day", "open", "close"]].drop_duplicates("datetime").sort_values("datetime")
            btmp["b_open"] = btmp.groupby("day")["open"].transform("first")
            btmp["b_idret"] = btmp["close"] / btmp["b_open"].replace(0, np.nan) - 1.0
            bm = d[["datetime"]].merge(btmp[["datetime", "b_idret"]], on="datetime", how="left")
            ref_ret = 0.7 * d["leader_intraday_ret"].fillna(bm["b_idret"]) + 0.3 * bm["b_idret"].fillna(d["leader_intraday_ret"])
        # Rolling causal beta over prior 96 bars (~2 trading days)
        cov = d["intraday_ret"].rolling(96, min_periods=24).cov(ref_ret)
        var = ref_ret.rolling(96, min_periods=24).var().replace(0, np.nan)
        beta = (cov / var).clip(0.3, 2.0).fillna(1.0)
        spread = d["intraday_ret"] - beta * ref_ret
        sp_mean = spread.rolling(48, min_periods=16).mean()
        sp_std = spread.rolling(48, min_periods=16).std().replace(0, np.nan)
        d["synth_spread"] = spread
        d["synth_spread_z"] = (spread - sp_mean) / sp_std

    # Short-window Lead-Lag gap z-score
    if d["leader_ret_15m"].notna().any():
        gap15 = d["ret_15m"] - d["leader_ret_15m"]
        g_std = gap15.rolling(48, min_periods=16).std().replace(0, np.nan)
        d["leadlag_gap"] = gap15
        d["leadlag_z"] = (gap15 - gap15.rolling(48, min_periods=16).mean()) / g_std
    else:
        d["leadlag_gap"] = np.nan
        d["leadlag_z"] = np.nan

    return d


def prepare_intraday_frame(
    df: pd.DataFrame,
    daily_df: Optional[pd.DataFrame] = None,
    leader_bars: Optional[List[pd.DataFrame]] = None,
    bench_bars: Optional[pd.DataFrame] = None,
) -> List[tuple[str, List[Dict[str, object]]]]:
    """Precompute strictly causal intraday features grouped by day into plain dicts for fast simulation."""
    feat = _prepare_intraday_frame(df, daily_df=daily_df, leader_bars=leader_bars, bench_bars=bench_bars)
    out: List[tuple[str, List[Dict[str, object]]]] = []
    for day, g in feat.groupby("day", sort=True):
        if len(g) >= 20:
            out.append((str(day), g.to_dict("records")))
    return out


def simulate_intraday_t_on_etf(
    symbol: str,
    strategy_name: str,
    intraday_df: pd.DataFrame,
    daily_df: Optional[pd.DataFrame] = None,
    leader_bars: Optional[List[pd.DataFrame]] = None,
    bench_bars: Optional[pd.DataFrame] = None,
    account_config: AccountConfig = DEFAULT_ACCOUNT,
    t_config: IntradayTConfig = IntradayTConfig(),
    slippage_bps: float = 5.0,
    prepared_df: Optional[object] = None,
    phase_by_day: Optional[Dict[str, str]] = None,
) -> List[TradeRecord]:
    """Run strictly causal, EOD-neutral T+1 Intraday T simulation on one ETF's 5m bars.

    Execution realism:
    - Signal evaluated at bar `i` close -> filled at bar `i+1` open (+ slippage_bps).
    - If `phase_by_day` is provided (strictly T-1 lagged), ONLY days in `MAIN_UPTREND` or
      `PRE_UPTREND_CONSOLIDATION` are traded; `WEAK_DOWNTREND` days are skipped.
    - Every trading day starts with fresh T+1 sellable base shares (`base_position_rmb / open`).
    - Any open T leg not exited by `14:50` is force-closed at `14:50` bar close (EOD neutral).
    """
    if isinstance(prepared_df, list):
        day_groups = prepared_df
    elif isinstance(prepared_df, pd.DataFrame):
        day_groups = [(str(d), g.to_dict("records")) for d, g in prepared_df.groupby("day", sort=True) if len(g) >= 20]
    else:
        if intraday_df is None or len(intraday_df) < 60:
            return []
        day_groups = prepare_intraday_frame(
            intraday_df, daily_df=daily_df, leader_bars=leader_bars, bench_bars=bench_bars
        )
    if not day_groups:
        return []

    from etf_t.backtest.ledger import PositionState
    from etf_t.strategies.phase import PHASE_WEAK

    ledger = T1AccountLedger(config=account_config, slippage_bps=slippage_bps)

    for day, records in day_groups:
        if phase_by_day is not None and phase_by_day.get(str(day), PHASE_WEAK) == PHASE_WEAK:
            continue
        first_px = float(records[0]["open"])
        if first_px <= 0:
            continue
        base_shares = int((t_config.base_position_rmb // first_px) // 100) * 100
        tranche_shares = min(base_shares, int((t_config.tranche_rmb // first_px) // 100) * 100)
        if tranche_shares < 100:
            continue

        ledger.cash = t_config.tranche_rmb * 1.5
        ledger.positions.clear()
        ledger.current_day = None
        ledger.roll_day("PRIOR_DAY")
        ledger.positions[symbol] = PositionState(
            symbol=symbol,
            sellable_shares=base_shares,
            frozen_shares=0,
            avg_cost=first_px,
        )
        ledger.roll_day(str(day))

        open_leg: Optional[Dict[str, object]] = None
        trades_today = 0
        day_pnl_pct = 0.0
        above_vwap_streak = 0
        below_vwap_streak = 0

        for i in range(1, len(records) - 1):
            row = records[i]
            prev = records[i - 1]
            nxt = records[i + 1]
            hhmm = str(row["hhmm"])
            nxt_hhmm = str(nxt["hhmm"])
            atrp = float(row["daily_atr_pct"])
            vwap_dev = float(row["vwap_dev"])
            rsi6_val = float(row["rsi6"]) if pd.notna(row["rsi6"]) else 50.0

            if row["close"] > row["vwap"]:
                above_vwap_streak += 1
                below_vwap_streak = 0
            elif row["close"] < row["vwap"]:
                below_vwap_streak += 1
                above_vwap_streak = 0

            # Trend-Day protection after 10:00
            bull_trend_day = (
                hhmm >= "10:00"
                and pd.notna(row["or_high"])
                and row["close"] > row["or_high"]
                and above_vwap_streak >= 6
            )
            bear_trend_day = (
                hhmm >= "10:00"
                and pd.notna(row["or_low"])
                and row["close"] < row["or_low"]
                and below_vwap_streak >= 6
            )

            # 1) Manage existing open intraday T leg
            if open_leg is not None:
                direction = str(open_leg["direction"])
                entry_px = float(open_leg["entry_price"])
                entry_idx = int(open_leg["entry_idx"])
                target_px = float(open_leg["target_price"])
                stop_px = float(open_leg["stop_price"])
                exit_reason = None

                # Force flat near market close (strict EOD delta-neutral rule)
                if nxt_hhmm >= t_config.force_flat_hhmm or i == len(records) - 2:
                    exit_reason = "eod_force_flat"
                elif direction == "pos_t":
                    if row["close"] >= target_px:
                        exit_reason = "vwap_target"
                    elif row["close"] <= stop_px:
                        exit_reason = "intraday_stop"
                else:  # rev_t
                    if row["close"] <= target_px:
                        exit_reason = "vwap_target"
                    elif row["close"] >= stop_px:
                        exit_reason = "intraday_stop"

                if exit_reason is not None:
                    exit_px = float(nxt["open"]) if exit_reason != "eod_force_flat" else float(nxt["close"])
                    buy_px = entry_px if direction == "pos_t" else exit_px
                    sell_px = exit_px if direction == "pos_t" else entry_px
                    rec = ledger.record_intraday_t_pair(
                        symbol=symbol,
                        shares=int(open_leg["shares"]),
                        buy_price=buy_px,
                        sell_price=sell_px,
                        entry_time=str(open_leg["entry_time"]),
                        exit_time=str(nxt["datetime"]),
                        hold_bars=i + 1 - entry_idx,
                        direction=direction,
                        strategy=strategy_name,
                        exit_reason=exit_reason,
                    )
                    if rec is not None:
                        day_pnl_pct += rec.return_pct / 100.0
                    open_leg = None
                continue

            # 2) Check for new entry (respect daily trade limit, loss breaker, and cutoff time)
            if (
                trades_today >= t_config.max_trades_per_day
                or day_pnl_pct <= -t_config.daily_loss_limit_pct
                or hhmm > t_config.last_entry_hhmm
            ):
                continue

            # Check remaining T+1 sellable shares
            avail_shares = ledger.positions[symbol].sellable_shares
            qty = min(tranche_shares, (avail_shares // 100) * 100)
            if qty < 100:
                continue

            sig_dir: Optional[str] = None
            target_px = float(row["vwap"])
            stop_dist = max(0.0055, 0.50 * atrp)

            if strategy_name == "IT_Baseline_VWAP_Filtered":
                if hhmm < "09:50":
                    continue
                thresh = max(0.0055, 0.45 * atrp)
                if vwap_dev <= -thresh and not bear_trend_day:
                    sig_dir = "pos_t"
                    target_px = float(row["vwap"]) * 0.999
                elif vwap_dev >= thresh and not bull_trend_day:
                    sig_dir = "rev_t"
                    target_px = float(row["vwap"]) * 1.001

            elif strategy_name == "IT_HighWR_ExhaustionRevert":
                # HIGH-WIN-RATE DOUBLE CONFIRMATION:
                # Require deep VWAP excursion (>= 60 bps) + 5m RSI extreme + reversal bar,
                # ensuring gross mean-reversion target comfortably exceeds round-trip slippage!
                if hhmm < "09:55":
                    continue
                thresh = max(0.0075, 0.55 * atrp)
                bull_rev = (row["close"] > row["open"]) and (row["close"] > prev["close"])
                bear_rev = (row["close"] < row["open"]) and (row["close"] < prev["close"])
                if (
                    min(vwap_dev, float(prev["vwap_dev"])) <= -thresh
                    and min(rsi6_val, float(prev["rsi6"]) if pd.notna(prev["rsi6"]) else 50.0) < 28.0
                    and bull_rev
                    and not bear_trend_day
                ):
                    sig_dir = "pos_t"
                    entry_est = float(nxt["open"])
                    target_px = entry_est + 0.72 * max(float(row["vwap"]) - entry_est, entry_est * 0.0050)
                    stop_dist = max(0.0055, 0.42 * atrp)
                elif (
                    max(vwap_dev, float(prev["vwap_dev"])) >= thresh
                    and max(rsi6_val, float(prev["rsi6"]) if pd.notna(prev["rsi6"]) else 50.0) > 72.0
                    and bear_rev
                    and not bull_trend_day
                ):
                    sig_dir = "rev_t"
                    entry_est = float(nxt["open"])
                    target_px = entry_est - 0.72 * max(entry_est - float(row["vwap"]), entry_est * 0.0050)
                    stop_dist = max(0.0055, 0.42 * atrp)

            elif strategy_name == "IT_Original_OpeningGapFade":
                # ORIGINAL #4 (Intraday): High-conviction Morning Gap Fade / Reclaim (09:40 - 10:15)
                if not ("09:40" <= hhmm <= "10:15") or pd.isna(row["open_gap"]):
                    continue
                gap = float(row["open_gap"])
                gap_thresh = max(0.0068, 0.46 * atrp)
                prev_day_c = float(row["prev_day_close"])
                if gap >= gap_thresh and row["close"] < row["vwap"] and row["close"] < row["open"]:
                    sig_dir = "rev_t"
                    entry_est = float(nxt["open"])
                    target_px = entry_est - 0.65 * max(entry_est - prev_day_c, entry_est * 0.0055)
                    stop_dist = max(0.0055, 0.45 * atrp)
                elif gap <= -gap_thresh and row["close"] > row["vwap"] and row["close"] > row["open"]:
                    sig_dir = "pos_t"
                    entry_est = float(nxt["open"])
                    target_px = entry_est + 0.65 * max(prev_day_c - entry_est, entry_est * 0.0055)
                    stop_dist = max(0.0055, 0.45 * atrp)

            elif strategy_name == "IT_Original_LeaderLeadLag":
                # ORIGINAL #3: High-conviction Top Constituent Leader 5m Lead-Lag (>= 50bps mispricing!)
                if hhmm < "09:50" or pd.isna(row["leadlag_z"]):
                    continue
                lz = float(row["leadlag_z"])
                lgap = float(row["leadlag_gap"])
                if lz <= -2.4 and lgap <= -0.0050 and not bear_trend_day:
                    sig_dir = "pos_t"
                    entry_est = float(nxt["open"])
                    target_px = entry_est * (1.0 + max(0.0052, abs(lgap) * 0.78))
                    stop_dist = max(0.0055, 0.42 * atrp)
                elif lz >= 2.4 and lgap >= 0.0050 and not bull_trend_day:
                    sig_dir = "rev_t"
                    entry_est = float(nxt["open"])
                    target_px = entry_est * (1.0 - max(0.0052, abs(lgap) * 0.78))
                    stop_dist = max(0.0055, 0.42 * atrp)

            elif strategy_name == "IT_Original_IOPV_SynthSpread":
                # ORIGINAL #2: High-conviction Synthetic IOPV / Basket Premium Pulse Reversion
                if hhmm < "09:55" or pd.isna(row["synth_spread_z"]):
                    continue
                sz = float(row["synth_spread_z"])
                sp = float(row["synth_spread"])
                if sz <= -2.5 and sp <= -0.0060 and not bear_trend_day:
                    sig_dir = "pos_t"
                    entry_est = float(nxt["open"])
                    target_px = entry_est * (1.0 + max(0.0055, abs(sp) * 0.65))
                    stop_dist = max(0.0060, 0.45 * atrp)
                elif sz >= 2.5 and sp >= 0.0060 and not bull_trend_day:
                    sig_dir = "rev_t"
                    entry_est = float(nxt["open"])
                    target_px = entry_est * (1.0 - max(0.0055, abs(sp) * 0.65))
                    stop_dist = max(0.0060, 0.45 * atrp)
            else:
                raise ValueError(f"Unknown intraday T strategy: {strategy_name}")

            if sig_dir is not None:
                entry_px = float(nxt["open"])
                if entry_px <= 0:
                    continue
                stop_px = (
                    entry_px * (1.0 - stop_dist)
                    if sig_dir == "pos_t"
                    else entry_px * (1.0 + stop_dist)
                )
                open_leg = {
                    "direction": sig_dir,
                    "shares": qty,
                    "entry_price": entry_px,
                    "entry_time": str(nxt["datetime"]),
                    "entry_idx": i + 1,
                    "target_price": target_px,
                    "stop_price": stop_px,
                }
                trades_today += 1

    return ledger.closed_trades
