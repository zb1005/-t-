"""Unit tests for the Desktop Floating Widget T price-level engine and offline WAV chime synthesizer."""

from __future__ import annotations

import wave

from etf_t.analysis.macd_t import compute_t_price_levels
from etf_t.desktop.sound import ensure_chime_wav


def test_t_price_levels_strict_t1_watch_only_no_sell():
    res = compute_t_price_levels(
        price=1.000,
        vwap=0.995,
        boll_up=1.015,
        boll_dn=0.988,
        prev_high=1.020,
        prev_low=0.980,
        ma5=0.992,
        cap_mode="watch_only",
        m5_bias="caution_high",
    )
    assert res["can_sell"] is False
    assert res["sell_price"] is None
    assert res["sell_label"] == "空仓不卖"
    assert res["buy_price"] is not None
    assert res["buy_price"] < 1.000


def test_t_price_levels_t1_locked_no_sell():
    res = compute_t_price_levels(
        price=1.000,
        vwap=0.995,
        boll_up=1.015,
        boll_dn=0.988,
        prev_high=1.020,
        prev_low=0.980,
        ma5=0.992,
        cap_mode="t1_locked",
    )
    assert res["can_sell"] is False
    assert res["sell_price"] is None
    assert res["sell_label"] == "T+1锁定"


def test_t_price_levels_full_position_reverse_t_invariants():
    res = compute_t_price_levels(
        price=0.900,
        vwap=0.892,
        boll_up=0.912,
        boll_dn=0.885,
        prev_high=0.918,
        prev_low=0.880,
        ma5=0.890,
        cap_mode="reverse_t_only",
        m5_bias="neutral",
    )
    assert res["can_sell"] is True
    assert res["sell_label"] == "反T高抛"
    assert res["buy_label"] == "反T接回"
    assert res["sell_price"] == 0.912
    assert res["buy_price"] == 0.892
    assert res["sell_price"] > res["buy_price"]


def test_offline_chime_wav_synthesis():
    for kind in ("buy", "sell", "warn", "test"):
        wav_path = ensure_chime_wav(kind)
        assert wav_path.exists()
        with wave.open(str(wav_path), "rb") as wf:
            assert wf.getnchannels() == 1
            assert wf.getsampwidth() == 2
            assert wf.getframerate() == 22050
            assert wf.getnframes() > 5000
