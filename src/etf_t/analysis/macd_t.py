"""Mature Classic Multi-Timeframe MACD Intraday T Engine (v2.4.0 Dual-Resonance + Risk-Controlled Exit).

Built specifically for A-share T+1 ETF traders who rely on classic MACD structures:
- Multi-timeframe resonance: Daily (trend context) + 15m (intraday direction) + 5m (core T structure) + 1m (trigger).
- Backtest-validated v2.4.0 intraday T rules (zero lookahead, 15m + VWAP + 5m MACD resonance):
    1. Entry (09:40–14:15):
       - 反T高抛: 15m空头(DIF15<DEA15) + 价格<VWAP + 5m死叉/红柱转绿, 或 5m水下死叉(DIF<0) + 价格<VWAP
       - 正T低吸: 15m多头(DIF15>DEA15) + 价格≥VWAP + 5m金叉/绿柱翻红, 或 5m水上金叉(DIF>0) + 价格≥VWAP
    2. Exit (Closed-loop T):
       - 止盈闭环: 持仓≥2根5m K线且浮盈≥0.15%后，遇5m MACD动能反向拐点（金死叉/柱体缩短/BOLL反向轨）即时锁利
       - 防卖飞/破位止损: 动态波动率止损 max(0.35%, 2.5×ATR14%) 或 趋势反转(站回/跌破VWAP+反向金死叉+15m共振反转)
       - 尾盘纪律: 14:15后不再新开T仓，14:55前平T闭环
- Strict A-share T+1 position binding (ZERO orphan sell markers!):
    - watch_only (空仓): Buy/entry reference markers only — never emits sell markers.
    - reverse_t_only (全仓无闲置现金): Emits 反T高抛 (from sellable shares) -> paired 反T接回;
      if a bullish setup appears before any sell, marks it strictly as informational "多头观察(满仓缺现金)".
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
    """Attach classic MACD(12,26,9), causal 3x-scale 15m MACD proxy, BOLL(20,2), MA5/10/20, ATR14, and VWAP."""
    out = df.copy().reset_index(drop=True)
    close = out["close"].astype(float)
    high = out["high"].astype(float)
    low = out["low"].astype(float)

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    hist = 2.0 * (dif - dea)

    out["dif"] = dif
    out["dea"] = dea
    out["macd"] = hist

    # Causal 3x-scale higher-timeframe MACD proxy (on 5m bars = 15m MACD direction, zero lookahead)
    dif15 = close.ewm(span=36, adjust=False).mean() - close.ewm(span=78, adjust=False).mean()
    dea15 = dif15.ewm(span=27, adjust=False).mean()
    out["dif15"] = dif15
    out["dea15"] = dea15
    out["hist15"] = 2.0 * (dif15 - dea15)

    out["ma5"] = close.rolling(5).mean()
    out["ma10"] = close.rolling(10).mean()
    out["ma20"] = close.rolling(20).mean()
    std20 = close.rolling(20).std()
    out["boll_mid"] = out["ma20"]
    out["boll_up"] = out["ma20"] + 2.0 * std20
    out["boll_dn"] = out["ma20"] - 2.0 * std20

    # Causal ATR14 for volatility-adaptive protective stops across high/low-beta ETFs
    prev_c = close.shift(1).fillna(close)
    tr = pd.concat([(high - low), (high - prev_c).abs(), (low - prev_c).abs()], axis=1).max(axis=1)
    out["atr14"] = tr.rolling(14).mean()
    out["atr_pct"] = (out["atr14"] / close.replace(0, np.nan) * 100.0).fillna(0.25)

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


def evaluate_bull_trap_bar_score(
    day: str,
    tm: str,
    ret5d: float,
    m15_bear: bool,
    market_ctx: Optional[Dict[Tuple[str, str], Dict[str, Any]]] = None,
) -> Tuple[int, bool, List[str]]:
    """Score multi-factor bull-trap resonance (0~100) and Expanding-Volume Washout Shield.

    Backtest-verified across 32 ETFs × 46 full days (1,402 ETF-days, strictly zero lookahead):
    - Hard Veto (放量主升护盾): 4 core broad ETFs turnover vs 5d avg >= +15% OR vs prev day >= +15%
      -> blocks false bull-trap & counter-trend reverse-T sells (historically PF=0.29~0.32 losers!).
    - 4 Causal Factors (30 + 25 + 30 + 15 = 100 pts, trigger threshold >= 75 pts):
      1) Market Volume Pacing (30 pts): shrinking (vs 5d < 0% or vs prev <= -10%) -> +30; flat -> +15
      2) Broad Index Strength 510300 & 159915 (25 pts): both < VWAP -> +25; one < VWAP or both bearish -> +15
      3) Prior 5-Trading-Day Profit Supply (30 pts): ret5d > 0% -> +30; -1.0%~0% -> +10; oversold -> 0
      4) 15m MACD Bearish Trend (15 pts): dif15 < dea15 -> +15
    """
    if market_ctx is None:
        # Backward-compatible single-ETF fallback when caller passes no market context
        if ret5d > 0.0:
            return 75, False, [f"5日浮盈({ret5d:+.1f}%)"]
        return 0, False, []

    from etf_t.analysis.market_pack import lookup_market_context

    m = lookup_market_context(market_ctx, day, tm)
    if m is None:
        if ret5d > 0.0:
            return 75, False, [f"5日浮盈({ret5d:+.1f}%)"]
        return 0, False, []

    vp = m.get("vol_vs_prev_pct")
    v5 = m.get("vol_vs_5d_pct")
    b300_v = bool(m.get("b300_below_vwap"))
    b300_r = bool(m.get("b300_red"))
    bcyb_v = bool(m.get("bcyb_below_vwap"))
    bcyb_r = bool(m.get("bcyb_red"))

    expanding_veto = bool(
        m.get("expanding_shield")
        or (v5 is not None and float(v5) >= 15.0)
        or (vp is not None and float(vp) >= 15.0)
    )
    if expanding_veto:
        v5_s = f"{float(v5):+.0f}%" if v5 is not None else "--"
        vp_s = f"{float(vp):+.0f}%" if vp is not None else "--"
        return 0, True, [f"🛡放量护盾(宽基较5日{v5_s}/较昨{vp_s})"]

    score = 0
    factors: List[str] = []

    # 1. Market Volume Pacing (30 pts)
    if (v5 is not None and float(v5) < 0.0) or (vp is not None and float(vp) <= -10.0):
        score += 30
        v5_s = f"{float(v5):+.0f}%" if v5 is not None else "--"
        vp_s = f"{float(vp):+.0f}%" if vp is not None else "--"
        factors.append(f"市场缩量(较5日{v5_s}/较昨{vp_s}) +30")
    else:
        score += 15
        v5_s = f"{float(v5):+.0f}%" if v5 is not None else "--"
        factors.append(f"存量平量(较5日{v5_s}) +15")

    # 2. Broad Index Intraday Strength: 510300 & 159915 (25 pts)
    if b300_v and bcyb_v:
        score += 25
        factors.append("双宽基(300+创)破VWAP +25")
    elif b300_v or bcyb_v or (b300_r and bcyb_r):
        score += 15
        lbl = "单宽基破VWAP" if (b300_v or bcyb_v) else "双宽基同步收阴"
        factors.append(f"{lbl} +15")

    # 3. 5-Trading-Day Profit Supply (30 pts)
    if ret5d > 0.0:
        score += 30
        factors.append(f"5日获利盘({ret5d:+.1f}%) +30")
    elif ret5d >= -1.0:
        score += 10
        factors.append(f"5日平盘({ret5d:+.1f}%) +10")

    # 4. 15m MACD Bearish Pressure (15 pts)
    if m15_bear:
        score += 15
        factors.append("15m空头压制 +15")

    return score, False, factors


def generate_intraday_t_markers(
    ind_df: pd.DataFrame,
    cap: Dict[str, Any],
    window_start_idx: int = 0,
    max_entry_hhmm: str = "14:15",
    max_trades_per_day: int = 2,
    min_hold_bars: int = 2,
    min_tp_pct: float = 0.15,
    stop_atr_mult: float = 2.5,
    prior_5d_ret_pct: Optional[float] = None,
    enable_bull_trap: bool = True,
    bull_trap_only: bool = False,
    market_ctx: Optional[Dict[Tuple[str, str], Dict[str, Any]]] = None,
    enable_expanding_shield: bool = True,
    bull_trap_min_score: int = 75,
) -> List[Dict[str, Any]]:
    """Generate v2.7.0 multi-factor market-volume intraday T & Bull-Trap High-Sell markers strictly bound to A-share T+1.

    Zero-lookahead design (identical in live K-line charts, audio alerts, desktop HUD, and backtest CLI):
    - Expanding-Volume Washout Shield (放量主升护盾):
        When 4 core broad-market ETFs (`510300/159915/588000/512100`) cumulative turnover is expanding
        `>= +15%` vs 5-day avg or vs previous day, automatically shields BOTH bull-trap and counter-trend
        reverse-T sells to avoid getting whipsawed out of real institutional washouts!
    - Entry (09:40 ~ max_entry_hhmm, max 2 round-trips/day):
        * 反T高抛 (requires sellable base shares: reverse_t_only / both_t):
          0) 多因子诱多假突破回杀 (v2.7.0 backtest-verified: ALL 32 ETFs WR=77.7%/PF=3.49,
             blind OOS WR=78.7%/PF=5.08, 159558 8/9=88.9%/PF=8.02):
             近1~3根冲破BOLL上轨且站上VWAP -> 收阴砸破VWAP + 5m红柱骤缩≥25%/翻绿 + 多因子共振评分 ≥ 75分
          1) 双周期空头死叉: 未触发放量护盾 + 15m空头 + 价格 < VWAP + 5m死叉或红柱转绿
          2) 水下死叉: 未触发放量护盾 + 5m零轴下方死叉 + 价格 < VWAP
        * 正T低吸 (both_t; or watch_only/t1_locked reference):
          1) 双周期多头金叉: 15m MACD多头 + 价格 ≥ VWAP + 5m金叉或绿柱翻红
          2) 水上金叉: 5m零轴上方金叉 + 价格 ≥ VWAP
    - Closed-loop Exit (strictly causal using entry fill = open[entry_idx + 1]):
        * 防卖飞 / 破位止损: 浮亏达到 max(0.35%, 2.5 × ATR14%) 立即提示平T止损
        * 止盈锁利: 持仓 ≥ 2根K线且浮盈 ≥ 0.15% 后，遇5m MACD反向拐点提示闭环
        * 趋势反转平仓: 持仓 ≥ 2根K线后，价格重回VWAP另一侧 + 5m反向交叉 + 15m同向共振反转
    """
    if ind_df is None or len(ind_df) < 28:
        return []
    df = ind_df if ("dif15" in ind_df.columns and "atr_pct" in ind_df.columns) else compute_macd_frame(ind_df, is_intraday=True)

    mode = cap["mode"]
    n = len(df)
    c = df["close"].to_numpy(dtype=float)
    o = df["open"].to_numpy(dtype=float)
    h = df["high"].to_numpy(dtype=float)
    l = df["low"].to_numpy(dtype=float)
    vwap = df["vwap"].to_numpy(dtype=float)
    dif = df["dif"].to_numpy(dtype=float)
    dea = df["dea"].to_numpy(dtype=float)
    hist = df["macd"].to_numpy(dtype=float)
    dif15 = df["dif15"].to_numpy(dtype=float)
    dea15 = df["dea15"].to_numpy(dtype=float)
    ma10 = df["ma10"].to_numpy(dtype=float)
    boll_up = df["boll_up"].to_numpy(dtype=float)
    boll_dn = df["boll_dn"].to_numpy(dtype=float)
    atr_pct = df["atr_pct"].to_numpy(dtype=float)
    times = df["datetime"].astype(str).tolist()
    days = [t[:10] for t in times]
    hhmms = [t[11:16] for t in times]

    # Group bar indices chronologically by trading day
    day_order: List[str] = []
    day_indices: Dict[str, List[int]] = {}
    for idx, d in enumerate(days):
        if d not in day_indices:
            day_order.append(d)
            day_indices[d] = []
        day_indices[d].append(idx)

    # Strictly causal true 5-trading-day return prior to each day: close[T-1] / close[T-6] - 1
    day_ret5d_map: Dict[str, float] = {}
    for d_pos, d in enumerate(day_order):
        if d_pos >= 6:
            p_prev = float(c[day_indices[day_order[d_pos - 1]][-1]])
            p_5ago = float(c[day_indices[day_order[d_pos - 6]][-1]])
            day_ret5d_map[d] = ((p_prev / p_5ago - 1.0) * 100.0) if p_5ago > 0 else 0.0
        elif d_pos == len(day_order) - 1 and prior_5d_ret_pct is not None:
            # Short intraday window fallback (e.g. 1m chart covering only 1-2 days): use causal daily 5d return
            day_ret5d_map[d] = float(prior_5d_ret_pct)
        else:
            day_ret5d_map[d] = 0.0

    markers: List[Dict[str, Any]] = []

    for d in day_order:
        idxs = day_indices[d]
        if len(idxs) < 2:
            continue
        day_start = idxs[0]
        ret5d = day_ret5d_map.get(d, 0.0)

        # open_leg = (side, entry_sig_idx, entry_fill_idx, entry_ref_px, entry_atr_pct, entry_tag)
        open_leg: Optional[Tuple[str, int, int, float, float, str]] = None
        trades_today = 0
        last_close_idx = -99
        last_watch_buy_idx = -99

        for i in idxs:
            if i < 25 or i == idxs[0]:
                continue
            tm = hhmms[i]
            if np.isnan(boll_up[i]) or np.isnan(ma10[i]):
                continue

            dead_cross = (dif[i - 1] >= dea[i - 1]) and (dif[i] < dea[i])
            gold_cross = (dif[i - 1] <= dea[i - 1]) and (dif[i] > dea[i])
            red_shrink2 = hist[i - 2] > hist[i - 1] > hist[i] > 0
            green_shrink2 = hist[i - 2] < hist[i - 1] < hist[i] < 0
            turn_green = (hist[i - 1] >= 0) and (hist[i] < 0)
            turn_red = (hist[i - 1] <= 0) and (hist[i] > 0)
            m15_bear = dif15[i] < dea15[i]
            m15_bull = dif15[i] > dea15[i]

            # --- 1. Check EXIT if we have an open T leg (strictly causal, hhmm <= 14:50) ---
            if open_leg is not None and tm <= "14:50":
                eside, esig_idx, efill_idx, epx, eatr, etag = open_leg
                if i >= efill_idx:
                    bars_held = i - efill_idx + 1
                    unrl_pct = ((epx / c[i] - 1.0) if eside == "sell" else (c[i] / epx - 1.0)) * 100.0
                    eff_stop = max(0.35, stop_atr_mult * eatr)
                    exit_label: Optional[str] = None
                    exit_reason: Optional[str] = None
                    exit_kind: Optional[str] = None

                    if unrl_pct <= -eff_stop:
                        if eside == "sell":
                            exit_label = "反T接回·防卖飞止损"
                            exit_reason = (
                                f"现价({c[i]:.3f})较反T开仓({epx:.3f})反向拉升{abs(unrl_pct):.2f}%≥动态止损线{eff_stop:.2f}%(2.5×ATR)，果断接回防卖飞"
                            )
                        else:
                            exit_label = "正T高抛·破位止损"
                            exit_reason = (
                                f"现价({c[i]:.3f})较正T低吸({epx:.3f})回撤{abs(unrl_pct):.2f}%≥动态止损线{eff_stop:.2f}%(2.5×ATR)，止损平T控回撤"
                            )
                        exit_kind = "stop"
                    elif bars_held >= min_hold_bars:
                        if eside == "sell":
                            if unrl_pct >= min_tp_pct and (
                                gold_cross
                                or (hist[i] < 0 and hist[i] > hist[i - 1] and c[i] > o[i])
                                or green_shrink2
                                or (l[i] <= boll_dn[i] * 1.001 and hist[i] > hist[i - 1])
                            ):
                                exit_label = "反T接回·止盈抽脚"
                                exit_reason = (
                                    f"反T浮盈+{unrl_pct:.2f}%，5m MACD绿柱抽脚/金叉拐头，接回底仓锁定日内降本收益"
                                )
                                exit_kind = "signal"
                            elif gold_cross and c[i] > vwap[i] and m15_bull:
                                exit_label = "反T接回·翻多平仓"
                                exit_reason = (
                                    f"价格重回VWAP({vwap[i]:.3f})上方且5m金叉+15m翻多共振，接回底仓避免趋势反转卖飞"
                                )
                                exit_kind = "stop"
                        else:
                            if unrl_pct >= min_tp_pct and (
                                dead_cross
                                or (hist[i] > 0 and hist[i] < hist[i - 1] and c[i] < o[i])
                                or red_shrink2
                                or (h[i] >= boll_up[i] * 0.999 and hist[i] < hist[i - 1])
                            ):
                                exit_label = "正T高抛·止盈缩脚"
                                exit_reason = (
                                    f"正T浮盈+{unrl_pct:.2f}%，5m MACD红柱缩脚/死叉拐头，高抛兑现日内T利润"
                                )
                                exit_kind = "signal"
                            elif dead_cross and c[i] < vwap[i] and m15_bear:
                                exit_label = "正T高抛·翻空平仓"
                                exit_reason = (
                                    f"价格跌破VWAP({vwap[i]:.3f})且5m死叉+15m转空共振，平掉正T仓位防范深跌"
                                )
                                exit_kind = "stop"

                    if exit_label is not None:
                        markers.append(
                            {
                                "idx": i,
                                "time": times[i],
                                "price": round(float(c[i]), 4),
                                "type": "buy" if eside == "sell" else "sell",
                                "label": exit_label,
                                "reason": exit_reason,
                                "leg_action": "exit",
                                "exit_kind": exit_kind,
                                "is_bull_trap": False,
                                "bull_trap_score": None,
                                "bull_trap_factors": [],
                            }
                        )
                        open_leg = None
                        last_close_idx = i + 1
                        continue

            # --- 2. Check ENTRY if flat (09:40 ~ max_entry_hhmm) ---
            if open_leg is not None:
                continue
            if tm < "09:40" or tm > max_entry_hhmm:
                continue

            # Detect multi-factor Bull-Trap High-Sell & Dual-Resonance sell/buy candidates
            sell_tag: Optional[str] = None
            sell_reason: Optional[str] = None
            is_bull_trap = False
            bt_score: Optional[int] = None
            bt_factors: List[str] = []

            lb = max(day_start, i - 3)
            base_bt = (
                enable_bull_trap
                and bool(np.any(h[lb : i + 1] > boll_up[lb : i + 1]))
                and bool(np.any(c[lb:i] > vwap[lb:i]))
                and c[i] < vwap[i]
                and c[i] < o[i]
                and (hist[i] < 0 or (hist[i - 1] > 0 and hist[i] <= hist[i - 1] * 0.75))
            )

            sc_val = 0
            expanding_veto = False
            sc_factors: List[str] = []
            if base_bt or (enable_expanding_shield and market_ctx is not None):
                sc_val, expanding_veto, sc_factors = evaluate_bull_trap_bar_score(
                    d, tm, ret5d, m15_bear, market_ctx=market_ctx
                )

            shield_active = enable_expanding_shield and expanding_veto

            if base_bt and (not shield_active) and sc_val >= bull_trap_min_score:
                peak_px = float(np.max(h[lb : i + 1]))
                sell_tag = f"诱多高抛({sc_val}分)"
                is_bull_trap = True
                bt_score = sc_val
                bt_factors = sc_factors
                fac_txt = " + ".join(sc_factors) if sc_factors else f"5日浮盈({ret5d:+.1f}%)"
                sell_reason = (
                    f"【多因子诱多高抛 · {sc_val}分】{fac_txt}；"
                    f"短线冲破BOLL上轨摸高({peak_px:.3f})后迅速收阴砸回VWAP({vwap[i]:.3f})下方，且5m MACD红柱骤缩≥25%/翻绿！"
                )
            elif not bull_trap_only and (not shield_active):
                if m15_bear and c[i] < vwap[i] and (dead_cross or turn_green):
                    sell_tag = "双周期空头死叉"
                    sell_reason = f"15m MACD空头 + 现价({c[i]:.3f})受压VWAP({vwap[i]:.3f})下方 + 5m MACD死叉/红柱转绿共振"
                elif dead_cross and dif[i] < 0 and c[i] < vwap[i]:
                    sell_tag = "水下死叉"
                    sell_reason = f"5m MACD零轴下方死叉且现价({c[i]:.3f})位于VWAP({vwap[i]:.3f})下方，弱势延续"

            buy_tag: Optional[str] = None
            buy_reason: Optional[str] = None
            if not bull_trap_only:
                if m15_bull and c[i] >= vwap[i] and (gold_cross or turn_red):
                    buy_tag = "双周期多头金叉"
                    buy_reason = f"15m MACD多头 + 现价({c[i]:.3f})站稳VWAP({vwap[i]:.3f})上方 + 5m MACD金叉/绿柱翻红共振"
                elif gold_cross and dif[i] > 0 and c[i] >= vwap[i]:
                    buy_tag = "水上金叉"
                    buy_reason = f"5m MACD零轴上方金叉且站稳VWAP({vwap[i]:.3f})上方，强势多头接力"

            # Bind strictly to A-share T+1 capability
            if mode == "watch_only":
                if buy_tag and (i - last_watch_buy_idx >= 6):
                    markers.append(
                        {
                            "idx": i,
                            "time": times[i],
                            "price": round(float(c[i]), 4),
                            "type": "buy",
                            "label": f"低吸参考·{buy_tag}",
                            "reason": buy_reason + "（空仓观察，仅作分批低吸参考）",
                            "leg_action": "info",
                            "exit_kind": None,
                            "is_bull_trap": False,
                            "bull_trap_score": None,
                            "bull_trap_factors": [],
                        }
                    )
                    last_watch_buy_idx = i
                elif is_bull_trap and (i - last_watch_buy_idx >= 6):
                    markers.append(
                        {
                            "idx": i,
                            "time": times[i],
                            "price": round(float(c[i]), 4),
                            "type": "info",
                            "label": f"⚠诱多勿追({bt_score}分)",
                            "reason": sell_reason + "（空仓观察：切勿怕踏空追高，等待回踩企稳）",
                            "leg_action": "info",
                            "exit_kind": None,
                            "is_bull_trap": True,
                            "bull_trap_score": bt_score,
                            "bull_trap_factors": bt_factors,
                        }
                    )
                    last_watch_buy_idx = i
                continue

            if mode == "t1_locked":
                if buy_tag and (i - last_watch_buy_idx >= 6):
                    markers.append(
                        {
                            "idx": i,
                            "time": times[i],
                            "price": round(float(c[i]), 4),
                            "type": "info",
                            "label": f"买点观察·{buy_tag}",
                            "reason": buy_reason + "（今日T+1锁定不可卖）",
                            "leg_action": "info",
                            "exit_kind": None,
                            "is_bull_trap": False,
                            "bull_trap_score": None,
                            "bull_trap_factors": [],
                        }
                    )
                    last_watch_buy_idx = i
                continue

            if trades_today >= max_trades_per_day or (i - last_close_idx < 3):
                continue

            if mode == "reverse_t_only":
                if sell_tag:
                    fill_idx = i + 1
                    ref_px = float(o[fill_idx]) if fill_idx < n else float(c[i])
                    open_leg = ("sell", i, fill_idx, ref_px, float(atr_pct[i]), sell_tag)
                    trades_today += 1
                    lbl = f"⚠诱多高抛({bt_score}分)" if is_bull_trap else f"反T高抛·{sell_tag}"
                    markers.append(
                        {
                            "idx": i,
                            "time": times[i],
                            "price": round(float(c[i]), 4),
                            "type": "sell",
                            "label": lbl,
                            "reason": sell_reason + "（全仓底仓可卖，建议拆两笔先抛20%~25%机动仓、留75%+底仓防踏空；2.5×ATR防卖飞守护）",
                            "leg_action": "entry",
                            "exit_kind": None,
                            "is_bull_trap": is_bull_trap,
                            "bull_trap_score": bt_score,
                            "bull_trap_factors": bt_factors,
                        }
                    )
                elif buy_tag and (i - last_watch_buy_idx >= 6):
                    markers.append(
                        {
                            "idx": i,
                            "time": times[i],
                            "price": round(float(c[i]), 4),
                            "type": "info",
                            "label": f"多头观察·{buy_tag}",
                            "reason": buy_reason + "（当前全仓无闲置现金，仅作持仓安心观察）",
                            "leg_action": "info",
                            "exit_kind": None,
                            "is_bull_trap": False,
                            "bull_trap_score": None,
                            "bull_trap_factors": [],
                        }
                    )
                    last_watch_buy_idx = i
            else:
                # both_t: supports both 反T高抛 and 正T低吸 cleanly paired
                if sell_tag:
                    fill_idx = i + 1
                    ref_px = float(o[fill_idx]) if fill_idx < n else float(c[i])
                    open_leg = ("sell", i, fill_idx, ref_px, float(atr_pct[i]), sell_tag)
                    trades_today += 1
                    lbl = f"⚠诱多高抛({bt_score}分)" if is_bull_trap else f"反T高抛·{sell_tag}"
                    markers.append(
                        {
                            "idx": i,
                            "time": times[i],
                            "price": round(float(c[i]), 4),
                            "type": "sell",
                            "label": lbl,
                            "reason": sell_reason + "（顺势反T高抛，2.5×ATR防卖飞保护）",
                            "leg_action": "entry",
                            "exit_kind": None,
                            "is_bull_trap": is_bull_trap,
                            "bull_trap_score": bt_score,
                            "bull_trap_factors": bt_factors,
                        }
                    )
                elif buy_tag:
                    fill_idx = i + 1
                    ref_px = float(o[fill_idx]) if fill_idx < n else float(c[i])
                    open_leg = ("buy", i, fill_idx, ref_px, float(atr_pct[i]), buy_tag)
                    trades_today += 1
                    markers.append(
                        {
                            "idx": i,
                            "time": times[i],
                            "price": round(float(c[i]), 4),
                            "type": "buy",
                            "label": f"正T低吸·{buy_tag}",
                            "reason": buy_reason + "（顺势正T低吸，2.5×ATR破位止损保护）",
                            "leg_action": "entry",
                            "exit_kind": None,
                            "is_bull_trap": False,
                            "bull_trap_score": None,
                            "bull_trap_factors": [],
                        }
                    )

    return [m for m in markers if m["idx"] >= window_start_idx]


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
            "detail": f"开盘30m涨 {ret_30m:+.2f}%、全天{above_vwap_ratio*100:.0f}%时间站稳VWAP且15m MACD红柱放大：严禁逆势反T卖飞底仓，等待跌破VWAP且15m+5m空头共振再考虑高抛。",
        }
    if is_trend_down:
        return {
            "active": True,
            "direction": "down",
            "label": "单边下跌保护（防接飞刀）",
            "detail": f"开盘30m跌 {ret_30m:+.2f}%、价格持续压制在VWAP下方且15m MACD绿柱放大：严禁左侧抄底正T接飞刀，反T高抛占优，等待站回VWAP且15m+5m多头共振。",
        }
    return {
        "active": False,
        "direction": "range",
        "label": "双周期顺势做T环境",
        "detail": f"开盘30m涨跌 {ret_30m:+.2f}%，站上VWAP占比 {above_vwap_ratio*100:.0f}%，按「15m方向+VWAP分水岭+5m MACD金死叉」共振执行高抛低吸。",
    }


def _check_time_window(update_time: str) -> Dict[str, str]:
    try:
        hhmm = str(update_time).split(" ")[-1][:5]
    except Exception:
        hhmm = ""
    if not hhmm or len(hhmm) != 5 or ":" not in hhmm:
        return {"zone": "closed", "label": "盘后复盘时段", "advice": "当前非交易时段，请结合日线与5m结构制定明日三情景计划。"}
    if "09:30" <= hhmm < "09:40":
        return {"zone": "open_noise", "label": "开盘前10分钟（观察不急动）", "advice": "集合竞价余波与情绪宣泄期，等待09:40后看均线与15m/5m MACD共振结构稳定。"}
    if "09:40" <= hhmm <= "14:15":
        return {"zone": "golden", "label": "黄金做T开仓窗口", "advice": "流动性充沛、留有充足平T时间，按「15m方向+VWAP+5m MACD金死叉」执行顺势做T。"}
    if "14:15" < hhmm < "15:00":
        return {"zone": "eod_check", "label": "14:15后只平不开 · 尾盘闭环", "advice": "14:15后不再新开做T仓位；若日内已有未闭环的反T或正T，按止盈/止损信号或在14:55前平T闭环。"}
    return {"zone": "closed", "label": "盘后 / 休市时段", "advice": "已收盘，可查看当日5m/15m MACD结构复盘与次日关键价位。"}


def build_live_bull_trap_radar(
    code: str,
    rt: Dict[str, Any],
    mtf: Dict[str, Any],
    prior_5d_ret_pct: Optional[float],
    market_ctx: Optional[Dict[Tuple[str, str], Dict[str, Any]]],
    vol_pacing: Optional[Dict[str, Any]],
    cap_flow: Optional[Dict[str, Any]],
    huijin_regime: Optional[Dict[str, Any]],
    latest_bar_day: str = "",
    latest_bar_tm: str = "",
) -> Dict[str, Any]:
    """Build transparent real-time 6-factor Bull-Trap Risk Radar combining backtest-verified core + live tape.

    - Core 4 Backtest Factors (0~100 pts, exact parity with `evaluate_bull_trap_bar_score` & K-line markers):
        1) 4-Broad-ETF Intraday Market Volume (30 pts, or Hard Shield if >= +15%)
        2) Broad-Index Intraday VWAP / Polarity `510300` & `159915` (25 pts)
        3) Prior 5-Trading-Day Profit Supply (30 pts)
        4) 15m MACD Bearish Pressure (15 pts)
    - Live Tape Overlay (cross-check displayed transparently alongside core score):
        5) Whole-Market SH+SZ Real-Time Projected Turnover + Engine-B Top-10 L2 Main Capital Flow
        6) Live IOPV Premium/Discount + Central Huijin Risk-Appetite Climate
    """
    from etf_t.analysis.market_pack import lookup_market_context

    m15 = mtf.get("15m") or {}
    m15_bear = float(m15.get("dif") or 0.0) < float(m15.get("dea") or 0.0)
    ret5d = float(prior_5d_ret_pct) if prior_5d_ret_pct is not None else 0.0

    # Resolve latest available market context key causally
    m_entry = lookup_market_context(market_ctx, latest_bar_day, latest_bar_tm) if (latest_bar_day and latest_bar_tm) else None
    if m_entry is None and market_ctx:
        last_key = max(market_ctx.keys())
        m_entry = market_ctx[last_key]
        latest_bar_day, latest_bar_tm = last_key

    core_score, core_shield, core_tags = evaluate_bull_trap_bar_score(
        latest_bar_day or "1970-01-01",
        latest_bar_tm or "09:40",
        ret5d,
        m15_bear,
        market_ctx=market_ctx if m_entry is not None else None,
    )

    vp_ctx = m_entry.get("vol_vs_prev_pct") if m_entry else None
    v5_ctx = m_entry.get("vol_vs_5d_pct") if m_entry else None
    b300_v = bool(m_entry.get("b300_below_vwap")) if m_entry else False
    b300_r = bool(m_entry.get("b300_red")) if m_entry else False
    bcyb_v = bool(m_entry.get("bcyb_below_vwap")) if m_entry else False
    bcyb_r = bool(m_entry.get("bcyb_red")) if m_entry else False

    # Build individual transparent factor cards
    factors: List[Dict[str, Any]] = []

    # Factor 1: Market Volume (Core 4 Broad ETFs + SH/SZ projected)
    shsz_wany = (vol_pacing or {}).get("projected_total_wany")
    shsz_vp = (vol_pacing or {}).get("vs_prev_pct")
    shsz_reg = (vol_pacing or {}).get("regime_key", "neutral")
    shsz_txt = (
        f"两市预估{float(shsz_wany):.2f}万亿({float(shsz_vp):+.0f}%)"
        if (shsz_wany and shsz_vp is not None)
        else (f"两市预估{float(shsz_wany):.2f}万亿" if shsz_wany else "两市量能待开盘")
    )
    if core_shield:
        f1_val = f"宽基放量(较5日{v5_ctx:+.0f}% / 较昨{vp_ctx:+.0f}%) · {shsz_txt}"
        factors.append({"name": "① 市场量能", "value": f1_val, "pts": "🛡硬护盾", "tone": "shield"})
    elif (v5_ctx is not None and v5_ctx < 0.0) or (vp_ctx is not None and vp_ctx <= -10.0):
        v5_s = f"{v5_ctx:+.0f}%" if v5_ctx is not None else "--"
        vp_s = f"{vp_ctx:+.0f}%" if vp_ctx is not None else "--"
        factors.append({"name": "① 市场量能", "value": f"缩量(宽基较5日{v5_s}/较昨{vp_s}) · {shsz_txt}", "pts": "+30", "tone": "danger"})
    else:
        v5_s = f"{v5_ctx:+.0f}%" if v5_ctx is not None else "--"
        factors.append({"name": "① 市场量能", "value": f"存量平量(宽基较5日{v5_s}) · {shsz_txt}", "pts": "+15", "tone": "warn"})

    # Factor 2: Broad Indices (510300 & 159915)
    if b300_v and bcyb_v:
        factors.append({"name": "② 大盘宽基", "value": "沪深300+创业板均破VWAP", "pts": "+25", "tone": "danger"})
    elif b300_v or bcyb_v or (b300_r and bcyb_r):
        idx_v = "单宽基破VWAP" if (b300_v or bcyb_v) else "双宽基同步收阴回落"
        factors.append({"name": "② 大盘宽基", "value": idx_v, "pts": "+15", "tone": "warn"})
    else:
        factors.append({"name": "② 大盘宽基", "value": "300与创业板均稳居VWAP上方", "pts": "+0", "tone": "safe"})

    # Factor 3: 5-Trading-Day Profit Supply
    if ret5d > 0.0:
        factors.append({"name": "③ 5日获利盘", "value": f"近5日浮盈 {ret5d:+.2f}%（有兑现压力）", "pts": "+30", "tone": "danger"})
    elif ret5d >= -1.0:
        factors.append({"name": "③ 5日获利盘", "value": f"近5日平盘 {ret5d:+.2f}%", "pts": "+10", "tone": "neutral"})
    else:
        factors.append({"name": "③ 5日获利盘", "value": f"近5日回撤 {ret5d:+.2f}%（超跌不判诱多）", "pts": "+0", "tone": "safe"})

    # Factor 4: 15m MACD Trend
    if m15_bear:
        factors.append({"name": "④ 15m趋势", "value": f"空头压制 ({m15.get('status', '--')})", "pts": "+15", "tone": "danger"})
    else:
        factors.append({"name": "④ 15m趋势", "value": f"偏多支撑 ({m15.get('status', '--')})", "pts": "+0", "tone": "safe"})

    # Live Overlay Factor 5: Engine-B Top-10 L2 Main Capital Flow + SH/SZ regime
    live_adj = 0
    diag = (cap_flow or {}).get("diagnosis") or {}
    eb = (cap_flow or {}).get("engine_b") or {}
    net_wan = float(eb.get("main_net_wan") or 0.0)
    flow_tone = str(diag.get("tone") or "neutral")
    if flow_tone == "warn_high":
        live_adj += 12
        factors.append({"name": "⑤ 实盘主力流", "value": f"冲高诱多流出({net_wan:+.0f}万)", "pts": "+12验证", "tone": "danger"})
    elif flow_tone in ("bull_dip", "bull_rally"):
        live_adj -= 15
        lbl_f = "逆势吸筹护盘" if flow_tone == "bull_dip" else "主力共振真流入"
        factors.append({"name": "⑤ 实盘主力流", "value": f"{lbl_f}({net_wan:+.0f}万)", "pts": "-15缓冲", "tone": "safe"})
    elif net_wan < -3000.0:
        live_adj += 6
        factors.append({"name": "⑤ 实盘主力流", "value": f"重仓主力净流出({net_wan:+.0f}万)", "pts": "+6", "tone": "warn"})
    else:
        factors.append({"name": "⑤ 实盘主力流", "value": f"前排重仓净流 {net_wan:+.0f}万", "pts": "0", "tone": "neutral"})

    if shsz_reg == "expanding" and not core_shield:
        live_adj -= 12

    # Live Overlay Factor 6: IOPV Premium & Huijin Risk Appetite
    prem = rt.get("premium_pct")
    h_code = (huijin_regime or {}).get("regime_code", "neutral")
    h_lbl = (huijin_regime or {}).get("label", "--")
    f6_adj = 0
    f6_parts: List[str] = []
    if prem is not None:
        p_val = float(prem)
        f6_parts.append(f"IOPV{p_val:+.2f}%")
        if p_val >= 0.25:
            f6_adj += 8
        elif p_val <= -0.25:
            f6_adj -= 8
    if huijin_regime:
        f6_parts.append(f"汇金:{h_lbl}")
        if h_code in ("cooling", "cautious_low"):
            f6_adj += 6
        elif h_code == "expanding":
            f6_adj -= 8
    live_adj += f6_adj
    f6_tone = "danger" if f6_adj >= 8 else ("warn" if f6_adj > 0 else ("safe" if f6_adj <= -6 else "neutral"))
    factors.append(
        {
            "name": "⑥ 溢价×汇金",
            "value": " · ".join(f6_parts) if f6_parts else "中性",
            "pts": f"{f6_adj:+d}" if f6_adj != 0 else "0",
            "tone": f6_tone,
        }
    )

    live_score = 0 if core_shield else max(0, min(100, core_score + live_adj))

    if core_shield:
        tone = "shield"
        badge = "🛡 放量主升护盾已激活（禁止诱多卖飞）"
        summary = (
            f"四大宽基ETF放量 ≥ +15%（较5日{v5_ctx:+.0f}% / 较昨{vp_ctx:+.0f}%），"
            "历史回测放量日跌破VWAP反T高抛胜率仅45.5%(PF=0.32)——系统已自动屏蔽诱多/反T高抛，谨防真洗盘卖飞！"
        )
    elif core_score >= 75:
        tone = "danger"
        badge = f"⚠ 诱多高危共振 · 核心{core_score}分 / 实盘{live_score}分"
        summary = (
            f"四因子背景分达 {core_score}/100（≥75触发线）！当前市场量能与大盘环境不支持大权重冲高逼空，"
            "一旦5m出现冲破BOLL上轨后收阴砸破VWAP+红柱骤缩，系统将立刻响铃触发「⚠诱多高抛」！"
        )
    elif core_score >= 55:
        tone = "warn"
        badge = f"⚡ 诱多警戒区 · 核心{core_score}分 / 实盘{live_score}分"
        summary = (
            f"背景分 {core_score}/100（距75分高危线一步之遥），冲高压力位切忌追高，紧盯两市量能与510300/159915是否同步跌破VWAP。"
        )
    else:
        tone = "safe"
        badge = f"✓ 诱多风险偏低 · 核心{core_score}分 / 实盘{live_score}分"
        summary = (
            f"背景分 {core_score}/100，市场环境或低位筹码结构暂不支持典型高位诱多派发，按常规双周期MACD结构从容应对。"
        )

    return {
        "code": code,
        "core_score": core_score,
        "live_score": live_score,
        "threshold": 75,
        "expanding_shield": core_shield,
        "tone": tone,
        "badge": badge,
        "summary": summary,
        "core_tags": core_tags,
        "bar_time": f"{latest_bar_day} {latest_bar_tm}".strip(),
        "factors": factors,
    }


def build_macd_workbench(
    code: str,
    timeframe: str = "5m",
    use_cache: bool = True,
) -> Dict[str, Any]:
    """Build complete real-time MACD K-line + multi-timeframe resonance + multi-factor bull-trap radar payload."""
    from etf_t.analysis.market_pack import get_intraday_market_volume_pacing, get_market_intraday_context

    port = load_portfolio()
    acct = port["account"]
    item = get_portfolio_item(code)
    cap = evaluate_t_capability(item, acct["available_cash"])

    leaders_codes = ETF_LEADER_STOCKS.get(code, [])
    quote_codes = list(dict.fromkeys([code] + leaders_codes + ["sh000001", "sz399001"]))
    quotes = fetch_realtime_quotes(quote_codes)
    rt = quotes.get(code, {})

    # Fetch daily (6h cached; live today bar appended below) + 15m/5m/1m + 4-core-ETF market ctx concurrently
    from concurrent.futures import ThreadPoolExecutor

    intra_ttl = 0.2 if not use_cache else 1.5
    with ThreadPoolExecutor(max_workers=5) as pool:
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
        f_mkt = pool.submit(get_market_intraday_context, True)
        daily_df = f_daily.result()
        m15_df = f_m15.result()
        m5_df = f_m5.result()
        m1_df = f_m1.result()
        market_ctx = f_mkt.result()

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

    prior_5d_ret_pct: Optional[float] = None
    if daily_df is not None and len(daily_df) >= 7:
        # Strictly prior trading days' closes (exclude today's live row if appended)
        hist_daily = daily_df[daily_df["date"].astype(str) < today_iso] if len(today_iso) == 10 else daily_df.iloc[:-1]
        if len(hist_daily) >= 6:
            p_prev = float(hist_daily["close"].iloc[-1])
            p_5ago = float(hist_daily["close"].iloc[-6])
            if p_5ago > 0:
                prior_5d_ret_pct = (p_prev / p_5ago - 1.0) * 100.0

    if sel_df is not None and not sel_df.empty:
        ind_df = compute_macd_frame(sel_df, is_intraday=is_intraday)
        win_start = max(0, len(ind_df) - tail_n)
        if is_intraday:
            markers = generate_intraday_t_markers(
                ind_df,
                cap,
                window_start_idx=win_start,
                prior_5d_ret_pct=prior_5d_ret_pct,
                market_ctx=market_ctx or None,
            )
        else:
            raw_events = _detect_raw_macd_candidates(ind_df, is_intraday=False)
            markers = _bind_markers_to_position(raw_events, cap, is_intraday=False, window_start_idx=win_start)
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
    latest_m5_day = ""
    latest_m5_tm = ""
    if m5_df is not None and not m5_df.empty:
        m5_ind = compute_macd_frame(m5_df, is_intraday=True)
        latest_m5_day = str(m5_ind["day"].iloc[-1])
        latest_m5_tm = str(m5_ind["datetime"].iloc[-1])[11:16]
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
    from etf_t.analysis.plan_monitor import evaluate_daily_plan_live

    cap_flow = build_live_capital_flow(code, quotes=quotes, sina_ttl_sec=15.0)
    vol_pacing = get_intraday_market_volume_pacing(quotes=quotes, blocking_profile=False)

    bull_trap_radar = build_live_bull_trap_radar(
        code=code,
        rt=rt,
        mtf=mtf,
        prior_5d_ret_pct=prior_5d_ret_pct,
        market_ctx=market_ctx or None,
        vol_pacing=vol_pacing,
        cap_flow=cap_flow,
        huijin_regime=huijin_regime,
        latest_bar_day=latest_m5_day,
        latest_bar_tm=latest_m5_tm,
    )

    # Synthesize actionable intraday MACD prompt strictly respecting position capability
    latest_marker = markers[-1] if markers else None
    action_prompt = _build_live_prompt(
        cap,
        mtf,
        trend_guard,
        rt,
        key_levels,
        latest_marker,
        daily_trend_context=daily_trend_context,
        bull_trap_radar=bull_trap_radar,
    )

    ai_plan_item: Optional[Dict[str, Any]] = None
    try:
        full_plan = evaluate_daily_plan_live(
            quotes=quotes,
            structs={code: {"m5_state": mtf["5m"], "m15_state": mtf["15m"]}},
            capital_flows={code: cap_flow},
            caps={code: cap},
            auto_sync=True,
        )
        ai_plan_item = next((ep for ep in full_plan.get("etf_plans") or [] if ep.get("code") == code), None)
    except Exception:
        ai_plan_item = None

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
        "market_volume_pacing": vol_pacing,
        "bull_trap_radar": bull_trap_radar,
        "key_levels": key_levels,
        "leaders": leaders,
        "capital_flow": cap_flow,
        "ai_plan": ai_plan_item,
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
    bull_trap_radar: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Generate one clear, non-contradictory MACD prompt respecting actual holding state."""
    m5 = mtf["5m"]
    m15 = mtf["15m"]
    mode = cap["mode"]
    price = float(rt.get("price", 0) or 0)
    vwap = float(rt.get("vwap", 0) or 0)
    vwap_dev = float(rt.get("vwap_dev_pct", 0) or 0)
    exp_shield = bool((bull_trap_radar or {}).get("expanding_shield"))

    title = "观望等待结构"
    tone = "neutral"
    bullets: List[str] = []

    if mode == "watch_only":
        if m5["bias"] in ("bull", "caution_low") and m15["bias"] in ("bull", "caution_low") and vwap_dev >= -0.1:
            title = "空仓观察：15m/5m多头共振且站稳VWAP，留意低吸机会"
            tone = "buy"
        else:
            title = "空仓观察：等待站稳VWAP且15m+5m双周期金叉共振"
            tone = "neutral"
        bullets.append("当前无底仓：严格只看顺势买点与支撑位，不提示卖出。")
    elif mode == "reverse_t_only":
        if exp_shield:
            title = "全仓持股：🛡触发放量主升护盾（宽基放量≥15%），屏蔽逆势反T严防卖飞"
            tone = "hold"
        elif trend_guard.get("active") and trend_guard.get("direction") == "up":
            title = "全仓持股：触发单边上涨保护，耐心拿住严防逆势卖飞"
            tone = "hold"
        elif vwap_dev < 0 and m15["bias"] in ("bear", "caution_high") and m5["bias"] in ("bear", "caution_high"):
            title = "全仓反T留意：跌破VWAP+15m/5m空头共振，关注高抛做反T"
            tone = "sell"
        elif m5["bias"] == "caution_low":
            title = "全仓观察：5m绿柱抽脚企稳（已高抛者可按止盈信号反T接回）"
            tone = "buy"
        else:
            title = "全仓待机：价格强于VWAP不逆势硬抛，等待VWAP下方双周期死叉或诱多高抛"
            tone = "neutral"
        bullets.append("全仓无闲置现金：优先按「多因子诱多高抛(≥75分) / VWAP下方双周期死叉」做反T（先抛20%~25%机动仓，2.5×ATR防卖飞，放量≥15%自动护盾）。")
    elif mode == "both_t":
        if exp_shield and vwap_dev < 0:
            title = "持仓+现金：🛡宽基放量洗盘护盾激活，暂不逆势反T高抛，留意回踩低吸"
            tone = "hold"
        elif vwap_dev < 0 and m15["bias"] in ("bear", "caution_high") and m5["bias"] in ("bear", "caution_high"):
            title = "持仓+现金：VWAP下方双周期走弱，留意反T高抛或平正T"
            tone = "sell"
        elif vwap_dev >= 0 and m15["bias"] in ("bull", "caution_low") and m5["bias"] in ("bull", "caution_low"):
            title = "持仓+现金：站稳VWAP+15m/5m多头共振，留意顺势正T低吸"
            tone = "buy"
        else:
            title = "持仓+现金：震荡过渡，等待「15m方向+VWAP+5m金死叉」共振"
            tone = "neutral"
    else:
        title = "T+1锁定：今日不可卖出，仅跟踪结构"
        tone = "neutral"

    if bull_trap_radar and bull_trap_radar.get("badge"):
        bullets.append(f"多因子诱多雷达：[{bull_trap_radar['badge']}] {bull_trap_radar.get('summary', '')}")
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


# ==================== DESKTOP FLOATING WIDGET MULTI-ETF T-FEED ====================
import threading as _threading
import time as _time

_FLOAT_STRUCT_LOCK = _threading.Lock()
_FLOAT_STRUCT_CACHE: Dict[str, tuple[float, Dict[str, Any]]] = {}


def compute_t_price_levels(
    price: float,
    vwap: Optional[float],
    boll_up: Optional[float],
    boll_dn: Optional[float],
    prev_high: Optional[float],
    prev_low: Optional[float],
    ma5: Optional[float],
    cap_mode: str,
    m5_bias: str = "neutral",
) -> Dict[str, Any]:
    """Compute realistic intraday T sell/buy reference prices strictly honoring A-share T+1 capability.

    - `watch_only` / `t1_locked`: NEVER returns a sell target (`sell_price=None`).
    - `reverse_t_only` (full position): labels targets as `反T高抛` / `反T接回`.
    - `both_t` (held + cash): labels targets as `高抛位` / `低吸位`.
    """
    can_sell = cap_mode in ("reverse_t_only", "both_t")
    sell_label = "反T高抛" if cap_mode == "reverse_t_only" else ("高抛位" if cap_mode == "both_t" else ("T+1锁定" if cap_mode == "t1_locked" else "空仓不卖"))
    buy_label = "反T接回" if cap_mode == "reverse_t_only" else "低吸位"

    if price <= 0:
        return {
            "can_sell": can_sell,
            "sell_label": sell_label,
            "sell_price": None,
            "sell_basis": "--",
            "sell_dist_pct": None,
            "buy_label": buy_label,
            "buy_price": None,
            "buy_basis": "--",
            "buy_dist_pct": None,
        }

    sell_price: Optional[float] = None
    sell_basis = "--"
    if can_sell:
        up_cands: List[tuple[float, str]] = []
        if boll_up and price * 0.998 <= boll_up <= price * 1.045:
            up_cands.append((float(boll_up), "5mBOLL上轨"))
        if vwap and vwap > 0:
            v_hi = float(vwap) * 1.010
            if price * 0.998 <= v_hi <= price * 1.045:
                up_cands.append((v_hi, "VWAP+1.0%"))
        if prev_high and price * 1.001 <= prev_high <= price * 1.045:
            up_cands.append((float(prev_high), "昨高压力"))

        strictly_above = [c for c in up_cands if c[0] >= price * 1.002]
        if boll_up and price >= float(boll_up) * 0.999 and m5_bias == "caution_high":
            sell_price, sell_basis = round(max(price, float(boll_up)), 3), "触顶高抛区"
        elif strictly_above:
            best = min(strictly_above, key=lambda x: x[0])
            sell_price, sell_basis = round(best[0], 3), best[1]
        elif up_cands:
            best = max(up_cands, key=lambda x: x[0])
            sell_price, sell_basis = round(best[0], 3), best[1]
        else:
            sell_price, sell_basis = round(price * 1.008, 3), "冲高+0.8%"

    # Buy / buyback anchor
    dn_cands: List[tuple[float, str]] = []
    if vwap and price * 0.955 <= vwap <= price * 0.999:
        dn_cands.append((float(vwap), "VWAP均线"))
    if boll_dn and price * 0.955 <= boll_dn <= price * 1.002:
        dn_cands.append((float(boll_dn), "5mBOLL下轨"))
    if ma5 and price * 0.955 <= ma5 <= price * 0.999:
        dn_cands.append((float(ma5), "MA5支撑"))
    if prev_low and price * 0.955 <= prev_low <= price * 0.999:
        dn_cands.append((float(prev_low), "昨低支撑"))

    strictly_below = [c for c in dn_cands if c[0] <= price * 0.998]
    if boll_dn and price <= float(boll_dn) * 1.001 and m5_bias == "caution_low":
        buy_price, buy_basis = round(min(price, float(boll_dn)), 3), "触底低吸区"
    elif strictly_below:
        best = max(strictly_below, key=lambda x: x[0])
        buy_price, buy_basis = round(best[0], 3), best[1]
    elif dn_cands:
        best = min(dn_cands, key=lambda x: x[0])
        buy_price, buy_basis = round(best[0], 3), best[1]
    else:
        buy_price, buy_basis = round(price * 0.992, 3), "回踩-0.8%"

    # Guarantee sell_price > buy_price whenever both are present
    if sell_price is not None and buy_price is not None and sell_price <= buy_price:
        sell_price = round(max(price * 1.006, buy_price + 0.004), 3)

    sell_dist = round((sell_price / price - 1.0) * 100.0, 2) if sell_price is not None else None
    buy_dist = round((buy_price / price - 1.0) * 100.0, 2) if buy_price is not None else None

    return {
        "can_sell": can_sell,
        "sell_label": sell_label,
        "sell_price": sell_price,
        "sell_basis": sell_basis,
        "sell_dist_pct": sell_dist,
        "buy_label": buy_label,
        "buy_price": buy_price,
        "buy_basis": buy_basis,
        "buy_dist_pct": buy_dist,
    }


def _get_float_struct(code: str, cap: Dict[str, Any], ttl_sec: float = 20.0) -> Dict[str, Any]:
    """Cached per-code 5m/15m BOLL/MACD + multi-factor bull-trap levels for sub-200ms desktop float refreshes."""
    from etf_t.analysis.market_pack import get_market_intraday_context

    key = f"{code}:{cap['mode']}"
    now = _time.time()
    with _FLOAT_STRUCT_LOCK:
        hit = _FLOAT_STRUCT_CACHE.get(key)
    if hit and (now - hit[0]) < ttl_sec:
        return hit[1]

    m5_df = fetch_intraday_bars(code, period="5", use_cache=True, max_cache_age_minutes=1.0)
    m15_df = fetch_intraday_bars(code, period="15", use_cache=True, max_cache_age_minutes=2.0)
    daily_df = fetch_daily_etf(
        code,
        start_date=(dt.date.today() - dt.timedelta(days=90)).isoformat(),
        use_cache=True,
        max_cache_age_hours=6.0,
    )
    market_ctx = get_market_intraday_context(blocking_if_empty=False)

    m5_state = describe_macd_state(m5_df)
    m15_state = describe_macd_state(m15_df)
    boll_up: Optional[float] = None
    boll_dn: Optional[float] = None
    latest_marker: Optional[Dict[str, Any]] = None
    latest_bar_day = ""
    bars_since_marker = 99

    prev_high: Optional[float] = None
    prev_low: Optional[float] = None
    ma5: Optional[float] = None
    prior_5d_ret_pct: Optional[float] = None
    if daily_df is not None and not daily_df.empty:
        d_ind = compute_macd_frame(daily_df, is_intraday=False)
        prev_r = d_ind.iloc[-2] if len(d_ind) >= 2 else d_ind.iloc[-1]
        cur_r = d_ind.iloc[-1]
        prev_high = float(prev_r["high"])
        prev_low = float(prev_r["low"])
        if not pd.isna(cur_r["ma5"]):
            ma5 = float(cur_r["ma5"])

    if m5_df is not None and not m5_df.empty:
        m5_ind = compute_macd_frame(m5_df, is_intraday=True)
        last_r = m5_ind.iloc[-1]
        if not pd.isna(last_r["boll_up"]):
            boll_up = float(last_r["boll_up"])
        if not pd.isna(last_r["boll_dn"]):
            boll_dn = float(last_r["boll_dn"])
        latest_bar_day = str(m5_ind["day"].iloc[-1])
        if daily_df is not None and len(daily_df) >= 7:
            hist_daily = daily_df[daily_df["date"].astype(str) < latest_bar_day]
            if len(hist_daily) >= 6 and float(hist_daily["close"].iloc[-6]) > 0:
                prior_5d_ret_pct = (
                    float(hist_daily["close"].iloc[-1]) / float(hist_daily["close"].iloc[-6]) - 1.0
                ) * 100.0
        win_start = max(0, len(m5_ind) - 144)
        markers = generate_intraday_t_markers(
            m5_ind,
            cap,
            window_start_idx=win_start,
            prior_5d_ret_pct=prior_5d_ret_pct,
            market_ctx=market_ctx or None,
        )
        today_markers = [
            m
            for m in markers
            if str(m.get("time", "")).startswith(latest_bar_day)
            and (m.get("type") in ("sell", "buy") or m.get("is_bull_trap"))
        ]
        if today_markers:
            latest_marker = today_markers[-1]
            t_list = m5_ind["datetime"].astype(str).tolist()
            try:
                m_idx = t_list.index(str(latest_marker["time"]))
                bars_since_marker = (len(t_list) - 1) - m_idx
            except ValueError:
                bars_since_marker = 99

    struct = {
        "m5_state": m5_state,
        "m15_state": m15_state,
        "boll_up": boll_up,
        "boll_dn": boll_dn,
        "prev_high": prev_high,
        "prev_low": prev_low,
        "ma5": ma5,
        "prior_5d_ret_pct": prior_5d_ret_pct,
        "latest_marker": latest_marker,
        "latest_bar_day": latest_bar_day,
        "bars_since_marker": bars_since_marker,
    }
    with _FLOAT_STRUCT_LOCK:
        _FLOAT_STRUCT_CACHE[key] = (now, struct)
    return struct


def build_float_feed() -> Dict[str, Any]:
    """Ultra-fast (~200ms) multi-ETF feed for the always-on-top desktop floating monitor (with AI Plan alerts)."""
    from concurrent.futures import ThreadPoolExecutor

    from etf_t.analysis.capital_flow import build_live_capital_flow
    from etf_t.analysis.plan_monitor import evaluate_daily_plan_live, load_daily_plan

    port = load_portfolio()
    acct = port["account"]
    items = port["items"]

    # Also include codes in active AI daily plan when fetching quotes (keeps single batched call!)
    active_plan = load_daily_plan()
    plan_codes = [str(ep.get("code")) for ep in (active_plan.get("etf_plans") or []) if ep.get("code")]

    etf_codes = [it["code"] for it in items]
    all_quote_codes: List[str] = list(dict.fromkeys(etf_codes + plan_codes + ["sh000001", "sz399001"]))
    for c in list(all_quote_codes):
        all_quote_codes.extend(ETF_LEADER_STOCKS.get(c, []))
    all_quote_codes = list(dict.fromkeys(all_quote_codes))
    quotes = fetch_realtime_quotes(all_quote_codes) if all_quote_codes else {}

    caps = {it["code"]: evaluate_t_capability(it, acct["available_cash"]) for it in items}
    for pc in plan_codes:
        if pc not in caps:
            caps[pc] = evaluate_t_capability(None, acct["available_cash"])

    # Fetch/reuse 5m/15m structural levels in parallel across all watched + planned ETFs
    struct_codes = list(dict.fromkeys(etf_codes + plan_codes))
    structs: Dict[str, Dict[str, Any]] = {}
    if struct_codes:
        with ThreadPoolExecutor(max_workers=min(6, len(struct_codes))) as pool:
            futs = {pool.submit(_get_float_struct, c, caps[c]): c for c in struct_codes}
            for fut, c in futs.items():
                try:
                    structs[c] = fut.result()
                except Exception:
                    structs[c] = {
                        "m5_state": {"status": "--", "bias": "neutral"},
                        "m15_state": {"status": "--", "bias": "neutral"},
                        "bars_since_marker": 99,
                    }

    huijin_regime: Optional[Dict[str, Any]] = None
    try:
        from etf_t.analysis.national_team import get_cached_risk_appetite

        huijin_regime = get_cached_risk_appetite(ttl_sec=300.0)
    except Exception:
        huijin_regime = None

    cap_flows: Dict[str, Dict[str, Any]] = {}
    for c in struct_codes:
        cap_flows[c] = build_live_capital_flow(c, quotes=quotes, sina_ttl_sec=15.0)

    # Evaluate AI Daily Battle Plan in real time (zero extra HTTP calls, auto-syncs remote plan gently every 3m)
    plan_eval = evaluate_daily_plan_live(
        plan=active_plan,
        quotes=quotes,
        structs=structs,
        capital_flows=cap_flows,
        caps=caps,
        auto_sync=True,
    )
    plan_by_code = {str(ep["code"]): ep for ep in (plan_eval.get("etf_plans") or [])}

    rows: List[Dict[str, Any]] = []
    for it in items:
        code = it["code"]
        rt = quotes.get(code, {})
        cap = caps[code]
        can_sell = cap["mode"] in ("reverse_t_only", "both_t")
        st = structs.get(code, {})
        m5 = st.get("m5_state") or {"status": "--", "bias": "neutral"}

        price = float(rt.get("price") or 0.0)
        pct_chg = float(rt.get("pct_chg") or 0.0)
        vwap = rt.get("vwap")
        ts = str(rt.get("update_time") or "")
        trade_day = ts[:10] if len(ts) >= 10 and ts[:4].isdigit() else dt.date.today().isoformat()
        hh = ts[11:13] if len(ts) >= 16 else dt.datetime.now().strftime("%H")
        mm_num = int(ts[14:16]) if (len(ts) >= 16 and ts[14:16].isdigit()) else dt.datetime.now().minute
        slot = f"{hh}:{'00' if mm_num < 30 else '30'}"

        t_levels = compute_t_price_levels(
            price=price,
            vwap=vwap,
            boll_up=st.get("boll_up"),
            boll_dn=st.get("boll_dn"),
            prev_high=st.get("prev_high"),
            prev_low=st.get("prev_low"),
            ma5=st.get("ma5"),
            cap_mode=cap["mode"],
            m5_bias=m5.get("bias", "neutral"),
        )

        cf = cap_flows.get(code) or {}
        diag = cf.get("diagnosis") or {}
        eb = cf.get("engine_b") or {}
        flow_tag = diag.get("tag") or ""

        # Priority 0: Triggered AI Daily Battle Plan execution directive!
        signal: Optional[Dict[str, Any]] = None
        ep_info = plan_by_code.get(code)
        plan_hint = ""
        if ep_info:
            if ep_info.get("top_signal"):
                signal = ep_info["top_signal"]
            else:
                # Surface approaching rule or defense/target hint cleanly
                appr = next((r for r in (ep_info.get("rules") or []) if r.get("status") == "approaching"), None)
                if appr:
                    plan_hint = f"接近AI指引:{appr.get('action_label', '')}({appr.get('distance_pct', 0):+.1f}%)"
                elif ep_info.get("key_defense_price") or ep_info.get("key_target_price"):
                    d_p = ep_info.get("key_defense_price")
                    t_p = ep_info.get("key_target_price")
                    parts = []
                    if d_p:
                        parts.append(f"守{float(d_p):.3f}")
                    if t_p:
                        parts.append(f"看{float(t_p):.3f}")
                    plan_hint = "AI:" + "/".join(parts)

        # Priority 1: Live v2.7.0 5m Multi-Factor Bull-Trap High-Sell & Dual-Resonance MACD marker
        lm = st.get("latest_marker")
        if signal is None and lm and st.get("bars_since_marker", 99) <= 2:
            is_bt = bool(lm.get("is_bull_trap"))
            sc_bt = lm.get("bull_trap_score")
            sc_sfx = f"({int(sc_bt)}分)" if sc_bt is not None else ""
            if lm["type"] == "sell" and can_sell:
                signal = {
                    "side": "sell",
                    "sound_kind": "bull_trap" if is_bt else "sell",
                    "is_bull_trap": is_bt,
                    "bull_trap_score": sc_bt,
                    "signal_key": f"{code}:marker:5m:{lm['time']}:{lm['label']}",
                    "badge": f"⚡诱多高抛{sc_sfx}!" if is_bt else f"⚡{lm['label']}",
                    "title": f"[5m多因子诱多] {lm['label']}" if is_bt else f"[5m] {lm['label']}",
                    "price": lm.get("price") or price,
                    "reason": lm.get("reason", ""),
                }
            elif is_bt and not can_sell:
                signal = {
                    "side": "warn",
                    "sound_kind": "warn",
                    "is_bull_trap": True,
                    "bull_trap_score": sc_bt,
                    "signal_key": f"{code}:marker:5m:{lm['time']}:warn_trap",
                    "badge": f"⚠诱多勿追{sc_sfx}",
                    "title": f"[5m多因子诱多{sc_sfx}] 假突破回杀 · 勿追高",
                    "price": lm.get("price") or price,
                    "reason": lm.get("reason", ""),
                }
            elif lm["type"] == "buy":
                signal = {
                    "side": "buy",
                    "signal_key": f"{code}:marker:5m:{lm['time']}:{lm['label']}",
                    "badge": f"⚡{lm['label']}",
                    "title": f"[5m] {lm['label']}",
                    "price": lm.get("price") or price,
                    "reason": lm.get("reason", ""),
                }

        if signal is None and diag.get("tone") == "warn_high" and can_sell:
            signal = {
                "side": "sell",
                "signal_key": f"{code}:flow:{trade_day}:warn_high:{slot}",
                "badge": "⚡诱多·反T高抛",
                "title": "双引擎诱多预警 · 留意反T高抛",
                "price": price,
                "reason": diag.get("summary", ""),
            }
        elif signal is None and diag.get("tone") == "bull_dip":
            signal = {
                "side": "buy",
                "signal_key": f"{code}:flow:{trade_day}:bull_dip:{slot}",
                "badge": "⚡逆势吸筹·低吸",
                "title": "主力逆势暗中吸筹 · 留意低吸/接回",
                "price": price,
                "reason": diag.get("summary", ""),
            }

        prem = rt.get("premium_pct")
        if signal is None and prem is not None:
            if float(prem) >= 0.35 and can_sell:
                signal = {
                    "side": "warn",
                    "signal_key": f"{code}:iopv:{trade_day}:high:{slot}",
                    "badge": f"⚠高溢价+{float(prem):.2f}%",
                    "title": f"IOPV高溢价(+{float(prem):.2f}%) · 反T高抛占优",
                    "price": price,
                    "reason": "场内显著高于实时净值，严禁追买，反T高抛占优",
                }
            elif float(prem) <= -0.35:
                signal = {
                    "side": "warn",
                    "signal_key": f"{code}:iopv:{trade_day}:low:{slot}",
                    "badge": f"⚠深折价{float(prem):.2f}%",
                    "title": f"IOPV深折价({float(prem):.2f}%) · 低吸接回占优",
                    "price": price,
                    "reason": "场内显著低于实时净值，低吸接回占优",
                }

        # Touching dynamic T price levels with matching 5m MACD momentum
        if signal is None and price > 0:
            sp = t_levels.get("sell_price")
            bp = t_levels.get("buy_price")
            if can_sell and sp and price >= sp * 0.999 and m5.get("bias") == "caution_high":
                signal = {
                    "side": "sell",
                    "signal_key": f"{code}:touch:{trade_day}:sell:{slot}",
                    "badge": f"⚡触及{t_levels['sell_label']}·转弱",
                    "title": f"触及{t_levels['sell_label']}({sp:.3f})且5m红柱缩脚",
                    "price": price,
                    "reason": f"现价 {price:.3f} 已达 {t_levels['sell_basis']}，5m MACD[{m5.get('status', '')}]",
                }
            elif bp and price <= bp * 1.001 and m5.get("bias") in ("caution_low",):
                signal = {
                    "side": "buy",
                    "signal_key": f"{code}:touch:{trade_day}:buy:{slot}",
                    "badge": f"⚡触及{t_levels['buy_label']}·抽脚",
                    "title": f"触及{t_levels['buy_label']}({bp:.3f})且5m绿柱抽脚",
                    "price": price,
                    "reason": f"现价 {price:.3f} 回踩 {t_levels['buy_basis']}，5m MACD[{m5.get('status', '')}]",
                }

        pos_tag = "全仓" if cap["mode"] == "reverse_t_only" else ("持仓" if cap["mode"] == "both_t" else ("T+1" if cap["mode"] == "t1_locked" else "自选"))
        rows.append(
            {
                "code": code,
                "name": it.get("name") or rt.get("name") or code,
                "pos_tag": pos_tag,
                "cap_mode": cap["mode"],
                "held_shares": int(it.get("held_shares") or 0),
                "price": price,
                "pct_chg": pct_chg,
                "vwap": vwap,
                "premium_pct": prem,
                "m5_status": m5.get("status", "--"),
                "flow_tag": flow_tag,
                "leaders_main_net_wan": eb.get("main_net_wan", 0.0),
                "t_levels": t_levels,
                "plan_hint": plan_hint,
                "signal": signal,
                "update_time": ts,
            }
        )

    sc = plan_eval.get("summary_counts") or {}
    mr = plan_eval.get("market_regime") or {}
    return {
        "updated_at": dt.datetime.now().strftime("%H:%M:%S"),
        "count": len(rows),
        "huijin_short": (
            f"汇金{huijin_regime['waterline_pct']:.1f}% · {huijin_regime['risk_appetite_level']}"
            if huijin_regime
            else ""
        ),
        "huijin_tone": huijin_regime.get("tone", "neutral") if huijin_regime else "neutral",
        "market_volume_pacing": plan_eval.get("market_volume_pacing"),
        "plan_summary": {
            "trade_date": plan_eval.get("trade_date", ""),
            "session_tag": plan_eval.get("session_tag", ""),
            "stance": mr.get("stance", ""),
            "position_cap_pct": mr.get("position_cap_pct"),
            "total_rules": sc.get("total_rules", 0),
            "triggered": sc.get("triggered", 0),
            "approaching": sc.get("approaching", 0),
            "sync_at": (plan_eval.get("sync_state") or {}).get("last_sync_at"),
        },
        "items": rows,
    }
