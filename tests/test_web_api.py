"""End-to-end API tests for v2.2 MACD T, Audio Alert Log, Dual-Engine Flow, 2Y Huijin & Daily Archive."""

from __future__ import annotations

from fastapi.testclient import TestClient

from etf_t.data.portfolio import load_portfolio, save_portfolio
from etf_t.data.recorder import ALERTS_ARCHIVE_DIR, NOTES_ARCHIVE_DIR
from etf_t.web.app import app

client = TestClient(app)


def test_health_and_static():
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert r.json()["version"] == "2.7.0"

    home = client.get("/")
    assert home.status_code == 200
    assert "双引擎资金" in home.text
    assert "多因子诱多共振雷达" in home.text
    assert "2秒" in home.text
    assert "提醒音" in home.text
    assert "近1年" in home.text and "近2年" in home.text
    assert "历史存档与复盘" in home.text
    assert "风险偏好气候" in home.text
    assert "悬浮小窗" in home.text
    assert "/static/vendor/echarts.min.js" in home.text

    diag = client.get("/api/diagnostics")
    assert diag.status_code == 200
    dj = diag.json()
    assert dj["all_core_ok"] is True
    assert len(dj["sources"]) >= 5

    ff = client.get("/api/float-feed")
    assert ff.status_code == 200
    fj = ff.json()
    assert fj["count"] >= 1
    first = fj["items"][0]
    assert first["code"] == "159558"
    assert first["t_levels"]["can_sell"] is True
    assert first["t_levels"]["sell_price"] is not None
    assert first["t_levels"]["buy_price"] is not None
    assert first["t_levels"]["sell_price"] > first["t_levels"]["buy_price"]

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
    assert wb["huijin_regime"] is not None
    assert "regime_code" in wb["huijin_regime"]
    assert wb["daily_trend_context"]["combined_tag"]
    assert "bull_trap_radar" in wb and len(wb["bull_trap_radar"]["factors"]) == 6
    assert "market_volume_pacing" in wb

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


def test_national_team_position_structure_2y_and_live():
    r_nt = client.get("/api/national-team")
    assert r_nt.status_code == 200
    nt = r_nt.json()
    assert 0 <= nt["radar"]["score"] <= 100
    assert len(nt["etfs"]) == 16
    assert "risk_appetite" in nt and nt["risk_appetite"]["label"]

    ps = nt["position_structure"]
    assert ps["base_total_mv_yi"] > 10000
    assert ps["est_current_mv_yi"] > 1000
    assert ps["total_position_level_pct"] > 0
    assert "level_delta_1y_pct" in ps
    assert len(ps["group_allocation"]) == 7
    # Total weights across 7 groups should sum to ~100%
    w_sum = sum(g["current_weight_pct"] for g in ps["group_allocation"])
    assert 99.5 <= w_sum <= 100.5
    assert len(ps["history_20d"]) >= 5
    assert len(ps["history_1y"]) >= 40
    assert len(ps["history_2y"]) >= 90
    assert ps["history_2y"][0]["hs300_price"] > 0
    assert ps["history_2y"][-1]["hs300_price"] > 0

    r_live = client.get("/api/national-team/live")
    assert r_live.status_code == 200
    assert "position_structure" in r_live.json()
    assert "risk_appetite" in r_live.json()


def test_market_scan_and_live():
    r_ms = client.get("/api/market-scan")
    assert r_ms.status_code == 200
    ms = r_ms.json()
    assert ms["count"] >= 20
    assert ms["risk_appetite"] is not None

    r_ml = client.get("/api/market-scan/live")
    assert r_ml.status_code == 200
    assert r_ml.json()["count"] >= 20
    assert r_ml.json()["risk_appetite"] is not None


def test_alerts_and_archive_note_roundtrip():
    test_day = "2099-01-02"
    alert_file = ALERTS_ARCHIVE_DIR / f"{test_day}.jsonl"
    note_file = NOTES_ARCHIVE_DIR / f"{test_day}.json"
    try:
        payload = {
            "date": test_day,
            "time": "10:15:00",
            "code": "159558",
            "name": "半导体设备ETF易方达",
            "signal_key": "159558:marker:5m:2099-01-02 10:15:反T高抛·顶背离",
            "side": "sell",
            "title": "[5m] 反T高抛·顶背离",
            "price": 0.912,
            "reason": "测试防重复持久化",
            "flow_tag": "冲高诱多预警",
        }
        r1 = client.post("/api/alerts/log", json=payload)
        assert r1.status_code == 200
        assert r1.json()["saved"] is True
        assert r1.json()["duplicate"] is False

        # Second identical signal_key must be deduplicated cleanly
        r2 = client.post("/api/alerts/log", json=payload)
        assert r2.status_code == 200
        assert r2.json()["saved"] is False
        assert r2.json()["duplicate"] is True

        r_get = client.get(f"/api/alerts/{test_day}")
        assert r_get.status_code == 200
        assert len(r_get.json()["alerts"]) == 1

        # Save & read review note + archive day bundle + JSON export
        r_note = client.post(
            f"/api/archive/note/{test_day}",
            json={
                "rating": "优秀",
                "market_summary": "测试大盘复盘",
                "t_review": "反T高抛精准",
                "improvements": "继续遵守开盘30分钟趋势开关",
            },
        )
        assert r_note.status_code == 200
        assert r_note.json()["note"]["rating"] == "优秀"

        r_list = client.get("/api/archive/list")
        assert r_list.status_code == 200
        assert any(d["date"] == test_day and d["has_note"] and d["alerts_count"] == 1 for d in r_list.json()["dates"])

        r_day = client.get(f"/api/archive/day/{test_day}")
        assert r_day.status_code == 200
        day_bundle = r_day.json()
        assert len(day_bundle["alerts"]) == 1
        assert day_bundle["review_note"]["t_review"] == "反T高抛精准"

        r_exp = client.get(f"/api/archive/export/{test_day}")
        assert r_exp.status_code == 200
        assert f'etf_archive_{test_day}.json' in r_exp.headers.get("content-disposition", "")
    finally:
        if alert_file.exists():
            alert_file.unlink()
        if note_file.exists():
            note_file.unlink()
