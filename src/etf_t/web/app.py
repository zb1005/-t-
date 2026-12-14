"""FastAPI backend serving empirical backtest reports, EOD scans, and real-time Intraday T radar."""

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

from etf_t.config import AccountConfig, DEFAULT_ACCOUNT, DEFAULT_ETF_UNIVERSE, REPORTS_DIR, SHARES_DIR
from etf_t.data.fetcher import fetch_all_daily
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
    description="20万实盘版（万0.5免5）｜主升段 + 高胜率波段T + 严格T+1日内T 实证回测与实时Web监控看板",
    version="1.0.0",
)

# Lightweight in-memory TTL caches so live dashboard polling stays fast and avoids API bursts
_CACHE: Dict[str, Any] = {
    "daily_map": None,
    "daily_ts": 0.0,
    "eod_scan": None,
    "eod_ts": 0.0,
    "realtime": None,
    "realtime_ts": 0.0,
}


def _get_daily_map(force: bool = False) -> Dict[str, pd.DataFrame]:
    now = time.time()
    if not force and _CACHE["daily_map"] is not None and (now - _CACHE["daily_ts"]) < 1800:
        return _CACHE["daily_map"]
    daily = fetch_all_daily(DEFAULT_ETF_UNIVERSE, start_date="2021-01-01", use_cache=not force)
    _CACHE["daily_map"] = daily
    _CACHE["daily_ts"] = now
    return daily


def _load_shares_cache() -> Optional[pd.DataFrame]:
    p = SHARES_DIR / "etf_shares_daily.parquet"
    if p.exists():
        try:
            return pd.read_parquet(p)
        except Exception:
            return None
    return None


@app.get("/api/health")
def health() -> Dict[str, Any]:
    return {
        "status": "ok",
        "benchmark_ready": BENCHMARK_PATH.exists(),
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
    # Respect 3-second minimum cache to avoid hammering quote servers
    if not force and _CACHE["realtime"] is not None and (now - _CACHE["realtime_ts"]) < 3.0:
        return JSONResponse(content=_CACHE["realtime"])
    daily_map = _get_daily_map(force=False)
    res = _sanitize_json(scan_realtime_intraday_signals(daily_map, account_config=DEFAULT_ACCOUNT))
    _CACHE["realtime"] = res
    _CACHE["realtime_ts"] = now
    return JSONResponse(content=res)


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

    # Round-trip breakeven % = 2 * commission + 2 * slippage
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
