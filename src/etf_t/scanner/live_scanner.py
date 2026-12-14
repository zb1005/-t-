"""Live & EOD signal scanner for Main Uptrend, Swing T, and Intraday T (200k RMB / 万0.5 免5)."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from etf_t.config import AccountConfig, DEFAULT_ACCOUNT, DEFAULT_ETF_UNIVERSE, ETF_MAP
from etf_t.data.fetcher import fetch_realtime_quotes
from etf_t.data.universe import profile_universe
from etf_t.strategies.main_uptrend import generate_main_uptrend_signals
from etf_t.strategies.regime import compute_meta_regime_series, summarize_latest_regime
from etf_t.strategies.swing_t import generate_swing_t_signals


def compute_position_sizing(
    price: float,
    capital_rmb: float = 200_000.0,
    bucket: str = "intraday",
    account_config: AccountConfig = DEFAULT_ACCOUNT,
) -> Dict[str, Any]:
    """Compute concrete 100-share lot sizing and 万0.5 免5 round-trip fee for the 200k account."""
    if price <= 0:
        return {"shares": 0, "notional_rmb": 0.0, "est_rt_commission_rmb": 0.0}

    bucket_budget_map = {
        "core": min(capital_rmb * 0.25, capital_rmb * account_config.max_single_etf_weight),
        "swing": capital_rmb * 0.15,
        "intraday": capital_rmb * 0.10,  # ¥20,000 standard intraday T tranche
    }
    budget = bucket_budget_map.get(bucket, capital_rmb * 0.10)
    shares = int((budget // price) // 100) * 100
    notional = shares * price
    rt_fee = max(account_config.min_commission, notional * account_config.commission_rate) * 2.0
    return {
        "budget_rmb": round(budget, 0),
        "shares": shares,
        "lots": shares // 100,
        "notional_rmb": round(notional, 2),
        "est_rt_commission_rmb": round(rt_fee, 2),
    }


def scan_eod_signals(
    daily_map: Dict[str, pd.DataFrame],
    shares_df: Optional[pd.DataFrame] = None,
    account_config: AccountConfig = DEFAULT_ACCOUNT,
) -> Dict[str, Any]:
    """Scan all 20 ETFs at latest daily bar for Meta-Regime, Main Uptrend, and Swing T signals."""
    regime_df = compute_meta_regime_series(daily_map)
    regime_summary = summarize_latest_regime(regime_df, total_capital=account_config.initial_capital)
    univ_profile = profile_universe(daily_map)

    mu_pullback = generate_main_uptrend_signals("MU_HighWR_PullbackIgnition", daily_map, shares_df, regime_df)
    mu_r2 = generate_main_uptrend_signals("MU_Baseline_R2Momentum", daily_map, shares_df, regime_df)
    mu_share = generate_main_uptrend_signals("MU_Original_ShareFlowIgnition", daily_map, shares_df, regime_df)
    mu_smart = generate_main_uptrend_signals("MU_Original_SmartIntradayLeader", daily_map, shares_df, regime_df)

    sw_connors = generate_swing_t_signals("SW_HighWR_ConnorsDoubleDip", daily_map, shares_df, regime_df)
    sw_accum = generate_swing_t_signals("SW_Original_IntradayAccumDip", daily_map, shares_df, regime_df)
    sw_share = generate_swing_t_signals("SW_Original_ShareFlowDip", daily_map, shares_df, regime_df)

    uptrend_board: List[Dict[str, Any]] = []
    swing_board: List[Dict[str, Any]] = []
    active_alerts: List[Dict[str, Any]] = []

    for meta in DEFAULT_ETF_UNIVERSE:
        code = meta.code
        if code not in mu_pullback:
            continue
        f_mu = mu_pullback[code].iloc[-1]
        f_r2 = mu_r2[code].iloc[-1]
        f_sh = mu_share[code].iloc[-1]
        f_sm = mu_smart[code].iloc[-1]
        f_sw = sw_connors[code].iloc[-1]
        f_ac = sw_accum[code].iloc[-1]
        f_ss = sw_share[code].iloc[-1]

        px = float(f_mu["close"])
        atr14 = float(f_mu["atr14"]) if pd.notna(f_mu["atr14"]) else px * 0.018
        ema5 = float(f_mu["ema5"]) if pd.notna(f_mu["ema5"]) else px
        ema20 = float(f_mu["ema20"]) if pd.notna(f_mu["ema20"]) else px
        ema60 = float(f_mu["ema60"]) if pd.notna(f_mu["ema60"]) else px

        mu_triggers = []
        if bool(f_mu["entry_signal"]):
            mu_triggers.append("主升回踩点火(高胜率)")
        if bool(f_r2["entry_signal"]):
            mu_triggers.append("R²放量突破")
        if bool(f_sh["entry_signal"]):
            mu_triggers.append("份额吸筹点火(原创#1)")
        if bool(f_sm["entry_signal"]):
            mu_triggers.append("盘中隐蔽吸筹(原创#4)")

        sw_triggers = []
        if bool(f_sw["entry_signal"]):
            sw_triggers.append("Connors连阴极值(高胜率)")
        if bool(f_ac["entry_signal"]):
            sw_triggers.append("隔夜错杀+主力吸筹(原创#4)")
        if bool(f_ss["entry_signal"]):
            sw_triggers.append("份额逆势抄底(原创#1)")

        trend_state = (
            "多头主升"
            if (px > ema20 and ema20 > ema60)
            else ("震荡整理" if px > ema60 * 0.97 else "弱势偏空")
        )
        flow5 = round(float(f_mu["flow_5d"]) * 100.0, 2) if pd.notna(f_mu["flow_5d"]) else None
        flow15 = round(float(f_mu["flow_15d"]) * 100.0, 2) if pd.notna(f_mu["flow_15d"]) else None
        smart15 = round(float(f_mu["smart_accum_15"]) * 100.0, 2) if pd.notna(f_mu["smart_accum_15"]) else 0.0

        core_size = compute_position_sizing(px, account_config.initial_capital, "core", account_config)
        swing_size = compute_position_sizing(px, account_config.initial_capital, "swing", account_config)

        uptrend_board.append(
            {
                "code": code,
                "name": meta.name,
                "category": meta.category,
                "date": str(f_mu["date"]),
                "close": round(px, 4),
                "trend_state": trend_state,
                "r2_score": round(float(f_mu["r2_combo"]), 2) if pd.notna(f_mu["r2_combo"]) else 0.0,
                "bias20_pct": round(float(f_mu["bias20"]) * 100.0, 2) if pd.notna(f_mu["bias20"]) else 0.0,
                "flow_5d_pct": flow5,
                "flow_15d_pct": flow15,
                "smart_accum_15d_pct": smart15,
                "triggers": mu_triggers,
                "stop_ref": round(px - 2.4 * atr14, 4),
                "target_ref": round(px + 2.6 * atr14, 4),
                "suggested_shares": core_size["shares"],
            }
        )

        swing_board.append(
            {
                "code": code,
                "name": meta.name,
                "category": meta.category,
                "date": str(f_sw["date"]),
                "close": round(px, 4),
                "rsi2": round(float(f_sw["rsi2"]), 1) if pd.notna(f_sw["rsi2"]) else 50.0,
                "crsi": round(float(f_sw["crsi"]), 1) if pd.notna(f_sw["crsi"]) else 50.0,
                "streak": int(f_sw["streak"]) if pd.notna(f_sw["streak"]) else 0,
                "dist_ema5_atr": round(float(f_sw["dist_ema5_atr"]), 2) if pd.notna(f_sw["dist_ema5_atr"]) else 0.0,
                "flow_5d_pct": flow5,
                "smart_accum_10d_pct": round(float(f_ac["smart_accum_10"]) * 100.0, 2) if pd.notna(f_ac["smart_accum_10"]) else 0.0,
                "triggers": sw_triggers,
                "quick_target_ema5": round(ema5, 4),
                "hard_stop_ref": round(px - 2.6 * atr14, 4),
                "suggested_shares": swing_size["shares"],
            }
        )

        for t in mu_triggers:
            active_alerts.append(
                {
                    "level": "HIGH",
                    "type": "主升段",
                    "code": code,
                    "name": meta.name,
                    "signal": t,
                    "action": "次日开盘附近分批建核心仓",
                    "ref_price": round(px, 4),
                    "target_price": round(px + 2.6 * atr14, 4),
                    "stop_price": round(px - 2.4 * atr14, 4),
                    "suggested_shares": core_size["shares"],
                }
            )
        for t in sw_triggers:
            active_alerts.append(
                {
                    "level": "HIGH",
                    "type": "波段T低吸",
                    "code": code,
                    "name": meta.name,
                    "signal": t,
                    "action": "次日开盘/回踩介入波段仓，站回EMA5速锁利",
                    "ref_price": round(px, 4),
                    "target_price": round(ema5, 4),
                    "stop_price": round(px - 2.6 * atr14, 4),
                    "suggested_shares": swing_size["shares"],
                }
            )

    uptrend_board.sort(key=lambda x: (len(x["triggers"]) > 0, x["r2_score"]), reverse=True)
    swing_board.sort(key=lambda x: (len(x["triggers"]) > 0, -x["crsi"]), reverse=True)

    return {
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "regime": regime_summary,
        "active_alerts": active_alerts,
        "uptrend_board": uptrend_board,
        "swing_board": swing_board,
        "universe_profile": univ_profile.to_dict(orient="records") if not univ_profile.empty else [],
    }


def scan_realtime_intraday_signals(
    daily_map: Dict[str, pd.DataFrame],
    account_config: AccountConfig = DEFAULT_ACCOUNT,
) -> Dict[str, Any]:
    """Fetch live batch quotes for all 20 ETFs + leader stocks and emit real-time Intraday T signals."""
    etf_codes = [m.code for m in DEFAULT_ETF_UNIVERSE]
    leader_codes = sorted({lc for m in DEFAULT_ETF_UNIVERSE for lc in m.leaders})
    quotes = fetch_realtime_quotes(etf_codes + leader_codes)

    # Pre-compute previous-day 20d ATR% for dynamic intraday thresholds
    atr_map: Dict[str, float] = {}
    for code, df in daily_map.items():
        if df is None or len(df) < 25:
            continue
        d = df.sort_values("date")
        prev_c = d["close"].shift(1)
        tr = pd.concat(
            [d["high"] - d["low"], (d["high"] - prev_c).abs(), (d["low"] - prev_c).abs()],
            axis=1,
        ).max(axis=1)
        atr_map[code] = float((tr.tail(20).mean() / d["close"].iloc[-1]))

    rows: List[Dict[str, Any]] = []
    live_alerts: List[Dict[str, Any]] = []

    for meta in DEFAULT_ETF_UNIVERSE:
        q = quotes.get(meta.code)
        if not q or q["price"] <= 0:
            continue
        px = float(q["price"])
        prev_c = float(q["prev_close"]) or px
        open_p = float(q["open"]) or px
        vwap = float(q["vwap"]) or px
        vwap_dev_pct = float(q["vwap_dev_pct"])
        open_gap_pct = (open_p / prev_c - 1.0) * 100.0 if prev_c > 0 else 0.0
        atrp_pct = max(0.9, atr_map.get(meta.code, 0.018) * 100.0)
        vwap_thresh = max(0.55, 0.45 * atrp_pct)

        # Leader stock basket return (Original #3 Lead-Lag)
        l_rets = []
        leader_names = []
        for lc in meta.leaders:
            lq = quotes.get(lc)
            if lq and lq["price"] > 0:
                l_rets.append(float(lq["pct_chg"]))
                leader_names.append(f"{lq['name']}({lq['pct_chg']:+.1f}%)")
        leader_avg_pct = round(float(np.mean(l_rets)), 2) if l_rets else None
        leadlag_gap_pct = (
            round(float(q["pct_chg"]) - leader_avg_pct, 2)
            if leader_avg_pct is not None
            else None
        )

        prem_pct = q.get("premium_pct")
        signals: List[str] = []
        action_badge = "观望"

        if meta.intraday_suitable:
            # 1) Live IOPV Premium/Discount Arbitrage Pulse (Original #2)
            if prem_pct is not None and prem_pct >= 0.30:
                signals.append(f"IOPV异常溢价+{prem_pct:.2f}% → 倒T卖出(原创#2)")
                action_badge = "倒T卖"
            elif prem_pct is not None and prem_pct <= -0.30:
                signals.append(f"IOPV恐慌折价{prem_pct:.2f}% → 正T低吸(原创#2)")
                action_badge = "正T买"

            # 2) Live VWAP Dynamic Deviation
            if vwap_dev_pct <= -vwap_thresh:
                signals.append(f"跌破VWAP {vwap_dev_pct:.2f}% (阈值-{vwap_thresh:.2f}%) → 关注企稳正T")
                if action_badge == "观望":
                    action_badge = "正T观察"
            elif vwap_dev_pct >= vwap_thresh:
                signals.append(f"偏离VWAP +{vwap_dev_pct:.2f}% (阈值+{vwap_thresh:.2f}%) → 关注滞涨倒T")
                if action_badge == "观望":
                    action_badge = "倒T观察"

            # 3) Live Leader Lead-Lag Gap (Original #3)
            if leadlag_gap_pct is not None and leadlag_gap_pct <= -0.45:
                signals.append(f"跑输中军龙头 {leadlag_gap_pct:.2f}% → 补涨正T(原创#3)")
                if action_badge == "观望":
                    action_badge = "正T买"
            elif leadlag_gap_pct is not None and leadlag_gap_pct >= 0.45:
                signals.append(f"虚拉跑赢龙头 +{leadlag_gap_pct:.2f}% → 虚高倒T(原创#3)")
                if action_badge == "观望":
                    action_badge = "倒T卖"

            # 4) Morning Gap Fade/Reclaim (Original #4)
            if open_gap_pct >= 0.75 and px < vwap:
                signals.append(f"高开+{open_gap_pct:.2f}%跌破VWAP → 缺口回补倒T(原创#4)")
                if action_badge == "观望":
                    action_badge = "倒T卖"
            elif open_gap_pct <= -0.75 and px > vwap:
                signals.append(f"低开{open_gap_pct:.2f}%站上VWAP → 缺口修复正T(原创#4)")
                if action_badge == "观望":
                    action_badge = "正T买"

        sizing = compute_position_sizing(px, account_config.initial_capital, "intraday", account_config)

        row_obj = {
            "code": meta.code,
            "name": meta.name,
            "category": meta.category,
            "intraday_suitable": meta.intraday_suitable,
            "price": px,
            "pct_chg": q["pct_chg"],
            "open_gap_pct": round(open_gap_pct, 2),
            "vwap": vwap,
            "vwap_dev_pct": vwap_dev_pct,
            "vwap_thresh_pct": round(vwap_thresh, 2),
            "iopv": q.get("iopv"),
            "premium_pct": prem_pct,
            "leader_avg_pct": leader_avg_pct,
            "leadlag_gap_pct": leadlag_gap_pct,
            "leaders_detail": " / ".join(leader_names),
            "amount_yi": round(float(q["amount_rmb"]) / 1e8, 2),
            "spread_bps": q["spread_bps"],
            "action_badge": action_badge,
            "signals": signals,
            "tranche_shares": sizing["shares"],
            "tranche_notional_rmb": sizing["notional_rmb"],
            "est_rt_fee_rmb": sizing["est_rt_commission_rmb"],
            "update_time": q["update_time"],
        }
        rows.append(row_obj)

        if signals:
            live_alerts.append(
                {
                    "code": meta.code,
                    "name": meta.name,
                    "action_badge": action_badge,
                    "price": px,
                    "vwap": vwap,
                    "premium_pct": prem_pct,
                    "leadlag_gap_pct": leadlag_gap_pct,
                    "signals": signals,
                    "tranche_shares": sizing["shares"],
                    "est_rt_fee_rmb": sizing["est_rt_commission_rmb"],
                    "update_time": q["update_time"],
                }
            )

    rows.sort(key=lambda x: (len(x["signals"]) > 0, abs(x["vwap_dev_pct"])), reverse=True)
    return {
        "fetched_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "Tencent qt.gtimg.cn (实时含VWAP/IOPV/5档盘口)",
        "live_alerts": live_alerts,
        "etfs": rows,
    }
