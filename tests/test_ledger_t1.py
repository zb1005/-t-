"""Unit tests for strict A-share T+1 ledger and 万0.5 免5 fee calculations."""

from __future__ import annotations

import pytest

from etf_t.backtest.ledger import PositionState, T1AccountLedger, T1ViolationError
from etf_t.config import AccountConfig


def test_commission_half_bps_no_min5():
    cfg = AccountConfig(initial_capital=200_000.0, commission_rate=0.00005, min_commission=0.0)
    ledger = T1AccountLedger(config=cfg, slippage_bps=0.0)
    # 20,000 RMB notional at 0.005% = 1.00 RMB (NOT 5.00 RMB!)
    assert abs(ledger.calc_commission(20_000.0) - 1.0) < 1e-9
    # 5,000 RMB notional = 0.25 RMB
    assert abs(ledger.calc_commission(5_000.0) - 0.25) < 1e-9


def test_strict_t1_blocks_same_day_sell_and_unlocks_next_day():
    cfg = AccountConfig(initial_capital=200_000.0, commission_rate=0.00005, min_commission=0.0)
    ledger = T1AccountLedger(config=cfg, slippage_bps=0.0)
    ledger.roll_day("2026-10-12")
    bought = ledger.buy("510300", 5000, 4.000, "2026-10-12", bar_idx=0, bucket="core", strategy="test")
    assert bought == 5000
    assert ledger.positions["510300"].frozen_shares == 5000
    assert ledger.positions["510300"].sellable_shares == 0

    # Selling on same day MUST raise T1ViolationError
    with pytest.raises(T1ViolationError):
        ledger.sell("510300", 1000, 4.050, "2026-10-12", bar_idx=0, strict_t1=True)

    # Next trading day unlocks all frozen shares
    ledger.roll_day("2026-10-13")
    assert ledger.positions["510300"].sellable_shares == 5000
    assert ledger.positions["510300"].frozen_shares == 0
    sold = ledger.sell("510300", 5000, 4.100, "2026-10-13", bar_idx=1, bucket="core", strategy="test")
    assert sold == 5000
    assert len(ledger.closed_trades) == 1
    tr = ledger.closed_trades[0]
    # Gross = (4.1 - 4.0) * 5000 = 500; Fees = 20000*0.00005 + 20500*0.00005 = 1.0 + 1.025 = 2.025
    assert abs(tr.gross_pnl - 500.0) < 1e-6
    assert abs(tr.commission - 2.025) < 1e-4
    assert abs(tr.net_pnl - 497.975) < 1e-2


def test_intraday_t_eod_neutral_preserves_total_shares_and_freezes_turned_shares():
    cfg = AccountConfig(initial_capital=200_000.0, commission_rate=0.00005, min_commission=0.0)
    ledger = T1AccountLedger(config=cfg, slippage_bps=0.0)
    ledger.positions["512480"] = PositionState(symbol="512480", sellable_shares=40_000, frozen_shares=0, avg_cost=1.0)
    ledger.cash = 50_000.0
    ledger.roll_day("2026-10-15")

    # Positive T: buy 20,000 at 0.990, sell 20,000 base at 1.005 -> +300 gross
    rec = ledger.record_intraday_t_pair(
        symbol="512480",
        shares=20_000,
        buy_price=0.990,
        sell_price=1.005,
        entry_time="2026-10-15 10:10:00",
        exit_time="2026-10-15 13:30:00",
        hold_bars=15,
        direction="pos_t",
        strategy="IT_test",
        exit_reason="vwap_target",
    )
    assert rec is not None
    pos = ledger.positions["512480"]
    assert pos.total_shares == 40_000       # EOD neutral!
    assert pos.sellable_shares == 20_000    # Used half of sellable base
    assert pos.frozen_shares == 20_000      # Newly bought shares locked until tomorrow
    assert rec.net_pnl > 295.0

    # Cannot exceed remaining sellable shares
    with pytest.raises(T1ViolationError):
        ledger.record_intraday_t_pair(
            symbol="512480",
            shares=25_000,
            buy_price=0.99,
            sell_price=1.00,
            entry_time="2026-10-15 14:00:00",
            exit_time="2026-10-15 14:30:00",
            hold_bars=6,
            direction="rev_t",
            strategy="IT_test",
            exit_reason="vwap_target",
        )
