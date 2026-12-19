"""Çevrimdışı birim testleri — Canlı 4H Sniper Tarayıcı (ağa çıkmaz, CLAUDE.md)."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src.scanner.html_board import write_live_board
from src.scanner.notify import format_telegram_message
from src.scanner.s1_donchian import (
    MarketMeta,
    OpenPosition,
    ScannerConfig,
    compute_btc_regime,
    compute_trail_update,
    evaluate_symbol,
    size_position,
)


def _make_4h_df(closes: list[float], spread: float = 0.5, vol: list[float] | None = None) -> pd.DataFrame:
    n = len(closes)
    ts = pd.date_range("2026-01-01", periods=n, freq="4h", tz="UTC")
    c = np.array(closes, dtype=float)
    o = np.roll(c, 1)
    o[0] = c[0]
    h = np.maximum(o, c) + spread
    l = np.minimum(o, c) - spread
    v = np.array(vol if vol is not None else [1000.0] * n, dtype=float)
    return pd.DataFrame({"ts": ts, "open": o, "high": h, "low": l, "close": c, "volume": v})


META_STD = MarketMeta(
    tick=Decimal("0.01"),
    step=Decimal("0.1"),
    min_qty=Decimal("0.1"),
    min_cost=Decimal("2.0"),
)


def test_s1_long_breakout_with_btc_bull_regime():
    # 70 bars flat around 100, then strong volatility breakout to 112 on bar 70
    closes = [100.0 + (0.2 if i % 2 == 0 else -0.2) for i in range(70)] + [112.0]
    vols = [1000.0] * 70 + [2500.0]
    df = _make_4h_df(closes, spread=0.3, vol=vols)
    # BTC trending up -> BULL regime
    btc = _make_4h_df([80000.0 + i * 100.0 for i in range(71)], spread=50.0)

    cfg = ScannerConfig(regime_mode="BTC_4H", equity=Decimal("100"), risk_pct=Decimal("1.5"), max_lev=Decimal("3"))
    sigs, near = evaluate_symbol("SOL/USDT:USDT", df, btc, META_STD, cfg)

    assert len(sigs) == 1
    s = sigs[0]
    assert s.kind == "S1_BREAKOUT"
    assert s.side == "LONG"
    assert s.initial_sl < s.entry
    assert s.vol_ratio > 2.0
    assert s.min_order_ok is True
    assert near is None


def test_s1_blocked_by_btc_bear_but_allowed_in_forex_own_4h_mode():
    closes = [100.0 + (0.2 if i % 2 == 0 else -0.2) for i in range(70)] + [112.0]
    df = _make_4h_df(closes, spread=0.3)
    # BTC trending down -> BEAR regime blocks LONG in BTC_4H mode
    btc_bear = _make_4h_df([90000.0 - i * 100.0 for i in range(71)], spread=50.0)

    sigs_btc, _ = evaluate_symbol("SOL/USDT:USDT", df, btc_bear, META_STD, ScannerConfig(regime_mode="BTC_4H"))
    assert sigs_btc == []

    # Same coin in OWN_4H (Forex/bağımsız) mode triggers LONG
    sigs_own, _ = evaluate_symbol("SOL/USDT:USDT", df, btc_bear, META_STD, ScannerConfig(regime_mode="OWN_4H"))
    assert len(sigs_own) == 1
    assert sigs_own[0].side == "LONG"


def test_zero_lookahead_future_bars_do_not_change_past_decision():
    closes = [100.0 + (0.2 if i % 2 == 0 else -0.2) for i in range(70)] + [112.0]
    df_t = _make_4h_df(closes, spread=0.3)
    btc_t = _make_4h_df([80000.0 + i * 100.0 for i in range(71)], spread=50.0)
    cfg = ScannerConfig(regime_mode="BTC_4H")

    sigs_1, _ = evaluate_symbol("ETH/USDT:USDT", df_t, btc_t, META_STD, cfg)

    # Append 5 future bars and evaluate on prefix up to bar 71 -> must match identically
    df_ext = _make_4h_df(closes + [90.0, 85.0, 130.0, 125.0, 140.0], spread=0.3)
    btc_ext = _make_4h_df([80000.0 + i * 100.0 for i in range(76)], spread=50.0)
    sigs_2, _ = evaluate_symbol("ETH/USDT:USDT", df_ext.iloc[:71].reset_index(drop=True), btc_ext.iloc[:71].reset_index(drop=True), META_STD, cfg)

    assert len(sigs_1) == len(sigs_2) == 1
    assert sigs_1[0].entry == sigs_2[0].entry
    assert sigs_1[0].initial_sl == sigs_2[0].initial_sl


def test_near_breakout_watchlist_triggers_within_threshold():
    # Donchian high is 100.5; last close is 99.8 (0.7% below high -> within 1.5%)
    closes = [100.0] * 70 + [99.8]
    df = _make_4h_df(closes, spread=0.5)
    btc_bull = _make_4h_df([80000.0 + i * 50.0 for i in range(71)], spread=50.0)

    sigs, near = evaluate_symbol("AVAX/USDT:USDT", df, btc_bull, META_STD, ScannerConfig(near_pct=1.5))
    assert sigs == []
    assert near is not None
    assert near.kind == "NEAR_BREAKOUT"
    assert near.side == "LONG"
    assert 0.0 < near.dist_to_breakout_pct <= 1.5


def test_s3_funding_squeeze_long_signal():
    closes = [100.0] * 65 + [99.0, 99.2, 99.4, 99.5, 99.6, 102.5]
    df = _make_4h_df(closes, spread=0.3)
    btc_bear = _make_4h_df([90000.0 - i * 50.0 for i in range(71)], spread=50.0)

    # Deep negative funding (-0.02% avg) -> S3 LONG even when BTC is bear
    sigs, _ = evaluate_symbol(
        "DOGE/USDT:USDT", df, btc_bear, META_STD,
        ScannerConfig(regime_mode="BTC_4H"),
        funding_rates=[-0.0002, -0.00025, -0.00018],
    )
    assert any(s.kind == "S3_FUNDING_SQUEEZE" and s.side == "LONG" for s in sigs)


def test_decimal_position_sizing_respects_step_min_cost_and_leverage_cap():
    cfg = ScannerConfig(equity=Decimal("100"), risk_pct=Decimal("1.5"), max_lev=Decimal("3"))
    # Normal stop: entry=100, sl=95 (5% stop) -> risk 1.5$ / 5 = 0.3 qty, notional 30$ <= 300$
    qty, notional, risk_usd, margin, ok = size_position(100.0, 95.0, META_STD, cfg)
    assert ok is True
    assert qty == Decimal("0.3")
    assert notional == Decimal("30.0")
    assert risk_usd == Decimal("1.5")
    assert margin == Decimal("10.0")

    # Very tight stop (0.1%): capped by max_lev=3x -> notional <= 300$ -> qty <= 3.0
    qty2, notional2, _, _, ok2 = size_position(100.0, 99.9, META_STD, cfg)
    assert ok2 is True
    assert notional2 <= Decimal("300")

    # Min cost failure on tiny equity
    tiny_cfg = ScannerConfig(equity=Decimal("5"), risk_pct=Decimal("0.5"), max_lev=Decimal("1"))
    _, _, _, _, ok3 = size_position(100.0, 95.0, META_STD, tiny_cfg)
    assert ok3 is False


def test_chandelier_trail_moves_monotonically_and_detects_stop():
    closes = [100.0] * 30 + [102.0, 105.0, 110.0, 115.0, 114.0]
    df = _make_4h_df(closes, spread=0.5)
    opened_ts = (df["ts"].iloc[29] + pd.Timedelta("4h")).isoformat()
    pos = OpenPosition(
        symbol="SOL/USDT:USDT", side="LONG", entry=100.0,
        initial_sl=95.0, current_sl=95.0, peak=100.5, opened_ts=opened_ts,
    )
    cfg = ScannerConfig(trail_mult=3.0, atr_len=14)
    upd = compute_trail_update(pos, df, cfg, Decimal("0.01"))
    assert upd.stopped_out is False
    assert upd.moved is True
    assert upd.new_sl > pos.current_sl
    assert upd.current_r > 0

    # Drop below trail stop -> stopped_out=True
    df_stop = _make_4h_df(closes + [90.0], spread=0.5)
    upd2 = compute_trail_update(pos, df_stop, cfg, Decimal("0.01"))
    assert upd2.stopped_out is True


def test_html_board_and_telegram_formatting(tmp_path: Path):
    closes = [100.0 + (0.2 if i % 2 == 0 else -0.2) for i in range(70)] + [112.0]
    df = _make_4h_df(closes, spread=0.3, vol=[1000.0] * 70 + [2200.0])
    btc = _make_4h_df([80000.0 + i * 100.0 for i in range(71)], spread=50.0)
    cfg = ScannerConfig()
    sigs, _ = evaluate_symbol("SOL/USDT:USDT", df, btc, META_STD, cfg)
    reg, bc, be = compute_btc_regime(btc, 50)

    msg = format_telegram_message(reg, bc, sigs, [], [])
    assert "SOL" in msg and "LONG" in msg

    out = write_live_board(
        tmp_path / "board.html", cfg, 50, reg, bc, be, sigs, [], [], {"SOL/USDT:USDT": df}
    )
    html = out.read_text(encoding="utf-8")
    assert "lightweight-charts@5.0.8" in html
    assert "SOL/USDT:USDT" in html


def test_tradfi_synthetic_filter():
    from scripts.scanner import is_tradfi_synthetic

    assert is_tradfi_synthetic("NCCOGOLD2USD/USDT:USDT") is True
    assert is_tradfi_synthetic("NCSKANTHROPIC2USD/USDT:USDT") is True
    assert is_tradfi_synthetic("BTC/USDT:USDT") is False
    assert is_tradfi_synthetic("SOL/USDT:USDT") is False

