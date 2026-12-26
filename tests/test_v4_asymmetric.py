"""Janitor v4.0 Asymmetric Engine, Fixed-TP, Daily Kill-Switch ve On-Exchange TP birim testleri."""
from __future__ import annotations

import sqlite3
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest

from src.scanner.notify import format_paper_entry_card
from src.scanner.paper_bot import PaperLedger
from src.scanner.s1_donchian import MarketMeta, ScannerConfig, SignalCard
from src.scanner.v4_asymmetric import (
    compute_market_flush_breadth,
    evaluate_v4_symbol,
    resample_complete_4h,
)
from src.scanner.vst_adapter import BingxVstDemoAdapter

META = MarketMeta(
    tick=Decimal("0.01"),
    step=Decimal("0.01"),
    min_qty=Decimal("0.01"),
    min_cost=Decimal("2"),
)


def _make_btc_4h(bull: bool, n: int = 80, start: str = "2026-10-01 00:00:00") -> pd.DataFrame:
    ts = pd.date_range(start, periods=n, freq="4h", tz="UTC")
    base = np.linspace(50000.0, 62000.0, n) if bull else np.linspace(62000.0, 48000.0, n)
    return pd.DataFrame({
        "ts": ts, "open": base, "high": base * 1.005, "low": base * 0.995, "close": base,
        "volume": np.full(n, 1000.0),
    })


def _make_1h_series(n: int = 320, start: str = "2026-10-01 00:00:00", base_px: float = 100.0, drift: float = 0.0) -> pd.DataFrame:
    ts = pd.date_range(start, periods=n, freq="1h", tz="UTC")
    closes = base_px + np.arange(n, dtype=float) * drift
    o = closes - 0.1
    h = closes + 0.5
    l = closes - 0.5
    v = np.full(n, 100.0)
    return pd.DataFrame({"ts": ts, "open": o, "high": h, "low": l, "close": closes, "volume": v})


# ── 1) V4_SWP_1H_SHORT ───────────────────────────────────────────────────────

def test_v4_swp_1h_short_triggers_only_in_bear_and_sets_2r_tp():
    df = _make_1h_series(n=100, base_px=100.0, drift=0.0)
    # Son 1H mumda 20-bar tepeyi (100.5) süpür, kırmızı olarak 100.0'a dön ve ATR genişlesin
    df.loc[df.index[-1], "open"] = 101.2
    df.loc[df.index[-1], "high"] = 102.5
    df.loc[df.index[-1], "low"] = 99.6
    df.loc[df.index[-1], "close"] = 100.0

    cfg = ScannerConfig(timeframe="1h", equity=Decimal("100"), risk_pct=Decimal("1.0"), max_lev=Decimal("5"), engine_mode="v4_asym")

    # BTC BEAR -> tetiklenmeli
    sigs_bear, _ = evaluate_v4_symbol("ETH/USDT:USDT", df, _make_btc_4h(bull=False), META, cfg)
    assert len(sigs_bear) == 1
    s = sigs_bear[0]
    assert s.kind == "V4_SWP_1H_SHORT"
    assert s.side == "SHORT"
    assert s.exit_mode == "FIXED_TP"
    assert s.max_hold_hours == 48
    assert s.take_profit is not None
    # Sabit 2.0R hedef doğruluğu
    rd = s.initial_sl - s.entry
    assert abs((s.entry - s.take_profit) - 2.0 * rd) <= 0.05

    # BTC BULL -> tetiklenmemeli!
    sigs_bull, _ = evaluate_v4_symbol("ETH/USDT:USDT", df, _make_btc_4h(bull=True), META, cfg)
    assert sigs_bull == []


# ── 2) V4_DON20_4H_LONG (Yalnızca taze 4H kapanışında!) ──────────────────────

def test_v4_don20_4h_long_fires_only_on_4h_boundary():
    # 300 1H mum: 2026-10-01 00:00 -> son bar 11:00 (kapanış 12:00 = TAM 4H sınırı!)
    df = _make_1h_series(n=300, base_px=100.0, drift=0.08)
    # Son 4H bloğunda (son 4 mum) güçlü kırılım + hacim patlaması + ATR genişlemesi
    df.loc[df.index[-4:], "volume"] = 300.0
    df.loc[df.index[-1], "high"] = float(df["high"].iloc[-1]) + 4.5
    df.loc[df.index[-1], "close"] = float(df["close"].iloc[-1]) + 4.0

    cfg = ScannerConfig(timeframe="1h", equity=Decimal("100"), risk_pct=Decimal("1.0"), max_lev=Decimal("5"), engine_mode="v4_asym")
    sigs, _ = evaluate_v4_symbol("SOL/USDT:USDT", df, _make_btc_4h(bull=True), META, cfg)
    assert len(sigs) == 1
    s = sigs[0]
    assert s.kind == "V4_DON20_4H_LONG"
    assert s.side == "LONG"
    assert s.exit_mode == "TRAIL_4H"
    assert s.take_profit is None
    assert s.trail_mult_override == 3.0
    assert s.max_hold_hours == 72

    # 1 saat daha ekle (12:00 -> kapanış 13:00 = 4H sınırı DEĞİL!) -> yeniden tetiklenmemeli!
    extra = df.iloc[[-1]].copy()
    extra["ts"] = df["ts"].iloc[-1] + pd.Timedelta("1h")
    df_mid = pd.concat([df, extra], ignore_index=True)
    sigs_mid, _ = evaluate_v4_symbol("SOL/USDT:USDT", df_mid, _make_btc_4h(bull=True), META, cfg)
    assert all(x.kind != "V4_DON20_4H_LONG" for x in sigs_mid)


# ── 3) V4_S4_FLUSH_4H_LONG & Sistemik Panik Breadth ──────────────────────────

def test_s4_flush_breadth_and_signal():
    frames = {}
    for k in range(24):
        df = _make_1h_series(n=100, base_px=100.0, drift=0.0)
        if k < 8:  # 8/24 = %33.3 >= %25 sistemik panik!
            df.loc[df.index[-24:], "close"] = 80.0
            df.loc[df.index[-24:], "open"] = 81.0
            df.loc[df.index[-24:], "high"] = 82.0
            df.loc[df.index[-24:], "low"] = 78.0
            # Son 4H bloğunda yeşil dönüş mumu (24s öncesi 100 -> şimdi 82 = -%18 <= -%15)
            df.loc[df.index[-4], "open"] = 79.0
            df.loc[df.index[-1], "close"] = 82.0
        frames[f"C{k}/USDT:USDT"] = df

    br, valid = compute_market_flush_breadth(frames, min_symbols=20)
    assert valid == 24
    assert br >= 0.30

    # Yetersiz evren (<20 coin) -> fail-closed 0.0
    br_small, _ = compute_market_flush_breadth(dict(list(frames.items())[:10]), min_symbols=20)
    assert br_small == 0.0

    # 100 bar -> son bar 03:00 -> kapanış 04:00 (tam 4H sınırı!)
    cfg = ScannerConfig(timeframe="1h", equity=Decimal("100"), risk_pct=Decimal("1.0"), max_lev=Decimal("5"), engine_mode="v4_asym")
    sigs, _ = evaluate_v4_symbol("C0/USDT:USDT", frames["C0/USDT:USDT"], _make_btc_4h(bull=False), META, cfg, market_flush_breadth=br)
    assert len(sigs) == 1
    assert sigs[0].kind == "V4_S4_FLUSH_4H_LONG"
    assert sigs[0].side == "LONG"
    assert sigs[0].exit_mode == "FIXED_TP"
    assert sigs[0].take_profit is not None and sigs[0].take_profit > sigs[0].entry


# ── 4) PaperLedger: FIXED_TP, Daily Kill-Switch, 1/Coin/Day, Legacy Migration ─

def test_paper_fixed_tp_daily_kill_switch_and_one_per_coin_day(tmp_path: Path):
    db = tmp_path / "paper.db"
    jl = tmp_path / "paper.jsonl"
    led = PaperLedger(
        db, jl, start_equity=100.0, max_concurrent=10,
        daily_loss_cap_pct=5.0, one_per_coin_day=True,
    )
    cfg = ScannerConfig(timeframe="1h", equity=Decimal("100"), risk_pct=Decimal("6.0"), max_lev=Decimal("5"), engine_mode="v4_asym")

    # 1) FIXED_TP LONG aç ve TP'ye ulaşsın
    sig_tp = SignalCard(
        symbol="AAA/USDT:USDT", side="LONG", kind="V4_S4_FLUSH_4H_LONG",
        bar_close_ts="2026-12-01T04:00:00+00:00",
        entry=100.0, initial_sl=95.0, stop_pct=5.0, breakout_level=95.0,
        atr=2.0, vol_ratio=2.0, funding_rate=0.0, regime_label="PANIC",
        risk_usd=6.0, qty=1.2, notional=120.0, margin_at_max_lev=24.0,
        min_order_ok=True, dist_to_breakout_pct=0.0, why_tr="test",
        take_profit=110.0, exit_mode="FIXED_TP", max_hold_hours=48,
    )
    df_a = pd.DataFrame({
        "ts": pd.date_range("2026-12-01 03:00:00", periods=2, freq="1h", tz="UTC"),
        "open": [100.0, 101.0], "high": [100.5, 111.0], "low": [99.5, 100.5], "close": [100.0, 110.5], "volume": [100.0, 100.0],
    })
    rep1 = led.process_cycle(cfg, [sig_tp], {"AAA/USDT:USDT": df_a.iloc[:1]}, {"AAA/USDT:USDT": META}, {})
    assert len(rep1.opened) == 1
    assert rep1.opened[0].take_profit == 110.0
    assert "Hedef (TP)" in format_paper_entry_card(rep1.opened[0], sig_tp, "BEAR", timeframe="1h")

    rep2 = led.process_cycle(cfg, [], {"AAA/USDT:USDT": df_a}, {"AAA/USDT:USDT": META}, {})
    assert len(rep2.closed) == 1
    assert rep2.closed[0].reason == "TAKE_PROFIT"
    assert rep2.closed[0].net_pnl > 0

    # 2) Aynı coin aynı gün tekrar açılamaz (one_per_coin_day=True)
    sig_dup = SignalCard(**{**sig_tp.to_dict(), "bar_close_ts": "2026-12-01T08:00:00+00:00"})
    rep_dup = led.process_cycle(cfg, [sig_dup], {"AAA/USDT:USDT": df_a}, {"AAA/USDT:USDT": META}, {})
    assert len(rep_dup.opened) == 0

    # 3) BBB'de %6 zarar stop -> günlük zarar kilidi (%5) tetiklensin, CCC aynı gün engellensin!
    sig_b = SignalCard(**{**sig_tp.to_dict(), "symbol": "BBB/USDT:USDT", "bar_close_ts": "2026-12-01T05:00:00+00:00"})
    df_b = pd.DataFrame({
        "ts": pd.date_range("2026-12-01 04:00:00", periods=2, freq="1h", tz="UTC"),
        "open": [100.0, 99.0], "high": [100.5, 99.5], "low": [99.5, 94.0], "close": [100.0, 94.5], "volume": [100.0, 100.0],
    })
    # Önce günü temiz başlatıp BBB'den %6+ stop yedir (gün başlangıcı zaten ~100 idi, AAA +12 yapmıştı; 20% riskle stop ettir)
    cfg_big = ScannerConfig(timeframe="1h", equity=Decimal("100"), risk_pct=Decimal("20.0"), max_lev=Decimal("10"), engine_mode="v4_asym")
    led.process_cycle(cfg_big, [sig_b], {"BBB/USDT:USDT": df_b.iloc[:1]}, {"BBB/USDT:USDT": META}, {})
    led.process_cycle(cfg_big, [], {"BBB/USDT:USDT": df_b}, {"BBB/USDT:USDT": META}, {})
    assert led.scorecard()["daily_stopped"] is True

    # Aynı gün CCC engellenmeli!
    sig_c = SignalCard(**{**sig_tp.to_dict(), "symbol": "CCC/USDT:USDT", "bar_close_ts": "2026-12-01T10:00:00+00:00"})
    rep_c = led.process_cycle(cfg, [sig_c], {"CCC/USDT:USDT": df_a.iloc[:1]}, {"CCC/USDT:USDT": META}, {})
    assert len(rep_c.opened) == 0

    # Ertesi UTC günü (2026-12-02) kilit otomatik açılmalı!
    sig_next = SignalCard(**{**sig_tp.to_dict(), "symbol": "CCC/USDT:USDT", "bar_close_ts": "2026-12-02T01:00:00+00:00"})
    rep_next = led.process_cycle(cfg, [sig_next], {"CCC/USDT:USDT": df_a.iloc[:1]}, {"CCC/USDT:USDT": META}, {})
    assert len(rep_next.opened) == 1


def test_legacy_sqlite_schema_migrates_cleanly(tmp_path: Path):
    """Eski v3.0 paper_bot.db dosyası veri kaybı olmadan yeni sütunlara göç eder."""
    db = tmp_path / "legacy.db"
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE account (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                start_equity REAL NOT NULL, cash_equity REAL NOT NULL,
                peak_mtm REAL NOT NULL, max_dd_pct REAL NOT NULL, created_at TEXT NOT NULL
            );
            INSERT INTO account VALUES (1, 10.0, 10.5, 10.5, 1.0, '2026-12-23T00:00:00+00:00');
            CREATE TABLE open_positions (
                pos_id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT UNIQUE NOT NULL, side TEXT NOT NULL, kind TEXT NOT NULL,
                entry_ts TEXT NOT NULL, entry_price REAL NOT NULL, initial_sl REAL NOT NULL,
                current_sl REAL NOT NULL, peak REAL NOT NULL, qty REAL NOT NULL,
                notional REAL NOT NULL, risk_usd REAL NOT NULL, entry_fee REAL NOT NULL,
                funding_paid REAL NOT NULL, last_bar_ts TEXT NOT NULL,
                breakout_level REAL NOT NULL, vol_ratio REAL NOT NULL, why_tr TEXT NOT NULL
            );
            CREATE TABLE closed_trades (
                trade_id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL, side TEXT NOT NULL, kind TEXT NOT NULL,
                entry_ts TEXT NOT NULL, exit_ts TEXT NOT NULL, entry_price REAL NOT NULL,
                exit_price REAL NOT NULL, initial_sl REAL NOT NULL, final_sl REAL NOT NULL,
                qty REAL NOT NULL, notional REAL NOT NULL, risk_usd REAL NOT NULL,
                gross_pnl REAL NOT NULL, fees REAL NOT NULL, funding REAL NOT NULL,
                net_pnl REAL NOT NULL, net_r REAL NOT NULL, reason TEXT NOT NULL, why_tr TEXT NOT NULL
            );
            CREATE TABLE equity_history (ts TEXT PRIMARY KEY, cash_equity REAL NOT NULL, mtm_equity REAL NOT NULL, open_count INTEGER NOT NULL);
        """)
    led = PaperLedger(db, tmp_path / "legacy.jsonl", start_equity=10.0, daily_loss_cap_pct=6.0, one_per_coin_day=True)
    acc = led.get_account()
    assert acc["cash_equity"] == 10.5
    assert "daily_stopped_day" in acc


# ── 5) BingxVstDemoAdapter On-Exchange TP + SL Ayrımı ────────────────────────

def test_vst_adapter_places_and_syncs_tp_without_cancelling_sl(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BINGX_SANDBOX_ONLY", "true")
    ex = MagicMock()
    ex.urls = {"api": {"swap": "https://open-api-vst.bingx.com"}}
    ex.markets = {"ETH/USDT:USDT": {"symbol": "ETH/USDT:USDT"}}
    ex.fetch_position_mode.return_value = {"hedged": True}
    ex.fetch_leverage.return_value = {"info": {"maxShortLeverage": "50"}}
    ex.create_order.side_effect = [
        {"id": "e1", "average": 100.0},
        {"id": "sl1"},
        {"id": "tp1"},
    ]

    adapter = BingxVstDemoAdapter(ex=ex)
    card = SignalCard(
        symbol="ETH/USDT:USDT", side="SHORT", kind="V4_SWP_1H_SHORT",
        bar_close_ts="2026-12-27T00:00:00+00:00",
        entry=100.0, initial_sl=103.0, stop_pct=3.0, breakout_level=102.0,
        atr=1.5, vol_ratio=1.5, funding_rate=0.0, regime_label="BEAR",
        risk_usd=1.0, qty=0.33, notional=33.0, margin_at_max_lev=6.6,
        min_order_ok=True, dist_to_breakout_pct=0.0, why_tr="test",
        take_profit=94.0, exit_mode="FIXED_TP", max_hold_hours=48,
    )
    cfg = ScannerConfig(equity=Decimal("100"), risk_pct=Decimal("1.0"), max_lev=Decimal("5"))
    res = adapter.open_position_with_sl(card, META, cfg, leverage=5, full_leverage=True)
    assert res is not None
    assert res.sl_order_id == "sl1"
    assert res.tp_order_id == "tp1"
    assert res.tp_price == 94.0
    order_types = [call.args[1] for call in ex.create_order.call_args_list]
    assert order_types == ["market", "STOP_MARKET", "TAKE_PROFIT_MARKET"]

    # sync_stop_loss açık TAKE_PROFIT_MARKET emrine dokunmamalı!
    ex.fetch_open_orders.return_value = [
        {"id": "sl1", "type": "market", "side": "buy", "stopPrice": 103.0, "info": {"type": "STOP_MARKET", "positionSide": "SHORT"}},
        {"id": "tp1", "type": "market", "side": "buy", "stopPrice": 94.0, "info": {"type": "TAKE_PROFIT_MARKET", "positionSide": "SHORT"}},
    ]
    changed_sl, _ = adapter.sync_stop_loss("ETH/USDT:USDT", "SHORT", 0.33, 103.0, META.tick)
    changed_tp, _ = adapter.sync_take_profit("ETH/USDT:USDT", "SHORT", 0.33, 94.0, META.tick)
    assert changed_sl is False
    assert changed_tp is False
    assert ex.cancel_order.call_count == 0

    # close_position_market hem SL hem TP emrini temizlemeli!
    ex.create_order.side_effect = None
    ex.create_order.return_value = {"id": "cls1"}
    adapter.close_position_market("ETH/USDT:USDT", "SHORT", 0.33)
    cancelled_ids = {call.args[0] for call in ex.cancel_order.call_args_list}
    assert cancelled_ids == {"sl1", "tp1"}


# ── 6) V4_PB_4H_SHORT & PaperLedger TRAIL_4H ─────────────────────────────────

def test_v4_pb_4h_short_and_trail_4h_exit(tmp_path: Path):
    # Güçlü düşüş trendi (ADX >= 22 + DUAL 4H BEAR) + son 4H mumda EMA20'ye fitil atıp kırmızı kapanış
    df = _make_1h_series(n=300, base_px=200.0, drift=-0.15)
    # Son 4H bloğunda EMA20 civarına fitil at (EMA20 ~156.5), altında kırmızı kapat
    d4_pre = resample_complete_4h(df)
    c4 = d4_pre["close"].to_numpy(dtype=float)
    from src.scanner.s1_donchian import ema as _ema
    e20_last = float(_ema(c4, 20)[-1])
    df.loc[df.index[-4], "open"] = e20_last - 0.2
    df.loc[df.index[-3], "high"] = e20_last + 0.8
    df.loc[df.index[-2], "high"] = e20_last + 1.2
    df.loc[df.index[-1], "high"] = e20_last + 0.5
    df.loc[df.index[-1], "close"] = e20_last - 1.8
    df.loc[df.index[-1], "low"] = e20_last - 2.2

    cfg = ScannerConfig(timeframe="1h", equity=Decimal("100"), risk_pct=Decimal("1.0"), max_lev=Decimal("5"), engine_mode="v4_asym")
    sigs, _ = evaluate_v4_symbol("ADA/USDT:USDT", df, _make_btc_4h(bull=False), META, cfg)
    assert len(sigs) == 1
    s = sigs[0]
    assert s.kind == "V4_PB_4H_SHORT"
    assert s.side == "SHORT"
    assert s.exit_mode == "TRAIL_4H"
    assert s.take_profit is None

    # PaperLedger TRAIL_4H: fiyat düşünce 4H kapanışında SL aşağı (kâr yönüne) çekilmeli
    led = PaperLedger(tmp_path / "t4.db", tmp_path / "t4.jsonl", start_equity=100.0)
    rep1 = led.process_cycle(cfg, [s], {"ADA/USDT:USDT": df}, {"ADA/USDT:USDT": META}, {})
    assert len(rep1.opened) == 1
    init_sl = rep1.opened[0].current_sl

    # 8 yeni 1H mumu (2 tam 4H bloğu) daha düşük fiyatlarla ekle
    last_ts = df["ts"].iloc[-1]
    last_c = float(df["close"].iloc[-1])
    add_rows = []
    for k in range(1, 9):
        px = last_c - k * 2.5
        add_rows.append({"ts": last_ts + pd.Timedelta(hours=k), "open": px + 0.3, "high": px + 0.6, "low": px - 0.6, "close": px, "volume": 150.0})
    df2 = pd.concat([df, pd.DataFrame(add_rows)], ignore_index=True)
    rep2 = led.process_cycle(cfg, [], {"ADA/USDT:USDT": df2}, {"ADA/USDT:USDT": META}, {})
    assert len(rep2.open_positions) == 1
    assert rep2.open_positions[0].current_sl < init_sl

