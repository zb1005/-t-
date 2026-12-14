#!/usr/bin/env python3
"""Run comprehensive empirical backtests on real A-share ETF data for 200k RMB / 万0.5 免5.

Evaluates:
- 4 Main Uptrend strategies (Baseline + High-WR + Original #1 & #4)
- 4 Swing T strategies (Baseline + High-WR + Original #1 & #4)
- 5 Intraday T strategies (Baseline + High-WR + Original #2, #3, #4) across 0/5/10/15 bps slippage
- Integrated 200k Portfolio vs Equal-Weight Buy & Hold
Outputs `data/reports/latest_benchmark.json` consumed by the Web Dashboard.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from etf_t.backtest.engine import (
    run_combined_three_bucket_backtest,
    run_daily_portfolio_backtest,
    run_intraday_t_universe_backtest,
)
from etf_t.config import AccountConfig, DEFAULT_ETF_UNIVERSE, REPORTS_DIR
from etf_t.data.fetcher import (
    fetch_all_daily,
    fetch_all_intraday,
    fetch_etf_shares_history,
)
from etf_t.strategies.intraday_t import IntradayTConfig
from etf_t.strategies.main_uptrend import generate_main_uptrend_signals
from etf_t.strategies.regime import compute_meta_regime_series, summarize_latest_regime
from etf_t.strategies.swing_t import generate_swing_t_signals


STRATEGY_META: Dict[str, Dict[str, str]] = {
    "MU_Baseline_R2Momentum": {
        "title": "R²斜率动量+20日突破（主升基准）",
        "category": "主升段",
        "origin": "成熟基准",
        "summary": "β×R² 筛选平滑强势ETF，突破20日箱体进场，吊灯止盈跟踪主升。",
    },
    "MU_HighWR_PullbackIgnition": {
        "title": "主升缩量回踩EMA10点火（高胜率优选）",
        "category": "主升段",
        "origin": "高胜率优化",
        "summary": "放弃追高突破，只等主升龙头缩量回踩EMA10企稳阳线进场，分阶段保本锁利。",
    },
    "MU_Original_ShareFlowIgnition": {
        "title": "ETF份额持续净申购+缩波点火",
        "category": "主升段",
        "origin": "原创策略 #1",
        "summary": "利用T-1交易所份额数据，锁定机构暗中吸筹+波动率压缩后的首次点火。",
    },
    "MU_Original_SmartIntradayLeader": {
        "title": "Top2 R²主升轮动+主力日内正流入（主升冠军）",
        "category": "主升段",
        "origin": "原创策略 #4",
        "summary": "聚焦全池R²质量动量Top2且近15日主力盘中净流入的真主升龙头，不设窄止损防洗盘，跌出Top5或破EMA20退出。",
    },
    "SW_Baseline_KeltnerRSI2": {
        "title": "Keltner下轨+RSI(2)回归（波段基准）",
        "category": "波段T",
        "origin": "成熟基准",
        "summary": "中期多头保护下触及波动率下轨且RSI(2)<15低吸，回归EMA10止盈。",
    },
    "SW_HighWR_ConnorsDoubleDip": {
        "title": "Connors双极值连阴缩量回踩（高胜率冠军）",
        "category": "波段T",
        "origin": "高胜率优化",
        "summary": "RSI(2)+ConnorsRSI双重极值叠加连阴缩量，站回EMA5速锁利+硬ATR止损。",
    },
    "SW_Original_IntradayAccumDip": {
        "title": "隔夜错杀+主力盘中吸筹波段T",
        "category": "波段T",
        "origin": "原创策略 #4",
        "summary": "捕捉隔夜情绪拖累但盘中主力持续承接的错杀回踩，反弹回归EMA5兑现。",
    },
    "SW_Original_ShareFlowDip": {
        "title": "价格超跌+份额逆势净申购抄底T",
        "category": "波段T",
        "origin": "原创策略 #1",
        "summary": "利用T-1官方份额净申购捕捉机构“越跌越买”底线，顺势吃超跌修复。",
    },
    "IT_Baseline_VWAP_Filtered": {
        "title": "VWAP动态带+单边日过滤（日内基准）",
        "category": "日内T",
        "origin": "成熟基准",
        "summary": "开盘30分钟判定单边趋势防反杀，震荡日围绕VWAP动态振幅带做T，14:50强平。",
    },
    "IT_HighWR_ExhaustionRevert": {
        "title": "VWAP极值+5m衰竭拐头双确认（高胜率）",
        "category": "日内T",
        "origin": "高胜率优化",
        "summary": "不接飞刀：等待偏离VWAP极值+5m RSI极值+首根反转K线确认，回归65%即锁利。",
    },
    "IT_Original_OpeningGapFade": {
        "title": "早盘情绪缺口反人性T",
        "category": "日内T",
        "origin": "原创策略 #4",
        "summary": "09:40-10:15识别高开跌破VWAP(倒T)或低开收复VWAP(正T)，吃情绪缺口回补。",
    },
    "IT_Original_LeaderLeadLag": {
        "title": "权重中军龙头铅锤线 Lead-Lag T",
        "category": "日内T",
        "origin": "原创策略 #3",
        "summary": "监控ETF与前3大权重龙头股的5分钟剪刀差，虚拉倒T、滞后错杀正T。",
    },
    "IT_Original_IOPV_SynthSpread": {
        "title": "合成IOPV/盘中折溢价脉冲回归T",
        "category": "日内T",
        "origin": "原创策略 #2",
        "summary": "历史5m用龙头+宽基合成参考净值测算偏离回归；实盘Web直接切换实时IOPV折溢价。",
    },
}


def run_full_benchmark(
    start_date: str = "2022-01-01",
    slippage_bps: float = 5.0,
) -> Dict[str, Any]:
    account = AccountConfig(
        initial_capital=200_000.0,
        commission_rate=0.00005,
        min_commission=0.0,
        default_slippage_bps=slippage_bps,
    )

    codes = [m.code for m in DEFAULT_ETF_UNIVERSE]
    leaders = sorted({lc for m in DEFAULT_ETF_UNIVERSE for lc in m.leaders})

    daily_map = fetch_all_daily(DEFAULT_ETF_UNIVERSE, start_date="2021-01-01", use_cache=True)
    regime_df = compute_meta_regime_series(daily_map)
    regime_summary = summarize_latest_regime(regime_df, total_capital=account.initial_capital)

    dates = daily_map["510300"]["date"].tolist() if "510300" in daily_map else []
    shares_df = fetch_etf_shares_history(dates, target_codes=codes, use_cache=True, max_days=105)
    shares_start = str(shares_df["date"].min()) if not shares_df.empty else start_date

    intraday_map = fetch_all_intraday(codes, period="5", use_cache=True)
    leader_intraday_map = fetch_all_intraday(leaders, period="5", use_cache=True)

    # 1) Main Uptrend strategies
    mu_names = [
        "MU_Baseline_R2Momentum",
        "MU_HighWR_PullbackIgnition",
        "MU_Original_ShareFlowIgnition",
        "MU_Original_SmartIntradayLeader",
    ]
    mu_results: Dict[str, Any] = {}
    mu_signal_cache: Dict[str, Dict[str, Any]] = {}
    for name in mu_names:
        sigs = generate_main_uptrend_signals(name, daily_map, shares_df=shares_df, regime_df=regime_df)
        mu_signal_cache[name] = sigs
        eff_start = shares_start if "ShareFlow" in name else start_date
        mpos = 2 if name == "MU_Original_SmartIntradayLeader" else 4
        res = run_daily_portfolio_backtest(
            name,
            "core",
            sigs,
            account_config=account,
            slippage_bps=slippage_bps,
            max_positions=mpos,
            start_date=eff_start,
        )
        res.pop("_full_equity", None)
        res["meta"] = STRATEGY_META[name]
        mu_results[name] = res

    # 2) Swing T strategies
    sw_names = [
        "SW_Baseline_KeltnerRSI2",
        "SW_HighWR_ConnorsDoubleDip",
        "SW_Original_IntradayAccumDip",
        "SW_Original_ShareFlowDip",
    ]
    sw_results: Dict[str, Any] = {}
    sw_signal_cache: Dict[str, Dict[str, Any]] = {}
    for name in sw_names:
        sigs = generate_swing_t_signals(name, daily_map, shares_df=shares_df, regime_df=regime_df)
        sw_signal_cache[name] = sigs
        eff_start = shares_start if "ShareFlow" in name else start_date
        res = run_daily_portfolio_backtest(
            name,
            "swing",
            sigs,
            account_config=account,
            slippage_bps=slippage_bps,
            max_positions=4,
            start_date=eff_start,
        )
        res.pop("_full_equity", None)
        res["meta"] = STRATEGY_META[name]
        sw_results[name] = res

    # 3) Intraday T strategies + Slippage stress test (0, 5, 10, 15 bps) with T-1 Phase Eligibility Gate
    from etf_t.config import ETF_MAP
    from etf_t.strategies.intraday_t import prepare_intraday_frame
    from etf_t.strategies.phase import compute_historical_intraday_eligibility_mask

    bench_bars = intraday_map.get("510300")
    prepared_intraday: Dict[str, Any] = {}
    prepared_phase_masks: Dict[str, Dict[str, str]] = {}
    for code, idf in intraday_map.items():
        meta = ETF_MAP.get(code)
        if meta is None or not meta.intraday_suitable or idf is None or len(idf) < 60:
            continue
        leaders_list = [leader_intraday_map[lc] for lc in meta.leaders if lc in leader_intraday_map]
        ddf = daily_map.get(code)
        prepared_intraday[code] = prepare_intraday_frame(
            idf,
            daily_df=ddf,
            leader_bars=leaders_list if leaders_list else None,
            bench_bars=bench_bars,
        )
        if ddf is not None:
            prepared_phase_masks[code] = compute_historical_intraday_eligibility_mask(ddf, code=code)

    it_names = [
        "IT_Baseline_VWAP_Filtered",
        "IT_HighWR_ExhaustionRevert",
        "IT_Original_OpeningGapFade",
        "IT_Original_LeaderLeadLag",
        "IT_Original_IOPV_SynthSpread",
    ]
    t_cfg = IntradayTConfig(base_position_rmb=55_000.0, tranche_rmb=20_000.0)
    it_results: Dict[str, Any] = {}
    slippage_stress: Dict[str, List[Dict[str, Any]]] = {}

    for name in it_names:
        base_res = run_intraday_t_universe_backtest(
            name,
            intraday_map=intraday_map,
            daily_map=daily_map,
            leader_intraday_map=leader_intraday_map,
            account_config=account,
            t_config=t_cfg,
            slippage_bps=slippage_bps,
            prepared_intraday_map=prepared_intraday,
            prepared_phase_masks=prepared_phase_masks,
        )
        base_res["meta"] = STRATEGY_META[name]
        it_results[name] = base_res

        stress_rows = []
        for sbps in (0.0, 5.0, 10.0, 15.0):
            sr = (
                base_res
                if abs(sbps - slippage_bps) < 1e-9
                else run_intraday_t_universe_backtest(
                    name,
                    intraday_map=intraday_map,
                    daily_map=daily_map,
                    leader_intraday_map=leader_intraday_map,
                    account_config=account,
                    t_config=t_cfg,
                    slippage_bps=sbps,
                    prepared_intraday_map=prepared_intraday,
                    prepared_phase_masks=prepared_phase_masks,
                )
            )
            m = sr["metrics"]
            stress_rows.append(
                {
                    "slippage_bps": sbps,
                    "num_trades": m["num_trades"],
                    "win_rate_pct": m["win_rate_pct"],
                    "profit_factor": m["profit_factor"],
                    "expectancy_pct": m["expectancy_pct"],
                    "net_pnl_rmb": m["total_net_pnl_rmb"],
                }
            )
        slippage_stress[name] = stress_rows

    # 4) Pick empirically best Core, Swing, and Intraday strategies (by Quality Score, PF, Win Rate)
    def _rank_key(res_dict: Dict[str, Any], name: str) -> tuple[float, float, float]:
        m = res_dict[name]["metrics"]
        return (m["quality_score"], m["profit_factor"], m["win_rate_pct"])

    full_hist_mu = [n for n in mu_names if "ShareFlow" not in n]
    best_mu = max(full_hist_mu, key=lambda n: _rank_key(mu_results, n))
    full_hist_sw = [n for n in sw_names if "ShareFlow" not in n]
    best_sw = max(full_hist_sw, key=lambda n: _rank_key(sw_results, n))
    best_it = max(it_names, key=lambda n: _rank_key(it_results, n))

    combined = run_combined_three_bucket_backtest(
        core_signals=mu_signal_cache[best_mu],
        swing_signals=sw_signal_cache[best_sw],
        regime_df=regime_df,
        account_config=account,
        slippage_bps=slippage_bps,
        start_date=start_date,
    )
    combined["selected_core_strategy"] = best_mu
    combined["selected_swing_strategy"] = best_sw
    combined["selected_intraday_strategy"] = best_it

    # 5) Unified Win-Rate Leaderboard
    leaderboard: List[Dict[str, Any]] = []
    for group in (mu_results, sw_results, it_results):
        for name, res in group.items():
            m = res["metrics"]
            leaderboard.append(
                {
                    "strategy": name,
                    "title": res["meta"]["title"],
                    "category": res["meta"]["category"],
                    "origin": res["meta"]["origin"],
                    "summary": res["meta"]["summary"],
                    "window": (
                        f"{res.get('start_date', '')} ~ {res.get('end_date', '')}"
                        if "start_date" in res
                        else "近41交易日 5m实盘K线"
                    ),
                    **m,
                }
            )
    leaderboard.sort(key=lambda x: (x["quality_score"], x["win_rate_pct"]), reverse=True)

    report = {
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "account": {
            "initial_capital": account.initial_capital,
            "commission_rate": account.commission_rate,
            "min_commission": account.min_commission,
            "slippage_bps": slippage_bps,
        },
        "data_coverage": {
            "daily_etfs": len(daily_map),
            "daily_start": start_date,
            "daily_end": str(daily_map["510300"]["date"].iloc[-1]) if "510300" in daily_map else "",
            "intraday_5m_etfs": len(intraday_map),
            "intraday_5m_days": int(intraday_map["510300"]["day"].nunique()) if "510300" in intraday_map else 0,
            "leader_5m_stocks": len(leader_intraday_map),
            "sse_share_days": int(shares_df["date"].nunique()) if not shares_df.empty else 0,
            "sse_share_start": shares_start,
        },
        "regime_latest": regime_summary,
        "champions": {
            "best_main_uptrend": best_mu,
            "best_swing_t": best_sw,
            "best_intraday_t": best_it,
        },
        "leaderboard": leaderboard,
        "combined_portfolio": combined,
        "main_uptrend": mu_results,
        "swing_t": sw_results,
        "intraday_t": it_results,
        "slippage_stress": slippage_stress,
    }

    out_path = REPORTS_DIR / "latest_benchmark.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    rep = run_full_benchmark()
    print("=== A股 T+1 ETF 实证胜率排行榜（20万本金｜万0.5免5｜5bps单边滑点）===")
    for row in rep["leaderboard"]:
        print(
            f"[{row['category']:3s}|{row['origin']:5s}] {row['strategy']:32s} | "
            f"胜率={row['win_rate_pct']:5.1f}% (95%CI下界={row['wilson_ci_low_pct']:4.1f}%) | "
            f"笔数={row['num_trades']:3d} | 盈亏比PF={row['profit_factor']:5.2f} | "
            f"单笔期望={row['expectancy_pct']:+.3f}% | 净利={row['total_net_pnl_rmb']:+9.1f}元 | "
            f"最大回撤={row['max_drawdown_pct']:4.1f}% | 综合分={row['quality_score']:5.1f}"
        )
    print("\n=== 优选组合 (Core + Swing) vs 等权持有 Benchmark ===")
    print("Champions:", rep["champions"])
    print("Combined:", rep["combined_portfolio"]["combined_metrics"])
    print("Buy&Hold:", rep["combined_portfolio"]["benchmark_bh_metrics"])
    print("\n=== 日内T 滑点压力测试 (0 / 5 / 10 / 15 bps) ===")
    for name, rows in rep["slippage_stress"].items():
        summary = " | ".join(
            f"{int(r['slippage_bps'])}bps: WR={r['win_rate_pct']}% PF={r['profit_factor']} PnL={r['net_pnl_rmb']:+.0f}"
            for r in rows
        )
        print(f"  {name:30s} -> {summary}")
