"""Çevrimdışı birim testleri — RC Hawk V4.0 Motoru, Arena Panosu & Token Korumalı Web Sunucu."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd

from src.scanner.arena_board import write_arena_dashboard
from src.scanner.hawk_v4 import HawkConfig, HawkLedger, HawkSignal
from src.scanner.s1_donchian import MarketMeta, ScannerConfig
from src.scanner.web_server import start_arena_web_server

META = MarketMeta(tick=Decimal("0.01"), step=Decimal("0.01"), min_qty=Decimal("0.01"), min_cost=Decimal("2.0"))


def _df15(rows: list[tuple[float, float, float, float]], start: str = "2026-12-21T00:00:00Z") -> pd.DataFrame:
    ts = pd.date_range(start, periods=len(rows), freq="15min", tz="UTC")
    arr = np.array(rows, dtype=float)
    return pd.DataFrame({
        "ts": ts, "open": arr[:, 0], "high": arr[:, 1], "low": arr[:, 2], "close": arr[:, 3],
        "volume": np.full(len(rows), 1000.0),
    })


def test_hawk_ledger_tp1_partial_be_and_tp2_win(tmp_path: Path):
    led = HawkLedger(tmp_path / "hawk.db", tmp_path / "hawk.jsonl", start_equity=10.0, max_concurrent=4)
    cfg = ScannerConfig(equity=Decimal("10"), risk_pct=Decimal("5"), max_lev=Decimal("5"))
    sig = HawkSignal(
        symbol="SOL/USDT:USDT", side="LONG", tag="ICT OB",
        bar_close_ts="2026-12-21T00:15:00+00:00",
        entry=100.0, sl=95.0, tp1=105.0, tp2=110.0, risk_dist=5.0, vol_ratio=1.5, why_tr="test",
    )
    # 1) Giriş barı
    df0 = _df15([(99.0, 100.5, 98.5, 100.0)])
    rep0 = led.process_cycle(cfg, [sig], {"SOL/USDT:USDT": df0}, {"SOL/USDT:USDT": META}, {})
    assert len(rep0.opened) == 1
    assert rep0.opened[0].tp1_reached is False

    # 2) İkinci bar TP1'e (105) ulaşır -> %50 kısmi kâr + SL girişe (BE) çekilir
    df1 = _df15([(99.0, 100.5, 98.5, 100.0), (100.0, 106.0, 99.5, 105.5)])
    rep1 = led.process_cycle(cfg, [], {"SOL/USDT:USDT": df1}, {"SOL/USDT:USDT": META}, {})
    assert len(rep1.tp1_hits) == 1
    assert len(rep1.open_positions) == 1
    assert rep1.open_positions[0].tp1_reached is True
    assert rep1.open_positions[0].current_sl == rep1.open_positions[0].entry_price

    # 3) Üçüncü bar TP2'ye (110) ulaşır -> işlem kârla kapanır
    df2 = _df15([(99.0, 100.5, 98.5, 100.0), (100.0, 106.0, 99.5, 105.5), (105.5, 111.0, 105.0, 110.5)])
    rep2 = led.process_cycle(cfg, [], {"SOL/USDT:USDT": df2}, {"SOL/USDT:USDT": META}, {})
    assert len(rep2.closed) == 1
    assert rep2.closed[0].result == "TP2"
    assert rep2.closed[0].net_pnl > 0
    assert led.scorecard()["win_count"] == 1


def test_hawk_ledger_stop_loss_and_cooldown(tmp_path: Path):
    led = HawkLedger(tmp_path / "hawk.db", tmp_path / "hawk.jsonl", start_equity=10.0, max_concurrent=4)
    cfg = ScannerConfig(equity=Decimal("10"), risk_pct=Decimal("5"), max_lev=Decimal("5"))
    sig = HawkSignal(
        symbol="ETH/USDT:USDT", side="SHORT", tag="IFVG",
        bar_close_ts="2026-12-21T00:15:00+00:00",
        entry=100.0, sl=105.0, tp1=95.0, tp2=90.0, risk_dist=5.0, vol_ratio=1.2, why_tr="test",
    )
    df0 = _df15([(101.0, 101.5, 99.5, 100.0)])
    led.process_cycle(cfg, [sig], {"ETH/USDT:USDT": df0}, {"ETH/USDT:USDT": META}, {})

    # Stop vurur (high >= 105)
    df1 = _df15([(101.0, 101.5, 99.5, 100.0), (100.0, 106.0, 99.8, 105.5)])
    rep1 = led.process_cycle(cfg, [], {"ETH/USDT:USDT": df1}, {"ETH/USDT:USDT": META}, {}, hawk_cfg=HawkConfig(sl_cooldown=3))
    assert len(rep1.closed) == 1
    assert rep1.closed[0].result == "STOP"
    assert rep1.closed[0].net_pnl < 0

    # Soğuma penceresi içinde (1 bar sonra) aynı sembolde yeni sinyal reddedilmeli
    sig_soon = HawkSignal(
        symbol="ETH/USDT:USDT", side="SHORT", tag="IFVG",
        bar_close_ts="2026-12-21T00:45:00+00:00",
        entry=105.0, sl=110.0, tp1=100.0, tp2=95.0, risk_dist=5.0, vol_ratio=2.0, why_tr="cd",
    )
    rep2 = led.process_cycle(cfg, [sig_soon], {"ETH/USDT:USDT": df1}, {"ETH/USDT:USDT": META}, {})
    assert rep2.opened == []


def test_arena_dashboard_and_token_protected_web_server(tmp_path: Path):
    base_sc = {
        "start_equity": 10.0, "cash_equity": 10.5, "unrealized_pnl": 0.2, "mtm_equity": 10.7,
        "return_pct": 7.0, "max_dd_pct": 1.2, "open_count": 0, "closed_count": 1,
        "win_count": 1, "loss_count": 0, "win_rate_pct": 100.0, "profit_factor": 99.9,
        "total_net_r": 1.4, "total_fees": 0.01, "total_funding": 0.0,
    }
    hist = [{"ts": "2026-12-21T00:00:00+00:00", "mtm_equity": 10.0}, {"ts": "2026-12-21T01:00:00+00:00", "mtm_equity": 10.7}]
    vst_snap = {
        "balance_vst": 9.8, "unrealized_pnl": 0.5, "equity_vst": 10.3, "open_count": 1,
        "positions": [{"symbol": "QNT/USDT:USDT", "side": "SHORT", "leverage": 20, "margin_mode": "cross",
                       "entry_price": 120.4, "notional": 16.8, "unrealized_pnl": 0.5, "sl_orders": [120.14]}],
    }
    html_file = write_arena_dashboard(
        tmp_path / "arena_dashboard.html",
        jan_score=base_sc, jan_hist=hist, jan_open=[], jan_closed=[],
        hawk_score=base_sc, hawk_hist=hist, hawk_open=[], hawk_closed=[],
        vst_snapshot=vst_snap, btc_regime="BEAR", btc_close=45500.0,
        jan_universe=140, hawk_universe=50, token_query="gizli123",
    )
    txt = html_file.read_text(encoding="utf-8")
    assert "lightweight-charts@5.0.8" in txt
    assert "SL ✔ 120.14" in txt
    assert "20× CROSS" in txt

    (tmp_path / "arena_summary.json").write_text(json.dumps({"ok": True}), encoding="utf-8")
    (tmp_path / "paper_trades.jsonl").write_text('{"event":"TEST"}\n', encoding="utf-8")

    srv, _ = start_arena_web_server(tmp_path, host="127.0.0.1", port=0, token="gizli123")
    port = srv.server_address[1]
    try:
        # Health endpoint token olmadan 200 döner
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health") as r:
            assert r.status == 200

        # Token olmadan ana sayfa 401 dönmeli
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/")
            assert False, "Token olmadan 401 bekleniyordu"
        except urllib.error.HTTPError as exc:
            assert exc.code == 401

        # Doğru token ile pano, özet ve JSONL export 200 döner
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/?token=gizli123") as r:
            assert r.status == 200
            assert "JANITOR vs RC HAWK" in r.read().decode("utf-8")
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/summary?token=gizli123") as r:
            assert json.loads(r.read().decode("utf-8")) == {"ok": True}
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/export/janitor.jsonl?token=gizli123") as r:
            assert '"event":"TEST"' in r.read().decode("utf-8")
    finally:
        srv.shutdown()
        srv.server_close()


def test_runtime_utils_tunnel_parser_and_env_token(tmp_path: Path, monkeypatch):
    from src.scanner.runtime_utils import ensure_env_token, parse_tunnel_url

    sample_log = "2026-12-21 INF |  https://fast-tiger-1234.trycloudflare.com  |"
    assert parse_tunnel_url(sample_log) == "https://fast-tiger-1234.trycloudflare.com"
    assert parse_tunnel_url("no url here") is None

    monkeypatch.delenv("ARENA_WEB_TOKEN", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("BINGX_SANDBOX_ONLY=true\n", encoding="utf-8")
    tok1 = ensure_env_token(env_path=env_file)
    assert len(tok1) >= 12
    assert f"ARENA_WEB_TOKEN={tok1}" in env_file.read_text(encoding="utf-8")
    # İkinci çağrıda aynı kalıcı token dönmeli
    monkeypatch.delenv("ARENA_WEB_TOKEN", raising=False)
    tok2 = ensure_env_token(env_path=env_file)
    assert tok2 == tok1


def test_paper_bot_time_stop_closes_stalled_trade_at_24h(tmp_path: Path):
    from src.scanner.paper_bot import PaperLedger
    from src.scanner.s1_donchian import SignalCard

    led = PaperLedger(tmp_path / "p.db", tmp_path / "p.jsonl", start_equity=10.0, max_concurrent=4)
    cfg = ScannerConfig(
        timeframe="1h", don_len=60, trail_mult=3.5, regime_mode="DUAL_4H",
        equity=Decimal("10"), risk_pct=Decimal("5"), max_lev=Decimal("5"),
        time_stop_bars=24,
    )
    # 20 warmup bars + 25 flat 1H bars around 100 (stalled < +0.5R)
    ts = pd.date_range("2026-12-20T00:00:00Z", periods=45, freq="1h", tz="UTC")
    df = pd.DataFrame({
        "ts": ts, "open": [100.0] * 45, "high": [100.4] * 45, "low": [99.6] * 45,
        "close": [100.0] * 45, "volume": [1500.0] * 45,
    })
    entry_ts = (ts[19] + pd.Timedelta("1h")).isoformat()
    card = SignalCard(
        symbol="SOL/USDT:USDT", side="LONG", kind="S1_BREAKOUT", bar_close_ts=entry_ts,
        entry=100.0, initial_sl=96.0, stop_pct=4.0, breakout_level=99.8, atr=1.6,
        vol_ratio=1.5, funding_rate=0.0, regime_label="DUAL_4H", risk_usd=0.5, qty=0.12,
        notional=12.0, margin_at_max_lev=2.4, min_order_ok=True, dist_to_breakout_pct=0.0, why_tr="ts",
    )
    # Open on bar 19
    rep0 = led.process_cycle(cfg, [card], {"SOL/USDT:USDT": df.iloc[:20].reset_index(drop=True)}, {"SOL/USDT:USDT": META}, {})
    assert len(rep0.opened) == 1

    # Advance 25 flat bars -> TIME_STOP triggers at 24h because cur_r (~0.0) < 0.5R
    rep1 = led.process_cycle(cfg, [], {"SOL/USDT:USDT": df}, {"SOL/USDT:USDT": META}, {})
    assert len(rep1.closed) == 1
    assert rep1.closed[0].reason == "TIME_STOP"
