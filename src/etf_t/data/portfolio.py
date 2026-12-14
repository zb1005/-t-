"""Persistent user portfolio & watchlist manager with strict A-share T+1 position constraints.

Stores user account parameters (total capital, available cash, 万0.5 免5 fee) and every
held/watched ETF's real shares, sellable T+1 shares, average cost, and notes in
`config/portfolio.json`.

Key trading discipline enforced here:
- Empty watched ETF (`held_shares == 0`): ONLY buy/entry prompts, NEVER orphan sell/reverse-T prompts.
- Full-position held ETF (`sellable_shares > 0` and `available_cash < 5000`): ONLY reverse-T
  (high sell -> low buyback) or position trim prompts, explicitly warning that cash is insufficient
  for positive-T (buy first, sell later).
- Held ETF with spare cash (`sellable_shares > 0` and `available_cash >= 5000`): Supports both
  positive-T and reverse-T.
- T+1 locked ETF (`held_shares > 0` and `sellable_shares == 0`): Cannot sell today.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from etf_t.config import CONFIG_DIR, DEFAULT_ACCOUNT, ETF_LEADER_STOCKS

PORTFOLIO_FILE: Path = CONFIG_DIR / "portfolio.json"
_CODE_RE = re.compile(r"^\d{6}$")


def _default_portfolio() -> Dict[str, Any]:
    return {
        "account": {
            "total_capital": DEFAULT_ACCOUNT.initial_capital,
            "available_cash": 0.0,
            "commission_rate": DEFAULT_ACCOUNT.commission_rate,
            "min_commission": DEFAULT_ACCOUNT.min_commission,
            "preferred_indicator": "MACD",
        },
        "items": [
            {
                "code": "159558",
                "name": "半导体设备ETF易方达",
                "status": "held",
                "held_shares": 225400,
                "sellable_shares": 225400,
                "avg_cost": 0.887,
                "note": "当前全仓持仓（请在界面核对并修改实际持仓股数与成本价）",
                "added_at": dt.date.today().isoformat(),
            }
        ],
    }


def normalize_code(raw: str) -> str:
    code = re.sub(r"^(sh|sz|SH|SZ)", "", str(raw).strip())
    if not _CODE_RE.match(code):
        raise ValueError(f"无效的6位ETF代码: {raw!r}")
    return code


def load_portfolio(path: Optional[Path] = None) -> Dict[str, Any]:
    target = path or PORTFOLIO_FILE
    if not target.exists():
        data = _default_portfolio()
        save_portfolio(data, path=target)
        return data
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return _default_portfolio()
        acct = raw.get("account") or {}
        items = raw.get("items") or []
        return {
            "account": {
                "total_capital": float(acct.get("total_capital", DEFAULT_ACCOUNT.initial_capital)),
                "available_cash": max(0.0, float(acct.get("available_cash", 0.0))),
                "commission_rate": float(acct.get("commission_rate", DEFAULT_ACCOUNT.commission_rate)),
                "min_commission": float(acct.get("min_commission", DEFAULT_ACCOUNT.min_commission)),
                "preferred_indicator": str(acct.get("preferred_indicator", "MACD")),
            },
            "items": [_clean_item(x) for x in items if isinstance(x, dict) and x.get("code")],
        }
    except Exception:
        return _default_portfolio()


def _clean_item(item: Dict[str, Any]) -> Dict[str, Any]:
    code = normalize_code(str(item["code"]))
    held = max(0, int(round(float(item.get("held_shares", 0)) / 100.0) * 100))
    sellable_raw = item.get("sellable_shares", held)
    sellable = min(held, max(0, int(round(float(sellable_raw) / 100.0) * 100)))
    status = "held" if held > 0 else "watch"
    return {
        "code": code,
        "name": str(item.get("name") or f"ETF {code}").strip(),
        "status": status,
        "held_shares": held,
        "sellable_shares": sellable,
        "avg_cost": round(max(0.0, float(item.get("avg_cost", 0.0))), 4),
        "note": str(item.get("note") or "").strip(),
        "added_at": str(item.get("added_at") or dt.date.today().isoformat()),
        "leaders": ETF_LEADER_STOCKS.get(code, []),
    }


def save_portfolio(data: Dict[str, Any], path: Optional[Path] = None) -> Dict[str, Any]:
    target = path or PORTFOLIO_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    cleaned = {
        "account": {
            "total_capital": float(data.get("account", {}).get("total_capital", DEFAULT_ACCOUNT.initial_capital)),
            "available_cash": max(0.0, float(data.get("account", {}).get("available_cash", 0.0))),
            "commission_rate": float(data.get("account", {}).get("commission_rate", DEFAULT_ACCOUNT.commission_rate)),
            "min_commission": float(data.get("account", {}).get("min_commission", DEFAULT_ACCOUNT.min_commission)),
            "preferred_indicator": str(data.get("account", {}).get("preferred_indicator", "MACD")),
        },
        "items": [_clean_item(x) for x in data.get("items", [])],
    }
    # Strip derived leaders key before persisting so config stays minimal
    disk_payload = {
        "account": cleaned["account"],
        "items": [{k: v for k, v in it.items() if k != "leaders"} for it in cleaned["items"]],
    }
    target.write_text(json.dumps(disk_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return cleaned


def upsert_portfolio_item(
    code: str,
    name: Optional[str] = None,
    held_shares: int = 0,
    sellable_shares: Optional[int] = None,
    avg_cost: float = 0.0,
    note: str = "",
    path: Optional[Path] = None,
) -> Dict[str, Any]:
    norm = normalize_code(code)
    port = load_portfolio(path=path)
    items = port["items"]

    existing = next((it for it in items if it["code"] == norm), None)
    resolved_name = (name or "").strip() or (existing["name"] if existing else f"ETF {norm}")
    resolved_sellable = held_shares if sellable_shares is None else sellable_shares

    new_item = _clean_item(
        {
            "code": norm,
            "name": resolved_name,
            "held_shares": held_shares,
            "sellable_shares": resolved_sellable,
            "avg_cost": avg_cost,
            "note": note,
            "added_at": existing["added_at"] if existing else dt.date.today().isoformat(),
        }
    )

    if existing is not None:
        idx = items.index(existing)
        items[idx] = new_item
    else:
        items.append(new_item)

    port["items"] = items
    return save_portfolio(port, path=path)


def remove_portfolio_item(code: str, path: Optional[Path] = None) -> Dict[str, Any]:
    norm = normalize_code(code)
    port = load_portfolio(path=path)
    port["items"] = [it for it in port["items"] if it["code"] != norm]
    return save_portfolio(port, path=path)


def update_account(
    total_capital: Optional[float] = None,
    available_cash: Optional[float] = None,
    commission_rate: Optional[float] = None,
    min_commission: Optional[float] = None,
    path: Optional[Path] = None,
) -> Dict[str, Any]:
    port = load_portfolio(path=path)
    acct = port["account"]
    if total_capital is not None:
        acct["total_capital"] = max(0.0, float(total_capital))
    if available_cash is not None:
        acct["available_cash"] = max(0.0, float(available_cash))
    if commission_rate is not None:
        acct["commission_rate"] = max(0.0, float(commission_rate))
    if min_commission is not None:
        acct["min_commission"] = max(0.0, float(min_commission))
    port["account"] = acct
    return save_portfolio(port, path=path)


def evaluate_t_capability(item: Optional[Dict[str, Any]], available_cash: float) -> Dict[str, Any]:
    """Determine strict T+1 intraday trading capability for an ETF given actual holdings & cash."""
    if not item or int(item.get("held_shares", 0)) <= 0:
        return {
            "mode": "watch_only",
            "label": "空仓关注（仅提示买点）",
            "can_pos_t": False,
            "can_rev_t": False,
            "can_buy_open": available_cash >= 1000.0 or True,
            "can_sell": False,
            "hint": "当前无底仓：图上只保留低吸/趋势介入参考，严禁发出无底仓的卖出或反T提示。",
        }

    held = int(item.get("held_shares", 0))
    sellable = int(item.get("sellable_shares", 0))
    if sellable <= 0:
        return {
            "mode": "t1_locked",
            "label": "今日新买（T+1锁定）",
            "can_pos_t": False,
            "can_rev_t": False,
            "can_buy_open": available_cash >= 5000.0,
            "can_sell": False,
            "hint": f"持有 {held:,} 股但今日可卖为 0（T+1规则限制），今日仅可观察，明日方可高抛或做T。",
        }

    if available_cash < 5000.0:
        return {
            "mode": "reverse_t_only",
            "label": "全仓持仓（优先反T高抛→接回）",
            "can_pos_t": False,
            "can_rev_t": True,
            "can_buy_open": False,
            "can_sell": True,
            "hint": (
                f"当前可卖 {sellable:,} 股、闲置现金仅 ¥{available_cash:,.0f}，无法直接先买后卖(正T)。"
                "盘中仅执行反T（冲高MACD顶背离/红柱缩短时先卖 20%~30% 仓位，回落绿柱缩短/底背离再接回）；"
                "若想后续做正T，可逢高保留 20%~30% 机动现金。"
            ),
        }

    return {
        "mode": "both_t",
        "label": "持仓+机动现金（正T/反T均可）",
        "can_pos_t": True,
        "can_rev_t": True,
        "can_buy_open": True,
        "can_sell": True,
        "hint": (
            f"当前可卖 {sellable:,} 股、可用现金 ¥{available_cash:,.0f}。"
            "急跌底背离可先买后卖做正T，急拉顶背离可先卖后买做反T；单次做T建议控制在 20%~30% 仓位。"
        ),
    }


def get_portfolio_item(code: str, path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    norm = normalize_code(code)
    port = load_portfolio(path=path)
    return next((it for it in port["items"] if it["code"] == norm), None)
