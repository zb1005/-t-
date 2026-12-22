"""AI Daily Swing Battle Plan storage, conflict-free GitHub sync & 2-second real-time rule evaluator.

Bridges two complementary worlds:
1. Cloud AI (Neon scheduled post-market / pre-market / intraday reviews) writes clear,
   scenario-based next-day ETF holding & execution directives to `config/daily_plan.json`
   and pushes to GitHub `origin/main`.
2. Local Python engine (Web dashboard + Windows desktop floating HUD) syncs
   `config/daily_plan.json` cleanly via `git fetch + git show` (zero working-tree conflicts)
   and evaluates every rule every 2 seconds against live quotes, VWAP, 5m/15m MACD,
   Dual-Engine capital flow, IOPV premium, and strict A-share T+1 constraints.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

from etf_t.config import ARCHIVE_DIR, CONFIG_DIR, PROJECT_ROOT

DAILY_PLAN_PATH = CONFIG_DIR / "daily_plan.json"
PLANS_ARCHIVE_DIR = ARCHIVE_DIR / "plans"
PLANS_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)

_PLAN_LOCK = threading.Lock()
_SYNC_LOCK = threading.Lock()
_SYNC_STATE: Dict[str, Any] = {
    "last_attempt_ts": 0.0,
    "last_sync_at": None,
    "last_status": "idle",
    "last_message": "尚未同步",
    "remote_plan_id": None,
    "syncing": False,
}


def _empty_plan() -> Dict[str, Any]:
    today = dt.date.today().isoformat()
    return {
        "schema_version": 1,
        "plan_id": f"{today}-empty",
        "trade_date": today,
        "generated_at": "",
        "updated_by": "系统默认",
        "session_tag": "待生成",
        "market_regime": {
            "stance": "等待 AI 盘后/盘前指引",
            "position_cap_pct": 80,
            "huijin_climate": "--",
            "summary": "尚未同步今日 AI 交易指引，点击「同步最新 AI 指引」或等待定时复盘推送。",
            "overnight_note": "",
        },
        "daily_forecast": {
            "market_direction": "--",
            "primary_path": "",
            "alt_path": "",
            "intraday_rhythm": [],
            "key_buy_sell_map": {},
        },
        "yesterday_audit": {
            "prev_date": "",
            "verdict": "--",
            "lesson": "",
        },
        "etf_plans": [],
    }


def load_daily_plan(path: Path = DAILY_PLAN_PATH) -> Dict[str, Any]:
    """Load the active AI daily battle plan from disk safely."""
    with _PLAN_LOCK:
        if not path.exists():
            return _empty_plan()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or "etf_plans" not in data:
                return _empty_plan()
            return data
        except Exception:
            return _empty_plan()


def save_daily_plan(plan: Dict[str, Any], path: Path = DAILY_PLAN_PATH, archive: bool = True) -> Dict[str, Any]:
    """Validate minimal schema, atomically persist `config/daily_plan.json`, and archive by trade_date."""
    if not isinstance(plan, dict):
        raise ValueError("daily_plan must be a JSON object")
    clean = dict(plan)
    clean.setdefault("schema_version", 1)
    clean.setdefault("trade_date", dt.date.today().isoformat())
    clean.setdefault("generated_at", dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    clean.setdefault("plan_id", f"{clean['trade_date']}-{int(time.time())}")
    clean.setdefault("updated_by", "Neon AI")
    clean.setdefault("session_tag", "AI交易指引")
    clean.setdefault("market_regime", {})
    clean.setdefault("daily_forecast", {})
    clean.setdefault("yesterday_audit", {})
    clean.setdefault("etf_plans", [])

    payload = json.dumps(clean, ensure_ascii=False, indent=2)
    with _PLAN_LOCK:
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(payload, encoding="utf-8")
        tmp.replace(path)
        if archive and clean.get("trade_date"):
            arch_path = PLANS_ARCHIVE_DIR / f"{clean['trade_date']}.json"
            arch_tmp = arch_path.with_suffix(".json.tmp")
            arch_tmp.write_text(payload, encoding="utf-8")
            arch_tmp.replace(arch_path)
    return clean


def toggle_plan_rule(code: str, rule_id: str, enabled: bool, path: Path = DAILY_PLAN_PATH) -> Dict[str, Any]:
    """Enable or disable a single rule inside `config/daily_plan.json`."""
    plan = load_daily_plan(path)
    found = False
    for ep in plan.get("etf_plans") or []:
        if str(ep.get("code")) == str(code):
            for r in ep.get("rules") or []:
                if str(r.get("id")) == str(rule_id):
                    r["enabled"] = bool(enabled)
                    found = True
    if not found:
        raise KeyError(f"Rule {code}/{rule_id} not found")
    return save_daily_plan(plan, path=path, archive=False)


def get_sync_state() -> Dict[str, Any]:
    with _SYNC_LOCK:
        return dict(_SYNC_STATE)


def _subprocess_no_window_kwargs() -> Dict[str, Any]:
    """Prevent Windows from flashing PowerShell/CMD windows when running git from pythonw.exe."""
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"
    kwargs: Dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "env": env,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 1)
        startupinfo.wShowWindow = 0  # SW_HIDE
        kwargs["startupinfo"] = startupinfo
    return kwargs


def _parse_github_remote_slug(remote: str = "origin", project_root: Path = PROJECT_ROOT) -> Optional[str]:
    """Extract `owner/repo` from `.git/config` purely via file I/O (zero subprocess spawned)."""
    git_cfg = project_root / ".git" / "config"
    if not git_cfg.exists():
        return None
    try:
        text = git_cfg.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return None

    in_section = False
    target_hdr = f'[remote "{remote}"]'
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("["):
            in_section = line == target_hdr
            continue
        if in_section and line.lower().startswith("url"):
            parts = line.split("=", 1)
            if len(parts) < 2:
                continue
            url = parts[1].strip()
            m = re.search(r"github\.com[:/]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?$", url)
            if m:
                return m.group(1)
    return None


_HTTP_SYNC_SKIP = False


def _fetch_remote_plan_via_http(remote: str, branch: str, timeout_sec: float = 5.0) -> Optional[Dict[str, Any]]:
    """Fetch latest `config/daily_plan.json` directly via GitHub HTTPS API (zero subprocess, zero console popup)."""
    global _HTTP_SYNC_SKIP
    if _HTTP_SYNC_SKIP:
        return None
    slug = _parse_github_remote_slug(remote=remote)
    if not slug:
        return None
    url = f"https://api.github.com/repos/{slug}/contents/config/daily_plan.json"
    try:
        resp = requests.get(
            url,
            params={"ref": branch},
            headers={
                "Accept": "application/vnd.github.v3.raw",
                "Cache-Control": "no-cache",
                "User-Agent": "etf-t-monitor/2.5.2",
            },
            timeout=min(4.0, max(2.0, timeout_sec)),
        )
        if resp.status_code in (401, 403, 404):
            # Private repo or unauthenticated API unavailable -> remember and jump directly to silent git
            _HTTP_SYNC_SKIP = True
            return None
        if resp.status_code != 200:
            return None
        data = resp.json()
        if isinstance(data, dict) and "etf_plans" in data:
            return data
    except Exception:
        return None
    return None


def sync_daily_plan_from_remote(
    remote: str = "origin",
    branch: str = "main",
    force: bool = False,
    timeout_sec: float = 12.0,
) -> Dict[str, Any]:
    """Conflict-free remote sync of ONLY `config/daily_plan.json`.

    Primary path: Pure HTTPS fetch via GitHub API (zero subprocesses, zero Windows console popups).
    Fallback path: `git fetch` + `git show` with Windows `CREATE_NO_WINDOW` + `SW_HIDE` flags.
    Never modifies any other working-tree files (e.g. `config/portfolio.json` or `archive/`).
    """
    with _SYNC_LOCK:
        if _SYNC_STATE["syncing"]:
            return dict(_SYNC_STATE)
        _SYNC_STATE["syncing"] = True
        _SYNC_STATE["last_attempt_ts"] = time.time()

    try:
        remote_plan = _fetch_remote_plan_via_http(remote=remote, branch=branch, timeout_sec=timeout_sec)

        if remote_plan is None:
            sp_kwargs = _subprocess_no_window_kwargs()
            fetch = subprocess.run(
                ["git", "fetch", remote, branch, "--quiet"],
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                **sp_kwargs,
            )
            if fetch.returncode != 0:
                err = (fetch.stderr or fetch.stdout or "git fetch failed").strip()[:160]
                with _SYNC_LOCK:
                    _SYNC_STATE.update(
                        {
                            "last_status": "error",
                            "last_message": f"拉取远端失败: {err}",
                            "syncing": False,
                        }
                    )
                    return dict(_SYNC_STATE)

            show = subprocess.run(
                ["git", "show", f"{remote}/{branch}:config/daily_plan.json"],
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                **sp_kwargs,
            )
            if show.returncode != 0:
                with _SYNC_LOCK:
                    _SYNC_STATE.update(
                        {
                            "last_status": "no_remote_plan",
                            "last_message": "远端仓库暂未推送 daily_plan.json",
                            "syncing": False,
                        }
                    )
                    return dict(_SYNC_STATE)

            remote_plan = json.loads(show.stdout)

        local_plan = load_daily_plan()
        r_gen = str(remote_plan.get("generated_at") or "")
        l_gen = str(local_plan.get("generated_at") or "")
        r_id = str(remote_plan.get("plan_id") or "")
        l_id = str(local_plan.get("plan_id") or "")

        now_str = dt.datetime.now().strftime("%H:%M:%S")
        updated = False
        if force or (r_gen and r_gen > l_gen) or (r_id and r_id != l_id and r_gen >= l_gen):
            save_daily_plan(remote_plan, archive=True)
            updated = True
            msg = f"已同步最新 AI 指引 ({remote_plan.get('trade_date')} · {remote_plan.get('session_tag', '')})"
        else:
            msg = f"已是最新指引 ({l_id or 'local'})"

        with _SYNC_LOCK:
            _SYNC_STATE.update(
                {
                    "last_sync_at": now_str,
                    "last_status": "updated" if updated else "up_to_date",
                    "last_message": msg,
                    "remote_plan_id": r_id,
                    "syncing": False,
                }
            )
            return dict(_SYNC_STATE)
    except Exception as exc:
        with _SYNC_LOCK:
            _SYNC_STATE.update(
                {
                    "last_status": "error",
                    "last_message": f"同步异常: {type(exc).__name__}",
                    "syncing": False,
                }
            )
            return dict(_SYNC_STATE)


def maybe_auto_sync_daily_plan(min_interval_sec: float = 180.0) -> None:
    """Trigger a non-blocking background remote plan sync at most once every `min_interval_sec`."""
    now = time.time()
    with _SYNC_LOCK:
        if _SYNC_STATE["syncing"]:
            return
        if (now - float(_SYNC_STATE.get("last_attempt_ts") or 0.0)) < min_interval_sec:
            return
        _SYNC_STATE["last_attempt_ts"] = now

    t = threading.Thread(target=sync_daily_plan_from_remote, kwargs={"force": False}, daemon=True, name="plan-git-sync")
    t.start()


def _extract_hhmm(update_time: str) -> str:
    s = str(update_time or "").strip()
    if len(s) >= 16 and ":" in s[11:16]:
        return s[11:16]
    if len(s) >= 5 and ":" in s[:5]:
        return s[:5]
    return ""


def _is_in_market_session(hhmm: str) -> bool:
    if not hhmm or len(hhmm) != 5:
        return False
    return ("09:30" <= hhmm <= "11:30") or ("13:00" <= hhmm <= "15:00")


def _check_macd_expr(expr: str, state: Dict[str, Any]) -> Tuple[bool, str]:
    e = (expr or "any").lower().strip()
    if e == "any":
        return True, "不限"
    bias = str(state.get("bias") or "neutral")
    cross = str(state.get("cross") or "")
    status = str(state.get("status") or "--")
    is_gold = "金叉" in cross
    is_dead = "死叉" in cross

    if e == "bull":
        ok = bias == "bull" or is_gold
    elif e == "bull_or_turn":
        ok = bias in ("bull", "caution_low") or is_gold
    elif e == "bear":
        ok = bias == "bear" or is_dead
    elif e == "bear_or_turn":
        ok = bias in ("bear", "caution_high") or is_dead
    elif e == "golden_cross":
        ok = is_gold
    elif e == "dead_cross":
        ok = is_dead
    elif e == "not_bear":
        ok = bias != "bear"
    elif e == "not_bull":
        ok = bias != "bull"
    else:
        ok = True
    return ok, status


def _check_flow_expr(expr: str, capital_flow: Optional[Dict[str, Any]]) -> Tuple[bool, str]:
    e = (expr or "any").lower().strip()
    if e == "any":
        return True, "不限"
    diag = (capital_flow or {}).get("diagnosis") or {}
    eb = (capital_flow or {}).get("engine_b") or {}
    tone = str(diag.get("tone") or "neutral")
    tag = str(diag.get("tag") or "中性")
    net_wan = float(eb.get("main_net_wan") or 0.0)

    if e == "not_dump":
        ok = tone != "bear_dump"
    elif e == "inflow":
        ok = tone in ("bull_rally", "bull_dip") or net_wan > 0
    elif e == "outflow":
        ok = tone in ("warn_high", "bear_dump") or net_wan < 0
    elif e == "not_rally":
        ok = tone != "bull_rally"
    else:
        ok = True
    return ok, f"{tag}({net_wan:+.0f}万)"


def evaluate_plan_rule(
    rule: Dict[str, Any],
    *,
    code: str,
    quote: Dict[str, Any],
    m5_state: Dict[str, Any],
    m15_state: Dict[str, Any],
    capital_flow: Optional[Dict[str, Any]],
    cap: Dict[str, Any],
    plan_id: str,
    trade_date: str,
    allow_off_hours_eval: bool = False,
) -> Dict[str, Any]:
    """Evaluate one AI battle-plan rule against live market state with per-condition transparency."""
    enabled = bool(rule.get("enabled", True))
    action_side = str(rule.get("action_side") or "info").lower()
    can_sell = cap.get("mode") in ("reverse_t_only", "both_t")

    price = float(quote.get("price") or 0.0)
    vwap = float(quote.get("vwap") or 0.0)
    prem = quote.get("premium_pct")
    ts = str(quote.get("update_time") or "")
    q_day = ts[:10] if len(ts) >= 10 else ""
    hhmm = _extract_hhmm(ts)

    checks: List[Dict[str, Any]] = []
    cond = rule.get("conditions") or {}

    # 1. Strict A-share T+1 check
    t1_blocked = action_side in ("sell", "stop") and not can_sell
    if t1_blocked:
        checks.append({"name": "T+1持仓权限", "passed": False, "detail": "空仓或今日T+1锁定不可卖"})
    else:
        checks.append({"name": "T+1持仓权限", "passed": True, "detail": "允许执行"})

    # 2. Price zone check & exact signed distance
    p_min = cond.get("price_min")
    p_max = cond.get("price_max")
    price_ok = False
    dist_pct: Optional[float] = None
    if price > 0:
        lo_ok = True if p_min is None else (price >= float(p_min) - 1e-6)
        hi_ok = True if p_max is None else (price <= float(p_max) + 1e-6)
        price_ok = lo_ok and hi_ok
        if price_ok:
            dist_pct = 0.0
        elif p_min is not None and price < float(p_min):
            dist_pct = round((float(p_min) / price - 1.0) * 100.0, 2)
        elif p_max is not None and price > float(p_max):
            dist_pct = round((float(p_max) / price - 1.0) * 100.0, 2)

        if p_min is not None and p_max is not None:
            band_str = f"{float(p_min):.3f}~{float(p_max):.3f}"
        elif p_min is not None:
            band_str = f"≥{float(p_min):.3f}"
        elif p_max is not None:
            band_str = f"≤{float(p_max):.3f}"
        else:
            band_str = "不限"
            price_ok = True
            dist_pct = 0.0
        p_detail = f"现价 {price:.3f} vs 目标 {band_str}" + (f" (差{dist_pct:+.2f}%)" if dist_pct else " (已入区)")
    else:
        p_detail = "等待实时报价"
    checks.append({"name": "目标价位", "passed": price_ok, "detail": p_detail})

    # 3. VWAP relation
    vwap_rel = str(cond.get("vwap_rel") or "any").lower()
    if vwap_rel != "any":
        if price > 0 and vwap > 0:
            if vwap_rel == "above":
                v_ok = price >= vwap * 0.999
                v_lbl = f"需≥VWAP({vwap:.3f})"
            elif vwap_rel == "below":
                v_ok = price <= vwap * 1.001
                v_lbl = f"需≤VWAP({vwap:.3f})"
            elif vwap_rel == "near":
                v_ok = abs(price / vwap - 1.0) <= 0.005
                v_lbl = f"需贴近VWAP({vwap:.3f}±0.5%)"
            else:
                v_ok = True
                v_lbl = "不限"
        else:
            v_ok = False
            v_lbl = "等待VWAP"
        checks.append({"name": "VWAP分水岭", "passed": v_ok, "detail": v_lbl})

    # 4. 5m & 15m MACD confirmation
    m5_expr = str(cond.get("m5_macd") or "any")
    if m5_expr.lower() != "any":
        m5_ok, m5_det = _check_macd_expr(m5_expr, m5_state)
        checks.append({"name": "5m MACD", "passed": m5_ok, "detail": f"要求[{m5_expr}] · 现[{m5_det}]"})

    m15_expr = str(cond.get("m15_macd") or "any")
    if m15_expr.lower() != "any":
        m15_ok, m15_det = _check_macd_expr(m15_expr, m15_state)
        checks.append({"name": "15m MACD", "passed": m15_ok, "detail": f"要求[{m15_expr}] · 现[{m15_det}]"})

    # 5. Dual-Engine Capital Flow guard
    flow_expr = str(cond.get("flow_guard") or "any")
    if flow_expr.lower() != "any":
        fl_ok, fl_det = _check_flow_expr(flow_expr, capital_flow)
        checks.append({"name": "重仓主力资金", "passed": fl_ok, "detail": fl_det})

    # 6. IOPV Premium guard
    max_prem = cond.get("max_premium_pct")
    min_prem = cond.get("min_premium_pct")
    if max_prem is not None or min_prem is not None:
        if prem is None:
            pr_ok = True
            pr_det = "IOPV待更新(放行)"
        else:
            pf = float(prem)
            pr_ok = (max_prem is None or pf <= float(max_prem)) and (min_prem is None or pf >= float(min_prem))
            pr_det = f"IOPV {pf:+.2f}%"
        checks.append({"name": "IOPV折溢价", "passed": pr_ok, "detail": pr_det})

    # 7. Trading session & time window check (prevent off-hours false chimes!)
    tw = rule.get("time_window") or ["09:40", "14:55"]
    tw_start = str(tw[0]) if len(tw) >= 1 else "09:40"
    tw_end = str(tw[1]) if len(tw) >= 2 else "14:55"
    # Verify quote is from active trading session (and matches plan trade_date if trade_date is today)
    now_hhmm = dt.datetime.now().strftime("%H:%M")
    in_session = allow_off_hours_eval or (_is_in_market_session(hhmm) and _is_in_market_session(now_hhmm))
    in_window = bool(hhmm and (tw_start <= hhmm <= tw_end)) if not allow_off_hours_eval else True
    day_match = allow_off_hours_eval or (not trade_date) or (not q_day) or (q_day >= trade_date)
    time_ok = in_session and in_window and day_match
    if not in_session:
        t_det = f"休市/盘前等待开盘 ({tw_start}~{tw_end})"
    elif not day_match:
        t_det = f"报价日期 {q_day} 早于计划日 {trade_date}"
    elif not in_window:
        t_det = f"当前 {hhmm} 不在窗口 {tw_start}~{tw_end}"
    else:
        t_det = f"窗口内 ({tw_start}~{tw_end})"
    checks.append({"name": "执行时间窗", "passed": time_ok, "detail": t_det})

    non_time_passed = all(c["passed"] for c in checks[:-1])
    all_passed = all(c["passed"] for c in checks)

    if not enabled:
        status = "disabled"
        triggered = False
    elif t1_blocked:
        status = "blocked_t1"
        triggered = False
    elif all_passed:
        status = "triggered"
        triggered = True
    elif not in_session or not day_match:
        status = "waiting_open"
        triggered = False
    elif dist_pct is not None and abs(dist_pct) <= 0.65 and non_time_passed:
        status = "approaching"
        triggered = False
    elif dist_pct is not None and abs(dist_pct) <= 0.65:
        status = "approaching"
        triggered = False
    else:
        status = "waiting"
        triggered = False

    signal_obj: Optional[Dict[str, Any]] = None
    if triggered:
        mm_num = int(hhmm[3:5]) if len(hhmm) == 5 and hhmm[3:5].isdigit() else 0
        slot = f"{hhmm[:2]}:{'00' if mm_num < 30 else '30'}" if len(hhmm) == 5 else "live"
        sound_side = "warn" if action_side == "stop" else ("sell" if action_side == "sell" else "buy")
        prefix = "🚨AI防守" if action_side == "stop" else "★AI指引"
        signal_obj = {
            "side": sound_side,
            "is_plan": True,
            "action_side": action_side,
            "signal_key": f"plan:{plan_id}:{code}:{rule.get('id', 'r')}:{slot}",
            "badge": f"{prefix}·{rule.get('action_label', '执行计划')}",
            "title": f"[{rule.get('scenario', 'AI指引')}] {rule.get('action_label', '')} ({rule.get('position_sizing', '')})",
            "price": round(price, 4),
            "reason": f"{rule.get('rationale', '')} | 失效红线: {rule.get('invalidation', '无')}",
        }

    return {
        **rule,
        "status": status,
        "triggered": triggered,
        "distance_pct": dist_pct,
        "checks": checks,
        "signal": signal_obj,
    }


_LIVE_CTX_LOCK = threading.Lock()
_LIVE_CTX_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}
_BG_REFRESHING: set[str] = set()
_CTX_TTL_SEC = 30.0


def _refresh_plan_etf_ctx_bg(code: str) -> None:
    """Refresh 5m/15m MACD states and Dual-Engine capital flow for one ETF off the request thread."""
    try:
        from etf_t.analysis.capital_flow import build_live_capital_flow
        from etf_t.analysis.macd_t import describe_macd_state
        from etf_t.config import ETF_LEADER_STOCKS
        from etf_t.data.fetcher import fetch_intraday_bars, fetch_realtime_quotes

        q_codes = [code] + list(ETF_LEADER_STOCKS.get(code, []))
        quotes = fetch_realtime_quotes(q_codes)
        m5_df = fetch_intraday_bars(code, period="5", use_cache=True, max_cache_age_minutes=1.0)
        m15_df = fetch_intraday_bars(code, period="15", use_cache=True, max_cache_age_minutes=2.0)
        ctx = {
            "m5_state": describe_macd_state(m5_df),
            "m15_state": describe_macd_state(m15_df),
            "capital_flow": build_live_capital_flow(code, quotes=quotes, sina_ttl_sec=20.0),
        }
        with _LIVE_CTX_LOCK:
            _LIVE_CTX_CACHE[code] = (time.time(), ctx)
    except Exception:
        pass
    finally:
        with _LIVE_CTX_LOCK:
            _BG_REFRESHING.discard(code)


def _get_swr_etf_ctx(
    code: str,
    provided_struct: Optional[Dict[str, Any]] = None,
    provided_flow: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Non-blocking Stale-While-Revalidate lookup for 5m/15m MACD & capital flow (always <1ms)."""
    now = time.time()
    if provided_struct is not None or provided_flow is not None:
        with _LIVE_CTX_LOCK:
            prev = (_LIVE_CTX_CACHE.get(code) or (0.0, {}))[1]
            merged = {
                "m5_state": (provided_struct or {}).get("m5_state") or prev.get("m5_state") or {"status": "--", "bias": "neutral"},
                "m15_state": (provided_struct or {}).get("m15_state") or prev.get("m15_state") or {"status": "--", "bias": "neutral"},
                "capital_flow": provided_flow if provided_flow is not None else prev.get("capital_flow"),
            }
            if provided_struct is not None and provided_flow is not None:
                _LIVE_CTX_CACHE[code] = (now, merged)
            return merged

    need_bg = False
    cached_ctx: Optional[Dict[str, Any]] = None
    with _LIVE_CTX_LOCK:
        hit = _LIVE_CTX_CACHE.get(code)
        if hit:
            ts, cached_ctx = hit
            if (now - ts) >= _CTX_TTL_SEC and code not in _BG_REFRESHING:
                _BG_REFRESHING.add(code)
                need_bg = True
        elif code not in _BG_REFRESHING:
            _BG_REFRESHING.add(code)
            need_bg = True

    if need_bg:
        threading.Thread(target=_refresh_plan_etf_ctx_bg, args=(code,), daemon=True, name=f"plan-ctx-{code}").start()

    if cached_ctx is not None:
        return cached_ctx
    return {
        "m5_state": {"status": "后台预热中", "bias": "neutral"},
        "m15_state": {"status": "后台预热中", "bias": "neutral"},
        "capital_flow": None,
    }


def evaluate_daily_plan_live(
    plan: Optional[Dict[str, Any]] = None,
    quotes: Optional[Dict[str, Dict[str, Any]]] = None,
    structs: Optional[Dict[str, Dict[str, Any]]] = None,
    capital_flows: Optional[Dict[str, Dict[str, Any]]] = None,
    caps: Optional[Dict[str, Dict[str, Any]]] = None,
    auto_sync: bool = True,
) -> Dict[str, Any]:
    """Evaluate active AI daily plan in <200ms using non-blocking 30s SWR background cache for klines/L2."""
    if auto_sync:
        maybe_auto_sync_daily_plan(min_interval_sec=180.0)

    active_plan = plan if plan is not None else load_daily_plan()
    etf_plans = active_plan.get("etf_plans") or []
    codes = [str(ep.get("code")) for ep in etf_plans if ep.get("code")]

    from etf_t.data.fetcher import fetch_realtime_quotes
    from etf_t.data.portfolio import evaluate_t_capability, get_portfolio_item, load_portfolio

    # Only fetch lightweight ETF + SH/SZ index quotes on the hot request path (~150ms); L2 leaders refresh in background!
    if quotes is None:
        req_codes = list(dict.fromkeys(codes + ["sh000001", "sz399001"]))
        quotes = fetch_realtime_quotes(req_codes) if req_codes else {}

    vol_pacing: Optional[Dict[str, Any]] = None
    try:
        from etf_t.analysis.market_pack import get_intraday_market_volume_pacing

        vol_pacing = get_intraday_market_volume_pacing(quotes=quotes, blocking_profile=False)
    except Exception:
        vol_pacing = None

    port = load_portfolio()
    acct = port["account"]

    evaluated_etfs: List[Dict[str, Any]] = []
    triggered_signals: List[Dict[str, Any]] = []
    total_rules = 0
    triggered_count = 0
    approaching_count = 0

    for ep in etf_plans:
        code = str(ep.get("code") or "")
        if not code:
            continue
        q = quotes.get(code, {})
        if caps and code in caps:
            cap = caps[code]
        else:
            item = get_portfolio_item(code)
            cap = evaluate_t_capability(item, acct["available_cash"])

        ctx = _get_swr_etf_ctx(
            code,
            provided_struct=(structs.get(code) if structs else None),
            provided_flow=(capital_flows.get(code) if capital_flows else None),
        )
        m5_st = ctx["m5_state"]
        m15_st = ctx["m15_state"]
        cf = ctx["capital_flow"]

        eval_rules: List[Dict[str, Any]] = []
        for r in ep.get("rules") or []:
            total_rules += 1
            ev = evaluate_plan_rule(
                r,
                code=code,
                quote=q,
                m5_state=m5_st,
                m15_state=m15_st,
                capital_flow=cf,
                cap=cap,
                plan_id=str(active_plan.get("plan_id") or ""),
                trade_date=str(active_plan.get("trade_date") or ""),
            )
            eval_rules.append(ev)
            if ev["triggered"]:
                triggered_count += 1
                if ev.get("signal"):
                    triggered_signals.append({"code": code, "name": ep.get("name") or q.get("name") or code, **ev["signal"]})
            elif ev["status"] == "approaching":
                approaching_count += 1

        order_map = {"triggered": 0, "approaching": 1, "waiting": 2, "waiting_open": 3, "blocked_t1": 4, "disabled": 5}
        eval_rules.sort(key=lambda x: (order_map.get(x["status"], 9), int(x.get("priority", 99))))

        evaluated_etfs.append(
            {
                **ep,
                "live_price": float(q.get("price") or 0.0),
                "live_pct_chg": float(q.get("pct_chg") or 0.0),
                "live_vwap": q.get("vwap"),
                "live_update_time": q.get("update_time", ""),
                "cap_mode": cap["mode"],
                "m5_status": m5_st.get("status", "--"),
                "m15_status": m15_st.get("status", "--"),
                "flow_tag": ((cf or {}).get("diagnosis") or {}).get("tag", "--"),
                "rules": eval_rules,
                "top_signal": next((r["signal"] for r in eval_rules if r.get("triggered") and r.get("signal")), None),
            }
        )

    return {
        **active_plan,
        "etf_plans": evaluated_etfs,
        "summary_counts": {
            "total_rules": total_rules,
            "triggered": triggered_count,
            "approaching": approaching_count,
        },
        "triggered_signals": triggered_signals,
        "market_volume_pacing": vol_pacing,
        "sync_state": get_sync_state(),
        "evaluated_at": dt.datetime.now().strftime("%H:%M:%S"),
    }
