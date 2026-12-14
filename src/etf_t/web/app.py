"""FastAPI backend serving empirical backtest reports, EOD scans, live Intraday T radar, K-line markers, watchlist & archives."""

from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from etf_t.config import AccountConfig, DEFAULT_ACCOUNT, PROJECT_ROOT, REPORTS_DIR, SHARES_DIR
from etf_t.data.fetcher import fetch_all_daily, fetch_daily_etf
from etf_t.data.recorder import get_archive_status, record_daily_snapshot
from etf_t.data.watchlist import (
    add_watchlist_etf,
    get_combined_universe,
    load_watchlist,
    remove_watchlist_etf,
)
from etf_t.scanner.kline_signals import build_kline_chart_payload
from etf_t.scanner.live_scanner import (
    compute_position_sizing,
    scan_eod_signals,
    scan_realtime_intraday_signals,
)


def _sanitize_json(obj: Any) -> Any:
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, dict):
        return {k: _sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_json(v) for v in obj]
    return obj


STATIC_DIR = Path(__file__).resolve().parent / "static"
BENCHMARK_PATH = REPORTS_DIR / "latest_benchmark.json"

app = FastAPI(
    title="A股 T+1 ETF 量化做T与主升段监控系统",
    description="20万实盘版（万0.5免5）｜主升/蓄势阶段精选日内T + 自选ETF + 实时K线买卖点 + 每日自动归档进化",
    version="1.2.0",
)


class WatchlistAddRequest(BaseModel):
    code: str = Field(..., min_length=4, max_length=12)
    name: Optional[str] = Field(default=None, max_length=40)
    note: str = Field(default="", max_length=80)


_CACHE: Dict[str, Any] = {
    "daily_map": None,
    "daily_ts": 0.0,
    "eod_scan": None,
    "eod_ts": 0.0,
    "realtime": None,
    "realtime_ts": 0.0,
}


def _invalidate_scan_caches() -> None:
    _CACHE["eod_scan"] = None
    _CACHE["eod_ts"] = 0.0
    _CACHE["realtime"] = None
    _CACHE["realtime_ts"] = 0.0


def _get_daily_map(force: bool = False) -> Dict[str, pd.DataFrame]:
    now = time.time()
    universe = get_combined_universe()
    if not force and _CACHE["daily_map"] is not None and (now - _CACHE["daily_ts"]) < 1800:
        # Ensure any newly added custom ETF is fetched into cached daily_map
        dm: Dict[str, pd.DataFrame] = _CACHE["daily_map"]
        for m in universe:
            if m.code not in dm:
                df = fetch_daily_etf(m.code, start_date="2021-01-01", use_cache=True)
                if df is not None and not df.empty:
                    dm[m.code] = df
        return dm
    daily = fetch_all_daily(universe, start_date="2021-01-01", use_cache=not force)
    _CACHE["daily_map"] = daily
    _CACHE["daily_ts"] = now
    return daily


def _load_shares_cache() -> Optional[pd.DataFrame]:
    p = SHARES_DIR / "etf_shares_daily.parquet"
    arch_csv = PROJECT_ROOT / "archive" / "shares" / "etf_shares_history.csv"
    parts = []
    if arch_csv.exists():
        try:
            parts.append(pd.read_csv(arch_csv, dtype={"code": str}))
        except Exception:
            pass
    if p.exists():
        try:
            parts.append(pd.read_parquet(p))
        except Exception:
            pass
    if not parts:
        return None
    return pd.concat(parts, ignore_index=True).drop_duplicates(subset=["date", "code"], keep="last")


@app.get("/api/health")
def health() -> Dict[str, Any]:
    return {
        "status": "ok",
        "benchmark_ready": BENCHMARK_PATH.exists(),
        "custom_watchlist_count": len(load_watchlist()),
        "account": {
            "initial_capital": DEFAULT_ACCOUNT.initial_capital,
            "commission_rate": DEFAULT_ACCOUNT.commission_rate,
            "min_commission": DEFAULT_ACCOUNT.min_commission,
        },
    }


@app.get("/api/benchmark")
def get_benchmark() -> JSONResponse:
    if not BENCHMARK_PATH.exists():
        raise HTTPException(
            status_code=404,
            detail="尚未生成历史回测报告，请先运行 `python scripts/run_benchmark.py` 或点击页面重跑回测。",
        )
    data = json.loads(BENCHMARK_PATH.read_text(encoding="utf-8"))
    return JSONResponse(content=_sanitize_json(data))


@app.post("/api/benchmark/rerun")
def rerun_benchmark(
    slippage_bps: float = Query(default=5.0, ge=0.0, le=30.0),
) -> JSONResponse:
    scripts_dir = str(Path(__file__).resolve().parents[3] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from run_benchmark import run_full_benchmark

    report = run_full_benchmark(slippage_bps=slippage_bps)
    return JSONResponse(content=_sanitize_json(report))


@app.get("/api/scan/eod")
def get_eod_scan(refresh: bool = False) -> JSONResponse:
    now = time.time()
    if not refresh and _CACHE["eod_scan"] is not None and (now - _CACHE["eod_ts"]) < 600:
        return JSONResponse(content=_CACHE["eod_scan"])
    daily_map = _get_daily_map(force=refresh)
    shares_df = _load_shares_cache()
    res = _sanitize_json(scan_eod_signals(daily_map, shares_df=shares_df, account_config=DEFAULT_ACCOUNT))
    _CACHE["eod_scan"] = res
    _CACHE["eod_ts"] = now
    return JSONResponse(content=res)


@app.get("/api/scan/realtime")
def get_realtime_scan(force: bool = False) -> JSONResponse:
    now = time.time()
    if not force and _CACHE["realtime"] is not None and (now - _CACHE["realtime_ts"]) < 3.0:
        return JSONResponse(content=_CACHE["realtime"])
    daily_map = _get_daily_map(force=False)
    shares_df = _load_shares_cache()
    res = _sanitize_json(
        scan_realtime_intraday_signals(daily_map, shares_df=shares_df, account_config=DEFAULT_ACCOUNT)
    )
    _CACHE["realtime"] = res
    _CACHE["realtime_ts"] = now
    return JSONResponse(content=res)


@app.get("/api/kline")
def get_kline(
    code: str = Query(..., min_length=6, max_length=6),
    period: str = Query(default="5m", pattern="^(1m|5m|15m|daily)$"),
) -> JSONResponse:
    """Return real-time K-line candlestick OHLCV + VWAP/EMA overlays + explicit buy/sell markers."""
    daily_map = _get_daily_map(force=False)
    shares_df = _load_shares_cache()
    payload = build_kline_chart_payload(code=code, period=period, daily_map=daily_map, shares_df=shares_df)
    return JSONResponse(content=_sanitize_json(payload))


@app.get("/api/watchlist")
def get_watchlist_api() -> JSONResponse:
    return JSONResponse(content={"items": load_watchlist()})


@app.post("/api/watchlist")
def add_watchlist_api(req: WatchlistAddRequest) -> JSONResponse:
    try:
        entry = add_watchlist_etf(code=req.code, name=req.name, note=req.note)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Warm daily cache for newly added custom ETF immediately
    df = fetch_daily_etf(entry["code"], start_date="2021-01-01", use_cache=True)
    if _CACHE["daily_map"] is not None and df is not None and not df.empty:
        _CACHE["daily_map"][entry["code"]] = df
    _invalidate_scan_caches()
    return JSONResponse(content={"added": entry, "items": load_watchlist()})


@app.delete("/api/watchlist/{code}")
def delete_watchlist_api(code: str) -> JSONResponse:
    removed = remove_watchlist_etf(code)
    if not removed:
        raise HTTPException(status_code=404, detail=f"自选池中未找到代码 {code}")
    _invalidate_scan_caches()
    return JSONResponse(content={"removed": code, "items": load_watchlist()})


@app.get("/api/archive/status")
def archive_status_api() -> JSONResponse:
    return JSONResponse(content=_sanitize_json(get_archive_status()))


@app.post("/api/archive/record")
def archive_record_api(
    evolve: bool = Query(default=False),
    push: bool = Query(default=False),
) -> JSONResponse:
    res = record_daily_snapshot(
        include_1m=True,
        write_archive=True,
        run_evolution=evolve,
        push_to_git=push,
    )
    _invalidate_scan_caches()
    return JSONResponse(content=_sanitize_json({"record": res, "status": get_archive_status()}))


@app.get("/api/calculator")
def position_calculator(
    price: float = Query(..., gt=0),
    capital_rmb: float = Query(default=200_000.0, gt=0),
    commission_bps: float = Query(default=0.5, ge=0.0, le=10.0),
    slippage_bps: float = Query(default=5.0, ge=0.0, le=30.0),
    base_shares: int = Query(default=0, ge=0),
) -> Dict[str, Any]:
    """Calculate 3-bucket lot sizing, breakeven spread, and T+1 sellable cap."""
    cfg = AccountConfig(
        initial_capital=capital_rmb,
        commission_rate=commission_bps / 10_000.0,
        min_commission=0.0,
    )
    core = compute_position_sizing(price, capital_rmb, "core", cfg)
    swing = compute_position_sizing(price, capital_rmb, "swing", cfg)
    intraday = compute_position_sizing(price, capital_rmb, "intraday", cfg)

    rt_cost_bps = 2.0 * commission_bps + 2.0 * slippage_bps
    breakeven_pct = rt_cost_bps / 100.0
    breakeven_ticks = price * (rt_cost_bps / 10_000.0)
    max_t_shares = min(intraday["shares"], (base_shares // 100) * 100) if base_shares > 0 else intraday["shares"]

    return {
        "price": price,
        "capital_rmb": capital_rmb,
        "commission_bps": commission_bps,
        "slippage_bps": slippage_bps,
        "rt_cost_bps": round(rt_cost_bps, 2),
        "breakeven_pct": round(breakeven_pct, 4),
        "breakeven_price_diff": round(breakeven_ticks, 4),
        "max_t1_sellable_tranche_shares": max_t_shares,
        "buckets": {
            "core": core,
            "swing": swing,
            "intraday": intraday,
        },
    }


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/favicon.ico", status_code=204)
def favicon() -> None:
    return None


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))
