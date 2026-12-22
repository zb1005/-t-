#!/usr/bin/env python3
"""Backtest CLI for A-share ETF 5m Intraday T Strategy (v2.3.1 Legacy vs v2.4.0 Dual-Resonance).

Strictly zero-lookahead, calling the EXACT production signal engine in `etf_t.analysis.macd_t`:
- Every signal emitted at closed bar `i` executes at next bar open `open[i + 1]`.
- Only complete 48-bar A-share trading days are scored (earlier bars still warm up EMA/MACD/ATR).
- Any unclosed intraday T leg is force-closed at the 14:55 bar open (`closed_by = "eod"`).
- Default round-trip cost = 5 bps (万0.5免5双边 1 bps + 4 bps 滑点; customizable via --cost-bps).

Examples:
    PYTHONPATH=src python scripts/backtest_intraday_t.py --code 159558 --show-trades
    PYTHONPATH=src python scripts/backtest_intraday_t.py --all
    PYTHONPATH=src python scripts/backtest_intraday_t.py --all --cost-bps 10
"""
from __future__ import annotations

import argparse
import glob
import os
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from etf_t.analysis.macd_t import (
    _bind_markers_to_position,
    _detect_raw_macd_candidates,
    compute_macd_frame,
    generate_intraday_t_markers,
)
from etf_t.analysis.market_pack import CORE_BROAD_ETFS, build_market_intraday_context_from_frames
from etf_t.data.portfolio import evaluate_t_capability

ETF_PREFIXES = ("159", "510", "512", "513", "515", "516", "518", "560", "561", "562", "563", "588")


def _load_5m_for_code(code: str, data_dir: Path, archive_dir: Path) -> Optional[pd.DataFrame]:
    frames: List[pd.DataFrame] = []
    main_pq = data_dir / f"{code}_5m.parquet"
    if main_pq.exists():
        frames.append(pd.read_parquet(main_pq))
    if archive_dir.exists():
        for apq in sorted(archive_dir.glob(f"{code}_*.parquet")):
            try:
                frames.append(pd.read_parquet(apq))
            except Exception:
                continue
    if not frames:
        return None
    df = pd.concat(frames, ignore_index=True)
    df = df.drop_duplicates(subset=["datetime"]).sort_values("datetime").reset_index(drop=True)
    if "day" not in df.columns:
        df["day"] = df["datetime"].astype(str).str.slice(0, 10)
    day_counts = df.groupby("day").size()
    full_days = set(day_counts[day_counts == 48].index)
    if not full_days:
        return None
    df = compute_macd_frame(df, is_intraday=True)
    df["is_full_day"] = df["day"].isin(full_days)
    return df


def load_universe(
    codes: Optional[List[str]] = None,
    min_full_days: int = 35,
    root: Path = Path("."),
) -> Dict[str, pd.DataFrame]:
    data_dir = root / "data" / "intraday"
    archive_dir = root / "archive" / "intraday_5m"

    if codes:
        target_codes = [c.strip() for c in codes if c.strip()]
    else:
        found = set()
        for f in glob.glob(str(data_dir / "*_5m.parquet")):
            c = os.path.basename(f).split("_")[0]
            if c.startswith(ETF_PREFIXES):
                found.add(c)
        target_codes = sorted(found)

    out: Dict[str, pd.DataFrame] = {}
    for c in target_codes:
        df = _load_5m_for_code(c, data_dir, archive_dir)
        if df is None:
            continue
        n_full = int(df.loc[df["is_full_day"], "day"].nunique())
        if codes or n_full >= min_full_days:
            out[c] = df
    return out


def build_backtest_market_context(
    data: Dict[str, pd.DataFrame],
    root: Path = Path("."),
) -> Dict[tuple[str, str], Dict[str, Any]]:
    """Build strictly causal 4-core-ETF market context (510300/159915/588000/512100) for backtest."""
    data_dir = root / "data" / "intraday"
    archive_dir = root / "archive" / "intraday_5m"
    ctx_frames: Dict[str, pd.DataFrame] = {}
    for c in CORE_BROAD_ETFS:
        if c in data:
            ctx_frames[c] = data[c]
        else:
            df = _load_5m_for_code(c, data_dir, archive_dir)
            if df is not None:
                ctx_frames[c] = df
    return build_market_intraday_context_from_frames(ctx_frames)


def simulate_markers(
    data: Dict[str, pd.DataFrame],
    mode: str = "reverse_t_only",
    version: str = "v27",
    cost_bps: float = 5.0,
    is_cutoff: Optional[str] = None,
    market_ctx: Optional[Dict[tuple[str, str], Dict[str, Any]]] = None,
) -> pd.DataFrame:
    """Simulate round-trip T trades strictly from production markers at next-bar open."""
    if mode == "reverse_t_only":
        cap = evaluate_t_capability({"held_shares": 200_000, "sellable_shares": 200_000}, available_cash=0.0)
    else:
        cap = evaluate_t_capability({"held_shares": 100_000, "sellable_shares": 100_000}, available_cash=100_000.0)

    cost_rt = cost_bps / 10_000.0
    trades: List[Dict[str, Any]] = []

    # Determine auto 50/50 chronological split if is_cutoff not provided
    all_days = sorted({d for df in data.values() for d in df.loc[df["is_full_day"], "day"].unique()})
    cutoff = is_cutoff or (all_days[len(all_days) // 2] if all_days else "9999-12-31")

    for code, df in data.items():
        if version == "v27":
            markers = generate_intraday_t_markers(
                df,
                cap,
                window_start_idx=0,
                enable_bull_trap=True,
                bull_trap_only=False,
                market_ctx=market_ctx,
                enable_expanding_shield=True,
            )
        elif version == "bull_trap_v27":
            markers = generate_intraday_t_markers(
                df,
                cap,
                window_start_idx=0,
                enable_bull_trap=True,
                bull_trap_only=True,
                market_ctx=market_ctx,
                enable_expanding_shield=True,
            )
        elif version == "v26":
            markers = generate_intraday_t_markers(
                df,
                cap,
                window_start_idx=0,
                enable_bull_trap=True,
                bull_trap_only=False,
                market_ctx=None,
                enable_expanding_shield=False,
            )
        elif version == "bull_trap":
            markers = generate_intraday_t_markers(
                df,
                cap,
                window_start_idx=0,
                enable_bull_trap=True,
                bull_trap_only=True,
                market_ctx=None,
                enable_expanding_shield=False,
            )
        elif version == "v24":
            markers = generate_intraday_t_markers(
                df,
                cap,
                window_start_idx=0,
                enable_bull_trap=False,
                bull_trap_only=False,
                market_ctx=None,
                enable_expanding_shield=False,
            )
        else:
            raw = _detect_raw_macd_candidates(df, is_intraday=True)
            markers = _bind_markers_to_position(raw, cap, is_intraday=True, window_start_idx=0)

        ts_to_idx = {str(t): idx for idx, t in enumerate(df["datetime"].astype(str))}
        full_days = set(df.loc[df["is_full_day"], "day"].unique())
        day_indices = df.groupby("day").indices

        by_day: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for m in markers:
            if m.get("type") not in ("buy", "sell"):
                continue
            day = str(m["time"])[:10]
            if day in full_days:
                by_day[day].append(m)

        for day, ms in sorted(by_day.items()):
            d_idxs = day_indices[day]
            eod_idx = int(d_idxs[-2])  # 14:55 bar open
            eod_open = float(df["open"].iloc[eod_idx])

            open_leg = None
            for m in ms:
                sig_idx = m.get("idx") if isinstance(m.get("idx"), int) else ts_to_idx.get(str(m["time"]))
                if sig_idx is None or sig_idx + 1 > eod_idx:
                    continue
                fill_idx = sig_idx + 1
                fill_px = float(df["open"].iloc[fill_idx])
                if open_leg is None:
                    open_leg = (m["type"], fill_idx, fill_px, m["label"], str(m["time"]))
                elif m["type"] != open_leg[0]:
                    eside, eidx, epx, etag, etime = open_leg
                    gross = (epx / fill_px - 1.0) if eside == "sell" else (fill_px / epx - 1.0)
                    net = gross - cost_rt
                    closed_by = m.get("exit_kind") or "signal"
                    trades.append(
                        {
                            "code": code,
                            "day": day,
                            "split": "IS" if day <= cutoff else "OOS",
                            "side": eside,
                            "entry_tag": etag,
                            "exit_tag": m["label"],
                            "entry_time": etime,
                            "exit_time": str(m["time"]),
                            "entry_px": epx,
                            "exit_px": fill_px,
                            "bars_held": fill_idx - eidx,
                            "gross_pct": gross * 100.0,
                            "net_pct": net * 100.0,
                            "closed_by": closed_by,
                        }
                    )
                    open_leg = None

            if open_leg is not None:
                eside, eidx, epx, etag, etime = open_leg
                gross = (epx / eod_open - 1.0) if eside == "sell" else (eod_open / epx - 1.0)
                net = gross - cost_rt
                trades.append(
                    {
                        "code": code,
                        "day": day,
                        "split": "IS" if day <= cutoff else "OOS",
                        "side": eside,
                        "entry_tag": etag,
                        "exit_tag": "14:55平T",
                        "entry_time": etime,
                        "exit_time": f"{day} 14:55:00",
                        "entry_px": epx,
                        "exit_px": eod_open,
                        "bars_held": eod_idx - eidx,
                        "gross_pct": gross * 100.0,
                        "net_pct": net * 100.0,
                        "closed_by": "eod",
                    }
                )

    return pd.DataFrame(trades)


def summarize_trades(tdf: pd.DataFrame) -> Dict[str, Any]:
    if tdf.empty:
        return {"n": 0, "wr": 0.0, "gross_wr": 0.0, "avg": 0.0, "cum": 0.0, "pf": 0.0, "eod_rate": 0.0, "stop_rate": 0.0}
    wins = float(tdf.loc[tdf["net_pct"] > 0, "net_pct"].sum())
    losses = float(abs(tdf.loc[tdf["net_pct"] <= 0, "net_pct"].sum()))
    return {
        "n": int(len(tdf)),
        "wr": round(float((tdf["net_pct"] > 0).mean() * 100.0), 1),
        "gross_wr": round(float((tdf["gross_pct"] > 0).mean() * 100.0), 1),
        "avg": round(float(tdf["net_pct"].mean()), 3),
        "cum": round(float(tdf["net_pct"].sum()), 2),
        "pf": round(wins / losses, 2) if losses > 0 else 99.0,
        "eod_rate": round(float((tdf["closed_by"] == "eod").mean() * 100.0), 1),
        "stop_rate": round(float((tdf["closed_by"] == "stop").mean() * 100.0), 1),
    }


def _print_row(label: str, s: Dict[str, Any]) -> None:
    print(
        f"  {label:28s} | N={s['n']:4d} | 净胜率={s['wr']:5.1f}% (毛{s['gross_wr']:5.1f}%) "
        f"| 均笔={s['avg']:+6.3f}% | 累计={s['cum']:+7.2f}% | PF={s['pf']:4.2f} "
        f"| 尾盘平T={s['eod_rate']:4.1f}% 止损={s['stop_rate']:4.1f}%"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Backtest A-share ETF 5m Intraday T Strategy (v2.3.1 -> v2.7.0)")
    parser.add_argument("--code", type=str, default=None, help="Single ETF code (e.g. 159558). Omit or use --all for all cached ETFs.")
    parser.add_argument("--all", action="store_true", help="Run across all full-history ETFs in data/intraday/")
    parser.add_argument("--mode", choices=["reverse_t_only", "both_t", "all"], default="all")
    parser.add_argument("--cost-bps", type=float, default=5.0, help="Round-trip cost in bps (default 5.0 = 万0.5*2 + 4bps slippage)")
    parser.add_argument("--is-cutoff", type=str, default="2026-11-16", help="Date cutoff separating In-Sample vs Out-of-Sample")
    parser.add_argument("--show-trades", action="store_true", help="Print trade-by-trade log for v2.7.0")
    args = parser.parse_args()

    codes = [args.code] if (args.code and not args.all) else None
    data = load_universe(codes=codes)
    if not data:
        print("未找到可用的完整48根5分钟ETF历史数据（data/intraday/*_5m.parquet）。")
        return

    market_ctx = build_backtest_market_context(data)

    n_etf_days = sum(int(df.loc[df["is_full_day"], "day"].nunique()) for df in data.values())
    all_days = sorted({d for df in data.values() for d in df.loc[df["is_full_day"], "day"].unique()})
    print(
        f"=== 日内做T回测引擎 (次根开盘成交 · 零未来函数 · 双边成本 {args.cost_bps:.1f} bps · 14:55强制平T) ==="
    )
    print(
        f"标的数: {len(data)} 只 | 完整交易日: {len(all_days)} 天 ({all_days[0]} ~ {all_days[-1]}) "
        f"| 总样本: {n_etf_days} ETF-日 | IS/OOS分界: {args.is_cutoff} | 市场量能上下文: {len(market_ctx)} 条5m切片"
    )

    modes = ["reverse_t_only", "both_t"] if args.mode == "all" else [args.mode]
    for mode in modes:
        mode_cn = "全仓底仓·反T模式 (reverse_t_only)" if mode == "reverse_t_only" else "持仓+现金·双向做T模式 (both_t)"
        print(f"\n-------------------- {mode_cn} --------------------")
        versions = [
            ("v23", "旧版 v2.3.1 (逆势极值)"),
            ("v24", "基线 v2.4.0 (双周期共振)"),
            ("bull_trap", "v2.6.0 独立诱多模块 (单票5日浮盈)"),
            ("v26", "v2.6.0 综合版 (双周期 + 单票诱多)"),
            ("bull_trap_v27", "v2.7.0 多因子独立诱多 (量能×宽基×5日浮盈×15m ≥75分)"),
            ("v27", "最新 v2.7.0 综合版 (多因子诱多 + 放量洗盘护盾)"),
        ] if mode == "reverse_t_only" else [
            ("v23", "旧版 v2.3.1 (逆势极值)"),
            ("v24", "基线 v2.4.0 (双周期共振)"),
            ("v26", "v2.6.0 综合版 (双周期 + 单票诱多)"),
            ("v27", "最新 v2.7.0 综合版 (多因子诱多 + 放量洗盘护盾)"),
        ]
        for ver, vname in versions:
            tdf = simulate_markers(
                data,
                mode=mode,
                version=ver,
                cost_bps=args.cost_bps,
                is_cutoff=args.is_cutoff,
                market_ctx=market_ctx,
            )
            print(f"[{vname}]")
            _print_row("全样本 (ALL)", summarize_trades(tdf))
            _print_row("样本内 (IS)", summarize_trades(tdf[tdf["split"] == "IS"]))
            _print_row("样本外盲测 (OOS)", summarize_trades(tdf[tdf["split"] == "OOS"]))
            if "159558" in data and len(data) > 1:
                t15 = tdf[tdf["code"] == "159558"]
                _print_row("↳ 159558 全样本", summarize_trades(t15))
                _print_row("↳ 159558 样本外 (OOS)", summarize_trades(t15[t15["split"] == "OOS"]))
            if args.show_trades and ver in ("v27", "bull_trap_v27") and not tdf.empty:
                print(f"\n  [{vname} 逐笔明细]")
                cols = ["code", "entry_time", "exit_time", "side", "entry_tag", "exit_tag", "entry_px", "exit_px", "net_pct"]
                print(tdf[cols].to_string(index=False))


if __name__ == "__main__":
    main()
