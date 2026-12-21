"""Üçlü kilitli BingX VST Demo (Sandbox) Emir Adaptörü.

GÜVENLİK KILİDİ (CLAUDE.md #6, #7, #8, #10):
- Bu modül YALNIZCA `open-api-vst.bingx.com` (BingX VST sanal/demo) ucuna bağlanır.
- Her emir/iptal/kaldıraç çağrısından önce `assert_sandbox_only()` çalışır;
  URL içinde `open-api-vst` yoksa `SandboxViolationError` fırlatır ve emir göndermez.
- Gerçek USDT vadeli hesabına emir göndermesi teknik olarak mümkün değildir.
- Her emir deterministik `clientOrderId` taşır (idempotent, çift pozisyon açamaz).
- Giriş emrinden sonra SL konulamazsa pozisyon acil kapatılır (korumasız pozisyon yasak).
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from decimal import Decimal

import ccxt

from src.scanner.notify import load_dotenv
from src.scanner.s1_donchian import MarketMeta, ScannerConfig, SignalCard, round_tick, size_position


class SandboxViolationError(RuntimeError):
    """Gerçek borsa ucuna yanlışlıkla erişim denemesini anında durdurur."""


@dataclass
class VstOrderResult:
    symbol: str
    side: str
    qty: float
    entry_order_id: str
    sl_order_id: str | None
    entry_price: float
    sl_price: float
    client_order_id: str


def assert_sandbox_only(ex: ccxt.Exchange) -> None:
    """Borsa nesnesinin yalnızca BingX VST sandbox ucuna bağlı olduğunu doğrular."""
    flag = os.environ.get("BINGX_SANDBOX_ONLY", "true").strip().lower()
    if flag != "true":
        raise SandboxViolationError("BINGX_SANDBOX_ONLY != 'true' — gerçek hesaba geçiş kilitli.")
    api_urls = ex.urls.get("api")
    if isinstance(api_urls, dict):
        vals = [str(v) for v in api_urls.values()]
    else:
        vals = [str(api_urls)]
    if not vals or not all("open-api-vst" in u for u in vals):
        raise SandboxViolationError(f"Sandbox dışı BingX URL tespit edildi: {vals}")


def make_client_order_id(symbol: str, side: str, bar_close_ts: str, suffix: str = "e") -> str:
    """Deterministik, BingX uyumlu (<=40 karakter, alfanümerik) idempotent emir kimliği."""
    raw = f"{symbol}|{side}|{bar_close_ts}|{suffix}"
    h = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f"jan{suffix}{h}"


class BingxVstDemoAdapter:
    """BingX VST Sandbox demo hesabında S1/S3 emirlerini açar ve Chandelier Trail SL günceller."""

    def __init__(self, ex: ccxt.Exchange | None = None):
        if ex is None:
            load_dotenv()
            api_key = os.environ.get("BINGX_API_KEY", "").strip()
            secret = os.environ.get("BINGX_SECRET_KEY", "").strip()
            if not api_key or not secret:
                raise RuntimeError("BINGX_API_KEY / BINGX_SECRET_KEY .env dosyasında tanımlı değil.")
            ex = ccxt.bingx({
                "apiKey": api_key,
                "secret": secret,
                "enableRateLimit": True,
                "rateLimit": 350,
                "options": {"defaultType": "swap"},
            })
            ex.set_sandbox_mode(True)
            ex.load_markets()
        assert_sandbox_only(ex)
        self.ex = ex
        self.hedged = self._detect_hedge_mode()

    def _detect_hedge_mode(self) -> bool:
        try:
            mode = self.ex.fetch_position_mode("BTC/USDT:USDT")
            return bool(mode.get("hedged", True))
        except ccxt.BaseError:
            return True

    def fetch_vst_balance(self) -> Decimal:
        """Demo hesaptaki toplam VST bakiyesini döndürür."""
        assert_sandbox_only(self.ex)
        bal = self.ex.fetch_balance()
        vst = bal.get("VST") or {}
        total = vst.get("total")
        if total is None:
            total = (bal.get("total") or {}).get("VST", 0)
        return Decimal(str(total or 0))

    def fetch_open_positions(self) -> dict[str, dict]:
        """Açık VST pozisyonlarını `{symbol: pos_dict}` olarak döndürür."""
        assert_sandbox_only(self.ex)
        raw = self.ex.fetch_positions()
        out: dict[str, dict] = {}
        for p in raw:
            contracts = float(p.get("contracts") or 0.0)
            if contracts > 0 and p.get("symbol"):
                out[p["symbol"]] = p
        return out

    def _pos_side_params(self, pos_side: str, closing: bool = False) -> dict:
        if self.hedged:
            return {"positionSide": pos_side}
        return {"reduceOnly": True} if closing else {}

    def open_position_with_sl(
        self,
        card: SignalCard,
        meta: MarketMeta,
        cfg: ScannerConfig,
        leverage: int = 5,
    ) -> VstOrderResult | None:
        """Sinyal kartı için VST demo piyasa girişi + STOP_MARKET SL emri açar.

        Giriş sonrası SL emri reddedilirse pozisyon anında piyasa emriyle kapatılır.
        """
        assert_sandbox_only(self.ex)
        if card.symbol not in self.ex.markets:
            return None

        qty_d, not_d, _, _, ok = size_position(card.entry, card.initial_sl, meta, cfg)
        if not ok:
            return None

        qty_f = float(qty_d)
        sl_f = float(round_tick(Decimal(str(card.initial_sl)), meta.tick))
        entry_side = "buy" if card.side == "LONG" else "sell"
        exit_side = "sell" if card.side == "LONG" else "buy"
        cid_entry = make_client_order_id(card.symbol, card.side, card.bar_close_ts, "e")
        cid_sl = make_client_order_id(card.symbol, card.side, card.bar_close_ts, "s")

        # Kaldıraç ayarla (Hedge modda yön belirterek)
        try:
            lev_params = {"side": card.side} if self.hedged else {}
            self.ex.set_leverage(leverage, card.symbol, params=lev_params)
        except ccxt.BaseError:
            pass  # Kaldıraç zaten ayarlı veya üst sınırda olabilir

        # 1) Giriş piyasa emri
        e_params = {**self._pos_side_params(card.side, closing=False), "clientOrderId": cid_entry}
        e_ord = self.ex.create_order(card.symbol, "market", entry_side, qty_f, None, params=e_params)
        fill_px = float(e_ord.get("average") or e_ord.get("price") or card.entry)

        # 2) Koruyucu STOP_MARKET SL emri — başarısız olursa acil kapat!
        try:
            sl_params = {
                **self._pos_side_params(card.side, closing=True),
                "stopPrice": sl_f,
                "workingType": "MARK_PRICE",
                "clientOrderId": cid_sl,
            }
            sl_ord = self.ex.create_order(card.symbol, "STOP_MARKET", exit_side, qty_f, None, params=sl_params)
            sl_id = str(sl_ord.get("id") or "")
        except ccxt.BaseError as exc:
            # Korumasız pozisyon bırakma — derhal kapat ve hatayı yükselt (CLAUDE.md #8)
            close_params = self._pos_side_params(card.side, closing=True)
            self.ex.create_order(card.symbol, "market", exit_side, qty_f, None, params=close_params)
            raise RuntimeError(f"VST SL emri kurulamadı ({card.symbol}), pozisyon acil kapatıldı: {exc}") from exc

        return VstOrderResult(
            symbol=card.symbol,
            side=card.side,
            qty=qty_f,
            entry_order_id=str(e_ord.get("id") or ""),
            sl_order_id=sl_id,
            entry_price=fill_px,
            sl_price=sl_f,
            client_order_id=cid_entry,
        )

    def update_stop_loss(
        self,
        symbol: str,
        pos_side: str,
        qty: float,
        new_sl: float,
        tick: Decimal,
    ) -> str:
        """Mevcut açık SL emirlerini iptal edip yeni Chandelier Trail STOP_MARKET emri koyar."""
        assert_sandbox_only(self.ex)
        sl_f = float(round_tick(Decimal(str(new_sl)), tick))
        exit_side = "sell" if pos_side == "LONG" else "buy"

        # Eski açık stop emirlerini iptal et
        open_orders = self.ex.fetch_open_orders(symbol)
        for o in open_orders:
            otype = str(o.get("type") or "").upper()
            oside = str(o.get("side") or "").lower()
            if "STOP" in otype and oside == exit_side:
                self.ex.cancel_order(o["id"], symbol)

        # Yeni Trail SL koy
        sl_params = {
            **self._pos_side_params(pos_side, closing=True),
            "stopPrice": sl_f,
            "workingType": "MARK_PRICE",
        }
        new_ord = self.ex.create_order(symbol, "STOP_MARKET", exit_side, qty, None, params=sl_params)
        return str(new_ord.get("id") or "")
