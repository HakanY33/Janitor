"""Çevrimdışı birim testleri — Üçlü Kilitli BingX VST Demo Adaptörü (ağa çıkmaz, CLAUDE.md)."""
from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock

import ccxt
import pytest

from src.scanner.s1_donchian import MarketMeta, ScannerConfig, SignalCard
from src.scanner.vst_adapter import (
    BingxVstDemoAdapter,
    SandboxViolationError,
    assert_sandbox_only,
    make_client_order_id,
)


def _mock_vst_exchange(sandbox: bool = True, hedged: bool = True) -> MagicMock:
    ex = MagicMock()
    url = "https://open-api-vst.bingx.com/openApi" if sandbox else "https://open-api.bingx.com/openApi"
    ex.urls = {"api": {"swap": url, "spot": url}}
    ex.markets = {"SOL/USDT:USDT": {"swap": True}}
    ex.fetch_position_mode.return_value = {"hedged": hedged}
    ex.fetch_balance.return_value = {"VST": {"total": 10.0, "free": 10.0}}
    ex.fetch_positions.return_value = []
    ex.fetch_open_orders.return_value = []
    ex.create_order.side_effect = [
        {"id": "ord-entry-1", "average": 145.5},
        {"id": "ord-sl-1"},
    ]
    return ex


def _sample_card() -> SignalCard:
    return SignalCard(
        symbol="SOL/USDT:USDT", side="LONG", kind="S1_BREAKOUT",
        bar_close_ts="2026-12-21T04:00:00+00:00",
        entry=145.0, initial_sl=138.0, stop_pct=4.83,
        breakout_level=144.0, atr=2.8, vol_ratio=2.1, funding_rate=0.01,
        regime_label="BTC 4H EMA50: BULL", risk_usd=0.5, qty=0.07,
        notional=10.15, margin_at_max_lev=2.03, min_order_ok=True,
        dist_to_breakout_pct=0.0, why_tr="test",
    )


META = MarketMeta(tick=Decimal("0.01"), step=Decimal("0.01"), min_qty=Decimal("0.01"), min_cost=Decimal("2.0"))


def test_sandbox_lock_rejects_live_bingx_url(monkeypatch):
    monkeypatch.setenv("BINGX_SANDBOX_ONLY", "true")
    live_ex = _mock_vst_exchange(sandbox=False)
    with pytest.raises(SandboxViolationError):
        assert_sandbox_only(live_ex)
    with pytest.raises(SandboxViolationError):
        BingxVstDemoAdapter(ex=live_ex)


def test_sandbox_lock_rejects_when_env_flag_disabled(monkeypatch):
    monkeypatch.setenv("BINGX_SANDBOX_ONLY", "false")
    vst_ex = _mock_vst_exchange(sandbox=True)
    with pytest.raises(SandboxViolationError):
        assert_sandbox_only(vst_ex)


def test_open_position_with_sl_in_hedge_mode(monkeypatch):
    monkeypatch.setenv("BINGX_SANDBOX_ONLY", "true")
    ex = _mock_vst_exchange(sandbox=True, hedged=True)
    adapter = BingxVstDemoAdapter(ex=ex)

    cfg = ScannerConfig(equity=Decimal("10"), risk_pct=Decimal("5"), max_lev=Decimal("5"))
    res = adapter.open_position_with_sl(_sample_card(), META, cfg, leverage=5)
    assert res is not None
    assert res.entry_order_id == "ord-entry-1"
    assert res.sl_order_id == "ord-sl-1"
    assert ex.create_order.call_count == 2
    # Verify Hedge Mode positionSide=LONG passed on both orders
    e_call = ex.create_order.call_args_list[0]
    sl_call = ex.create_order.call_args_list[1]
    assert e_call.kwargs["params"]["positionSide"] == "LONG"
    assert sl_call.kwargs["params"]["positionSide"] == "LONG"
    assert sl_call.kwargs["params"]["stopPrice"] == 138.0


def test_emergency_close_if_sl_placement_fails(monkeypatch):
    monkeypatch.setenv("BINGX_SANDBOX_ONLY", "true")
    ex = _mock_vst_exchange(sandbox=True, hedged=True)
    ex.create_order.side_effect = [
        {"id": "ord-entry-1", "average": 145.5},
        ccxt.ExchangeError("SL rejected"),
        {"id": "ord-emergency-close"},
    ]
    adapter = BingxVstDemoAdapter(ex=ex)
    cfg = ScannerConfig(equity=Decimal("10"), risk_pct=Decimal("5"), max_lev=Decimal("5"))

    with pytest.raises(RuntimeError, match="acil kapatıldı"):
        adapter.open_position_with_sl(_sample_card(), META, cfg, leverage=5)
    assert ex.create_order.call_count == 3  # entry + failed SL + emergency close


def test_update_stop_loss_cancels_old_and_creates_new(monkeypatch):
    monkeypatch.setenv("BINGX_SANDBOX_ONLY", "true")
    ex = _mock_vst_exchange(sandbox=True, hedged=True)
    ex.fetch_open_orders.return_value = [{"id": "old-sl-9", "type": "STOP_MARKET", "side": "sell"}]
    ex.create_order.side_effect = [{"id": "new-sl-10"}]

    adapter = BingxVstDemoAdapter(ex=ex)
    new_id = adapter.update_stop_loss("SOL/USDT:USDT", "LONG", 0.07, 142.345, Decimal("0.01"))
    assert new_id == "new-sl-10"
    ex.cancel_order.assert_called_once_with("old-sl-9", "SOL/USDT:USDT")


def test_client_order_id_is_deterministic_and_short():
    c1 = make_client_order_id("SOL/USDT:USDT", "LONG", "2026-12-21T04:00:00+00:00", "e")
    c2 = make_client_order_id("SOL/USDT:USDT", "LONG", "2026-12-21T04:00:00+00:00", "e")
    assert c1 == c2 and len(c1) <= 32 and c1.isalnum()


def test_full_leverage_reads_exchange_max_and_sets_cross(monkeypatch):
    monkeypatch.setenv("BINGX_SANDBOX_ONLY", "true")
    ex = _mock_vst_exchange(sandbox=True, hedged=True)
    ex.fetch_leverage.return_value = {"info": {"maxLongLeverage": 75, "maxShortLeverage": 75}}
    adapter = BingxVstDemoAdapter(ex=ex)

    cfg = ScannerConfig(equity=Decimal("10"), risk_pct=Decimal("5"), max_lev=Decimal("5"))
    res = adapter.open_position_with_sl(_sample_card(), META, cfg, leverage=5, full_leverage=True)
    assert res is not None
    assert res.leverage_used == 75
    ex.set_margin_mode.assert_called_once_with("CROSS", "SOL/USDT:USDT")
    ex.set_leverage.assert_called_once_with(75, "SOL/USDT:USDT", params={"side": "LONG"})


def test_sync_stop_loss_deduplicates_bingx_normalized_market_stop_orders(monkeypatch):
    monkeypatch.setenv("BINGX_SANDBOX_ONLY", "true")
    ex = _mock_vst_exchange(sandbox=True, hedged=True)
    # BingX CCXT STOP_MARKET emrini type='market' + info.type='STOP_MARKET' olarak döndürür
    ex.fetch_open_orders.return_value = [
        {"id": "dup-1", "type": "market", "side": "buy", "stopPrice": None, "info": {"type": "STOP_MARKET", "stopPrice": "123.77", "positionSide": "SHORT"}},
        {"id": "dup-2", "type": "market", "side": "buy", "stopPrice": None, "info": {"type": "STOP_MARKET", "stopPrice": "122.14", "positionSide": "SHORT"}},
    ]
    ex.create_order.side_effect = [{"id": "clean-sl-1"}]
    adapter = BingxVstDemoAdapter(ex=ex)

    changed, sl_px = adapter.sync_stop_loss("QNT/USDT:USDT", "SHORT", 0.14, 120.14, Decimal("0.01"))
    assert changed is True
    assert sl_px == 120.14
    assert ex.cancel_order.call_count == 2
    ex.create_order.assert_called_once()

    # Tek ve eşleşen SL varsa gereksiz iptal/yenileme yapmamalı
    ex.cancel_order.reset_mock()
    ex.create_order.reset_mock()
    ex.fetch_open_orders.return_value = [
        {"id": "clean-sl-1", "type": "market", "side": "buy", "stopPrice": None, "info": {"type": "STOP_MARKET", "stopPrice": "120.14", "positionSide": "SHORT"}},
    ]
    changed2, sl_px2 = adapter.sync_stop_loss("QNT/USDT:USDT", "SHORT", 0.14, 120.14, Decimal("0.01"))
    assert changed2 is False
    assert sl_px2 == 120.14
    assert ex.cancel_order.call_count == 0
    assert ex.create_order.call_count == 0


def test_close_position_market_cancels_sl_and_closes(monkeypatch):
    monkeypatch.setenv("BINGX_SANDBOX_ONLY", "true")
    ex = _mock_vst_exchange(sandbox=True, hedged=True)
    ex.fetch_open_orders.return_value = [
        {"id": "sl-99", "type": "market", "side": "buy", "info": {"type": "STOP_MARKET", "stopPrice": "120.0", "positionSide": "SHORT"}},
    ]
    ex.create_order.side_effect = [{"id": "close-mkt-1"}]
    adapter = BingxVstDemoAdapter(ex=ex)

    oid = adapter.close_position_market("QNT/USDT:USDT", "SHORT", 0.14)
    assert oid == "close-mkt-1"
    ex.cancel_order.assert_called_once_with("sl-99", "QNT/USDT:USDT")
    ex.create_order.assert_called_once_with(
        "QNT/USDT:USDT", "market", "buy", 0.14, None, params={"positionSide": "SHORT"}
    )
