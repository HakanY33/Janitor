"""Janitor v5.0 Hybrid 30m Engine, 3-Tier TP Ladder, 24h Stop Shield ve $10 Min-Order Floor birim testleri."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest

from src.scanner.arena_board import write_arena_dashboard
from src.scanner.paper_bot import PaperLedger, plan_ladder_tiers
from src.scanner.s1_donchian import MarketMeta, ScannerConfig, SignalCard, size_position
from src.scanner.v5_hybrid import (
    apply_24h_stop_shield,
    canonical_underlying,
    compute_leg_validator_stats,
    compute_market_72h_median,
    evaluate_v5_symbol,
)
from src.scanner.vst_adapter import BingxVstDemoAdapter

META = MarketMeta(
    tick=Decimal("0.01"),
    step=Decimal("0.01"),
    min_qty=Decimal("0.01"),
    min_cost=Decimal("2.0"),
)


def _make_btc_4h(bull: bool, n: int = 80, start: str = "2026-10-01 00:00:00") -> pd.DataFrame:
    ts = pd.date_range(start, periods=n, freq="4h", tz="UTC")
    base = np.linspace(50000.0, 62000.0, n) if bull else np.linspace(62000.0, 48000.0, n)
    return pd.DataFrame({
        "ts": ts, "open": base, "high": base * 1.005, "low": base * 0.995, "close": base,
        "volume": np.full(n, 1000.0),
    })


def _make_30m_series(n: int = 560, start: str = "2026-10-01 00:00:00", base_px: float = 100.0, drift: float = 0.0) -> pd.DataFrame:
    ts = pd.date_range(start, periods=n, freq="30min", tz="UTC")
    closes = base_px + np.arange(n, dtype=float) * drift
    return pd.DataFrame({
        "ts": ts,
        "open": closes - 0.08,
        "high": closes + 0.40,
        "low": closes - 0.40,
        "close": closes,
        "volume": np.full(n, 100.0),
    })


# ── 1) $10 Küçük Kasa Korumalı min_cost ($2) Tamamlama ───────────────────────

def test_small_account_min_cost_floor_cures_paper_skip_min_safely():
    # $10 kasa, %1 risk ($0.10), %7 stop -> ham notional = $1.42 < $2.00
    cfg_old = ScannerConfig(equity=Decimal("10"), risk_pct=Decimal("1.0"), max_lev=Decimal("5"))
    _, not_old, _, _, ok_old = size_position(100.0, 93.0, META, cfg_old)
    assert ok_old is False
    assert not_old < Decimal("2.0")

    # v5.0 max_floor_risk_pct=2.5 ($0.25 tavan): $2.04 kontrat riski ~$0.14 <= $0.25 -> ONAYLANIR!
    cfg_v5 = ScannerConfig(
        equity=Decimal("10"), risk_pct=Decimal("1.0"), max_lev=Decimal("5"),
        max_floor_risk_pct=Decimal("2.5"),
    )
    qty_v5, not_v5, risk_v5, _, ok_v5 = size_position(100.0, 93.0, META, cfg_v5)
    assert ok_v5 is True
    assert not_v5 >= Decimal("2.0")
    assert risk_v5 <= Decimal("0.25")
    assert qty_v5 > Decimal("0")

    # Aşırı geniş stop (%20 stop -> $2.04 kontratta $0.41 risk > $0.25 tavan) -> GÜVENLE REDDEDİLİR!
    _, _, _, _, ok_wide = size_position(100.0, 80.0, META, cfg_v5)
    assert ok_wide is False


# ── 2) V5_SWP_30M_SHORT + 24s Tepe Kalkanı + Sıfır Gecikmeli Rejim Geçişi ────

def test_v5_swp_30m_short_24h_shield_and_zero_lag_regime_flip():
    sl_pushed, pushed = apply_24h_stop_shield("SHORT", raw_sl=102.3, atr_val=1.0, hi_24h=102.9, lo_24h=96.0)
    assert pushed is True
    assert abs(sl_pushed - 103.15) < 1e-6

    df = _make_30m_series(n=200, base_px=100.0, drift=0.0)
    # 30 bar önce 24s tepe = 102.4 olsun; son barda 20-bar tepe (100.4) süpürülüp 101.9 fitil + 99.9 kırmızı kapanış
    df.loc[df.index[-30], "high"] = 102.4
    df.loc[df.index[-1], "open"] = 100.9
    df.loc[df.index[-1], "high"] = 101.9
    df.loc[df.index[-1], "low"] = 99.5
    df.loc[df.index[-1], "close"] = 99.9

    cfg = ScannerConfig(
        timeframe="30m", equity=Decimal("10"), risk_pct=Decimal("1.0"), max_lev=Decimal("5"),
        engine_mode="v5_hybrid", max_floor_risk_pct=Decimal("2.5"),
    )
    sigs_bear, _ = evaluate_v5_symbol("ETH/USDT:USDT", df, _make_btc_4h(bull=False), META, cfg)
    assert len(sigs_bear) == 1
    s = sigs_bear[0]
    assert s.kind == "V5_SWP_30M_SHORT"
    assert s.side == "SHORT"
    assert s.exit_mode == "LADDER_3TP"
    assert s.min_order_ok is True
    # 24s tepe (102.4) kalkanı devreye girmiş olmalı (SL > 102.4)
    assert s.initial_sl > 102.4
    assert s.take_profit is not None and s.tp2 is not None and s.tp3 is not None
    assert s.entry > s.take_profit > s.tp2 > s.tp3

    # BTC 4H BULL olduğu an (90 gün beklemeden!) SHORT sinyali 0 gecikmeyle kesilmeli
    sigs_bull, _ = evaluate_v5_symbol("ETH/USDT:USDT", df, _make_btc_4h(bull=True), META, cfg)
    assert sigs_bull == []

    # v5.1 Dip Shortlama Koruması: piyasa 72s <= -%3 aşırı satımdayken SHORT engellenmeli!
    sigs_oversold_mkt, _ = evaluate_v5_symbol(
        "ETH/USDT:USDT", df, _make_btc_4h(bull=False), META, cfg, market_72h_median=-0.045,
    )
    assert sigs_oversold_mkt == []


# ── 3) V5_DON40_30M_LONG (DUAL 4H BULL + 4H ADX>=24 + Temiz 2.5×ATR + LADDER_3TP) ──

def test_v5_don40_30m_long_triggers_in_dual_bull():
    df = _make_30m_series(n=560, base_px=100.0, drift=0.05)
    # 20 bar önce derin bir 24s dip (123.5) koyalım ki v5.1'in 24s dip şişirmesini yapmadığını kanıtlayalım
    df.loc[df.index[-20], "low"] = float(df["close"].iloc[-1]) - 3.8
    df.loc[df.index[-1], "volume"] = 260.0
    df.loc[df.index[-1], "high"] = float(df["high"].iloc[-1]) + 0.9
    df.loc[df.index[-1], "close"] = float(df["close"].iloc[-1]) + 0.7

    cfg = ScannerConfig(
        timeframe="30m", equity=Decimal("10"), risk_pct=Decimal("1.0"), max_lev=Decimal("5"),
        engine_mode="v5_hybrid", max_floor_risk_pct=Decimal("1.35"),
    )
    sigs, _ = evaluate_v5_symbol("SOL/USDT:USDT", df, _make_btc_4h(bull=True), META, cfg)
    assert len(sigs) == 1
    s = sigs[0]
    assert s.kind == "V5_DON40_30M_LONG"
    assert s.side == "LONG"
    assert s.exit_mode == "LADDER_3TP"
    assert s.stop_pct <= 4.8
    assert s.take_profit is not None and s.tp2 is not None and s.tp3 is not None
    assert s.take_profit < s.tp2 < s.tp3
    assert s.min_order_ok is True


# ── 3B) V5_TEPKI_30M_LONG (Sistemik 72s Piyasa <= -%5 + Coin <= -%15 Dip Sweep) ─

def test_v5_tepki_30m_long_requires_systemic_72h_drop_and_blocks_green_market_rugs():
    # Son 72 saatte (144 bar) -%20 düşen coin + son barda 20-bar dip likidite süpürmesi & yeşil kapanış
    df = _make_30m_series(n=220, base_px=100.0, drift=-0.13)
    lo20_prev = float(df["low"].iloc[-21:-1].min())
    df.loc[df.index[-1], "open"] = lo20_prev + 0.05
    df.loc[df.index[-1], "low"] = lo20_prev - 0.35
    df.loc[df.index[-1], "close"] = lo20_prev + 0.35
    df.loc[df.index[-1], "high"] = lo20_prev + 0.55

    cfg = ScannerConfig(
        timeframe="30m", equity=Decimal("10"), risk_pct=Decimal("1.0"), max_lev=Decimal("5"),
        engine_mode="v5_hybrid", max_floor_risk_pct=Decimal("1.35"),
    )

    # Piyasa artıdayken (+%1.4) tek başına -%20 düşen coine (unlock/rug) ASLA tepki long açmamalı!
    sigs_green, _ = evaluate_v5_symbol(
        "FRAX/USDT:USDT", df, _make_btc_4h(bull=False), META, cfg, market_72h_median=0.014,
    )
    assert sigs_green == []

    # Piyasa genel satış dalgasındayken (72s medyan = -%7.5 <= -%5.0) V5_TEPKI_30M_LONG tetiklenmeli!
    sigs_sys, _ = evaluate_v5_symbol(
        "AVNT/USDT:USDT", df, _make_btc_4h(bull=False), META, cfg, market_72h_median=-0.075,
    )
    assert len(sigs_sys) == 1
    assert sigs_sys[0].kind == "V5_TEPKI_30M_LONG"
    assert sigs_sys[0].side == "LONG"
    assert sigs_sys[0].exit_mode == "LADDER_3TP"
    assert sigs_sys[0].stop_pct <= 5.0

    # compute_market_72h_median nedensel medyan kontrolü
    frames = {f"C{i}/USDT:USDT": _make_30m_series(n=160, base_px=100.0, drift=-0.05) for i in range(16)}
    med, cnt = compute_market_72h_median(frames, tf="30min", min_symbols=15)
    assert cnt == 16
    assert med < -0.06


# ── 4) PaperLedger 3-Kademeli TP (50% @ 1.5R + BE / 25% @ 3R / 25% @ 4.5R) ───

def test_paper_ladder_3tp_partial_be_and_full_tp3(tmp_path: Path):
    led = PaperLedger(tmp_path / "lad.db", tmp_path / "lad.jsonl", start_equity=100.0)
    cfg = ScannerConfig(timeframe="30m", equity=Decimal("100"), risk_pct=Decimal("1.0"), max_lev=Decimal("5"), engine_mode="v5_hybrid")

    # $100 kasada %1 risk ($1), %4 stop -> $25 kontrat (>= $8 -> 3 kademeli 50/25/25 bölünür!)
    sig = SignalCard(
        symbol="WOO/USDT:USDT", side="SHORT", kind="V5_SWP_30M_SHORT",
        bar_close_ts="2026-12-28T12:00:00+00:00",
        entry=100.0, initial_sl=104.0, stop_pct=4.0, breakout_level=103.0,
        atr=1.5, vol_ratio=2.0, funding_rate=0.0, regime_label="BEAR",
        risk_usd=1.0, qty=0.25, notional=25.0, margin_at_max_lev=5.0,
        min_order_ok=True, dist_to_breakout_pct=0.0, why_tr="test",
        take_profit=94.0, tp2=88.0, tp3=82.0, exit_mode="LADDER_3TP", max_hold_hours=48,
    )
    tiers = plan_ladder_tiers(0.25, 100.0, 94.0, 88.0, 82.0, META)
    assert len(tiers) == 3

    t0 = pd.date_range("2026-12-28 11:30:00", periods=4, freq="30min", tz="UTC")
    # Bar 0: açılış | Bar 1: TP1 (94.0) görülür -> %50 kapanır, SL < 100.0 (komisyonlu BE!) | Bar 2: BE stop (100.0) görülür
    df_be = pd.DataFrame({
        "ts": t0[:3],
        "open": [100.0, 99.5, 95.0],
        "high": [100.5, 99.8, 100.2],
        "low": [99.5, 93.5, 94.8],
        "close": [100.0, 94.5, 100.0],
        "volume": [100.0, 100.0, 100.0],
    })
    rep_open = led.process_cycle(cfg, [sig], {"WOO/USDT:USDT": df_be.iloc[:1]}, {"WOO/USDT:USDT": META}, {})
    assert len(rep_open.opened) == 1

    # Bar 1 sonrası: pozisyon hâlâ açık, %50 kapandı, SL komisyonlu BE'ye (< 100.0) indi ve kalan risk = 0!
    rep_tp1 = led.process_cycle(cfg, [], {"WOO/USDT:USDT": df_be.iloc[:2]}, {"WOO/USDT:USDT": META}, {})
    assert len(rep_tp1.open_positions) == 1
    p_mid = rep_tp1.open_positions[0]
    assert p_mid.tp1_hit == 1
    assert p_mid.current_sl < p_mid.entry_price
    assert led.remaining_risk_usd(p_mid) == 0.0

    # Bar 2 sonrası: fiyat girişe dönünce TP1_BE olarak KÂRLA kapanmalı!
    rep_be = led.process_cycle(cfg, [], {"WOO/USDT:USDT": df_be}, {"WOO/USDT:USDT": META}, {})
    assert len(rep_be.closed) == 1
    assert rep_be.closed[0].reason == "TP1_BE"
    assert rep_be.closed[0].net_pnl > 0
    assert rep_be.closed[0].net_r > 0.65

    # Şimdi TP3'e kadar giden tam 3-kademe işlemini doğrula
    sig2 = SignalCard(**{**sig.to_dict(), "symbol": "SUI/USDT:USDT", "bar_close_ts": "2026-12-28T14:00:00+00:00"})
    t1 = pd.date_range("2026-12-28 13:30:00", periods=4, freq="30min", tz="UTC")
    df_tp3 = pd.DataFrame({
        "ts": t1,
        "open": [100.0, 99.0, 93.0, 87.0],
        "high": [100.5, 99.5, 93.5, 87.5],
        "low": [99.5, 93.5, 87.5, 81.5],
        "close": [100.0, 94.0, 88.0, 82.0],
        "volume": [100.0, 100.0, 100.0, 100.0],
    })
    led.process_cycle(cfg, [sig2], {"SUI/USDT:USDT": df_tp3.iloc[:1]}, {"SUI/USDT:USDT": META}, {})
    rep_tp3 = led.process_cycle(cfg, [], {"SUI/USDT:USDT": df_tp3}, {"SUI/USDT:USDT": META}, {})
    assert len(rep_tp3.closed) == 1
    assert rep_tp3.closed[0].reason == "TP3_WIN"
    assert rep_tp3.closed[0].net_r > 2.40

    # Canlı Doğrulayıcı istatistikleri ve HTML pano kontrolü
    val_rows = compute_leg_validator_stats(led.get_closed_trades(), now_utc=datetime(2026, 12, 29, tzinfo=timezone.utc))
    assert len(val_rows) == 1
    assert val_rows[0]["kind"] == "V5_SWP_30M_SHORT"
    assert val_rows[0]["exp_14d"] > 1.0

    board_file = tmp_path / "arena.html"
    sc = led.scorecard()
    write_arena_dashboard(
        board_file, jan_score=sc, jan_hist=led.get_equity_history(),
        jan_open=[], jan_closed=led.get_closed_trades(),
        hawk_score=sc, hawk_hist=[], hawk_open=[], hawk_closed=[],
        vst_snapshot=None, btc_regime="BEAR", btc_close=48000.0,
        jan_universe=220, hawk_universe=50, leg_validator=val_rows,
    )
    html_txt = board_file.read_text(encoding="utf-8")
    assert "Janitor Canlı Doğrulayıcı" in html_txt
    assert "V5_SWP_30M_SHORT" in html_txt


def test_small_notional_ladder_falls_back_to_single_225r_in_ledger_and_dup_underlying_blocked(tmp_path: Path):
    # Varsayılan geriye dönük uyumluluk: single_fallback_tp verilmezse TP1 döner
    tiers_def = plan_ladder_tiers(0.025, 100.0, 94.0, 88.0, 82.0, META)
    assert tiers_def == [(0.025, 94.0, "TP1_FULL")]

    # v5.1 2.25R orta hedef verildiğinde (<$4 kontrat): (94 + 88)/2 = 91.0 (2.25R!)
    tiers_mid = plan_ladder_tiers(0.025, 100.0, 94.0, 88.0, 82.0, META, single_fallback_tp=91.0)
    assert tiers_mid == [(0.025, 91.0, "TP1_FULL")]

    # Dayanak varlık tekilleştirme kontrolü (XAUT == PAXG -> GOLD_XAU, 1000PEPE -> PEPE)
    assert canonical_underlying("XAUT/USDT:USDT") == "GOLD_XAU"
    assert canonical_underlying("PAXG/USDT:USDT") == "GOLD_XAU"
    assert canonical_underlying("1000PEPE/USDT:USDT") == "PEPE"

    # $10 küçük kasada (<$4 pozisyon) XAUT açıldığında PAXG çift altın olarak engellenmeli
    # ve XAUT yalnızca 1.5R (94.0) değil 2.25R (91.0) görüldüğünde kapanmalı (+2.1R+ net)!
    led = PaperLedger(tmp_path / "sm.db", tmp_path / "sm.jsonl", start_equity=10.0)
    cfg = ScannerConfig(
        timeframe="30m", equity=Decimal("10"), risk_pct=Decimal("1.0"), max_lev=Decimal("5"),
        engine_mode="v5_hybrid", max_floor_risk_pct=Decimal("1.35"),
    )
    sig_xaut = SignalCard(
        symbol="XAUT/USDT:USDT", side="SHORT", kind="V5_SWP_30M_SHORT",
        bar_close_ts="2026-12-31T12:00:00+00:00",
        entry=100.0, initial_sl=104.0, stop_pct=4.0, breakout_level=103.0,
        atr=1.5, vol_ratio=1.8, funding_rate=0.0, regime_label="BEAR",
        risk_usd=0.10, qty=0.03, notional=3.0, margin_at_max_lev=0.6,
        min_order_ok=True, dist_to_breakout_pct=0.0, why_tr="test",
        take_profit=94.0, tp2=88.0, tp3=82.0, exit_mode="LADDER_3TP", max_hold_hours=48,
    )
    sig_paxg = SignalCard(**{**sig_xaut.to_dict(), "symbol": "PAXG/USDT:USDT"})
    t0 = pd.date_range("2026-12-31 11:30:00", periods=3, freq="30min", tz="UTC")
    df_gold = pd.DataFrame({
        "ts": t0,
        "open": [100.0, 99.0, 93.5],
        "high": [100.5, 99.5, 94.0],
        "low": [99.5, 93.5, 90.5],   # Bar 1: 93.5 (1.5R=94 geçti ama 2.25R=91 henüz yok!) | Bar 2: 90.5 (2.25R=91 doldu!)
        "close": [100.0, 93.8, 91.0],
        "volume": [100.0, 100.0, 100.0],
    })
    frames_0 = {"XAUT/USDT:USDT": df_gold.iloc[:1], "PAXG/USDT:USDT": df_gold.iloc[:1]}
    metas = {"XAUT/USDT:USDT": META, "PAXG/USDT:USDT": META}
    rep0 = led.process_cycle(cfg, [sig_xaut, sig_paxg], frames_0, metas, {})
    assert [p.symbol for p in rep0.opened] == ["XAUT/USDT:USDT"]
    assert "PAPER_SKIP_DUP_ASSET" in (tmp_path / "sm.jsonl").read_text(encoding="utf-8")

    # Bar 1 (low=93.5): eski 1.5R (94.0) geçildiği halde pozisyon açık kalmalı (çünkü hedef 2.25R = 91.0)!
    rep1 = led.process_cycle(cfg, [], {"XAUT/USDT:USDT": df_gold.iloc[:2]}, metas, {})
    assert len(rep1.closed) == 0
    assert len(rep1.open_positions) == 1

    # Bar 2 (low=90.5 <= 91.0): 2.25R hedefte kapanmalı ve net_r > 2.05R olmalı!
    rep2 = led.process_cycle(cfg, [], {"XAUT/USDT:USDT": df_gold}, metas, {})
    assert len(rep2.closed) == 1
    assert rep2.closed[0].reason == "TAKE_PROFIT"
    assert rep2.closed[0].net_r > 2.05


# ── 5) BingxVstDemoAdapter Çoklu Kademeli TP + Kalan Miktar SL Senkronu ──────

def test_vst_adapter_places_3_ladder_tps_and_updates_sl_qty_after_partial(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BINGX_SANDBOX_ONLY", "true")
    ex = MagicMock()
    ex.urls = {"api": {"swap": "https://open-api-vst.bingx.com"}}
    ex.markets = {"WOO/USDT:USDT": {"symbol": "WOO/USDT:USDT"}}
    ex.fetch_position_mode.return_value = {"hedged": True}
    ex.fetch_leverage.return_value = {"info": {"maxShortLeverage": "50"}}
    ex.create_order.side_effect = [
        {"id": "e1", "average": 100.0},
        {"id": "sl1"},
        {"id": "tp1"},
        {"id": "tp2"},
        {"id": "tp3"},
    ]
    adapter = BingxVstDemoAdapter(ex=ex)
    card = SignalCard(
        symbol="WOO/USDT:USDT", side="SHORT", kind="V5_SWP_30M_SHORT",
        bar_close_ts="2026-12-28T12:00:00+00:00",
        entry=100.0, initial_sl=104.0, stop_pct=4.0, breakout_level=103.0,
        atr=1.5, vol_ratio=2.0, funding_rate=0.0, regime_label="BEAR",
        risk_usd=1.0, qty=0.25, notional=25.0, margin_at_max_lev=5.0,
        min_order_ok=True, dist_to_breakout_pct=0.0, why_tr="test",
        take_profit=94.0, tp2=88.0, tp3=82.0, exit_mode="LADDER_3TP", max_hold_hours=48,
    )
    cfg = ScannerConfig(equity=Decimal("100"), risk_pct=Decimal("1.0"), max_lev=Decimal("5"))
    res = adapter.open_position_with_sl(card, META, cfg, leverage=5, full_leverage=True)
    assert res is not None
    order_types = [call.args[1] for call in ex.create_order.call_args_list]
    assert order_types == ["market", "STOP_MARKET", "TAKE_PROFIT_MARKET", "TAKE_PROFIT_MARKET", "TAKE_PROFIT_MARKET"]

    # TP1 dolduktan sonra pozisyon 0.13'e düştüğünde ve SL BE'ye (99.88) çekildiğinde sync_stop_loss SL'i yenilemeli,
    # ensure_ladder_tp_present ise kalan TP2/TP3 emirlerini silmemeli!
    ex.fetch_open_orders.return_value = [
        {"id": "sl1", "type": "market", "side": "buy", "amount": 0.25, "stopPrice": 104.0, "info": {"type": "STOP_MARKET", "positionSide": "SHORT"}},
        {"id": "tp2", "type": "market", "side": "buy", "amount": 0.06, "stopPrice": 88.0, "info": {"type": "TAKE_PROFIT_MARKET", "positionSide": "SHORT"}},
        {"id": "tp3", "type": "market", "side": "buy", "amount": 0.07, "stopPrice": 82.0, "info": {"type": "TAKE_PROFIT_MARKET", "positionSide": "SHORT"}},
    ]
    ex.create_order.side_effect = None
    ex.create_order.return_value = {"id": "sl_be"}
    sl_chg, sl_px = adapter.sync_stop_loss("WOO/USDT:USDT", "SHORT", 0.13, 99.88, META.tick)
    tp_chg, _ = adapter.ensure_ladder_tp_present("WOO/USDT:USDT", "SHORT", 0.13, 88.0, META.tick)
    assert sl_chg is True
    assert sl_px == 99.88
    assert tp_chg is False
    # Yalnızca eski SL iptal edilmiş olmalı, TP2 ve TP3 korunmalı!
    cancelled = [c.args[0] for c in ex.cancel_order.call_args_list]
    assert cancelled == ["sl1"]
