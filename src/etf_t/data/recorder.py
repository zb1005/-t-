"""Continuous daily post-close data archiver, strategy evolution tracker, and optional Git uploader.

Persists lightweight Git-friendly archives under `archive/`:
- `archive/intraday_5m/YYYY-MM-DD.csv.gz` (~25 KB/day): all core + custom ETF 5m OHLCV
- `archive/intraday_1m/YYYY-MM-DD.csv.gz` (~95 KB/day): all core + custom ETF 1m OHLCV
- `archive/shares/etf_shares_history.csv`: continuously growing official + live ETF share flow table
- `archive/daily_snapshots/YYYY-MM-DD.json`: Meta-Regime, ETF phases, EOD & intraday signal summary
- `archive/signals/signals_YYYY-MM.csv`: append-only trade/signal audit log for live win-rate tracking
- `archive/evolution_log.csv`: rolling strategy performance history to monitor continuous improvement
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from etf_t.config import DEFAULT_ACCOUNT, PROJECT_ROOT, SHARES_DIR
from etf_t.data.fetcher import (
    fetch_all_daily,
    fetch_all_intraday,
    fetch_etf_shares_history,
    fetch_realtime_quotes,
)
from etf_t.data.watchlist import get_combined_universe, get_custom_codes
from etf_t.scanner.live_scanner import scan_eod_signals, scan_realtime_intraday_signals
from etf_t.strategies.intraday_t import IntradayTConfig, simulate_intraday_t_on_etf

logger = logging.getLogger(__name__)

ARCHIVE_DIR = PROJECT_ROOT / "archive"
ARCH_5M_DIR = ARCHIVE_DIR / "intraday_5m"
ARCH_1M_DIR = ARCHIVE_DIR / "intraday_1m"
ARCH_SNAP_DIR = ARCHIVE_DIR / "daily_snapshots"
ARCH_SIG_DIR = ARCHIVE_DIR / "signals"
ARCH_SHARES_PATH = ARCHIVE_DIR / "shares" / "etf_shares_history.csv"
ARCH_EVOL_PATH = ARCHIVE_DIR / "evolution_log.csv"


def _ensure_archive_dirs() -> None:
    for d in (ARCHIVE_DIR, ARCH_5M_DIR, ARCH_1M_DIR, ARCH_SNAP_DIR, ARCH_SIG_DIR, ARCH_SHARES_PATH.parent):
        d.mkdir(parents=True, exist_ok=True)


def _archive_minute_day(
    intraday_map: Dict[str, pd.DataFrame],
    out_dir: Path,
    target_day: str,
) -> int:
    """Write one trading day's minute bars across all ETFs to a compact gzipped CSV."""
    frames: List[pd.DataFrame] = []
    for code, df in intraday_map.items():
        if df is None or df.empty:
            continue
        sub = df[df["day"] == target_day]
        if sub.empty:
            continue
        part = sub[["datetime", "day", "open", "high", "low", "close", "volume", "amount"]].copy()
        part.insert(0, "code", code)
        frames.append(part)
    if not frames:
        return 0

    out_path = out_dir / f"{target_day}.csv.gz"
    fresh = pd.concat(frames, ignore_index=True)
    if out_path.exists():
        try:
            old = pd.read_csv(out_path, dtype={"code": str})
            fresh = pd.concat([old, fresh], ignore_index=True)
        except Exception:
            pass
    fresh = fresh.drop_duplicates(subset=["code", "datetime"], keep="last").sort_values(["code", "datetime"])
    fresh.to_csv(out_path, index=False, compression="gzip")
    return len(fresh)


def _append_signal_audit_log(
    trade_day: str,
    eod_scan: Dict[str, Any],
    rt_scan: Dict[str, Any],
    intraday_5m: Dict[str, pd.DataFrame],
    daily_map: Dict[str, pd.DataFrame],
) -> int:
    """Record today's EOD alerts and realized OpeningGapFade intraday T trades into monthly CSV."""
    rows: List[Dict[str, Any]] = []
    for a in eod_scan.get("active_alerts", []):
        rows.append(
            {
                "date": trade_day,
                "category": a.get("type", ""),
                "code": a.get("code", ""),
                "name": a.get("name", ""),
                "phase": a.get("phase_zh", ""),
                "strategy": a.get("signal", ""),
                "direction": "long",
                "trigger_time": f"{trade_day} 15:00:00",
                "trigger_price": a.get("ref_price", 0.0),
                "target_price": a.get("target_price", 0.0),
                "stop_price": a.get("stop_price", 0.0),
                "realized_return_pct": None,
                "realized_pnl_rmb": None,
                "note": a.get("action", ""),
            }
        )

    # Record today's realized intraday T trades on eligible ETFs for continuous live-vs-backtest audit
    eligible_codes = {
        r["code"]: r for r in rt_scan.get("etfs", []) if r.get("eligible_for_intraday_t")
    }
    t_cfg = IntradayTConfig(base_position_rmb=55_000.0, tranche_rmb=20_000.0)
    for code, r_meta in eligible_codes.items():
        idf = intraday_5m.get(code)
        if idf is None or idf.empty:
            continue
        sub = idf.tail(160)
        trades = simulate_intraday_t_on_etf(
            symbol=code,
            strategy_name="IT_Original_OpeningGapFade",
            intraday_df=sub,
            daily_df=daily_map.get(code),
            account_config=DEFAULT_ACCOUNT,
            t_config=t_cfg,
            slippage_bps=5.0,
        )
        for tr in trades:
            if tr.entry_time[:10] == trade_day:
                rows.append(
                    {
                        "date": trade_day,
                        "category": "日内T实盘复盘",
                        "code": code,
                        "name": r_meta.get("name", code),
                        "phase": r_meta.get("phase_zh", ""),
                        "strategy": "IT_Original_OpeningGapFade",
                        "direction": tr.direction,
                        "trigger_time": tr.entry_time,
                        "trigger_price": tr.entry_price,
                        "target_price": tr.exit_price,
                        "stop_price": None,
                        "realized_return_pct": tr.return_pct,
                        "realized_pnl_rmb": tr.net_pnl,
                        "note": tr.exit_reason,
                    }
                )

    if not rows:
        return 0

    month_key = trade_day[:7]
    sig_path = ARCH_SIG_DIR / f"signals_{month_key}.csv"
    df_new = pd.DataFrame(rows)
    if sig_path.exists():
        try:
            old = pd.read_csv(sig_path, dtype={"code": str})
            df_new = pd.concat([old, df_new], ignore_index=True)
        except Exception:
            pass
    df_new = df_new.drop_duplicates(
        subset=["date", "category", "code", "strategy", "trigger_time"], keep="last"
    ).sort_values(["date", "trigger_time", "code"])
    df_new.to_csv(sig_path, index=False)
    return len(rows)


def _git_commit_and_push(trade_day: str) -> Dict[str, Any]:
    """Stage archive/, config/watchlist.json, and benchmark report, commit and push to remote."""
    paths = ["archive", "config/watchlist.json", "data/reports/latest_benchmark.json"]
    existing_paths = [p for p in paths if (PROJECT_ROOT / p).exists()]
    if not existing_paths:
        return {"pushed": False, "message": "无可提交的归档文件"}

    def _run(args: List[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            args,
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=60,
        )

    _run(["git", "add", *existing_paths])
    diff_chk = _run(["git", "diff", "--cached", "--quiet"])
    if diff_chk.returncode == 0:
        return {"pushed": False, "message": "今日数据与仓库一致，无新增变更需要推送"}

    msg = f"chore(data): daily ETF archive & strategy evolution {trade_day}"
    c_res = _run(["git", "commit", "-m", msg])
    if c_res.returncode != 0:
        return {"pushed": False, "message": f"git commit 失败: {c_res.stderr.strip()}"}

    p_res = _run(["git", "push", "origin", "HEAD"])
    if p_res.returncode != 0:
        return {"pushed": False, "committed": True, "message": f"本地已提交但推送失败: {p_res.stderr.strip()}"}

    return {"pushed": True, "committed": True, "message": f"已成功提交并推送至仓库 ({msg})"}


def record_daily_snapshot(
    include_1m: bool = True,
    write_archive: bool = True,
    run_evolution: bool = False,
    push_to_git: bool = False,
) -> Dict[str, Any]:
    """Run after market close (~15:15 CST) to persist daily, 1m/5m bars, shares, signals, and evolution log."""
    _ensure_archive_dirs()
    universe = get_combined_universe()
    codes = [m.code for m in universe]

    daily_map = fetch_all_daily(universe, start_date="2021-01-01", use_cache=True)
    intraday_5m = fetch_all_intraday(codes, period="5", use_cache=False)
    intraday_1m = fetch_all_intraday(codes, period="1", use_cache=False) if include_1m else {}

    quotes = fetch_realtime_quotes(codes)
    # Determine actual latest A-share trading day from live quotes / 5m bars
    candidate_days = []
    for df in intraday_5m.values():
        if df is not None and not df.empty:
            candidate_days.append(str(df["day"].iloc[-1]))
    for q in quotes.values():
        u = str(q.get("update_time") or "")
        if len(u) >= 10 and u[0].isdigit():
            candidate_days.append(u[:10])
    trade_day = max(candidate_days) if candidate_days else dt.date.today().strftime("%Y-%m-%d")

    # Persist ETF shares (official SSE cache + today's live Tencent shares for all core & custom ETFs)
    sample_dates = daily_map["510300"]["date"].tolist() if "510300" in daily_map else [trade_day]
    shares_df = fetch_etf_shares_history(sample_dates, target_codes=codes, use_cache=True, max_days=105)
    live_share_rows = [
        {"date": trade_day, "code": code, "shares": float(q["total_shares"])}
        for code, q in quotes.items()
        if q.get("total_shares")
    ]
    if live_share_rows:
        live_df = pd.DataFrame(live_share_rows)
        shares_df = pd.concat([shares_df, live_df], ignore_index=True)
        shares_df = shares_df.drop_duplicates(subset=["date", "code"], keep="last")
        shares_df = shares_df.sort_values(["code", "date"]).reset_index(drop=True)
        shares_df.to_parquet(SHARES_DIR / "etf_shares_daily.parquet", index=False)

    arch_5m_rows = 0
    arch_1m_rows = 0
    logged_signals = 0
    evol_entry: Optional[Dict[str, Any]] = None

    if write_archive:
        arch_5m_rows = _archive_minute_day(intraday_5m, ARCH_5M_DIR, trade_day)
        if include_1m:
            arch_1m_rows = _archive_minute_day(intraday_1m, ARCH_1M_DIR, trade_day)

        # Merge and persist lightweight share history CSV in archive/
        if not shares_df.empty:
            if ARCH_SHARES_PATH.exists():
                try:
                    old_sh = pd.read_csv(ARCH_SHARES_PATH, dtype={"code": str})
                    shares_csv = pd.concat([old_sh, shares_df], ignore_index=True)
                except Exception:
                    shares_csv = shares_df.copy()
            else:
                shares_csv = shares_df.copy()
            shares_csv = shares_csv.drop_duplicates(subset=["date", "code"], keep="last").sort_values(["code", "date"])
            shares_csv.to_csv(ARCH_SHARES_PATH, index=False)

        # Daily structured snapshot (Meta-Regime + Phases + Signals)
        eod_scan = scan_eod_signals(daily_map, shares_df=shares_df, account_config=DEFAULT_ACCOUNT)
        rt_scan = scan_realtime_intraday_signals(daily_map, shares_df=shares_df, account_config=DEFAULT_ACCOUNT)
        logged_signals = _append_signal_audit_log(trade_day, eod_scan, rt_scan, intraday_5m, daily_map)

        snap_payload = {
            "trade_day": trade_day,
            "recorded_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "custom_watchlist": sorted(get_custom_codes()),
            "regime": eod_scan.get("regime"),
            "phase_summary": eod_scan.get("phase_summary"),
            "intraday_eligible_count": rt_scan.get("eligible_count"),
            "intraday_filtered_out_count": rt_scan.get("filtered_out_count"),
            "eod_alerts": eod_scan.get("active_alerts", []),
            "intraday_alerts_at_close": rt_scan.get("live_alerts", []),
            "etf_phases": [
                {
                    "code": r["code"],
                    "name": r["name"],
                    "is_custom": r["is_custom"],
                    "phase": r["phase"],
                    "phase_zh": r["phase_zh"],
                    "eligible_for_intraday_t": r["eligible_for_intraday_t"],
                    "close": r["price"],
                    "pct_chg": r["pct_chg"],
                    "vwap": r["vwap"],
                    "premium_pct": r["premium_pct"],
                }
                for r in rt_scan.get("etfs", [])
            ],
        }
        (ARCH_SNAP_DIR / f"{trade_day}.json").write_text(
            json.dumps(snap_payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    # Optionally re-run benchmark on expanded archive and append to evolution_log.csv
    if run_evolution:
        scripts_dir = str(PROJECT_ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from run_benchmark import run_full_benchmark

        rep = run_full_benchmark(slippage_bps=5.0)
        champs = rep["champions"]
        mu_m = rep["main_uptrend"][champs["best_main_uptrend"]]["metrics"]
        sw_m = rep["swing_t"][champs["best_swing_t"]]["metrics"]
        it_m = rep["intraday_t"][champs["best_intraday_t"]]["metrics"]
        cb_m = rep["combined_portfolio"]["combined_metrics"]
        cov = rep["data_coverage"]

        evol_entry = {
            "date": trade_day,
            "intraday_5m_days": cov.get("intraday_5m_days", 0),
            "sse_share_days": cov.get("sse_share_days", 0),
            "regime": rep["regime_latest"].get("regime", ""),
            "best_intraday": champs["best_intraday_t"],
            "intraday_wr_pct": it_m["win_rate_pct"],
            "intraday_pf": it_m["profit_factor"],
            "intraday_trades": it_m["num_trades"],
            "best_swing": champs["best_swing_t"],
            "swing_wr_pct": sw_m["win_rate_pct"],
            "swing_pf": sw_m["profit_factor"],
            "best_uptrend": champs["best_main_uptrend"],
            "uptrend_ret_pct": mu_m["total_return_pct"],
            "combined_ret_pct": cb_m["total_return_pct"],
            "combined_wr_pct": cb_m["win_rate_pct"],
            "combined_max_dd_pct": cb_m["max_drawdown_pct"],
            "combined_sharpe": cb_m["sharpe"],
        }
        df_ev = pd.DataFrame([evol_entry])
        if ARCH_EVOL_PATH.exists():
            try:
                old_ev = pd.read_csv(ARCH_EVOL_PATH)
                df_ev = pd.concat([old_ev, df_ev], ignore_index=True)
            except Exception:
                pass
        df_ev = df_ev.drop_duplicates(subset=["date"], keep="last").sort_values("date")
        df_ev.to_csv(ARCH_EVOL_PATH, index=False)

    git_result: Optional[Dict[str, Any]] = None
    if push_to_git:
        git_result = _git_commit_and_push(trade_day)

    return {
        "trade_day": trade_day,
        "recorded_at": dt.datetime.now().isoformat(timespec="seconds"),
        "universe_size": len(universe),
        "daily_count": len(daily_map),
        "intraday_5m_count": len(intraday_5m),
        "intraday_1m_count": len(intraday_1m),
        "archived_5m_rows": arch_5m_rows,
        "archived_1m_rows": arch_1m_rows,
        "logged_signals": logged_signals,
        "shares_rows": len(shares_df),
        "evolution": evol_entry,
        "git": git_result,
    }


def get_archive_status() -> Dict[str, Any]:
    """Summarize accumulated Git-tracked archives for display in the Web Dashboard."""
    days_5m = sorted(p.stem.replace(".csv", "") for p in ARCH_5M_DIR.glob("*.csv.gz")) if ARCH_5M_DIR.exists() else []
    days_1m = sorted(p.stem.replace(".csv", "") for p in ARCH_1M_DIR.glob("*.csv.gz")) if ARCH_1M_DIR.exists() else []
    snaps = sorted(p.stem for p in ARCH_SNAP_DIR.glob("*.json")) if ARCH_SNAP_DIR.exists() else []
    sig_files = sorted(ARCH_SIG_DIR.glob("signals_*.csv")) if ARCH_SIG_DIR.exists() else []

    total_signals = 0
    for sf in sig_files:
        try:
            total_signals += len(pd.read_csv(sf))
        except Exception:
            pass

    evolution_rows: List[Dict[str, Any]] = []
    if ARCH_EVOL_PATH.exists():
        try:
            evolution_rows = pd.read_csv(ARCH_EVOL_PATH).tail(30).to_dict(orient="records")
        except Exception:
            pass

    shares_days = 0
    if ARCH_SHARES_PATH.exists():
        try:
            shares_days = int(pd.read_csv(ARCH_SHARES_PATH)["date"].nunique())
        except Exception:
            pass

    return {
        "archived_5m_days": len(days_5m),
        "archived_1m_days": len(days_1m),
        "archived_snapshots": len(snaps),
        "latest_archived_day": snaps[-1] if snaps else (days_5m[-1] if days_5m else None),
        "archived_share_days": shares_days,
        "total_logged_signals": total_signals,
        "evolution_history": evolution_rows,
    }
