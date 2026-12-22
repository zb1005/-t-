"""Streamlined FastAPI Web Dashboard for MACD Intraday T, Audio Alerts, Dual-Engine Flow, 2Y Huijin Tracker & Daily Archive."""

from __future__ import annotations

import copy
import datetime as dt
import json
import math
import time
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from etf_t.analysis.capital_flow import build_multiday_flow_review
from etf_t.analysis.macd_t import build_fast_live_tick, build_float_feed, build_macd_workbench
from etf_t.analysis.market_pack import scan_sector_trends
from etf_t.analysis.national_team import analyze_national_team, refresh_national_team_live
from etf_t.analysis.plan_monitor import (
    evaluate_daily_plan_live,
    save_daily_plan,
    sync_daily_plan_from_remote,
    toggle_plan_rule,
)
from etf_t.data.fetcher import fetch_realtime_quotes, run_source_diagnostics
from etf_t.data.portfolio import (
    load_portfolio,
    normalize_code,
    remove_portfolio_item,
    update_account,
    upsert_portfolio_item,
)
from etf_t.data.recorder import (
    append_alert_record,
    list_archive_dates,
    load_alerts_for_date,
    load_archive_day_bundle,
    record_daily_archive,
    save_review_note,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(
    title="A股ETF AI波段走势预测、多因子诱多高抛引擎、MACD做T与2年国家队仓位",
    description="20万·万0.5免5·Neon AI每日走势预测与买卖点地图 + 多因子配合市场量能诱多高抛与放量主升护盾 + 盘中两市量能推演 + Windows置顶悬浮窗 + 双引擎资金穿透 + 汇金2年仓位气候",
    version="2.7.0",
)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

_CACHE: Dict[str, tuple[float, Any]] = {}


def _clean_json(obj: Any) -> Any:
    """Recursively replace NaN/Inf and numpy scalars so Starlette JSONResponse NEVER throws HTTP 500."""
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, dict):
        return {k: _clean_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean_json(v) for v in obj]
    if hasattr(obj, "item") and callable(getattr(obj, "item")):
        try:
            return _clean_json(obj.item())
        except Exception:
            return None
    return obj


def _safe_json_response(data: Any) -> JSONResponse:
    return JSONResponse(content=_clean_json(data))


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


class AlertLogPayload(BaseModel):
    date: Optional[str] = None
    time: Optional[str] = None
    code: str
    name: str = ""
    signal_key: str
    side: str = "info"
    title: str
    price: Optional[float] = None
    reason: str = ""
    flow_tag: str = ""


class ReviewNotePayload(BaseModel):
    market_summary: str = ""
    t_review: str = ""
    improvements: str = ""
    rating: str = "正常"


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})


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
    return {"status": "ok", "version": "2.7.0"}


@app.get("/api/diagnostics")
def api_diagnostics() -> JSONResponse:
    return _safe_json_response(run_source_diagnostics())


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
    return _safe_json_response(data)


@app.get("/api/live-tick/{code}")
def api_live_tick(code: str) -> JSONResponse:
    """Ultra-fast (~200ms) tick endpoint for 2s / 5s live quote + Dual-Engine capital flow polling."""
    try:
        norm = normalize_code(code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    data = build_fast_live_tick(norm)
    return _safe_json_response(data)


@app.get("/api/float-feed")
def api_float_feed() -> JSONResponse:
    """Ultra-fast multi-ETF feed for the Windows always-on-top desktop floating monitor & Web PiP."""
    return _safe_json_response(build_float_feed())


class PlanRuleTogglePayload(BaseModel):
    code: str
    rule_id: str
    enabled: bool


@app.get("/api/daily-plan")
def api_get_daily_plan(sync: bool = Query(default=False)) -> JSONResponse:
    """Return active AI daily swing & intraday battle plan with real-time per-condition evaluation."""
    if sync:
        sync_daily_plan_from_remote(force=False)
    return _safe_json_response(evaluate_daily_plan_live(auto_sync=not sync))


@app.post("/api/daily-plan/sync")
def api_sync_daily_plan(force: bool = Query(default=False)) -> JSONResponse:
    """Conflict-free remote sync of `config/daily_plan.json` from GitHub origin/main."""
    sync_res = sync_daily_plan_from_remote(force=force)
    _CACHE.clear()
    evaluated = evaluate_daily_plan_live(auto_sync=False)
    return _safe_json_response({"ok": sync_res.get("last_status") != "error", "sync": sync_res, "plan": evaluated})


@app.post("/api/daily-plan")
def api_save_daily_plan(payload: Dict[str, Any]) -> JSONResponse:
    """Save or import a custom/pasted AI daily plan JSON."""
    try:
        saved = save_daily_plan(payload, archive=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _CACHE.clear()
    return _safe_json_response({"ok": True, "plan": evaluate_daily_plan_live(plan=saved, auto_sync=False)})


@app.post("/api/daily-plan/rule/toggle")
def api_toggle_plan_rule(payload: PlanRuleTogglePayload) -> JSONResponse:
    """Toggle a single AI daily plan rule on/off."""
    try:
        saved = toggle_plan_rule(payload.code, payload.rule_id, payload.enabled)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    _CACHE.clear()
    return _safe_json_response({"ok": True, "plan": evaluate_daily_plan_live(plan=saved, auto_sync=False)})


@app.get("/api/flow-history/{code}")
def api_flow_history(
    code: str,
    days: int = Query(default=10, ge=3, le=20),
    refresh: bool = Query(default=False),
) -> JSONResponse:
    try:
        norm = normalize_code(code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    cache_key = f"fh:{norm}:{days}"
    if refresh:
        _CACHE.pop(cache_key, None)
    data = _get_cached(cache_key, ttl_sec=60.0, loader=lambda: build_multiday_flow_review(norm, days=days))
    return _safe_json_response(data)


@app.get("/api/national-team")
def api_national_team(refresh: bool = Query(default=False)) -> JSONResponse:
    cache_key = "national_team"
    if refresh:
        _CACHE.pop(cache_key, None)
    data = _get_cached(cache_key, ttl_sec=60.0, loader=lambda: analyze_national_team(use_cache=not refresh))
    return _safe_json_response(data)


@app.get("/api/national-team/live")
def api_national_team_live() -> JSONResponse:
    base = _get_cached("national_team", ttl_sec=300.0, loader=lambda: analyze_national_team(use_cache=True))
    patched = refresh_national_team_live(base)
    return _safe_json_response(patched)


@app.get("/api/market-scan")
def api_market_scan(refresh: bool = Query(default=False)) -> JSONResponse:
    from etf_t.analysis.national_team import get_cached_risk_appetite

    cache_key = "market_scan"
    if refresh:
        _CACHE.pop(cache_key, None)
    rows = _get_cached(cache_key, ttl_sec=60.0, loader=lambda: scan_sector_trends(use_cache=not refresh))
    try:
        ra = get_cached_risk_appetite(ttl_sec=180.0)
    except Exception:
        ra = None
    return _safe_json_response({"count": len(rows), "risk_appetite": ra, "sectors": rows})


@app.get("/api/market-scan/live")
def api_market_scan_live() -> JSONResponse:
    from etf_t.analysis.national_team import get_cached_risk_appetite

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
    try:
        ra = get_cached_risk_appetite(ttl_sec=180.0)
    except Exception:
        ra = None
    return _safe_json_response({"count": len(rows), "risk_appetite": ra, "sectors": rows})


# ==================== INTRADAY ALERT LOGGING & DAILY ARCHIVE / REVIEW ====================


@app.post("/api/alerts/log")
def api_log_alert(payload: AlertLogPayload) -> Dict[str, Any]:
    res = append_alert_record(payload.model_dump(), date_iso=payload.date)
    return {"ok": True, **res}


@app.get("/api/alerts/{date_iso}")
def api_get_alerts(date_iso: str) -> Dict[str, Any]:
    return {"date": date_iso[:10], "alerts": load_alerts_for_date(date_iso)}


@app.post("/api/archive/run")
def api_run_archive() -> Dict[str, Any]:
    """One-click daily snapshot archive from Web UI (Huijin + shares + 5m bars + Dual-Engine flow)."""
    summary = record_daily_archive(use_cache=True)
    return {"ok": True, "summary": summary}


@app.get("/api/archive/list")
def api_list_archives() -> Dict[str, Any]:
    dates = list_archive_dates()
    return {"count": len(dates), "dates": dates}


@app.get("/api/archive/day/{date_iso}")
def api_archive_day(date_iso: str) -> JSONResponse:
    bundle = load_archive_day_bundle(date_iso)
    return _safe_json_response(bundle)


@app.post("/api/archive/note/{date_iso}")
def api_save_review_note(date_iso: str, payload: ReviewNotePayload) -> Dict[str, Any]:
    doc = save_review_note(date_iso, payload.model_dump())
    return {"ok": True, "note": doc}


@app.get("/api/archive/export/{date_iso}")
def api_export_archive_day(date_iso: str) -> Response:
    bundle = load_archive_day_bundle(date_iso)
    content = json.dumps(bundle, ensure_ascii=False, indent=2)
    day = date_iso[:10]
    return Response(
        content=content,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="etf_archive_{day}.json"'},
    )
