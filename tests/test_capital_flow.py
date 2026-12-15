"""Unit tests for the Dual-Engine ETF Capital Flow Penetration engine."""

from __future__ import annotations

from etf_t.analysis.capital_flow import diagnose_dual_engine


def test_diagnose_detects_market_maker_distortion_and_dip_buy():
    diag = diagnose_dual_engine(
        pct_chg=-1.88,
        premium_pct=0.11,
        leaders_main_net_wan=47400.0,
        etf_main_net_wan=-8995.0,
        active_buy_ratio_pct=48.0,
        has_leaders=True,
    )
    assert diag["tone"] == "bull_dip"
    assert "越跌越买" in diag["tag"]
    assert diag["distortion_note"] is not None
    assert "做市商统计失真" in diag["distortion_note"]


def test_diagnose_detects_bull_trap():
    diag = diagnose_dual_engine(
        pct_chg=1.25,
        premium_pct=-0.05,
        leaders_main_net_wan=-8500.0,
        etf_main_net_wan=200.0,
        active_buy_ratio_pct=52.0,
        has_leaders=True,
    )
    assert diag["tone"] == "warn_high"
    assert "诱多" in diag["tag"]


def test_diagnose_detects_true_rally():
    diag = diagnose_dual_engine(
        pct_chg=1.40,
        premium_pct=0.15,
        leaders_main_net_wan=12500.0,
        etf_main_net_wan=3200.0,
        active_buy_ratio_pct=61.0,
        has_leaders=True,
    )
    assert diag["tone"] == "bull"
    assert "真拉升" in diag["tag"]
