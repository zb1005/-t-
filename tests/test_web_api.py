"""API tests for the FastAPI Web monitoring dashboard."""

from __future__ import annotations

from fastapi.testclient import TestClient

from etf_t.web.app import app

client = TestClient(app)


def test_health_and_index():
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["account"]["initial_capital"] == 200_000.0
    assert body["account"]["commission_rate"] == 0.00005
    assert body["account"]["min_commission"] == 0.0

    r_idx = client.get("/")
    assert r_idx.status_code == 200
    assert "A股 T+1 ETF 量化做T与主升段看板" in r_idx.text


def test_calculator_endpoint_200k_half_bps():
    r = client.get("/api/calculator?price=2.0&capital_rmb=200000&commission_bps=0.5&slippage_bps=5&base_shares=15000")
    assert r.status_code == 200
    d = r.json()
    # Intraday standard budget = 20,000 RMB -> 10,000 shares at 2.0 -> 2.00 RMB round-trip commission (免5!)
    assert d["buckets"]["intraday"]["shares"] == 10_000
    assert abs(d["buckets"]["intraday"]["est_rt_commission_rmb"] - 2.0) < 1e-6
    assert d["max_t1_sellable_tranche_shares"] == 10_000
    assert abs(d["rt_cost_bps"] - 11.0) < 1e-6


def test_benchmark_and_eod_endpoints():
    r_bench = client.get("/api/benchmark")
    assert r_bench.status_code == 200
    b = r_bench.json()
    assert len(b["leaderboard"]) >= 10
    assert "champions" in b
    assert "combined_portfolio" in b

    r_eod = client.get("/api/scan/eod")
    assert r_eod.status_code == 200
    eod = r_eod.json()
    assert "regime" in eod
    assert len(eod["uptrend_board"]) >= 15
    assert len(eod["swing_board"]) >= 15
