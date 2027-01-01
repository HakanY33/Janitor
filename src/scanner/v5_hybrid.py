"""Janitor v5.1 — 30m Multi-Regime Asymmetric Engine + R-Payoff Ladder + 72h Regime Guard.

Canlı 54-işlem otopsisi, 6 aylık 2026 modern piyasa (50 coin, Q3 + Q4 2026) ve 3.5 yıllık 120-coin
sıfır-hindsight (UNSEL80 & PIT_LIQ, 2bp & 6bp 3× kayma) üzerinde doğrulanmış 5 tamamlayıcı bacak:

  1. V5_S4_FLUSH_4H_LONG : 4H Sistemik Panik Çöküşü Rebound (48s piyasa geneli >=%25 çöküş,
                           3 kademeli TP: 1.5R %50+BE / 3.0R %25 / 4.5R %25; <$4 için 2.25R)
  2. V5_TEPKI_30M_LONG   : 30m Sistemik Tepki LONG (Piyasa 72s medyan <= -%5 VE Coin 72s <= -%15
                           + 20-bar dip likidite süpürmesi & yeşil dönüş, sl <= %5.0, LADDER_3TP)
  3. V5_SWP_30M_SHORT    : 30m 20-bar Üst Likidite Süpürme Reddi (BTC 4H == BEAR + Piyasa 72s > -%3
                           + Coin 72s > -%12 dip shortlama engeli + 24s tepe kalkanı, sl <= %4.8, LADDER_3TP)
  4. V5_DON40_30M_LONG   : 30m 40-bar Momentum Kırılımı (DUAL 4H == BULL + Coin 4H ADX>=24 + Coin 72s < +%35
                           + temiz 2.5×ATR SL <= %4.8, LADDER_3TP, 36s sınır — Chandelier boğulması giderildi)
  5. V5_PB_4H_SHORT      : 4H EMA20 Ayı Pullback Reddi (DUAL 4H == BEAR + Coin 4H ADX>=22, sl <= %4.8, LADDER_3TP)

Avantajlar:
- Eşit dolar riski ($10 kasada ~0.09-0.12$): sl <= %4.8 tavanı + --max-floor-risk 1.35 ile geniş stop bozulması biter.
- Küçük kasa R beklentisi: <$4 bölünemeyen pozisyonlar 1.5R yerine 2.25R orta hedefi vurur.
- Çift varlık koruması: XAUT ve PAXG (GOLD_XAU) veya 1000PEPE/PEPE aynı anda iki kez açılmaz.
"""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import numpy as np
import pandas as pd

from src.scanner.s1_donchian import (
    MarketMeta,
    ScannerConfig,
    SignalCard,
    calc_adx,
    calc_atr,
    compute_btc_regime,
    ema,
    round_tick,
    size_position,
    sma,
)

V5_SIGNAL_KINDS = (
    "V5_S4_FLUSH_4H_LONG",
    "V5_TEPKI_30M_LONG",
    "V5_SWP_30M_SHORT",
    "V5_DON40_30M_LONG",
    "V5_PB_4H_SHORT",
)


def canonical_underlying(symbol: str) -> str:
    """Aynı dayanak varlığın çift sarmalayıcılarını (XAUT/PAXG -> GOLD_XAU, 1000PEPE -> PEPE) tekilleştirir."""
    base = symbol.split("/", 1)[0].upper().strip()
    if base.endswith("USDT"):
        base = base[:-4]
    if base in ("XAUT", "PAXG", "GOLD", "XAU"):
        return "GOLD_XAU"
    for prefix in ("1000000", "10000", "1000"):
        if base.startswith(prefix) and len(base) > len(prefix):
            return base[len(prefix):]
    return base


def compute_market_72h_median(
    frames: dict[str, pd.DataFrame],
    tf: str = "30min",
    min_symbols: int = 15,
) -> tuple[float, int]:
    """Taranan evrendeki coinlerin nedensel son 72 saatlik medyan getirisini hesaplar (sıfır look-ahead)."""
    bars_72h = 144 if tf in ("30m", "30min") else 72
    rets: list[float] = []
    for df in frames.values():
        if df is None or len(df) <= bars_72h:
            continue
        c = df["close"].to_numpy(dtype=float)
        c_now, c_prev = float(c[-1]), float(c[-1 - bars_72h])
        if c_prev > 0 and (not math.isnan(c_now)) and (not math.isnan(c_prev)):
            rets.append(c_now / c_prev - 1.0)
    if len(rets) < min_symbols:
        return 0.0, len(rets)
    return float(np.median(np.array(rets, dtype=float))), len(rets)


def resample_complete_4h_from_tf(df: pd.DataFrame, tf: str = "30min") -> pd.DataFrame:
    """Kapanmış `tf` (`30min` veya `1h`) mumlarından YALNIZCA tam dolmuş 4H mumlarını üretir."""
    if df is None or df.empty:
        return pd.DataFrame(columns=["ts", "open", "high", "low", "close", "volume"])
    tf_td = pd.Timedelta(tf)
    bars_per_4h = max(int(pd.Timedelta("4h") // tf_td), 1)
    if len(df) < bars_per_4h:
        return pd.DataFrame(columns=["ts", "open", "high", "low", "close", "volume"])
    idx_df = df.set_index("ts")
    d4 = idx_df.resample("4h", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    )
    cnt = idx_df["close"].resample("4h", label="left", closed="left").count()
    return d4[cnt == bars_per_4h].dropna().reset_index()


def compute_v5_flush_breadth(
    frames: dict[str, pd.DataFrame],
    tf: str = "30min",
    min_symbols: int = 20,
    drop_48h_thresh: float = -0.15,
) -> tuple[float, int]:
    """Son tam kapanmış 4H mumunda son 48 saatte <= -%15 düşen coin oranını (breadth) hesaplar."""
    flushed = 0
    valid = 0
    for df in frames.values():
        d4 = resample_complete_4h_from_tf(df, tf=tf)
        if len(d4) < 14:
            continue
        c4 = d4["close"].to_numpy(dtype=float)
        c_now, c_prev = float(c4[-1]), float(c4[-13])
        if c_prev <= 0 or math.isnan(c_now) or math.isnan(c_prev):
            continue
        valid += 1
        if (c_now / c_prev - 1.0) <= drop_48h_thresh:
            flushed += 1
    if valid < min_symbols:
        return 0.0, valid
    return flushed / valid, valid


def apply_24h_stop_shield(
    side: str,
    raw_sl: float,
    atr_val: float,
    hi_24h: float,
    lo_24h: float,
    proximity_atr: float = 1.0,
    buffer_atr: float = 0.25,
) -> tuple[float, bool]:
    """Stop son 24 saatin tepe/dibine yakınsa (<=1.0×ATR) onun arkasına (+0.25×ATR) iter."""
    if side == "SHORT" and not math.isnan(hi_24h):
        if raw_sl <= hi_24h and (hi_24h - raw_sl) <= proximity_atr * atr_val:
            return hi_24h + buffer_atr * atr_val, True
    elif side == "LONG" and not math.isnan(lo_24h):
        if raw_sl >= lo_24h and (raw_sl - lo_24h) <= proximity_atr * atr_val:
            return lo_24h - buffer_atr * atr_val, True
    return raw_sl, False


def _make_v5_card(
    *,
    symbol: str,
    side: str,
    kind: str,
    bar_close_ts: str,
    raw_entry: float,
    raw_sl: float,
    breakout_level: float,
    atr_val: float,
    vol_ratio: float,
    funding_rate: float | None,
    regime_label: str,
    meta: MarketMeta,
    cfg: ScannerConfig,
    why_tr: str,
    exit_mode: str,
    trail_mult_override: float = 0.0,
    max_hold_hours: int = 0,
) -> SignalCard:
    ent_r = float(round_tick(Decimal(str(raw_entry)), meta.tick))
    sl_r = float(round_tick(Decimal(str(raw_sl)), meta.tick))
    rd = abs(ent_r - sl_r)
    d_sign = 1.0 if side == "LONG" else -1.0

    tp1_r = tp2_r = tp3_r = None
    if exit_mode == "LADDER_3TP" and rd > 0:
        tp1_r = float(round_tick(Decimal(str(ent_r + d_sign * 1.5 * rd)), meta.tick))
        tp2_r = float(round_tick(Decimal(str(ent_r + d_sign * 3.0 * rd)), meta.tick))
        tp3_r = float(round_tick(Decimal(str(ent_r + d_sign * 4.5 * rd)), meta.tick))
    elif exit_mode == "FIXED_TP" and rd > 0:
        tp1_r = float(round_tick(Decimal(str(ent_r + d_sign * 2.0 * rd)), meta.tick))

    stop_pct = (rd / ent_r * 100.0) if ent_r > 0 else 0.0
    qty, notional, risk_usd, margin, ok = size_position(ent_r, sl_r, meta, cfg)
    return SignalCard(
        symbol=symbol,
        side=side,
        kind=kind,
        bar_close_ts=bar_close_ts,
        entry=ent_r,
        initial_sl=sl_r,
        stop_pct=round(stop_pct, 2),
        breakout_level=round(breakout_level, 8),
        atr=round(atr_val, 8),
        vol_ratio=round(vol_ratio, 2),
        funding_rate=round(funding_rate * 100.0, 4) if funding_rate is not None else None,
        regime_label=regime_label,
        risk_usd=round(float(risk_usd), 2),
        qty=float(qty),
        notional=round(float(notional), 2),
        margin_at_max_lev=round(float(margin), 2),
        min_order_ok=ok,
        dist_to_breakout_pct=0.0,
        why_tr=why_tr,
        take_profit=tp1_r,
        tp2=tp2_r,
        tp3=tp3_r,
        exit_mode=exit_mode,
        trail_mult_override=trail_mult_override,
        max_hold_hours=max_hold_hours,
    )


def evaluate_v5_symbol(
    symbol: str,
    df_tf: pd.DataFrame,
    btc_4h: pd.DataFrame | None,
    meta: MarketMeta,
    cfg: ScannerConfig,
    *,
    market_flush_breadth: float = 0.0,
    market_72h_median: float = 0.0,
    funding_rates: list[float] | None = None,
) -> tuple[list[SignalCard], SignalCard | None]:
    """Janitor v5.1 30m (+ tam 4H sınırlarında 4H bacakları) R-optimize sinyal değerlendiricisi."""
    if df_tf is None or len(df_tf) < 90:
        return [], None

    tf_str = cfg.timeframe if cfg.timeframe in ("30m", "30min", "1h") else "30min"
    tf_pd = "30min" if tf_str in ("30m", "30min") else "1h"
    tf_td = pd.Timedelta(tf_pd)
    bars_24h = 48 if tf_pd == "30min" else 24
    bars_72h = 144 if tf_pd == "30min" else 72
    don_len_fast = 40 if tf_pd == "30min" else 60

    o = df_tf["open"].to_numpy(dtype=float)
    h = df_tf["high"].to_numpy(dtype=float)
    l = df_tf["low"].to_numpy(dtype=float)
    c = df_tf["close"].to_numpy(dtype=float)
    v = df_tf["volume"].to_numpy(dtype=float)
    ts = df_tf["ts"]

    last_close_dt = pd.Timestamp(ts.iloc[-1]) + tf_td
    bar_close_iso = last_close_dt.isoformat()

    btc_state, _, _ = compute_btc_regime(btc_4h, cfg.regime_len)
    last_fund = float(funding_rates[-1]) if funding_rates else None

    d4 = resample_complete_4h_from_tf(df_tf, tf=tf_pd)
    fresh_4h = False
    own_4h_state = "UNKNOWN"
    own_adx4 = float("nan")

    if len(d4) >= cfg.regime_len + 2:
        last_4h_close_dt = pd.Timestamp(d4["ts"].iloc[-1]) + pd.Timedelta("4h")
        fresh_4h = last_4h_close_dt == last_close_dt
        c4_all = d4["close"].to_numpy(dtype=float)
        e4_50 = ema(c4_all, cfg.regime_len)
        if not math.isnan(e4_50[-1]):
            own_4h_state = "BULL" if float(c4_all[-1]) > float(e4_50[-1]) else "BEAR"
        adx4_arr = calc_adx(
            d4["high"].to_numpy(dtype=float),
            d4["low"].to_numpy(dtype=float),
            c4_all,
            cfg.atr_len,
        )
        own_adx4 = float(adx4_arr[-1])
    elif not d4.empty:
        last_4h_close_dt = pd.Timestamp(d4["ts"].iloc[-1]) + pd.Timedelta("4h")
        fresh_4h = last_4h_close_dt == last_close_dt

    signals: list[SignalCard] = []
    watchlist: SignalCard | None = None

    # ── 1) TAM 4H KAPANIŞ BACAKLARI (S4 Sistemik Panik LONG & 4H EMA20 Pullback SHORT) ──
    if fresh_4h and len(d4) >= 20:
        o4 = d4["open"].to_numpy(dtype=float)
        h4 = d4["high"].to_numpy(dtype=float)
        l4 = d4["low"].to_numpy(dtype=float)
        c4 = d4["close"].to_numpy(dtype=float)
        v4 = d4["volume"].to_numpy(dtype=float)
        a4 = calc_atr(h4, l4, c4, cfg.atr_len)
        v4_sma = sma(v4, 20)
        vr4 = float(v4[-1] / v4_sma[-1]) if (not math.isnan(v4_sma[-1]) and v4_sma[-1] > 0) else 1.0
        last_c4, last_a4 = float(c4[-1]), float(a4[-1])

        # A) V5_S4_FLUSH_4H_LONG (PF 2.25 — Piyasa geneli >=%25 panik çöküşü rebound)
        if (
            market_flush_breadth >= 0.25
            and not math.isnan(last_a4)
            and last_a4 > 0
            and len(c4) >= 8
            and c4[-7] > 0
        ):
            ret24 = last_c4 / float(c4[-7]) - 1.0
            rng4 = max(float(h4[-1] - l4[-1]), 1e-12)
            dn_w4 = min(float(o4[-1]), last_c4) - float(l4[-1])
            if ret24 <= -0.15 and ((last_c4 > float(o4[-1])) or (dn_w4 >= 0.35 * rng4)):
                raw_sl = min(float(l4[-1]), float(l4[-2])) - 0.5 * last_a4
                rd = last_c4 - raw_sl
                if rd > 0 and 0.015 <= (rd / last_c4) <= 0.20:
                    why = (
                        f"v5.0 S4 Sistemik Panik LONG: Piyasa 48s çöküş yaygınlığı %{market_flush_breadth*100:.0f} · "
                        f"Coin 24s {ret24*100:+.1f}% sonrası 4H dönüş mumu. "
                        f"Kademeli TP (1.5R %50+BE / 3R %25 / 4.5R %25), 48s sınır."
                    )
                    signals.append(_make_v5_card(
                        symbol=symbol, side="LONG", kind="V5_S4_FLUSH_4H_LONG",
                        bar_close_ts=bar_close_iso, raw_entry=last_c4, raw_sl=raw_sl,
                        breakout_level=float(l4[-1]), atr_val=last_a4, vol_ratio=vr4,
                        funding_rate=last_fund, regime_label=f"Sistemik Panik (Breadth %{market_flush_breadth*100:.0f})",
                        meta=meta, cfg=cfg, why_tr=why, exit_mode="LADDER_3TP", max_hold_hours=48,
                    ))

        # B) V5_PB_4H_SHORT (4H EMA20 Ayı Pullback Reddi)
        if not signals and len(d4) >= 65 and not math.isnan(last_a4) and last_a4 > 0:
            a4_sma = sma(a4, 50)
            e4_20 = ema(c4, 20)
            if (
                btc_state == "BEAR"
                and own_4h_state == "BEAR"
                and (not math.isnan(a4_sma[-1]))
                and last_a4 >= float(a4_sma[-1])
                and (not math.isnan(own_adx4))
                and own_adx4 >= 22.0
                and (not math.isnan(e4_20[-1]))
                and float(h4[-1]) >= float(e4_20[-1])
                and last_c4 < float(e4_20[-1])
                and last_c4 < float(o4[-1])
            ):
                raw_sl = max(float(h4[-1]), float(h4[-2])) + 0.5 * last_a4
                rd = raw_sl - last_c4
                if (1.2 * last_a4 <= rd <= 4.5 * last_a4) and (0.01 <= (rd / last_c4) <= 0.048):
                    reg_lbl = f"Çift 4H EMA{cfg.regime_len}: BEAR · 4H ADX={own_adx4:.1f}"
                    why = (
                        f"v5.1 4H EMA20 Ayı Pullback Reddi SHORT (EMA20={float(e4_20[-1]):.6g}) · {reg_lbl}. "
                        f"Kademeli TP (1.5R %50+BE / 3R %25 / 4.5R %25; <$4 için 2.25R)."
                    )
                    signals.append(_make_v5_card(
                        symbol=symbol, side="SHORT", kind="V5_PB_4H_SHORT",
                        bar_close_ts=bar_close_iso, raw_entry=last_c4, raw_sl=raw_sl,
                        breakout_level=float(e4_20[-1]), atr_val=last_a4, vol_ratio=vr4,
                        funding_rate=last_fund, regime_label=reg_lbl,
                        meta=meta, cfg=cfg, why_tr=why, exit_mode="LADDER_3TP",
                        max_hold_hours=48,
                    ))

    # ── 2) HIZLI 30M BACAKLARI (Her 30 dakikada taranır!) ────────────────────
    a = calc_atr(h, l, c, cfg.atr_len)
    a_sma = sma(a, 50)
    v_sma = sma(v, 20)
    last_c, last_a = float(c[-1]), float(a[-1])
    if math.isnan(last_a) or last_a <= 0 or math.isnan(a_sma[-1]):
        return signals, watchlist

    vol_exp = last_a >= float(a_sma[-1])
    vr = float(v[-1] / v_sma[-1]) if (not math.isnan(v_sma[-1]) and v_sma[-1] > 0) else 1.0
    hi_24h = float(np.max(h[-1 - bars_24h : -1])) if len(h) > bars_24h + 1 else float("nan")
    lo_24h = float(np.min(l[-1 - bars_24h : -1])) if len(l) > bars_24h + 1 else float("nan")
    coin_72h_ret: float | None = None
    if len(c) > bars_72h and float(c[-1 - bars_72h]) > 0:
        coin_72h_ret = last_c / float(c[-1 - bars_72h]) - 1.0
    tf_lbl = "30M" if tf_pd == "30min" else "1H"

    # C0) V5_TEPKI_30M_LONG — Piyasa geneli düşüşteyken (72s medyan <= -%5) coin >=%15 düşmüş + 20-bar dip sweep yeşil dönüş!
    if (
        not signals
        and vol_exp
        and market_72h_median <= -0.05
        and coin_72h_ret is not None
        and coin_72h_ret <= -0.15
    ):
        lo20 = float(np.min(l[-21:-1]))
        if float(l[-1]) < lo20 and last_c > lo20 and last_c > float(o[-1]):
            raw_sl = float(l[-1]) - 0.40 * last_a
            rd = last_c - raw_sl
            if (1.2 * last_a <= rd <= 5.0 * last_a) and (0.012 <= (rd / last_c) <= 0.050):
                why = (
                    f"v5.1 {tf_lbl} Sistemik Tepki LONG (Piyasa 72s medyan {market_72h_median*100:+.1f}% · "
                    f"Coin 72s {coin_72h_ret*100:+.1f}% + 20-bar dip {lo20:.6g} likidite süpürme & yeşil kapanış) · "
                    f"Hacim {vr:.2f}×. Kademeli TP (1.5R %50+BE / 3R / 4.5R; <$4 için 2.25R)."
                )
                signals.append(_make_v5_card(
                    symbol=symbol, side="LONG", kind="V5_TEPKI_30M_LONG",
                    bar_close_ts=bar_close_iso, raw_entry=last_c, raw_sl=raw_sl,
                    breakout_level=lo20, atr_val=last_a, vol_ratio=vr,
                    funding_rate=last_fund, regime_label=f"Sistemik Tepki (Piyasa 72s {market_72h_median*100:+.1f}%)",
                    meta=meta, cfg=cfg, why_tr=why, exit_mode="LADDER_3TP", max_hold_hours=48,
                ))

    # C) V5_SWP_30M_SHORT — BTC 4H BEAR + piyasa aşırı satımda değil (72s > -%3) + coin çökmemiş (72s > -%12) + sl<=%4.8!
    not_oversold_short = (market_72h_median > -0.03) and (coin_72h_ret is None or coin_72h_ret > -0.12)
    if not signals and btc_state == "BEAR" and vol_exp and not_oversold_short:
        hi20 = float(np.max(h[-21:-1]))
        if float(h[-1]) > hi20 and last_c < hi20 and last_c < float(o[-1]):
            base_sl = float(h[-1]) + 0.35 * last_a
            shield_sl, shielded = apply_24h_stop_shield("SHORT", base_sl, last_a, hi_24h, lo_24h)
            rd = shield_sl - last_c
            if (1.5 * last_a <= rd <= 5.0 * last_a) and (0.01 <= (rd / last_c) <= 0.048):
                sh_txt = f" · 24s Tepe Kalkanı ({hi_24h:.6g} arkası)" if shielded else ""
                why = (
                    f"v5.1 {tf_lbl} Üst Likidite Süpürme Reddi SHORT (20-bar tepe {hi20:.6g} üstü fitil + kırmızı dönüş){sh_txt} · "
                    f"BTC 4H EMA{cfg.regime_len}: BEAR · Piyasa 72s {market_72h_median*100:+.1f}% · Hacim {vr:.2f}×. "
                    f"TP1 1.5R (%50+BE) · TP2 3.0R (%25) · TP3 4.5R (%25) (<$4 için 2.25R)."
                )
                signals.append(_make_v5_card(
                    symbol=symbol, side="SHORT", kind="V5_SWP_30M_SHORT",
                    bar_close_ts=bar_close_iso, raw_entry=last_c, raw_sl=shield_sl,
                    breakout_level=hi20, atr_val=last_a, vol_ratio=vr,
                    funding_rate=last_fund, regime_label=f"BTC 4H EMA{cfg.regime_len}: BEAR",
                    meta=meta, cfg=cfg, why_tr=why, exit_mode="LADDER_3TP", max_hold_hours=48,
                ))

    # D) V5_DON40_30M_LONG — DUAL 4H BULL + 4H ADX>=24, TEMİZ 2.5×ATR SL (24s dip şişirmesi yok, sl<=%4.8) + Kademeli TP!
    not_overbought_long = (coin_72h_ret is None) or (coin_72h_ret < 0.35)
    if (
        not signals
        and btc_state == "BULL"
        and own_4h_state == "BULL"
        and (not math.isnan(own_adx4))
        and own_adx4 >= 24.0
        and vol_exp
        and vr >= 1.2
        and not_overbought_long
        and len(h) > don_len_fast + 2
    ):
        hi_don = float(np.max(h[-1 - don_len_fast : -1]))
        ext_atr = abs(last_c - hi_don) / last_a
        if last_c > hi_don and ext_atr <= 1.25:
            clean_sl = last_c - 2.5 * last_a
            rd = last_c - clean_sl
            if rd > 0 and (0.01 <= (rd / last_c) <= 0.048):
                reg_lbl = f"Çift 4H EMA{cfg.regime_len}: BULL · 4H ADX={own_adx4:.1f}"
                why = (
                    f"v5.1 {tf_lbl} Donchian{don_len_fast} Momentum Kırılımı LONG ({hi_don:.6g} üstü kapanış) · "
                    f"{reg_lbl} · Hacim {vr:.2f}× · Temiz 2.5×ATR SL (<=%4.8). "
                    f"Kademeli TP (1.5R %50+BE / 3R %25 / 4.5R %25; <$4 için 2.25R)."
                )
                signals.append(_make_v5_card(
                    symbol=symbol, side="LONG", kind="V5_DON40_30M_LONG",
                    bar_close_ts=bar_close_iso, raw_entry=last_c, raw_sl=clean_sl,
                    breakout_level=hi_don, atr_val=last_a, vol_ratio=vr,
                    funding_rate=last_fund, regime_label=reg_lbl,
                    meta=meta, cfg=cfg, why_tr=why, exit_mode="LADDER_3TP",
                    max_hold_hours=36,
                ))

    # Pusuda bekleyenler (Watchlist)
    if not signals and last_c > 0 and len(h) > don_len_fast + 2:
        if btc_state == "BULL" and own_4h_state == "BULL":
            hi_don = float(np.max(h[-1 - don_len_fast : -1]))
            dist_hi = (hi_don - last_c) / last_c * 100.0
            if 0.0 < dist_hi <= cfg.near_pct:
                watchlist = _make_v5_card(
                    symbol=symbol, side="LONG", kind="NEAR_BREAKOUT",
                    bar_close_ts=bar_close_iso, raw_entry=last_c, raw_sl=last_c - 2.5 * last_a,
                    breakout_level=hi_don, atr_val=last_a, vol_ratio=vr,
                    funding_rate=last_fund, regime_label="Çift 4H BULL",
                    meta=meta, cfg=cfg, why_tr=f"{tf_lbl} zirvesine %{dist_hi:.2f} kaldı.",
                    exit_mode="TRAIL_1H",
                )
                watchlist.dist_to_breakout_pct = round(dist_hi, 2)
        elif btc_state == "BEAR":
            hi20 = float(np.max(h[-21:-1]))
            dist_sw = (hi20 - last_c) / last_c * 100.0
            if 0.0 < dist_sw <= cfg.near_pct:
                watchlist = _make_v5_card(
                    symbol=symbol, side="SHORT", kind="NEAR_BREAKOUT",
                    bar_close_ts=bar_close_iso, raw_entry=last_c, raw_sl=hi20 + 0.35 * last_a,
                    breakout_level=hi20, atr_val=last_a, vol_ratio=vr,
                    funding_rate=last_fund, regime_label="BTC 4H BEAR (Likidite Pususu)",
                    meta=meta, cfg=cfg, why_tr=f"20-bar tepe likiditesine ({hi20:.6g}) %{dist_sw:.2f} kaldı.",
                    exit_mode="LADDER_3TP",
                )
                watchlist.dist_to_breakout_pct = round(dist_sw, 2)

    return signals, watchlist


def compute_leg_validator_stats(closed_trades: list, now_utc: datetime | None = None) -> list[dict]:
    """Kapanan işlemlerden her (kind, side) bacağı için 14g / 30g / 90g canlı 'Doğrulayıcı' özeti üretir."""
    now = now_utc or datetime.now(timezone.utc)
    c14 = now - timedelta(days=14)
    c30 = now - timedelta(days=30)
    c90 = now - timedelta(days=90)

    by_leg: dict[tuple[str, str], list[tuple[datetime, float]]] = defaultdict(list)
    for t in closed_trades:
        try:
            dt = datetime.fromisoformat(str(t.exit_ts).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        except Exception:
            dt = now
        by_leg[(str(t.kind), str(t.side))].append((dt, float(t.net_r)))

    rows: list[dict] = []
    for (kind, side), items in sorted(by_leg.items()):
        r14 = [r for dt, r in items if dt >= c14]
        r30 = [r for dt, r in items if dt >= c30]
        r90 = [r for dt, r in items if dt >= c90]
        all_r = [r for _, r in items]
        wr = (sum(1 for r in all_r if r > 0) / len(all_r) * 100.0) if all_r else 0.0
        rows.append({
            "kind": kind,
            "side": side,
            "count": len(all_r),
            "win_rate_pct": round(wr, 1),
            "total_r": round(sum(all_r), 2),
            "exp_14d": round(sum(r14) / len(r14), 3) if r14 else 0.0,
            "exp_30d": round(sum(r30) / len(r30), 3) if r30 else 0.0,
            "exp_90d": round(sum(r90) / len(r90), 3) if r90 else 0.0,
        })
    return rows
