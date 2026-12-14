"""Persistent custom ETF watchlist manager (stored in config/watchlist.json for Git sync)."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from etf_t.config import DEFAULT_ETF_UNIVERSE, ETF_MAP, ETFMeta, PROJECT_ROOT
from etf_t.data.fetcher import fetch_realtime_quotes

WATCHLIST_PATH = PROJECT_ROOT / "config" / "watchlist.json"


def _infer_exchange(code: str) -> str:
    return "sh" if code.startswith(("5", "6", "9")) else "sz"


def load_watchlist() -> List[Dict[str, Any]]:
    """Load user-added custom ETF items from config/watchlist.json."""
    if not WATCHLIST_PATH.exists():
        return []
    try:
        data = json.loads(WATCHLIST_PATH.read_text(encoding="utf-8"))
        items = data.get("items", [])
        return [item for item in items if isinstance(item, dict) and item.get("code")]
    except Exception:
        return []


def save_watchlist(items: List[Dict[str, Any]]) -> None:
    """Persist custom ETF items cleanly to config/watchlist.json."""
    WATCHLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "description": "用户自选添加的A股ETF列表；自选标的会自动纳入日内T监控、实时K线买卖点标注与每日收盘归档。",
        "items": items,
    }
    WATCHLIST_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def add_watchlist_etf(
    code: str,
    name: Optional[str] = None,
    note: str = "",
) -> Dict[str, Any]:
    """Validate an A-share ETF code via live quote and add/update it in custom watchlist."""
    clean_code = re.sub(r"\D", "", str(code or "").strip())
    if len(clean_code) != 6:
        raise ValueError("请输入 6 位数字 A 股 ETF 代码（例如 513180、159995、588200）。")

    ex = _infer_exchange(clean_code)
    resolved_name = (name or "").strip()

    # Validate & fetch official name via Tencent live quote if not supplied or to verify code exists
    quote = fetch_realtime_quotes([clean_code]).get(clean_code)
    if quote and quote.get("name"):
        if not resolved_name:
            resolved_name = str(quote["name"])
    elif clean_code in ETF_MAP:
        resolved_name = resolved_name or ETF_MAP[clean_code].name
    elif not resolved_name:
        raise ValueError(f"未能从实时行情识别代码 {clean_code}，请确认是否为有效的 A 股场内 ETF。")

    items = load_watchlist()
    now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    existing = next((it for it in items if it["code"] == clean_code), None)
    entry = {
        "code": clean_code,
        "name": resolved_name,
        "exchange": ex,
        "note": note.strip(),
        "added_at": existing["added_at"] if existing else now_str,
        "updated_at": now_str,
    }
    if existing:
        items = [entry if it["code"] == clean_code else it for it in items]
    else:
        items.append(entry)

    save_watchlist(items)
    return entry


def remove_watchlist_etf(code: str) -> bool:
    """Remove an ETF code from custom watchlist. Returns True if removed."""
    clean_code = re.sub(r"\D", "", str(code or "").strip())
    items = load_watchlist()
    new_items = [it for it in items if it["code"] != clean_code]
    if len(new_items) == len(items):
        return False
    save_watchlist(new_items)
    return True


def get_custom_codes() -> set[str]:
    return {str(it["code"]) for it in load_watchlist()}


def get_combined_universe() -> List[ETFMeta]:
    """Return curated core ETFs merged with any user-added custom watchlist ETFs."""
    merged: List[ETFMeta] = list(DEFAULT_ETF_UNIVERSE)
    seen = {m.code for m in merged}
    for it in load_watchlist():
        code = str(it["code"])
        if code in seen:
            continue
        merged.append(
            ETFMeta(
                code=code,
                name=str(it.get("name") or code),
                category="自选ETF",
                index_name=str(it.get("note") or "用户自选"),
                exchange=str(it.get("exchange") or _infer_exchange(code)),
                leaders=[],
                intraday_suitable=True,
            )
        )
        seen.add(code)
    return merged


def get_etf_meta(code: str) -> Optional[ETFMeta]:
    for m in get_combined_universe():
        if m.code == code:
            return m
    return None
