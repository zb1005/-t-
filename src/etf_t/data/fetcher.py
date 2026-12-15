"""Resilient multi-source free A-share ETF & CFFEX futures data layer with local caching.

Verified reliable sources:
- Real-time batch quotes + VWAP + IOPV + Premium + Shares + Orderbook:
  Tencent `qt.gtimg.cn` (chunked with retry) + Sina `hq.sinajs.cn` fallback.
- Daily OHLCV (qfq + exact RMB turnover):
  Tencent `fqkline` + Sina `fund_etf_hist_sina` + automatic share-split repair.
- Intraday 1m/5m/15m/30m/60m bars:
  Tencent `ifzq.gtimg.cn/mkline` + Sina `stock_zh_a_hist_min_sina` + local Parquet & Git archive merge.
- Official Shanghai ETF daily shares:
  SSE `query.sse.com.cn` + `archive/shares/etf_shares_history.csv`.
- CFFEX Equity Index Futures (IH/IF/IC/IM) CITIC Futures Net Short:
  Direct CFFEX CSV (`http://www.cffex.com.cn/sj/ccpm/YYYYMM/DD/{prod}_1.csv`) + AKShare fallback.
- Full Exchange ETF Catalog:
  Eastmoney `ak.fund_exchange_nav_em()` (24h local cache).
"""

from __future__ import annotations

import datetime as dt
import io
import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, Iterable, List, Optional, Sequence

import akshare as ak
import numpy as np
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from etf_t.config import (
    ARCHIVE_DIR,
    CACHE_DIR,
    DAILY_DIR,
    HUIJIN_ETF_MAP,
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


def _make_session(retries: int = 1, backoff: float = 0.25, trust_env: bool = False) -> requests.Session:
    session = requests.Session()
    session.trust_env = trust_env
    retry = Retry(
        total=retries,
        connect=retries,
        read=retries,
        backoff_factor=backoff,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=20, pool_maxsize=20)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.headers.update(_HTTP_HEADERS)
    return session


# Domestic A-share endpoints break frequently when routed through local Clash/v2ray proxies.
# Default to direct connection (trust_env=False) with automatic fallback to system proxy only if direct fails,
# or honor ETF_T_USE_PROXY=1 for strict corporate firewalls.
_USE_PROXY_FIRST = os.environ.get("ETF_T_USE_PROXY", "").strip().lower() in ("1", "true", "yes")
_DIRECT_SESSION = _make_session(retries=1, backoff=0.25, trust_env=False)
_PROXY_SESSION = _make_session(retries=1, backoff=0.25, trust_env=True)
_SESSION = _PROXY_SESSION if _USE_PROXY_FIRST else _DIRECT_SESSION

_LAST_QUOTES_LOCK = threading.Lock()
_LAST_QUOTES: Dict[str, Dict[str, Any]] = {}


def _has_env_proxy() -> bool:
    return any(
        os.environ.get(k)
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
    )


def _http_get(
    url: str,
    *,
    params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 6.0,
) -> requests.Response:
    """Perform GET using direct connection first for domestic A-share APIs, falling back to system proxy on error."""
    primary = _PROXY_SESSION if _USE_PROXY_FIRST else _DIRECT_SESSION
    secondary = _DIRECT_SESSION if _USE_PROXY_FIRST else _PROXY_SESSION
    try:
        return primary.get(url, params=params, headers=headers, timeout=timeout)
    except requests.RequestException:
        if _USE_PROXY_FIRST or _has_env_proxy():
            return secondary.get(url, params=params, headers=headers, timeout=timeout)
        raise


def symbol_prefix(code: str) -> str:
    if code in HUIJIN_ETF_MAP:
        return HUIJIN_ETF_MAP[code].exchange
    return "sh" if code.startswith(("5", "6", "9")) else "sz"


def full_symbol(code: str) -> str:
    if code.startswith(("sh", "sz")):
        return code
    return f"{symbol_prefix(code)}{code}"


def _repair_unadjusted_splits(df: pd.DataFrame) -> pd.DataFrame:
    """Detect and forward-adjust unadjusted ETF share splits (overnight open/prev_close outside [0.78, 1.25])."""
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


def _fetch_tencent_qfq_daily(
    full_sym: str, start_date: str = "2023-01-01", end_date: Optional[str] = None
) -> pd.DataFrame:
    if end_date is None:
        end_date = dt.date.today().strftime("%Y-%m-%d")
    start_dt = dt.date.fromisoformat(start_date)
    end_dt = dt.date.fromisoformat(end_date)

    chunks: List[List[str]] = []
    cur_start = start_dt
    while cur_start <= end_dt:
        cur_end = min(end_dt, cur_start + dt.timedelta(days=720))
        url = (
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
            f"?param={full_sym},day,{cur_start.isoformat()},{cur_end.isoformat()},640,qfq"
        )
        resp = _http_get(url, timeout=8)
        resp.raise_for_status()
        payload = resp.json()
        node = payload.get("data", {}).get(full_sym, {})
        bars = node.get("qfqday") or node.get("day") or []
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
                "volume": float(b[5]) * 100.0,
            }
        )
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df = df.drop_duplicates(subset=["date"]).sort_values("date").reset_index(drop=True)
    df["amount"] = df["close"] * df["volume"]
    return df


def _fetch_sina_daily(full_sym: str, start_date: str = "2023-01-01") -> pd.DataFrame:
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


def fetch_daily_etf(
    code: str,
    start_date: str = "2024-01-01",
    end_date: Optional[str] = None,
    use_cache: bool = True,
    max_cache_age_hours: float = 12.0,
) -> pd.DataFrame:
    """Fetch forward-adjusted daily ETF OHLCV + exact RMB turnover, backed by Parquet cache."""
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

    fsym = full_symbol(code)
    qfq_df = pd.DataFrame()
    sina_df = pd.DataFrame()

    try:
        qfq_df = _fetch_tencent_qfq_daily(fsym, start_date=start_date, end_date=end_date)
    except Exception as exc:
        logger.debug("Tencent qfq daily failed for %s: %s", code, exc)

    try:
        sina_df = _fetch_sina_daily(fsym, start_date=start_date)
    except Exception as exc:
        logger.debug("Sina daily failed for %s: %s", code, exc)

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


def _fetch_tencent_intraday(full_sym: str, period: str = "5", count: int = 640) -> pd.DataFrame:
    freq_map = {"1": "m1", "5": "m5", "15": "m15", "30": "m30", "60": "m60"}
    freq = freq_map.get(str(period), "m5")
    resp = None
    for scheme in ("http", "https"):
        url = f"{scheme}://ifzq.gtimg.cn/appstock/app/kline/mkline?param={full_sym},{freq},,{count}"
        try:
            r = _http_get(url, timeout=5)
            if r.status_code == 200:
                resp = r
                break
        except Exception:
            continue
    if resp is None:
        return pd.DataFrame()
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


def _fetch_sina_intraday_direct(full_sym: str, period: str = "5", count: int = 480) -> pd.DataFrame:
    """Fetch intraday minute bars directly from Sina JSONP using direct-bypass session (avoids akshare proxy bugs)."""
    if str(period) not in ("5", "15", "30", "60"):
        return pd.DataFrame()
    url = (
        "https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_x=/"
        f"CN_MarketDataService.getKLineData?symbol={full_sym}&scale={period}&ma=no&datalen={count}"
    )
    resp = _http_get(url, headers={"Referer": "https://finance.sina.com.cn"}, timeout=5)
    if resp.status_code != 200:
        return pd.DataFrame()
    txt = resp.text
    m = re.search(r"(\[\{.*\}\])", txt, re.S)
    if not m:
        return pd.DataFrame()
    items = json.loads(m.group(1))
    rows = []
    for it in items:
        d_raw = str(it.get("day") or "")
        if len(d_raw) < 16:
            continue
        ts_str = d_raw if len(d_raw) >= 19 else f"{d_raw}:00"
        o = float(it.get("open") or 0)
        h = float(it.get("high") or 0)
        l = float(it.get("low") or 0)
        c = float(it.get("close") or 0)
        vol = float(it.get("volume") or 0)
        if c <= 0:
            continue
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
    return pd.DataFrame(rows).sort_values("datetime").reset_index(drop=True) if rows else pd.DataFrame()


def _load_archived_intraday(code: str, period: str) -> pd.DataFrame:
    arch_dir = ARCHIVE_DIR / f"intraday_{period}m"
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
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def fetch_intraday_bars(
    code: str,
    period: str = "5",
    use_cache: bool = True,
    max_cache_age_minutes: float = 2.0,
) -> pd.DataFrame:
    """Fetch intraday minute bars (1m/5m/15m/30m/60m) with fast direct failover & Parquet cache."""
    cache_path = INTRADAY_DIR / f"{code}_{period}m.parquet"
    existing = pd.read_parquet(cache_path) if cache_path.exists() else pd.DataFrame()

    if use_cache and not existing.empty:
        age_mins = (time.time() - cache_path.stat().st_mtime) / 60.0
        if age_mins <= max_cache_age_minutes:
            return existing

    fsym = full_symbol(code)
    fresh = pd.DataFrame()

    # 1. Tencent direct HTTP/HTTPS mkline (~0.25s, supports 1/5/15/30/60)
    try:
        fresh = _fetch_tencent_intraday(fsym, period=str(period), count=640)
    except Exception as exc:
        logger.debug("Tencent %sm failed for %s: %s", period, code, exc)

    # 2. Sina direct JSONP (bypassing system proxy, deeper 5m history when cache is shallow)
    if fresh.empty or (str(period) == "5" and len(existing) < 200):
        try:
            sina_direct = _fetch_sina_intraday_direct(fsym, period=str(period), count=480)
            if not sina_direct.empty:
                fresh = pd.concat([sina_direct, fresh], ignore_index=True) if not fresh.empty else sina_direct
        except Exception as exc:
            logger.debug("Sina direct %sm failed for %s: %s", period, code, exc)

    # 3. AkShare Sina fallback only if both direct sources returned empty
    if fresh.empty:
        try:
            raw = ak.stock_zh_a_hist_min_sina(symbol=fsym, period=str(period), adjust="")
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
            logger.debug("AkShare Sina %sm failed for %s: %s", period, code, exc)

    archived = _load_archived_intraday(code, str(period))
    parts = [df for df in (archived, existing, fresh) if df is not None and not df.empty]
    if not parts:
        return pd.DataFrame()

    combined = pd.concat(parts, ignore_index=True)
    combined = combined.dropna(subset=["open", "high", "low", "close"])
    combined = combined.drop_duplicates(subset=["datetime"], keep="last")
    combined = combined.sort_values("datetime").reset_index(drop=True)
    try:
        combined.to_parquet(cache_path, index=False)
    except Exception:
        pass
    return combined


def fetch_realtime_quotes(codes: Sequence[str], chunk_size: int = 70) -> Dict[str, Dict[str, Any]]:
    """Fetch live real-time quotes via Tencent HTTP -> Tencent HTTPS -> Sina HQ -> last-good-quote cache."""
    unique_codes = list(dict.fromkeys(str(c).strip() for c in codes if c))
    if not unique_codes:
        return {}

    out: Dict[str, Dict[str, Any]] = {}

    def _f(parts: List[str], idx: int, default: float = 0.0) -> float:
        try:
            if idx < len(parts) and parts[idx] not in ("", "--", "---"):
                return float(parts[idx])
        except (ValueError, TypeError):
            pass
        return default

    for i in range(0, len(unique_codes), chunk_size):
        chunk = unique_codes[i : i + chunk_size]
        sym_map = {full_symbol(c): c for c in chunk}
        q_param = ",".join(sym_map.keys())
        fetched = False

        # Try Tencent HTTP first (~2x faster & immune to proxy TLS MITM), then Tencent HTTPS
        for scheme in ("http", "https"):
            try:
                resp = _http_get(f"{scheme}://qt.gtimg.cn/q={q_param}", timeout=4.5)
                if resp.status_code != 200:
                    continue
                resp.encoding = "gbk"
                parsed_any = False
                for line in resp.text.strip().splitlines():
                    if "=" not in line or '"' not in line:
                        continue
                    lhs, rhs = line.split("=", 1)
                    fsym = lhs.replace("v_", "").strip()
                    code = sym_map.get(fsym)
                    if not code:
                        continue
                    parts = rhs.strip().strip(";").strip('"').split("~")
                    if len(parts) < 40:
                        continue
                    price = _f(parts, 3)
                    prev_close = _f(parts, 4)
                    open_p = _f(parts, 5)
                    vol_lots = _f(parts, 6)
                    outer_lots = _f(parts, 7)
                    inner_lots = _f(parts, 8)
                    bids = []
                    asks = []
                    for lvl in range(5):
                        bp = _f(parts, 9 + lvl * 2)
                        bv = _f(parts, 10 + lvl * 2) * 100.0
                        ap = _f(parts, 19 + lvl * 2)
                        av = _f(parts, 20 + lvl * 2) * 100.0
                        if bp > 0:
                            bids.append({"price": bp, "vol": bv})
                        if ap > 0:
                            asks.append({"price": ap, "vol": av})
                    bid1 = bids[0]["price"] if bids else 0.0
                    bid1_vol = bids[0]["vol"] if bids else 0.0
                    ask1 = asks[0]["price"] if asks else 0.0
                    ask1_vol = asks[0]["vol"] if asks else 0.0
                    tot_bid5 = sum(x["vol"] for x in bids)
                    tot_ask5 = sum(x["vol"] for x in asks)
                    obi_pct = (
                        ((tot_bid5 - tot_ask5) / (tot_bid5 + tot_ask5) * 100.0)
                        if (tot_bid5 + tot_ask5) > 0
                        else 0.0
                    )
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
                        "outer_vol": outer_lots * 100.0,
                        "inner_vol": inner_lots * 100.0,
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
                        "bids": bids,
                        "asks": asks,
                        "orderbook_imbalance_pct": round(obi_pct, 1),
                        "spread_bps": round(spread_bps, 2),
                        "update_time": ts_fmt,
                        "source": f"tencent_{scheme}",
                    }
                    parsed_any = True
                if parsed_any:
                    fetched = True
                    break
            except Exception as exc:
                logger.debug("Tencent %s realtime chunk failed: %s", scheme, exc)

        if not fetched:
            try:
                resp = _http_get(
                    f"https://hq.sinajs.cn/list={q_param}",
                    headers={"Referer": "https://finance.sina.com.cn"},
                    timeout=5.0,
                )
                resp.encoding = "gbk"
                for line in resp.text.strip().splitlines():
                    if "=" not in line or '"' not in line:
                        continue
                    lhs, rhs = line.split("=", 1)
                    fsym = lhs.replace("var hq_str_", "").strip()
                    code = sym_map.get(fsym)
                    if not code:
                        continue
                    parts = rhs.strip().strip(";").strip('"').split(",")
                    if len(parts) < 32:
                        continue
                    open_p, prev_close, price = _f(parts, 1), _f(parts, 2), _f(parts, 3)
                    high_p, low_p = _f(parts, 4), _f(parts, 5)
                    vol, amt = _f(parts, 8), _f(parts, 9)
                    vwap = (amt / vol) if vol > 0 else price
                    bids, asks = [], []
                    for lvl in range(5):
                        bv = _f(parts, 10 + lvl * 2)
                        bp = _f(parts, 11 + lvl * 2)
                        av = _f(parts, 20 + lvl * 2)
                        ap = _f(parts, 21 + lvl * 2)
                        if bp > 0:
                            bids.append({"price": bp, "vol": bv})
                        if ap > 0:
                            asks.append({"price": ap, "vol": av})
                    bid1 = bids[0]["price"] if bids else _f(parts, 6)
                    bid1_vol = bids[0]["vol"] if bids else _f(parts, 10)
                    ask1 = asks[0]["price"] if asks else _f(parts, 7)
                    ask1_vol = asks[0]["vol"] if asks else _f(parts, 20)
                    tot_bid5 = sum(x["vol"] for x in bids)
                    tot_ask5 = sum(x["vol"] for x in asks)
                    obi_pct = ((tot_bid5 - tot_ask5) / (tot_bid5 + tot_ask5) * 100.0) if (tot_bid5 + tot_ask5) > 0 else 0.0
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
                        "outer_vol": 0.0,
                        "inner_vol": 0.0,
                        "amount_rmb": amt,
                        "vwap": round(vwap, 4),
                        "vwap_dev_pct": round(((price / vwap - 1.0) * 100.0) if vwap > 0 else 0.0, 3),
                        "iopv": None,
                        "premium_pct": None,
                        "prev_nav": None,
                        "total_shares": None,
                        "bid1": bid1,
                        "bid1_vol": bid1_vol,
                        "ask1": ask1,
                        "ask1_vol": ask1_vol,
                        "bids": bids,
                        "asks": asks,
                        "orderbook_imbalance_pct": round(obi_pct, 1),
                        "spread_bps": round(((ask1 - bid1) / price * 10_000.0) if (price > 0 and ask1 > 0 and bid1 > 0) else 0.0, 2),
                        "update_time": f"{parts[30]} {parts[31]}",
                        "source": "sina_hq",
                    }
            except Exception as exc2:
                logger.warning("Both Tencent & Sina realtime failed for chunk: %s", exc2)

    # Update & consult last-good-quote cache so transient single-tick glitches never zero out the UI
    with _LAST_QUOTES_LOCK:
        for k, v in out.items():
            if float(v.get("price") or 0) > 0:
                _LAST_QUOTES[k] = dict(v)
        for c in unique_codes:
            if c not in out and c in _LAST_QUOTES:
                stale = dict(_LAST_QUOTES[c])
                stale["stale"] = True
                out[c] = stale

    return out


def fetch_sse_shares_for_date(date_iso: str, target_codes: Optional[Iterable[str]] = None) -> pd.DataFrame:
    """Fetch official Shanghai Stock Exchange daily ETF share count (in shares) for one date."""
    code_set = set(target_codes) if target_codes is not None else None
    try:
        resp = _http_get(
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
            headers={"Referer": "https://www.sse.com.cn/"},
            timeout=8,
        )
        if resp.status_code != 200:
            return pd.DataFrame(columns=["date", "code", "shares"])
        rows = resp.json().get("result") or []
        picked = []
        for item in rows:
            code = str(item.get("SEC_CODE", "")).strip()
            if code_set is not None and code not in code_set:
                continue
            try:
                sh = float(item.get("TOT_VOL")) * 10_000.0
            except (TypeError, ValueError):
                continue
            picked.append({"date": date_iso, "code": code, "shares": sh})
        return pd.DataFrame(picked) if picked else pd.DataFrame(columns=["date", "code", "shares"])
    except Exception as exc:
        logger.debug("SSE shares query failed for %s: %s", date_iso, exc)
        return pd.DataFrame(columns=["date", "code", "shares"])


def load_shares_history(target_codes: Optional[Iterable[str]] = None) -> pd.DataFrame:
    """Load merged ETF shares history from archive/shares/etf_shares_history.csv and local Parquet cache."""
    arch_csv = ARCHIVE_DIR / "shares" / "etf_shares_history.csv"
    cache_path = SHARES_DIR / "etf_shares_daily.parquet"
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
    if not parts:
        return pd.DataFrame(columns=["date", "code", "shares"])
    df = pd.concat(parts, ignore_index=True)
    df["code"] = df["code"].astype(str).str.zfill(6)
    df["shares"] = pd.to_numeric(df["shares"], errors="coerce")
    df = df.dropna(subset=["date", "code", "shares"]).drop_duplicates(subset=["date", "code"], keep="last")
    if target_codes is not None:
        df = df[df["code"].isin(set(target_codes))]
    return df.sort_values(["code", "date"]).reset_index(drop=True)


def fetch_etf_shares_history(
    trading_dates: Sequence[str],
    target_codes: Optional[Iterable[str]] = None,
    use_cache: bool = True,
    max_days: int = 40,
    max_workers: int = 4,
) -> pd.DataFrame:
    """Incrementally fetch SSE official ETF shares for recent trading dates and merge with local archive."""
    existing = load_shares_history()
    code_set = set(target_codes) if target_codes is not None else set(HUIJIN_ETF_MAP.keys())
    recent_dates = sorted(set(str(d)[:10] for d in trading_dates))[-max_days:]

    # Determine which dates lack coverage for our requested Shanghai codes
    sh_codes = {c for c in code_set if c.startswith(("5", "6"))}
    missing_dates: List[str] = []
    if not use_cache:
        missing_dates = recent_dates
    else:
        for d in recent_dates:
            sub = existing[(existing["date"] == d) & (existing["code"].isin(sh_codes))]
            if len(sub) < max(1, int(len(sh_codes) * 0.7)):
                missing_dates.append(d)

    new_frames: List[pd.DataFrame] = []
    if missing_dates:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futs = [pool.submit(fetch_sse_shares_for_date, d, sh_codes) for d in missing_dates]
            for fut in as_completed(futs):
                res = fut.result()
                if res is not None and not res.empty:
                    new_frames.append(res)

    if new_frames:
        combined = pd.concat([existing] + new_frames, ignore_index=True)
        combined = combined.dropna(subset=["date", "code", "shares"])
        combined = combined.drop_duplicates(subset=["date", "code"], keep="last")
        combined = combined.sort_values(["code", "date"]).reset_index(drop=True)
        combined.to_parquet(SHARES_DIR / "etf_shares_daily.parquet", index=False)
        existing = combined

    return existing[existing["code"].isin(code_set)].sort_values(["code", "date"]).reset_index(drop=True)


def fetch_cffex_citic_day(date_iso: str) -> Optional[Dict[str, Any]]:
    """Fetch CITIC Futures (中信期货) long/short/net_short open interest across IH, IF, IC, IM for one date.

    Directly fetches only the 4 equity index futures CSVs from CFFEX (fast, ~1s total) instead of
    downloading Treasury bond futures. Falls back to `ak.futures_rank_table_cffex` if needed.
    """
    ymd = date_iso.replace("-", "")
    if len(ymd) != 8:
        return None
    ym, dd = ymd[:6], ymd[6:8]

    products = ("IH", "IF", "IC", "IM")
    breakdown: Dict[str, Dict[str, int]] = {}
    any_ok = False
    not_found_count = 0

    for prod in products:
        url = f"http://www.cffex.com.cn/sj/ccpm/{ym}/{dd}/{prod}_1.csv"
        try:
            resp = _http_get(url, timeout=5)
            if resp.status_code == 404:
                not_found_count += 1
                continue
            if resp.status_code != 200 or "html" in resp.text[:120].lower():
                continue
            resp.encoding = "gbk"
            lines = [ln for ln in resp.text.splitlines() if ln.strip()]
            data_lines = [ln for ln in lines if ln.startswith(ymd + ",")]
            if not data_lines:
                continue
            df = pd.read_csv(io.StringIO("\n".join(data_lines)), header=None)
            if df.empty or df.shape[1] < 11:
                continue
            long_mask = df.iloc[:, 6].astype(str).str.contains("中信", na=False)
            short_mask = df.iloc[:, 9].astype(str).str.contains("中信", na=False)
            l_oi = int(pd.to_numeric(df.loc[long_mask].iloc[:, 7], errors="coerce").sum())
            s_oi = int(pd.to_numeric(df.loc[short_mask].iloc[:, 10], errors="coerce").sum())
            breakdown[prod] = {"long": l_oi, "short": s_oi, "net_short": s_oi - l_oi}
            any_ok = True
        except Exception as exc:
            logger.debug("Direct CFFEX CSV failed for %s %s: %s", date_iso, prod, exc)

    if not any_ok and not_found_count == len(products):
        return None

    if not any_ok:
        # Fallback to AkShare
        try:
            df = ak.futures_rank_table_cffex(date=ymd)
            if df is not None and not df.empty:
                for prod in products:
                    sub = df[df["variety"] == prod]
                    l_oi = int(
                        pd.to_numeric(
                            sub[sub["long_party_name"].astype(str).str.contains("中信", na=False)][
                                "long_open_interest"
                            ],
                            errors="coerce",
                        ).sum()
                    )
                    s_oi = int(
                        pd.to_numeric(
                            sub[sub["short_party_name"].astype(str).str.contains("中信", na=False)][
                                "short_open_interest"
                            ],
                            errors="coerce",
                        ).sum()
                    )
                    breakdown[prod] = {"long": l_oi, "short": s_oi, "net_short": s_oi - l_oi}
                    any_ok = True
        except Exception as exc:
            logger.debug("AkShare CFFEX fallback failed for %s: %s", date_iso, exc)

    if not any_ok:
        return None

    for prod in products:
        breakdown.setdefault(prod, {"long": 0, "short": 0, "net_short": 0})
    total_long = sum(v["long"] for v in breakdown.values())
    total_short = sum(v["short"] for v in breakdown.values())
    return {
        "date": f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}",
        "IH": breakdown["IH"],
        "IF": breakdown["IF"],
        "IC": breakdown["IC"],
        "IM": breakdown["IM"],
        "total_long": total_long,
        "total_short": total_short,
        "total_net_short": total_short - total_long,
    }


def fetch_cffex_citic_history(
    trading_dates: Sequence[str],
    lookback_days: int = 6,
    use_cache: bool = True,
) -> List[Dict[str, Any]]:
    """Fetch recent CITIC Futures net-short series with local JSON cache."""
    import json

    cache_path = CACHE_DIR / "cffex_citic_history.json"
    cached_map: Dict[str, Dict[str, Any]] = {}
    if cache_path.exists():
        try:
            for item in json.loads(cache_path.read_text(encoding="utf-8")):
                if isinstance(item, dict) and item.get("date"):
                    cached_map[str(item["date"])] = item
        except Exception:
            pass

    target_dates = sorted(set(str(d)[:10] for d in trading_dates))[-lookback_days:]
    to_fetch = [d for d in target_dates if (not use_cache or d not in cached_map)]

    if to_fetch:
        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = {pool.submit(fetch_cffex_citic_day, d): d for d in to_fetch}
            for fut in as_completed(futs):
                rec = fut.result()
                if rec:
                    cached_map[rec["date"]] = rec
        ordered_all = [cached_map[k] for k in sorted(cached_map.keys())[-30:]]
        cache_path.write_text(json.dumps(ordered_all, ensure_ascii=False, indent=2), encoding="utf-8")

    rows = [cached_map[d] for d in sorted(cached_map.keys()) if d in target_dates or not target_dates][-lookback_days:]
    # Compute day-over-day delta
    for idx, row in enumerate(rows):
        if idx == 0:
            row["net_short_chg"] = None
        else:
            row["net_short_chg"] = int(row["total_net_short"] - rows[idx - 1]["total_net_short"])
    return rows


def fetch_full_etf_catalog(max_cache_age_hours: float = 24.0) -> pd.DataFrame:
    """Fetch full A-share exchange-traded ETF catalog (equity/cross-border/commodity) via Eastmoney NAV table."""
    cache_path = CACHE_DIR / "etf_catalog.parquet"
    if cache_path.exists():
        age_hours = (time.time() - cache_path.stat().st_mtime) / 3600.0
        if age_hours <= max_cache_age_hours:
            try:
                return pd.read_parquet(cache_path)
            except Exception:
                pass
    try:
        nav = ak.fund_exchange_nav_em()
        if nav is None or nav.empty:
            return pd.DataFrame(columns=["code", "name", "fund_type"])
        eq = nav[
            nav["类型"].astype(str).str.contains("股票|跨境|商品", na=False)
            & nav["基金代码"].astype(str).str.match(r"^(51|56|58|15)")
        ].copy()
        out = pd.DataFrame(
            {
                "code": eq["基金代码"].astype(str).str.zfill(6),
                "name": eq["基金简称"].astype(str),
                "fund_type": eq["类型"].astype(str),
            }
        ).drop_duplicates(subset=["code"]).reset_index(drop=True)
        out.to_parquet(cache_path, index=False)
        return out
    except Exception as exc:
        logger.warning("Full ETF catalog fetch failed: %s", exc)
        if cache_path.exists():
            return pd.read_parquet(cache_path)
        return pd.DataFrame(columns=["code", "name", "fund_type"])


def fetch_sina_rt_money_flow(codes: Sequence[str], max_workers: int = 4) -> Dict[str, Dict[str, Any]]:
    """Fetch real-time Level-2 classified money flow from Sina (特大单r0 / 大单r1 / 中单r2 / 小单r3).

    All monetary outputs are in 万元 (10,000 RMB) for readability.
    Main-force net inflow (主力净流入) = (r0_in - r0_out) + (r1_in - r1_out).
    """
    unique_codes = list(dict.fromkeys(str(c).strip() for c in codes if c))
    if not unique_codes:
        return {}

    def _one(code: str) -> tuple[str, Optional[Dict[str, Any]]]:
        fsym = full_symbol(code)
        url = (
            "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
            f"MoneyFlow.ssi_ssfx_flzjtj?daima={fsym}"
        )
        try:
            resp = _http_get(url, headers={"Referer": "https://finance.sina.com.cn"}, timeout=3.5)
            if resp.status_code != 200 or not resp.text.strip().startswith("{"):
                return code, None
            raw = resp.json()
            if not isinstance(raw, dict) or not raw:
                return code, None

            def _num(k: str) -> float:
                try:
                    return float(raw.get(k) or 0.0)
                except (ValueError, TypeError):
                    return 0.0

            r0_in, r0_out, r0 = _num("r0_in"), _num("r0_out"), _num("r0")
            r1_in, r1_out, r1 = _num("r1_in"), _num("r1_out"), _num("r1")
            r2_in, r2_out, r2 = _num("r2_in"), _num("r2_out"), _num("r2")
            r3_in, r3_out, r3 = _num("r3_in"), _num("r3_out"), _num("r3")

            r0_net = r0_in - r0_out
            r1_net = r1_in - r1_out
            r2_net = r2_in - r2_out
            r3_net = r3_in - r3_out
            main_net = r0_net + r1_net
            retail_net = r2_net + r3_net
            total_amt = r0 + r1 + r2 + r3
            net_amt = _num("netamount") or (main_net + retail_net)

            return code, {
                "code": code,
                "name": str(raw.get("name") or code),
                "price": _num("trade"),
                "pct_chg": round(_num("changeratio") * 100.0, 2),
                "r0_net_wan": round(r0_net / 1e4, 1),
                "r1_net_wan": round(r1_net / 1e4, 1),
                "main_net_wan": round(main_net / 1e4, 1),
                "r2_net_wan": round(r2_net / 1e4, 1),
                "r3_net_wan": round(r3_net / 1e4, 1),
                "retail_net_wan": round(retail_net / 1e4, 1),
                "net_amount_wan": round(net_amt / 1e4, 1),
                "total_amount_wan": round(total_amt / 1e4, 1),
                "main_ratio_pct": round((main_net / total_amt * 100.0) if total_amt > 0 else 0.0, 2),
            }
        except Exception as exc:
            logger.debug("Sina RT money flow failed for %s: %s", code, exc)
            return code, None

    out: Dict[str, Dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=min(max_workers, len(unique_codes))) as pool:
        for code, rec in pool.map(_one, unique_codes):
            if rec is not None:
                out[code] = rec
    return out


def fetch_sina_hist_money_flow(
    codes: Sequence[str],
    days: int = 10,
    max_workers: int = 10,
) -> Dict[str, List[Dict[str, Any]]]:
    """Fetch multi-day historical Level-2 classified money flow from Sina (last `days` trading days)."""
    unique_codes = list(dict.fromkeys(str(c).strip() for c in codes if c))
    if not unique_codes:
        return {}

    def _one(code: str) -> tuple[str, List[Dict[str, Any]]]:
        fsym = full_symbol(code)
        url = (
            "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
            f"MoneyFlow.ssl_qsfx_lscjfb?page=1&num={days}&sort=opendate&asc=0&daima={fsym}"
        )
        try:
            resp = _http_get(url, headers={"Referer": "https://finance.sina.com.cn"}, timeout=6)
            if resp.status_code != 200 or not resp.text.strip().startswith("["):
                return code, []
            rows = resp.json()
            parsed = []
            for r in rows:
                if not isinstance(r, dict) or not r.get("opendate"):
                    continue
                r0n = float(r.get("r0_net") or 0.0)
                r1n = float(r.get("r1_net") or 0.0)
                r2n = float(r.get("r2_net") or 0.0)
                r3n = float(r.get("r3_net") or 0.0)
                tot = sum(float(r.get(k) or 0.0) for k in ("r0", "r1", "r2", "r3"))
                parsed.append(
                    {
                        "date": str(r["opendate"])[:10],
                        "close": float(r.get("trade") or 0.0),
                        "pct_chg": round(float(r.get("changeratio") or 0.0) * 100.0, 2),
                        "r0_net_wan": round(r0n / 1e4, 1),
                        "r1_net_wan": round(r1n / 1e4, 1),
                        "main_net_wan": round((r0n + r1n) / 1e4, 1),
                        "retail_net_wan": round((r2n + r3n) / 1e4, 1),
                        "net_amount_wan": round(float(r.get("netamount") or 0.0) / 1e4, 1),
                        "total_amount_wan": round(tot / 1e4, 1),
                    }
                )
            parsed.sort(key=lambda x: x["date"])
            return code, parsed
        except Exception as exc:
            logger.debug("Sina hist money flow failed for %s: %s", code, exc)
            return code, []

    out: Dict[str, List[Dict[str, Any]]] = {}
    with ThreadPoolExecutor(max_workers=min(max_workers, len(unique_codes))) as pool:
        for code, recs in pool.map(_one, unique_codes):
            out[code] = recs
    return out


def run_source_diagnostics() -> Dict[str, Any]:
    """Concurrently probe all upstream A-share free endpoints and report exact latency/status."""
    checks = [
        ("tencent_http", "腾讯实时行情(HTTP直连)", "http://qt.gtimg.cn/q=sz159558", {}),
        ("tencent_https", "腾讯实时行情(HTTPS备源)", "https://qt.gtimg.cn/q=sz159558", {}),
        ("sina_hq", "新浪实时行情(备源)", "https://hq.sinajs.cn/list=sz159558", {"Referer": "https://finance.sina.com.cn"}),
        (
            "sina_l2_flow",
            "新浪Level-2资金流",
            "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssi_ssfx_flzjtj?daima=sz159558",
            {"Referer": "https://finance.sina.com.cn"},
        ),
        (
            "tencent_kline",
            "腾讯分钟K线",
            "http://ifzq.gtimg.cn/appstock/app/kline/mkline?param=sz159558,m5,,5",
            {},
        ),
        (
            "sse_shares",
            "上交所官方份额",
            "https://query.sse.com.cn/commonQuery.do?sqlId=COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L&pageHelp.pageSize=5&STAT_DATE=2026-12-14",
            {"Referer": "https://www.sse.com.cn/"},
        ),
    ]

    def _probe(item: tuple[str, str, str, Dict[str, str]]) -> Dict[str, Any]:
        key, label, url, hdr = item
        t0 = time.time()
        try:
            r = _http_get(url, headers=hdr or None, timeout=4.0)
            ms = round((time.time() - t0) * 1000.0)
            ok = r.status_code == 200 and len(r.text.strip()) > 10
            return {
                "key": key,
                "label": label,
                "ok": ok,
                "http_status": r.status_code,
                "latency_ms": ms,
                "error": None if ok else f"HTTP {r.status_code} (len={len(r.text)})",
            }
        except Exception as exc:
            ms = round((time.time() - t0) * 1000.0)
            return {
                "key": key,
                "label": label,
                "ok": False,
                "http_status": None,
                "latency_ms": ms,
                "error": f"{type(exc).__name__}: {str(exc)[:120]}",
            }

    with ThreadPoolExecutor(max_workers=len(checks)) as pool:
        results = list(pool.map(_probe, checks))

    return {
        "proxy_env_detected": _has_env_proxy(),
        "direct_bypass_active": not _USE_PROXY_FIRST,
        "all_core_ok": any(r["ok"] for r in results if r["key"] in ("tencent_http", "tencent_https", "sina_hq")),
        "checked_at": dt.datetime.now().strftime("%H:%M:%S"),
        "sources": results,
    }

