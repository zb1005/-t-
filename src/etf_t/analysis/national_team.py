"""National Team (中央汇金 / 类平准基金) 5-Dimensional Objective Activity Tracker (Draft V1).

Why 5 dimensions instead of looking at only one metric?
Since CSRC Announcement [2026] No. 5 (effective May 1, 2026), mutual fund semi-annual/annual reports
are no longer required to list top-10 ETF holders by name, so the latest named baseline is the
2025 Annual Report (where Central Huijin Investment + Huijin Asset Management hold 42%–92% of the
15 core wide-base ETFs). To monitor National Team footprints daily and intraday without guessing,
we cross-verify 5 transparent, verifiable objective signals:

  D1. 放量倍数 & 广度 (Volume Ratio vs 20d Avg & Breadth across 15 Huijin Core ETFs)
      - Intraday adjusts by time-of-day cumulative turnover fraction so 10:30 can be compared fairly
        against a full-day 20d baseline; post-close uses full-day turnover / 20d average turnover.
  D2. 尾盘30m / 末5m 突袭占比 (Tail-End 14:30-15:00 & 14:55-15:00 Surge vs 15d Median Normal)
      - National Team stabilization orders frequently cluster in the last 30m/45m of trading.
  D3. 同指数对照差值 (Huijin Vehicle vs Non-Huijin Control Group on the Same Index)
      - Specifically compares 588080 (科创50ETF易方达, Huijin 42%) vs 588000 (科创50ETF华夏, 0% top-10).
        If 588080 spikes in tail-30m / volume while 588000 stays normal on the exact same index,
        passive index tracking or retail noise is ruled out!
  D4. 交易所官方份额 & 估算净申赎 (SSE Official Daily Shares + Archived SZSE Shares, T-1 Confirmed)
      - Explicitly stamps the confirmed share date (since day-T official shares publish T evening / T+1 morning)
        so yesterday's shares are NEVER misrepresented as today's live inflow.
      - Tracks 1d, 5d, and 20d estimated net creation/redemption (Δshares × price).
  D5. 期指交叉验证 (CFFEX CITIC Futures Seat IH/IF/IC/IM Net Short)
      - Spot ETF net creation + CITIC futures net-short reduction = dual-end bullish/support resonance.
      - Spot ETF net redemption + CITIC net-short surge = institutional hedging / cooling pressure.

All thresholds and weights are transparently exposed in `ALGORITHM_SPEC` for user review & tuning.
"""

from __future__ import annotations

import datetime as dt
import math
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from etf_t.config import HUIJIN_CORE_ETFS, HuijinETFMeta
from etf_t.data.fetcher import (
    fetch_cffex_citic_history,
    fetch_daily_etf,
    fetch_etf_shares_history,
    fetch_intraday_bars,
    fetch_realtime_quotes,
)


# Explicitly documented V1 algorithm parameters so user can review & adjust easily
ALGORITHM_SPEC: Dict[str, Any] = {
    "version": "v1.0-draft",
    "status": "待用户确认",
    "core_etf_count": len([m for m in HUIJIN_CORE_ETFS if not m.is_control]),
    "control_etf_count": len([m for m in HUIJIN_CORE_ETFS if m.is_control]),
    "weights": {
        "volume_ratio": 30,       # D1: 核心宽基整体/个券放量倍数
        "tail_surge": 25,         # D2: 尾盘30m/末5m相对自身常态突袭
        "control_divergence": 15, # D3: 汇金重仓品种 vs 非汇金同指数对照组差值(如588080 vs 588000)
        "share_flow": 20,         # D4: 交易所已确认份额净申赎(1d/5d)
        "futures_confirm": 10,    # D5: 中金所中信期货席位净空头变动方向验证
    },
    "thresholds": {
        "vol_spike_ratio": 1.8,        # 单只放量 >= 1.8x 20日均额
        "tail30_min_pct": 25.0,        # 尾盘30m占比 >= 25% 且 >= 常态1.8倍
        "tail30_norm_mult": 1.8,
        "tail5_min_pct": 10.0,         # 末5m占比 >= 10% 且 >= 常态2.5倍
        "tail5_norm_mult": 2.5,
        "control_tail_spread": 12.0,   # 588080尾盘占比 - 588000尾盘占比 >= 12个百分点
        "score_levels": {
            "强异动": 70,
            "疑似出手": 50,
            "留意异动": 30,
            "平静": 0,
        },
    },
}


def _intraday_elapsed_fraction(update_time: str) -> float:
    """Estimate fraction of trading day elapsed (0.08..1.0) for fair intraday volume projection."""
    try:
        t_part = str(update_time).split(" ")[-1]
        hh, mm = int(t_part[:2]), int(t_part[3:5])
        mins = hh * 60 + mm
        if mins >= 15 * 60:
            return 1.0
        if mins <= 9 * 60 + 30:
            return 0.08
        if mins <= 11 * 60 + 30:
            elapsed = mins - (9 * 60 + 30)
        elif mins < 13 * 60:
            elapsed = 120
        else:
            elapsed = 120 + (mins - 13 * 60)
        return max(0.08, min(1.0, elapsed / 240.0))
    except Exception:
        return 1.0


def _compute_tail_metrics(m5: pd.DataFrame, target_day: str) -> Dict[str, Any]:
    """Compute tail-30m (14:30-15:00), tail-45m (14:15-15:00), and last-5m (14:55-15:00) share vs 15d median."""
    if m5 is None or m5.empty:
        return {
            "tail30_pct": 0.0,
            "tail30_norm_pct": 15.0,
            "tail30_mult": 0.0,
            "tail45_amt_yi": 0.0,
            "tail5_pct": 0.0,
            "tail5_norm_pct": 3.5,
            "tail5_mult": 0.0,
            "tail_is_abnormal": False,
        }

    today_df = m5[m5["day"] == target_day]
    if today_df.empty:
        latest_day = str(m5["day"].iloc[-1])
        today_df = m5[m5["day"] == latest_day]
        target_day = latest_day

    tot_amt = float(today_df["amount"].sum())
    hhmm = today_df["datetime"].astype(str).str.slice(11, 16)
    tail30_amt = float(today_df.loc[hhmm >= "14:35", "amount"].sum())
    tail45_amt = float(today_df.loc[hhmm >= "14:20", "amount"].sum())
    tail5_amt = float(today_df.loc[hhmm >= "14:55", "amount"].sum())

    tail30_pct = (tail30_amt / tot_amt * 100.0) if tot_amt > 0 else 0.0
    tail5_pct = (tail5_amt / tot_amt * 100.0) if tot_amt > 0 else 0.0

    # Historical median normal tail shares over prior 15 trading days
    hist_df = m5[m5["day"] < target_day]
    hist_t30: List[float] = []
    hist_t5: List[float] = []
    for _, g in list(hist_df.groupby("day"))[-15:]:
        gtot = float(g["amount"].sum())
        if gtot <= 0:
            continue
        ghhmm = g["datetime"].astype(str).str.slice(11, 16)
        hist_t30.append(float(g.loc[ghhmm >= "14:35", "amount"].sum()) / gtot * 100.0)
        hist_t5.append(float(g.loc[ghhmm >= "14:55", "amount"].sum()) / gtot * 100.0)

    norm30 = float(np.median(hist_t30)) if hist_t30 else 15.0
    norm5 = float(np.median(hist_t5)) if hist_t5 else 3.5
    mult30 = tail30_pct / max(norm30, 3.0)
    mult5 = tail5_pct / max(norm5, 1.0)

    th = ALGORITHM_SPEC["thresholds"]
    abnormal = (
        (tail30_pct >= th["tail30_min_pct"] and mult30 >= th["tail30_norm_mult"])
        or (tail5_pct >= th["tail5_min_pct"] and mult5 >= th["tail5_norm_mult"])
    )

    return {
        "tail30_pct": round(tail30_pct, 1),
        "tail30_norm_pct": round(norm30, 1),
        "tail30_mult": round(mult30, 2),
        "tail45_amt_yi": round(tail45_amt / 1e8, 2),
        "tail5_pct": round(tail5_pct, 1),
        "tail5_norm_pct": round(norm5, 1),
        "tail5_mult": round(mult5, 2),
        "tail_is_abnormal": bool(abnormal),
    }


def _compute_share_flow_for_code(
    code: str,
    shares_df: pd.DataFrame,
    price: float,
    rt_shares: Optional[float],
) -> Dict[str, Any]:
    """Compute confirmed 1d / 5d / 20d share delta and estimated RMB net flow (亿元)."""
    sub = shares_df[shares_df["code"] == code].sort_values("date") if not shares_df.empty else pd.DataFrame()
    if sub.empty:
        return {
            "latest_share_date": None,
            "total_shares_yi": round(rt_shares / 1e8, 2) if rt_shares else None,
            "chg_1d_yi_shares": None,
            "flow_1d_yi": None,
            "flow_5d_yi": None,
            "flow_20d_yi": None,
        }

    # Drop duplicate flat carry-over on today if official shares haven't refreshed yet
    # (e.g., if the last row has the exact same shares as prior row AND is today before settlement,
    #  keep the actual last changed official SSE record or clearly report latest official date)
    dates = sub["date"].astype(str).tolist()
    vals = sub["shares"].astype(float).tolist()
    if len(vals) >= 2 and abs(vals[-1] - vals[-2]) < 1.0 and dates[-1] == dt.date.today().isoformat():
        dates = dates[:-1]
        vals = vals[:-1]

    latest_date = dates[-1]
    cur = vals[-1]
    d1 = (cur - vals[-2]) if len(vals) >= 2 else None
    d5 = (cur - vals[-6]) if len(vals) >= 6 else (cur - vals[0] if len(vals) >= 2 else None)
    d20 = (cur - vals[-21]) if len(vals) >= 21 else (cur - vals[0] if len(vals) >= 2 else None)

    return {
        "latest_share_date": latest_date,
        "total_shares_yi": round(cur / 1e8, 2),
        "chg_1d_yi_shares": round(d1 / 1e8, 2) if d1 is not None else None,
        "flow_1d_yi": round(d1 * price / 1e8, 2) if (d1 is not None and price > 0) else None,
        "flow_5d_yi": round(d5 * price / 1e8, 2) if (d5 is not None and price > 0) else None,
        "flow_20d_yi": round(d20 * price / 1e8, 2) if (d20 is not None and price > 0) else None,
    }


def analyze_national_team(use_cache: bool = True) -> Dict[str, Any]:
    """Run full 5-dimensional National Team (Central Huijin) objective activity analysis."""
    codes = [m.code for m in HUIJIN_CORE_ETFS]
    quotes = fetch_realtime_quotes(codes)

    # Determine latest trading day from quotes
    sample_ts = next((str(q.get("update_time", "")) for q in quotes.values() if q.get("update_time")), "")
    today_iso = sample_ts[:10] if len(sample_ts) >= 10 and sample_ts[:4].isdigit() else dt.date.today().isoformat()
    elapsed_frac = _intraday_elapsed_fraction(sample_ts)
    is_post_close = elapsed_frac >= 0.99

    # Fetch daily & 5m bars concurrently for all 16 Huijin monitor ETFs
    daily_map: Dict[str, pd.DataFrame] = {}
    m5_map: Dict[str, pd.DataFrame] = {}
    start_daily = (dt.date.today() - dt.timedelta(days=70)).isoformat()

    with ThreadPoolExecutor(max_workers=6) as pool:
        f_daily = {pool.submit(fetch_daily_etf, c, start_daily, None, use_cache): c for c in codes}
        f_m5 = {pool.submit(fetch_intraday_bars, c, "5", use_cache, 5.0): c for c in codes}
        for fut in as_completed(f_daily):
            c = f_daily[fut]
            try:
                daily_map[c] = fut.result()
            except Exception:
                daily_map[c] = pd.DataFrame()
        for fut in as_completed(f_m5):
            c = f_m5[fut]
            try:
                m5_map[c] = fut.result()
            except Exception:
                m5_map[c] = pd.DataFrame()

    # Determine trading dates from 510300 daily history + today
    ref_daily = daily_map.get("510300", pd.DataFrame())
    trading_dates = ref_daily["date"].astype(str).tolist() if not ref_daily.empty else []
    if today_iso and (not trading_dates or trading_dates[-1] < today_iso):
        trading_dates.append(today_iso)

    # Fetch SSE official shares + CFFEX CITIC futures
    shares_df = fetch_etf_shares_history(trading_dates[-35:], target_codes=codes, use_cache=use_cache)
    cffex_hist = fetch_cffex_citic_history(trading_dates[-8:], lookback_days=6, use_cache=use_cache)

    etf_rows: List[Dict[str, Any]] = []
    for meta in HUIJIN_CORE_ETFS:
        rt = quotes.get(meta.code, {})
        price = float(rt.get("price", 0.0) or 0.0)
        pct_chg = float(rt.get("pct_chg", 0.0) or 0.0)
        amt_yi = float(rt.get("amount_rmb", 0.0) or 0.0) / 1e8
        prem = rt.get("premium_pct")

        d_df = daily_map.get(meta.code, pd.DataFrame())
        hist_20 = d_df[d_df["date"].astype(str) < today_iso].tail(20) if not d_df.empty else pd.DataFrame()
        avg20_yi = float(hist_20["amount"].mean()) / 1e8 if not hist_20.empty else 0.0
        est_full_amt_yi = amt_yi / elapsed_frac if (not is_post_close and elapsed_frac > 0) else amt_yi
        vol_ratio = (est_full_amt_yi / avg20_yi) if avg20_yi > 0 else 0.0

        tail = _compute_tail_metrics(m5_map.get(meta.code, pd.DataFrame()), today_iso)
        sflow = _compute_share_flow_for_code(meta.code, shares_df, price, rt.get("total_shares"))

        # Classify per-ETF footprint tag
        flags: List[str] = []
        if vol_ratio >= ALGORITHM_SPEC["thresholds"]["vol_spike_ratio"]:
            flags.append(f"放量{vol_ratio:.2f}×")
        if tail["tail_is_abnormal"]:
            flags.append(f"尾盘异动(30m占{tail['tail30_pct']}%)")
        if sflow["flow_1d_yi"] is not None and sflow["flow_1d_yi"] >= 10.0:
            flags.append(f"前日净申购+{sflow['flow_1d_yi']:.1f}亿")
        elif sflow["flow_1d_yi"] is not None and sflow["flow_1d_yi"] <= -10.0:
            flags.append(f"前日净赎回{sflow['flow_1d_yi']:.1f}亿")

        etf_rows.append(
            {
                "code": meta.code,
                "name": meta.name,
                "group": meta.group,
                "exchange": meta.exchange,
                "huijin_ratio_pct": meta.huijin_ratio_pct,
                "is_control": meta.is_control,
                "price": round(price, 4),
                "pct_chg": round(pct_chg, 2),
                "amount_yi": round(amt_yi, 2),
                "avg20_yi": round(avg20_yi, 2),
                "vol_ratio": round(vol_ratio, 2),
                "premium_pct": prem,
                **tail,
                **sflow,
                "flags": flags,
            }
        )

    # Separate Huijin core (15) vs control (588000)
    core_rows = [r for r in etf_rows if not r["is_control"]]
    total_amt_yi = sum(r["amount_yi"] for r in core_rows)
    total_avg20_yi = sum(r["avg20_yi"] for r in core_rows)
    agg_vol_ratio = (total_amt_yi / elapsed_frac / total_avg20_yi) if total_avg20_yi > 0 else 0.0
    vol_spike_cnt = sum(1 for r in core_rows if r["vol_ratio"] >= ALGORITHM_SPEC["thresholds"]["vol_spike_ratio"])
    tail_abn_rows = [r for r in core_rows if r["tail_is_abnormal"]]

    # Weighted return of Huijin core ETFs (by 20d avg turnover)
    w_sum = sum(r["avg20_yi"] for r in core_rows if r["avg20_yi"] > 0)
    weighted_chg = (
        sum(r["pct_chg"] * r["avg20_yi"] for r in core_rows if r["avg20_yi"] > 0) / w_sum
        if w_sum > 0
        else 0.0
    )

    # D3: Huijin vs Non-Huijin same-index control spread (588080 vs 588000)
    r_588080 = next((r for r in etf_rows if r["code"] == "588080"), None)
    r_588000 = next((r for r in etf_rows if r["code"] == "588000"), None)
    control_pair: Dict[str, Any] = {}
    control_score = 0.0
    if r_588080 and r_588000:
        tail_spread = round(r_588080["tail30_pct"] - r_588000["tail30_pct"], 1)
        tail5_spread = round(r_588080["tail5_pct"] - r_588000["tail5_pct"], 1)
        vr_spread = round(r_588080["vol_ratio"] - r_588000["vol_ratio"], 2)
        control_pair = {
            "huijin_code": "588080",
            "huijin_name": r_588080["name"],
            "control_code": "588000",
            "control_name": r_588000["name"],
            "tail30_spread_pct": tail_spread,
            "tail5_spread_pct": tail5_spread,
            "vol_ratio_spread": vr_spread,
            "huijin_tail45_amt_yi": r_588080["tail45_amt_yi"],
            "is_significant": tail_spread >= ALGORITHM_SPEC["thresholds"]["control_tail_spread"],
        }
        if tail_spread >= 20.0:
            control_score = 15.0
        elif tail_spread >= 12.0:
            control_score = 11.0
        elif tail_spread >= 6.0:
            control_score = 5.0

    # D1 Score (0-30): volume ratio & spike breadth
    d1_score = min(20.0, max(0.0, (agg_vol_ratio - 0.85) / 1.15 * 20.0)) + min(10.0, vol_spike_cnt * 3.5)
    # D2 Score (0-25): tail-30m / last-5m surge
    max_tail_mult = max((r["tail30_mult"] for r in core_rows), default=0.0)
    d2_score = min(15.0, len(tail_abn_rows) * 8.0) + min(10.0, max(0.0, (max_tail_mult - 1.3) * 6.0))
    # D4 Score (0-20): confirmed SSE shares flow (1d + 5d)
    confirmed_1d_yi = round(sum(r["flow_1d_yi"] for r in core_rows if r["flow_1d_yi"] is not None), 2)
    confirmed_5d_yi = round(sum(r["flow_5d_yi"] for r in core_rows if r["flow_5d_yi"] is not None), 2)
    confirmed_20d_yi = round(sum(r["flow_20d_yi"] for r in core_rows if r["flow_20d_yi"] is not None), 2)
    latest_share_date = next((r["latest_share_date"] for r in core_rows if r["latest_share_date"]), None)
    d4_score = min(12.0, max(0.0, abs(confirmed_1d_yi) / 100.0 * 12.0)) + min(
        8.0, max(0.0, abs(confirmed_5d_yi) / 250.0 * 8.0)
    )
    # D5 Score (0-10): CFFEX CITIC futures net short delta
    latest_cffex = cffex_hist[-1] if cffex_hist else None
    cffex_5d_chg = (
        int(cffex_hist[-1]["total_net_short"] - cffex_hist[0]["total_net_short"])
        if len(cffex_hist) >= 2
        else None
    )
    d5_score = 0.0
    if latest_cffex and latest_cffex.get("net_short_chg") is not None:
        d5_score = min(10.0, abs(latest_cffex["net_short_chg"]) / 4000.0 * 10.0)

    total_score = int(round(min(100.0, d1_score + d2_score + control_score + d4_score + d5_score)))
    if total_score >= 70:
        level = "强异动"
    elif total_score >= 50:
        level = "疑似出手"
    elif total_score >= 30:
        level = "留意异动"
    else:
        level = "平静"

    # Direction & objective human-readable summary
    direction = "中性观望"
    if (confirmed_5d_yi > 50 and (cffex_5d_chg is None or cffex_5d_chg < 0)) or (
        control_pair.get("is_significant") and r_588080 and r_588080["pct_chg"] < 0
    ):
        direction = "偏多承接 / 局部护盘"
    elif confirmed_5d_yi < -80 and (cffex_5d_chg is not None and cffex_5d_chg > 3000):
        direction = "偏空对冲 / 疑似降温减持"
    elif agg_vol_ratio >= 1.6 and weighted_chg <= -0.5:
        direction = "盘中放量逆势托底"
    elif agg_vol_ratio >= 1.6 and weighted_chg >= 1.2:
        direction = "高位放量（需防次日份额回落）"

    highlights: List[str] = []
    if control_pair.get("is_significant") and r_588080 and r_588000:
        highlights.append(
            f"【对照异动】科创50汇金主力 {r_588080['code']}({r_588080['name']}) 尾盘30m占比 {r_588080['tail30_pct']}%（常态 {r_588080['tail30_norm_pct']}%，尾盘45分钟成交 {r_588080['tail45_amt_yi']:.2f}亿），"
            f"显著高于非汇金同指数对照组 {r_588000['code']} 的 {r_588000['tail30_pct']}%（差值 +{control_pair['tail30_spread_pct']}个百分点）。"
        )
    if tail_abn_rows:
        names = "、".join(f"{r['code']}({r['tail30_pct']}%)" for r in tail_abn_rows[:4])
        highlights.append(f"【尾盘足迹】{len(tail_abn_rows)}只汇金宽基出现尾盘放量异动：{names}。")
    else:
        highlights.append("【成交节奏】沪深300/中证500/中证1000等主流宽基整体缩量，未见全面扫货特征。")
    if latest_share_date:
        highlights.append(
            f"【官方份额（截至 {latest_share_date} 已确认，沪市汇金宽基口径）】"
            f"单日估算净申赎 {confirmed_1d_yi:+.1f}亿，近5日 {confirmed_5d_yi:+.1f}亿，近20日 {confirmed_20d_yi:+.1f}亿。"
            f"（注：{today_iso} 当日官方份额将于盘后清算/次日盘前公布）"
        )
    if latest_cffex:
        chg_str = f"{latest_cffex['net_short_chg']:+d}" if latest_cffex.get("net_short_chg") is not None else "--"
        chg5_str = f"{cffex_5d_chg:+d}" if cffex_5d_chg is not None else "--"
        highlights.append(
            f"【期指交叉验证（{latest_cffex['date']} 中信期货席位）】"
            f"IH/IF/IC/IM 四品种合计净空头 {latest_cffex['total_net_short']:,}手（日变动 {chg_str}手，近{len(cffex_hist)}日变动 {chg5_str}手）。"
        )

    # Group summary table
    group_map: Dict[str, List[Dict[str, Any]]] = {}
    for r in core_rows:
        group_map.setdefault(r["group"], []).append(r)
    groups: List[Dict[str, Any]] = []
    for grp, items in group_map.items():
        g_amt = sum(x["amount_yi"] for x in items)
        g_avg20 = sum(x["avg20_yi"] for x in items)
        g_flow1d = sum(x["flow_1d_yi"] for x in items if x["flow_1d_yi"] is not None)
        g_flow5d = sum(x["flow_5d_yi"] for x in items if x["flow_5d_yi"] is not None)
        g_flow20d = sum(x["flow_20d_yi"] for x in items if x["flow_20d_yi"] is not None)
        groups.append(
            {
                "group": grp,
                "count": len(items),
                "amount_yi": round(g_amt, 2),
                "avg20_yi": round(g_avg20, 2),
                "vol_ratio": round((g_amt / elapsed_frac / g_avg20) if g_avg20 > 0 else 0.0, 2),
                "avg_pct_chg": round(float(np.mean([x["pct_chg"] for x in items])), 2),
                "flow_1d_yi": round(g_flow1d, 2),
                "flow_5d_yi": round(g_flow5d, 2),
                "flow_20d_yi": round(g_flow20d, 2),
            }
        )

    return {
        "as_of": sample_ts or today_iso,
        "trade_date": today_iso,
        "is_post_close": is_post_close,
        "algorithm_spec": ALGORITHM_SPEC,
        "radar": {
            "score": total_score,
            "level": level,
            "direction": direction,
            "sub_scores": {
                "volume_ratio": round(d1_score, 1),
                "tail_surge": round(d2_score, 1),
                "control_divergence": round(control_score, 1),
                "share_flow": round(d4_score, 1),
                "futures_confirm": round(d5_score, 1),
            },
            "agg_vol_ratio": round(agg_vol_ratio, 2),
            "vol_spike_count": vol_spike_cnt,
            "tail_abnormal_count": len(tail_abn_rows),
            "core_amount_yi": round(total_amt_yi, 2),
            "core_avg20_yi": round(total_avg20_yi, 2),
            "weighted_chg_pct": round(weighted_chg, 2),
            "latest_share_date": latest_share_date,
            "confirmed_flow_1d_yi": confirmed_1d_yi,
            "confirmed_flow_5d_yi": confirmed_5d_yi,
            "confirmed_flow_20d_yi": confirmed_20d_yi,
        },
        "control_pair": control_pair,
        "highlights": highlights,
        "groups": groups,
        "etfs": etf_rows,
        "cffex_citic": {
            "latest": latest_cffex,
            "period_net_short_chg": cffex_5d_chg,
            "history": cffex_hist,
        },
    }
