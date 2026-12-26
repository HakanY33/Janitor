"""Janitor v4.0 Asymmetric Structural Engine (3.5-Yıl Sıfır-Hindsight Doğrulanmış).

Kripto vadeli piyasasındaki yapısal LONG/SHORT asimetrisine göre tasarlanmış 4 bağımsız bacak:
  1. V4_S4_FLUSH_4H_LONG : 4H Sistemik Panik Çöküşü Rebound (piyasa geneli >=%25 çöküş, sabit 2.0R TP, 48s)
  2. V4_SWP_1H_SHORT     : 1H 20-bar Üst Likidite Süpürme Reddi (BTC 4H BEAR, sabit 2.0R TP, 48s)
  3. V4_DON20_4H_LONG    : 4H 20-bar Momentum Kırılımı (DUAL 4H BULL, 3.0×4H ATR Chandelier Trail, 72s ölü-işlem kesici)
  4. V4_PB_4H_SHORT      : 4H EMA20 Ayı Pullback Reddi (DUAL 4H BEAR + ADX4>=22, 3.0×4H ATR Chandelier Trail)

Kurallar (CLAUDE.md):
- Sıfır look-ahead (#3): yalnızca kapanmış 1H ve tam kapanmış (4×1H) 4H mumlarını kullanır.
- Para ve lot hesabı Decimal (#4), ham OHLCV float64.
- Borsa hassasiyetleri (`tick`, `step`, `min_qty`, `min_cost`) dışarıdan gelir (#5).
- Tamamen saf ve ağ çağrısızdır (çevrimdışı deterministik test edilebilir).
"""
from __future__ import annotations

import math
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

V4_SIGNAL_KINDS = (
    "V4_S4_FLUSH_4H_LONG",
    "V4_SWP_1H_SHORT",
    "V4_DON20_4H_LONG",
    "V4_PB_4H_SHORT",
)


def resample_complete_4h(df_1h: pd.DataFrame) -> pd.DataFrame:
    """Kapanmış 1H mumlarından YALNIZCA 4 mumu tam dolmuş 4H mumlarını üretir (look-ahead yok)."""
    if df_1h is None or df_1h.empty or len(df_1h) < 4:
        return pd.DataFrame(columns=["ts", "open", "high", "low", "close", "volume"])
    idx_df = df_1h.set_index("ts")
    d4 = idx_df.resample("4h", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    )
    cnt = idx_df["close"].resample("4h", label="left", closed="left").count()
    return d4[cnt == 4].dropna().reset_index()


def compute_market_flush_breadth(
    frames_1h: dict[str, pd.DataFrame],
    min_symbols: int = 20,
    drop_48h_thresh: float = -0.15,
) -> tuple[float, int]:
    """Son tam kapanmış 4H mumunda son 48 saatte <= -%15 düşen coin oranını (breadth) hesaplar.

    Returns:
        (breadth_ratio, valid_symbol_count). `valid_symbol_count < min_symbols` ise `(0.0, valid)`.
    """
    flushed = 0
    valid = 0
    for df_1h in frames_1h.values():
        d4 = resample_complete_4h(df_1h)
        if len(d4) < 14:
            continue
        c4 = d4["close"].to_numpy(dtype=float)
        c_now, c_prev = float(c4[-1]), float(c4[-13])  # 12 × 4H = 48 saat öncesi
        if c_prev <= 0 or math.isnan(c_now) or math.isnan(c_prev):
            continue
        valid += 1
        if (c_now / c_prev - 1.0) <= drop_48h_thresh:
            flushed += 1
    if valid < min_symbols:
        return 0.0, valid
    return flushed / valid, valid


def _build_v4_card(
    *,
    symbol: str,
    side: str,
    kind: str,
    bar_close_ts: str,
    raw_entry: float,
    raw_sl: float,
    raw_tp: float | None,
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
    tp_r = float(round_tick(Decimal(str(raw_tp)), meta.tick)) if raw_tp is not None else None
    stop_pct = abs(ent_r - sl_r) / ent_r * 100.0 if ent_r > 0 else 0.0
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
        take_profit=tp_r,
        exit_mode=exit_mode,
        trail_mult_override=trail_mult_override,
        max_hold_hours=max_hold_hours,
    )


def evaluate_v4_symbol(
    symbol: str,
    df_1h: pd.DataFrame,
    btc_4h: pd.DataFrame | None,
    meta: MarketMeta,
    cfg: ScannerConfig,
    *,
    market_flush_breadth: float = 0.0,
    funding_rates: list[float] | None = None,
) -> tuple[list[SignalCard], SignalCard | None]:
    """Janitor v4.0 Asimetrik Motoru ile tek sembolün kapanmış 1H (+ yeni kapanan 4H) mumunu değerlendirir."""
    if df_1h is None or len(df_1h) < 70:
        return [], None

    o1 = df_1h["open"].to_numpy(dtype=float)
    h1 = df_1h["high"].to_numpy(dtype=float)
    l1 = df_1h["low"].to_numpy(dtype=float)
    c1 = df_1h["close"].to_numpy(dtype=float)
    v1 = df_1h["volume"].to_numpy(dtype=float)
    ts1 = df_1h["ts"]

    last_1h_close_dt = pd.Timestamp(ts1.iloc[-1]) + pd.Timedelta("1h")
    bar_close_1h = last_1h_close_dt.isoformat()

    btc_state, _, _ = compute_btc_regime(btc_4h, cfg.regime_len)
    last_fund = float(funding_rates[-1]) if funding_rates else None

    d4 = resample_complete_4h(df_1h)
    fresh_4h = False
    if not d4.empty:
        last_4h_close_dt = pd.Timestamp(d4["ts"].iloc[-1]) + pd.Timedelta("4h")
        fresh_4h = last_4h_close_dt == last_1h_close_dt

    signals: list[SignalCard] = []
    watchlist: SignalCard | None = None

    # ── 4H BACAKLARI (yalnızca yeni bir tam 4H mumu kapandığında çalışır: 00/04/08/12/16/20 UTC) ──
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

        # 1) V4_S4_FLUSH_4H_LONG — Sistemik Panik Çöküşü Rebound (en yüksek öncelik!)
        if (
            market_flush_breadth >= 0.25
            and not math.isnan(last_a4)
            and last_a4 > 0
            and len(c4) >= 8
            and c4[-7] > 0
        ):
            ret24 = last_c4 / float(c4[-7]) - 1.0
            rng4 = max(float(h4[-1] - l4[-1]), 1e-12)
            dn_wick4 = min(float(o4[-1]), last_c4) - float(l4[-1])
            exhaust_ok = (last_c4 > float(o4[-1])) or (dn_wick4 >= 0.35 * rng4)
            if ret24 <= -0.15 and exhaust_ok:
                raw_sl = min(float(l4[-1]), float(l4[-2])) - 0.5 * last_a4
                rd = last_c4 - raw_sl
                stop_frac = rd / last_c4 if last_c4 > 0 else 0.0
                if rd > 0 and 0.015 <= stop_frac <= 0.20:
                    raw_tp = last_c4 + 2.0 * rd
                    why = (
                        f"v4.0 S4 Sistemik Panik Çöküşü LONG: Piyasa geneli 48s çöküş yaygınlığı %{market_flush_breadth*100:.0f} (≥%25) · "
                        f"Coin 24s {ret24*100:+.1f}% sonrası 4H alıcı dönüş mumu. "
                        f"Sabit 2.0R hedef (borsa TP), 48 saat sert çıkış."
                    )
                    signals.append(_build_v4_card(
                        symbol=symbol, side="LONG", kind="V4_S4_FLUSH_4H_LONG",
                        bar_close_ts=bar_close_1h, raw_entry=last_c4, raw_sl=raw_sl, raw_tp=raw_tp,
                        breakout_level=float(l4[-1]), atr_val=last_a4, vol_ratio=vr4,
                        funding_rate=last_fund, regime_label=f"Sistemik Panik (Breadth %{market_flush_breadth*100:.0f})",
                        meta=meta, cfg=cfg, why_tr=why, exit_mode="FIXED_TP", max_hold_hours=48,
                    ))

        # 2) V4_DON20_4H_LONG & 3) V4_PB_4H_SHORT (en az 65 tam 4H mumu gerekir — fail-closed!)
        if not signals and len(d4) >= 65 and not math.isnan(last_a4) and last_a4 > 0:
            a4_sma = sma(a4, 50)
            e4_50 = ema(c4, cfg.regime_len)
            e4_20 = ema(c4, 20)
            adx4 = calc_adx(h4, l4, c4, cfg.atr_len)
            if not any(math.isnan(x) for x in (a4_sma[-1], e4_50[-1], e4_20[-1])):
                own_4h_state = "BULL" if last_c4 > float(e4_50[-1]) else "BEAR"
                vol_exp4 = last_a4 >= float(a4_sma[-1])
                reg_lbl = f"Çift 4H EMA{cfg.regime_len}: BTC={btc_state} & Coin={own_4h_state}"

                # V4_DON20_4H_LONG (Kırılım yalnızca LONG yönünde!)
                hi20_4 = float(np.max(h4[-21:-1]))
                if (
                    btc_state == "BULL"
                    and own_4h_state == "BULL"
                    and vol_exp4
                    and vr4 >= 1.2
                    and last_c4 > hi20_4
                ):
                    raw_sl = last_c4 - 2.5 * last_a4
                    rd = last_c4 - raw_sl
                    if rd > 0 and (rd / last_c4) >= 0.01:
                        why = (
                            f"v4.0 4H Donchian20 Momentum LONG ({hi20_4:.6g} üstü kapanış) · {reg_lbl} · "
                            f"ATR genişlemesi + hacim {vr4:.2f}×. "
                            f"İlk SL −2.5×4H ATR; 3.0×4H ATR Chandelier Trail + 72s ölü-işlem kesici."
                        )
                        signals.append(_build_v4_card(
                            symbol=symbol, side="LONG", kind="V4_DON20_4H_LONG",
                            bar_close_ts=bar_close_1h, raw_entry=last_c4, raw_sl=raw_sl, raw_tp=None,
                            breakout_level=hi20_4, atr_val=last_a4, vol_ratio=vr4,
                            funding_rate=last_fund, regime_label=reg_lbl,
                            meta=meta, cfg=cfg, why_tr=why, exit_mode="TRAIL_4H",
                            trail_mult_override=3.0, max_hold_hours=72,
                        ))

                # V4_PB_4H_SHORT (4H EMA20 Ayı Pullback Reddi)
                if (
                    not signals
                    and btc_state == "BEAR"
                    and own_4h_state == "BEAR"
                    and vol_exp4
                    and (not math.isnan(adx4[-1]))
                    and float(adx4[-1]) >= 22.0
                    and float(h4[-1]) >= float(e4_20[-1])
                    and last_c4 < float(e4_20[-1])
                    and last_c4 < float(o4[-1])
                ):
                    raw_sl = max(float(h4[-1]), float(h4[-2])) + 0.5 * last_a4
                    rd = raw_sl - last_c4
                    if (1.2 * last_a4 <= rd <= 4.5 * last_a4) and (rd / last_c4) >= 0.01:
                        why = (
                            f"v4.0 4H EMA20 Ayı Pullback Reddi SHORT (EMA20={float(e4_20[-1]):.6g}) · {reg_lbl} · "
                            f"4H ADX={float(adx4[-1]):.1f}. 3.0×4H ATR Chandelier Trail."
                        )
                        signals.append(_build_v4_card(
                            symbol=symbol, side="SHORT", kind="V4_PB_4H_SHORT",
                            bar_close_ts=bar_close_1h, raw_entry=last_c4, raw_sl=raw_sl, raw_tp=None,
                            breakout_level=float(e4_20[-1]), atr_val=last_a4, vol_ratio=vr4,
                            funding_rate=last_fund, regime_label=reg_lbl,
                            meta=meta, cfg=cfg, why_tr=why, exit_mode="TRAIL_4H",
                            trail_mult_override=3.0, max_hold_hours=0,
                        ))

                # İzleme listesi (4H Donchian20 LONG yakınları)
                if not signals and btc_state == "BULL" and own_4h_state == "BULL" and last_c4 > 0:
                    dist_hi = (hi20_4 - last_c4) / last_c4 * 100.0
                    if 0.0 < dist_hi <= cfg.near_pct:
                        why = f"4H Donchian20 zirvesine ({hi20_4:.6g}) %{dist_hi:.2f} kaldı · {reg_lbl}."
                        watchlist = _build_v4_card(
                            symbol=symbol, side="LONG", kind="NEAR_BREAKOUT",
                            bar_close_ts=bar_close_1h, raw_entry=last_c4,
                            raw_sl=last_c4 - 2.5 * last_a4, raw_tp=None,
                            breakout_level=hi20_4, atr_val=last_a4, vol_ratio=vr4,
                            funding_rate=last_fund, regime_label=reg_lbl,
                            meta=meta, cfg=cfg, why_tr=why, exit_mode="TRAIL_4H",
                        )
                        watchlist.dist_to_breakout_pct = round(dist_hi, 2)

    # ── 1H BACAĞI: V4_SWP_1H_SHORT (Her saat kapanışında — 3.5 yıl tüm dönemlerde artı!) ──
    if not signals and btc_state == "BEAR":
        a1 = calc_atr(h1, l1, c1, cfg.atr_len)
        a1_sma = sma(a1, 50)
        v1_sma = sma(v1, 20)
        last_c1, last_a1 = float(c1[-1]), float(a1[-1])
        if (
            not math.isnan(last_a1)
            and last_a1 > 0
            and not math.isnan(a1_sma[-1])
            and last_a1 >= float(a1_sma[-1])
        ):
            hi20_1 = float(np.max(h1[-21:-1]))
            vr1 = float(v1[-1] / v1_sma[-1]) if (not math.isnan(v1_sma[-1]) and v1_sma[-1] > 0) else 1.0
            if float(h1[-1]) > hi20_1 and last_c1 < hi20_1 and last_c1 < float(o1[-1]):
                raw_sl = float(h1[-1]) + 0.35 * last_a1
                rd = raw_sl - last_c1
                if (1.5 * last_a1 <= rd <= 5.0 * last_a1) and (rd / last_c1) >= 0.01:
                    raw_tp = last_c1 - 2.0 * rd
                    why = (
                        f"v4.0 1H Üst Likidite Süpürme Reddi SHORT (20-bar tepe {hi20_1:.6g} üstü fitil + kırmızı dönüş) · "
                        f"BTC 4H EMA{cfg.regime_len}: BEAR · ATR genişlemesi aktif (hacim {vr1:.2f}×). "
                        f"Sabit 2.0R hedef (borsa TP), 48s sert zaman çıkışı."
                    )
                    signals.append(_build_v4_card(
                        symbol=symbol, side="SHORT", kind="V4_SWP_1H_SHORT",
                        bar_close_ts=bar_close_1h, raw_entry=last_c1, raw_sl=raw_sl, raw_tp=raw_tp,
                        breakout_level=hi20_1, atr_val=last_a1, vol_ratio=vr1,
                        funding_rate=last_fund, regime_label=f"BTC 4H EMA{cfg.regime_len}: BEAR",
                        meta=meta, cfg=cfg, why_tr=why, exit_mode="FIXED_TP", max_hold_hours=48,
                    ))

    return signals, watchlist
