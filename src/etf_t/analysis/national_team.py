"""National Team (中央汇金 / 类平准基金) 5-Dimensional Tracker + Total-Position Weight Shift Engine.

Tracks BOTH:
1. Short-term / intraday footprints (5D Radar):
   - D1 Volume Ratio vs 20d avg (intraday elapsed-time adjusted)
   - D2 Tail-30m / Last-5m surge vs 15d median normal
   - D3 Same-index Huijin vs Non-Huijin Control Spread (588080 vs 588000)
   - D4 Official Exchange ETF Share Creation/Redemption (strictly dated T-1 confirmed)
   - D5 CFFEX CITIC Futures Seat IH/IF/IC/IM Net Short Confirmation
2. Portfolio Position Waterline & Weight-of-Total-Position Shifts (`position_structure`):
   - Anchored to exact audited 2025 Annual Report (§9.2) Huijin share counts across the 15 core wide-base ETFs.
   - Computes:
       * Total Position Waterline (纯份额总仓位水位%, 2025-12-31 = 100%, stripped of price noise)
       * Hard floor proof: how many ETFs now have total shares BELOW 2025 Huijin holdings (guaranteed minimum trim)
       * Per-ETF & Per-Group share of Huijin's total portfolio (`base_weight_pct` -> `current_weight_pct`, `weight_delta_pct`)
       * 20-day daily trajectory of Total Position Waterline & per-group % weight of total position
3. Ultra-fast live patch (`refresh_national_team_live`) for 2s / 5s real-time polling (~200ms).
"""

from __future__ import annotations

import copy
import datetime as dt
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from etf_t.config import HUIJIN_CORE_ETFS, HUIJIN_ETF_MAP
from etf_t.data.fetcher import (
    fetch_cffex_citic_history,
    fetch_daily_etf,
    fetch_etf_shares_history,
    fetch_intraday_bars,
    fetch_realtime_quotes,
)


ALGORITHM_SPEC: Dict[str, Any] = {
    "version": "v1.1",
    "status": "五维异动 + 总仓位占比变化",
    "core_etf_count": len([m for m in HUIJIN_CORE_ETFS if not m.is_control]),
    "control_etf_count": len([m for m in HUIJIN_CORE_ETFS if m.is_control]),
    "weights": {
        "volume_ratio": 30,
        "tail_surge": 25,
        "control_divergence": 15,
        "share_flow": 20,
        "futures_confirm": 10,
    },
    "thresholds": {
        "vol_spike_ratio": 1.8,
        "tail30_min_pct": 25.0,
        "tail30_norm_mult": 1.8,
        "tail5_min_pct": 10.0,
        "tail5_norm_mult": 2.5,
        "control_tail_spread": 12.0,
        "score_levels": {"强异动": 70, "疑似出手": 50, "留意异动": 30, "平静": 0},
    },
}

GROUP_ORDER = ["沪深300", "上证50", "中证500", "中证1000", "创业板", "科创50", "上证180"]


def _intraday_elapsed_fraction(update_time: str) -> float:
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


def _build_position_structure(
    etf_rows: List[Dict[str, Any]],
    shares_df: pd.DataFrame,
    daily_map: Dict[str, pd.DataFrame],
    trading_dates: List[str],
) -> Dict[str, Any]:
    """Compute Central Huijin's total position waterline & per-group/per-ETF % of total position shifts."""
    core_metas = [m for m in HUIJIN_CORE_ETFS if not m.is_control]
    row_by_code = {r["code"]: r for r in etf_rows}

    base_total_mv_yi = sum(m.base_mv_yi for m in core_metas)
    base_total_shares_yi = sum(m.base_huijin_shares_yi for m in core_metas)

    # Current estimated Huijin shares & MV per ETF
    est_total_mv_yi = 0.0
    est_const_price_mv_yi = 0.0
    below_base_items: List[Dict[str, Any]] = []

    for m in core_metas:
        r = row_by_code[m.code]
        tot_sh_yi = r.get("total_shares_yi")
        if tot_sh_yi is None or tot_sh_yi <= 0:
            tot_sh_yi = m.base_total_shares_yi
        price = float(r.get("price") or m.base_price_2025)

        # Attribution estimate: Huijin share = ratio * total_shares, capped at total_shares
        est_sh_yi = min(tot_sh_yi, round(tot_sh_yi * (m.huijin_ratio_pct / 100.0), 2))
        est_mv = est_sh_yi * price
        est_const_mv = est_sh_yi * m.base_price_2025

        min_trim_yi = max(0.0, round(m.base_huijin_shares_yi - tot_sh_yi, 2))
        below_base = tot_sh_yi < m.base_huijin_shares_yi - 0.05
        if below_base:
            below_base_items.append(
                {
                    "code": m.code,
                    "name": m.name,
                    "group": m.group,
                    "base_huijin_shares_yi": m.base_huijin_shares_yi,
                    "latest_total_shares_yi": round(tot_sh_yi, 2),
                    "min_reduction_yi": min_trim_yi,
                }
            )

        r["base_huijin_shares_yi"] = m.base_huijin_shares_yi
        r["base_mv_yi"] = m.base_mv_yi
        r["est_huijin_shares_yi"] = round(est_sh_yi, 2)
        r["est_mv_yi"] = round(est_mv, 2)
        r["min_reduction_yi"] = min_trim_yi
        r["below_huijin_base"] = below_base
        r["share_retention_pct"] = round((est_sh_yi / m.base_huijin_shares_yi * 100.0) if m.base_huijin_shares_yi > 0 else 0.0, 1)

        est_total_mv_yi += est_mv
        est_const_price_mv_yi += est_const_mv

    # Attach control ETF placeholders
    for r in etf_rows:
        if r["is_control"]:
            r.update(
                {
                    "base_huijin_shares_yi": 0.0,
                    "base_mv_yi": 0.0,
                    "est_huijin_shares_yi": 0.0,
                    "est_mv_yi": 0.0,
                    "min_reduction_yi": 0.0,
                    "below_huijin_base": False,
                    "share_retention_pct": 0.0,
                    "base_weight_pct": 0.0,
                    "current_weight_pct": 0.0,
                    "weight_delta_pct": 0.0,
                }
            )

    # Per-ETF weight of Huijin's total core position (base 2025 vs current)
    for m in core_metas:
        r = row_by_code[m.code]
        bw = (m.base_mv_yi / base_total_mv_yi * 100.0) if base_total_mv_yi > 0 else 0.0
        cw = (r["est_mv_yi"] / est_total_mv_yi * 100.0) if est_total_mv_yi > 0 else 0.0
        r["base_weight_pct"] = round(bw, 2)
        r["current_weight_pct"] = round(cw, 2)
        r["weight_delta_pct"] = round(cw - bw, 2)

    # Build 20d (daily), 1Y (weekly), and 2Y (weekly) history of Huijin total position waterline & group % weights
    price_lut: Dict[str, Dict[str, float]] = {}
    price_sorted_dates: Dict[str, List[str]] = {}
    for m in core_metas:
        df = daily_map.get(m.code, pd.DataFrame())
        if not df.empty:
            pdict = dict(zip(df["date"].astype(str), df["close"].astype(float)))
            price_lut[m.code] = pdict
            price_sorted_dates[m.code] = sorted(pdict.keys())
        else:
            price_lut[m.code] = {}
            price_sorted_dates[m.code] = []

    # Share series per code (sorted (ordinal_day, shares_yi) for exact match or linear interpolation on SZSE quarterly)
    share_exact: Dict[str, Dict[str, float]] = {}
    share_pts: Dict[str, List[tuple[int, float]]] = {}
    if not shares_df.empty:
        for code, g in shares_df.groupby("code"):
            g_sorted = g.sort_values("date")
            emap = dict(zip(g_sorted["date"].astype(str), g_sorted["shares"].astype(float) / 1e8))
            share_exact[str(code)] = emap
            pts = []
            for d_s, sh_yi in emap.items():
                try:
                    pts.append((dt.date.fromisoformat(d_s[:10]).toordinal(), float(sh_yi)))
                except ValueError:
                    continue
            share_pts[str(code)] = sorted(pts, key=lambda x: x[0])

    def _interp_share(code: str, d_iso: str, fallback: float) -> float:
        em = share_exact.get(code, {})
        if d_iso in em:
            return em[d_iso]
        pts = share_pts.get(code, [])
        if not pts:
            return fallback
        try:
            ord_d = dt.date.fromisoformat(d_iso[:10]).toordinal()
        except ValueError:
            return fallback
        if ord_d <= pts[0][0]:
            return pts[0][1]
        if ord_d >= pts[-1][0]:
            return pts[-1][1]
        # Binary search surrounding checkpoints for smooth interpolation
        lo, hi = 0, len(pts) - 1
        while lo + 1 < hi:
            mid = (lo + hi) // 2
            if pts[mid][0] <= ord_d:
                lo = mid
            else:
                hi = mid
        x0, y0 = pts[lo]
        x1, y1 = pts[hi]
        if x1 == x0:
            return y0
        return y0 + (y1 - y0) * ((ord_d - x0) / (x1 - x0))

    def _lookup_price(code: str, d_iso: str, fallback: float) -> float:
        pm = price_lut.get(code, {})
        if d_iso in pm:
            return pm[d_iso]
        ds = price_sorted_dates.get(code, [])
        if not ds:
            return fallback
        # Find latest trading day <= d_iso
        lo, hi = 0, len(ds) - 1
        if d_iso < ds[0]:
            return pm[ds[0]]
        if d_iso >= ds[-1]:
            return pm[ds[-1]]
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if ds[mid] <= d_iso:
                lo = mid
            else:
                hi = mid - 1
        return pm[ds[lo]]

    def _build_series(dates_list: List[str]) -> List[Dict[str, Any]]:
        out_series: List[Dict[str, Any]] = []
        prev_const_mv = None
        for d in dates_list:
            grp_mv: Dict[str, float] = {g: 0.0 for g in GROUP_ORDER}
            tot_mv_d = 0.0
            tot_const_d = 0.0
            for m in core_metas:
                r = row_by_code[m.code]
                fb_sh = float(r.get("total_shares_yi") or m.base_total_shares_yi)
                fb_px = float(r.get("price") or m.base_price_2025)
                sh_val = _interp_share(m.code, d, fb_sh)
                px_val = _lookup_price(m.code, d, fb_px)

                est_sh = min(sh_val, sh_val * (m.huijin_ratio_pct / 100.0))
                mv = est_sh * px_val
                const_mv = est_sh * m.base_price_2025
                grp_mv[m.group] = grp_mv.get(m.group, 0.0) + mv
                tot_mv_d += mv
                tot_const_d += const_mv

            level_pct = (tot_const_d / base_total_mv_yi * 100.0) if base_total_mv_yi > 0 else 100.0
            grp_weights = {
                g: round((grp_mv[g] / tot_mv_d * 100.0) if tot_mv_d > 0 else 0.0, 2)
                for g in GROUP_ORDER
            }
            flow_est = round(tot_const_d - prev_const_mv, 1) if prev_const_mv is not None else 0.0
            prev_const_mv = tot_const_d
            hs300_px = round(_lookup_price("510300", d, 4.07), 3)
            out_series.append(
                {
                    "date": d,
                    "position_level_pct": round(level_pct, 2),
                    "est_total_mv_yi": round(tot_mv_d, 1),
                    "est_huijin_flow_yi": flow_est,
                    "hs300_price": hs300_px,
                    "group_weights": grp_weights,
                }
            )
        return out_series

    sse_dates = sorted(
        shares_df[shares_df["code"] == "510300"]["date"].astype(str).unique().tolist()
    ) if not shares_df.empty else []

    # 20d daily series (recent 20 confirmed SSE dates)
    dates_20d = sse_dates[-20:] if len(sse_dates) >= 5 else trading_dates[-20:]
    history_20d = _build_series(dates_20d)

    # Weekly-sampled series for 1Y (~52w) and 2Y (~104w) so charts stay super crisp & fast
    weekly_map: Dict[tuple[int, int], str] = {}
    for d in sse_dates:
        try:
            y, w, _ = dt.date.fromisoformat(d[:10]).isocalendar()
            weekly_map[(y, w)] = d
        except ValueError:
            continue
    weekly_dates = sorted(weekly_map.values())
    if sse_dates and (not weekly_dates or weekly_dates[-1] != sse_dates[-1]):
        weekly_dates.append(sse_dates[-1])

    today_ref = dt.date.fromisoformat(sse_dates[-1][:10]) if sse_dates else dt.date.today()
    cutoff_1y = (today_ref - dt.timedelta(days=366)).isoformat()
    cutoff_2y = (today_ref - dt.timedelta(days=732)).isoformat()
    dates_1y = [d for d in weekly_dates if d >= cutoff_1y]
    dates_2y = [d for d in weekly_dates if d >= cutoff_2y]

    history_1y = _build_series(dates_1y)
    history_2y = _build_series(dates_2y)

    # Group allocation table comparing 2025 base % -> 20d ago % -> current %
    first_hist_gw = history_20d[0]["group_weights"] if history_20d else {}
    group_allocation: List[Dict[str, Any]] = []
    for grp in GROUP_ORDER:
        g_metas = [m for m in core_metas if m.group == grp]
        if not g_metas:
            continue
        g_base_mv = sum(m.base_mv_yi for m in g_metas)
        g_cur_mv = sum(row_by_code[m.code]["est_mv_yi"] for m in g_metas)
        g_const_mv = sum(row_by_code[m.code]["est_huijin_shares_yi"] * m.base_price_2025 for m in g_metas)
        base_w = (g_base_mv / base_total_mv_yi * 100.0) if base_total_mv_yi > 0 else 0.0
        cur_w = (g_cur_mv / est_total_mv_yi * 100.0) if est_total_mv_yi > 0 else 0.0
        w_20d_ago = float(first_hist_gw.get(grp, cur_w))
        group_allocation.append(
            {
                "group": grp,
                "etf_count": len(g_metas),
                "base_mv_yi": round(g_base_mv, 1),
                "current_mv_yi": round(g_cur_mv, 1),
                "base_weight_pct": round(base_w, 2),
                "weight_20d_ago_pct": round(w_20d_ago, 2),
                "current_weight_pct": round(cur_w, 2),
                "weight_delta_vs_base_pct": round(cur_w - base_w, 2),
                "weight_delta_20d_pct": round(cur_w - w_20d_ago, 2),
                "position_level_pct": round((g_const_mv / g_base_mv * 100.0) if g_base_mv > 0 else 0.0, 1),
            }
        )

    total_level_pct = round((est_const_price_mv_yi / base_total_mv_yi * 100.0) if base_total_mv_yi > 0 else 100.0, 2)
    level_20d_ago = history_20d[0]["position_level_pct"] if history_20d else total_level_pct
    level_5d_ago = history_20d[-6]["position_level_pct"] if len(history_20d) >= 6 else level_20d_ago
    level_1y_ago = history_1y[0]["position_level_pct"] if history_1y else total_level_pct

    return {
        "methodology": (
            "以2025年报(2025-12-31)汇金点名持仓为100%基准，沪市采用上交所官方日/周频份额、深市采用定期报告官方季度份额插值+最新日频份额；"
            "总仓位水位采用恒定2025年末价格折算，彻底剔除涨跌幅干扰，并叠加沪深300(510300)走势对照1-2年大周期。"
        ),
        "base_date": "2025-12-31",
        "base_total_shares_yi": round(base_total_shares_yi, 2),
        "base_total_mv_yi": round(base_total_mv_yi, 1),
        "est_current_mv_yi": round(est_total_mv_yi, 1),
        "total_position_level_pct": total_level_pct,
        "level_delta_vs_base_pct": round(total_level_pct - 100.0, 2),
        "level_delta_20d_pct": round(total_level_pct - level_20d_ago, 2),
        "level_delta_5d_pct": round(total_level_pct - level_5d_ago, 2),
        "level_delta_1y_pct": round(total_level_pct - level_1y_ago, 2),
        "below_base_count": len(below_base_items),
        "below_base_items": sorted(below_base_items, key=lambda x: x["min_reduction_yi"], reverse=True),
        "group_allocation": group_allocation,
        "history_20d": history_20d,
        "history_1y": history_1y,
        "history_2y": history_2y,
    }


def analyze_national_team(use_cache: bool = True) -> Dict[str, Any]:
    """Run full 5D National Team radar + total-position weight-shift (20d/1Y/2Y) analysis."""
    codes = [m.code for m in HUIJIN_CORE_ETFS]
    quotes = fetch_realtime_quotes(codes)

    sample_ts = next((str(q.get("update_time", "")) for q in quotes.values() if q.get("update_time")), "")
    today_iso = sample_ts[:10] if len(sample_ts) >= 10 and sample_ts[:4].isdigit() else dt.date.today().isoformat()
    elapsed_frac = _intraday_elapsed_fraction(sample_ts)
    is_post_close = elapsed_frac >= 0.99

    daily_map: Dict[str, pd.DataFrame] = {}
    m5_map: Dict[str, pd.DataFrame] = {}
    start_daily = (dt.date.today() - dt.timedelta(days=760)).isoformat()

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

    ref_daily = daily_map.get("510300", pd.DataFrame())
    trading_dates = ref_daily["date"].astype(str).tolist() if not ref_daily.empty else []
    if today_iso and (not trading_dates or trading_dates[-1] < today_iso):
        trading_dates.append(today_iso)

    eod_dates = trading_dates if is_post_close else [d for d in trading_dates if d < today_iso]
    shares_df = fetch_etf_shares_history(eod_dates[-35:], target_codes=codes, use_cache=use_cache)
    cffex_hist = fetch_cffex_citic_history(eod_dates[-8:], lookback_days=6, use_cache=use_cache)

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

    # Compute Huijin total position waterline & per-group/per-ETF % of total position shifts
    position_structure = _build_position_structure(etf_rows, shares_df, daily_map, trading_dates)

    core_rows = [r for r in etf_rows if not r["is_control"]]
    total_amt_yi = sum(r["amount_yi"] for r in core_rows)
    total_avg20_yi = sum(r["avg20_yi"] for r in core_rows)
    agg_vol_ratio = (total_amt_yi / elapsed_frac / total_avg20_yi) if total_avg20_yi > 0 else 0.0
    vol_spike_cnt = sum(1 for r in core_rows if r["vol_ratio"] >= ALGORITHM_SPEC["thresholds"]["vol_spike_ratio"])
    tail_abn_rows = [r for r in core_rows if r["tail_is_abnormal"]]

    w_sum = sum(r["avg20_yi"] for r in core_rows if r["avg20_yi"] > 0)
    weighted_chg = (
        sum(r["pct_chg"] * r["avg20_yi"] for r in core_rows if r["avg20_yi"] > 0) / w_sum if w_sum > 0 else 0.0
    )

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

    d1_score = min(20.0, max(0.0, (agg_vol_ratio - 0.85) / 1.15 * 20.0)) + min(10.0, vol_spike_cnt * 3.5)
    max_tail_mult = max((r["tail30_mult"] for r in core_rows), default=0.0)
    d2_score = min(15.0, len(tail_abn_rows) * 8.0) + min(10.0, max(0.0, (max_tail_mult - 1.3) * 6.0))
    confirmed_1d_yi = round(sum(r["flow_1d_yi"] for r in core_rows if r["flow_1d_yi"] is not None), 2)
    confirmed_5d_yi = round(sum(r["flow_5d_yi"] for r in core_rows if r["flow_5d_yi"] is not None), 2)
    confirmed_20d_yi = round(sum(r["flow_20d_yi"] for r in core_rows if r["flow_20d_yi"] is not None), 2)
    latest_share_date = next((r["latest_share_date"] for r in core_rows if r["latest_share_date"]), None)
    d4_score = min(12.0, max(0.0, abs(confirmed_1d_yi) / 100.0 * 12.0)) + min(
        8.0, max(0.0, abs(confirmed_5d_yi) / 250.0 * 8.0)
    )
    latest_cffex = cffex_hist[-1] if cffex_hist else None
    cffex_5d_chg = (
        int(cffex_hist[-1]["total_net_short"] - cffex_hist[0]["total_net_short"]) if len(cffex_hist) >= 2 else None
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

    # Build top group-shift highlight
    ga = position_structure["group_allocation"]
    top_up_grp = max(ga, key=lambda x: x["weight_delta_vs_base_pct"], default=None)
    top_dn_grp = min(ga, key=lambda x: x["weight_delta_vs_base_pct"], default=None)

    highlights: List[str] = [
        (
            f"【总仓位水位】相对2025年末基准(100%)，汇金核心宽基估算纯份额仓位水位当前为 "
            f"{position_structure['total_position_level_pct']:.1f}%（近20日 {position_structure['level_delta_20d_pct']:+.2f}pct，"
            f"估算总市值 {position_structure['est_current_mv_yi']:,.1f}亿；其中 {position_structure['below_base_count']} 只宽基总份额已低于年报持仓）。"
        )
    ]
    if top_up_grp and top_dn_grp:
        highlights.append(
            f"【持仓占总仓位切换】较2025年报基准，占总仓位提升最多为「{top_up_grp['group']}」"
            f"({top_up_grp['base_weight_pct']:.1f}%→{top_up_grp['current_weight_pct']:.1f}%, {top_up_grp['weight_delta_vs_base_pct']:+.2f}pct)，"
            f"下降最多为「{top_dn_grp['group']}」({top_dn_grp['base_weight_pct']:.1f}%→{top_dn_grp['current_weight_pct']:.1f}%, {top_dn_grp['weight_delta_vs_base_pct']:+.2f}pct)。"
        )
    if control_pair.get("is_significant") and r_588080 and r_588000:
        highlights.append(
            f"【对照异动】科创50汇金主力 {r_588080['code']} 尾盘30m占比 {r_588080['tail30_pct']}%（常态 {r_588080['tail30_norm_pct']}%），"
            f"显著高于非汇金对照组 {r_588000['code']} 的 {r_588000['tail30_pct']}%（差值 +{control_pair['tail30_spread_pct']}pct）。"
        )
    if latest_share_date:
        highlights.append(
            f"【官方份额（截至 {latest_share_date} 已确认）】沪市汇金宽基单日估算净申赎 {confirmed_1d_yi:+.1f}亿，"
            f"近5日 {confirmed_5d_yi:+.1f}亿，近20日 {confirmed_20d_yi:+.1f}亿。"
        )
    if latest_cffex:
        chg_str = f"{latest_cffex['net_short_chg']:+d}" if latest_cffex.get("net_short_chg") is not None else "--"
        chg5_str = f"{cffex_5d_chg:+d}" if cffex_5d_chg is not None else "--"
        highlights.append(
            f"【期指验证（{latest_cffex['date']} 中信期货）】IH/IF/IC/IM 合计净空头 {latest_cffex['total_net_short']:,}手"
            f"（日变动 {chg_str}手，近{len(cffex_hist)}日 {chg5_str}手）。"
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
        "position_structure": position_structure,
        "control_pair": control_pair,
        "highlights": highlights,
        "etfs": etf_rows,
        "cffex_citic": {
            "latest": latest_cffex,
            "period_net_short_chg": cffex_5d_chg,
            "history": cffex_hist,
        },
    }


def refresh_national_team_live(base_report: Dict[str, Any]) -> Dict[str, Any]:
    """Ultra-fast (~200ms) live quote patch on top of cached base National Team report for 2s/5s polling."""
    report = copy.deepcopy(base_report)
    codes = [r["code"] for r in report.get("etfs", [])]
    quotes = fetch_realtime_quotes(codes)
    if not quotes:
        return report

    sample_ts = next((str(q.get("update_time", "")) for q in quotes.values() if q.get("update_time")), report["as_of"])
    elapsed_frac = _intraday_elapsed_fraction(sample_ts)
    is_post_close = elapsed_frac >= 0.99
    report["as_of"] = sample_ts
    report["is_post_close"] = is_post_close

    est_total_mv = 0.0
    total_amt_yi = 0.0
    total_avg20_yi = 0.0
    for r in report["etfs"]:
        q = quotes.get(r["code"])
        if not q:
            continue
        price = float(q.get("price") or r["price"])
        amt_yi = float(q.get("amount_rmb") or 0.0) / 1e8
        avg20 = float(r.get("avg20_yi") or 0.0)
        est_full = amt_yi / elapsed_frac if (not is_post_close and elapsed_frac > 0) else amt_yi
        vr = (est_full / avg20) if avg20 > 0 else 0.0
        r["price"] = round(price, 4)
        r["pct_chg"] = round(float(q.get("pct_chg") or 0.0), 2)
        r["amount_yi"] = round(amt_yi, 2)
        r["vol_ratio"] = round(vr, 2)
        r["premium_pct"] = q.get("premium_pct")
        if not r["is_control"]:
            r["est_mv_yi"] = round(float(r.get("est_huijin_shares_yi") or 0.0) * price, 2)
            est_total_mv += r["est_mv_yi"]
            total_amt_yi += amt_yi
            total_avg20_yi += avg20

    # Recompute live current % of total position
    ps = report.get("position_structure", {})
    if est_total_mv > 0:
        ps["est_current_mv_yi"] = round(est_total_mv, 1)
        grp_mv: Dict[str, float] = {}
        for r in report["etfs"]:
            if not r["is_control"]:
                cw = r["est_mv_yi"] / est_total_mv * 100.0
                r["current_weight_pct"] = round(cw, 2)
                r["weight_delta_pct"] = round(cw - float(r.get("base_weight_pct") or 0.0), 2)
                grp_mv[r["group"]] = grp_mv.get(r["group"], 0.0) + r["est_mv_yi"]
        for ga in ps.get("group_allocation", []):
            gmv = grp_mv.get(ga["group"], ga["current_mv_yi"])
            cw = gmv / est_total_mv * 100.0
            ga["current_mv_yi"] = round(gmv, 1)
            ga["current_weight_pct"] = round(cw, 2)
            ga["weight_delta_vs_base_pct"] = round(cw - float(ga["base_weight_pct"]), 2)
            ga["weight_delta_20d_pct"] = round(cw - float(ga["weight_20d_ago_pct"]), 2)

    rad = report.get("radar", {})
    rad["core_amount_yi"] = round(total_amt_yi, 2)
    rad["agg_vol_ratio"] = round((total_amt_yi / elapsed_frac / total_avg20_yi) if total_avg20_yi > 0 else 0.0, 2)
    return report
