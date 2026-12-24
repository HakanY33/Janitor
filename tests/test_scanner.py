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
    assert is_tradfi_synthetic("NCFXUSD2CHF/USDT:USDT") is True
    assert is_tradfi_synthetic("NCFXEUR2USD/USDT:USDT") is True
    assert is_tradfi_synthetic("BTC/USDT:USDT") is False
    assert is_tradfi_synthetic("SOL/USDT:USDT") is False


def _make_1h_df(closes: list[float], spread: float = 0.3, vol: list[float] | None = None) -> pd.DataFrame:
    n = len(closes)
    ts = pd.date_range("2026-01-01", periods=n, freq="1h", tz="UTC")
    c = np.array(closes, dtype=float)
    o = np.roll(c, 1)
    o[0] = c[0]
    h = np.maximum(o, c) + spread
    l = np.minimum(o, c) - spread
    v = np.array(vol if vol is not None else [1000.0] * n, dtype=float)
    return pd.DataFrame({"ts": ts, "open": o, "high": h, "low": l, "close": c, "volume": v})


def test_1h_donchian60_with_btc_4h_and_own_4h_causal_resample():
    # 150 bars gentle uptrend (85 -> 100) + 64 bars flat consolidation around 100 + breakout to 115
    # So OWN_4H EMA50 (~97.5) is clearly BULLISH even before the breakout bar closes a 4H candle.
    closes = (
        [85.0 + i * 0.1 for i in range(150)]
        + [100.0 + (0.15 if i % 2 == 0 else -0.15) for i in range(64)]
        + [115.0]
    )
    vols = [1000.0] * (len(closes) - 1) + [2800.0]
    df_1h = _make_1h_df(closes, spread=0.25, vol=vols)
    btc_4h_bull = _make_4h_df([80000.0 + i * 80.0 for i in range(80)], spread=50.0)
    btc_4h_bear = _make_4h_df([90000.0 - i * 80.0 for i in range(80)], spread=50.0)

    cfg_btc = ScannerConfig(
        timeframe="1h", don_len=60, trail_mult=3.5, regime_mode="BTC_4H",
        equity=Decimal("10"), risk_pct=Decimal("5"), max_lev=Decimal("5"),
    )
    sigs, _ = evaluate_symbol("SOL/USDT:USDT", df_1h, btc_4h_bull, META_STD, cfg_btc)
    assert len(sigs) == 1
    assert sigs[0].side == "LONG"
    assert "1H" in sigs[0].why_tr
    expected_close_ts = (df_1h["ts"].iloc[-1] + pd.Timedelta("1h")).isoformat()
    assert sigs[0].bar_close_ts == expected_close_ts

    # Blocked when BTC 4H is BEAR
    sigs_blocked, _ = evaluate_symbol("SOL/USDT:USDT", df_1h, btc_4h_bear, META_STD, cfg_btc)
    assert sigs_blocked == []

    # Allowed in OWN_4H mode via causal 1H -> 4H resampling
    cfg_own = ScannerConfig(timeframe="1h", don_len=60, trail_mult=3.5, regime_mode="OWN_4H")
    sigs_own, _ = evaluate_symbol("SOL/USDT:USDT", df_1h, btc_4h_bear, META_STD, cfg_own)
    assert len(sigs_own) == 1
    assert sigs_own[0].side == "LONG"


def test_1h_schedule_and_telegram_card_interval():
    from scripts.scanner import seconds_until_next_close
    from src.scanner.notify import format_paper_entry_card
    from src.scanner.paper_bot import PaperPos

    wait_1h = seconds_until_next_close("1h", buffer_sec=15)
    assert 0 < wait_1h <= 3615

    pos = PaperPos(
        pos_id=1, symbol="SOL/USDT:USDT", side="LONG", kind="S1_BREAKOUT",
        entry_ts="2026-12-21T10:00:00+00:00", entry_price=100.0, initial_sl=96.0,
        current_sl=96.0, peak=100.5, qty=0.2, notional=20.0, risk_usd=0.8,
        entry_fee=0.01, funding_paid=0.0, last_bar_ts="2026-12-21T10:00:00+00:00",
        breakout_level=99.5, vol_ratio=2.1, why_tr="1H test",
    )
    txt = format_paper_entry_card(pos, None, "BULL", timeframe="1h")
    assert "interval=60" in txt
    assert "· 1H" in txt


def test_s1_v2_dual_4h_vol_gate_and_disable_s3():
    # Uptrend coin + flat consolidation + breakout
    closes = (
        [85.0 + i * 0.1 for i in range(150)]
        + [100.0 + (0.15 if i % 2 == 0 else -0.15) for i in range(64)]
        + [115.0]
    )
    btc_bull = _make_4h_df([80000.0 + i * 80.0 for i in range(80)], spread=50.0)
    btc_bear = _make_4h_df([90000.0 - i * 80.0 for i in range(80)], spread=50.0)

    # Low volume (0.8x) blocked when min_vol_ratio=1.2
    df_low_vol = _make_1h_df(closes, spread=0.25, vol=[1000.0] * (len(closes) - 1) + [800.0])
    cfg_v2 = ScannerConfig(
        timeframe="1h", don_len=60, trail_mult=3.5, regime_mode="DUAL_4H",
        min_vol_ratio=1.2, enable_s3=False, time_stop_bars=24,
    )
    sigs_low, _ = evaluate_symbol("SOL/USDT:USDT", df_low_vol, btc_bull, META_STD, cfg_v2, funding_rates=[-0.0003, -0.0003, -0.0003])
    assert sigs_low == []  # Both S1 (low vol) and S3 (disabled) blocked!

    # Strong volume (2.0x) + BTC BULL + OWN_4H BULL -> triggers S1 LONG
    df_hi_vol = _make_1h_df(closes, spread=0.25, vol=[1000.0] * (len(closes) - 1) + [2000.0])
    sigs_ok, _ = evaluate_symbol("SOL/USDT:USDT", df_hi_vol, btc_bull, META_STD, cfg_v2)
    assert len(sigs_ok) == 1 and sigs_ok[0].side == "LONG"

    # BTC BEAR conflicts with OWN_4H BULL -> DUAL_4H blocks LONG
    sigs_conflict, _ = evaluate_symbol("SOL/USDT:USDT", df_hi_vol, btc_bear, META_STD, cfg_v2)
    assert sigs_conflict == []


def test_s2_momentum_v_reversal_bypasses_stale_4h_bear_with_btc_1h_bull():
    # Downtrending coin (4H BEAR) suddenly explodes upward on 4.5x volume + huge green body
    closes = [120.0 - i * 0.1 for i in range(210)] + [104.0]
    vols = [1000.0] * 210 + [4500.0]
    df_1h = _make_1h_df(closes, spread=0.15, vol=vols)
    btc_4h_bear = _make_4h_df([90000.0 - i * 80.0 for i in range(80)], spread=50.0)
    btc_1h_bull = _make_1h_df([45000.0 + i * 100.0 for i in range(30)], spread=20.0)
    btc_1h_bear = _make_1h_df([48000.0 - i * 100.0 for i in range(30)], spread=20.0)

    cfg_v21 = ScannerConfig(
        timeframe="1h", don_len=60, trail_mult=3.5, regime_mode="DUAL_4H",
        min_vol_ratio=1.2, enable_s3=False, time_stop_bars=24, enable_momentum=True,
    )
    # BTC 1H BULL -> triggers S2_MOMENTUM LONG even though 4H is BEAR!
    sigs, _ = evaluate_symbol("SOL/USDT:USDT", df_1h, btc_4h_bear, META_STD, cfg_v21, btc_1h=btc_1h_bull)
    assert len(sigs) == 1
    assert sigs[0].kind == "S2_MOMENTUM"
    assert sigs[0].side == "LONG"

    # BTC 1H BEAR -> blocks S2_MOMENTUM LONG
    sigs_blk, _ = evaluate_symbol("SOL/USDT:USDT", df_1h, btc_4h_bear, META_STD, cfg_v21, btc_1h=btc_1h_bear)
    assert sigs_blk == []

    # v3.0 Fail-Closed: missing BTC 1H (UNKNOWN) MUST also block S2_MOMENTUM!
    sigs_unk, _ = evaluate_symbol("SOL/USDT:USDT", df_1h, btc_4h_bear, META_STD, cfg_v21, btc_1h=None)
    assert sigs_unk == []


def test_v3_adx4_nochase_minstop_and_own4h_fail_closed():
    """Janitor v3.0: 4H ADX(14), kovalama üst sınırı (max_ext_atr), dar-stop (min_stop_pct) ve yetersiz 4H'de fail-closed."""
    # 1) Yetersiz 1H geçmişi (100 bar = 25 4H bar < 51) -> OWN_4H fail-closed ("UNKNOWN"), sessizce 1H EMA50'ye düşmemeli!
    short_closes = [85.0 + i * 0.2 for i in range(60)] + [97.0] * 39 + [108.0]
    df_short = _make_1h_df(short_closes, spread=0.2, vol=[1000.0] * 99 + [2500.0])
    btc_bull = _make_4h_df([80000.0 + i * 80.0 for i in range(80)], spread=50.0)
    cfg_dual = ScannerConfig(timeframe="1h", don_len=60, trail_mult=3.5, regime_mode="DUAL_4H", min_vol_ratio=1.2, enable_s3=False)
    sigs_short, _ = evaluate_symbol("NEWCOIN/USDT:USDT", df_short, btc_bull, META_STD, cfg_dual)
    assert sigs_short == []

    # 2) Yeterli 1H geçmişi (300 bar = 75 4H bar) + güçlü trend (yüksek 4H ADX) + temiz kırılım
    trend_closes = [50.0 + i * 0.35 for i in range(230)] + [130.5 + (0.1 if i % 2 == 0 else -0.1) for i in range(69)] + [132.2]
    df_trend = _make_1h_df(trend_closes, spread=0.35, vol=[1000.0] * 299 + [2500.0])

    # a) Kovalama üst sınırı (max_ext_atr=0.5) aşırı uzak kırılımı engeller, 3.0 izin verir
    cfg_tight_nc = ScannerConfig(
        timeframe="1h", don_len=60, trail_mult=3.5, regime_mode="DUAL_4H",
        min_vol_ratio=1.2, enable_s3=False, min_own_adx4=20.0, max_ext_atr=0.5, min_stop_pct=1.0,
    )
    sigs_nc, _ = evaluate_symbol("SOL/USDT:USDT", df_trend, btc_bull, META_STD, cfg_tight_nc)
    assert sigs_nc == []

    cfg_ok = ScannerConfig(
        timeframe="1h", don_len=60, trail_mult=3.5, regime_mode="DUAL_4H",
        min_vol_ratio=1.2, enable_s3=False, min_own_adx4=20.0, max_ext_atr=3.0, min_stop_pct=1.0,
    )
    sigs_ok, _ = evaluate_symbol("SOL/USDT:USDT", df_trend, btc_bull, META_STD, cfg_ok)
    assert len(sigs_ok) == 1 and "4H ADX=" in sigs_ok[0].why_tr

    # b) Dar-stop komisyon tuzağı (min_stop_pct=5.0 -> ~%1.5 stopu engeller)
    cfg_ms = ScannerConfig(
        timeframe="1h", don_len=60, trail_mult=3.5, regime_mode="DUAL_4H",
        min_vol_ratio=1.2, enable_s3=False, min_own_adx4=20.0, max_ext_atr=3.0, min_stop_pct=5.0,
    )
    sigs_ms, _ = evaluate_symbol("XAUT/USDT:USDT", df_trend, btc_bull, META_STD, cfg_ms)
    assert sigs_ms == []

    # c) Yatay testere coin (sinüsoidal salınım -> düşük 4H ADX < 20) -> min_own_adx4=24 tarafından engellenir
    import math
    chop_closes = [100.0 + 2.0 * math.sin(i * 0.45) for i in range(299)] + [105.0]
    df_chop = _make_1h_df(chop_closes, spread=0.8, vol=[1000.0] * 299 + [2500.0])
    cfg_adx = ScannerConfig(
        timeframe="1h", don_len=60, trail_mult=3.5, regime_mode="BTC_4H",
        min_vol_ratio=1.2, enable_s3=False, min_own_adx4=24.0,
    )
    sigs_chop, _ = evaluate_symbol("CHOP/USDT:USDT", df_chop, btc_bull, META_STD, cfg_adx)
    assert sigs_chop == []


