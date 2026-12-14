"""Live & EOD signal scanner for Main Uptrend, Swing T, and Intraday T (200k RMB / 万0.5 免5)."""

from __future__ import annotations

import datetime as dt
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from etf_t.config import AccountConfig, DEFAULT_ACCOUNT, ETFMeta
from etf_t.data.fetcher import fetch_realtime_quotes
from etf_t.data.universe import profile_universe
from etf_t.data.watchlist import get_combined_universe, get_custom_codes
from etf_t.strategies.main_uptrend import generate_main_uptrend_signals
from etf_t.strategies.phase import (
    PHASE_MAIN_UPTREND,
    PHASE_PRE_CONSOLIDATION,
    PHASE_WEAK,
    classify_universe_phases,
)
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
    """Scan core + custom watchlist ETFs at latest daily bar for Meta-Regime, Phase, Main Uptrend, and Swing T."""
    universe = get_combined_universe()
    custom_codes = get_custom_codes()

    regime_df = compute_meta_regime_series(daily_map)
    regime_summary = summarize_latest_regime(regime_df, total_capital=account_config.initial_capital)
    univ_profile = profile_universe(daily_map)
    phase_map = classify_universe_phases(daily_map, shares_df=shares_df, custom_codes=custom_codes)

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

    for meta in universe:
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
        ph = phase_map.get(code, {})

        px = float(f_mu["close"])
        atr14 = float(f_mu["atr14"]) if pd.notna(f_mu["atr14"]) else px * 0.018
        ema5 = float(f_mu["ema5"]) if pd.notna(f_mu["ema5"]) else px

        mu_triggers = []
        if bool(f_sm["entry_signal"]):
            mu_triggers.append("Top2主升轮动(冠军)")
        if bool(f_mu["entry_signal"]):
            mu_triggers.append("主升回踩点火")
        if bool(f_r2["entry_signal"]):
            mu_triggers.append("R²放量突破")
        if bool(f_sh["entry_signal"]):
            mu_triggers.append("份额吸筹点火(原创#1)")

        sw_triggers = []
        if bool(f_ac["entry_signal"]):
            sw_triggers.append("隔夜错杀+主力吸筹(冠军)")
        if bool(f_sw["entry_signal"]):
            sw_triggers.append("Connors连阴极值")
        if bool(f_ss["entry_signal"]):
            sw_triggers.append("份额逆势抄底(原创#1)")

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
                "is_custom": code in custom_codes,
                "date": str(f_mu["date"]),
                "close": round(px, 4),
                "phase": ph.get("phase", PHASE_WEAK),
                "trend_state": ph.get("phase_zh", "弱势下跌"),
                "eligible_for_intraday_t": bool(ph.get("eligible_for_intraday_t", False)),
                "phase_reasons": ph.get("reasons", []),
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
                "is_custom": code in custom_codes,
                "phase": ph.get("phase", PHASE_WEAK),
                "phase_zh": ph.get("phase_zh", "弱势下跌"),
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
                    "phase_zh": ph.get("phase_zh", ""),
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
                    "phase_zh": ph.get("phase_zh", ""),
                    "signal": t,
                    "action": "次日开盘/回踩介入波段仓，站回EMA5速锁利",
                    "ref_price": round(px, 4),
                    "target_price": round(ema5, 4),
                    "stop_price": round(px - 2.6 * atr14, 4),
                    "suggested_shares": swing_size["shares"],
                }
            )

    uptrend_board.sort(key=lambda x: (len(x["triggers"]) > 0, x["eligible_for_intraday_t"], x["r2_score"]), reverse=True)
    swing_board.sort(key=lambda x: (len(x["triggers"]) > 0, x["smart_accum_10d_pct"]), reverse=True)

    return {
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "regime": regime_summary,
        "phase_summary": {
            "main_uptrend_count": sum(1 for p in phase_map.values() if p["phase"] == PHASE_MAIN_UPTREND),
            "pre_consolidation_count": sum(1 for p in phase_map.values() if p["phase"] == PHASE_PRE_CONSOLIDATION),
            "weak_filtered_count": sum(1 for p in phase_map.values() if p["phase"] == PHASE_WEAK and not p["is_custom"]),
            "custom_count": len(custom_codes),
        },
        "active_alerts": active_alerts,
        "uptrend_board": uptrend_board,
        "swing_board": swing_board,
        "universe_profile": univ_profile.to_dict(orient="records") if not univ_profile.empty else [],
    }


def scan_realtime_intraday_signals(
    daily_map: Dict[str, pd.DataFrame],
    shares_df: Optional[pd.DataFrame] = None,
    account_config: AccountConfig = DEFAULT_ACCOUNT,
) -> Dict[str, Any]:
    """Fetch live batch quotes for core + custom ETFs and emit Intraday T signals ONLY for eligible phases/watchlist.

    Eligibility rule:
    - `MAIN_UPTREND` (主升段) -> Eligible (bias toward positive T on dips; protect base against squeeze)
    - `PRE_UPTREND_CONSOLIDATION` (主升前震荡整理) -> Eligible (full two-sided high-WR Intraday T)
    - User Custom Watchlist -> Eligible (marked clearly with custom badge & current phase risk warning if weak)
    - `WEAK_DOWNTREND` (non-custom) -> Blocked from Intraday T alerts to avoid catching falling knives!
    """
    universe = get_combined_universe()
    custom_codes = get_custom_codes()
    phase_map = classify_universe_phases(daily_map, shares_df=shares_df, custom_codes=custom_codes)

    etf_codes = [m.code for m in universe]
    leader_codes = sorted({lc for m in universe for lc in m.leaders})
    quotes = fetch_realtime_quotes(etf_codes + leader_codes)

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

    for meta in universe:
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

        is_custom = meta.code in custom_codes
        ph = phase_map.get(meta.code)
        if ph is None:
            ph = {
                "phase": PHASE_PRE_CONSOLIDATION if is_custom else PHASE_WEAK,
                "phase_zh": "自选监控" if is_custom else "弱势下跌(已过滤)",
                "t_guidance": "自选实时监控",
                "eligible_for_intraday_t": is_custom,
                "eligibility_source": "自选强制监控" if is_custom else "已过滤(缺历史日线)",
                "reasons": [],
            }

        phase = str(ph["phase"])
        eligible = bool(ph["eligible_for_intraday_t"]) and (meta.intraday_suitable or is_custom)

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
        action_badge = "观望" if eligible else "屏蔽(弱势)"

        if eligible:
            # 1) Original #4 (Champion): Morning Gap Fade / Reclaim
            if open_gap_pct >= max(0.68, 0.46 * atrp_pct) and px < vwap:
                if phase == PHASE_MAIN_UPTREND:
                    signals.append(f"高开+{open_gap_pct:.2f}%跌破VWAP → 主升减阻轻仓倒T(原创#4)")
                else:
                    signals.append(f"高开+{open_gap_pct:.2f}%跌破VWAP → 缺口回补倒T(冠军原创#4)")
                action_badge = "倒T卖"
            elif open_gap_pct <= -max(0.68, 0.46 * atrp_pct) and px > vwap:
                signals.append(f"低开{open_gap_pct:.2f}%站上VWAP → 缺口修复正T(冠军原创#4)")
                action_badge = "正T买"

            # 2) Original #2: Live IOPV Premium/Discount Arbitrage Pulse
            if prem_pct is not None and prem_pct >= 0.30:
                signals.append(f"IOPV异常溢价+{prem_pct:.2f}% → 限价倒T卖(原创#2)")
                if action_badge == "观望":
                    action_badge = "倒T卖"
            elif prem_pct is not None and prem_pct <= -0.30:
                signals.append(f"IOPV恐慌折价{prem_pct:.2f}% → 限价正T买(原创#2)")
                if action_badge == "观望":
                    action_badge = "正T买"

            # 3) Original #3: Live Leader Lead-Lag Gap
            if leadlag_gap_pct is not None and leadlag_gap_pct <= -0.50:
                signals.append(f"跑输中军龙头 {leadlag_gap_pct:.2f}% → 补涨正T(原创#3)")
                if action_badge == "观望":
                    action_badge = "正T买"
            elif leadlag_gap_pct is not None and leadlag_gap_pct >= 0.50:
                if phase != PHASE_MAIN_UPTREND or vwap_dev_pct > vwap_thresh:
                    signals.append(f"虚拉跑赢龙头 +{leadlag_gap_pct:.2f}% → 虚高倒T(原创#3)")
                    if action_badge == "观望":
                        action_badge = "倒T卖"

            # 4) Dynamic VWAP Excursion
            if vwap_dev_pct <= -vwap_thresh:
                signals.append(f"跌破VWAP {vwap_dev_pct:.2f}% (阈值-{vwap_thresh:.2f}%) → 关注企稳正T")
                if action_badge == "观望":
                    action_badge = "正T观察"
            elif vwap_dev_pct >= vwap_thresh and phase != PHASE_MAIN_UPTREND:
                signals.append(f"偏离VWAP +{vwap_dev_pct:.2f}% (阈值+{vwap_thresh:.2f}%) → 关注滞涨倒T")
                if action_badge == "观望":
                    action_badge = "倒T观察"

        sizing = compute_position_sizing(px, account_config.initial_capital, "intraday", account_config)

        row_obj = {
            "code": meta.code,
            "name": meta.name,
            "category": meta.category,
            "is_custom": is_custom,
            "phase": phase,
            "phase_zh": ph["phase_zh"],
            "eligibility_source": ph["eligibility_source"],
            "phase_reasons": ph.get("reasons", []),
            "t_guidance": ph.get("t_guidance", ""),
            "eligible_for_intraday_t": eligible,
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

        if eligible and signals:
            live_alerts.append(
                {
                    "code": meta.code,
                    "name": meta.name,
                    "is_custom": is_custom,
                    "phase_zh": ph["phase_zh"],
                    "eligibility_source": ph["eligibility_source"],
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

    rows.sort(
        key=lambda x: (x["eligible_for_intraday_t"], len(x["signals"]) > 0, x["is_custom"], abs(x["vwap_dev_pct"])),
        reverse=True,
    )
    eligible_count = sum(1 for r in rows if r["eligible_for_intraday_t"])
    return {
        "fetched_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "Tencent qt.gtimg.cn (实时含VWAP/IOPV/5档盘口)",
        "filter_rule": "仅对「主升段」「主升前震荡整理」及「用户自选」ETF 启用日内T信号，自动屏蔽弱势下跌标的",
        "eligible_count": eligible_count,
        "filtered_out_count": len(rows) - eligible_count,
        "custom_count": len(custom_codes),
        "live_alerts": live_alerts,
        "etfs": rows,
    }
