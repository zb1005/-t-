"""Mature Classic Multi-Timeframe MACD Intraday T Engine (MACD 12/26/9 + VWAP + BOLL 20/2).

Built specifically for A-share T+1 ETF traders who rely on classic MACD structures:
- Multi-timeframe resonance: Daily (trend context) + 15m (intraday direction) + 5m (core T structure) + 1m (trigger).
- Classic transparent signals only:
    1. 顶背离 / 底背离 (Price swing new high/low vs DIF & MACD histogram divergence)
    2. 极值柱缩 (BOLL(20,2) upper/lower band or VWAP extreme + 2-bar MACD histogram contraction: 红柱缩脚 / 绿柱抽脚)
    3. 零轴顺势金叉 / 死叉 (水上金叉 / 水下死叉)
- Strict A-share T+1 position binding (ZERO orphan sell markers!):
    - watch_only (空仓): Buy/entry reference markers only — never emits sell markers.
    - reverse_t_only (全仓无闲置现金): Emits 反T高抛 (from sellable shares) -> paired 反T接回;
      if a dip appears before any sell, marks it strictly as informational "满仓观察(缺现金)".
    - both_t (持仓且有现金): Emits paired 正T低吸->正T高抛 and 反T高抛->反T接回.
    - t1_locked (今日新买): No sell markers allowed.
- Opening-30m Trend-Day Protection + IOPV Premium Guard + Leader Stock Temperature.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from etf_t.config import ETF_LEADER_STOCKS
from etf_t.data.fetcher import (
    fetch_daily_etf,
    fetch_intraday_bars,
    fetch_realtime_quotes,
)
from etf_t.data.portfolio import evaluate_t_capability, get_portfolio_item, load_portfolio


def compute_macd_frame(df: pd.DataFrame, is_intraday: bool = True) -> pd.DataFrame:
    """Attach classic MACD(12,26,9), BOLL(20,2), MA5/MA10/MA20, and daily-reset VWAP."""
    out = df.copy().reset_index(drop=True)
    close = out["close"].astype(float)

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    hist = 2.0 * (dif - dea)

    out["dif"] = dif
    out["dea"] = dea
    out["macd"] = hist

    out["ma5"] = close.rolling(5).mean()
    out["ma10"] = close.rolling(10).mean()
    out["ma20"] = close.rolling(20).mean()
    std20 = close.rolling(20).std()
    out["boll_mid"] = out["ma20"]
    out["boll_up"] = out["ma20"] + 2.0 * std20
    out["boll_dn"] = out["ma20"] - 2.0 * std20

    if is_intraday and "day" in out.columns:
        cum_amt = out.groupby("day")["amount"].cumsum()
        cum_vol = out.groupby("day")["volume"].cumsum()
        vwap = np.where(cum_vol > 0, cum_amt / cum_vol, close)
        out["vwap"] = pd.Series(vwap, index=out.index)
    else:
        out["vwap"] = out["ma5"]

    return out


def describe_macd_state(df: pd.DataFrame) -> Dict[str, Any]:
    """Summarize the latest bar's classic MACD status objectively."""
    if df is None or len(df) < 5:
        return {
            "status": "数据不足",
            "bias": "neutral",
            "dif": None,
            "dea": None,
            "macd": None,
            "zone": "未知",
            "cross": None,
        }
    d = compute_macd_frame(df, is_intraday=("day" in df.columns))
    dif = float(d["dif"].iloc[-1])
    dea = float(d["dea"].iloc[-1])
    hist = float(d["macd"].iloc[-1])
    prev_dif = float(d["dif"].iloc[-2])
    prev_dea = float(d["dea"].iloc[-2])
    prev_hist = float(d["macd"].iloc[-2])

    zone = "水上(多头区)" if dif >= 0 and dea >= 0 else ("水下(空头区)" if dif < 0 and dea < 0 else "零轴附近")
    cross = None
    if prev_dif <= prev_dea and dif > dea:
        cross = "水上金叉" if dif >= 0 else "水下金叉"
    elif prev_dif >= prev_dea and dif < dea:
        cross = "水上死叉" if dif >= 0 else "水下死叉"

    if hist > 0:
        if hist >= prev_hist:
            status = f"{zone}·红柱放大"
            bias = "bull"
        else:
            status = f"{zone}·红柱缩短"
            bias = "caution_high"
    else:
        if hist <= prev_hist:
            status = f"{zone}·绿柱放大"
            bias = "bear"
        else:
            status = f"{zone}·绿柱抽脚"
            bias = "caution_low"

    if cross:
        status = f"{cross}（{status}）"

    return {
        "status": status,
        "bias": bias,
        "dif": round(dif, 5),
        "dea": round(dea, 5),
        "macd": round(hist, 5),
        "zone": zone,
        "cross": cross,
    }


def _detect_raw_macd_candidates(df: pd.DataFrame, is_intraday: bool = True) -> List[Dict[str, Any]]:
    """Detect raw classic MACD buy/sell candidates (divergence, BOLL/VWAP extreme contraction, zero-axis cross)."""
    n = len(df)
    if n < 28:
        return []

    high = df["high"].to_numpy(dtype=float)
    low = df["low"].to_numpy(dtype=float)
    close = df["close"].to_numpy(dtype=float)
    dif = df["dif"].to_numpy(dtype=float)
    dea = df["dea"].to_numpy(dtype=float)
    hist = df["macd"].to_numpy(dtype=float)
    boll_up = df["boll_up"].to_numpy(dtype=float)
    boll_dn = df["boll_dn"].to_numpy(dtype=float)
    vwap = df["vwap"].to_numpy(dtype=float)
    times = df["datetime"].astype(str).tolist() if is_intraday else df["date"].astype(str).tolist()

    # Track confirmed local swing highs & lows (radius 2 bars) for clean divergence checks
    swing_highs: List[Tuple[int, float, float]] = []  # (idx, price_high, dif_val)
    swing_lows: List[Tuple[int, float, float]] = []   # (idx, price_low, dif_val)

    raw_events: List[Dict[str, Any]] = []
    cooldown_buy = -10
    cooldown_sell = -10
    min_gap = 6 if is_intraday else 5

    for i in range(25, n):
        # Update confirmed swing points at i - 2 (no lookahead)
        k = i - 2
        if k >= 4:
            if high[k] >= np.max(high[k - 2 : k + 3]) and hist[k] > 0:
                swing_highs.append((k, high[k], max(dif[k - 1 : k + 2])))
                swing_highs = swing_highs[-6:]
            if low[k] <= np.min(low[k - 2 : k + 3]) and hist[k] < 0:
                swing_lows.append((k, low[k], min(dif[k - 1 : k + 2])))
                swing_lows = swing_lows[-6:]

        # Skip opening 5m auction noise & closing 5m on intraday
        if is_intraday:
            hhmm = times[i][11:16]
            if hhmm < "09:40" or hhmm > "14:50":
                continue

        # 1. Bearish Divergence (顶背离): recent high >= prior peak, DIF lower, red bar turning down
        sell_reason = None
        sell_tag = None
        if i - cooldown_sell >= min_gap:
            recent_hi = float(np.max(high[max(0, i - 2) : i + 1]))
            if swing_highs and hist[i - 1] > 0 and hist[i] < hist[i - 1]:
                for p_idx, p_hi, p_dif in reversed(swing_highs):
                    dist = i - p_idx
                    if 6 <= dist <= 45:
                        if recent_hi >= p_hi * 0.999 and dif[i] < p_dif * 0.92 and p_dif > 0:
                            sell_tag = "顶背离"
                            sell_reason = (
                                f"价格新高({recent_hi:.3f}≥前高{p_hi:.3f})但MACD DIF走低({dif[i]:.4f}<{p_dif:.4f})且红柱缩短"
                            )
                            break

            # 2. Extreme Upper Band / VWAP + 2-bar red histogram contraction (极值红柱缩脚)
            if not sell_reason and not np.isnan(boll_up[i]):
                vwap_dev = (close[i] / vwap[i] - 1.0) * 100.0 if vwap[i] > 0 else 0.0
                at_high_extreme = (high[i - 1] >= boll_up[i - 1] * 0.999) or (is_intraday and vwap_dev >= 1.1)
                if at_high_extreme and hist[i - 2] > hist[i - 1] > hist[i] > 0:
                    sell_tag = "红柱缩脚"
                    sell_reason = f"触及BOLL上轨/偏离均线({vwap_dev:+.2f}%)，MACD红柱连续2根缩短"

            # 3. Dead cross below zero near VWAP resistance (水下死叉)
            if not sell_reason and dif[i - 1] >= dea[i - 1] and dif[i] < dea[i] and dif[i] < 0:
                if is_intraday and vwap[i] > 0 and close[i] >= vwap[i] * 0.996:
                    sell_tag = "水下死叉"
                    sell_reason = "反抽至分时均线附近出现MACD水下死叉，弱势反抽受阻"

        if sell_reason:
            raw_events.append(
                {
                    "idx": i,
                    "time": times[i],
                    "price": round(float(close[i]), 4),
                    "high": round(float(high[i]), 4),
                    "low": round(float(low[i]), 4),
                    "side": "sell",
                    "tag": sell_tag,
                    "reason": sell_reason,
                }
            )
            cooldown_sell = i

        # 1. Bullish Divergence (底背离): recent low <= prior trough, DIF higher, green bar shortening
        buy_reason = None
        buy_tag = None
        if i - cooldown_buy >= min_gap:
            recent_lo = float(np.min(low[max(0, i - 2) : i + 1]))
            if swing_lows and hist[i - 1] < 0 and hist[i] > hist[i - 1]:
                for p_idx, p_lo, p_dif in reversed(swing_lows):
                    dist = i - p_idx
                    if 6 <= dist <= 45:
                        if recent_lo <= p_lo * 1.001 and dif[i] > p_dif * 0.92 and p_dif < 0:
                            buy_tag = "底背离"
                            buy_reason = (
                                f"价格新低({recent_lo:.3f}≤前低{p_lo:.3f})但MACD DIF抬升({dif[i]:.4f}>{p_dif:.4f})且绿柱抽脚"
                            )
                            break

            # 2. Extreme Lower Band / VWAP + 2-bar green histogram shortening (极值绿柱抽脚)
            if not buy_reason and not np.isnan(boll_dn[i]):
                vwap_dev = (close[i] / vwap[i] - 1.0) * 100.0 if vwap[i] > 0 else 0.0
                at_low_extreme = (low[i - 1] <= boll_dn[i - 1] * 1.001) or (is_intraday and vwap_dev <= -1.1)
                if at_low_extreme and hist[i - 2] < hist[i - 1] < hist[i] < 0:
                    buy_tag = "绿柱抽脚"
                    buy_reason = f"触及BOLL下轨/偏离均线({vwap_dev:+.2f}%)，MACD绿柱连续2根缩短"

            # 3. Golden cross above zero near support (水上金叉)
            if not buy_reason and dif[i - 1] <= dea[i - 1] and dif[i] > dea[i] and dif[i] > 0:
                buy_tag = "水上金叉"
                buy_reason = "零轴上方回踩不破再现MACD水上金叉，多头接力"

        if buy_reason:
            raw_events.append(
                {
                    "idx": i,
                    "time": times[i],
                    "price": round(float(close[i]), 4),
                    "high": round(float(high[i]), 4),
                    "low": round(float(low[i]), 4),
                    "side": "buy",
                    "tag": buy_tag,
                    "reason": buy_reason,
                }
            )
            cooldown_buy = i

    return raw_events


def _bind_markers_to_position(
    raw_events: List[Dict[str, Any]],
    cap: Dict[str, Any],
    is_intraday: bool,
    window_start_idx: int,
) -> List[Dict[str, Any]]:
    """Filter and pair raw MACD turning points strictly against user's real A-share T+1 position.

    Guarantees ZERO orphan sell markers:
    - watch_only (empty): NEVER shows any sell marker; only buy/entry signals inside window.
    - t1_locked: NEVER shows any sell marker.
    - reverse_t_only (full position, no cash):
        - Intraday: sells become `反T高抛` (valid because user holds sellable base shares);
          buys AFTER a sell on the same day become `反T接回` (closing the T loop).
          Buys BEFORE any sell on that day are downgraded to info-only `低点观察(满仓缺现金)`.
        - Daily: NEVER shows orphan historical sells without a visible buy in the window;
          only marks the latest-zone sell if it's within the last 5 bars (relevant to current holding).
    - both_t (held + spare cash):
        - Intraday: pairs both `正T低吸 -> 正T高抛` and `反T高抛 -> 反T接回` cleanly per day.
    """
    mode = cap["mode"]
    visible = [e for e in raw_events if e["idx"] >= window_start_idx]
    markers: List[Dict[str, Any]] = []

    if not is_intraday:
        # Daily chart: never show orphan sell without prior visible buy in chart window
        has_visible_buy = False
        max_idx = max((e["idx"] for e in visible), default=0)
        for ev in visible:
            if ev["side"] == "buy":
                has_visible_buy = True
                markers.append(
                    {
                        "time": ev["time"],
                        "price": ev["price"],
                        "type": "buy",
                        "label": f"日线{ev['tag']}",
                        "reason": ev["reason"],
                    }
                )
            elif ev["side"] == "sell":
                if mode in ("reverse_t_only", "both_t") and (has_visible_buy or (max_idx - ev["idx"] <= 3)):
                    markers.append(
                        {
                            "time": ev["time"],
                            "price": ev["price"],
                            "type": "sell",
                            "label": f"持仓减仓参考·{ev['tag']}",
                            "reason": ev["reason"],
                        }
                    )
        return markers

    # Intraday charts: group strictly by trading day so each T-cycle is self-contained
    by_day: Dict[str, List[Dict[str, Any]]] = {}
    for ev in visible:
        day = ev["time"][:10]
        by_day.setdefault(day, []).append(ev)

    for day in sorted(by_day.keys()):
        day_events = by_day[day]
        # Track intraday T state: 0 = flat T, +1 = bought first (need sell to close 正T), -1 = sold first (need buyback to close 反T)
        t_state = 0
        for ev in day_events:
            if mode == "watch_only":
                if ev["side"] == "buy":
                    markers.append(
                        {
                            "time": ev["time"],
                            "price": ev["price"],
                            "type": "buy",
                            "label": f"低吸参考·{ev['tag']}",
                            "reason": ev["reason"],
                        }
                    )
            elif mode == "t1_locked":
                if ev["side"] == "buy":
                    markers.append(
                        {
                            "time": ev["time"],
                            "price": ev["price"],
                            "type": "info",
                            "label": f"买点观察·{ev['tag']}",
                            "reason": ev["reason"] + "（今日T+1锁定不可卖）",
                        }
                    )
            elif mode == "reverse_t_only":
                if ev["side"] == "sell" and t_state == 0:
                    t_state = -1
                    markers.append(
                        {
                            "time": ev["time"],
                            "price": ev["price"],
                            "type": "sell",
                            "label": f"反T高抛·{ev['tag']}",
                            "reason": ev["reason"] + "（全仓底仓可卖，建议先抛20%~30%）",
                        }
                    )
                elif ev["side"] == "buy":
                    if t_state == -1:
                        t_state = 0
                        markers.append(
                            {
                                "time": ev["time"],
                                "price": ev["price"],
                                "type": "buy",
                                "label": f"反T接回·{ev['tag']}",
                                "reason": ev["reason"] + "（完成反T闭环，摊低成本）",
                            }
                        )
                    else:
                        markers.append(
                            {
                                "time": ev["time"],
                                "price": ev["price"],
                                "type": "info",
                                "label": f"低点观察·{ev['tag']}",
                                "reason": ev["reason"] + "（当前全仓无闲置现金，仅作企稳观察）",
                            }
                        )
            else:
                # both_t: supports both 正T and 反T cleanly paired
                if ev["side"] == "buy":
                    if t_state == -1:
                        t_state = 0
                        markers.append(
                            {
                                "time": ev["time"],
                                "price": ev["price"],
                                "type": "buy",
                                "label": f"反T接回·{ev['tag']}",
                                "reason": ev["reason"],
                            }
                        )
                    elif t_state == 0:
                        t_state = 1
                        markers.append(
                            {
                                "time": ev["time"],
                                "price": ev["price"],
                                "type": "buy",
                                "label": f"正T低吸·{ev['tag']}",
                                "reason": ev["reason"],
                            }
                        )
                elif ev["side"] == "sell":
                    if t_state == 1:
                        t_state = 0
                        markers.append(
                            {
                                "time": ev["time"],
                                "price": ev["price"],
                                "type": "sell",
                                "label": f"正T高抛·{ev['tag']}",
                                "reason": ev["reason"],
                            }
                        )
                    elif t_state == 0:
                        t_state = -1
                        markers.append(
                            {
                                "time": ev["time"],
                                "price": ev["price"],
                                "type": "sell",
                                "label": f"反T高抛·{ev['tag']}",
                                "reason": ev["reason"],
                            }
                        )

    return markers


def _check_trend_day_protection(m5_today: pd.DataFrame, m15_state: Dict[str, Any]) -> Dict[str, Any]:
    """Opening-30m Trend-Day Protection Switch: prevents selling too early on a strong squeeze-up day."""
    if m5_today is None or len(m5_today) < 6:
        return {"active": False, "label": "常态震荡模式", "detail": "开盘样本不足或未形成单边逼空"}

    first6 = m5_today.head(6)
    open_p = float(first6["open"].iloc[0])
    p_1000 = float(first6["close"].iloc[-1])
    last_p = float(m5_today["close"].iloc[-1])
    last_vwap = float(m5_today["vwap"].iloc[-1]) if "vwap" in m5_today.columns else open_p
    ret_30m = (p_1000 / open_p - 1.0) * 100.0 if open_p > 0 else 0.0

    above_vwap_ratio = float((m5_today["close"] >= m5_today["vwap"]).mean()) if "vwap" in m5_today.columns else 0.5
    is_trend_up = (
        ret_30m >= 1.2
        and last_p > last_vwap
        and above_vwap_ratio >= 0.72
        and m15_state.get("bias") == "bull"
    )
    is_trend_down = (
        ret_30m <= -1.2
        and last_p < last_vwap
        and above_vwap_ratio <= 0.28
        and m15_state.get("bias") == "bear"
    )

    if is_trend_up:
        return {
            "active": True,
            "direction": "up",
            "label": "单边上涨趋势保护（防卖飞）",
            "detail": f"开盘30m涨 {ret_30m:+.2f}%、全天{above_vwap_ratio*100:.0f}%时间站稳VWAP且15m MACD红柱放大：严禁过早反T卖飞底仓，等待明显5m顶背离再高抛。",
        }
    if is_trend_down:
        return {
            "active": True,
            "direction": "down",
            "label": "单边下跌保护（防接飞刀）",
            "detail": f"开盘30m跌 {ret_30m:+.2f}%、价格持续压制在VWAP下方且15m MACD绿柱放大：严禁盲目抄底正T，等待明确5m底背离+站回均线。",
        }
    return {
        "active": False,
        "direction": "range",
        "label": "震荡做T适宜环境",
        "detail": f"开盘30m涨跌 {ret_30m:+.2f}%，站上VWAP占比 {above_vwap_ratio*100:.0f}%，适合按5m MACD顶底背离与布林带上下轨执行高抛低吸。",
    }


def _check_time_window(update_time: str) -> Dict[str, str]:
    try:
        hhmm = str(update_time).split(" ")[-1][:5]
    except Exception:
        hhmm = ""
    if not hhmm or len(hhmm) != 5 or ":" not in hhmm:
        return {"zone": "closed", "label": "盘后复盘时段", "advice": "当前非交易时段，请结合日线与5m结构制定明日三情景计划。"}
    if "09:30" <= hhmm < "09:40":
        return {"zone": "open_noise", "label": "开盘前10分钟（观察不急动）", "advice": "集合竞价余波与情绪宣泄期，等待09:40后看均线与MACD结构稳定。"}
    if "09:40" <= hhmm <= "11:15" or "13:15" <= hhmm <= "14:35":
        return {"zone": "golden", "label": "黄金做T窗口", "advice": "流动性充沛、波动连续，适合按5m MACD顶底背离与柱缩执行做T。"}
    if "14:35" < hhmm < "15:00":
        return {"zone": "eod_check", "label": "14:35后尾盘平T检查", "advice": "原则上不再新开做T仓位；若日内已做反T或正T，14:50前决定接回或锁定仓位。"}
    return {"zone": "closed", "label": "盘后 / 休市时段", "advice": "已收盘，可查看当日5m/15m MACD结构复盘与次日关键价位。"}


def build_macd_workbench(
    code: str,
    timeframe: str = "5m",
    use_cache: bool = True,
) -> Dict[str, Any]:
    """Build complete real-time MACD K-line + multi-timeframe resonance + T+1 discipline payload."""
    port = load_portfolio()
    acct = port["account"]
    item = get_portfolio_item(code)
    cap = evaluate_t_capability(item, acct["available_cash"])

    leaders_codes = ETF_LEADER_STOCKS.get(code, [])
    quote_codes = [code] + leaders_codes
    quotes = fetch_realtime_quotes(quote_codes)
    rt = quotes.get(code, {})

    # Fetch daily (6h cached; live today bar appended below) + 15m/5m/1m frames concurrently (~0.4s vs 4.7s!)
    from concurrent.futures import ThreadPoolExecutor

    intra_ttl = 0.2 if not use_cache else 1.5
    with ThreadPoolExecutor(max_workers=4) as pool:
        f_daily = pool.submit(
            fetch_daily_etf,
            code,
            (dt.date.today() - dt.timedelta(days=260)).isoformat(),
            None,
            True,
            6.0,
        )
        f_m15 = pool.submit(fetch_intraday_bars, code, "15", True, max(intra_ttl, 1.5))
        f_m5 = pool.submit(fetch_intraday_bars, code, "5", True, intra_ttl)
        f_m1 = pool.submit(fetch_intraday_bars, code, "1", True, intra_ttl)
        daily_df = f_daily.result()
        m15_df = f_m15.result()
        m5_df = f_m5.result()
        m1_df = f_m1.result()

    # Append live today bar to daily_df if missing so daily key levels & MACD include today!
    today_iso = str(rt.get("update_time", ""))[:10]
    if (
        not daily_df.empty
        and len(today_iso) == 10
        and today_iso > str(daily_df["date"].iloc[-1])
        and float(rt.get("price", 0) or 0) > 0
    ):
        live_row = pd.DataFrame(
            [
                {
                    "date": today_iso,
                    "open": float(rt.get("open") or rt["price"]),
                    "high": float(rt.get("high") or rt["price"]),
                    "low": float(rt.get("low") or rt["price"]),
                    "close": float(rt["price"]),
                    "volume": float(rt.get("volume") or 0),
                    "amount": float(rt.get("amount_rmb") or 0),
                }
            ]
        )
        daily_df = pd.concat([daily_df, live_row], ignore_index=True)

    # Multi-timeframe MACD states
    mtf = {
        "daily": describe_macd_state(daily_df),
        "15m": describe_macd_state(m15_df),
        "5m": describe_macd_state(m5_df),
        "1m": describe_macd_state(m1_df),
    }

    # Select display frame
    tf_map = {"1m": (m1_df, True, 240), "5m": (m5_df, True, 144), "15m": (m15_df, True, 96), "daily": (daily_df, False, 120)}
    sel_df, is_intraday, tail_n = tf_map.get(timeframe, (m5_df, True, 144))

    candles: List[List[Any]] = []
    times: List[str] = []
    vwap_line: List[Optional[float]] = []
    ma5_line: List[Optional[float]] = []
    ma10_line: List[Optional[float]] = []
    ma20_line: List[Optional[float]] = []
    boll_up_line: List[Optional[float]] = []
    boll_dn_line: List[Optional[float]] = []
    dif_line: List[Optional[float]] = []
    dea_line: List[Optional[float]] = []
    macd_line: List[Optional[float]] = []
    vol_bars: List[Dict[str, Any]] = []
    markers: List[Dict[str, Any]] = []

    if sel_df is not None and not sel_df.empty:
        ind_df = compute_macd_frame(sel_df, is_intraday=is_intraday)
        raw_events = _detect_raw_macd_candidates(ind_df, is_intraday=is_intraday)
        win_start = max(0, len(ind_df) - tail_n)
        markers = _bind_markers_to_position(raw_events, cap, is_intraday=is_intraday, window_start_idx=win_start)
        view = ind_df.iloc[win_start:].reset_index(drop=True)

        def _r(val: Any, digits: int = 4) -> Optional[float]:
            if val is None or (isinstance(val, float) and (np.isnan(val) or np.isinf(val))):
                return None
            return round(float(val), digits)

        time_col = "datetime" if is_intraday else "date"
        for _, row in view.iterrows():
            ts = str(row[time_col])
            times.append(ts)
            o, c, l, h = float(row["open"]), float(row["close"]), float(row["low"]), float(row["high"])
            candles.append([round(o, 4), round(c, 4), round(l, 4), round(h, 4)])
            vwap_line.append(_r(row["vwap"], 4))
            ma5_line.append(_r(row["ma5"], 4))
            ma10_line.append(_r(row["ma10"], 4))
            ma20_line.append(_r(row["ma20"], 4))
            boll_up_line.append(_r(row["boll_up"], 4))
            boll_dn_line.append(_r(row["boll_dn"], 4))
            dif_line.append(_r(row["dif"], 5))
            dea_line.append(_r(row["dea"], 5))
            macd_line.append(_r(row["macd"], 5))
            vol_bars.append({"value": round(float(row["amount"]) / 1e4, 1), "up": c >= o})

    # Key objective support / resistance reference levels
    key_levels: Dict[str, Optional[float]] = {}
    if not daily_df.empty:
        d_ind = compute_macd_frame(daily_df, is_intraday=False)
        prev_row = d_ind.iloc[-2] if len(d_ind) >= 2 else d_ind.iloc[-1]
        cur_row = d_ind.iloc[-1]
        recent_20 = d_ind.tail(20)
        key_levels = {
            "prev_close": round(float(prev_row["close"]), 4),
            "prev_high": round(float(prev_row["high"]), 4),
            "prev_low": round(float(prev_row["low"]), 4),
            "ma5": round(float(cur_row["ma5"]), 4) if not pd.isna(cur_row["ma5"]) else None,
            "ma10": round(float(cur_row["ma10"]), 4) if not pd.isna(cur_row["ma10"]) else None,
            "ma20": round(float(cur_row["ma20"]), 4) if not pd.isna(cur_row["ma20"]) else None,
            "high_20d": round(float(recent_20["high"].max()), 4),
            "low_20d": round(float(recent_20["low"].min()), 4),
            "today_vwap": rt.get("vwap"),
        }

    # Opening-30m trend protection on today's 5m bars
    m5_today = pd.DataFrame()
    if m5_df is not None and not m5_df.empty:
        m5_ind = compute_macd_frame(m5_df, is_intraday=True)
        latest_m5_day = str(m5_ind["day"].iloc[-1])
        m5_today = m5_ind[m5_ind["day"] == latest_m5_day].reset_index(drop=True)
    trend_guard = _check_trend_day_protection(m5_today, mtf["15m"])
    time_guard = _check_time_window(str(rt.get("update_time", "")))

    # IOPV guard
    prem = rt.get("premium_pct")
    iopv_warning = None
    if prem is not None:
        if prem >= 0.35:
            iopv_warning = f"当前溢价 {prem:+.2f}%（偏高，严禁追买，反T高抛占优）"
        elif prem <= -0.35:
            iopv_warning = f"当前折价 {prem:+.2f}%（偏低，反T高抛谨慎，低吸接回占优）"

    # Leader stock quotes
    leaders: List[Dict[str, Any]] = []
    for lc in leaders_codes:
        lq = quotes.get(lc)
        if lq:
            leaders.append(
                {
                    "code": lc,
                    "name": lq["name"],
                    "price": lq["price"],
                    "pct_chg": lq["pct_chg"],
                    "amount_yi": round(float(lq.get("amount_rmb", 0)) / 1e8, 2),
                }
            )

    # Pull cached Huijin Risk-Appetite Climate (fast <1ms after warmup) to anchor daily trend & T pacing
    huijin_regime: Optional[Dict[str, Any]] = None
    try:
        from etf_t.analysis.national_team import get_cached_risk_appetite

        huijin_regime = get_cached_risk_appetite(ttl_sec=180.0)
    except Exception:
        huijin_regime = None

    daily_trend_context = _build_daily_trend_context(daily_df, mtf["daily"], key_levels, rt, huijin_regime)

    # Synthesize actionable intraday MACD prompt strictly respecting position capability
    latest_marker = markers[-1] if markers else None
    action_prompt = _build_live_prompt(
        cap, mtf, trend_guard, rt, key_levels, latest_marker, daily_trend_context=daily_trend_context
    )

    # Position PnL summary if held
    pos_summary = None
    price_now = float(rt.get("price", 0) or 0)
    if item and item["held_shares"] > 0 and price_now > 0:
        mkt_val = item["held_shares"] * price_now
        cost_val = item["held_shares"] * item["avg_cost"] if item["avg_cost"] > 0 else mkt_val
        pnl_rmb = mkt_val - cost_val
        pnl_pct = ((price_now / item["avg_cost"] - 1.0) * 100.0) if item["avg_cost"] > 0 else 0.0
        pos_summary = {
            "held_shares": item["held_shares"],
            "sellable_shares": item["sellable_shares"],
            "avg_cost": item["avg_cost"],
            "market_value": round(mkt_val, 2),
            "pnl_rmb": round(pnl_rmb, 2),
            "pnl_pct": round(pnl_pct, 2),
            "suggested_t_shares": int((item["sellable_shares"] * 0.25) // 100 * 100),
        }

    from etf_t.analysis.capital_flow import build_live_capital_flow

    cap_flow = build_live_capital_flow(code, quotes=quotes, sina_ttl_sec=15.0)

    return {
        "code": code,
        "name": (item["name"] if item else None) or rt.get("name") or f"ETF {code}",
        "timeframe": timeframe,
        "quote": rt,
        "position": pos_summary,
        "capability": cap,
        "mtf_macd": mtf,
        "trend_guard": trend_guard,
        "time_guard": time_guard,
        "iopv_warning": iopv_warning,
        "action_prompt": action_prompt,
        "huijin_regime": huijin_regime,
        "daily_trend_context": daily_trend_context,
        "key_levels": key_levels,
        "leaders": leaders,
        "capital_flow": cap_flow,
        "chart": {
            "times": times,
            "candles": candles,
            "vwap": vwap_line,
            "ma5": ma5_line,
            "ma10": ma10_line,
            "ma20": ma20_line,
            "boll_up": boll_up_line,
            "boll_dn": boll_dn_line,
            "dif": dif_line,
            "dea": dea_line,
            "macd": macd_line,
            "volumes": vol_bars,
            "markers": markers,
        },
    }


def build_fast_live_tick(code: str) -> Dict[str, Any]:
    """Ultra-fast (~250ms) live tick snapshot for 2s / 5s polling: quote, orderbook, PnL & Dual-Engine flow."""
    from etf_t.analysis.capital_flow import build_live_capital_flow

    port = load_portfolio()
    item = get_portfolio_item(code)
    leaders_codes = ETF_LEADER_STOCKS.get(code, [])
    quotes = fetch_realtime_quotes([code] + leaders_codes)
    rt = quotes.get(code, {})
    cap_flow = build_live_capital_flow(code, quotes=quotes, sina_ttl_sec=15.0)

    pos_summary = None
    price_now = float(rt.get("price", 0) or 0)
    if item and item["held_shares"] > 0 and price_now > 0:
        mkt_val = item["held_shares"] * price_now
        cost_val = item["held_shares"] * item["avg_cost"] if item["avg_cost"] > 0 else mkt_val
        pnl_rmb = mkt_val - cost_val
        pnl_pct = ((price_now / item["avg_cost"] - 1.0) * 100.0) if item["avg_cost"] > 0 else 0.0
        pos_summary = {
            "held_shares": item["held_shares"],
            "sellable_shares": item["sellable_shares"],
            "avg_cost": item["avg_cost"],
            "market_value": round(mkt_val, 2),
            "pnl_rmb": round(pnl_rmb, 2),
            "pnl_pct": round(pnl_pct, 2),
            "suggested_t_shares": int((item["sellable_shares"] * 0.25) // 100 * 100),
        }

    prem = rt.get("premium_pct")
    iopv_warning = None
    if prem is not None:
        if prem >= 0.35:
            iopv_warning = f"当前溢价 {prem:+.2f}%（偏高，严禁追买，反T高抛占优）"
        elif prem <= -0.35:
            iopv_warning = f"当前折价 {prem:+.2f}%（偏低，反T高抛谨慎，低吸接回占优）"

    return {
        "code": code,
        "quote": rt,
        "position": pos_summary,
        "iopv_warning": iopv_warning,
        "time_guard": _check_time_window(str(rt.get("update_time", ""))),
        "capital_flow": cap_flow,
        "account_cash": port["account"]["available_cash"],
    }


def _build_daily_trend_context(
    daily_df: pd.DataFrame,
    mtf_daily: Dict[str, Any],
    key_levels: Dict[str, Optional[float]],
    rt: Dict[str, Any],
    huijin_regime: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Combine ETF's objective daily technical structure with Huijin's A-share risk-appetite climate."""
    price = float(rt.get("price") or 0.0)
    if price <= 0 and daily_df is not None and not daily_df.empty:
        price = float(daily_df["close"].iloc[-1])

    ma5 = key_levels.get("ma5")
    ma10 = key_levels.get("ma10")
    ma20 = key_levels.get("ma20")
    ma60 = None
    pct_20d = None
    if daily_df is not None and not daily_df.empty:
        closes = daily_df["close"].astype(float)
        if len(closes) >= 60:
            ma60 = round(float(closes.tail(60).mean()), 4)
        if len(closes) >= 21 and float(closes.iloc[-21]) > 0:
            pct_20d = round((price / float(closes.iloc[-21]) - 1.0) * 100.0, 2)

    flags = [
        "1" if (ma5 and price >= ma5) else "0",
        "1" if (ma10 and price >= ma10) else "0",
        "1" if (ma20 and price >= ma20) else "0",
        "1" if (ma60 and price >= ma60) else "0",
    ]
    ma_stack = "".join(flags)
    d_bias = mtf_daily.get("bias", "neutral")

    if ma_stack in ("1111", "1110") and d_bias in ("bull", "caution_high"):
        tech_state = "多头主升结构"
        tech_code = "bull"
    elif ma_stack.startswith("11") or (ma20 and price >= ma20 and d_bias in ("bull", "caution_low", "caution_high")):
        tech_state = "均线偏多/震荡蓄势"
        tech_code = "warm"
    elif ma_stack in ("0000", "0001") and d_bias in ("bear",):
        tech_state = "空头承压"
        tech_code = "bear"
    else:
        tech_state = "震荡整理/偏弱"
        tech_code = "neutral"

    if not huijin_regime:
        return {
            "ma_stack": ma_stack,
            "ma60": ma60,
            "pct_20d": pct_20d,
            "daily_tech_state": tech_state,
            "huijin_regime_code": "unknown",
            "huijin_label": "汇金数据加载中",
            "combined_tag": f"日线{tech_state}",
            "combined_tone": tech_code,
            "combined_summary": f"日线均线排列 {ma_stack}、MACD[{mtf_daily.get('status', '--')}]。",
        }

    rc = huijin_regime.get("regime_code", "neutral")
    h_label = huijin_regime.get("label", "--")

    if tech_code in ("bull", "warm") and rc in ("expanding", "high_stable"):
        c_tag = "顺风共振 · 成长风偏+日线偏多"
        c_tone = "bull"
        c_sum = (
            f"标的日线处于「{tech_state}」(均线{ma_stack})，叠加汇金「{h_label}」托底与风格背书，"
            "主升延续概率高；盘中反T单笔宜偏保守（15%~20%），严防强趋势卖飞。"
        )
    elif tech_code in ("bull", "warm") and rc == "stabilizing":
        c_tag = "托底蓄势 · 日线偏多+权重护盘"
        c_tone = "warm"
        c_sum = (
            f"标的日线处于「{tech_state}」(均线{ma_stack})，汇金正在大盘权重端回补托底，"
            "大盘系统风险受控但成长风格仍在切换，适合纪律性波段高抛低吸。"
        )
    elif tech_code in ("bull", "warm") and rc == "cooling":
        c_tag = "高位逆风 · 技术强但汇金控速"
        c_tone = "warn"
        c_sum = (
            f"标的日线虽处「{tech_state}」(均线{ma_stack})，但汇金处于「{h_label}」控速兑现期，"
            "高位分歧加大、冲高易回落；反T高抛可果断执行（25%~30%），严禁追高。"
        )
    elif tech_code in ("bull", "warm") and rc == "cautious_low":
        c_tag = "存量结构 · 缺国家队增量托底"
        c_tone = "warn"
        c_sum = (
            f"标的日线处「{tech_state}」(均线{ma_stack})，但汇金处低水位静默期，纯场内资金博弈，"
            "紧盯MA5/MA10防守位，冲高背离及时做反T降本。"
        )
    elif tech_code in ("neutral", "bear") and rc in ("expanding", "stabilizing"):
        c_tag = "左侧磨底 · 汇金回补封杀尾部风险"
        c_tone = "warm"
        c_sum = (
            f"标的日线尚处「{tech_state}」(均线{ma_stack})，但汇金已进入「{h_label}」阶段封堵大盘下行空间，"
            "切忌在急跌恐慌中割肉，耐心等待日线/15m站回均线与5m底背离。"
        )
    elif tech_code in ("neutral", "bear") and rc in ("cooling", "cautious_low"):
        c_tag = "双弱防守 · 日线与风偏共振偏谨慎"
        c_tone = "bear"
        c_sum = (
            f"标的日线「{tech_state}」(均线{ma_stack})且汇金处「{h_label}」，风险偏好收缩，"
            "高弹性赛道易放大回撤，严禁左侧盲目接飞刀，严守风控纪律。"
        )
    else:
        c_tag = f"中性对照 · 日线{tech_state}"
        c_tone = "neutral"
        c_sum = f"标的日线「{tech_state}」(均线{ma_stack})，汇金「{h_label}」，按经典MACD拐点与双引擎主力流节奏执行。"

    return {
        "ma_stack": ma_stack,
        "ma60": ma60,
        "pct_20d": pct_20d,
        "daily_tech_state": tech_state,
        "huijin_regime_code": rc,
        "huijin_label": h_label,
        "combined_tag": c_tag,
        "combined_tone": c_tone,
        "combined_summary": c_sum,
    }


def _build_live_prompt(
    cap: Dict[str, Any],
    mtf: Dict[str, Any],
    trend_guard: Dict[str, Any],
    rt: Dict[str, Any],
    key_levels: Dict[str, Optional[float]],
    latest_marker: Optional[Dict[str, Any]],
    daily_trend_context: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Generate one clear, non-contradictory MACD prompt respecting actual holding state."""
    m5 = mtf["5m"]
    m15 = mtf["15m"]
    mode = cap["mode"]
    price = float(rt.get("price", 0) or 0)
    vwap = float(rt.get("vwap", 0) or 0)
    vwap_dev = float(rt.get("vwap_dev_pct", 0) or 0)

    title = "观望等待结构"
    tone = "neutral"
    bullets: List[str] = []

    if mode == "watch_only":
        if m5["bias"] in ("bull", "caution_low") and m15["bias"] in ("bull", "caution_low"):
            title = "空仓观察：5m/15m偏多或绿柱抽脚，留意低吸机会"
            tone = "buy"
        else:
            title = "空仓观察：等待5m底背离或水上金叉"
            tone = "neutral"
        bullets.append("当前无底仓：严格只看买点与支撑位，不提示卖出。")
    elif mode == "reverse_t_only":
        if trend_guard.get("active") and trend_guard.get("direction") == "up":
            title = "全仓持股：触发单边上涨保护，耐心拿住勿过早卖飞"
            tone = "hold"
        elif m5["bias"] == "caution_high" and vwap_dev >= 0.4:
            title = "全仓反T留意：5m红柱缩短+偏离均线上方，关注高抛做反T"
            tone = "sell"
        elif m5["bias"] == "caution_low":
            title = "全仓观察：5m绿柱抽脚企稳（已高抛者可准备反T接回）"
            tone = "buy"
        else:
            title = "全仓待机：耐心等待5m冲高顶背离/红柱缩短再做反T"
            tone = "neutral"
        bullets.append("全仓无闲置现金：优先做反T（先高抛20%~30%底仓，回落再接回），切忌在急跌时恐慌割肉。")
    elif mode == "both_t":
        if m5["bias"] == "caution_high" and not (trend_guard.get("active") and trend_guard.get("direction") == "up"):
            title = "持仓+现金：5m动能走弱，留意高抛做反T或平正T"
            tone = "sell"
        elif m5["bias"] in ("caution_low", "bull") and vwap_dev <= -0.3:
            title = "持仓+现金：5m绿柱抽脚/企稳，留意均线下方低吸做正T"
            tone = "buy"
        else:
            title = "持仓+现金：震荡中继，等待极值+MACD拐点共振"
            tone = "neutral"
    else:
        title = "T+1锁定：今日不可卖出，仅跟踪结构"
        tone = "neutral"

    if daily_trend_context and daily_trend_context.get("combined_tag"):
        bullets.append(
            f"日趋势×汇金风偏：[{daily_trend_context['combined_tag']}] {daily_trend_context['combined_summary']}"
        )
    bullets.append(f"多周期MACD：日线[{mtf['daily']['status']}] | 15m[{m15['status']}] | 5m[{m5['status']}]。")
    if price > 0 and vwap > 0:
        bullets.append(f"现价 {price:.3f} vs 分时均线 {vwap:.3f}（偏离 {vwap_dev:+.2f}%）；MA5={key_levels.get('ma5') or '--'}，MA10={key_levels.get('ma10') or '--'}，MA20={key_levels.get('ma20') or '--'}。")
    if latest_marker:
        bullets.append(f"图上最近信号：[{latest_marker['time']}] {latest_marker['label']} @ {latest_marker['price']:.3f} — {latest_marker['reason']}")

    return {"title": title, "tone": tone, "bullets": bullets}
