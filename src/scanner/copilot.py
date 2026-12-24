"""Deterministik Manuel Pozisyon Danışmanı (Salt-Okuma Copilot — CLAUDE.md #1, #3, #9).

Kullanıcının BingX hesabında bot dışında manuel açtığı pozisyonları otomatik fark eder,
Janitor v3.0 göstergeleriyle (Çift 4H EMA50, 4H ADX(14), ATR(14), Chandelier Trail) analiz
ederek Telegram üzerinden salt-okuma **TUT / DİKKAT / ÇIKIŞ DÜŞÜN** + önerilen SL/TP
bildirimi gönderir.

KESİN KURAL:
- Borsaya hiçbir emir/iptal/SL değişikliği GÖNDERMEZ (tamamen salt-okuma danışman).
- Yalnızca kapanmış 1H/4H mumları kullanır (sıfır look-ahead).
- Anti-spam: Durum dosyasında (`copilot_state.json`) yalnızca yeni manuel pozisyon,
  karar değişikliği veya anlamlı SL sıkılaşması (>=%0.3) olduğunda bildirim üretir.
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path

import pandas as pd

from src.scanner.notify import tradingview_url
from src.scanner.s1_donchian import (
    calc_adx,
    calc_atr,
    compute_btc_regime,
    ema,
    round_tick,
)


@dataclass(frozen=True)
class ManualAdvice:
    symbol: str
    side: str                   # "LONG" | "SHORT"
    entry_price: float
    last_close: float
    unrealized_pnl: float
    notional: float
    exchange_sl: float | None
    suggested_sl: float
    tp1_ref: float
    tp2_ref: float
    btc_4h: str
    own_4h: str
    own_adx4: float
    verdict: str                # "HOLD" | "TIGHTEN" | "EXIT"
    verdict_tr: str
    reasons: list[str]

    def to_dict(self) -> dict:
        return asdict(self)


def _complete_4h(df_1h: pd.DataFrame) -> pd.DataFrame:
    d4 = df_1h.set_index("ts").resample("4h", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}
    )
    cnt = df_1h.set_index("ts")["close"].resample("4h", label="left", closed="left").count()
    return d4[cnt == 4].dropna()


def evaluate_manual_position(
    symbol: str,
    side: str,
    entry_price: float,
    notional: float,
    unrealized_pnl: float,
    exchange_sl: float | None,
    df_1h: pd.DataFrame,
    btc_4h: pd.DataFrame,
    tick: Decimal = Decimal("0"),
    regime_len: int = 50,
    atr_len: int = 14,
) -> ManualAdvice | None:
    """Kapanmış 1H ve 4H mumlarıyla tek bir manuel pozisyon için deterministik tavsiye üretir."""
    if df_1h is None or len(df_1h) < atr_len + 10 or entry_price <= 0:
        return None

    side_u = side.upper()
    if side_u not in ("LONG", "SHORT"):
        return None
    d_sign = 1.0 if side_u == "LONG" else -1.0

    h = df_1h["high"].to_numpy(dtype=float)
    l = df_1h["low"].to_numpy(dtype=float)
    c = df_1h["close"].to_numpy(dtype=float)
    a = calc_atr(h, l, c, atr_len)
    last_c = float(c[-1])
    last_a = float(a[-1])
    if math.isnan(last_a) or last_a <= 0:
        return None

    btc_state, _, _ = compute_btc_regime(btc_4h, regime_len)
    d4 = _complete_4h(df_1h)
    own_state = "UNKNOWN"
    own_adx4 = float("nan")
    if len(d4) >= regime_len + 1:
        c4 = d4["close"].to_numpy(dtype=float)
        e4 = ema(c4, regime_len)
        if not math.isnan(e4[-1]):
            own_state = "BULL" if c4[-1] > e4[-1] else "BEAR"
    if len(d4) >= 2 * atr_len + 2:
        adx_arr = calc_adx(
            d4["high"].to_numpy(dtype=float),
            d4["low"].to_numpy(dtype=float),
            d4["close"].to_numpy(dtype=float),
            atr_len,
        )
        own_adx4 = float(adx_arr[-1])

    # Yapısal stop & Chandelier Trail referans seviyesi (son 24 saatlik zirve/dipten 3.5×ATR veya girişten 2.5×ATR)
    recent_ext = float(df_1h["high"].tail(24).max()) if side_u == "LONG" else float(df_1h["low"].tail(24).min())
    struct_sl = entry_price - d_sign * 2.5 * last_a
    trail_sl = recent_ext - d_sign * 3.5 * last_a
    if side_u == "LONG":
        raw_sl = max(struct_sl, trail_sl)
        # Fiyat zaten önerilen SL'nin altındaysa kırılım uyarısı için struct_sl'i referans tut
        if last_c <= raw_sl:
            raw_sl = min(raw_sl, entry_price - 2.5 * last_a)
    else:
        raw_sl = min(struct_sl, trail_sl)
        if last_c >= raw_sl:
            raw_sl = max(raw_sl, entry_price + 2.5 * last_a)

    risk_dist = max(abs(entry_price - struct_sl), last_a)
    tp1_raw = entry_price + d_sign * 2.0 * risk_dist
    tp2_raw = entry_price + d_sign * 3.5 * risk_dist

    def _rt(val: float) -> float:
        return float(round_tick(Decimal(str(val)), tick)) if tick > 0 else round(val, 6)

    sug_sl = _rt(raw_sl)
    tp1_ref = _rt(tp1_raw)
    tp2_ref = _rt(tp2_raw)

    # Deterministik karar ağacı (CLAUDE.md #1)
    want = "BULL" if side_u == "LONG" else "BEAR"
    btc_ok = btc_state == want
    own_ok = own_state == want
    btc_against = btc_state in ("BULL", "BEAR") and not btc_ok
    own_against = own_state in ("BULL", "BEAR") and not own_ok
    cur_r = d_sign * (last_c - entry_price) / risk_dist
    sl_broken = (last_c <= struct_sl) if side_u == "LONG" else (last_c >= struct_sl)

    reasons: list[str] = []
    if btc_ok and own_ok:
        reasons.append(f"Çift 4H EMA50 ({btc_state}) pozisyon yönünü destekliyor.")
    elif btc_against and own_against:
        reasons.append(f"Hem BTC 4H ({btc_state}) hem Coin 4H ({own_state}) pozisyona TERS!")
    else:
        reasons.append(f"4H akış karışık: BTC={btc_state}, Coin={own_state}.")

    if not math.isnan(own_adx4):
        if own_adx4 >= 24.0:
            reasons.append(f"4H ADX={own_adx4:.1f} (güçlü yönlü trend).")
        elif own_adx4 < 20.0:
            reasons.append(f"4H ADX={own_adx4:.1f} (zayıf/yatay testere uyarısı).")
        else:
            reasons.append(f"4H ADX={own_adx4:.1f} (orta trend gücü).")

    if exchange_sl is None:
        reasons.append(f"Borsada açık SL emri YOK — önerilen koruyucu stop: {sug_sl}.")
    else:
        can_tighten = (sug_sl > exchange_sl * 1.003) if side_u == "LONG" else (sug_sl < exchange_sl * 0.997)
        if can_tighten:
            reasons.append(f"Mevcut SL ({exchange_sl}) → {sug_sl} seviyesine sıkılaştırılabilir.")
        else:
            reasons.append(f"Mevcut borsa SL'si ({exchange_sl}) yapısal sınır içinde.")

    if sl_broken:
        reasons.append(f"Kapanış ({last_c}) yapısal 2.5×ATR stopun ({_rt(struct_sl)}) ötesinde.")

    if (btc_against and own_against) or sl_broken:
        verdict, verdict_tr = "EXIT", "🔴 ÇIKIŞ DÜŞÜN (Ters Akış / Yapı Kırıldı)"
    elif exchange_sl is None or btc_against or own_against or (not math.isnan(own_adx4) and own_adx4 < 20.0) or cur_r >= 1.5:
        verdict, verdict_tr = "TIGHTEN", "🟡 DİKKAT / SL SIKILAŞTIR"
    else:
        verdict, verdict_tr = "HOLD", "🟢 TUT / DEVAM (Trend Uyumlu)"

    return ManualAdvice(
        symbol=symbol,
        side=side_u,
        entry_price=round(entry_price, 8),
        last_close=round(last_c, 8),
        unrealized_pnl=round(unrealized_pnl, 4),
        notional=round(notional, 2),
        exchange_sl=exchange_sl,
        suggested_sl=sug_sl,
        tp1_ref=tp1_ref,
        tp2_ref=tp2_ref,
        btc_4h=btc_state,
        own_4h=own_state,
        own_adx4=round(own_adx4, 1) if not math.isnan(own_adx4) else 0.0,
        verdict=verdict,
        verdict_tr=verdict_tr,
        reasons=reasons,
    )


def format_manual_advice_card(adv: ManualAdvice) -> str:
    """Manuel BingX pozisyonu için Telegram salt-okuma danışman kartı."""
    base = adv.symbol.split("/", 1)[0].upper()
    tv = tradingview_url(adv.symbol, interval="60")
    cur_sl_txt = f"`{adv.exchange_sl}`" if adv.exchange_sl is not None else "YOK ⚠️"
    adx_txt = f"`{adv.own_adx4:.1f}`" if adv.own_adx4 > 0 else "—"
    bullets = "\n".join(f"• {r}" for r in adv.reasons)
    return (
        f"🧭 *JANITOR DANIŞMAN | MANUEL {adv.side}*\n"
        f"*{base}USDT* · BingX VST · Salt-Okuma Öneri\n"
        f"Karar: *{adv.verdict_tr}*\n\n"
        f"📍 Giriş: `{adv.entry_price}` | Son 1H: `{adv.last_close}`\n"
        f"💵 Anlık PnL: `{adv.unrealized_pnl:+.2f} VST` (Kontrat ~`${adv.notional:.1f}`)\n"
        f"🛑 Borsa SL: {cur_sl_txt} → Önerilen SL: `{adv.suggested_sl}`\n"
        f"🎯 Referans TP1 (+2R): `{adv.tp1_ref}` | TP2 (+3.5R / Trail): `{adv.tp2_ref}`\n"
        f"📊 4H Akış: BTC=`{adv.btc_4h}` · Coin=`{adv.own_4h}` · ADX={adx_txt}\n\n"
        f"*Analiz:*\n{bullets}\n\n"
        f"[TradingView Grafiği]({tv})\n"
        f"_Bot manuel işlemine emir atmaz; sadece analiz önerisidir._"
    )


def should_notify_manual(adv: ManualAdvice, state: dict) -> bool:
    """Anti-spam: yeni manuel işlem, karar değişikliği veya >=%0.3 SL iyileşmesinde bildir."""
    prev = state.get(adv.symbol)
    if prev is None or prev.get("side") != adv.side:
        return True
    if prev.get("verdict") != adv.verdict:
        return True
    prev_sl = prev.get("suggested_sl")
    if isinstance(prev_sl, (int, float)) and prev_sl > 0:
        improved = (adv.suggested_sl > prev_sl * 1.003) if adv.side == "LONG" else (adv.suggested_sl < prev_sl * 0.997)
        if improved:
            return True
    return False


def load_copilot_state(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_copilot_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
