"""Real-time K-line candlestick & buy/sell marker engine (1m / 5m / 15m / daily)."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from etf_t.config import DEFAULT_ACCOUNT
from etf_t.data.fetcher import (
    fetch_daily_etf,
    fetch_intraday_bars,
    fetch_realtime_quotes,
)
from etf_t.data.watchlist import get_custom_codes, get_etf_meta
from etf_t.strategies.indicators import atr, compute_intraday_vwap, ema, overnight_intraday_decomp, rsi
from etf_t.strategies.intraday_t import IntradayTConfig, simulate_intraday_t_on_etf
from etf_t.strategies.main_uptrend import generate_main_uptrend_signals
from etf_t.strategies.phase import classify_single_etf_phase
from etf_t.strategies.swing_t import generate_swing_t_signals


def _append_live_daily_bar(daily_df: pd.DataFrame, quote: Optional[Dict[str, Any]]) -> pd.DataFrame:
    """Append or update today's live daily candle from real-time Tencent quote."""
    if not quote or float(quote.get("price") or 0) <= 0:
        return daily_df
    upd = str(quote.get("update_time") or "")
    today_date = upd[:10] if len(upd) >= 10 else dt.date.today().strftime("%Y-%m-%d")
    if not today_date or not today_date[0].isdigit():
        return daily_df

    live_row = {
        "date": today_date,
        "open": float(quote["open"] or quote["price"]),
        "high": float(quote["high"] or quote["price"]),
        "low": float(quote["low"] or quote["price"]),
        "close": float(quote["price"]),
        "volume": float(quote["volume"] or 0.0),
        "amount": float(quote["amount_rmb"] or 0.0),
    }
    if daily_df is None or daily_df.empty:
        return pd.DataFrame([live_row])

    d = daily_df.copy()
    last_date = str(d["date"].iloc[-1])
    if today_date > last_date:
        d = pd.concat([d, pd.DataFrame([live_row])], ignore_index=True)
    elif today_date == last_date:
        for k, v in live_row.items():
            d.loc[d.index[-1], k] = v
    return d.sort_values("date").reset_index(drop=True)


def _fuse_live_intraday_bar(idf: pd.DataFrame, quote: Optional[Dict[str, Any]], period_min: int) -> pd.DataFrame:
    """Update the latest intraday candle with live price so the K-line ticks in real time."""
    if idf is None or idf.empty or not quote or float(quote.get("price") or 0) <= 0:
        return idf
    px = float(quote["price"])
    upd = str(quote.get("update_time") or "")
    if len(upd) < 16:
        return idf
    live_day = upd[:10]
    d = idf.copy()
    last_ts = str(d["datetime"].iloc[-1])
    last_day = last_ts[:10]

    # Floor live timestamp to current period bucket if on same trading day and >= last bar
    if live_day == last_day and upd >= last_ts:
        hh = int(upd[11:13])
        mm = int(upd[14:16])
        if (9 <= hh <= 11) or (13 <= hh <= 15):
            bucket_m = ((mm // period_min) + 1) * period_min
            if bucket_m >= 60:
                hh += 1
                bucket_m -= 60
            bucket_ts = f"{live_day} {hh:02d}:{bucket_m:02d}:00"
            if bucket_ts == last_ts:
                d.loc[d.index[-1], "close"] = px
                d.loc[d.index[-1], "high"] = max(float(d.loc[d.index[-1], "high"]), px)
                d.loc[d.index[-1], "low"] = min(float(d.loc[d.index[-1], "low"]), px)
            elif bucket_ts > last_ts and f"{hh:02d}:{bucket_m:02d}" <= "15:00":
                prev_c = float(d["close"].iloc[-1])
                new_bar = {
                    "datetime": bucket_ts,
                    "day": live_day,
                    "open": prev_c,
                    "high": max(prev_c, px),
                    "low": min(prev_c, px),
                    "close": px,
                    "volume": 0.0,
                    "amount": 0.0,
                }
                d = pd.concat([d, pd.DataFrame([new_bar])], ignore_index=True)
    return d


def build_kline_chart_payload(
    code: str,
    period: str = "5m",
    daily_map: Optional[Dict[str, pd.DataFrame]] = None,
    shares_df: Optional[pd.DataFrame] = None,
) -> Dict[str, Any]:
    """Build real-time K-line OHLCV + indicator overlays + explicit buy/sell markers for ECharts."""
    custom_codes = get_custom_codes()
    meta = get_etf_meta(code)
    is_custom = code in custom_codes

    # Live quote for this ETF
    quote = fetch_realtime_quotes([code]).get(code)
    name = (meta.name if meta else None) or (str(quote["name"]) if quote else code)

    # Ensure daily DataFrame exists (works even for newly added custom watchlist ETFs!)
    daily_df = daily_map.get(code) if (daily_map and code in daily_map) else None
    if daily_df is None or daily_df.empty:
        daily_df = fetch_daily_etf(code, start_date="2023-01-01", use_cache=True)

    phase_info = classify_single_etf_phase(
        daily_df, shares_df=shares_df, code=code, is_custom=is_custom
    )

    if period == "daily":
        return _build_daily_kline(code, name, daily_df, daily_map or {code: daily_df}, shares_df, quote, phase_info)

    period_num = {"1m": "1", "5m": "5", "15m": "15"}.get(period, "5")
    period_int = int(period_num)
    idf = fetch_intraday_bars(code, period=period_num, use_cache=True, max_cache_age_minutes=1.0)
    idf = _fuse_live_intraday_bar(idf, quote, period_int)
    if idf is None or idf.empty:
        return {
            "code": code,
            "name": name,
            "period": period,
            "phase_info": phase_info,
            "live_quote": quote,
            "bars": [],
            "markers": [],
            "trade_pairs": [],
        }

    # Estimate dynamic ATR% from daily_df for VWAP bands
    atrp = 0.018
    if daily_df is not None and len(daily_df) >= 22:
        d_s = daily_df.sort_values("date")
        tr = atr(d_s["high"].astype(float), d_s["low"].astype(float), d_s["close"].astype(float), 14)
        if pd.notna(tr.iloc[-1]) and float(d_s["close"].iloc[-1]) > 0:
            atrp = float(np.clip(tr.iloc[-1] / d_s["close"].iloc[-1], 0.009, 0.045))
    band_pct = max(0.0055, 0.45 * atrp)

    # Display last ~150 bars (approx 3 trading days for 5m, 1 trading day for 1m, 9 days for 15m)
    view_bars = 160 if period_int == 5 else (240 if period_int == 1 else 140)
    sub = idf.tail(max(view_bars, 160)).reset_index(drop=True).copy()
    sub["vwap"] = compute_intraday_vwap(sub)
    sub["vwap_upper"] = sub["vwap"] * (1.0 + band_pct)
    sub["vwap_lower"] = sub["vwap"] * (1.0 - band_pct)
    sub["rsi6"] = rsi(sub["close"].astype(float), 6)

    # Run our Champion Intraday T (OpeningGapFade) + VWAP Exhaustion Reversion directly on `sub`
    # to generate exact historical & today's buy/sell markers on the K-line!
    t_cfg = IntradayTConfig(base_position_rmb=55_000.0, tranche_rmb=20_000.0)
    gap_trades = simulate_intraday_t_on_etf(
        symbol=code,
        strategy_name="IT_Original_OpeningGapFade",
        intraday_df=sub,
        daily_df=daily_df,
        account_config=DEFAULT_ACCOUNT,
        t_config=t_cfg,
        slippage_bps=5.0,
    )
    vwap_trades = simulate_intraday_t_on_etf(
        symbol=code,
        strategy_name="IT_HighWR_ExhaustionRevert",
        intraday_df=sub,
        daily_df=daily_df,
        account_config=DEFAULT_ACCOUNT,
        t_config=t_cfg,
        slippage_bps=5.0,
    )

    # Keep displayed tail window
    disp = sub.tail(view_bars).reset_index(drop=True)
    ts_set = set(disp["datetime"].astype(str))
    markers: List[Dict[str, Any]] = []
    trade_pairs: List[Dict[str, Any]] = []

    strat_label = {
        "IT_Original_OpeningGapFade": "早盘缺口T(冠军#4)",
        "IT_HighWR_ExhaustionRevert": "VWAP衰竭拐头T",
    }
    exit_label_map = {
        "vwap_target": "目标止盈平回",
        "intraday_stop": "日内止损平回",
        "eod_force_flat": "14:50强归位",
    }

    for tr in sorted(gap_trades + vwap_trades, key=lambda x: x.entry_time):
        if tr.entry_time not in ts_set and tr.exit_time not in ts_set:
            continue
        s_zh = strat_label.get(tr.strategy, tr.strategy)
        is_pos = tr.direction == "pos_t"
        if tr.entry_time in ts_set:
            markers.append(
                {
                    "ts": tr.entry_time,
                    "price": round(tr.entry_price, 4),
                    "kind": "buy" if is_pos else "sell",
                    "label": "正T买" if is_pos else "倒T卖",
                    "strategy": s_zh,
                    "detail": f"{s_zh} · {'先买后卖' if is_pos else '先卖后买'} @ {tr.entry_price:.4f}",
                }
            )
        if tr.exit_time in ts_set:
            e_zh = exit_label_map.get(tr.exit_reason, tr.exit_reason)
            markers.append(
                {
                    "ts": tr.exit_time,
                    "price": round(tr.exit_price, 4),
                    "kind": "exit_sell" if is_pos else "exit_buy",
                    "label": "平卖" if is_pos else "回买",
                    "strategy": s_zh,
                    "detail": f"{s_zh} · {e_zh} @ {tr.exit_price:.4f} (净收益 {tr.return_pct:+.2f}%, ¥{tr.net_pnl:+.1f})",
                }
            )
        trade_pairs.append(
            {
                "strategy": s_zh,
                "direction": "正T(先买后卖)" if is_pos else "倒T(先卖后买)",
                "entry_time": tr.entry_time,
                "exit_time": tr.exit_time,
                "entry_price": tr.entry_price,
                "exit_price": tr.exit_price,
                "return_pct": tr.return_pct,
                "net_pnl": tr.net_pnl,
                "exit_reason": exit_label_map.get(tr.exit_reason, tr.exit_reason),
            }
        )

    # Also annotate real-time active trigger on the latest bar (IOPV / VWAP / Opening Gap live cue)
    if quote and len(disp) > 0 and phase_info.get("eligible_for_intraday_t"):
        last_ts = str(disp["datetime"].iloc[-1])
        px = float(quote["price"])
        vwap_live = float(quote["vwap"] or disp["vwap"].iloc[-1])
        prem = quote.get("premium_pct")
        vwap_dev = (px / vwap_live - 1.0) if vwap_live > 0 else 0.0
        if prem is not None and prem <= -0.30:
            markers.append(
                {
                    "ts": last_ts,
                    "price": round(px, 4),
                    "kind": "live_buy",
                    "label": "实时正T买",
                    "strategy": "实时IOPV折价脉冲(#2)",
                    "detail": f"实时IOPV折价 {prem:.2f}%，建议被动限价正T买 @ {px:.4f}",
                }
            )
        elif prem is not None and prem >= 0.30:
            markers.append(
                {
                    "ts": last_ts,
                    "price": round(px, 4),
                    "kind": "live_sell",
                    "label": "实时倒T卖",
                    "strategy": "实时IOPV溢价脉冲(#2)",
                    "detail": f"实时IOPV溢价 +{prem:.2f}%，建议被动限价倒T卖 @ {px:.4f}",
                }
            )
        elif vwap_dev <= -band_pct:
            markers.append(
                {
                    "ts": last_ts,
                    "price": round(px, 4),
                    "kind": "live_buy",
                    "label": "实时正T区",
                    "strategy": "实时VWAP下轨偏离",
                    "detail": f"现价低于VWAP {vwap_dev*100:.2f}% (阈值-{band_pct*100:.2f}%)，关注5m企稳正T",
                }
            )
        elif vwap_dev >= band_pct and phase_info.get("phase") != "MAIN_UPTREND":
            markers.append(
                {
                    "ts": last_ts,
                    "price": round(px, 4),
                    "kind": "live_sell",
                    "label": "实时倒T区",
                    "strategy": "实时VWAP上轨偏离",
                    "detail": f"现价高于VWAP +{vwap_dev*100:.2f}% (阈值+{band_pct*100:.2f}%)，关注滞涨倒T",
                }
            )

    bars_out = [
        {
            "ts": str(r["datetime"]),
            "open": round(float(r["open"]), 4),
            "close": round(float(r["close"]), 4),
            "low": round(float(r["low"]), 4),
            "high": round(float(r["high"]), 4),
            "volume": round(float(r["volume"]), 0),
            "vwap": round(float(r["vwap"]), 4),
            "vwap_upper": round(float(r["vwap_upper"]), 4),
            "vwap_lower": round(float(r["vwap_lower"]), 4),
        }
        for r in disp.to_dict("records")
    ]

    return {
        "code": code,
        "name": name,
        "period": period,
        "band_pct": round(band_pct * 100.0, 2),
        "phase_info": phase_info,
        "live_quote": quote,
        "bars": bars_out,
        "markers": markers,
        "trade_pairs": trade_pairs[-12:],
    }


def _build_daily_kline(
    code: str,
    name: str,
    daily_df: Optional[pd.DataFrame],
    daily_map: Dict[str, pd.DataFrame],
    shares_df: Optional[pd.DataFrame],
    quote: Optional[Dict[str, Any]],
    phase_info: Dict[str, Any],
) -> Dict[str, Any]:
    """Build 140-day Daily K-line with EMA5/20/60 and Champion Main Uptrend + Swing T markers."""
    if daily_df is None or daily_df.empty:
        return {
            "code": code,
            "name": name,
            "period": "daily",
            "phase_info": phase_info,
            "live_quote": quote,
            "bars": [],
            "markers": [],
            "trade_pairs": [],
        }

    d_live = _append_live_daily_bar(daily_df, quote)
    c = d_live["close"].astype(float)
    d_live["ema5"] = ema(c, 5)
    d_live["ema20"] = ema(c, 20)
    d_live["ema60"] = ema(c, 60)

    # Generate Champion Swing T & Main Uptrend signals over full daily history
    local_map = dict(daily_map)
    local_map[code] = d_live
    sw_sig = generate_swing_t_signals("SW_Original_IntradayAccumDip", {code: d_live}, shares_df=shares_df).get(code)
    mu_sig = generate_main_uptrend_signals("MU_Original_SmartIntradayLeader", local_map, shares_df=shares_df).get(code)

    disp = d_live.tail(140).reset_index(drop=True)
    date_set = set(disp["date"].astype(str))
    markers: List[Dict[str, Any]] = []

    if sw_sig is not None:
        in_sw = False
        for r in sw_sig.to_dict("records"):
            dt_str = str(r["date"])
            if not in_sw and bool(r.get("entry_signal")):
                in_sw = True
                if dt_str in date_set:
                    markers.append(
                        {
                            "ts": dt_str,
                            "price": round(float(r["low"]) * 0.995, 4),
                            "kind": "buy",
                            "label": "波段买",
                            "strategy": "隔夜错杀+主力盘中吸筹(冠军波段T)",
                            "detail": f"波段T低吸信号 @ 收盘 {float(r['close']):.4f} (次日开盘介入)",
                        }
                    )
            elif in_sw and bool(r.get("exit_signal")):
                in_sw = False
                if dt_str in date_set:
                    markers.append(
                        {
                            "ts": dt_str,
                            "price": round(float(r["high"]) * 1.005, 4),
                            "kind": "exit_sell",
                            "label": "波段卖",
                            "strategy": "隔夜错杀+主力盘中吸筹(冠军波段T)",
                            "detail": f"站回EMA5/止盈信号 @ 收盘 {float(r['close']):.4f}",
                        }
                    )

    if mu_sig is not None:
        in_mu = False
        for r in mu_sig.to_dict("records"):
            dt_str = str(r["date"])
            if not in_mu and bool(r.get("entry_signal")):
                in_mu = True
                if dt_str in date_set:
                    markers.append(
                        {
                            "ts": dt_str,
                            "price": round(float(r["low"]) * 0.992, 4),
                            "kind": "live_buy",
                            "label": "主升买",
                            "strategy": "Top2 R²主升轮动(冠军主升)",
                            "detail": f"主升段启动信号 @ 收盘 {float(r['close']):.4f}",
                        }
                    )
            elif in_mu and bool(r.get("exit_signal")):
                in_mu = False
                if dt_str in date_set:
                    markers.append(
                        {
                            "ts": dt_str,
                            "price": round(float(r["high"]) * 1.008, 4),
                            "kind": "sell",
                            "label": "主升卖",
                            "strategy": "Top2 R²主升轮动(冠军主升)",
                            "detail": f"主升段退出/破EMA20信号 @ 收盘 {float(r['close']):.4f}",
                        }
                    )

    bars_out = [
        {
            "ts": str(r["date"]),
            "open": round(float(r["open"]), 4),
            "close": round(float(r["close"]), 4),
            "low": round(float(r["low"]), 4),
            "high": round(float(r["high"]), 4),
            "volume": round(float(r["volume"]), 0),
            "ema5": round(float(r["ema5"]), 4) if pd.notna(r["ema5"]) else None,
            "ema20": round(float(r["ema20"]), 4) if pd.notna(r["ema20"]) else None,
            "ema60": round(float(r["ema60"]), 4) if pd.notna(r["ema60"]) else None,
        }
        for r in disp.to_dict("records")
    ]

    return {
        "code": code,
        "name": name,
        "period": "daily",
        "phase_info": phase_info,
        "live_quote": quote,
        "bars": bars_out,
        "markers": markers,
        "trade_pairs": [],
    }
