#!/usr/bin/env python3
"""Fetch objective A-share ETF market + National Team + portfolio data pack for daily AI review.

Usage:
    PYTHONPATH=src python scripts/fetch_review_pack.py
    PYTHONPATH=src python scripts/fetch_review_pack.py --fast   # skip 1,500+ full-market scan
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from etf_t.analysis.market_pack import build_daily_review_pack
from etf_t.config import ARCHIVE_DIR


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch objective A-share ETF review data pack.")
    parser.add_argument("--fast", action="store_true", help="Skip full 1,500+ ETF scan for faster output.")
    parser.add_argument("--no-cache", action="store_true", help="Force fresh network fetch.")
    parser.add_argument("--save", action="store_true", help="Save JSON snapshot under archive/review_packs/.")
    args = parser.parse_args()

    pack = build_daily_review_pack(include_full_market=not args.fast, use_cache=not args.no_cache)

    if args.save:
        out_dir = ARCHIVE_DIR / "review_packs"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{pack['trade_date']}.json"
        out_path.write_text(json.dumps(pack, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Saved review pack -> {out_path}")

    # Print concise human/AI-readable objective summary
    print(f"=== A股ETF客观复盘数据包 ({pack['trade_date']}, 生成于 {pack['generated_at']}) ===")

    nt = pack["national_team"]
    rad = nt["radar"]
    ps = nt.get("position_structure", {})
    ra = nt.get("risk_appetite", {})
    if ra:
        print(f"\n[0] 中央汇金持仓 → A股风险偏好气候（日趋势总定调）: {ra.get('label')} | 风险偏好={ra.get('risk_appetite_level')}")
        print(f"  * 客观数据: {ra.get('summary')}")
        print(f"  * 日趋势指引: {ra.get('daily_trend_guidance')}")
        print(f"  * 做T纪律提示: {ra.get('t_discipline_hint')}")

    print("\n[1] 主要指数")
    for idx in pack["indices"]:
        print(f"  {idx['name']:<6} {idx['price']} ({idx['pct_chg']:+.2f}%) 成交 {idx['amount_yi']}亿")

    print(f"\n[2] 国家队(中央汇金)五维雷达: {rad['score']}/100 ({rad['level']} · {rad['direction']})")
    if ps:
        print(
            f"  * 总仓位水位(相对2025年末=100%): {ps['total_position_level_pct']:.1f}% "
            f"(近20日 {ps['level_delta_20d_pct']:+.2f}pct | 近1年 {ps.get('level_delta_1y_pct', 0.0):+.2f}pct | 估算市值 {ps['est_current_mv_yi']:,.1f}亿)"
        )
        grp_str = " | ".join(
            f"{g['group']}:{g['current_weight_pct']:.1f}%({g['weight_delta_vs_base_pct']:+.1f}pct)"
            for g in ps.get("group_allocation", [])
        )
        print(f"  * 各宽基占总仓位(较2025年报): {grp_str}")
    for hl in nt["highlights"]:
        print(f"  - {hl}")

    print("\n[3] 行业板块客观趋势 Top 10 (按20日涨幅排序)")
    for row in pack["sector_trends"][:10]:
        print(
            f"  {row['code']} {row['name']:<12} 现价={row['price']:<6} "
            f"今日={row['pct_1d']:+5.2f}% 5日={row['pct_5d']:+6.2f}% 20日={row['pct_20d']:+6.2f}% "
            f"成交={row['amount_yi']:5.2f}亿 均线={row['ma_stack']} MACD={row['macd']:+.4f}"
        )

    print("\n[4] 持仓与关注ETF结构（含汇金风偏联合日趋势）")
    for w in pack["watched_etfs"]:
        q = w["quote"]
        pos = w["position"]
        kl = w["key_levels"]
        mtf = w["mtf_macd"]
        dtc = w.get("daily_trend_context") or {}
        pos_str = f"持仓 {pos['held_shares']:,}股 / 可卖 {pos['sellable_shares']:,}股" if pos else "空仓关注"
        print(f"  * {w['code']} {w['name']} | {pos_str} | {w['capability']['label']}")
        if dtc:
            print(f"    日趋势×汇金共振: [{dtc.get('combined_tag')}] {dtc.get('combined_summary')}")
        print(
            f"    现价={q.get('price')} ({q.get('pct_chg'):+.2f}%) VWAP={q.get('vwap')} "
            f"MA5={kl.get('ma5')} MA10={kl.get('ma10')} MA20={kl.get('ma20')} 20日高={kl.get('high_20d')} 20日低={kl.get('low_20d')}"
        )
        print(
            f"    MACD: 日线[{mtf['daily']['status']}] | 15m[{mtf['15m']['status']}] | 5m[{mtf['5m']['status']}]"
        )
        if w["leaders"]:
            ld_str = ", ".join(f"{l['name']}({l['pct_chg']:+.2f}%)" for l in w["leaders"][:6])
            print(f"    前排重仓股: {ld_str}")


if __name__ == "__main__":
    main()
