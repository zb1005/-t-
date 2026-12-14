"""Strict A-share T+1 account ledger with 3-bucket isolation (Core / Swing / Intraday)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from etf_t.backtest.metrics import TradeRecord
from etf_t.config import AccountConfig, DEFAULT_ACCOUNT


class T1ViolationError(ValueError):
    """Raised when an order attempts to sell T+0 frozen shares on a T+1 A-share ETF."""


@dataclass
class OpenLot:
    """Tracks an individual open entry lot for accurate round-trip PnL & holding time."""

    symbol: str
    bucket: str
    strategy: str
    shares: int
    entry_price: float
    entry_fee: float
    entry_slippage: float
    entry_time: str
    entry_bar_idx: int


@dataclass
class PositionState:
    """T+1 compliant position state for a single ETF."""

    symbol: str
    sellable_shares: int = 0   # Acquired on prior trading days -> sellable today
    frozen_shares: int = 0     # Acquired today -> unlocks on next trading day
    avg_cost: float = 0.0
    lots: List[OpenLot] = field(default_factory=list)

    @property
    def total_shares(self) -> int:
        return self.sellable_shares + self.frozen_shares

    def bucket_shares(self, bucket: str) -> int:
        return sum(lot.shares for lot in self.lots if lot.bucket == bucket)


class T1AccountLedger:
    """Strict A-share T+1 portfolio ledger.

    Rules enforced:
    1. Shares bought on trading day D are placed in `frozen_shares` and CANNOT be sold until D+1.
    2. Selling existing `sellable_shares` credits cash immediately (A-share ETF proceeds are usable
       on the same day to buy back ETFs, enabling reverse-T / 正T paired with base position).
    3. Commission defaults to 0.005% (万0.5) with min_commission=0.0 (免5), zero stamp duty.
    4. Lot-level round-trip trade accounting splits Core / Swing / Intraday attribution cleanly.
    """

    def __init__(
        self,
        config: AccountConfig = DEFAULT_ACCOUNT,
        slippage_bps: Optional[float] = None,
    ) -> None:
        self.config = config
        self.slippage_bps = config.default_slippage_bps if slippage_bps is None else slippage_bps
        self.cash: float = config.initial_capital
        self.current_day: Optional[str] = None
        self.positions: Dict[str, PositionState] = {}
        self.closed_trades: List[TradeRecord] = []
        self.total_commission: float = 0.0
        self.total_slippage: float = 0.0

    def roll_day(self, trading_day: str) -> None:
        """Advance to a new trading day and unlock all T+1 frozen shares."""
        if self.current_day is not None and trading_day == self.current_day:
            return
        for pos in self.positions.values():
            if pos.frozen_shares > 0:
                pos.sellable_shares += pos.frozen_shares
                pos.frozen_shares = 0
        self.current_day = trading_day

    def calc_commission(self, notional: float) -> float:
        raw = notional * self.config.commission_rate
        return max(self.config.min_commission, raw)

    def max_buyable_shares(self, price: float, budget: Optional[float] = None) -> int:
        """Return max shares (multiple of 100) affordable within cash/budget after slippage & fee."""
        if price <= 0:
            return 0
        avail_cash = self.cash if budget is None else min(self.cash, budget)
        if avail_cash <= 0:
            return 0
        exec_price = price * (1.0 + self.slippage_bps / 10_000.0)
        unit_cost = exec_price * (1.0 + self.config.commission_rate)
        raw_shares = int(avail_cash // unit_cost)
        shares = (raw_shares // self.config.lot_size) * self.config.lot_size
        while shares > 0:
            notional = shares * exec_price
            if notional + self.calc_commission(notional) <= avail_cash + 1e-9:
                return shares
            shares -= self.config.lot_size
        return 0

    def buy(
        self,
        symbol: str,
        shares: int,
        price: float,
        timestamp: str,
        bar_idx: int,
        bucket: str = "core",
        strategy: str = "unknown",
        override_slippage_bps: Optional[float] = None,
    ) -> int:
        """Buy `shares` (rounded down to 100-share lots). Newly bought shares are T+1 frozen."""
        shares = (int(shares) // self.config.lot_size) * self.config.lot_size
        if shares <= 0 or price <= 0:
            return 0

        slip_bps = self.slippage_bps if override_slippage_bps is None else override_slippage_bps
        exec_price = price * (1.0 + slip_bps / 10_000.0)
        notional = shares * exec_price
        fee = self.calc_commission(notional)
        total_outlay = notional + fee

        if total_outlay > self.cash + 1e-9:
            shares = self.max_buyable_shares(price)
            if shares <= 0:
                return 0
            notional = shares * exec_price
            fee = self.calc_commission(notional)
            total_outlay = notional + fee

        slippage_cost = shares * (exec_price - price)
        self.cash -= total_outlay
        self.total_commission += fee
        self.total_slippage += slippage_cost

        pos = self.positions.setdefault(symbol, PositionState(symbol=symbol))
        prev_total = pos.total_shares
        new_total = prev_total + shares
        pos.avg_cost = (
            (pos.avg_cost * prev_total + total_outlay) / new_total
            if new_total > 0
            else 0.0
        )
        pos.frozen_shares += shares
        pos.lots.append(
            OpenLot(
                symbol=symbol,
                bucket=bucket,
                strategy=strategy,
                shares=shares,
                entry_price=exec_price,
                entry_fee=fee,
                entry_slippage=slippage_cost,
                entry_time=timestamp,
                entry_bar_idx=bar_idx,
            )
        )
        return shares

    def sell(
        self,
        symbol: str,
        shares: int,
        price: float,
        timestamp: str,
        bar_idx: int,
        bucket: Optional[str] = None,
        strategy: str = "unknown",
        exit_reason: str = "signal",
        strict_t1: bool = True,
        override_slippage_bps: Optional[float] = None,
    ) -> int:
        """Sell up to `sellable_shares`. Raises T1ViolationError if strict_t1 and exceeding sellable."""
        pos = self.positions.get(symbol)
        if pos is None or price <= 0:
            return 0
        shares = (int(shares) // self.config.lot_size) * self.config.lot_size
        if shares <= 0:
            return 0

        if shares > pos.sellable_shares:
            if strict_t1:
                raise T1ViolationError(
                    f"T+1 violation on {symbol} at {timestamp}: requested sell {shares}, "
                    f"sellable={pos.sellable_shares}, frozen={pos.frozen_shares}"
                )
            shares = (pos.sellable_shares // self.config.lot_size) * self.config.lot_size
            if shares <= 0:
                return 0

        slip_bps = self.slippage_bps if override_slippage_bps is None else override_slippage_bps
        exec_price = price * (1.0 - slip_bps / 10_000.0)
        notional = shares * exec_price
        fee = self.calc_commission(notional)
        slippage_cost = shares * (price - exec_price)

        self.cash += notional - fee
        self.total_commission += fee
        self.total_slippage += slippage_cost
        pos.sellable_shares -= shares

        # Match FIFO lots (prefer matching bucket first if specified)
        remaining = shares
        matched_entry_value = 0.0
        matched_entry_fee = 0.0
        matched_entry_slip = 0.0
        first_entry_time = timestamp
        first_entry_bar = bar_idx
        matched_bucket = bucket or "core"
        matched_strategy = strategy

        def consume_from_lots(target_bucket: Optional[str]) -> None:
            nonlocal remaining, matched_entry_value, matched_entry_fee, matched_entry_slip
            nonlocal first_entry_time, first_entry_bar, matched_bucket, matched_strategy
            new_lots: List[OpenLot] = []
            for lot in pos.lots:
                if remaining <= 0 or (target_bucket is not None and lot.bucket != target_bucket):
                    new_lots.append(lot)
                    continue
                take = min(remaining, lot.shares)
                ratio = take / lot.shares
                if matched_entry_value == 0.0:
                    first_entry_time = lot.entry_time
                    first_entry_bar = lot.entry_bar_idx
                    matched_bucket = lot.bucket
                    matched_strategy = lot.strategy
                matched_entry_value += take * lot.entry_price
                matched_entry_fee += lot.entry_fee * ratio
                matched_entry_slip += lot.entry_slippage * ratio
                remaining -= take
                left = lot.shares - take
                if left > 0:
                    lot.shares = left
                    lot.entry_fee *= (1.0 - ratio)
                    lot.entry_slippage *= (1.0 - ratio)
                    new_lots.append(lot)
            pos.lots = new_lots

        if bucket is not None:
            consume_from_lots(bucket)
        if remaining > 0:
            consume_from_lots(None)

        avg_entry_price = matched_entry_value / shares if shares > 0 else exec_price
        gross_pnl = (exec_price - avg_entry_price) * shares
        total_fee = matched_entry_fee + fee
        total_slip = matched_entry_slip + slippage_cost
        net_pnl = gross_pnl - total_fee
        ret_pct = (net_pnl / matched_entry_value * 100.0) if matched_entry_value > 0 else 0.0

        self.closed_trades.append(
            TradeRecord(
                symbol=symbol,
                bucket=matched_bucket,
                strategy=matched_strategy,
                direction="long",
                entry_time=first_entry_time,
                exit_time=timestamp,
                shares=shares,
                entry_price=round(avg_entry_price, 4),
                exit_price=round(exec_price, 4),
                gross_pnl=round(gross_pnl, 2),
                commission=round(total_fee, 4),
                slippage_cost=round(total_slip, 4),
                net_pnl=round(net_pnl, 2),
                return_pct=round(ret_pct, 4),
                hold_bars=max(1, bar_idx - first_entry_bar),
                exit_reason=exit_reason,
            )
        )

        if pos.total_shares == 0:
            pos.avg_cost = 0.0
        return shares

    def record_intraday_t_pair(
        self,
        symbol: str,
        shares: int,
        buy_price: float,
        sell_price: float,
        entry_time: str,
        exit_time: str,
        hold_bars: int,
        direction: str,  # "pos_t" (buy first, sell base) or "rev_t" (sell base, buy back)
        strategy: str,
        exit_reason: str,
        override_slippage_bps: Optional[float] = None,
    ) -> Optional[TradeRecord]:
        """Execute a strictly EOD-neutral intraday T round-trip on an ETF holding sellable base shares.

        Under T+1:
        - `pos_t`: Buy `shares` intraday (frozen) + Sell `shares` from base `sellable_shares`.
          End-of-day total share count is UNCHANGED; `sellable_shares` decreases by `shares` and
          `frozen_shares` increases by `shares` (which unlocks tomorrow).
        - `rev_t`: Sell `shares` from base `sellable_shares` + Buy back `shares` intraday (frozen).
          End-of-day total share count is UNCHANGED!
        """
        pos = self.positions.get(symbol)
        shares = (int(shares) // self.config.lot_size) * self.config.lot_size
        if shares <= 0 or pos is None:
            return None
        if shares > pos.sellable_shares:
            raise T1ViolationError(
                f"Intraday T requires sellable base shares on {symbol}: need {shares}, "
                f"sellable={pos.sellable_shares}"
            )

        slip_bps = self.slippage_bps if override_slippage_bps is None else override_slippage_bps
        exec_buy = buy_price * (1.0 + slip_bps / 10_000.0)
        exec_sell = sell_price * (1.0 - slip_bps / 10_000.0)

        buy_notional = shares * exec_buy
        sell_notional = shares * exec_sell
        buy_fee = self.calc_commission(buy_notional)
        sell_fee = self.calc_commission(sell_notional)
        total_fee = buy_fee + sell_fee
        slip_cost = shares * ((exec_buy - buy_price) + (sell_price - exec_sell))

        # Check cash requirement for positive T (buy first requires cash upfront)
        if direction == "pos_t" and (buy_notional + buy_fee) > self.cash + 1e-9:
            return None

        # Update T+1 share status (net shares unchanged, sellable -> frozen for today!)
        pos.sellable_shares -= shares
        pos.frozen_shares += shares

        gross_pnl = (exec_sell - exec_buy) * shares
        net_pnl = gross_pnl - total_fee
        self.cash += net_pnl
        self.total_commission += total_fee
        self.total_slippage += slip_cost

        ref_notional = buy_notional if direction == "pos_t" else sell_notional
        ret_pct = (net_pnl / ref_notional * 100.0) if ref_notional > 0 else 0.0

        rec = TradeRecord(
            symbol=symbol,
            bucket="intraday",
            strategy=strategy,
            direction=direction,
            entry_time=entry_time,
            exit_time=exit_time,
            shares=shares,
            entry_price=round(exec_buy if direction == "pos_t" else exec_sell, 4),
            exit_price=round(exec_sell if direction == "pos_t" else exec_buy, 4),
            gross_pnl=round(gross_pnl, 2),
            commission=round(total_fee, 4),
            slippage_cost=round(slip_cost, 4),
            net_pnl=round(net_pnl, 2),
            return_pct=round(ret_pct, 4),
            hold_bars=max(1, hold_bars),
            exit_reason=exit_reason,
        )
        self.closed_trades.append(rec)
        return rec

    def total_equity(self, prices: Dict[str, float]) -> float:
        """Mark-to-market total portfolio equity."""
        mkt = 0.0
        for sym, pos in self.positions.items():
            if pos.total_shares > 0:
                mkt += pos.total_shares * prices.get(sym, pos.avg_cost)
        return self.cash + mkt
