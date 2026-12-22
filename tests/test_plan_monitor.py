"""Tests for AI Daily Swing Battle Plan rule evaluator, strict T+1 enforcement & Web API."""

from __future__ import annotations

from fastapi.testclient import TestClient

from etf_t.analysis.plan_monitor import (
    evaluate_plan_rule,
    load_daily_plan,
    save_daily_plan,
    toggle_plan_rule,
)
from etf_t.data.portfolio import evaluate_t_capability
from etf_t.web.app import app


def test_plan_rule_triggers_when_all_conditions_met():
    cap = evaluate_t_capability({"held_shares": 200_000, "sellable_shares": 200_000}, available_cash=0.0)
    rule = {
        "id": "r_sell",
        "enabled": True,
        "priority": 1,
        "action_side": "sell",
        "action_label": "波段高抛减仓",
        "position_sizing": "25%",
        "scenario": "情景A",
        "time_window": ["09:40", "14:50"],
        "conditions": {
            "price_min": 0.920,
            "price_max": 0.940,
            "vwap_rel": "above",
            "m5_macd": "bear_or_turn",
            "m15_macd": "not_bull",
            "flow_guard": "not_rally",
            "max_premium_pct": 0.60,
        },
        "invalidation": "放量突破0.945放弃高抛",
        "rationale": "触及目标压力区且5m转弱",
    }
    res = evaluate_plan_rule(
        rule,
        code="159558",
        quote={"price": 0.928, "vwap": 0.920, "premium_pct": 0.12, "update_time": "2026-12-22 10:15:00"},
        m5_state={"bias": "caution_high", "cross": None, "status": "水上·红柱缩短"},
        m15_state={"bias": "caution_high", "cross": None, "status": "水上·红柱缩短"},
        capital_flow={"diagnosis": {"tone": "warn_high", "tag": "冲高诱多"}, "engine_b": {"main_net_wan": -1200.0}},
        cap=cap,
        plan_id="test-plan",
        trade_date="2026-12-22",
        allow_off_hours_eval=True,
    )
    assert res["triggered"] is True
    assert res["status"] == "triggered"
    assert res["distance_pct"] == 0.0
    assert res["signal"] is not None
    assert res["signal"]["is_plan"] is True
    assert res["signal"]["side"] == "sell"


def test_plan_rule_blocks_sell_and_stop_for_watch_only_and_t1_locked():
    rule_sell = {
        "id": "r_stop",
        "enabled": True,
        "action_side": "stop",
        "action_label": "防守止损",
        "position_sizing": "30%",
        "conditions": {"price_max": 0.890},
    }
    for cap in (
        evaluate_t_capability(None, available_cash=200_000.0),
        evaluate_t_capability({"held_shares": 100_000, "sellable_shares": 0}, available_cash=0.0),
    ):
        res = evaluate_plan_rule(
            rule_sell,
            code="159558",
            quote={"price": 0.880, "vwap": 0.895, "update_time": "2026-12-22 10:20:00"},
            m5_state={"bias": "bear", "status": "水下·绿柱放大"},
            m15_state={"bias": "bear", "status": "水下·绿柱放大"},
            capital_flow=None,
            cap=cap,
            plan_id="test-plan",
            trade_date="2026-12-22",
            allow_off_hours_eval=True,
        )
        assert res["triggered"] is False
        assert res["status"] == "blocked_t1"
        assert res["signal"] is None


def test_plan_rule_distance_and_save_toggle_roundtrip(tmp_path):
    plan_file = tmp_path / "daily_plan.json"
    saved = save_daily_plan(
        {
            "trade_date": "2026-12-22",
            "session_tag": "盘前测试",
            "etf_plans": [
                {
                    "code": "159558",
                    "name": "半导体设备ETF易方达",
                    "rules": [{"id": "r1", "enabled": True, "action_side": "buy", "conditions": {"price_max": 0.890}}],
                }
            ],
        },
        path=plan_file,
        archive=False,
    )
    assert saved["trade_date"] == "2026-12-22"
    toggled = toggle_plan_rule("159558", "r1", False, path=plan_file)
    assert toggled["etf_plans"][0]["rules"][0]["enabled"] is False
    reloaded = load_daily_plan(path=plan_file)
    assert reloaded["etf_plans"][0]["rules"][0]["enabled"] is False


def test_daily_plan_api_endpoint_and_health():
    client = TestClient(app)
    r_h = client.get("/api/health")
    assert r_h.status_code == 200
    assert r_h.json()["version"] == "2.7.0"

    r_p = client.get("/api/daily-plan")
    assert r_p.status_code == 200
    body = r_p.json()
    assert "etf_plans" in body and "summary_counts" in body and "sync_state" in body
    assert "market_volume_pacing" in body


def test_volume_regime_veto_and_no_popup_sync_helpers(tmp_path):
    from etf_t.analysis.market_pack import classify_volume_regime
    from etf_t.analysis.plan_monitor import _parse_github_remote_slug, _subprocess_no_window_kwargs

    # Severe shrinking volume vetoes large-weight main uptrend
    r_sev = classify_volume_regime(projected_total_yi=11800.0, vs_prev_pct=-14.5, vs_5d_pct=-18.0)
    assert r_sev["regime_key"] == "severe_shrink"
    assert r_sev["heavyweight_veto"] is True

    # Mild shrinking volume (~1.31万亿) also vetoes large-weight main uptrend
    r_mild = classify_volume_regime(projected_total_yi=13100.0, vs_prev_pct=-3.5, vs_5d_pct=-6.0)
    assert r_mild["regime_key"] == "mild_shrink"
    assert r_mild["heavyweight_veto"] is True

    # Expanding volume (>= 1.65万亿) supports heavyweight main uptrend
    r_exp = classify_volume_regime(projected_total_yi=16800.0, vs_prev_pct=18.0, vs_5d_pct=15.0)
    assert r_exp["regime_key"] == "expanding"
    assert r_exp["heavyweight_veto"] is False

    # GitHub slug parser reads .git/config purely via file I/O (zero subprocess)
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_text('[remote "origin"]\n\turl = https://github.com/zb1005/-t-.git\n', encoding="utf-8")
    assert _parse_github_remote_slug(project_root=tmp_path) == "zb1005/-t-"

    kw = _subprocess_no_window_kwargs()
    assert kw["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert kw["env"]["GCM_INTERACTIVE"] == "never"


def test_bull_trap_detector_triggers_and_respects_t1():
    import pandas as pd

    from etf_t.analysis.macd_t import compute_macd_frame, generate_intraday_t_markers

    # Synthesize 2 days of 5m bars with a clean BOLL_UP false breakout slammed below VWAP
    rows = []
    # Warmup day 1 (48 bars flat around 0.900)
    base_times = pd.date_range("2026-12-21 09:35:00", periods=24, freq="5min").tolist() + pd.date_range(
        "2026-12-21 13:05:00", periods=24, freq="5min"
    ).tolist()
    for t in base_times:
        rows.append({"datetime": t.strftime("%Y-%m-%d %H:%M:%S"), "open": 0.900, "high": 0.901, "low": 0.899, "close": 0.900, "volume": 1e7, "amount": 9e6})
    # Day 2 morning bull trap: surge 09:35..09:45 above BOLL_UP & VWAP, then slam below VWAP at 09:50!
    d2 = [
        ("2026-12-22 09:35:00", 0.898, 0.903, 0.896, 0.903, 5e7),
        ("2026-12-22 09:40:00", 0.903, 0.910, 0.902, 0.909, 6e7),
        ("2026-12-22 09:45:00", 0.909, 0.912, 0.905, 0.908, 7e7),
        ("2026-12-22 09:50:00", 0.907, 0.907, 0.899, 0.900, 4e7),
        ("2026-12-22 09:55:00", 0.900, 0.900, 0.894, 0.895, 4e7),
    ]
    for ts, op, hi, lo, cl, vol in d2:
        rows.append({"datetime": ts, "open": op, "high": hi, "low": lo, "close": cl, "volume": vol, "amount": vol * cl})
    df = compute_macd_frame(pd.DataFrame(rows), is_intraday=True)

    # Full position with prior 5d gain (+2.0%) MUST catch the 09:50 bull trap!
    cap_held = evaluate_t_capability({"held_shares": 200_000, "sellable_shares": 200_000}, available_cash=0.0)
    m_held = generate_intraday_t_markers(df, cap_held, prior_5d_ret_pct=2.0)
    bt_sells = [m for m in m_held if m.get("is_bull_trap") and m["type"] == "sell"]
    assert len(bt_sells) >= 1
    assert bt_sells[0]["time"] == "2026-12-22 09:50:00"

    # Multi-factor shrinking market + weak broad indices -> triggers with >= 75 score
    shrink_ctx = {
        ("2026-12-22", "09:50"): {
            "vol_vs_prev_pct": -24.0,
            "vol_vs_5d_pct": -12.0,
            "b300_below_vwap": False,
            "b300_red": True,
            "bcyb_below_vwap": False,
            "bcyb_red": True,
            "expanding_shield": False,
        }
    }
    m_mf = generate_intraday_t_markers(df, cap_held, prior_5d_ret_pct=2.0, market_ctx=shrink_ctx)
    bt_mf = [m for m in m_mf if m.get("is_bull_trap") and m["type"] == "sell"]
    assert len(bt_mf) >= 1
    assert bt_mf[0]["bull_trap_score"] >= 75
    assert "市场缩量" in bt_mf[0]["reason"]

    # Expanding market volume (>= +15%) MUST trigger Expanding-Volume Washout Shield and BLOCK sell!
    expand_entry = {
        "vol_vs_prev_pct": 22.0,
        "vol_vs_5d_pct": 19.0,
        "b300_below_vwap": True,
        "b300_red": True,
        "bcyb_below_vwap": True,
        "bcyb_red": True,
        "expanding_shield": True,
    }
    expand_ctx = {("2026-12-22", "09:50"): expand_entry, ("2026-12-22", "09:55"): expand_entry}
    m_exp = generate_intraday_t_markers(df, cap_held, prior_5d_ret_pct=2.0, market_ctx=expand_ctx, bull_trap_only=True)
    assert len(m_exp) == 0

    # Strong broad indices (both above VWAP & green) suppress marginal bull trap (< 75 score)
    strong_entry = {
        "vol_vs_prev_pct": -5.0,
        "vol_vs_5d_pct": -2.0,
        "b300_below_vwap": False,
        "b300_red": False,
        "bcyb_below_vwap": False,
        "bcyb_red": False,
        "expanding_shield": False,
    }
    strong_idx_ctx = {("2026-12-22", "09:50"): strong_entry, ("2026-12-22", "09:55"): strong_entry}
    m_strong = generate_intraday_t_markers(df, cap_held, prior_5d_ret_pct=2.0, market_ctx=strong_idx_ctx, bull_trap_only=True)
    assert len(m_strong) == 0

    # Watch-only MUST NOT emit a sell signal (only info anti-FOMO warn!)
    cap_watch = evaluate_t_capability(None, available_cash=200_000.0)
    m_watch = generate_intraday_t_markers(df, cap_watch, prior_5d_ret_pct=2.0, market_ctx=shrink_ctx)
    assert all(m["type"] != "sell" for m in m_watch)
    assert any(m.get("is_bull_trap") and m["type"] == "info" for m in m_watch)

    # Negative 5d return (oversold bottom test) MUST NOT fire bull-trap sell!
    m_down = generate_intraday_t_markers(df, cap_held, prior_5d_ret_pct=-3.5, bull_trap_only=True)
    assert len(m_down) == 0


