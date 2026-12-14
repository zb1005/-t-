"""Portfolio-level strict T+1 daily & intraday backtest engine with slippage stress testing."""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Any

import numpy as np
import pandas as pd

from etf_t.backtest.ledger import T1AccountLedger
from etf_t.backtest.metrics import TradeRecord, compute_trade_metrics
from etf_t.config import AccountConfig, DEFAULT_ACCOUNT, ETF_MAP
from etf_t.strategies.intraday_t import IntradayTConfig, simulate_intraday_t_on_etf


def run_daily_portfolio_backtest(
    strategy_name: str,
    bucket: str,
    signal_frames: Dict[str, pd.DataFrame],
    account_config: AccountConfig = DEFAULT_ACCOUNT,
    slippage_bps: float = 5.0,
    max_positions: int = 4,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> Dict[str, Any]:
    """Run a realistic multi-ETF portfolio backtest enforcing strict T+1 and next-day open execution.

    Zero-lookahead timeline on trading day `t`:
    1. Morning (Open of day `t`): Execute pending BUY/SELL orders generated at close of day `t-1`
       at `open[t]` (+ slippage). Unlock T+1 frozen shares from yesterday before checking sells.
    2. Intraday/Close risk management on existing positions (only on shares held BEFORE day `t`,
       since shares bought today are T+1 frozen!): check hard stop, trailing stop, take-profit,
       max holding period, or `exit_signal[t]` -> schedule exit for next day `t+1` open (or if
       intraday stop touched on sellable shares, execute at `stop_price` / `close[t]` conservatively).
    3. Evening (Close of day `t`): Record mark-to-market equity and queue new `entry_signal[t]`
       candidates ranked by `signal_score` for execution at `open[t+1]`.
    """
    if not signal_frames:
        return {"strategy": strategy_name, "bucket": bucket, "metrics": compute_trade_metrics([]), "equity_curve": []}

    # Align unified sorted trading calendar
    all_dates = sorted(
        set().union(*(set(df["date"].astype(str)) for df in signal_frames.values()))
    )
    if start_date:
        all_dates = [d for d in all_dates if d >= start_date]
    if end_date:
        all_dates = [d for d in all_dates if d <= end_date]
    if len(all_dates) < 30:
        return {"strategy": strategy_name, "bucket": bucket, "metrics": compute_trade_metrics([]), "equity_curve": []}

    indexed = {
        code: {str(r["date"]): r for r in df.to_dict("records")}
        for code, df in signal_frames.items()
    }
    ledger = T1AccountLedger(config=account_config, slippage_bps=slippage_bps)

    pending_buys: List[tuple[str, float, str]] = []   # (code, score, reason)
    pending_sells: Dict[str, str] = {}                # code -> reason
    pos_meta: Dict[str, Dict[str, float]] = {}        # code -> entry_px, atr, highest, entry_idx, stop, tp, trail, max_hold

    equity_dates: List[str] = []
    equity_vals: List[float] = []
    last_prices: Dict[str, float] = {}

    for day_idx, day in enumerate(all_dates):
        ledger.roll_day(day)

        # Fetch today's bars
        today_rows: Dict[str, Dict[str, Any]] = {}
        for code, day_map in indexed.items():
            r = day_map.get(day)
            if r is not None:
                today_rows[code] = r
                last_prices[code] = float(r["close"])

        # 1) Execute pending SELL orders at today's open (strictly T+1 sellable!)
        for code, reason in list(pending_sells.items()):
            if code not in today_rows:
                continue
            pos = ledger.positions.get(code)
            if pos and pos.sellable_shares >= 100:
                open_px = float(today_rows[code]["open"])
                ledger.sell(
                    symbol=code,
                    shares=pos.sellable_shares,
                    price=open_px,
                    timestamp=day,
                    bar_idx=day_idx,
                    bucket=bucket,
                    strategy=strategy_name,
                    exit_reason=reason,
                    strict_t1=True,
                )
                pos_meta.pop(code, None)
            pending_sells.pop(code, None)

        # 2) Execute pending BUY orders at today's open (respect max_positions & single ETF cap)
        if pending_buys:
            active_held = [c for c, p in ledger.positions.items() if p.total_shares > 0]
            slots_free = max(0, max_positions - len(active_held))
            ranked = sorted(pending_buys, key=lambda x: x[1], reverse=True)
            total_eq_now = ledger.total_equity({c: float(today_rows[c]["open"]) for c in today_rows})
            target_per_slot = min(
                total_eq_now * account_config.max_single_etf_weight,
                total_eq_now / max(1, max_positions),
            )

            for code, _score, _reason in ranked:
                if slots_free <= 0:
                    break
                if code not in today_rows:
                    continue
                pos = ledger.positions.get(code)
                if pos and pos.total_shares > 0:
                    continue
                row = today_rows[code]
                open_px = float(row["open"])
                atr_val = float(row["atr14"]) if pd.notna(row.get("atr14")) else open_px * 0.018
                budget = min(ledger.cash * 0.995, target_per_slot)
                shares = ledger.max_buyable_shares(open_px, budget=budget)
                if shares >= 100:
                    filled = ledger.buy(
                        symbol=code,
                        shares=shares,
                        price=open_px,
                        timestamp=day,
                        bar_idx=day_idx,
                        bucket=bucket,
                        strategy=strategy_name,
                    )
                    if filled >= 100:
                        stop_m = float(row.get("stop_atr_mult", 2.4))
                        tp_m = float(row.get("tp_atr_mult", 0.0))
                        trail_m = float(row.get("trail_atr_mult", 0.0))
                        mh = int(row.get("max_hold_days", 20))
                        pos_meta[code] = {
                            "entry_px": open_px,
                            "atr": atr_val,
                            "highest": float(row["high"]),
                            "entry_idx": day_idx,
                            "stop_px": open_px - stop_m * atr_val,
                            "tp_px": (open_px + tp_m * atr_val) if tp_m > 0 else 0.0,
                            "trail_m": trail_m,
                            "max_hold": mh,
                        }
                        slots_free -= 1
            pending_buys = []

        # 3) Evaluate exits on existing positions (strictly T+1: only sellable shares can exit today,
        #    otherwise signal schedules exit for tomorrow's open!)
        for code, meta in list(pos_meta.items()):
            if code not in today_rows:
                continue
            pos = ledger.positions.get(code)
            if not pos or pos.total_shares == 0:
                pos_meta.pop(code, None)
                continue
            row = today_rows[code]
            close_px = float(row["close"])
            high_px = float(row["high"])
            low_px = float(row["low"])
            meta["highest"] = max(meta["highest"], high_px)
            held_days = day_idx - int(meta["entry_idx"])

            # Update Chandelier trailing stop once in profit (> +1.0 ATR)
            if meta["trail_m"] > 0 and meta["highest"] >= meta["entry_px"] + meta["atr"]:
                trail_stop = meta["highest"] - meta["trail_m"] * meta["atr"]
                # Move stop up to at least breakeven once +1.4 ATR achieved
                if meta["highest"] >= meta["entry_px"] + 1.4 * meta["atr"]:
                    trail_stop = max(trail_stop, meta["entry_px"] * 1.002)
                meta["stop_px"] = max(meta["stop_px"], trail_stop)

            exit_reason = None
            intraday_fill_px = None
            if pos.sellable_shares >= 100:
                # Conservative intraday stop/TP check on sellable positions
                if low_px <= meta["stop_px"]:
                    exit_reason = "stop_loss" if meta["stop_px"] < meta["entry_px"] else "trailing_stop"
                    intraday_fill_px = min(float(row["open"]), meta["stop_px"])
                elif meta["tp_px"] > 0 and high_px >= meta["tp_px"]:
                    exit_reason = "take_profit"
                    intraday_fill_px = max(float(row["open"]), meta["tp_px"])

            if exit_reason is not None and intraday_fill_px is not None:
                ledger.sell(
                    symbol=code,
                    shares=pos.sellable_shares,
                    price=intraday_fill_px,
                    timestamp=day,
                    bar_idx=day_idx,
                    bucket=bucket,
                    strategy=strategy_name,
                    exit_reason=exit_reason,
                    strict_t1=True,
                )
                pos_meta.pop(code, None)
                continue

            # End-of-day signal or time-stop exit -> queued for next trading day open
            if bool(row.get("exit_signal", False)):
                pending_sells[code] = "signal_exit"
            elif held_days >= int(meta["max_hold"]):
                pending_sells[code] = "time_stop"

        # 4) Scan end-of-day new entry signals -> queued for next trading day open
        next_buys: List[tuple[str, float, str]] = []
        for code, row in today_rows.items():
            if bool(row.get("entry_signal", False)):
                pos = ledger.positions.get(code)
                if pos and pos.total_shares > 0:
                    continue
                next_buys.append(
                    (code, float(row.get("signal_score", 0.0)), str(row.get("signal_reason", "")))
                )
        pending_buys = next_buys

        # 5) Mark-to-market EOD equity
        equity_dates.append(day)
        equity_vals.append(round(ledger.total_equity(last_prices), 2))

    # Close any open positions at final bar for complete realized accounting in metrics
    if all_dates:
        final_day = all_dates[-1]
        ledger.roll_day(final_day + "_EOD")
        for code, pos in list(ledger.positions.items()):
            if pos.sellable_shares >= 100 and code in last_prices:
                ledger.sell(
                    symbol=code,
                    shares=pos.sellable_shares,
                    price=last_prices[code],
                    timestamp=final_day,
                    bar_idx=len(all_dates) - 1,
                    bucket=bucket,
                    strategy=strategy_name,
                    exit_reason="end_of_test",
                    strict_t1=True,
                )

    eq_series = pd.Series(equity_vals, index=equity_dates)
    metrics = compute_trade_metrics(
        ledger.closed_trades,
        equity_curve=eq_series,
        initial_capital=account_config.initial_capital,
        periods_per_year=242,
    )

    # Downsample equity curve slightly for JSON payload cleanliness (keep ~250 points max)
    step = max(1, len(equity_dates) // 260)
    sampled_curve = [
        {"date": equity_dates[i], "equity": equity_vals[i]}
        for i in range(0, len(equity_dates), step)
    ]
    if equity_dates and sampled_curve[-1]["date"] != equity_dates[-1]:
        sampled_curve.append({"date": equity_dates[-1], "equity": equity_vals[-1]})

    return {
        "strategy": strategy_name,
        "bucket": bucket,
        "slippage_bps": slippage_bps,
        "start_date": all_dates[0],
        "end_date": all_dates[-1],
        "trading_days": len(all_dates),
        "metrics": metrics,
        "equity_curve": sampled_curve,
        "recent_trades": [t.to_dict() for t in ledger.closed_trades[-20:]],
        "_full_equity": eq_series,
    }


def run_combined_three_bucket_backtest(
    core_signals: Dict[str, pd.DataFrame],
    swing_signals: Dict[str, pd.DataFrame],
    regime_df: pd.DataFrame,
    account_config: AccountConfig = DEFAULT_ACCOUNT,
    slippage_bps: float = 5.0,
    start_date: Optional[str] = None,
) -> Dict[str, Any]:
    """Simulate the integrated Meta-Regime + Core Main Uptrend + Swing T 200k portfolio.

    Computes exact daily metrics on full un-sampled daily equity series vs Equal-Weight Buy & Hold.
    """
    core_cfg = AccountConfig(
        initial_capital=account_config.initial_capital * 0.45,
        commission_rate=account_config.commission_rate,
        min_commission=account_config.min_commission,
        default_slippage_bps=slippage_bps,
        max_single_etf_weight=0.50,
        max_positions=2,
    )
    swing_cfg = AccountConfig(
        initial_capital=account_config.initial_capital * 0.55,
        commission_rate=account_config.commission_rate,
        min_commission=account_config.min_commission,
        default_slippage_bps=slippage_bps,
        max_single_etf_weight=0.35,
        max_positions=4,
    )

    core_res = run_daily_portfolio_backtest(
        "Core_Best_MainUptrend",
        "core",
        core_signals,
        account_config=core_cfg,
        slippage_bps=slippage_bps,
        max_positions=2,
        start_date=start_date,
    )
    swing_res = run_daily_portfolio_backtest(
        "Swing_Best_HighWR",
        "swing",
        swing_signals,
        account_config=swing_cfg,
        slippage_bps=slippage_bps,
        max_positions=4,
        start_date=start_date,
    )

    # Combine EXACT daily equity series (not downsampled points!)
    c_s = core_res.pop("_full_equity", pd.Series(dtype=float))
    s_s = swing_res.pop("_full_equity", pd.Series(dtype=float))
    comb = pd.concat([c_s.rename("core"), s_s.rename("swing")], axis=1).sort_index().ffill().bfill()
    comb["total"] = comb["core"] + comb["swing"]

    # Equal-weight Buy & Hold benchmark over exact same daily calendar
    bh_cols = {}
    for code, df in core_signals.items():
        s = df.set_index("date")["close"].astype(float)
        if start_date:
            s = s[s.index >= start_date]
        if len(s) > 20:
            bh_cols[code] = s / s.iloc[0]
    bh_df = pd.DataFrame(bh_cols).sort_index().ffill()
    bh_eq = (bh_df.mean(axis=1) * account_config.initial_capital).reindex(comb.index).ffill().bfill()

    comb_metrics = compute_trade_metrics(
        [],
        equity_curve=comb["total"],
        initial_capital=account_config.initial_capital,
        periods_per_year=242,
    )
    bh_metrics = compute_trade_metrics(
        [],
        equity_curve=bh_eq,
        initial_capital=account_config.initial_capital,
        periods_per_year=242,
    )

    # Merge trade-level summary across core + swing
    c_m = core_res["metrics"]
    s_m = swing_res["metrics"]
    tot_trades = c_m["num_trades"] + s_m["num_trades"]
    tot_wins = c_m["wins"] + s_m["wins"]
    comb_metrics["num_trades"] = tot_trades
    comb_metrics["wins"] = tot_wins
    comb_metrics["losses"] = tot_trades - tot_wins
    comb_metrics["win_rate_pct"] = round(tot_wins / tot_trades * 100.0, 2) if tot_trades > 0 else 0.0
    comb_metrics["total_net_pnl_rmb"] = round(c_m["total_net_pnl_rmb"] + s_m["total_net_pnl_rmb"], 2)
    comb_metrics["total_commission_rmb"] = round(c_m["total_commission_rmb"] + s_m["total_commission_rmb"], 2)

    # Downsample chart payload cleanly AFTER exact daily metric calculation
    idx_list = list(comb.index)
    step = max(1, len(idx_list) // 260)
    sampled_idx = [idx_list[i] for i in range(0, len(idx_list), step)]
    if idx_list and sampled_idx[-1] != idx_list[-1]:
        sampled_idx.append(idx_list[-1])

    curve_out = [
        {
            "date": str(d),
            "total": round(float(comb.loc[d, "total"]), 2),
            "core": round(float(comb.loc[d, "core"]), 2),
            "swing": round(float(comb.loc[d, "swing"]), 2),
            "benchmark_bh": round(float(bh_eq.loc[d]), 2),
        }
        for d in sampled_idx
    ]

    return {
        "combined_metrics": comb_metrics,
        "benchmark_bh_metrics": bh_metrics,
        "core_metrics": c_m,
        "swing_metrics": s_m,
        "equity_curve": curve_out,
    }


def run_intraday_t_universe_backtest(
    strategy_name: str,
    intraday_map: Dict[str, pd.DataFrame],
    daily_map: Dict[str, pd.DataFrame],
    leader_intraday_map: Optional[Dict[str, pd.DataFrame]] = None,
    account_config: AccountConfig = DEFAULT_ACCOUNT,
    t_config: IntradayTConfig = IntradayTConfig(),
    slippage_bps: float = 5.0,
    prepared_intraday_map: Optional[Dict[str, pd.DataFrame]] = None,
    prepared_phase_masks: Optional[Dict[str, Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Run an Intraday T strategy across all intraday-suitable ETFs with strict T+1 enforcement."""
    all_trades: List[TradeRecord] = []
    per_etf_summary: List[Dict[str, Any]] = []
    bench_bars = intraday_map.get("510300")

    from etf_t.strategies.phase import compute_historical_intraday_eligibility_mask

    for code, idf in intraday_map.items():
        meta = ETF_MAP.get(code)
        if meta is None or not meta.intraday_suitable:
            continue
        leaders = []
        if leader_intraday_map and prepared_intraday_map is None:
            for lc in meta.leaders:
                if lc in leader_intraday_map:
                    leaders.append(leader_intraday_map[lc])
        ddf = daily_map.get(code)
        if prepared_phase_masks is not None:
            phase_mask = prepared_phase_masks.get(code)
        else:
            phase_mask = compute_historical_intraday_eligibility_mask(ddf, code=code) if ddf is not None else None
        trades = simulate_intraday_t_on_etf(
            symbol=code,
            strategy_name=strategy_name,
            intraday_df=idf,
            daily_df=ddf,
            leader_bars=leaders if leaders else None,
            bench_bars=bench_bars,
            account_config=account_config,
            t_config=t_config,
            slippage_bps=slippage_bps,
            prepared_df=prepared_intraday_map.get(code) if prepared_intraday_map else None,
            phase_by_day=phase_mask,
        )
        all_trades.extend(trades)
        if trades:
            m_etf = compute_trade_metrics(trades, initial_capital=t_config.tranche_rmb)
            per_etf_summary.append(
                {
                    "code": code,
                    "name": meta.name,
                    "num_trades": m_etf["num_trades"],
                    "win_rate_pct": m_etf["win_rate_pct"],
                    "expectancy_pct": m_etf["expectancy_pct"],
                    "net_pnl_rmb": m_etf["total_net_pnl_rmb"],
                }
            )

    # Build cumulative intraday alpha curve (pure EOD-neutral T overlay PnL on 200k account!)
    all_trades.sort(key=lambda t: t.exit_time)
    eq_points = []
    cum_eq = account_config.initial_capital
    by_day_pnl: Dict[str, float] = {}
    for t in all_trades:
        d = t.exit_time[:10]
        by_day_pnl[d] = by_day_pnl.get(d, 0.0) + t.net_pnl
    for d in sorted(by_day_pnl.keys()):
        cum_eq += by_day_pnl[d]
        eq_points.append({"date": d, "equity": round(cum_eq, 2)})

    eq_series = pd.Series([p["equity"] for p in eq_points], index=[p["date"] for p in eq_points]) if eq_points else None
    metrics = compute_trade_metrics(
        all_trades,
        equity_curve=eq_series,
        initial_capital=account_config.initial_capital,
        periods_per_year=242,
    )
    pos_t_trades = [t for t in all_trades if t.direction == "pos_t"]
    rev_t_trades = [t for t in all_trades if t.direction == "rev_t"]
    eod_flat_cnt = sum(1 for t in all_trades if t.exit_reason == "eod_force_flat")

    per_etf_summary.sort(key=lambda x: x["net_pnl_rmb"], reverse=True)
    return {
        "strategy": strategy_name,
        "bucket": "intraday",
        "slippage_bps": slippage_bps,
        "metrics": metrics,
        "pos_t_count": len(pos_t_trades),
        "pos_t_win_rate_pct": round(sum(1 for t in pos_t_trades if t.net_pnl > 0) / len(pos_t_trades) * 100.0, 2) if pos_t_trades else 0.0,
        "rev_t_count": len(rev_t_trades),
        "rev_t_win_rate_pct": round(sum(1 for t in rev_t_trades if t.net_pnl > 0) / len(rev_t_trades) * 100.0, 2) if rev_t_trades else 0.0,
        "eod_force_flat_rate_pct": round(eod_flat_cnt / len(all_trades) * 100.0, 1) if all_trades else 0.0,
        "per_etf": per_etf_summary,
        "equity_curve": eq_points,
        "recent_trades": [t.to_dict() for t in all_trades[-20:]],
    }
