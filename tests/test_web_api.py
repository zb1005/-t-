"""End-to-end API tests for the streamlined MACD T & National Team Web Dashboard."""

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
    assert "MACD" in home.text

    fav = client.get("/favicon.ico")
    assert fav.status_code == 200


def test_portfolio_crud_roundtrip():
    backup = load_portfolio()
    try:
        r0 = client.get("/api/portfolio")
        assert r0.status_code == 200
        body = r0.json()
        assert any(it["code"] == "159558" for it in body["items"])

        # Add watch-only ETF
        r_add = client.post(
            "/api/portfolio/item",
            json={"code": "562500", "name": "机器人ETF", "held_shares": 0, "note": "测试观察"},
        )
        assert r_add.status_code == 200
        assert any(it["code"] == "562500" for it in r_add.json()["portfolio"]["items"])

        # Update account cash
        r_acc = client.post("/api/portfolio/account", json={"available_cash": 10000.0})
        assert r_acc.status_code == 200
        assert r_acc.json()["portfolio"]["account"]["available_cash"] == 10000.0

        # Delete added item
        r_del = client.delete("/api/portfolio/item/562500")
        assert r_del.status_code == 200
        assert not any(it["code"] == "562500" for it in r_del.json()["portfolio"]["items"])
    finally:
        save_portfolio(backup)


def test_workbench_159558_and_national_team():
    r_wb = client.get("/api/workbench/159558?timeframe=5m")
    assert r_wb.status_code == 200
    wb = r_wb.json()
    assert wb["code"] == "159558"
    assert wb["capability"]["mode"] == "reverse_t_only"
    assert len(wb["chart"]["candles"]) > 10
    assert len(wb["chart"]["dif"]) == len(wb["chart"]["candles"])
    assert len(wb["leaders"]) > 0

    r_nt = client.get("/api/national-team")
    assert r_nt.status_code == 200
    nt = r_nt.json()
    assert 0 <= nt["radar"]["score"] <= 100
    assert len(nt["etfs"]) == 16
    assert nt["control_pair"]["huijin_code"] == "588080"
    assert nt["control_pair"]["control_code"] == "588000"


def test_market_scan():
    r_ms = client.get("/api/market-scan")
    assert r_ms.status_code == 200
    ms = r_ms.json()
    assert ms["count"] >= 15
