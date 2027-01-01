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
from src.scanner.paper_bot import plan_ladder_tiers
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
    leverage_used: int = 0
    tp_order_id: str | None = None
    tp_price: float | None = None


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

    @staticmethod
    def _extract_stop_price(order: dict) -> float | None:
        info = order.get("info") or {}
        for val in (order.get("stopPrice"), order.get("triggerPrice"), info.get("stopPrice")):
            if val is not None and str(val).strip() != "":
                try:
                    return float(val)
                except (TypeError, ValueError):
                    pass
        return None

    def _is_stop_order_for_pos(self, order: dict, exit_side: str, pos_side: str) -> bool:
        """BingX CCXT bazen STOP_MARKET emrini `type='market'` olarak döndürür; `info.type`'a da bakar."""
        info = order.get("info") or {}
        raw_type = str(info.get("type") or order.get("type") or "").upper()
        norm_type = str(order.get("type") or "").upper()
        if "TAKE_PROFIT" in raw_type or "TAKE_PROFIT" in norm_type:
            return False
        is_stop = ("STOP" in raw_type) or ("STOP" in norm_type)
        oside = str(order.get("side") or "").lower()
        if not is_stop or oside != exit_side:
            return False
        if self.hedged:
            order_ps = str(info.get("positionSide") or "").upper()
            if order_ps and order_ps != pos_side.upper():
                return False
        return True

    def _is_tp_order_for_pos(self, order: dict, exit_side: str, pos_side: str) -> bool:
        """Açık pozisyonun TAKE_PROFIT_MARKET hedef emrini tanır (SL ile karışmaz)."""
        info = order.get("info") or {}
        raw_type = str(info.get("type") or order.get("type") or "").upper()
        norm_type = str(order.get("type") or "").upper()
        is_tp = ("TAKE_PROFIT" in raw_type) or ("TAKE_PROFIT" in norm_type)
        oside = str(order.get("side") or "").lower()
        if not is_tp or oside != exit_side:
            return False
        if self.hedged:
            order_ps = str(info.get("positionSide") or "").upper()
            if order_ps and order_ps != pos_side.upper():
                return False
        return True

    def fetch_max_leverage(self, symbol: str, pos_side: str, fallback: int = 5) -> int:
        """BingX API'den sembolün izin verdiği en yüksek kaldıracı (FullX) dinamik okur (CLAUDE.md #5)."""
        assert_sandbox_only(self.ex)
        try:
            lev_info = self.ex.fetch_leverage(symbol)
            info = (lev_info.get("info") or {}) if isinstance(lev_info, dict) else {}
            key = "maxLongLeverage" if pos_side.upper() == "LONG" else "maxShortLeverage"
            val = info.get(key) or info.get("maxLongLeverage") or info.get("maxShortLeverage")
            if val is not None:
                parsed = int(float(val))
                if parsed >= 1:
                    return parsed
        except (ccxt.BaseError, AttributeError, TypeError, ValueError):
            pass
        return max(int(fallback), 1)

    def _ensure_cross_and_leverage(self, symbol: str, pos_side: str, leverage: int, full_leverage: bool) -> int:
        """Çapraz (CROSS) marjin ve hedef kaldıracı (veya FullX) ayarlar."""
        try:
            if hasattr(self.ex, "set_margin_mode"):
                self.ex.set_margin_mode("CROSS", symbol)
        except ccxt.BaseError:
            pass  # Zaten CROSS olabilir
        eff_lev = self.fetch_max_leverage(symbol, pos_side, fallback=leverage) if full_leverage else max(int(leverage), 1)
        try:
            lev_params = {"side": pos_side.upper()} if self.hedged else {}
            self.ex.set_leverage(eff_lev, symbol, params=lev_params)
        except ccxt.BaseError:
            pass
        return eff_lev

    def open_position_with_sl(
        self,
        card: SignalCard,
        meta: MarketMeta,
        cfg: ScannerConfig,
        leverage: int = 5,
        full_leverage: bool = False,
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

        # Cross marjin + kaldıraç (FullX istenirse coinin borsadaki maks kaldıracı)
        eff_lev = self._ensure_cross_and_leverage(card.symbol, card.side, leverage, full_leverage)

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

        # 3) Sabit hedefli (FIXED_TP) veya 3 kademeli (LADDER_3TP) işlemlerde TAKE_PROFIT_MARKET emirlerini doğrudan borsaya yaz
        tp_id: str | None = None
        tp_f: float | None = None
        if card.exit_mode == "LADDER_3TP" and card.take_profit is not None and card.take_profit > 0:
            mid_fb = None
            if card.tp2 is not None and card.tp2 > 0:
                raw_mid = (card.take_profit + card.tp2) / 2.0
                mid_fb = float(round_tick(Decimal(str(raw_mid)), meta.tick))
            tiers = plan_ladder_tiers(
                qty_f, fill_px, card.take_profit, card.tp2, card.tp3, meta,
                single_fallback_tp=mid_fb,
            )
            for idx_t, (t_qty, t_px, t_lbl) in enumerate(tiers, 1):
                t_px_r = float(round_tick(Decimal(str(t_px)), meta.tick))
                cid_tp = make_client_order_id(card.symbol, card.side, card.bar_close_ts, f"t{idx_t}")
                try:
                    tp_params = {
                        **self._pos_side_params(card.side, closing=True),
                        "stopPrice": t_px_r,
                        "workingType": "MARK_PRICE",
                        "clientOrderId": cid_tp,
                    }
                    tp_ord = self.ex.create_order(card.symbol, "TAKE_PROFIT_MARKET", exit_side, t_qty, None, params=tp_params)
                    if tp_id is None:
                        tp_id = str(tp_ord.get("id") or "")
                        tp_f = t_px_r
                except ccxt.BaseError:
                    pass
        elif card.take_profit is not None and card.take_profit > 0:
            tp_f = float(round_tick(Decimal(str(card.take_profit)), meta.tick))
            cid_tp = make_client_order_id(card.symbol, card.side, card.bar_close_ts, "t")
            try:
                tp_params = {
                    **self._pos_side_params(card.side, closing=True),
                    "stopPrice": tp_f,
                    "workingType": "MARK_PRICE",
                    "clientOrderId": cid_tp,
                }
                tp_ord = self.ex.create_order(card.symbol, "TAKE_PROFIT_MARKET", exit_side, qty_f, None, params=tp_params)
                tp_id = str(tp_ord.get("id") or "")
            except ccxt.BaseError:
                # SL zaten kurulu olduğu için pozisyon güvende; sonraki döngüde sync_take_profit tekrar dener
                tp_id = None

        return VstOrderResult(
            symbol=card.symbol,
            side=card.side,
            qty=qty_f,
            entry_order_id=str(e_ord.get("id") or ""),
            sl_order_id=sl_id,
            entry_price=fill_px,
            sl_price=sl_f,
            client_order_id=cid_entry,
            leverage_used=eff_lev,
            tp_order_id=tp_id,
            tp_price=tp_f,
        )

    def update_stop_loss(
        self,
        symbol: str,
        pos_side: str,
        qty: float,
        new_sl: float,
        tick: Decimal,
    ) -> str:
        """Mevcut tüm açık SL emirlerini iptal edip yeni Chandelier Trail STOP_MARKET emri koyar."""
        assert_sandbox_only(self.ex)
        sl_f = float(round_tick(Decimal(str(new_sl)), tick))
        exit_side = "sell" if pos_side == "LONG" else "buy"

        # Eski açık stop emirlerini (BingX info.type dahil) temizle
        open_orders = self.ex.fetch_open_orders(symbol)
        for o in open_orders:
            if self._is_stop_order_for_pos(o, exit_side, pos_side):
                self.ex.cancel_order(o["id"], symbol)

        # Yeni Trail SL koy
        sl_params = {
            **self._pos_side_params(pos_side, closing=True),
            "stopPrice": sl_f,
            "workingType": "MARK_PRICE",
        }
        new_ord = self.ex.create_order(symbol, "STOP_MARKET", exit_side, qty, None, params=sl_params)
        return str(new_ord.get("id") or "")

    def sync_stop_loss(
        self,
        symbol: str,
        pos_side: str,
        qty: float,
        target_sl: float,
        tick: Decimal,
    ) -> tuple[bool, float]:
        """Açık VST pozisyonda tam olarak 1 doğru SL emri olduğunu doğrular (çökme/çift SL koruması)."""
        assert_sandbox_only(self.ex)
        sl_f = float(round_tick(Decimal(str(target_sl)), tick))
        tol = float(tick) * 1.5 if tick > 0 else max(abs(sl_f) * 1e-5, 1e-8)
        exit_side = "sell" if pos_side == "LONG" else "buy"

        open_orders = self.ex.fetch_open_orders(symbol)
        matching_stops = [o for o in open_orders if self._is_stop_order_for_pos(o, exit_side, pos_side)]
        if len(matching_stops) == 1:
            cur_px = self._extract_stop_price(matching_stops[0])
            ord_amt = matching_stops[0].get("amount")
            amt_ok = (ord_amt is None) or (abs(float(ord_amt) - qty) <= max(qty * 0.02, 1e-8))
            if cur_px is not None and abs(cur_px - sl_f) <= tol and amt_ok:
                return False, cur_px

        for o in matching_stops:
            self.ex.cancel_order(o["id"], symbol)

        sl_params = {
            **self._pos_side_params(pos_side, closing=True),
            "stopPrice": sl_f,
            "workingType": "MARK_PRICE",
        }
        self.ex.create_order(symbol, "STOP_MARKET", exit_side, qty, None, params=sl_params)
        return True, sl_f

    def sync_take_profit(
        self,
        symbol: str,
        pos_side: str,
        qty: float,
        target_tp: float,
        tick: Decimal,
    ) -> tuple[bool, float]:
        """Sabit hedefli açık VST pozisyonda tam 1 doğru TAKE_PROFIT_MARKET emri olduğunu doğrular."""
        assert_sandbox_only(self.ex)
        tp_f = float(round_tick(Decimal(str(target_tp)), tick))
        tol = float(tick) * 1.5 if tick > 0 else max(abs(tp_f) * 1e-5, 1e-8)
        exit_side = "sell" if pos_side == "LONG" else "buy"

        open_orders = self.ex.fetch_open_orders(symbol)
        matching_tps = [o for o in open_orders if self._is_tp_order_for_pos(o, exit_side, pos_side)]
        if len(matching_tps) == 1:
            cur_px = self._extract_stop_price(matching_tps[0])
            if cur_px is not None and abs(cur_px - tp_f) <= tol:
                return False, cur_px

        for o in matching_tps:
            self.ex.cancel_order(o["id"], symbol)

        tp_params = {
            **self._pos_side_params(pos_side, closing=True),
            "stopPrice": tp_f,
            "workingType": "MARK_PRICE",
        }
        self.ex.create_order(symbol, "TAKE_PROFIT_MARKET", exit_side, qty, None, params=tp_params)
        return True, tp_f

    def ensure_ladder_tp_present(
        self,
        symbol: str,
        pos_side: str,
        qty: float,
        fallback_tp: float,
        tick: Decimal,
    ) -> tuple[bool, float]:
        """LADDER_3TP pozisyonda çoklu TP emirlerine dokunmaz; yalnızca hiç TP emri kalmamışsa sıradaki hedefi kurar."""
        assert_sandbox_only(self.ex)
        exit_side = "sell" if pos_side == "LONG" else "buy"
        open_orders = self.ex.fetch_open_orders(symbol)
        matching_tps = [o for o in open_orders if self._is_tp_order_for_pos(o, exit_side, pos_side)]
        if matching_tps:
            px = self._extract_stop_price(matching_tps[0])
            return False, float(px if px is not None else fallback_tp)

        tp_f = float(round_tick(Decimal(str(fallback_tp)), tick))
        tp_params = {
            **self._pos_side_params(pos_side, closing=True),
            "stopPrice": tp_f,
            "workingType": "MARK_PRICE",
        }
        self.ex.create_order(symbol, "TAKE_PROFIT_MARKET", exit_side, qty, None, params=tp_params)
        return True, tp_f

    def close_position_market(self, symbol: str, pos_side: str, qty: float) -> str:
        """TIME_STOP vb. kapanışlarda açık SL ve TP emirlerini temizleyip pozisyonu piyasa emriyle kapatır."""
        assert_sandbox_only(self.ex)
        exit_side = "sell" if pos_side.upper() == "LONG" else "buy"
        for o in self.ex.fetch_open_orders(symbol):
            if self._is_stop_order_for_pos(o, exit_side, pos_side) or self._is_tp_order_for_pos(o, exit_side, pos_side):
                self.ex.cancel_order(o["id"], symbol)
        close_params = self._pos_side_params(pos_side.upper(), closing=True)
        ord_res = self.ex.create_order(symbol, "market", exit_side, qty, None, params=close_params)
        return str(ord_res.get("id") or "")

    def fetch_live_snapshot(self) -> dict:
        """Dashboard için güncel VST bakiye, açık pozisyon ve doğrulanmış SL özeti üretir."""
        assert_sandbox_only(self.ex)
        bal = float(self.fetch_vst_balance())
        opens = self.fetch_open_positions()
        positions_out: list[dict] = []
        total_upnl = 0.0
        for sym, p in opens.items():
            side = str(p.get("side") or "").upper()
            exit_side = "sell" if side == "LONG" else "buy"
            upnl = float(p.get("unrealizedPnl") or 0.0)
            total_upnl += upnl
            sl_prices: list[float] = []
            tp_prices: list[float] = []
            try:
                for o in self.ex.fetch_open_orders(sym):
                    if self._is_stop_order_for_pos(o, exit_side, side):
                        px = self._extract_stop_price(o)
                        if px is not None:
                            sl_prices.append(px)
                    elif self._is_tp_order_for_pos(o, exit_side, side):
                        px = self._extract_stop_price(o)
                        if px is not None:
                            tp_prices.append(px)
            except ccxt.BaseError:
                pass
            positions_out.append({
                "symbol": sym,
                "side": side,
                "contracts": float(p.get("contracts") or 0.0),
                "entry_price": float(p.get("entryPrice") or 0.0),
                "leverage": float(p.get("leverage") or 0.0),
                "margin_mode": str(p.get("marginMode") or "cross"),
                "notional": float(p.get("notional") or 0.0),
                "unrealized_pnl": round(upnl, 4),
                "sl_orders": sl_prices,
                "tp_orders": tp_prices,
            })
        return {
            "balance_vst": round(bal, 4),
            "unrealized_pnl": round(total_upnl, 4),
            "equity_vst": round(bal + total_upnl, 4),
            "open_count": len(positions_out),
            "positions": positions_out,
        }
