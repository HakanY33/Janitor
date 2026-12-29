"""Deterministik S1 (4H Donchian40 + ATR + Chandelier Trail) ve S3 (Funding Squeeze) tarayıcı motoru.

Kurallar (CLAUDE.md):
- Sıfır look-ahead (#3): yalnızca kapanmış 4H mumlarıyla hesap yapar.
- Para ve miktar hesabı Decimal (#4), ham OHLCV float64.
- Borsa hassasiyetleri (`tick`, `step`, `min_qty`, `min_cost`) API nesnesinden gelir (#5).
- Ağ çağrısı içermez: tamamen saf ve çevrimdışı test edilebilir.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP, ROUND_UP

import numpy as np
import pandas as pd

REGIME_MODES = ("DUAL_4H", "BTC_4H", "OWN_4H", "OWN_1D", "NONE")


@dataclass(frozen=True)
class MarketMeta:
    """Borsadan çekilen sembol hassasiyet ve limitleri (elle yazılmaz, CLAUDE.md #5)."""

    tick: Decimal
    step: Decimal
    min_qty: Decimal
    min_cost: Decimal


@dataclass(frozen=True)
class ScannerConfig:
    timeframe: str = "4h"   # "4h" veya "1h" (4H rejim onayıyla)
    don_len: int = 40
    atr_len: int = 14
    vol_sma_len: int = 50
    init_mult: float = 2.5
    trail_mult: float = 3.0
    regime_mode: str = "BTC_4H"
    regime_len: int = 50
    equity: Decimal = Decimal("100")
    risk_pct: Decimal = Decimal("1.5")
    max_lev: Decimal = Decimal("3")
    near_pct: float = 1.5  # Kırılıma %1.5 veya daha yakın olanlar izleme listesine girer
    min_vol_ratio: float = 0.0   # S1 kırılımı için minimum hacim / SMA(20) eşiği (v2.0 1H: 1.2)
    enable_s3: bool = True       # S3 Funding Squeeze (4H'de kârlı; 1H v2.0'da kapalı)
    time_stop_bars: int = 0      # Ölü işlem kesici: N bar sonra kâr < +0.5R ise kapat (1H v2.0: 24)
    enable_momentum: bool = False  # S2 Momentum V-Dönüş (1H v2.1: 3.5x hacim + 1.5xATR gövde + BTC 1H EMA10)
    mom_vol_mult: float = 3.5
    mom_body_atr: float = 1.5
    # Janitor v3.0 Kalite & Testere Kalkanları (geriye dönük uyumlu: 0.0 = kapalı; 1H v3.0 varsayılanları CLI'dan verilir)
    min_own_adx4: float = 0.0      # Coin 4H ADX(14) alt eşiği (1H v3.0: 24.0)
    max_ext_atr: float = 0.0       # Kırılım kovalama üst sınırı (ATR cinsinden, 1H v3.0: 1.25)
    min_stop_pct: float = 0.0      # Dar-stop komisyon tuzağı alt sınırı (%, 1H v3.0: 1.0)
    # Janitor motor seçici ("v3_donchian" | "v4_asym" | "v5_hybrid")
    engine_mode: str = "v3_donchian"
    # Küçük kasa ($10) min_cost ($2) taban tamamlama üst risk sınırı (% kasa; 0 = kapalı, v5.0 = 2.5)
    max_floor_risk_pct: Decimal = Decimal("0")


@dataclass
class SignalCard:
    symbol: str
    side: str               # "LONG" | "SHORT"
    kind: str               # "S1_BREAKOUT" | "S3_FUNDING_SQUEEZE" | "NEAR_BREAKOUT"
    bar_close_ts: str       # ISO-8601 UTC
    entry: float
    initial_sl: float
    stop_pct: float
    breakout_level: float
    atr: float
    vol_ratio: float        # Kırılım hacmi / 20-bar hacim ortalaması (RankVOL)
    funding_rate: float | None
    regime_label: str
    risk_usd: float
    qty: float
    notional: float
    margin_at_max_lev: float
    min_order_ok: bool
    dist_to_breakout_pct: float
    why_tr: str
    take_profit: float | None = None
    tp2: float | None = None
    tp3: float | None = None
    exit_mode: str = "TRAIL_1H"       # "TRAIL_1H" | "TRAIL_4H" | "FIXED_TP" | "LADDER_3TP"
    trail_mult_override: float = 0.0  # >0 ise cfg.trail_mult yerine pozisyon-özel trail çarpanı
    max_hold_hours: int = 0           # >0 ise FIXED_TP/LADDER sert zaman çıkışı / TRAIL ölü işlem kesici (saat)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class OpenPosition:
    symbol: str
    side: str          # "LONG" | "SHORT"
    entry: float
    initial_sl: float
    current_sl: float
    peak: float
    opened_ts: str     # ISO-8601 UTC


@dataclass
class TrailUpdate:
    symbol: str
    side: str
    entry: float
    old_sl: float
    new_sl: float
    last_close: float
    current_r: float
    moved: bool
    stopped_out: bool
    note_tr: str


# ── Göstergeler (Strictly Causal) ────────────────────────────────────────────

def rma(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan, dtype=float)
    if len(x) < n:
        return out
    out[n - 1] = float(np.mean(x[:n]))
    a = 1.0 / n
    for i in range(n, len(x)):
        out[i] = a * x[i] + (1.0 - a) * out[i - 1]
    return out


def ema(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan, dtype=float)
    if len(x) < n:
        return out
    out[n - 1] = float(np.mean(x[:n]))
    a = 2.0 / (n + 1.0)
    for i in range(n, len(x)):
        out[i] = a * x[i] + (1.0 - a) * out[i - 1]
    return out


def sma(x: np.ndarray, n: int) -> np.ndarray:
    return pd.Series(x).rolling(n, min_periods=n).mean().to_numpy(dtype=float)


def calc_atr(h: np.ndarray, l: np.ndarray, c: np.ndarray, n: int = 14) -> np.ndarray:
    tr = np.empty(len(h), dtype=float)
    tr[0] = h[0] - l[0]
    tr[1:] = np.maximum(h[1:] - l[1:], np.maximum(np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])))
    return rma(tr, n)


def calc_adx(h: np.ndarray, l: np.ndarray, c: np.ndarray, n: int = 14) -> np.ndarray:
    """Strictly causal Wilder ADX(n) yönlü trend gücü göstergesi."""
    if len(h) < 2 * n + 1:
        return np.full(len(h), np.nan, dtype=float)
    up = np.diff(h, prepend=h[0])
    dn = -np.diff(l, prepend=l[0])
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    mdm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = np.empty(len(h), dtype=float)
    tr[0] = h[0] - l[0]
    tr[1:] = np.maximum(h[1:] - l[1:], np.maximum(np.abs(h[1:] - c[:-1]), np.abs(l[1:] - c[:-1])))
    atr_v = rma(tr, n)
    pdi = 100.0 * np.divide(rma(pdm, n), atr_v, out=np.zeros_like(atr_v), where=atr_v > 1e-12)
    mdi = 100.0 * np.divide(rma(mdm, n), atr_v, out=np.zeros_like(atr_v), where=atr_v > 1e-12)
    dx = 100.0 * np.divide(np.abs(pdi - mdi), pdi + mdi, out=np.zeros_like(pdi), where=(pdi + mdi) > 1e-12)
    out = rma(dx, n)
    out[: 2 * n] = np.nan
    return out


# ── Decimal Pozisyon Boyutlandırma (CLAUDE.md #4 & #5) ───────────────────────

def round_down_step(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        return value
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def round_up_step(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        return value
    return (value / step).to_integral_value(rounding=ROUND_UP) * step


def round_tick(value: Decimal, tick: Decimal) -> Decimal:
    if tick <= 0:
        return value
    return (value / tick).to_integral_value(rounding=ROUND_HALF_UP) * tick


def size_position(
    entry: float,
    initial_sl: float,
    meta: MarketMeta,
    cfg: ScannerConfig,
) -> tuple[Decimal, Decimal, Decimal, Decimal, bool]:
    """(qty, notional, risk_usd, margin_at_max_lev, min_order_ok).

    Emir miktarı borsa `step`'ine aşağı yuvarlanır; `min_qty` ve `min_cost` sağlanmazsa
    `min_order_ok=False` döner.
    """
    ent_d = Decimal(str(entry))
    sl_d = Decimal(str(initial_sl))
    stop_dist = abs(ent_d - sl_d)
    if ent_d <= 0 or stop_dist <= 0:
        z = Decimal("0")
        return z, z, z, z, False

    target_risk = cfg.equity * cfg.risk_pct / Decimal("100")
    raw_qty = target_risk / stop_dist
    max_notional = cfg.equity * cfg.max_lev
    max_qty = max_notional / ent_d
    qty = round_down_step(min(raw_qty, max_qty), meta.step)
    notional = qty * ent_d
    actual_risk = qty * stop_dist

    # Küçük kasa ($10) korumalı min_cost tamamlama: notional < min_cost kaldığında,
    # borsanın min emir tutarına yükseltmek tek işlem riskini max_floor_risk_pct içinde tutuyorsa tamamla!
    if (
        cfg.max_floor_risk_pct > 0
        and (qty < meta.min_qty or notional < meta.min_cost)
    ):
        need_qty_cost = (meta.min_cost * Decimal("1.02")) / ent_d if meta.min_cost > 0 else Decimal("0")
        floor_qty = round_up_step(max(meta.min_qty, need_qty_cost), meta.step)
        floor_notional = floor_qty * ent_d
        floor_risk = floor_qty * stop_dist
        max_allowed_risk = cfg.equity * cfg.max_floor_risk_pct / Decimal("100")
        if floor_qty <= max_qty and floor_risk <= max_allowed_risk:
            qty = floor_qty
            notional = floor_notional
            actual_risk = floor_risk

    margin = notional / cfg.max_lev if cfg.max_lev > 0 else notional
    ok = (qty > 0) and (qty >= meta.min_qty) and (notional >= meta.min_cost)
    return qty, notional, actual_risk, margin, ok


# ── Rejim & Sinyal Değerlendirme ─────────────────────────────────────────────

def compute_btc_regime(btc_4h: pd.DataFrame, regime_len: int = 50) -> tuple[str, float, float]:
    """Kapanmış son 4H BTC mumuna göre rejim: ('BULL'|'BEAR'|'UNKNOWN', close, ema50)."""
    if btc_4h is None or len(btc_4h) < regime_len + 2:
        return "UNKNOWN", float("nan"), float("nan")
    c = btc_4h["close"].to_numpy(dtype=float)
    e = ema(c, regime_len)
    last_c, last_e = float(c[-1]), float(e[-1])
    if math.isnan(last_e):
        return "UNKNOWN", last_c, last_e
    return ("BULL" if last_c > last_e else "BEAR"), last_c, last_e


def compute_btc_1h_momentum(btc_1h: pd.DataFrame | None, ema_len: int = 10) -> str:
    """Kapanmış son 1H BTC mumuna göre kısa vade momentum yönü: 'BULL' | 'BEAR' | 'UNKNOWN'."""
    if btc_1h is None or len(btc_1h) < ema_len + 2:
        return "UNKNOWN"
    c = btc_1h["close"].to_numpy(dtype=float)
    e = ema(c, ema_len)
    if math.isnan(e[-1]):
        return "UNKNOWN"
    return "BULL" if c[-1] > e[-1] else "BEAR"


def _own_1d_regime(df_4h: pd.DataFrame, regime_len: int = 50) -> str:
    """Kapanmış 4H mumlarından yalnızca tamamlanmış 1D mumları örnekleyerek rejim."""
    if len(df_4h) < 6 * (regime_len + 2):
        return "UNKNOWN"
    d = df_4h.set_index("ts").resample("1D", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    )
    counts = df_4h.set_index("ts")["close"].resample("1D", label="left", closed="left").count()
    d = d[counts == 6].dropna()  # Yalnızca tam 6×4H kapanmış günler (look-ahead yok)
    if len(d) < regime_len + 1:
        return "UNKNOWN"
    c = d["close"].to_numpy(dtype=float)
    e = ema(c, regime_len)
    if math.isnan(e[-1]):
        return "UNKNOWN"
    return "BULL" if c[-1] > e[-1] else "BEAR"


def evaluate_symbol(
    symbol: str,
    df_4h: pd.DataFrame,
    btc_4h: pd.DataFrame | None,
    meta: MarketMeta,
    cfg: ScannerConfig,
    funding_rates: list[float] | None = None,
    btc_1h: pd.DataFrame | None = None,
) -> tuple[list[SignalCard], SignalCard | None]:
    """Tek bir sembolün **kapanmış son 4H mumunu** değerlendirir.

    Returns:
        (signals, watchlist_card)
        - `signals`: S1_BREAKOUT ve/veya S3_FUNDING_SQUEEZE tetiklenmişse kartlar.
        - `watchlist_card`: Kırılım henüz olmamış ama `near_pct` içindeyse izleme kartı.
    """
    min_bars = max(cfg.don_len, cfg.vol_sma_len, cfg.regime_len) + 5
    if df_4h is None or len(df_4h) < min_bars:
        return [], None

    o = df_4h["open"].to_numpy(dtype=float)
    h = df_4h["high"].to_numpy(dtype=float)
    l = df_4h["low"].to_numpy(dtype=float)
    c = df_4h["close"].to_numpy(dtype=float)
    v = df_4h["volume"].to_numpy(dtype=float)
    ts = df_4h["ts"]

    a = calc_atr(h, l, c, cfg.atr_len)
    a_sma = sma(a, cfg.vol_sma_len)
    v_sma = sma(v, 20)
    e20 = ema(c, 20)
    e50 = ema(c, cfg.regime_len)

    # Kapanmış son mum (i = -1) için önceki `don_len` mumun yüksek/düşüğü (strictly causal)
    don_hi = float(np.max(h[-1 - cfg.don_len : -1]))
    don_lo = float(np.min(l[-1 - cfg.don_len : -1]))
    hi6 = float(np.max(h[-7:-1]))
    lo6 = float(np.min(l[-7:-1]))

    last_c = float(c[-1])
    last_a = float(a[-1])
    last_a_sma = float(a_sma[-1])
    last_v_sma = float(v_sma[-1])
    if any(math.isnan(x) for x in (last_c, last_a, last_a_sma)) or last_a <= 0:
        return [], None

    vol_ratio = float(v[-1] / last_v_sma) if (not math.isnan(last_v_sma) and last_v_sma > 0) else 1.0
    vol_exp = last_a >= last_a_sma
    tf_delta = pd.Timedelta(cfg.timeframe)
    tf_lbl = cfg.timeframe.upper()
    bar_close_ts = (pd.Timestamp(ts.iloc[-1]) + tf_delta).isoformat()

    def _complete_4h_df() -> pd.DataFrame:
        if cfg.timeframe == "4h":
            return df_4h
        # 1H veriden yalnızca tamamlanmış 4H mumlarını örnekle (look-ahead yok)
        d4 = df_4h.set_index("ts").resample("4h", label="left", closed="left").agg(
            {"open": "first", "high": "max", "low": "min", "close": "last"}
        )
        cnt = df_4h.set_index("ts")["close"].resample("4h", label="left", closed="left").count()
        n_per_4h = max(int(pd.Timedelta("4h") // tf_delta), 1)
        return d4[cnt == n_per_4h].dropna()

    d4_complete = _complete_4h_df()

    def _calc_own_4h() -> str:
        if len(d4_complete) < cfg.regime_len + 1:
            return "UNKNOWN"  # Fail-closed: yetersiz 4H geçmişte sessizce 1H EMA50'ye düşme (v3.0)
        c4 = d4_complete["close"].to_numpy(dtype=float)
        e4 = ema(c4, cfg.regime_len)
        if math.isnan(e4[-1]):
            return "UNKNOWN"
        return "BULL" if c4[-1] > e4[-1] else "BEAR"

    def _calc_own_4h_adx() -> float:
        if len(d4_complete) < 2 * cfg.atr_len + 2:
            return float("nan")
        adx4 = calc_adx(
            d4_complete["high"].to_numpy(dtype=float),
            d4_complete["low"].to_numpy(dtype=float),
            d4_complete["close"].to_numpy(dtype=float),
            cfg.atr_len,
        )
        return float(adx4[-1])

    own_adx4 = _calc_own_4h_adx() if cfg.min_own_adx4 > 0 else float("nan")
    adx_gate_ok = (cfg.min_own_adx4 <= 0.0) or ((not math.isnan(own_adx4)) and own_adx4 >= cfg.min_own_adx4)

    # Rejim belirleme
    if cfg.regime_mode == "DUAL_4H":
        btc_state, _, _ = compute_btc_regime(btc_4h, cfg.regime_len)
        own_state = _calc_own_4h()
        allow_long = (btc_state == "BULL") and (own_state == "BULL")
        allow_short = (btc_state == "BEAR") and (own_state == "BEAR")
        reg_lbl = f"Çift 4H EMA{cfg.regime_len}: BTC={btc_state} & Coin={own_state}"
    elif cfg.regime_mode == "BTC_4H":
        reg_state, _, _ = compute_btc_regime(btc_4h, cfg.regime_len)
        allow_long = reg_state == "BULL"
        allow_short = reg_state == "BEAR"
        reg_lbl = f"BTC 4H EMA{cfg.regime_len}: {reg_state}"
    elif cfg.regime_mode == "OWN_4H":
        own_state = _calc_own_4h()
        allow_long = own_state == "BULL"
        allow_short = own_state == "BEAR"
        reg_lbl = f"Bağımsız 4H EMA{cfg.regime_len}: {own_state}"
    elif cfg.regime_mode == "OWN_1D":
        d1_state = _own_1d_regime(df_4h, cfg.regime_len)
        allow_long = d1_state == "BULL"
        allow_short = d1_state == "BEAR"
        reg_lbl = f"Bağımsız 1D EMA{cfg.regime_len}: {d1_state}"
    else:
        allow_long = allow_short = True
        reg_lbl = "Rejim Filtresi Kapalı (Saf Donchian)"

    last_fund = float(funding_rates[-1]) if funding_rates else None
    avg_fund = float(np.mean(funding_rates[-3:])) if (funding_rates and len(funding_rates) >= 3) else last_fund

    def make_card(side: str, kind: str, lvl: float, dist_pct: float, why_tr: str) -> SignalCard:
        d_sign = 1.0 if side == "LONG" else -1.0
        raw_sl = last_c - d_sign * cfg.init_mult * last_a
        sl_rounded = float(round_tick(Decimal(str(raw_sl)), meta.tick))
        ent_rounded = float(round_tick(Decimal(str(last_c)), meta.tick))
        stop_pct = abs(ent_rounded - sl_rounded) / ent_rounded * 100.0 if ent_rounded > 0 else 0.0
        qty, notional, risk_usd, margin, ok = size_position(ent_rounded, sl_rounded, meta, cfg)
        return SignalCard(
            symbol=symbol,
            side=side,
            kind=kind,
            bar_close_ts=bar_close_ts,
            entry=ent_rounded,
            initial_sl=sl_rounded,
            stop_pct=round(stop_pct, 2),
            breakout_level=round(lvl, 8),
            atr=round(last_a, 8),
            vol_ratio=round(vol_ratio, 2),
            funding_rate=round(last_fund * 100.0, 4) if last_fund is not None else None,  # % cinsinden
            regime_label=reg_lbl,
            risk_usd=round(float(risk_usd), 2),
            qty=float(qty),
            notional=round(float(notional), 2),
            margin_at_max_lev=round(float(margin), 2),
            min_order_ok=ok,
            dist_to_breakout_pct=round(dist_pct, 2),
            why_tr=why_tr,
        )

    signals: list[SignalCard] = []
    watchlist: SignalCard | None = None

    # 1) S1_BREAKOUT (Donchian + ATR genişleme + Hacim + 4H ADX Testere Kalkanı + 4H Rejim)
    def _entry_quality_ok(lvl: float) -> bool:
        if cfg.max_ext_atr > 0.0 and (abs(last_c - lvl) / last_a) > cfg.max_ext_atr:
            return False
        if cfg.min_stop_pct > 0.0:
            stop_pct_est = (cfg.init_mult * last_a / last_c) * 100.0 if last_c > 0 else 0.0
            if stop_pct_est < cfg.min_stop_pct:
                return False
        return True

    vol_gate_ok = (cfg.min_vol_ratio <= 0.0) or (vol_ratio >= cfg.min_vol_ratio)
    adx_note = f" · 4H ADX={own_adx4:.1f}" if (cfg.min_own_adx4 > 0 and not math.isnan(own_adx4)) else ""
    if vol_exp and vol_gate_ok and adx_gate_ok:
        if allow_long and last_c > don_hi and _entry_quality_ok(don_hi):
            why = (
                f"{tf_lbl} {cfg.don_len}-bar zirve kırılımı ({don_hi:.6g} üstü kapanış) · {reg_lbl}{adx_note} · "
                f"ATR genişlemesi aktif (hacim {vol_ratio:.2f}×). "
                f"İlk SL −{cfg.init_mult}×ATR; fiyat yükseldikçe zirveden {cfg.trail_mult}×ATR Chandelier Trail izlenir."
            )
            signals.append(make_card("LONG", "S1_BREAKOUT", don_hi, 0.0, why))
        elif allow_short and last_c < don_lo and _entry_quality_ok(don_lo):
            why = (
                f"{tf_lbl} {cfg.don_len}-bar dip kırılımı ({don_lo:.6g} altı kapanış) · {reg_lbl}{adx_note} · "
                f"ATR genişlemesi aktif (hacim {vol_ratio:.2f}×). "
                f"İlk SL +{cfg.init_mult}×ATR; fiyat düştükçe dipten {cfg.trail_mult}×ATR Chandelier Trail izlenir."
            )
            signals.append(make_card("SHORT", "S1_BREAKOUT", don_lo, 0.0, why))

    # 2) S2_MOMENTUM (Hacim Patlaması V-Dönüş — 4H EMA geride kalsa bile güçlü dönüşü yakalar; fail-closed BTC 1H)
    if cfg.enable_momentum and (not signals) and vol_exp and adx_gate_ok and vol_ratio >= cfg.mom_vol_mult and len(c) >= 22:
        last_o = float(o[-1])
        last_h = float(h[-1])
        last_l = float(l[-1])
        body = abs(last_c - last_o)
        rng = max(last_h - last_l, 1e-12)
        hi20 = float(np.max(h[-21:-1]))
        lo20 = float(np.min(l[-21:-1]))
        b1_dir = compute_btc_1h_momentum(btc_1h, ema_len=10)
        if body >= cfg.mom_body_atr * last_a:
            close_top = (last_h - last_c) <= 0.25 * rng
            close_bot = (last_c - last_l) <= 0.25 * rng
            if last_c > last_o and close_top and last_c > hi20 and b1_dir == "BULL" and _entry_quality_ok(hi20):
                why = (
                    f"{tf_lbl} Momentum V-Dönüş: {vol_ratio:.2f}× hacim patlaması + {body/last_a:.1f}×ATR gövde + "
                    f"20-bar zirve kırılımı ({hi20:.6g}) · BTC 1H EMA10: {b1_dir}{adx_note}. "
                    f"İlk SL −{cfg.init_mult}×ATR; {cfg.trail_mult}×ATR Chandelier Trail + 24s Time-Stop."
                )
                signals.append(make_card("LONG", "S2_MOMENTUM", hi20, 0.0, why))
            elif last_c < last_o and close_bot and last_c < lo20 and b1_dir == "BEAR" and _entry_quality_ok(lo20):
                why = (
                    f"{tf_lbl} Momentum V-Dönüş: {vol_ratio:.2f}× hacim patlaması + {body/last_a:.1f}×ATR gövde + "
                    f"20-bar dip kırılımı ({lo20:.6g}) · BTC 1H EMA10: {b1_dir}{adx_note}. "
                    f"İlk SL +{cfg.init_mult}×ATR; {cfg.trail_mult}×ATR Chandelier Trail + 24s Time-Stop."
                )
                signals.append(make_card("SHORT", "S2_MOMENTUM", lo20, 0.0, why))

    # 3) S3_FUNDING_SQUEEZE (Yalnızca 4H'de kârlı; 1H v2.0'da enable_s3=False)
    if cfg.enable_s3 and avg_fund is not None and not math.isnan(e20[-1]):
        if avg_fund <= -0.00015 and last_c > hi6 and last_c > float(e20[-1]):
            why = (
                f"Negatif Funding Squeeze (son 3 dönem ort. {avg_fund*100:.4f}%) + {tf_lbl} 6-bar zirve & EMA20 üstü kapanış. "
                f"Short sıkışması + pozitif funding geliri. Hedefler: 1.5R (kısmi/BE) ve 3.5R."
            )
            signals.append(make_card("LONG", "S3_FUNDING_SQUEEZE", hi6, 0.0, why))
        elif avg_fund >= 0.00025 and last_c < lo6 and last_c < float(e20[-1]):
            why = (
                f"Aşırı Pozitif Funding Fade (son 3 dönem ort. +{avg_fund*100:.4f}%) + {tf_lbl} 6-bar dip & EMA20 altı kapanış. "
                f"Kalabalık long çözülmesi + pozitif funding geliri. Hedefler: 1.5R (kısmi/BE) ve 3.5R."
            )
            signals.append(make_card("SHORT", "S3_FUNDING_SQUEEZE", lo6, 0.0, why))

    # 3) NEAR_BREAKOUT (Henüz kırılmamış ama %near_pct içinde bekleyen fırsat — yarı-otomatik hazırlık!)
    if not signals and last_c > 0:
        dist_hi = (don_hi - last_c) / last_c * 100.0
        dist_lo = (last_c - don_lo) / last_c * 100.0
        if allow_long and 0.0 < dist_hi <= cfg.near_pct:
            why = (
                f"{tf_lbl} {cfg.don_len}-bar zirvesine ({don_hi:.6g}) yalnızca %{dist_hi:.2f} uzaklıkta · {reg_lbl}. "
                f"Sonraki {tf_lbl} kapanışı bu seviyenin üstünde gelirse LONG tetiklenir."
            )
            watchlist = make_card("LONG", "NEAR_BREAKOUT", don_hi, dist_hi, why)
        elif allow_short and 0.0 < dist_lo <= cfg.near_pct:
            why = (
                f"{tf_lbl} {cfg.don_len}-bar dibine ({don_lo:.6g}) yalnızca %{dist_lo:.2f} uzaklıkta · {reg_lbl}. "
                f"Sonraki {tf_lbl} kapanışı bu seviyenin altında gelirse SHORT tetiklenir."
            )
            watchlist = make_card("SHORT", "NEAR_BREAKOUT", don_lo, dist_lo, why)

    return signals, watchlist


def compute_trail_update(pos: OpenPosition, df_4h: pd.DataFrame, cfg: ScannerConfig, tick: Decimal) -> TrailUpdate:
    """Açık bir pozisyon için kapanmış 4H mumlarıyla monoton Chandelier Trail SL güncellemesi hesaplar."""
    h = df_4h["high"].to_numpy(dtype=float)
    l = df_4h["low"].to_numpy(dtype=float)
    c = df_4h["close"].to_numpy(dtype=float)
    ts = df_4h["ts"]
    a = calc_atr(h, l, c, cfg.atr_len)

    opened_ts = pd.Timestamp(pos.opened_ts)
    if opened_ts.tzinfo is None:
        opened_ts = opened_ts.tz_localize("UTC")

    cur_sl = pos.current_sl
    peak = pos.peak
    stopped = False
    tf_delta = pd.Timedelta(cfg.timeframe)
    for i in range(len(c)):
        bar_close = pd.Timestamp(ts.iloc[i]) + tf_delta
        if bar_close <= opened_ts or math.isnan(a[i]):
            continue
        if pos.side == "LONG":
            if l[i] <= cur_sl:
                stopped = True
                break
            peak = max(peak, float(h[i]))
            cur_sl = max(cur_sl, peak - cfg.trail_mult * float(a[i]))
        else:
            if h[i] >= cur_sl:
                stopped = True
                break
            peak = min(peak, float(l[i]))
            cur_sl = min(cur_sl, peak + cfg.trail_mult * float(a[i]))

    new_sl = float(round_tick(Decimal(str(cur_sl)), tick))
    moved = (new_sl > pos.current_sl) if pos.side == "LONG" else (new_sl < pos.current_sl)
    last_close = float(c[-1])
    rd = abs(pos.entry - pos.initial_sl)
    d_sign = 1.0 if pos.side == "LONG" else -1.0
    cur_r = (d_sign * (last_close - pos.entry) / rd) if rd > 0 else 0.0

    if stopped:
        note = f"STOP TETİKLENDİ (SL: {pos.current_sl}) — pozisyonu kapatılmış say."
    elif moved:
        note = f"SL GÜNCELLE: {pos.current_sl} → {new_sl} (kârı kilitle / riski azalt)"
    else:
        note = f"SL sabit ({pos.current_sl}) — değişiklik yok."

    return TrailUpdate(
        symbol=pos.symbol,
        side=pos.side,
        entry=pos.entry,
        old_sl=pos.current_sl,
        new_sl=new_sl,
        last_close=last_close,
        current_r=round(cur_r, 2),
        moved=moved,
        stopped_out=stopped,
        note_tr=note,
    )
