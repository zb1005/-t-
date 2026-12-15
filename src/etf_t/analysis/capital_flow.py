"""Dual-Engine Real-Time ETF Capital Flow Penetration & Multi-Day Review Engine.

Why dual-engine penetration instead of blindly trusting an ETF's secondary-market "main-force flow"?
On A-share ETFs, market makers (做市商) constantly quote heavy sell walls and Authorized Participants (APs)
execute primary-creation / secondary-sell arbitrage. As a result, standard broker software frequently
misclassifies aggressive buying as ETF "net outflow".

This module solves that distortion with 3 verifiable real-data layers:
  Engine A — ETF Intraday Microstructure (Tencent ~200ms):
    * Real-time Premium/Discount % (`price vs IOPV`): persistent small premium signals AP creation inflow.
    * Active Outer Buy vs Inner Sell Volume (`外盘 - 内盘`) + 5-Level Orderbook Imbalance (`委比 OBI%`).
  Engine B — Top-10 Constituent Stocks Real Main-Force Flow Penetration (Sina Level-2, 4s smart cache):
    * Concurrently fetches real-time Level-2 classified flow (`特大单r0 + 大单r1 = 主力净流入`) for all
      verified top constituent stocks of the ETF, eliminating ETF market-maker distortion.
    * Cross-verifies ETF price/IOPV against underlying constituent main-force flow to classify:
      「真拉升 · 双引擎共振」「诱多预警 · 价涨重仓流出」「机构逆势吸筹 · 越跌越买」「真砸盘 · 折价+重仓流出」.
  Engine C — Multi-Day (10d) Volume-Price + Shares + Constituent Main-Force Flow Review:
    * Real 10-day daily OHLCV + archived official share deltas + Sina 10-day constituent Level-2 flow.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from etf_t.config import ETF_LEADER_STOCKS
from etf_t.data.fetcher import (
    fetch_daily_etf,
    fetch_realtime_quotes,
    fetch_sina_hist_money_flow,
    fetch_sina_rt_money_flow,
    load_shares_history,
)

# Stale-while-revalidate cache for Sina Level-2 flow so 2s/5s live ticks ALWAYS respond in ~200ms
# Use polite 15s TTL + 45s rate-limit backoff so Sina never throttles/blocks user home IPs.
_SINA_RT_CACHE: Dict[str, Tuple[float, Dict[str, Dict[str, Any]]]] = {}
_SINA_REFRESHING: set[str] = set()
_SINA_BACKOFF_UNTIL: float = 0.0
_SINA_LOCK = threading.Lock()
# Per-day intraday live time-series buffer populated by 2s/5s/15s polling
_LIVE_FLOW_SERIES: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
_MAX_SERIES_POINTS = 400


def _refresh_sina_bg(key: str, codes: List[str]) -> None:
    global _SINA_BACKOFF_UNTIL
    try:
        fresh = fetch_sina_rt_money_flow(codes, max_workers=3)
        now = time.time()
        with _SINA_LOCK:
            if fresh:
                _SINA_RT_CACHE[key] = (now, fresh)
            else:
                _SINA_BACKOFF_UNTIL = now + 45.0
    finally:
        with _SINA_LOCK:
            _SINA_REFRESHING.discard(key)


def _get_sina_rt_cached(codes: List[str], ttl_sec: float = 15.0) -> Dict[str, Dict[str, Any]]:
    global _SINA_BACKOFF_UNTIL
    key = ",".join(sorted(codes))
    now = time.time()
    with _SINA_LOCK:
        hit = _SINA_RT_CACHE.get(key)
        is_refreshing = key in _SINA_REFRESHING
        in_backoff = now < _SINA_BACKOFF_UNTIL

    if hit:
        age = now - hit[0]
        if age >= ttl_sec and not is_refreshing and not in_backoff:
            with _SINA_LOCK:
                _SINA_REFRESHING.add(key)
            threading.Thread(target=_refresh_sina_bg, args=(key, list(codes)), daemon=True).start()
        return hit[1]

    if in_backoff:
        return {}

    # Cold first load: launch background fetch immediately OR wait briefly (~2s) once; never block 2s polling!
    if not is_refreshing:
        with _SINA_LOCK:
            _SINA_REFRESHING.add(key)
        threading.Thread(target=_refresh_sina_bg, args=(key, list(codes)), daemon=True).start()
    # Wait up to 2.2s on cold start for initial Sina data; if Sina is slow/throttled, fall back to Tencent active flow immediately!
    deadline = time.time() + 2.2
    while time.time() < deadline:
        with _SINA_LOCK:
            hit = _SINA_RT_CACHE.get(key)
            if hit:
                return hit[1]
            if key not in _SINA_REFRESHING:
                break
        time.sleep(0.08)
    with _SINA_LOCK:
        hit = _SINA_RT_CACHE.get(key)
    return hit[1] if hit else {}


def diagnose_dual_engine(
    pct_chg: float,
    premium_pct: Optional[float],
    leaders_main_net_wan: float,
    etf_main_net_wan: float,
    active_buy_ratio_pct: float,
    has_leaders: bool,
) -> Dict[str, Any]:
    """Cross-verify Engine A (IOPV premium & active order flow) with Engine B (constituent main-force flow)."""
    prem = premium_pct if premium_pct is not None else 0.0
    distortion_note = None
    if has_leaders and etf_main_net_wan < -500.0 and leaders_main_net_wan > 1500.0:
        distortion_note = (
            f"检测到典型「做市商统计失真」：ETF场内显示主力净流出 {etf_main_net_wan:,.0f}万，"
            f"但底层前排重仓股实际主力净流入 {leaders_main_net_wan:+,.0f}万，以重仓股穿透与IOPV折溢价为准！"
        )

    if not has_leaders:
        if pct_chg > 0.2 and (prem >= 0.05 or active_buy_ratio_pct >= 53.0):
            return {
                "tag": "盘口偏强 · 主动买盘占优",
                "tone": "bull",
                "summary": f"实时折溢价 {prem:+.2f}%、主动外盘占比 {active_buy_ratio_pct:.1f}%，未配置成分股穿透名单。",
                "distortion_note": None,
            }
        if pct_chg < -0.2 and prem <= -0.08:
            return {
                "tag": "盘口承压 · 折价偏弱",
                "tone": "bear",
                "summary": f"实时折溢价 {prem:+.2f}%、主动外盘占比 {active_buy_ratio_pct:.1f}%，谨慎低吸。",
                "distortion_note": None,
            }
        return {
            "tag": "震荡均衡",
            "tone": "neutral",
            "summary": f"实时折溢价 {prem:+.2f}%、主动外盘占比 {active_buy_ratio_pct:.1f}%。",
            "distortion_note": None,
        }

    # Full Dual-Engine Resonance Diagnosis
    if pct_chg >= 0.2 and leaders_main_net_wan >= 1500.0 and prem >= -0.05:
        tag = "真拉升 · 双引擎共振流入"
        tone = "bull"
        summary = (
            f"ETF涨 {pct_chg:+.2f}%、实时折溢价 {prem:+.2f}%，且前排重仓股主力真实净流入 "
            f"{leaders_main_net_wan:+,.0f}万，量价资金共振，反T高抛切勿过早卖飞。"
        )
    elif pct_chg >= 0.3 and leaders_main_net_wan <= -3000.0:
        tag = "诱多预警 · 价涨但重仓主力流出"
        tone = "warn_high"
        summary = (
            f"ETF拉升 {pct_chg:+.2f}%，但底层重仓股主力净流出 {leaders_main_net_wan:,.0f}万！"
            "若叠加5m MACD红柱缩短/顶背离，属于高胜率反T高抛窗口。"
        )
    elif pct_chg <= -0.2 and (leaders_main_net_wan >= 2000.0 or prem >= 0.10):
        tag = "逆势吸筹 · 越跌越买信号"
        tone = "bull_dip"
        summary = (
            f"ETF回调 {pct_chg:+.2f}%，但前排重仓股主力逆势净流入 {leaders_main_net_wan:+,.0f}万"
            f"（实时折溢价 {prem:+.2f}%），下方大资金承接明显，配合5m底背离/绿柱抽脚适合反T接回或低吸。"
        )
    elif pct_chg <= -0.4 and leaders_main_net_wan <= -3000.0:
        tag = "真砸盘 · 折价+重仓主力流出"
        tone = "bear"
        summary = (
            f"ETF跌 {pct_chg:+.2f}%、实时折溢价 {prem:+.2f}%，且底层重仓股主力净流出 "
            f"{leaders_main_net_wan:,.0f}万，暂未见承接，严禁左侧盲目接飞刀。"
        )
    else:
        tag = "震荡换手 · 双引擎分化"
        tone = "neutral"
        summary = (
            f"ETF涨跌 {pct_chg:+.2f}%、折溢价 {prem:+.2f}%，底层重仓股主力净流 {leaders_main_net_wan:+,.0f}万，"
            "静待5m MACD极值与资金方向共振。"
        )

    return {
        "tag": tag,
        "tone": tone,
        "summary": summary,
        "distortion_note": distortion_note,
    }


def build_live_capital_flow(
    code: str,
    quotes: Optional[Dict[str, Dict[str, Any]]] = None,
    sina_ttl_sec: float = 15.0,
) -> Dict[str, Any]:
    """Build real-time Dual-Engine ETF Capital Flow snapshot and append to intraday series buffer."""
    leaders_codes = ETF_LEADER_STOCKS.get(code, [])
    all_codes = [code] + leaders_codes

    if quotes is None:
        quotes = fetch_realtime_quotes(all_codes)
    rt = quotes.get(code, {})
    sina_rt = _get_sina_rt_cached(all_codes, ttl_sec=sina_ttl_sec)

    price = float(rt.get("price") or 0.0)
    pct_chg = float(rt.get("pct_chg") or 0.0)
    outer_vol = float(rt.get("outer_vol") or 0.0)
    inner_vol = float(rt.get("inner_vol") or 0.0)
    tot_oi = outer_vol + inner_vol
    active_buy_ratio = (outer_vol / tot_oi * 100.0) if tot_oi > 0 else 50.0
    active_net_wan = ((outer_vol - inner_vol) * price / 1e4) if price > 0 else 0.0

    # Engine A: ETF own microstructure & Sina classified flow (with distortion caveat)
    etf_sf = sina_rt.get(code, {})
    engine_a = {
        "price": price,
        "iopv": rt.get("iopv"),
        "premium_pct": rt.get("premium_pct"),
        "vwap": rt.get("vwap"),
        "vwap_dev_pct": rt.get("vwap_dev_pct"),
        "outer_vol_wan_shares": round(outer_vol / 1e4, 1),
        "inner_vol_wan_shares": round(inner_vol / 1e4, 1),
        "active_buy_ratio_pct": round(active_buy_ratio, 1),
        "active_net_wan": round(active_net_wan, 1),
        "orderbook_imbalance_pct": rt.get("orderbook_imbalance_pct", 0.0),
        "bids": rt.get("bids", []),
        "asks": rt.get("asks", []),
        "etf_r0_net_wan": etf_sf.get("r0_net_wan", 0.0),
        "etf_r1_net_wan": etf_sf.get("r1_net_wan", 0.0),
        "etf_main_net_wan": etf_sf.get("main_net_wan", round(active_net_wan, 1) if not etf_sf else 0.0),
        "etf_retail_net_wan": etf_sf.get("retail_net_wan", 0.0),
        "etf_net_amount_wan": etf_sf.get("net_amount_wan", round(active_net_wan, 1) if not etf_sf else 0.0),
    }

    # Engine B: Top constituent stocks real Level-2 main-force flow penetration
    # Auto-fallback to Tencent constituent active-order flow `(outer - inner) * price` if Sina L2 is rate-limited
    sina_hits = sum(1 for lc in leaders_codes if lc in sina_rt)
    use_tencent_fallback = bool(leaders_codes) and (sina_hits < max(1, int(len(leaders_codes) * 0.3)))

    constituents: List[Dict[str, Any]] = []
    tot_main_wan = 0.0
    tot_r0_wan = 0.0
    tot_r1_wan = 0.0
    tot_retail_wan = 0.0
    inflow_cnt = 0

    for lc in leaders_codes:
        lq = quotes.get(lc, {})
        lsf = sina_rt.get(lc, {})
        l_px = float(lq.get("price") or lsf.get("price") or 0.0)
        l_amt_wan = float(lq.get("amount_rmb") or 0.0) / 1e4
        if lsf and not use_tencent_fallback:
            m_net = float(lsf.get("main_net_wan") or 0.0)
            r0_net = float(lsf.get("r0_net_wan") or 0.0)
            r1_net = float(lsf.get("r1_net_wan") or 0.0)
            ret_net = float(lsf.get("retail_net_wan") or 0.0)
            m_ratio = float(lsf.get("main_ratio_pct") or 0.0)
        else:
            # Tencent active outer-inner net flow fallback (zero extra latency!)
            l_out = float(lq.get("outer_vol") or 0.0)
            l_in = float(lq.get("inner_vol") or 0.0)
            m_net = ((l_out - l_in) * l_px / 1e4) if l_px > 0 else 0.0
            r0_net = 0.0
            r1_net = m_net
            ret_net = 0.0
            m_ratio = round((m_net / l_amt_wan * 100.0) if l_amt_wan > 0 else 0.0, 2)

        tot_main_wan += m_net
        tot_r0_wan += r0_net
        tot_r1_wan += r1_net
        tot_retail_wan += ret_net
        if m_net > 0:
            inflow_cnt += 1
        constituents.append(
            {
                "code": lc,
                "name": lq.get("name") or lsf.get("name") or lc,
                "price": l_px,
                "pct_chg": float(lq.get("pct_chg") if lq.get("pct_chg") is not None else (lsf.get("pct_chg") or 0.0)),
                "amount_yi": round(float(lq.get("amount_rmb") or 0.0) / 1e8, 2),
                "main_net_wan": round(m_net, 1),
                "r0_net_wan": round(r0_net, 1),
                "r1_net_wan": round(r1_net, 1),
                "main_ratio_pct": m_ratio,
            }
        )

    constituents.sort(key=lambda x: x["main_net_wan"], reverse=True)
    engine_b = {
        "constituent_count": len(constituents),
        "inflow_count": inflow_cnt,
        "outflow_count": len(constituents) - inflow_cnt,
        "main_net_wan": round(tot_main_wan, 1),
        "r0_net_wan": round(tot_r0_wan, 1),
        "r1_net_wan": round(tot_r1_wan, 1),
        "retail_net_wan": round(tot_retail_wan, 1),
        "data_source": "腾讯重仓主动买卖差(新浪限流自动切换)" if use_tencent_fallback else "新浪Level-2分级资金",
        "constituents": constituents,
    }

    diagnosis = diagnose_dual_engine(
        pct_chg=pct_chg,
        premium_pct=rt.get("premium_pct"),
        leaders_main_net_wan=tot_main_wan,
        etf_main_net_wan=float(etf_sf.get("main_net_wan") or 0.0),
        active_buy_ratio_pct=active_buy_ratio,
        has_leaders=len(constituents) > 0,
    )

    # Record live tick point in per-day intraday buffer (for live dual-engine curve chart)
    upd = str(rt.get("update_time") or "")
    day_key = upd[:10] if len(upd) >= 10 else dt.date.today().isoformat()
    hhmmss = upd[11:19] if len(upd) >= 19 else dt.datetime.now().strftime("%H:%M:%S")
    buf_key = (code, day_key)
    buf = _LIVE_FLOW_SERIES.setdefault(buf_key, [])
    point = {
        "time": hhmmss,
        "price": round(price, 4),
        "premium_pct": rt.get("premium_pct"),
        "leaders_main_net_wan": round(tot_main_wan, 1),
        "etf_main_net_wan": round(float(etf_sf.get("main_net_wan") or 0.0), 1),
        "active_net_wan": round(active_net_wan, 1),
    }
    if not buf or buf[-1]["time"] != hhmmss:
        buf.append(point)
        if len(buf) > _MAX_SERIES_POINTS:
            del buf[: len(buf) - _MAX_SERIES_POINTS]
    else:
        buf[-1] = point

    return {
        "code": code,
        "update_time": upd or dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "engine_a": engine_a,
        "engine_b": engine_b,
        "diagnosis": diagnosis,
        "live_series": list(buf),
    }


def build_multiday_flow_review(code: str, days: int = 10) -> Dict[str, Any]:
    """Real 10-day volume-price + official share delta + top-10 constituent main-force flow review."""
    leaders_codes = ETF_LEADER_STOCKS.get(code, [])
    all_codes = [code] + leaders_codes

    hist_flow_map = fetch_sina_hist_money_flow(all_codes, days=days, max_workers=10)
    daily_df = fetch_daily_etf(
        code,
        start_date=(dt.date.today() - dt.timedelta(days=max(45, days * 3))).isoformat(),
        use_cache=True,
    )
    shares_df = load_shares_history(target_codes=[code])

    # Index shares delta by date
    share_delta_map: Dict[str, Tuple[float, Optional[float]]] = {}
    if not shares_df.empty:
        s_sub = shares_df.sort_values("date").reset_index(drop=True)
        for i, row in s_sub.iterrows():
            cur_sh = float(row["shares"]) / 1e8
            prev_sh = float(s_sub.loc[i - 1, "shares"]) / 1e8 if i > 0 else None
            delta_sh = round(cur_sh - prev_sh, 2) if prev_sh is not None else None
            share_delta_map[str(row["date"])[:10]] = (round(cur_sh, 2), delta_sh)

    # Aggregate top-10 constituent main-force net inflow by date
    leaders_by_date: Dict[str, Dict[str, float]] = {}
    for lc in leaders_codes:
        for rec in hist_flow_map.get(lc, []):
            d = rec["date"]
            slot = leaders_by_date.setdefault(d, {"main_net_wan": 0.0, "r0_net_wan": 0.0, "cnt": 0.0})
            slot["main_net_wan"] += rec["main_net_wan"]
            slot["r0_net_wan"] += rec["r0_net_wan"]
            slot["cnt"] += 1.0

    etf_by_date = {r["date"]: r for r in hist_flow_map.get(code, [])}

    # Build ordered table over recent `days` trading dates
    dates_pool = sorted(set(etf_by_date.keys()) | set(leaders_by_date.keys()))[-days:]
    daily_lut = (
        {str(r["date"])[:10]: r for _, r in daily_df.iterrows()} if not daily_df.empty else {}
    )

    rows: List[Dict[str, Any]] = []
    for d in dates_pool:
        drow = daily_lut.get(d)
        eflow = etf_by_date.get(d, {})
        lflow = leaders_by_date.get(d, {})
        close = float(drow["close"]) if drow is not None else float(eflow.get("close") or 0.0)
        amt_yi = round(float(drow["amount"]) / 1e8, 2) if drow is not None else round(float(eflow.get("total_amount_wan") or 0.0) / 1e4, 2)
        pct = float(eflow.get("pct_chg") or 0.0)
        etf_main = round(float(eflow.get("main_net_wan") or 0.0), 1)
        lead_main = round(float(lflow.get("main_net_wan") or 0.0), 1)
        lead_r0 = round(float(lflow.get("r0_net_wan") or 0.0), 1)

        sh_info = share_delta_map.get(d)
        shares_yi = sh_info[0] if sh_info else None
        share_chg_yi = sh_info[1] if sh_info else None

        # Objective pattern tag
        if pct < -0.3 and (lead_main > 1500.0 or (share_chg_yi is not None and share_chg_yi > 0.3)):
            pattern = "越跌越买"
        elif pct > 0.5 and lead_main > 2000.0:
            pattern = "量价齐升"
        elif pct > 0.5 and (lead_main < -2000.0 or (share_chg_yi is not None and share_chg_yi < -0.3)):
            pattern = "越涨越赎/背离"
        elif pct < -0.5 and lead_main < -2000.0:
            pattern = "放量砸盘"
        elif abs(pct) <= 0.5:
            pattern = "缩量震荡"
        else:
            pattern = "换手整理"

        rows.append(
            {
                "date": d,
                "close": round(close, 4),
                "pct_chg": round(pct, 2),
                "amount_yi": amt_yi,
                "etf_main_net_wan": etf_main,
                "leaders_main_net_wan": lead_main,
                "leaders_r0_net_wan": lead_r0,
                "shares_yi": shares_yi,
                "share_chg_yi": share_chg_yi,
                "pattern": pattern,
            }
        )

    cum_leaders_main = round(sum(r["leaders_main_net_wan"] for r in rows), 1)
    cum_etf_main = round(sum(r["etf_main_net_wan"] for r in rows), 1)
    dip_buy_days = sum(1 for r in rows if r["pattern"] == "越跌越买")

    return {
        "code": code,
        "days": len(rows),
        "constituent_count": len(leaders_codes),
        "cum_leaders_main_net_wan": cum_leaders_main,
        "cum_etf_main_net_wan": cum_etf_main,
        "dip_buy_days": dip_buy_days,
        "rows": rows,
    }
