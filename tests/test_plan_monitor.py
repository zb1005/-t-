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
    assert r_h.json()["version"] == "2.5.0"

    r_p = client.get("/api/daily-plan")
    assert r_p.status_code == 200
    body = r_p.json()
    assert "etf_plans" in body and "summary_counts" in body and "sync_state" in body
