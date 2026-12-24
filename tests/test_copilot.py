"""Çevrimdışı birim testleri — Salt-Okuma Manuel Pozisyon Danışmanı (Copilot)."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd

from src.scanner.copilot import (
    evaluate_manual_position,
    format_manual_advice_card,
    load_copilot_state,
    save_copilot_state,
    should_notify_manual,
)
from src.scanner.notify import format_paper_exit_card
from src.scanner.paper_bot import ClosedPaperTrade


def _df(closes: list[float], freq: str = "1h", spread: float = 0.25) -> pd.DataFrame:
    n = len(closes)
    ts = pd.date_range("2026-01-01", periods=n, freq=freq, tz="UTC")
    c = np.array(closes, dtype=float)
    o = np.roll(c, 1)
    o[0] = c[0]
    h = np.maximum(o, c) + spread
    l = np.minimum(o, c) - spread
    return pd.DataFrame({"ts": ts, "open": o, "high": h, "low": l, "close": c, "volume": np.full(n, 1000.0)})


def test_manual_copilot_hold_tighten_exit_and_antispam(tmp_path: Path):
    # Güçlü yükseliş trendi (300 1H bar = 75 4H bar -> yüksek ADX + BULL 4H)
    df_bull = _df([50.0 + i * 0.25 for i in range(300)], freq="1h", spread=0.3)
    btc_bull = _df([40000.0 + i * 100.0 for i in range(80)], freq="4h", spread=50.0)
    btc_bear = _df([50000.0 - i * 100.0 for i in range(80)], freq="4h", spread=50.0)

    # 1) Trend uyumlu LONG + mevcut borsa SL var -> HOLD
    adv_hold = evaluate_manual_position(
        "SOL/USDT:USDT", "LONG", entry_price=124.0, notional=10.0, unrealized_pnl=0.05,
        exchange_sl=123.0, df_1h=df_bull, btc_4h=btc_bull, tick=Decimal("0.01"),
    )
    assert adv_hold is not None
    assert adv_hold.verdict == "HOLD"
    assert adv_hold.tp1_ref > 124.0 and adv_hold.tp2_ref > adv_hold.tp1_ref

    # 2) Borsa SL'si YOK -> TIGHTEN uyarısı
    adv_nosl = evaluate_manual_position(
        "SOL/USDT:USDT", "LONG", entry_price=124.0, notional=10.0, unrealized_pnl=0.05,
        exchange_sl=None, df_1h=df_bull, btc_4h=btc_bull, tick=Decimal("0.01"),
    )
    assert adv_nosl is not None and adv_nosl.verdict == "TIGHTEN"

    # 3) Ters trendde SHORT + BTC BULL & Coin BULL -> EXIT uyarısı
    adv_exit = evaluate_manual_position(
        "SOL/USDT:USDT", "SHORT", entry_price=124.0, notional=10.0, unrealized_pnl=-0.20,
        exchange_sl=126.0, df_1h=df_bull, btc_4h=btc_bull, tick=Decimal("0.01"),
    )
    assert adv_exit is not None and adv_exit.verdict == "EXIT"
    card = format_manual_advice_card(adv_exit)
    assert "JANITOR DANIŞMAN" in card and "ÇIKIŞ DÜŞÜN" in card and "TradingView" in card

    # 4) BTC tersine döndü (BEAR) -> en az TIGHTEN
    adv_mix = evaluate_manual_position(
        "SOL/USDT:USDT", "LONG", entry_price=124.0, notional=10.0, unrealized_pnl=0.05,
        exchange_sl=123.0, df_1h=df_bull, btc_4h=btc_bear, tick=Decimal("0.01"),
    )
    assert adv_mix is not None and adv_mix.verdict == "TIGHTEN"

    # 5) Anti-spam state testi
    st_file = tmp_path / "copilot.json"
    state = load_copilot_state(st_file)
    assert should_notify_manual(adv_hold, state) is True
    state["SOL/USDT:USDT"] = {"side": adv_hold.side, "verdict": adv_hold.verdict, "suggested_sl": adv_hold.suggested_sl}
    save_copilot_state(st_file, state)
    state2 = load_copilot_state(st_file)
    assert should_notify_manual(adv_hold, state2) is False  # Aynı karar + aynı SL -> spam yapma
    assert should_notify_manual(adv_nosl, state2) is True   # Karar HOLD -> TIGHTEN değişti -> bildir!


def test_exit_card_includes_live_vst_balance_when_provided():
    trade = ClosedPaperTrade(
        trade_id=1, symbol="ARB/USDT:USDT", side="LONG", kind="S1_BREAKOUT",
        entry_ts="2026-12-24T08:00:00+00:00", exit_ts="2026-12-24T19:00:00+00:00",
        entry_price=0.1115, exit_price=0.1081, initial_sl=0.1075, final_sl=0.1081,
        qty=50.0, notional=5.5, risk_usd=0.20, gross_pnl=-0.17, fees=0.01, funding=0.0,
        net_pnl=-0.18, net_r=-0.90, reason="STOP_LOSS", why_tr="test",
    )
    score = {"cash_equity": 7.75, "mtm_equity": 8.63, "return_pct": -13.7, "closed_count": 8, "win_rate_pct": 12.5, "profit_factor": 0.06}
    vst = {"balance_vst": 10.48, "equity_vst": 10.24, "open_count": 2}
    msg = format_paper_exit_card(trade, score, timeframe="1h", vst_snapshot=vst)
    assert "10.48 VST" in msg and "10.24 VST" in msg and "STOP LOSS" in msg
