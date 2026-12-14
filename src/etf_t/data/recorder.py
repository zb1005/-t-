"""Streamlined daily post-close objective data archiver (Git-friendly).

Archives ONLY clean, high-value objective data under `archive/`:
1. `archive/shares/etf_shares_history.csv`: SSE official ETF shares (incl. all Shanghai Huijin ETFs)
   plus daily Tencent/SZSE share snapshots for Shenzhen Huijin & watched ETFs so Shenzhen
   share deltas accumulate accurately every single day!
2. `archive/intraday_5m/{date}.csv.gz`: 5-minute OHLCV bars for user's portfolio/watched ETFs +
   Huijin core wide-base ETFs (for tail-30m normality tracking & MACD review).
3. `archive/national_team/{date}.json`: Daily National Team 5D snapshot (volume, tail-30m,
   588080 vs 588000 control spread, official shares, CFFEX CITIC futures net short).
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd

from etf_t.analysis.national_team import analyze_national_team
from etf_t.config import ARCHIVE_DIR, HUIJIN_CORE_ETFS
from etf_t.data.fetcher import (
    fetch_etf_shares_history,
    fetch_intraday_bars,
    fetch_realtime_quotes,
    load_shares_history,
)
from etf_t.data.portfolio import load_portfolio


SHARES_ARCHIVE_CSV = ARCHIVE_DIR / "shares" / "etf_shares_history.csv"
INTRADAY_5M_ARCHIVE_DIR = ARCHIVE_DIR / "intraday_5m"
NT_ARCHIVE_DIR = ARCHIVE_DIR / "national_team"


def record_daily_archive() -> Dict[str, Any]:
    """Run streamlined post-close objective archive."""
    for d in (SHARES_ARCHIVE_CSV.parent, INTRADAY_5M_ARCHIVE_DIR, NT_ARCHIVE_DIR):
        d.mkdir(parents=True, exist_ok=True)

    port = load_portfolio()
    watched_codes = [it["code"] for it in port["items"]]
    huijin_codes = [m.code for m in HUIJIN_CORE_ETFS]
    all_codes = list(dict.fromkeys(watched_codes + huijin_codes))

    # 1. National Team 5D snapshot (also refreshes quotes, SSE shares, CFFEX futures, 5m bars)
    nt_report = analyze_national_team(use_cache=False)
    trade_date = nt_report["trade_date"] or dt.date.today().isoformat()

    nt_path = NT_ARCHIVE_DIR / f"{trade_date}.json"
    nt_path.write_text(json.dumps(nt_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 2. Merge SSE official shares + daily Shenzhen/watched Tencent total_shares snapshot
    existing_shares = load_shares_history()
    quotes = fetch_realtime_quotes(all_codes)

    # Pull recent 5 trading days of SSE official shares for all Shanghai codes in all_codes
    recent_dates = [(dt.date.today() - dt.timedelta(days=k)).isoformat() for k in range(7)]
    sse_df = fetch_etf_shares_history(recent_dates, target_codes=all_codes, use_cache=False, max_days=7)

    # Also capture Shenzhen ETF total_shares from Tencent (reflects T-1 confirmed shares on morning/day T)
    sz_rows: List[Dict[str, Any]] = []
    for code in all_codes:
        if code.startswith(("15", "16")):
            sh = quotes.get(code, {}).get("total_shares")
            if sh and float(sh) > 0:
                sz_rows.append({"date": trade_date, "code": code, "shares": float(sh)})
    sz_df = pd.DataFrame(sz_rows) if sz_rows else pd.DataFrame(columns=["date", "code", "shares"])

    merged_shares = pd.concat([existing_shares, sse_df, sz_df], ignore_index=True)
    merged_shares = (
        merged_shares.dropna(subset=["date", "code", "shares"])
        .drop_duplicates(subset=["date", "code"], keep="last")
        .sort_values(["code", "date"])
        .reset_index(drop=True)
    )
    merged_shares.to_csv(SHARES_ARCHIVE_CSV, index=False)

    # 3. Archive today's 5m intraday bars for watched + Huijin ETFs
    m5_frames: List[pd.DataFrame] = []
    for code in all_codes:
        df = fetch_intraday_bars(code, period="5", use_cache=True, max_cache_age_minutes=30.0)
        if df.empty:
            continue
        sub = df[df["day"] == trade_date].copy()
        if sub.empty:
            continue
        sub.insert(0, "code", code)
        m5_frames.append(sub)

    m5_saved_rows = 0
    m5_path = INTRADAY_5M_ARCHIVE_DIR / f"{trade_date}.csv.gz"
    if m5_frames:
        all_m5 = pd.concat(m5_frames, ignore_index=True)
        all_m5.to_csv(m5_path, index=False, compression="gzip")
        m5_saved_rows = len(all_m5)

    return {
        "trade_date": trade_date,
        "tracked_etfs": len(all_codes),
        "national_team_score": nt_report["radar"]["score"],
        "national_team_level": nt_report["radar"]["level"],
        "shares_rows": len(merged_shares),
        "m5_rows_saved": m5_saved_rows,
        "nt_archive": str(nt_path),
    }
