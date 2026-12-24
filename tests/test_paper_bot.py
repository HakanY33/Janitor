"""Çevrimdışı birim testleri — Otomatik Paper Bot Motoru (ağa çıkmaz, CLAUDE.md)."""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd

from src.scanner.html_board import write_paper_dashboard
from src.scanner.notify import (
    format_daily_scorecard,
    format_paper_entry_card,
    format_paper_exit_card,
    tradingview_url,
)
from src.scanner.paper_bot import PaperLedger
from src.scanner.s1_donchian import MarketMeta, ScannerConfig, evaluate_symbol


def _make_df(closes: list[float], spread: float = 0.3, vol: list[float] | None = None) -> pd.DataFrame:
    n = len(closes)
    ts = pd.date_range("2026-01-01", periods=n, freq="4h", tz="UTC")
    c = np.array(closes, dtype=float)
    o = np.roll(c, 1)
    o[0] = c[0]
    h = np.maximum(o, c) + spread
    l = np.minimum(o, c) - spread
    v = np.array(vol if vol is not None else [1000.0] * n, dtype=float)
    return pd.DataFrame({"ts": ts, "open": o, "high": h, "low": l, "close": c, "volume": v})


META = MarketMeta(tick=Decimal("0.01"), step=Decimal("0.01"), min_qty=Decimal("0.01"), min_cost=Decimal("2.0"))


def test_paper_bot_full_lifecycle_entry_trail_win_and_persistence(tmp_path: Path):
    db = tmp_path / "paper.db"
    jl = tmp_path / "paper.jsonl"
    cfg = ScannerConfig(regime_mode="BTC_4H", equity=Decimal("100"), risk_pct=Decimal("1.5"), max_lev=Decimal("3"))

    # Bar 70: clean S1 LONG breakout on SOL
    base = [100.0 + (0.2 if i % 2 == 0 else -0.2) for i in range(70)]
    df_entry = _make_df(base + [112.0], spread=0.3, vol=[1000.0] * 70 + [2400.0])
    btc = _make_df([80000.0 + i * 100.0 for i in range(71)], spread=50.0)
    sigs, _ = evaluate_symbol("SOL/USDT:USDT", df_entry, btc, META, cfg)
    assert len(sigs) == 1

    led = PaperLedger(db, jl, start_equity=100.0, max_concurrent=6)
    rep1 = led.process_cycle(cfg, sigs, {"SOL/USDT:USDT": df_entry}, {"SOL/USDT:USDT": META}, {"SOL/USDT:USDT": 0.0001})
    assert len(rep1.opened) == 1
    assert len(rep1.open_positions) == 1
    pos = rep1.opened[0]
    assert pos.entry_price > sigs[0].entry  # slippage applied adversely for LONG

    # Restart simulation: instantiate fresh PaperLedger from same SQLite DB
    led2 = PaperLedger(db, jl, start_equity=100.0, max_concurrent=6)
    assert len(led2.get_open_positions()) == 1

    # Rally to 130 -> Chandelier Trail SL must move up monotonically
    df_rally = _make_df(base + [112.0, 118.0, 125.0, 132.0], spread=0.3)
    rep2 = led2.process_cycle(cfg, [], {"SOL/USDT:USDT": df_rally}, {"SOL/USDT:USDT": META}, {"SOL/USDT:USDT": 0.0001})
    assert len(rep2.closed) == 0
    assert len(rep2.trail_moved) == 1
    assert rep2.open_positions[0].current_sl > pos.initial_sl
    assert rep2.mtm_equity > 100.0

    # Pullback hits trailing stop -> closes as TRAIL_WIN with positive net PnL
    df_exit = _make_df(base + [112.0, 118.0, 125.0, 132.0, 115.0], spread=0.3)
    rep3 = led2.process_cycle(cfg, [], {"SOL/USDT:USDT": df_exit}, {"SOL/USDT:USDT": META}, {"SOL/USDT:USDT": 0.0001})
    assert len(rep3.closed) == 1
    assert len(rep3.open_positions) == 0
    ct = rep3.closed[0]
    assert ct.reason == "TRAIL_WIN"
    assert ct.net_pnl > 0
    assert ct.fees > 0

    sc = led2.scorecard()
    assert sc["closed_count"] == 1
    assert sc["win_count"] == 1
    assert sc["win_rate_pct"] == 100.0
    assert sc["cash_equity"] > 100.0

    # JSONL audit log recorded ENTRY, TRAIL_MOVE, and EXIT
    events = [json.loads(line)["event"] for line in jl.read_text(encoding="utf-8").splitlines()]
    assert "PAPER_ENTRY" in events and "TRAIL_MOVE" in events and "PAPER_EXIT" in events


def test_paper_bot_respects_max_concurrent_and_gap_fill_stop_loss(tmp_path: Path):
    db = tmp_path / "paper2.db"
    jl = tmp_path / "paper2.jsonl"
    cfg = ScannerConfig(regime_mode="BTC_4H", equity=Decimal("100"), risk_pct=Decimal("2.0"), max_lev=Decimal("3"))

    base = [100.0 + (0.2 if i % 2 == 0 else -0.2) for i in range(70)]
    df_a = _make_df(base + [112.0], spread=0.3, vol=[1000.0] * 70 + [3000.0])
    df_b = _make_df(base + [112.0], spread=0.3, vol=[1000.0] * 70 + [1500.0])
    btc = _make_df([80000.0 + i * 100.0 for i in range(71)], spread=50.0)

    s_a, _ = evaluate_symbol("SOL/USDT:USDT", df_a, btc, META, cfg)
    s_b, _ = evaluate_symbol("ETH/USDT:USDT", df_b, btc, META, cfg)
    signals = sorted(s_a + s_b, key=lambda x: -x.vol_ratio)

    # Max concurrent = 1 -> only highest RankVOL (SOL) opens
    led = PaperLedger(db, jl, start_equity=100.0, max_concurrent=1)
    rep = led.process_cycle(
        cfg, signals,
        {"SOL/USDT:USDT": df_a, "ETH/USDT:USDT": df_b},
        {"SOL/USDT:USDT": META, "ETH/USDT:USDT": META},
        {},
    )
    assert len(rep.opened) == 1
    assert rep.opened[0].symbol == "SOL/USDT:USDT"

    # Next bar gaps violently below initial SL -> fills at worse gap open, not SL!
    df_gap = _make_df(base + [112.0, 80.0], spread=0.3)
    df_gap.loc[df_gap.index[-1], "open"] = 82.0  # Gap down below SL (~108)
    rep2 = led.process_cycle(cfg, [], {"SOL/USDT:USDT": df_gap}, {"SOL/USDT:USDT": META}, {})
    assert len(rep2.closed) == 1
    ct = rep2.closed[0]
    assert ct.reason == "STOP_LOSS"
    assert ct.exit_price <= 82.0  # Filled at gap open (+ adverse slip), NOT optimistic SL
    assert ct.net_pnl < 0


def test_rc_hawk_telegram_cards_and_paper_dashboard(tmp_path: Path):
    db = tmp_path / "paper3.db"
    jl = tmp_path / "paper3.jsonl"
    cfg = ScannerConfig(regime_mode="BTC_4H")
    base = [100.0 + (0.2 if i % 2 == 0 else -0.2) for i in range(70)]
    df = _make_df(base + [112.0], spread=0.3, vol=[1000.0] * 70 + [2200.0])
    btc = _make_df([80000.0 + i * 100.0 for i in range(71)], spread=50.0)
    sigs, _ = evaluate_symbol("SUI/USDT:USDT", df, btc, META, cfg)

    led = PaperLedger(db, jl, start_equity=100.0, max_concurrent=6)
    rep = led.process_cycle(cfg, sigs, {"SUI/USDT:USDT": df}, {"SUI/USDT:USDT": META}, {})
    sc = led.scorecard({"SUI/USDT:USDT": df})

    assert "BINGX%3ASUIUSDT.P" in tradingview_url("SUI/USDT:USDT")
    entry_msg = format_paper_entry_card(rep.opened[0], sigs[0], "BULL")
    assert "Neye göre?" in entry_msg and "TradingView Grafiği" in entry_msg

    daily_msg = format_daily_scorecard(sc, "BULL", 87000.0, rep.open_positions)
    assert "GÜNLÜK KARNE" in daily_msg and "SUI" in daily_msg

    # Close and format exit card
    df_stop = _make_df(base + [112.0, 90.0], spread=0.3)
    rep_ex = led.process_cycle(cfg, [], {"SUI/USDT:USDT": df_stop}, {"SUI/USDT:USDT": META}, {})
    exit_msg = format_paper_exit_card(rep_ex.closed[0], led.scorecard())
    assert "KAPANDI" in exit_msg
    assert "STOP_LOSS" not in exit_msg and "STOP LOSS" in exit_msg  # Telegram Markdown tek '_' kırılmasın!

    out = write_paper_dashboard(
        tmp_path / "paper_dash.html", cfg, 80, "BULL", 87000.0,
        led.scorecard(), led.get_equity_history(), [], led.get_closed_trades(),
        sigs, [], {"SUI/USDT:USDT": df},
    )
    html = out.read_text(encoding="utf-8")
    assert "lightweight-charts@5.0.8" in html
    assert "GÜNLÜK KONTROL PANOSU" in html


def test_portfolio_total_risk_cap_and_be_frees_budget(tmp_path: Path):
    """Toplam kalan risk tavanı (max_total_risk_pct) ve Trail SL BE üstüne geçince risk bütçesinin serbest kalması."""
    db = tmp_path / "paper_risk_cap.db"
    jl = tmp_path / "paper_risk_cap.jsonl"
    # Kasa $100, işlem başı %5 risk, toplam kalan risk tavanı %10 (yani en fazla 2 riskli işlem sığar), slot tavanı 12
    cfg = ScannerConfig(regime_mode="BTC_4H", equity=Decimal("100"), risk_pct=Decimal("5.0"), max_lev=Decimal("5"))
    base = [100.0 + (0.2 if i % 2 == 0 else -0.2) for i in range(70)]
    df_a = _make_df(base + [112.0], spread=0.3, vol=[1000.0] * 70 + [3000.0])
    df_b = _make_df(base + [112.0], spread=0.3, vol=[1000.0] * 70 + [2500.0])
    df_c = _make_df(base + [112.0], spread=0.3, vol=[1000.0] * 70 + [2000.0])
    btc = _make_df([80000.0 + i * 100.0 for i in range(71)], spread=50.0)

    s_a, _ = evaluate_symbol("SOL/USDT:USDT", df_a, btc, META, cfg)
    s_b, _ = evaluate_symbol("ETH/USDT:USDT", df_b, btc, META, cfg)
    s_c, _ = evaluate_symbol("ADA/USDT:USDT", df_c, btc, META, cfg)
    sigs = sorted(s_a + s_b + s_c, key=lambda x: -x.vol_ratio)
    frames = {"SOL/USDT:USDT": df_a, "ETH/USDT:USDT": df_b, "ADA/USDT:USDT": df_c}
    metas = {k: META for k in frames}

    led = PaperLedger(
        db, jl, start_equity=100.0, max_concurrent=12,
        max_total_risk_pct=10.0, max_total_notional_lev=50.0,
    )
    rep1 = led.process_cycle(cfg, sigs, frames, metas, {})
    assert len(rep1.opened) == 2
    assert {p.symbol for p in rep1.opened} == {"SOL/USDT:USDT", "ETH/USDT:USDT"}
    events1 = [json.loads(line)["event"] for line in jl.read_text(encoding="utf-8").splitlines()]
    assert "PAPER_SKIP_RISK_CAP" in events1

    # SOL güçlü ralli yapar -> Chandelier Trail SL giriş fiyatının üstüne (BE+) çıkar -> kalan riski $0 olur
    df_a_rally = _make_df(base + [112.0, 120.0, 130.0, 140.0], spread=0.3)
    df_b_flat = _make_df(base + [112.0, 112.5, 112.3, 112.6], spread=0.3)
    df_c_new = _make_df(base + [100.1, 100.2, 100.1, 112.0], spread=0.3, vol=[1000.0] * 73 + [2500.0])
    btc2 = _make_df([80000.0 + i * 100.0 for i in range(74)], spread=50.0)
    s_c2, _ = evaluate_symbol("ADA/USDT:USDT", df_c_new, btc2, META, cfg)
    assert len(s_c2) == 1

    rep2 = led.process_cycle(
        cfg, s_c2,
        {"SOL/USDT:USDT": df_a_rally, "ETH/USDT:USDT": df_b_flat, "ADA/USDT:USDT": df_c_new},
        metas, {},
    )
    # SOL BE üstünde (0 risk) olduğu için toplam kalan risk %5'e düştü -> ADA (%5) artık açılabiliyor!
    assert len(rep2.opened) == 1
    assert rep2.opened[0].symbol == "ADA/USDT:USDT"
    assert len(rep2.open_positions) == 3
    sol_pos = [p for p in rep2.open_positions if p.symbol == "SOL/USDT:USDT"][0]
    assert PaperLedger.remaining_risk_usd(sol_pos) == 0.0


def test_portfolio_total_notional_lev_cap(tmp_path: Path):
    """Toplam açık kontrat/kasa tavanı (max_total_notional_lev) yeni pozisyonu kontrat büyüklüğüne göre sınırlar."""
    db = tmp_path / "paper_not_cap.db"
    jl = tmp_path / "paper_not_cap.jsonl"
    cfg = ScannerConfig(regime_mode="BTC_4H", equity=Decimal("100"), risk_pct=Decimal("2.0"), max_lev=Decimal("4"))
    base = [100.0 + (0.2 if i % 2 == 0 else -0.2) for i in range(70)]
    df_a = _make_df(base + [112.0], spread=0.3, vol=[1000.0] * 70 + [3000.0])
    df_b = _make_df(base + [112.0], spread=0.3, vol=[1000.0] * 70 + [2500.0])
    btc = _make_df([80000.0 + i * 100.0 for i in range(71)], spread=50.0)

    s_a, _ = evaluate_symbol("SOL/USDT:USDT", df_a, btc, META, cfg)
    s_b, _ = evaluate_symbol("ETH/USDT:USDT", df_b, btc, META, cfg)
    sigs = sorted(s_a + s_b, key=lambda x: -x.vol_ratio)

    # Risk tavanı bol (%50), ama toplam kontrat tavanı 0.8x ($80) -> 1 pozisyon (~$48) açılır, 2. (~$96 > $80) engellenir
    led = PaperLedger(
        db, jl, start_equity=100.0, max_concurrent=12,
        max_total_risk_pct=50.0, max_total_notional_lev=0.8,
    )
    rep = led.process_cycle(
        cfg, sigs,
        {"SOL/USDT:USDT": df_a, "ETH/USDT:USDT": df_b},
        {"SOL/USDT:USDT": META, "ETH/USDT:USDT": META},
        {},
    )
    assert len(rep.opened) == 1
    assert rep.opened[0].symbol == "SOL/USDT:USDT"
    events = [json.loads(line)["event"] for line in jl.read_text(encoding="utf-8").splitlines()]
    assert "PAPER_SKIP_NOTIONAL_CAP" in events
    sc = led.scorecard()
    assert sc["open_notional_lev"] <= 0.8


def test_v3_max_same_dir_cap_and_be_frees_same_dir_slot(tmp_path: Path):
    """Janitor v3.0: max_same_dir yalnızca riskli (BE altı) aynı-yön pozisyonları sayar; BE+ olan slotu boşaltır."""
    db = tmp_path / "paper_sd.db"
    jl = tmp_path / "paper_sd.jsonl"
    cfg = ScannerConfig(regime_mode="BTC_4H", equity=Decimal("100"), risk_pct=Decimal("2.0"), max_lev=Decimal("4"))
    base = [100.0 + (0.2 if i % 2 == 0 else -0.2) for i in range(70)]
    df_a = _make_df(base + [112.0], spread=0.3, vol=[1000.0] * 70 + [3000.0])
    df_b = _make_df(base + [112.0], spread=0.3, vol=[1000.0] * 70 + [2500.0])
    btc = _make_df([80000.0 + i * 100.0 for i in range(71)], spread=50.0)

    s_a, _ = evaluate_symbol("SOL/USDT:USDT", df_a, btc, META, cfg)
    s_b, _ = evaluate_symbol("ETH/USDT:USDT", df_b, btc, META, cfg)
    sigs = sorted(s_a + s_b, key=lambda x: -x.vol_ratio)

    led = PaperLedger(
        db, jl, start_equity=100.0, max_concurrent=12,
        max_total_risk_pct=25.0, max_total_notional_lev=15.0, max_same_dir=1,
    )
    rep1 = led.process_cycle(
        cfg, sigs,
        {"SOL/USDT:USDT": df_a, "ETH/USDT:USDT": df_b},
        {"SOL/USDT:USDT": META, "ETH/USDT:USDT": META},
        {},
    )
    assert len(rep1.opened) == 1 and rep1.opened[0].symbol == "SOL/USDT:USDT"
    events1 = [json.loads(line)["event"] for line in jl.read_text(encoding="utf-8").splitlines()]
    assert "PAPER_SKIP_SAME_DIR_CAP" in events1

    # SOL ralli yapıp Trail SL'i girişin üstüne (BE+) çıkarınca riskli LONG sayısı 0'a düşer -> ETH artık açılabilir!
    df_a_rally = _make_df(base + [112.0, 122.0, 132.0, 142.0], spread=0.3)
    df_b_new = _make_df(base + [100.1, 100.2, 100.1, 112.0], spread=0.3, vol=[1000.0] * 73 + [2500.0])
    btc2 = _make_df([80000.0 + i * 100.0 for i in range(74)], spread=50.0)
    s_b2, _ = evaluate_symbol("ETH/USDT:USDT", df_b_new, btc2, META, cfg)

    rep2 = led.process_cycle(
        cfg, s_b2,
        {"SOL/USDT:USDT": df_a_rally, "ETH/USDT:USDT": df_b_new},
        {"SOL/USDT:USDT": META, "ETH/USDT:USDT": META},
        {},
    )
    assert len(rep2.opened) == 1 and rep2.opened[0].symbol == "ETH/USDT:USDT"
    sc = led.scorecard()
    assert sc["open_count"] == 2
    assert sc["open_long_risky"] == 1  # Yalnızca ETH riskli; SOL BE+ kilitli!
