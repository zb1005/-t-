#!/usr/bin/env python3
"""Seed 2-year historical shares (weekly SSE official + quarterly SZSE official) into archive/shares/.

Run once to populate 2-year Huijin position waterline & group-weight history (2024-12 -> present),
then daily post-close `scripts/record_daily.py` keeps adding every new trading day automatically.
"""

from __future__ import annotations

import datetime as dt
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List

import pandas as pd
import requests

from etf_t.config import ARCHIVE_DIR, HUIJIN_CORE_ETFS
from etf_t.data.fetcher import fetch_daily_etf, fetch_sse_shares_for_date, load_shares_history

SHARES_CSV = ARCHIVE_DIR / "shares" / "etf_shares_history.csv"
SZSE_Q_CSV = ARCHIVE_DIR / "shares" / "szse_quarterly_shares.csv"


def fetch_szse_quarterly_gmbd(code: str) -> List[Dict[str, object]]:
    """Parse Eastmoney FundArchivesDatas gmbd (official quarterly total shares in 亿份) with retry."""
    url = f"https://fundf10.eastmoney.com/FundArchivesDatas.aspx?type=gmbd&code={code}"
    resp = None
    for attempt in range(3):
        try:
            resp = requests.get(
                url,
                headers={"Referer": "https://fundf10.eastmoney.com/", "User-Agent": "Mozilla/5.0"},
                timeout=12,
            )
            if resp.status_code == 200:
                break
        except Exception:
            continue
    if resp is None or resp.status_code != 200:
        return []
    rows = []
    pattern = re.compile(
        r"<tr>\s*<td>(\d{4}-\d{2}-\d{2})</td>\s*<td[^>]*>([^<]*)</td>\s*<td[^>]*>([^<]*)</td>\s*<td[^>]*>([^<]*)</td>",
        re.S,
    )
    for m in pattern.finditer(resp.text):
        d_str = m.group(1)
        if d_str < "2024-06-01":
            continue
        sh_txt = m.group(4).replace(",", "").strip()
        try:
            sh_yi = float(sh_txt)
        except ValueError:
            continue
        if sh_yi > 0:
            rows.append({"date": d_str, "code": code, "shares": sh_yi * 1e8})
    return rows


def main() -> None:
    SHARES_CSV.parent.mkdir(parents=True, exist_ok=True)
    sh_codes = [m.code for m in HUIJIN_CORE_ETFS if m.exchange == "sh"]
    sz_codes = [m.code for m in HUIJIN_CORE_ETFS if m.exchange == "sz"]

    ref = fetch_daily_etf("510300", start_date="2024-12-01", use_cache=True)
    all_dates = sorted(ref["date"].astype(str).unique().tolist())

    by_week: Dict[tuple[int, int], str] = {}
    for d in all_dates:
        y, w, _ = dt.date.fromisoformat(d).isocalendar()
        by_week[(y, w)] = d
    target_dates = sorted(set(by_week.values()) | set(all_dates[-25:]))

    existing = load_shares_history()
    missing = []
    for d in target_dates:
        sub = existing[(existing["date"] == d) & (existing["code"].isin(sh_codes))]
        if len(sub) < int(len(sh_codes) * 0.8):
            missing.append(d)

    print(f"Total 2Y checkpoints: {len(target_dates)}, missing SSE dates to fetch: {len(missing)}")
    new_frames: List[pd.DataFrame] = []
    if missing:
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = {pool.submit(fetch_sse_shares_for_date, d, sh_codes): d for d in missing}
            done_cnt = 0
            for fut in as_completed(futs):
                done_cnt += 1
                df = fut.result()
                if df is not None and not df.empty:
                    new_frames.append(df)
                if done_cnt % 20 == 0 or done_cnt == len(missing):
                    print(f"  SSE fetched {done_cnt}/{len(missing)} dates...")

    # Save SSE immediately so work is never lost
    if new_frames:
        existing = (
            pd.concat([existing] + new_frames, ignore_index=True)
            .dropna(subset=["date", "code", "shares"])
            .drop_duplicates(subset=["date", "code"], keep="last")
            .sort_values(["code", "date"])
            .reset_index(drop=True)
        )
        existing.to_csv(SHARES_CSV, index=False)

    # Fetch exact quarterly SZSE shares for the 5 Shenzhen Huijin ETFs
    sz_rows: List[Dict[str, object]] = []
    for c in sz_codes:
        recs = fetch_szse_quarterly_gmbd(c)
        print(f"  SZSE quarterly gmbd {c}: {len(recs)} checkpoints")
        sz_rows.extend(recs)
    sz_df = pd.DataFrame(sz_rows) if sz_rows else pd.DataFrame(columns=["date", "code", "shares"])
    if not sz_df.empty:
        sz_df = sz_df.drop_duplicates(subset=["date", "code"], keep="last").sort_values(["code", "date"])
        sz_df.to_csv(SZSE_Q_CSV, index=False)

    parts = [existing] + ([sz_df] if not sz_df.empty else [])
    merged = (
        pd.concat(parts, ignore_index=True)
        .dropna(subset=["date", "code", "shares"])
        .drop_duplicates(subset=["date", "code"], keep="last")
        .sort_values(["code", "date"])
        .reset_index(drop=True)
    )
    merged.to_csv(SHARES_CSV, index=False)
    print(f"Saved {len(merged)} total share rows ({merged['date'].min()} -> {merged['date'].max()}) to {SHARES_CSV}")


if __name__ == "__main__":
    main()
