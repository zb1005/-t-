"""Streamlined FastAPI Web Dashboard for MACD Intraday T, Dual-Engine Capital Flow & National Team Radar."""

from __future__ import annotations

import copy
import time
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from etf_t.analysis.capital_flow import build_multiday_flow_review
from etf_t.analysis.macd_t import build_fast_live_tick, build_macd_workbench
from etf_t.analysis.market_pack import scan_sector_trends
from etf_t.analysis.national_team import analyze_national_team, refresh_national_team_live
from etf_t.data.fetcher import fetch_realtime_quotes
from etf_t.data.portfolio import (
    load_portfolio,
    normalize_code,
    remove_portfolio_item,
    update_account,
    upsert_portfolio_item,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(
    title="A股ETF MACD做T、双引擎资金流与国家队监控看板",
    description="20万·万0.5免5·经典MACD多周期盘中做T + 双引擎资金穿透 + 中央汇金总仓位占比监控 + 2s/5s高频实时刷新",
    version="2.1.0",
)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

_CACHE: Dict[str, tuple[float, Any]] = {}


def _get_cached(key: str, ttl_sec: float, loader) -> Any:
    now = time.time()
    hit = _CACHE.get(key)
    if hit and (now - hit[0]) < ttl_sec:
        return hit[1]
    val = loader()
    _CACHE[key] = (now, val)
    return val


class PortfolioItemPayload(BaseModel):
    code: str = Field(..., description="6位ETF代码，如 159558")
    name: Optional[str] = Field(default=None, description="ETF名称，留空自动拉取")
    held_shares: int = Field(default=0, ge=0, description="当前总持仓股数（100的整数倍）")
    sellable_shares: Optional[int] = Field(default=None, ge=0, description="今日可卖股数（T+1约束）")
    avg_cost: float = Field(default=0.0, ge=0.0, description="持仓成本价")
    note: str = Field(default="", description="备注")


class AccountUpdatePayload(BaseModel):
    total_capital: Optional[float] = Field(default=None, ge=0.0)
    available_cash: Optional[float] = Field(default=None, ge=0.0)
    commission_rate: Optional[float] = Field(default=None, ge=0.0)
    min_commission: Optional[float] = Field(default=None, ge=0.0)


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/favicon.ico")
def favicon() -> Response:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        '<rect width="32" height="32" rx="6" fill="#1c1b18"/>'
        '<path d="M6 22 L12 14 L18 18 L26 9" stroke="#c43131" stroke-width="3" fill="none" stroke-linecap="round"/>'
        "</svg>"
    )
    return Response(content=svg, media_type="image/svg+xml")


@app.get("/api/health")
def health() -> Dict[str, Any]:
    return {"status": "ok", "version": "2.1.0"}


@app.get("/api/portfolio")
def api_get_portfolio() -> Dict[str, Any]:
    port = load_portfolio()
    codes = [it["code"] for it in port["items"]]
    quotes = fetch_realtime_quotes(codes) if codes else {}
    enriched = []
    for it in port["items"]:
        q = quotes.get(it["code"], {})
        price = float(q.get("price", 0) or 0)
        mkt_val = it["held_shares"] * price if price > 0 else 0.0
        pnl_pct = ((price / it["avg_cost"] - 1.0) * 100.0) if (it["avg_cost"] > 0 and price > 0) else 0.0
        enriched.append(
            {
                **it,
                "price": price,
                "pct_chg": q.get("pct_chg", 0.0),
                "amount_yi": round(float(q.get("amount_rmb", 0) or 0) / 1e8, 2),
                "market_value": round(mkt_val, 2),
                "pnl_pct": round(pnl_pct, 2),
                "update_time": q.get("update_time", ""),
            }
        )
    return {"account": port["account"], "items": enriched}


@app.post("/api/portfolio/item")
def api_upsert_item(payload: PortfolioItemPayload) -> Dict[str, Any]:
    try:
        code = normalize_code(payload.code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    name = (payload.name or "").strip()
    if not name:
        q = fetch_realtime_quotes([code]).get(code, {})
        name = str(q.get("name") or "").strip() or f"ETF {code}"

    port = upsert_portfolio_item(
        code=code,
        name=name,
        held_shares=payload.held_shares,
        sellable_shares=payload.sellable_shares,
        avg_cost=payload.avg_cost,
        note=payload.note,
    )
    _CACHE.clear()
    return {"ok": True, "portfolio": port}


@app.delete("/api/portfolio/item/{code}")
def api_delete_item(code: str) -> Dict[str, Any]:
    try:
        norm = normalize_code(code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    port = remove_portfolio_item(norm)
    _CACHE.clear()
    return {"ok": True, "portfolio": port}


@app.post("/api/portfolio/account")
def api_update_account(payload: AccountUpdatePayload) -> Dict[str, Any]:
    port = update_account(
        total_capital=payload.total_capital,
        available_cash=payload.available_cash,
        commission_rate=payload.commission_rate,
        min_commission=payload.min_commission,
    )
    _CACHE.clear()
    return {"ok": True, "portfolio": port}


@app.get("/api/workbench/{code}")
def api_workbench(
    code: str,
    timeframe: str = Query(default="5m", pattern="^(1m|5m|15m|daily)$"),
    refresh: bool = Query(default=False),
) -> JSONResponse:
    try:
        norm = normalize_code(code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    cache_key = f"wb:{norm}:{timeframe}"
    if refresh:
        _CACHE.pop(cache_key, None)
    data = _get_cached(
        cache_key,
        ttl_sec=10.0,
        loader=lambda: build_macd_workbench(norm, timeframe=timeframe, use_cache=not refresh),
    )
    return JSONResponse(content=data)


@app.get("/api/live-tick/{code}")
def api_live_tick(code: str) -> JSONResponse:
    """Ultra-fast (~250ms) tick endpoint for 2s / 5s live quote + Dual-Engine capital flow polling."""
    try:
        norm = normalize_code(code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    data = build_fast_live_tick(norm)
    return JSONResponse(content=data)


@app.get("/api/flow-history/{code}")
def api_flow_history(
    code: str,
    days: int = Query(default=10, ge=3, le=20),
    refresh: bool = Query(default=False),
) -> JSONResponse:
    """Real multi-day (default 10d) volume-price + official shares + top-10 constituent main-force flow."""
    try:
        norm = normalize_code(code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    cache_key = f"fh:{norm}:{days}"
    if refresh:
        _CACHE.pop(cache_key, None)
    data = _get_cached(cache_key, ttl_sec=60.0, loader=lambda: build_multiday_flow_review(norm, days=days))
    return JSONResponse(content=data)


@app.get("/api/national-team")
def api_national_team(refresh: bool = Query(default=False)) -> JSONResponse:
    cache_key = "national_team"
    if refresh:
        _CACHE.pop(cache_key, None)
    data = _get_cached(cache_key, ttl_sec=60.0, loader=lambda: analyze_national_team(use_cache=not refresh))
    return JSONResponse(content=data)


@app.get("/api/national-team/live")
def api_national_team_live() -> JSONResponse:
    """Ultra-fast (~200ms) live price/turnover/weight patch for 2s / 5s National Team radar polling."""
    base = _get_cached("national_team", ttl_sec=300.0, loader=lambda: analyze_national_team(use_cache=True))
    patched = refresh_national_team_live(base)
    return JSONResponse(content=patched)


@app.get("/api/market-scan")
def api_market_scan(refresh: bool = Query(default=False)) -> JSONResponse:
    cache_key = "market_scan"
    if refresh:
        _CACHE.pop(cache_key, None)
    rows = _get_cached(cache_key, ttl_sec=60.0, loader=lambda: scan_sector_trends(use_cache=not refresh))
    return JSONResponse(content={"count": len(rows), "sectors": rows})


@app.get("/api/market-scan/live")
def api_market_scan_live() -> JSONResponse:
    """Ultra-fast (~200ms) live quote patch for 2s / 5s Market Scan polling."""
    base_rows = _get_cached("market_scan", ttl_sec=300.0, loader=lambda: scan_sector_trends(use_cache=True))
    rows = copy.deepcopy(base_rows)
    codes = [r["code"] for r in rows]
    quotes = fetch_realtime_quotes(codes)
    for r in rows:
        q = quotes.get(r["code"])
        if not q or float(q.get("price") or 0) <= 0:
            continue
        r["price"] = round(float(q["price"]), 4)
        r["pct_1d"] = round(float(q.get("pct_chg") or 0.0), 2)
        r["amount_yi"] = round(float(q.get("amount_rmb") or 0.0) / 1e8, 2)
    return JSONResponse(content={"count": len(rows), "sectors": rows})
