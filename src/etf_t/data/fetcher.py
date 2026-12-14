"""Resilient multi-source free A-share ETF data fetcher with local Parquet caching.

Sources:
- Daily OHLCV (qfq + exact RMB turnover): Tencent fqkline (qfq) + Sina ETF daily (exact amount),
  with automatic fallback to Sina daily.
- Intraday 1m/5m/15m/30m/60m bars: Sina minute API (~1,970 5m bars = 41+ trading days) +
  Tencent mkline fallback, with incremental Parquet merge so local history grows daily.
- Real-time Quotes + Live VWAP + Live IOPV + Live Premium/Discount + 5-level Orderbook + Shares:
  Tencent qt.gtimg.cn single-shot batch API + Sina hq.sinajs.cn fallback.
- Daily ETF Fund Shares (Creation/Redemption Flow): SSE official scale API (ak.fund_etf_scale_sse)
  + SZSE official daily scale API (ak.fund_scale_daily_szse).
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence

import akshare as ak
import numpy as np
import pandas as pd
import requests

from etf_t.config import (
    DAILY_DIR,
    DEFAULT_ETF_UNIVERSE,
    ETF_MAP,
    ETFMeta,
    INTRADAY_DIR,
    SHARES_DIR,
)

logger = logging.getLogger(__name__)

_HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
}


def _symbol_prefix(code: str) -> str:
    if code in ETF_MAP:
        return ETF_MAP[code].exchange
    return "sh" if code.startswith(("5", "6", "9")) else "sz"


def _full_symbol(code: str) -> str:
    if code.startswith(("sh", "sz")):
        return code
    return f"{_symbol_prefix(code)}{code}"


def _fetch_tencent_qfq_daily(
    full_sym: str, start_date: str = "2021-01-01", end_date: Optional[str] = None
) -> pd.DataFrame:
    """Fetch forward-adjusted daily OHLCV from Tencent in 2-year chunks with retry."""
    if end_date is None:
        end_date = dt.date.today().strftime("%Y-%m-%d")
    start_dt = dt.date.fromisoformat(start_date)
    end_dt = dt.date.fromisoformat(end_date)

    chunks: List[List[str]] = []
    cur_start = start_dt
    session = requests.Session()
    while cur_start <= end_dt:
        cur_end = min(end_dt, cur_start + dt.timedelta(days=720))
        url = (
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
            f"?param={full_sym},day,{cur_start.isoformat()},{cur_end.isoformat()},640,qfq"
        )
        bars = None
        last_exc: Optional[Exception] = None
        for attempt in range(3):
            try:
                resp = session.get(url, headers=_HTTP_HEADERS, timeout=12)
                resp.raise_for_status()
                payload = resp.json()
                node = payload.get("data", {}).get(full_sym, {})
                bars = node.get("qfqday") or node.get("day") or []
                break
            except Exception as exc:
                last_exc = exc
                time.sleep(0.5 * (attempt + 1))
        if bars is None:
            raise RuntimeError(f"Tencent qfq chunk failed after 3 attempts: {last_exc}")
        if bars:
            chunks.extend(bars)
        cur_start = cur_end + dt.timedelta(days=1)

    if not chunks:
        return pd.DataFrame()

    rows = []
    for b in chunks:
        if len(b) < 6:
            continue
        rows.append(
            {
                "date": str(b[0])[:10],
                "open": float(b[1]),
                "close": float(b[2]),
                "high": float(b[3]),
                "low": float(b[4]),
                "volume": float(b[5]) * 100.0,  # Tencent volume is in lots (100 shares)
            }
        )
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df = df.drop_duplicates(subset=["date"]).sort_values("date").reset_index(drop=True)
    df["amount"] = df["close"] * df["volume"]
    return df


def _fetch_sina_daily(full_sym: str, start_date: str = "2021-01-01") -> pd.DataFrame:
    """Fetch unadjusted daily OHLCV + exact RMB turnover from Sina via AKShare."""
    df = ak.fund_etf_hist_sina(symbol=full_sym)
    if df is None or df.empty:
        return pd.DataFrame()
    out = df.copy()
    out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y-%m-%d")
    out = out[out["date"] >= start_date].copy()
    for col in ("open", "high", "low", "close", "volume", "amount"):
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce")
    if "amount" not in out.columns or out["amount"].isna().all():
        out["amount"] = out["close"] * out["volume"]
    out = out[["date", "open", "high", "low", "close", "volume", "amount"]]
    return out.drop_duplicates(subset=["date"]).sort_values("date").reset_index(drop=True)


def _repair_unadjusted_splits(df: pd.DataFrame) -> pd.DataFrame:
    """Detect and forward-adjust unadjusted ETF share splits (overnight open/prev_close outside [0.78, 1.25]).

    In A-shares, even ±20% ChiNext/STAR ETFs cannot open more than 22% below or 25% above prior close;
    any overnight discontinuity beyond this band is a fund share split/consolidation.
    """
    if df is None or len(df) < 2:
        return df
    out = df.sort_values("date").reset_index(drop=True).copy()
    o = out["open"].to_numpy(dtype=float, copy=True)
    h = out["high"].to_numpy(dtype=float, copy=True)
    l = out["low"].to_numpy(dtype=float, copy=True)
    c = out["close"].to_numpy(dtype=float, copy=True)
    v = out["volume"].to_numpy(dtype=float, copy=True)

    adjusted = False
    for i in range(1, len(out)):
        if c[i - 1] <= 0 or o[i] <= 0:
            continue
        ratio = o[i] / c[i - 1]
        if ratio < 0.78 or ratio > 1.25:
            # Forward-adjust all history prior to split index i
            o[:i] *= ratio
            h[:i] *= ratio
            l[:i] *= ratio
            c[:i] *= ratio
            v[:i] /= ratio
            adjusted = True

    if adjusted:
        out["open"] = np.round(o, 4)
        out["high"] = np.round(h, 4)
        out["low"] = np.round(l, 4)
        out["close"] = np.round(c, 4)
        out["volume"] = np.round(v, 2)
    return out


def fetch_daily_etf(
    code: str,
    start_date: str = "2021-01-01",
    end_date: Optional[str] = None,
    use_cache: bool = True,
    max_cache_age_hours: float = 12.0,
) -> pd.DataFrame:
    """Fetch forward-adjusted daily ETF OHLCV + exact RMB turnover, backed by local Parquet cache."""
    cache_path = DAILY_DIR / f"{code}.parquet"
    if use_cache and cache_path.exists():
        age_hours = (time.time() - cache_path.stat().st_mtime) / 3600.0
        if age_hours <= max_cache_age_hours:
            cached = pd.read_parquet(cache_path)
            if not cached.empty:
                repaired = _repair_unadjusted_splits(cached)
                if not repaired["close"].equals(cached["close"]):
                    repaired.to_parquet(cache_path, index=False)
                return repaired[repaired["date"] >= start_date].reset_index(drop=True)

    full_sym = _full_symbol(code)
    qfq_df = pd.DataFrame()
    sina_df = pd.DataFrame()

    try:
        qfq_df = _fetch_tencent_qfq_daily(full_sym, start_date=start_date, end_date=end_date)
    except Exception as exc:
        logger.warning("Tencent qfq daily failed for %s: %s", code, exc)

    try:
        sina_df = _fetch_sina_daily(full_sym, start_date=start_date)
    except Exception as exc:
        logger.warning("Sina daily failed for %s: %s", code, exc)

    if not qfq_df.empty and not sina_df.empty:
        merged = qfq_df.merge(
            sina_df[["date", "amount", "volume"]].rename(
                columns={"amount": "sina_amount", "volume": "sina_volume"}
            ),
            on="date",
            how="left",
        )
        merged["amount"] = merged["sina_amount"].fillna(merged["amount"])
        merged["volume"] = merged["sina_volume"].fillna(merged["volume"])
        df = merged[["date", "open", "high", "low", "close", "volume", "amount"]].copy()
    elif not qfq_df.empty:
        df = qfq_df
    elif not sina_df.empty:
        df = sina_df
    elif cache_path.exists():
        df = pd.read_parquet(cache_path)
    else:
        return pd.DataFrame()

    df = df.dropna(subset=["open", "high", "low", "close"]).sort_values("date").reset_index(drop=True)
    df = _repair_unadjusted_splits(df)
    df.to_parquet(cache_path, index=False)
    return df[df["date"] >= start_date].reset_index(drop=True)


def fetch_all_daily(
    universe: Sequence[ETFMeta] = DEFAULT_ETF_UNIVERSE,
    start_date: str = "2021-01-01",
    use_cache: bool = True,
    max_workers: int = 6,
) -> Dict[str, pd.DataFrame]:
    """Concurrently fetch daily history for all ETFs in the universe."""
    results: Dict[str, pd.DataFrame] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {
            pool.submit(fetch_daily_etf, meta.code, start_date, None, use_cache): meta.code
            for meta in universe
        }
        for fut in as_completed(futs):
            code = futs[fut]
            try:
                df = fut.result()
                if df is not None and not df.empty:
                    results[code] = df
            except Exception as exc:
                logger.warning("Failed daily fetch for %s: %s", code, exc)
    return results


def _fetch_tencent_intraday(full_sym: str, period: str = "5", count: int = 640) -> pd.DataFrame:
    freq_map = {"1": "m1", "5": "m5", "15": "m15", "30": "m30", "60": "m60"}
    freq = freq_map.get(str(period), "m5")
    url = f"https://ifzq.gtimg.cn/appstock/app/kline/mkline?param={full_sym},{freq},,{count}"
    resp = requests.get(url, headers=_HTTP_HEADERS, timeout=8)
    resp.raise_for_status()
    payload = resp.json()
    bars = payload.get("data", {}).get(full_sym, {}).get(freq, [])
    if not bars:
        return pd.DataFrame()
    rows = []
    for b in bars:
        if len(b) < 6:
            continue
        ts_raw = str(b[0])
        if len(ts_raw) >= 12:
            ts_str = f"{ts_raw[:4]}-{ts_raw[4:6]}-{ts_raw[6:8]} {ts_raw[8:10]}:{ts_raw[10:12]}:00"
        else:
            ts_str = ts_raw
        o, c, h, l = float(b[1]), float(b[2]), float(b[3]), float(b[4])
        vol = float(b[5]) * 100.0
        rows.append(
            {
                "datetime": ts_str,
                "day": ts_str[:10],
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "volume": vol,
                "amount": c * vol,
            }
        )
    return pd.DataFrame(rows).sort_values("datetime").reset_index(drop=True)


def _load_archived_intraday(code: str, period: str) -> pd.DataFrame:
    """Load any Git-archived gzipped daily minute bars for `code` from archive/intraday_{period}m/."""
    from etf_t.config import PROJECT_ROOT

    arch_dir = PROJECT_ROOT / "archive" / f"intraday_{period}m"
    if not arch_dir.exists():
        return pd.DataFrame()
    frames: List[pd.DataFrame] = []
    for p in sorted(arch_dir.glob("*.csv.gz")):
        try:
            df = pd.read_csv(p, dtype={"code": str})
            sub = df[df["code"] == code]
            if not sub.empty:
                frames.append(sub[["datetime", "day", "open", "high", "low", "close", "volume", "amount"]])
        except Exception:
            continue
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def fetch_intraday_bars(
    code: str,
    period: str = "5",
    use_cache: bool = True,
    max_cache_age_minutes: float = 30.0,
) -> pd.DataFrame:
    """Fetch intraday minute bars (1m/5m/15m/30m/60m) with Parquet cache + Git archive merge."""
    cache_path = INTRADAY_DIR / f"{code}_{period}m.parquet"
    existing = pd.read_parquet(cache_path) if cache_path.exists() else pd.DataFrame()

    if use_cache and not existing.empty:
        age_mins = (time.time() - cache_path.stat().st_mtime) / 60.0
        if age_mins <= max_cache_age_minutes:
            return existing

    full_sym = _full_symbol(code)
    fresh = pd.DataFrame()

    # For 1m bars, Tencent mkline is significantly faster and more reliable than Sina
    if str(period) == "1":
        try:
            fresh = _fetch_tencent_intraday(full_sym, period="1", count=480)
        except Exception as exc:
            logger.warning("Tencent 1m failed for %s: %s", code, exc)

    if fresh.empty:
        try:
            raw = ak.stock_zh_a_hist_min_sina(symbol=full_sym, period=str(period), adjust="")
            if raw is not None and not raw.empty:
                fresh = pd.DataFrame(
                    {
                        "datetime": pd.to_datetime(raw["day"]).dt.strftime("%Y-%m-%d %H:%M:%S"),
                        "day": pd.to_datetime(raw["day"]).dt.strftime("%Y-%m-%d"),
                        "open": pd.to_numeric(raw["open"], errors="coerce"),
                        "high": pd.to_numeric(raw["high"], errors="coerce"),
                        "low": pd.to_numeric(raw["low"], errors="coerce"),
                        "close": pd.to_numeric(raw["close"], errors="coerce"),
                        "volume": pd.to_numeric(raw["volume"], errors="coerce"),
                        "amount": pd.to_numeric(raw["amount"], errors="coerce")
                        if "amount" in raw.columns
                        else np.nan,
                    }
                )
                fresh["amount"] = fresh["amount"].fillna(fresh["close"] * fresh["volume"])
        except Exception as exc:
            logger.warning("Sina %sm failed for %s: %s", period, code, exc)

    if fresh.empty:
        try:
            fresh = _fetch_tencent_intraday(full_sym, period=period)
        except Exception as exc:
            logger.warning("Tencent %sm failed for %s: %s", period, code, exc)

    archived = _load_archived_intraday(code, str(period))
    parts = [df for df in (archived, existing, fresh) if df is not None and not df.empty]
    if not parts:
        return pd.DataFrame()

    combined = pd.concat(parts, ignore_index=True)
    combined = combined.dropna(subset=["open", "high", "low", "close"])
    combined = combined.drop_duplicates(subset=["datetime"], keep="last")
    combined = combined.sort_values("datetime").reset_index(drop=True)
    combined.to_parquet(cache_path, index=False)
    return combined


def fetch_all_intraday(
    codes: Sequence[str],
    period: str = "5",
    use_cache: bool = True,
    max_workers: int = 5,
) -> Dict[str, pd.DataFrame]:
    """Concurrently fetch intraday bars for multiple ETFs (or leader stocks)."""
    out: Dict[str, pd.DataFrame] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = {
            pool.submit(fetch_intraday_bars, c, period, use_cache): c
            for c in codes
        }
        for fut in as_completed(futs):
            c = futs[fut]
            try:
                df = fut.result()
                if df is not None and not df.empty:
                    out[c] = df
            except Exception as exc:
                logger.warning("Intraday fetch failed for %s: %s", c, exc)
    return out


def fetch_etf_shares_history(
    trading_dates: Sequence[str],
    target_codes: Optional[Iterable[str]] = None,
    use_cache: bool = True,
    max_days: int = 160,
    max_workers: int = 6,
) -> pd.DataFrame:
    """Fetch official daily ETF fund shares from SSE (and SZSE when available) for Share-Flow Alpha.

    Returns DataFrame with columns: ['date', 'code', 'shares'].
    Note: Always shift by +1 trading day in backtests because exchange shares for day T are
    published before open of T+1!
    """
    from etf_t.config import PROJECT_ROOT

    cache_path = SHARES_DIR / "etf_shares_daily.parquet"
    arch_csv = PROJECT_ROOT / "archive" / "shares" / "etf_shares_history.csv"
    parts: List[pd.DataFrame] = []
    if arch_csv.exists():
        try:
            parts.append(pd.read_csv(arch_csv, dtype={"code": str}))
        except Exception:
            pass
    if cache_path.exists():
        try:
            parts.append(pd.read_parquet(cache_path))
        except Exception:
            pass
    if parts:
        existing = pd.concat(parts, ignore_index=True).drop_duplicates(subset=["date", "code"], keep="last")
    else:
        existing = pd.DataFrame(columns=["date", "code", "shares"])

    code_set = set(target_codes) if target_codes is not None else set(ETF_MAP.keys())
    recent_dates = sorted(set(str(d)[:10] for d in trading_dates))[-max_days:]
    existing_dates = set(existing["date"].unique()) if not existing.empty else set()
    missing_dates = [d for d in recent_dates if d not in existing_dates]

    if use_cache and not existing.empty and (not missing_dates or existing["date"].nunique() >= 80):
        return existing[existing["code"].isin(code_set)].sort_values(["code", "date"]).reset_index(drop=True)

    new_frames: List[pd.DataFrame] = []

    def _pull_sse_one(date_iso: str) -> Optional[pd.DataFrame]:
        try:
            resp = requests.get(
                "https://query.sse.com.cn/commonQuery.do",
                params={
                    "isPagination": "true",
                    "pageHelp.pageSize": "10000",
                    "pageHelp.pageNo": "1",
                    "pageHelp.beginPage": "1",
                    "pageHelp.cacheSize": "1",
                    "pageHelp.endPage": "1",
                    "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
                    "STAT_DATE": date_iso,
                },
                headers={
                    "Referer": "https://www.sse.com.cn/",
                    "User-Agent": _HTTP_HEADERS["User-Agent"],
                },
                timeout=6,
            )
            if resp.status_code != 200:
                return None
            rows = resp.json().get("result") or []
            if not rows:
                return None
            picked = []
            for item in rows:
                code = str(item.get("SEC_CODE", "")).strip()
                if code in code_set:
                    vol_wan = item.get("TOT_VOL")
                    try:
                        sh = float(vol_wan) * 10_000.0
                    except (TypeError, ValueError):
                        continue
                    picked.append({"date": date_iso, "code": code, "shares": sh})
            return pd.DataFrame(picked) if picked else None
        except Exception:
            return None

    # Fetch missing SSE daily shares concurrently with bounded workers
    if missing_dates:
        with ThreadPoolExecutor(max_workers=min(max_workers, 6)) as pool:
            futs = [pool.submit(_pull_sse_one, d) for d in missing_dates]
            for fut in as_completed(futs):
                res = fut.result()
                if res is not None and not res.empty:
                    new_frames.append(res)

    if new_frames:
        fresh_all = pd.concat(new_frames, ignore_index=True)
        combined = pd.concat([existing, fresh_all], ignore_index=True)
        combined = combined.dropna(subset=["date", "code", "shares"])
        combined = combined.drop_duplicates(subset=["date", "code"], keep="last")
        combined = combined.sort_values(["code", "date"]).reset_index(drop=True)
        combined.to_parquet(cache_path, index=False)
        existing = combined

    return existing[existing["code"].isin(code_set)].sort_values(["code", "date"]).reset_index(drop=True)


def fetch_realtime_quotes(codes: Sequence[str]) -> Dict[str, Dict[str, object]]:
    """Fetch live real-time quotes in a single batch HTTP request via Tencent qt.gtimg.cn.

    Includes: last price, prev_close, open, high, low, pct_chg, volume, amount_rmb,
    live VWAP, live IOPV, live premium_pct, prev_nav, total_shares, bid1/ask1 & spread_bps.
    """
    unique_codes = list(dict.fromkeys(codes))
    if not unique_codes:
        return {}

    sym_map = {_full_symbol(c): c for c in unique_codes}
    q_param = ",".join(sym_map.keys())
    out: Dict[str, Dict[str, object]] = {}

    def _f(parts: List[str], idx: int, default: float = 0.0) -> float:
        try:
            if idx < len(parts) and parts[idx] not in ("", "--", "---"):
                return float(parts[idx])
        except (ValueError, TypeError):
            pass
        return default

    try:
        resp = requests.get(f"https://qt.gtimg.cn/q={q_param}", headers=_HTTP_HEADERS, timeout=6)
        resp.encoding = "gbk"
        for line in resp.text.strip().splitlines():
            if "=" not in line or '"' not in line:
                continue
            lhs, rhs = line.split("=", 1)
            full_sym = lhs.replace("v_", "").strip()
            code = sym_map.get(full_sym)
            if not code:
                continue
            body = rhs.strip().strip(";").strip('"')
            parts = body.split("~")
            if len(parts) < 40:
                continue
            price = _f(parts, 3)
            prev_close = _f(parts, 4)
            open_p = _f(parts, 5)
            vol_lots = _f(parts, 6)
            bid1 = _f(parts, 9)
            bid1_vol = _f(parts, 10) * 100.0
            ask1 = _f(parts, 19)
            ask1_vol = _f(parts, 20) * 100.0
            high_p = _f(parts, 33)
            low_p = _f(parts, 34)
            amt_wan = _f(parts, 37)
            vwap = _f(parts, 51, default=price)
            total_shares = _f(parts, 72) or _f(parts, 76)
            iopv = _f(parts, 78)
            prem_pct = _f(parts, 77)
            prev_nav = _f(parts, 81)
            if iopv > 0 and price > 0:
                prem_pct = (price / iopv - 1.0) * 100.0
            pct_chg = ((price / prev_close - 1.0) * 100.0) if prev_close > 0 else 0.0
            spread_bps = ((ask1 - bid1) / price * 10_000.0) if (price > 0 and ask1 > 0 and bid1 > 0) else 0.0
            ts_raw = parts[30] if len(parts) > 30 else ""
            ts_fmt = (
                f"{ts_raw[:4]}-{ts_raw[4:6]}-{ts_raw[6:8]} {ts_raw[8:10]}:{ts_raw[10:12]}:{ts_raw[12:14]}"
                if len(ts_raw) >= 14
                else ts_raw
            )
            out[code] = {
                "code": code,
                "name": parts[1],
                "price": price,
                "prev_close": prev_close,
                "open": open_p,
                "high": high_p,
                "low": low_p,
                "pct_chg": round(pct_chg, 2),
                "volume": vol_lots * 100.0,
                "amount_rmb": amt_wan * 10_000.0,
                "vwap": round(vwap, 4),
                "vwap_dev_pct": round(((price / vwap - 1.0) * 100.0) if vwap > 0 else 0.0, 3),
                "iopv": round(iopv, 4) if iopv > 0 else None,
                "premium_pct": round(prem_pct, 3) if iopv > 0 else None,
                "prev_nav": round(prev_nav, 4) if prev_nav > 0 else None,
                "total_shares": total_shares if total_shares > 0 else None,
                "bid1": bid1,
                "bid1_vol": bid1_vol,
                "ask1": ask1,
                "ask1_vol": ask1_vol,
                "spread_bps": round(spread_bps, 2),
                "update_time": ts_fmt,
            }
    except Exception as exc:
        logger.warning("Tencent realtime batch failed: %s; trying Sina fallback.", exc)
        try:
            resp = requests.get(
                f"https://hq.sinajs.cn/list={q_param}",
                headers={**_HTTP_HEADERS, "Referer": "https://finance.sina.com.cn"},
                timeout=6,
            )
            resp.encoding = "gbk"
            for line in resp.text.strip().splitlines():
                if "=" not in line or '"' not in line:
                    continue
                lhs, rhs = line.split("=", 1)
                full_sym = lhs.replace("var hq_str_", "").strip()
                code = sym_map.get(full_sym)
                if not code:
                    continue
                parts = rhs.strip().strip(";").strip('"').split(",")
                if len(parts) < 32:
                    continue
                open_p, prev_close, price = float(parts[1]), float(parts[2]), float(parts[3])
                high_p, low_p = float(parts[4]), float(parts[5])
                bid1, ask1 = float(parts[6]), float(parts[7])
                vol, amt = float(parts[8]), float(parts[9])
                vwap = (amt / vol) if vol > 0 else price
                out[code] = {
                    "code": code,
                    "name": parts[0],
                    "price": price,
                    "prev_close": prev_close,
                    "open": open_p,
                    "high": high_p,
                    "low": low_p,
                    "pct_chg": round(((price / prev_close - 1.0) * 100.0) if prev_close > 0 else 0.0, 2),
                    "volume": vol,
                    "amount_rmb": amt,
                    "vwap": round(vwap, 4),
                    "vwap_dev_pct": round(((price / vwap - 1.0) * 100.0) if vwap > 0 else 0.0, 3),
                    "iopv": None,
                    "premium_pct": None,
                    "prev_nav": None,
                    "total_shares": None,
                    "bid1": bid1,
                    "bid1_vol": float(parts[10]),
                    "ask1": ask1,
                    "ask1_vol": float(parts[20]),
                    "spread_bps": round(((ask1 - bid1) / price * 10_000.0) if price > 0 else 0.0, 2),
                    "update_time": f"{parts[30]} {parts[31]}",
                }
        except Exception as exc2:
            logger.error("Sina realtime fallback also failed: %s", exc2)

    return out
