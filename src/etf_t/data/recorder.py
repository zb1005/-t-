"""Comprehensive Daily Objective Data Archiver, Intraday Alert Log & Review Journal Store.

Archives everything needed for continuous daily review & strategy improvement under `archive/`:
  1. `archive/shares/etf_shares_history.csv` — 2-year weekly + rolling daily SSE & SZSE ETF shares
  2. `archive/national_team/{date}.json`     — Huijin 5D radar + total-position waterline & group weights + CFFEX
  3. `archive/intraday_5m/{date}.csv.gz`     — 5-minute OHLCV bars for portfolio/watched + Huijin ETFs
  4. `archive/capital_flow/{date}.json`      — Dual-Engine capital flow snapshot & 10-day constituent review
  5. `archive/alerts/{date}.jsonl`           — Triggered intraday MACD/Capital-Flow T alerts (for post-close audit)
  6. `archive/review_notes/{date}.json`      — User/AI daily review & improvement notes
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from etf_t.analysis.capital_flow import build_live_capital_flow, build_multiday_flow_review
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
FLOW_ARCHIVE_DIR = ARCHIVE_DIR / "capital_flow"
ALERTS_ARCHIVE_DIR = ARCHIVE_DIR / "alerts"
NOTES_ARCHIVE_DIR = ARCHIVE_DIR / "review_notes"


def _ensure_dirs() -> None:
    for d in (
        SHARES_ARCHIVE_CSV.parent,
        INTRADAY_5M_ARCHIVE_DIR,
        NT_ARCHIVE_DIR,
        FLOW_ARCHIVE_DIR,
        ALERTS_ARCHIVE_DIR,
        NOTES_ARCHIVE_DIR,
    ):
        d.mkdir(parents=True, exist_ok=True)


def append_alert_record(record: Dict[str, Any], date_iso: Optional[str] = None) -> Dict[str, Any]:
    """Append one triggered intraday T alert to `archive/alerts/{date}.jsonl` (deduplicated by key)."""
    _ensure_dirs()
    day = (date_iso or str(record.get("date") or dt.date.today().isoformat()))[:10]
    path = ALERTS_ARCHIVE_DIR / f"{day}.jsonl"
    rec = {
        "date": day,
        "time": str(record.get("time") or dt.datetime.now().strftime("%H:%M:%S")),
        "code": str(record.get("code") or ""),
        "name": str(record.get("name") or ""),
        "signal_key": str(record.get("signal_key") or ""),
        "side": str(record.get("side") or "info"),
        "title": str(record.get("title") or ""),
        "price": record.get("price"),
        "reason": str(record.get("reason") or ""),
        "flow_tag": str(record.get("flow_tag") or ""),
    }

    existing = load_alerts_for_date(day)
    if rec["signal_key"] and any(x.get("signal_key") == rec["signal_key"] for x in existing):
        return {"saved": False, "duplicate": True, "record": rec}

    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return {"saved": True, "duplicate": False, "record": rec}


def load_alerts_for_date(date_iso: str) -> List[Dict[str, Any]]:
    path = ALERTS_ARCHIVE_DIR / f"{date_iso[:10]}.jsonl"
    if not path.exists():
        return []
    out: List[Dict[str, Any]] = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            out.append(json.loads(ln))
        except Exception:
            continue
    return out


def save_review_note(date_iso: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Persist structured daily review & continuous-improvement journal note."""
    _ensure_dirs()
    day = date_iso[:10]
    path = NOTES_ARCHIVE_DIR / f"{day}.json"
    doc = {
        "date": day,
        "updated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "market_summary": str(payload.get("market_summary") or "").strip(),
        "t_review": str(payload.get("t_review") or "").strip(),
        "improvements": str(payload.get("improvements") or "").strip(),
        "rating": str(payload.get("rating") or "正常"),
    }
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return doc


def load_review_note(date_iso: str) -> Optional[Dict[str, Any]]:
    path = NOTES_ARCHIVE_DIR / f"{date_iso[:10]}.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def record_daily_archive(use_cache: bool = False) -> Dict[str, Any]:
    """Run complete daily objective archive (Huijin 5D & position weights, shares, 5m bars, Dual-Engine flow)."""
    _ensure_dirs()

    port = load_portfolio()
    watched_codes = [it["code"] for it in port["items"]]
    huijin_codes = [m.code for m in HUIJIN_CORE_ETFS]
    all_codes = list(dict.fromkeys(watched_codes + huijin_codes))

    # 1. National Team 5D + position-weight snapshot
    nt_report = analyze_national_team(use_cache=use_cache)
    trade_date = nt_report["trade_date"] or dt.date.today().isoformat()

    nt_path = NT_ARCHIVE_DIR / f"{trade_date}.json"
    nt_path.write_text(json.dumps(nt_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 2. Merge SSE official shares + daily Shenzhen/watched Tencent total_shares snapshot
    existing_shares = load_shares_history()
    quotes = fetch_realtime_quotes(all_codes)

    recent_dates = [(dt.date.today() - dt.timedelta(days=k)).isoformat() for k in range(7)]
    sse_df = fetch_etf_shares_history(recent_dates, target_codes=all_codes, use_cache=use_cache, max_days=7)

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
        df = fetch_intraday_bars(code, period="5", use_cache=True, max_cache_age_minutes=15.0)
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

    # 4. Archive Dual-Engine capital flow & 10-day constituent review for every held/watched ETF
    flow_records: Dict[str, Any] = {}
    for item in port["items"]:
        c = item["code"]
        try:
            live_cf = build_live_capital_flow(c, sina_ttl_sec=2.0)
            hist_cf = build_multiday_flow_review(c, days=10)
            flow_records[c] = {
                "code": c,
                "name": item["name"],
                "held_shares": item["held_shares"],
                "avg_cost": item["avg_cost"],
                "live_snapshot": live_cf,
                "multiday_10d": hist_cf,
            }
        except Exception:
            continue
    flow_payload = {
        "trade_date": trade_date,
        "archived_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "account": port["account"],
        "etfs": flow_records,
    }
    flow_path = FLOW_ARCHIVE_DIR / f"{trade_date}.json"
    flow_path.write_text(json.dumps(flow_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    alerts_today = load_alerts_for_date(trade_date)
    ps = nt_report.get("position_structure", {})

    return {
        "trade_date": trade_date,
        "archived_at": flow_payload["archived_at"],
        "tracked_etfs": len(all_codes),
        "national_team_score": nt_report["radar"]["score"],
        "national_team_level": nt_report["radar"]["level"],
        "huijin_position_level_pct": ps.get("total_position_level_pct"),
        "shares_rows": len(merged_shares),
        "m5_rows_saved": m5_saved_rows,
        "flow_etfs_saved": len(flow_records),
        "alerts_count": len(alerts_today),
        "files": {
            "national_team": str(nt_path),
            "capital_flow": str(flow_path),
            "intraday_5m": str(m5_path) if m5_saved_rows > 0 else None,
            "shares_csv": str(SHARES_ARCHIVE_CSV),
        },
    }


def list_archive_dates() -> List[Dict[str, Any]]:
    """List all archived trading dates with compact metadata for the Web Archive & Review tab."""
    _ensure_dirs()
    date_set = set()
    for folder, suffix in (
        (NT_ARCHIVE_DIR, ".json"),
        (FLOW_ARCHIVE_DIR, ".json"),
        (INTRADAY_5M_ARCHIVE_DIR, ".csv.gz"),
        (ALERTS_ARCHIVE_DIR, ".jsonl"),
        (NOTES_ARCHIVE_DIR, ".json"),
    ):
        for p in folder.glob(f"*{suffix}"):
            d = p.name.replace(suffix, "")
            if len(d) == 10 and d[4] == "-":
                date_set.add(d)

    out: List[Dict[str, Any]] = []
    for d in sorted(date_set, reverse=True):
        nt_file = NT_ARCHIVE_DIR / f"{d}.json"
        flow_file = FLOW_ARCHIVE_DIR / f"{d}.json"
        m5_file = INTRADAY_5M_ARCHIVE_DIR / f"{d}.csv.gz"
        note = load_review_note(d)
        alerts = load_alerts_for_date(d)

        nt_score = None
        nt_level = None
        huijin_pos_lvl = None
        risk_appetite_label = None
        risk_appetite_tone = None
        if nt_file.exists():
            try:
                nt_obj = json.loads(nt_file.read_text(encoding="utf-8"))
                nt_score = nt_obj.get("radar", {}).get("score")
                nt_level = nt_obj.get("radar", {}).get("level")
                huijin_pos_lvl = nt_obj.get("position_structure", {}).get("total_position_level_pct")
                ra_obj = nt_obj.get("risk_appetite") or {}
                risk_appetite_label = ra_obj.get("label")
                risk_appetite_tone = ra_obj.get("tone")
            except Exception:
                pass

        out.append(
            {
                "date": d,
                "has_national_team": nt_file.exists(),
                "has_capital_flow": flow_file.exists(),
                "has_intraday_5m": m5_file.exists(),
                "has_note": note is not None,
                "alerts_count": len(alerts),
                "nt_score": nt_score,
                "nt_level": nt_level,
                "huijin_position_level_pct": huijin_pos_lvl,
                "risk_appetite_label": risk_appetite_label,
                "risk_appetite_tone": risk_appetite_tone,
                "note_rating": note.get("rating") if note else None,
            }
        )
    return out


def load_archive_day_bundle(date_iso: str) -> Dict[str, Any]:
    """Load complete archived data bundle for one trading date (National Team, Flow, Alerts, Notes)."""
    day = date_iso[:10]
    nt_obj = None
    nt_file = NT_ARCHIVE_DIR / f"{day}.json"
    if nt_file.exists():
        try:
            nt_obj = json.loads(nt_file.read_text(encoding="utf-8"))
        except Exception:
            pass

    flow_obj = None
    flow_file = FLOW_ARCHIVE_DIR / f"{day}.json"
    if flow_file.exists():
        try:
            flow_obj = json.loads(flow_file.read_text(encoding="utf-8"))
        except Exception:
            pass

    m5_file = INTRADAY_5M_ARCHIVE_DIR / f"{day}.csv.gz"
    m5_summary = None
    if m5_file.exists():
        try:
            df = pd.read_csv(m5_file, dtype={"code": str})
            m5_summary = {
                "rows": int(len(df)),
                "etf_count": int(df["code"].nunique()) if "code" in df.columns else 0,
                "file_size_kb": round(m5_file.stat().st_size / 1024.0, 1),
            }
        except Exception:
            pass

    return {
        "date": day,
        "national_team": nt_obj,
        "capital_flow": flow_obj,
        "alerts": load_alerts_for_date(day),
        "review_note": load_review_note(day),
        "intraday_5m_summary": m5_summary,
    }
