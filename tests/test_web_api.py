"""End-to-end API tests for v2.1 MACD T, Dual-Engine Capital Flow, Huijin Position Share & 2s/5s Live Endpoints."""

from __future__ import annotations

from fastapi.testclient import TestClient

from etf_t.data.portfolio import load_portfolio, save_portfolio
from etf_t.web.app import app

client = TestClient(app)


def test_health_and_static():
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"

    home = client.get("/")
    assert home.status_code == 200
    assert "双引擎资金" in home.text
    assert "2秒" in home.text

    fav = client.get("/favicon.ico")
    assert fav.status_code == 200


def test_portfolio_crud_roundtrip():
    backup = load_portfolio()
    try:
        r0 = client.get("/api/portfolio")
        assert r0.status_code == 200
        assert any(it["code"] == "159558" for it in r0.json()["items"])

        r_add = client.post(
            "/api/portfolio/item",
            json={"code": "159326", "name": "电网设备ETF华夏", "held_shares": 0, "note": "测试观察"},
        )
        assert r_add.status_code == 200
        assert any(it["code"] == "159326" for it in r_add.json()["portfolio"]["items"])

        r_acc = client.post("/api/portfolio/account", json={"available_cash": 10000.0})
        assert r_acc.status_code == 200
        assert r_acc.json()["portfolio"]["account"]["available_cash"] == 10000.0

        r_del = client.delete("/api/portfolio/item/159326")
        assert r_del.status_code == 200
        assert not any(it["code"] == "159326" for it in r_del.json()["portfolio"]["items"])
    finally:
        save_portfolio(backup)


def test_workbench_live_tick_and_flow_history():
    r_wb = client.get("/api/workbench/159558?timeframe=5m")
    assert r_wb.status_code == 200
    wb = r_wb.json()
    assert wb["code"] == "159558"
    assert wb["capability"]["mode"] == "reverse_t_only"
    assert len(wb["chart"]["candles"]) > 10
    assert "capital_flow" in wb
    assert wb["capital_flow"]["engine_b"]["constituent_count"] == 10

    r_tick = client.get("/api/live-tick/159558")
    assert r_tick.status_code == 200
    tk = r_tick.json()
    assert tk["code"] == "159558"
    assert "engine_a" in tk["capital_flow"] and "engine_b" in tk["capital_flow"]
    assert len(tk["capital_flow"]["live_series"]) >= 1

    r_fh = client.get("/api/flow-history/159558?days=5")
    assert r_fh.status_code == 200
    fh = r_fh.json()
    assert fh["days"] >= 3
    assert len(fh["rows"]) >= 3


def test_national_team_position_structure_and_live():
    r_nt = client.get("/api/national-team")
    assert r_nt.status_code == 200
    nt = r_nt.json()
    assert 0 <= nt["radar"]["score"] <= 100
    assert len(nt["etfs"]) == 16

    ps = nt["position_structure"]
    assert ps["base_total_mv_yi"] > 10000
    assert ps["est_current_mv_yi"] > 1000
    assert ps["total_position_level_pct"] > 0
    assert len(ps["group_allocation"]) == 7
    # Total weights across 7 groups should sum to ~100%
    w_sum = sum(g["current_weight_pct"] for g in ps["group_allocation"])
    assert 99.5 <= w_sum <= 100.5
    assert len(ps["history_20d"]) >= 5

    r_live = client.get("/api/national-team/live")
    assert r_live.status_code == 200
    assert "position_structure" in r_live.json()


def test_market_scan_and_live():
    r_ms = client.get("/api/market-scan")
    assert r_ms.status_code == 200
    assert r_ms.json()["count"] >= 20

    r_ml = client.get("/api/market-scan/live")
    assert r_ml.status_code == 200
    assert r_ml.json()["count"] >= 20
