"""Post-close incremental recorder for 1m/5m bars, daily OHLCV, and live ETF shares."""

from __future__ import annotations

import datetime as dt
import logging
from typing import Dict, Any

import pandas as pd

from etf_t.config import DEFAULT_ETF_UNIVERSE, SHARES_DIR
from etf_t.data.fetcher import (
    fetch_all_daily,
    fetch_all_intraday,
    fetch_etf_shares_history,
    fetch_realtime_quotes,
)

logger = logging.getLogger(__name__)


def record_daily_snapshot(include_1m: bool = True) -> Dict[str, Any]:
    """Run after market close (~15:10 CST) to persist daily, 5m, 1m bars and ETF fund shares."""
    codes = [m.code for m in DEFAULT_ETF_UNIVERSE]
    daily_map = fetch_all_daily(DEFAULT_ETF_UNIVERSE, use_cache=False)
    intraday_5m = fetch_all_intraday(codes, period="5", use_cache=False)
    intraday_1m = fetch_all_intraday(codes, period="1", use_cache=False) if include_1m else {}

    # Also capture today's exact shares via Tencent live snapshot + SSE/SZSE official history
    quotes = fetch_realtime_quotes(codes)
    today_iso = dt.date.today().strftime("%Y-%m-%d")
    live_share_rows = [
        {"date": today_iso, "code": code, "shares": float(q["total_shares"])}
        for code, q in quotes.items()
        if q.get("total_shares")
    ]
    sample_dates = (
        daily_map["510300"]["date"].tolist()
        if "510300" in daily_map
        else [today_iso]
    )
    shares_df = fetch_etf_shares_history(sample_dates, target_codes=codes, use_cache=True, max_days=160)
    if live_share_rows:
        live_df = pd.DataFrame(live_share_rows)
        combined = pd.concat([shares_df, live_df], ignore_index=True)
        combined = combined.drop_duplicates(subset=["date", "code"], keep="last")
        combined = combined.sort_values(["code", "date"]).reset_index(drop=True)
        combined.to_parquet(SHARES_DIR / "etf_shares_daily.parquet", index=False)
        shares_df = combined

    return {
        "recorded_at": dt.datetime.now().isoformat(timespec="seconds"),
        "daily_count": len(daily_map),
        "intraday_5m_count": len(intraday_5m),
        "intraday_1m_count": len(intraday_1m),
        "shares_rows": len(shares_df),
    }
