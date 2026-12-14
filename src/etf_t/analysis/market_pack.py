"""Objective whole-market & sector ETF data pack builder for daily pre-market / post-close AI reviews.

Design boundary (strictly enforced):
- This module ONLY fetches and organizes objective market facts (prices, returns, turnover,
  moving averages, MACD values, breadth, National Team 5D metrics, portfolio ETF structure).
- It NEVER makes rigid/mechanical buy/sell verdicts or arbitrary black-box scores to pick
  "Main Uptrend ETFs" — holistic interpretation belongs to the daily AI review combining
  these objective facts with macro/policy/industry catalysts and sentiment cycles.
"""

from __future__ import annotations

import datetime as dt
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional

import pandas as pd

from etf_t.analysis.macd_t import build_macd_workbench, compute_macd_frame
from etf_t.analysis.national_team import analyze_national_team
from etf_t.config import REPRESENTATIVE_SECTOR_ETFS
from etf_t.data.fetcher import (
    fetch_daily_etf,
    fetch_full_etf_catalog,
    fetch_realtime_quotes,
)
from etf_t.data.portfolio import load_portfolio


BENCHMARK_INDICES = [
    ("000001", "上证指数", "sh000001"),
    ("399001", "深证成指", "sz399001"),
    ("399006", "创业板指", "sz399006"),
    ("000688", "科创50", "sh000688"),
    ("000300", "沪深300", "sh000300"),
    ("000852", "中证1000", "sh000852"),
]


def scan_liquid_market_etfs(min_amount_yi: float = 1.0, top_n: int = 30) -> Dict[str, Any]:
    """Scan all A-share equity/cross-border/commodity ETFs objectively by liquidity & daily move."""
    catalog = fetch_full_etf_catalog()
    if catalog.empty:
        codes = [x["code"] for x in REPRESENTATIVE_SECTOR_ETFS]
        type_map = {x["code"]: x["sector"] for x in REPRESENTATIVE_SECTOR_ETFS}
    else:
        codes = catalog["code"].tolist()
        type_map = dict(zip(catalog["code"], catalog["fund_type"]))

    quotes = fetch_realtime_quotes(codes, chunk_size=75)
    rows: List[Dict[str, Any]] = []
    for code, q in quotes.items():
        price = float(q.get("price", 0) or 0)
        amt_yi = float(q.get("amount_rmb", 0) or 0) / 1e8
        if price <= 0 or amt_yi < min_amount_yi:
            continue
        rows.append(
            {
                "code": code,
                "name": q.get("name") or code,
                "fund_type": type_map.get(code, ""),
                "price": round(price, 4),
                "pct_chg": round(float(q.get("pct_chg", 0) or 0), 2),
                "amount_yi": round(amt_yi, 2),
                "vwap_dev_pct": q.get("vwap_dev_pct"),
                "premium_pct": q.get("premium_pct"),
                "shares_yi": round(float(q["total_shares"]) / 1e8, 2) if q.get("total_shares") else None,
            }
        )

    df = pd.DataFrame(rows)
    if df.empty:
        return {"total_liquid": 0, "up_count": 0, "down_count": 0, "top_gainers": [], "top_losers": [], "top_turnover": []}

    up_cnt = int((df["pct_chg"] > 0).sum())
    dn_cnt = int((df["pct_chg"] < 0).sum())
    return {
        "total_liquid": int(len(df)),
        "up_count": up_cnt,
        "down_count": dn_cnt,
        "up_ratio_pct": round(up_cnt / max(len(df), 1) * 100.0, 1),
        "top_gainers": df.sort_values("pct_chg", ascending=False).head(top_n).to_dict(orient="records"),
        "top_losers": df.sort_values("pct_chg", ascending=True).head(min(15, top_n)).to_dict(orient="records"),
        "top_turnover": df.sort_values("amount_yi", ascending=False).head(min(20, top_n)).to_dict(orient="records"),
    }


def scan_sector_trends(use_cache: bool = True) -> List[Dict[str, Any]]:
    """Compute objective 1d/5d/20d returns, MA alignment, and daily MACD across representative sector ETFs."""
    codes = [x["code"] for x in REPRESENTATIVE_SECTOR_ETFS]
    sec_map = {x["code"]: x["sector"] for x in REPRESENTATIVE_SECTOR_ETFS}
    quotes = fetch_realtime_quotes(codes)
    start_date = (dt.date.today() - dt.timedelta(days=140)).isoformat()

    daily_map: Dict[str, pd.DataFrame] = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {pool.submit(fetch_daily_etf, c, start_date, None, use_cache): c for c in codes}
        for fut in as_completed(futs):
            c = futs[fut]
            try:
                daily_map[c] = fut.result()
            except Exception:
                daily_map[c] = pd.DataFrame()

    rows: List[Dict[str, Any]] = []
    for meta in REPRESENTATIVE_SECTOR_ETFS:
        code = meta["code"]
        q = quotes.get(code, {})
        price = float(q.get("price", 0) or 0)
        d = daily_map.get(code, pd.DataFrame())
        if d.empty or len(d) < 22 or price <= 0:
            continue

        # Append live close if newer than cached daily
        ts_day = str(q.get("update_time", ""))[:10]
        if len(ts_day) == 10 and ts_day > str(d["date"].iloc[-1]):
            d = pd.concat(
                [
                    d,
                    pd.DataFrame(
                        [
                            {
                                "date": ts_day,
                                "open": float(q.get("open") or price),
                                "high": float(q.get("high") or price),
                                "low": float(q.get("low") or price),
                                "close": price,
                                "volume": float(q.get("volume") or 0),
                                "amount": float(q.get("amount_rmb") or 0),
                            }
                        ]
                    ),
                ],
                ignore_index=True,
            )

        ind = compute_macd_frame(d, is_intraday=False)
        closes = ind["close"].astype(float)
        r5 = (closes.iloc[-1] / closes.iloc[-6] - 1.0) * 100.0 if len(closes) >= 6 else 0.0
        r20 = (closes.iloc[-1] / closes.iloc[-21] - 1.0) * 100.0 if len(closes) >= 21 else 0.0
        ma5 = float(ind["ma5"].iloc[-1])
        ma10 = float(ind["ma10"].iloc[-1])
        ma20 = float(ind["ma20"].iloc[-1])
        ma60 = float(closes.tail(60).mean()) if len(closes) >= 60 else ma20
        avg20_amt = float(ind["amount"].iloc[:-1].tail(20).mean()) / 1e8 if len(ind) > 5 else 0.0
        amt_today = float(q.get("amount_rmb", 0) or 0) / 1e8

        ma_stack = f"{int(price > ma5)}{int(ma5 > ma10)}{int(ma10 > ma20)}{int(ma20 > ma60)}"
        rows.append(
            {
                "code": code,
                "name": q.get("name") or meta["name"],
                "sector": sec_map.get(code, ""),
                "price": round(price, 4),
                "pct_1d": round(float(q.get("pct_chg", 0) or 0), 2),
                "pct_5d": round(r5, 2),
                "pct_20d": round(r20, 2),
                "amount_yi": round(amt_today, 2),
                "vol_ratio_20d": round(amt_today / avg20_amt, 2) if avg20_amt > 0 else 0.0,
                "ma_stack": ma_stack,
                "ma5": round(ma5, 4),
                "ma10": round(ma10, 4),
                "ma20": round(ma20, 4),
                "dif": round(float(ind["dif"].iloc[-1]), 5),
                "macd": round(float(ind["macd"].iloc[-1]), 5),
            }
        )

    rows.sort(key=lambda x: x["pct_20d"], reverse=True)
    return rows


def build_daily_review_pack(include_full_market: bool = True, use_cache: bool = True) -> Dict[str, Any]:
    """Assemble the complete objective data pack for AI pre-market / post-close market review."""
    # 1. Major A-share indices
    idx_syms = [s for _, _, s in BENCHMARK_INDICES]
    idx_quotes = fetch_realtime_quotes(idx_syms)
    indices = []
    for code, name, sym in BENCHMARK_INDICES:
        q = idx_quotes.get(sym, {})
        indices.append(
            {
                "code": code,
                "name": name,
                "price": q.get("price"),
                "pct_chg": q.get("pct_chg"),
                "amount_yi": round(float(q.get("amount_rmb", 0) or 0) / 1e8, 1),
            }
        )

    # 2. National Team (Central Huijin) 5D report
    national_team = analyze_national_team(use_cache=use_cache)

    # 3. Representative sector trends
    sector_trends = scan_sector_trends(use_cache=use_cache)

    # 4. Full-market liquid ETF movers (optional for fast mode)
    full_market = scan_liquid_market_etfs(min_amount_yi=1.0, top_n=25) if include_full_market else None

    # 5. Deep structure for every ETF in user's portfolio / watchlist
    port = load_portfolio()
    watched_reports = []
    for item in port["items"]:
        wb = build_macd_workbench(item["code"], timeframe="5m", use_cache=use_cache)
        # Keep compact summary without huge chart arrays for JSON review pack
        watched_reports.append(
            {
                "code": wb["code"],
                "name": wb["name"],
                "quote": wb["quote"],
                "position": wb["position"],
                "capability": wb["capability"],
                "mtf_macd": wb["mtf_macd"],
                "key_levels": wb["key_levels"],
                "trend_guard": wb["trend_guard"],
                "iopv_warning": wb["iopv_warning"],
                "leaders": wb["leaders"],
                "recent_markers": wb["chart"]["markers"][-5:],
            }
        )

    return {
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "trade_date": national_team["trade_date"],
        "indices": indices,
        "national_team": national_team,
        "sector_trends": sector_trends,
        "full_market": full_market,
        "portfolio_account": port["account"],
        "watched_etfs": watched_reports,
    }
