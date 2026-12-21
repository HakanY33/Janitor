"""RC Hawk (RISK CAPITAL ICT SNIPER V4.0 | WYCKOFF + OB + IFVG) Canlı 15m Paper Motoru.

Kullanıcının Pine Script v6 kodunun sıfır look-ahead, deterministik 1:1 Python karşılığıdır.
Kendi izole SQLite defterinde (`logs/scanner/hawk_paper.db`) ve JSONL günlüğünde
(`logs/scanner/hawk_trades.jsonl`) çalışır; Janitor'ın Paper kasası veya BingX VST Demo
hesabıyla çakışmaz — birebir aynı canlı BingX verisi ve komisyonlarıyla kafa kafaya yarışır.
"""
from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd

from src.scanner.paper_bot import DEFAULT_SLIP_BPS, DEFAULT_TAKER_FEE
from src.scanner.s1_donchian import MarketMeta, ScannerConfig, calc_atr, ema, round_tick, size_position, sma


@dataclass(frozen=True)
class HawkConfig:
    sw_len: int = 15
    sw_win: int = 20
    mss_len: int = 4
    ob_disp_atr: float = 0.60
    use_ifvg: bool = True
    use_ob: bool = True
    min_fvg_atr: float = 0.20
    inv_body_atr: float = 0.35
    ifvg_expiry: int = 16
    retest_expiry: int = 16
    use_htf: bool = True
    htf_ema_len: int = 100
    use_vol_exp: bool = True
    vol_sma_len: int = 50
    sl_cooldown: int = 3
    atr_len: int = 14
    stop_mode: str = "Sweep"  # "Sweep" | "Zone"
    sl_buffer: float = 0.40
    min_stop_atr: float = 2.5
    max_stop_atr: float = 6.0
    tp1_rr: float = 1.0
    tp2_rr: float = 2.0
    tp1_frac: float = 0.50
    use_be: bool = True
    max_trade_bars: int = 160


@dataclass
class HawkSignal:
    symbol: str
    side: str          # "LONG" | "SHORT"
    tag: str           # "IFVG" | "ICT OB"
    bar_close_ts: str
    entry: float
    sl: float
    tp1: float
    tp2: float
    risk_dist: float
    vol_ratio: float
    why_tr: str


@dataclass
class HawkPos:
    pos_id: int
    symbol: str
    side: str
    tag: str
    entry_ts: str
    entry_price: float
    initial_sl: float
    current_sl: float
    tp1_price: float
    tp2_price: float
    tp1_reached: bool
    qty_initial: float
    qty_remaining: float
    notional_initial: float
    risk_usd: float
    realized_pnl: float
    fees_paid: float
    funding_paid: float
    bars_held: int
    last_bar_ts: str
    why_tr: str


@dataclass
class ClosedHawkTrade:
    trade_id: int
    symbol: str
    side: str
    tag: str
    entry_ts: str
    exit_ts: str
    entry_price: float
    exit_price: float
    initial_sl: float
    tp1_price: float
    tp2_price: float
    tp1_reached: bool
    qty_initial: float
    notional_initial: float
    risk_usd: float
    gross_pnl: float
    fees: float
    funding: float
    net_pnl: float
    net_r: float
    result: str        # "TP2" | "TP1 + BE" | "TP1 + STOP" | "STOP" | "SÜRE DOLDU"
    bars_held: int
    why_tr: str


@dataclass
class HawkCycleReport:
    opened: list[HawkPos]
    closed: list[ClosedHawkTrade]
    tp1_hits: list[tuple[str, str, float]]
    open_positions: list[HawkPos]


def evaluate_hawk_symbol(
    symbol: str,
    df_15m: pd.DataFrame,
    df_4h: pd.DataFrame,
    meta: MarketMeta,
    cfg: HawkConfig = HawkConfig(),
) -> HawkSignal | None:
    """Son kapanmış 15m mumunda RC Hawk V4.0 giriş sinyali üretir (sıfır look-ahead).

    Pine Script V4.0'ın son penceresini (tüm verilen 15m geçmişi) nedensel olarak yürütür
    ve yalnızca EN SON kapanmış barda sinyal oluştuysa `HawkSignal` döndürür.
    """
    n = len(df_15m)
    if n < 80 or df_4h is None or len(df_4h) < cfg.htf_ema_len + 2:
        return None

    o = df_15m["open"].to_numpy(dtype=float)
    h = df_15m["high"].to_numpy(dtype=float)
    l = df_15m["low"].to_numpy(dtype=float)
    c = df_15m["close"].to_numpy(dtype=float)
    v = df_15m["volume"].to_numpy(dtype=float)
    ts = df_15m["ts"]
    mintick = float(meta.tick) if meta.tick > 0 else 1e-8

    atr = calc_atr(h, l, c, cfg.atr_len)
    atr_sma = sma(atr, cfg.vol_sma_len)
    v_sma = sma(v, 20)
    body = np.abs(c - o)
    candle_range = np.maximum(h - l, mintick)
    lower_wick = np.minimum(o, c) - l
    upper_wick = h - np.maximum(o, c)

    # Nedensel 4H EMA100 hizalama (request.security(..., "240", [close[1], ema[1]], lookahead_off))
    d4_close = df_4h["close"].to_numpy(dtype=float)
    d4_ema = ema(d4_close, cfg.htf_ema_len)
    d4_close_ts = (df_4h["ts"] + pd.Timedelta("4h")).dt.tz_convert("UTC").dt.tz_localize(None).to_numpy(dtype="datetime64[ns]")
    bar_4h_open = ts.dt.tz_convert("UTC").dt.tz_localize(None).dt.floor("4h").to_numpy(dtype="datetime64[ns]")
    htf_idx = np.searchsorted(d4_close_ts, bar_4h_open, side="right") - 1

    s_h = pd.Series(h)
    s_l = pd.Series(l)
    sw_high = s_h.shift(1).rolling(cfg.sw_len, min_periods=cfg.sw_len).max().to_numpy()
    sw_low = s_l.shift(1).rolling(cfg.sw_len, min_periods=cfg.sw_len).min().to_numpy()
    mss_high = s_h.shift(1).rolling(cfg.mss_len, min_periods=cfg.mss_len).max().to_numpy()
    mss_low = s_l.shift(1).rolling(cfg.mss_len, min_periods=cfg.mss_len).min().to_numpy()

    last_bull_sw: int | None = None
    bull_sw_low = math.nan
    last_bear_sw: int | None = None
    bear_sw_high = math.nan

    bfvg_bar: int | None = None
    bfvg_top = bfvg_bot = math.nan
    bfvg_inv = False
    bfvg_inv_bar: int | None = None
    bfvg_used = True

    lfvg_bar: int | None = None
    lfvg_top = lfvg_bot = math.nan
    lfvg_inv = False
    lfvg_inv_bar: int | None = None
    lfvg_used = True

    b_ob_bar: int | None = None
    b_ob_top = b_ob_bot = math.nan
    b_ob_used = True

    s_ob_bar: int | None = None
    s_ob_top = s_ob_bot = math.nan
    s_ob_used = True

    last_signal: HawkSignal | None = None

    for i in range(10, n):
        if math.isnan(atr[i]):
            continue

        hi_idx = int(htf_idx[i])
        if hi_idx >= 0 and not math.isnan(d4_ema[hi_idx]):
            htf_bull = d4_close[hi_idx] > d4_ema[hi_idx]
            htf_bear = d4_close[hi_idx] < d4_ema[hi_idx]
        else:
            htf_bull = htf_bear = False

        bull_bias = (not cfg.use_htf) or htf_bull
        bear_bias = (not cfg.use_htf) or htf_bear
        vol_ok = (not cfg.use_vol_exp) or ((not math.isnan(atr_sma[i])) and atr[i] >= atr_sma[i])

        # 1) Wyckoff Spring / UTAD Sweep
        if (not math.isnan(sw_low[i])) and l[i] < sw_low[i] and c[i] > sw_low[i] - atr[i] * 0.5:
            last_bull_sw = i
            bull_sw_low = l[i]
        if (not math.isnan(sw_high[i])) and h[i] > sw_high[i] and c[i] < sw_high[i] + atr[i] * 0.5:
            last_bear_sw = i
            bear_sw_high = h[i]

        has_bull_sw = (last_bull_sw is not None) and ((i - last_bull_sw) <= cfg.sw_win)
        has_bear_sw = (last_bear_sw is not None) and ((i - last_bear_sw) <= cfg.sw_win)

        # 2) Opposite FVG -> IFVG candidate
        fmin = atr[i] * cfg.min_fvg_atr
        if h[i] < l[i - 2] and (l[i - 2] - h[i]) >= fmin:
            bfvg_bar = i
            bfvg_top = l[i - 2]
            bfvg_bot = h[i]
            bfvg_inv = False
            bfvg_inv_bar = None
            bfvg_used = False
        if l[i] > h[i - 2] and (l[i] - h[i - 2]) >= fmin:
            lfvg_bar = i
            lfvg_top = l[i]
            lfvg_bot = h[i - 2]
            lfvg_inv = False
            lfvg_inv_bar = None
            lfvg_used = False

        # 3) Sweep + SOS/SOW -> ICT Order Block
        if cfg.use_ob:
            if has_bull_sw and (not math.isnan(mss_high[i])) and c[i] > mss_high[i] and c[i] > o[i] and body[i] >= atr[i] * cfg.ob_disp_atr:
                for k in range(1, 7):
                    if i - k >= 0 and c[i - k] < o[i - k]:
                        b_ob_bar = i
                        b_ob_top = h[i - k]
                        b_ob_bot = l[i - k]
                        b_ob_used = False
                        break
            if has_bear_sw and (not math.isnan(mss_low[i])) and c[i] < mss_low[i] and c[i] < o[i] and body[i] >= atr[i] * cfg.ob_disp_atr:
                for k in range(1, 7):
                    if i - k >= 0 and c[i - k] > o[i - k]:
                        s_ob_bar = i
                        s_ob_top = h[i - k]
                        s_ob_bot = l[i - k]
                        s_ob_used = False
                        break

        bull_rej = (c[i] > o[i]) or (lower_wick[i] >= candle_range[i] * 0.35)
        bear_rej = (c[i] < o[i]) or (upper_wick[i] >= candle_range[i] * 0.35)

        long_sig = False
        short_sig = False
        sig_tag = ""
        sig_sw_lvl = math.nan
        sig_z_top = sig_z_bot = math.nan

        # 4) IFVG Inversion & Retest
        if cfg.use_ifvg and (bfvg_bar is not None) and (not bfvg_used) and ((i - bfvg_bar) <= cfg.ifvg_expiry):
            if (not bfvg_inv) and i > bfvg_bar:
                if c[i] > bfvg_top and c[i] > o[i] and body[i] >= atr[i] * cfg.inv_body_atr:
                    bfvg_inv = True
                    bfvg_inv_bar = i
            elif bfvg_inv and bfvg_inv_bar is not None:
                if ((i - bfvg_inv_bar) > cfg.retest_expiry) or c[i] < bfvg_bot:
                    bfvg_used = True
                elif i > bfvg_inv_bar and l[i] <= bfvg_top and c[i] > (bfvg_top + bfvg_bot) / 2.0:
                    if bull_rej and vol_ok and bull_bias and has_bull_sw:
                        bfvg_used = True
                        long_sig = True
                        sig_tag = "IFVG"
                        sig_sw_lvl = bull_sw_low
                        sig_z_top, sig_z_bot = bfvg_top, bfvg_bot

        if cfg.use_ifvg and (not long_sig) and (lfvg_bar is not None) and (not lfvg_used) and ((i - lfvg_bar) <= cfg.ifvg_expiry):
            if (not lfvg_inv) and i > lfvg_bar:
                if c[i] < lfvg_bot and c[i] < o[i] and body[i] >= atr[i] * cfg.inv_body_atr:
                    lfvg_inv = True
                    lfvg_inv_bar = i
            elif lfvg_inv and lfvg_inv_bar is not None:
                if ((i - lfvg_inv_bar) > cfg.retest_expiry) or c[i] > lfvg_top:
                    lfvg_used = True
                elif i > lfvg_inv_bar and h[i] >= lfvg_bot and c[i] < (lfvg_top + lfvg_bot) / 2.0:
                    if bear_rej and vol_ok and bear_bias and has_bear_sw:
                        lfvg_used = True
                        short_sig = True
                        sig_tag = "IFVG"
                        sig_sw_lvl = bear_sw_high
                        sig_z_top, sig_z_bot = lfvg_top, lfvg_bot

        # 5) ICT Order Block Retest
        if cfg.use_ob and (not long_sig) and (not short_sig):
            if (b_ob_bar is not None) and (not b_ob_used):
                if ((i - b_ob_bar) > cfg.retest_expiry) or c[i] < b_ob_bot:
                    b_ob_used = True
                elif i > b_ob_bar and l[i] <= b_ob_top and c[i] > (b_ob_top + b_ob_bot) / 2.0:
                    if bull_rej and vol_ok and bull_bias:
                        b_ob_used = True
                        long_sig = True
                        sig_tag = "ICT OB"
                        sig_sw_lvl = bull_sw_low
                        sig_z_top, sig_z_bot = b_ob_top, b_ob_bot
            if (not long_sig) and (s_ob_bar is not None) and (not s_ob_used):
                if ((i - s_ob_bar) > cfg.retest_expiry) or c[i] > s_ob_top:
                    s_ob_used = True
                elif i > s_ob_bar and h[i] >= s_ob_bot and c[i] < (s_ob_top + s_ob_bot) / 2.0:
                    if bear_rej and vol_ok and bear_bias:
                        s_ob_used = True
                        short_sig = True
                        sig_tag = "ICT OB"
                        sig_sw_lvl = bear_sw_high
                        sig_z_top, sig_z_bot = s_ob_top, s_ob_bot

        if i == n - 1 and (long_sig or short_sig):
            direction = 1 if long_sig else -1
            ent = float(c[i])
            sw_ref = sig_sw_lvl if (not math.isnan(sig_sw_lvl)) else (l[i] if direction == 1 else h[i])
            sweep_stop = (
                min(sw_ref, l[i]) - atr[i] * cfg.sl_buffer
                if direction == 1
                else max(sw_ref, h[i]) + atr[i] * cfg.sl_buffer
            )
            zone_stop = (
                min(sig_z_bot, l[i]) - atr[i] * (cfg.sl_buffer + 0.1)
                if direction == 1
                else max(sig_z_top, h[i]) + atr[i] * (cfg.sl_buffer + 0.1)
            )
            slv = sweep_stop if cfg.stop_mode == "Sweep" else zone_stop
            if abs(ent - slv) < atr[i] * cfg.min_stop_atr:
                slv = ent - direction * atr[i] * cfg.min_stop_atr

            rd = abs(ent - slv)
            valid = (
                (slv < ent if direction == 1 else slv > ent)
                and rd > mintick
                and rd <= atr[i] * cfg.max_stop_atr
            )
            if valid:
                sl_r = float(round_tick(Decimal(str(slv)), meta.tick))
                tp1_r = float(round_tick(Decimal(str(ent + direction * rd * cfg.tp1_rr)), meta.tick))
                tp2_r = float(round_tick(Decimal(str(ent + direction * rd * cfg.tp2_rr)), meta.tick))
                vr = float(v[i] / v_sma[i]) if (not math.isnan(v_sma[i]) and v_sma[i] > 0) else 1.0
                bar_close_ts = (pd.Timestamp(ts.iloc[i]) + pd.Timedelta("15min")).isoformat()
                side_s = "LONG" if direction == 1 else "SHORT"
                htf_s = "BULLISH" if direction == 1 else "BEARISH"
                why = (
                    f"RC Hawk V4.0 15m {sig_tag} + Wyckoff {'Spring' if direction == 1 else 'UTAD'} · "
                    f"4H EMA100: {htf_s} · ATR≥SMA50 · TP1(1R+BE)={tp1_r:.6g}, TP2(2R)={tp2_r:.6g}"
                )
                last_signal = HawkSignal(
                    symbol=symbol, side=side_s, tag=sig_tag, bar_close_ts=bar_close_ts,
                    entry=ent, sl=sl_r, tp1=tp1_r, tp2=tp2_r, risk_dist=rd, vol_ratio=vr, why_tr=why,
                )

    return last_signal


class HawkLedger:
    """RC Hawk V4.0 için kalıcı SQLite + JSONL Paper kasası (TP1 kısmi + BE + TP2 destekli)."""

    def __init__(
        self,
        db_path: Path,
        jsonl_path: Path,
        start_equity: float = 10.0,
        max_concurrent: int = 4,
        slip_bps: Decimal = DEFAULT_SLIP_BPS,
    ):
        self.db_path = Path(db_path)
        self.jsonl_path = Path(jsonl_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        self.slip_bps = slip_bps
        self._init_db(start_equity, max_concurrent)

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path)
        con.row_factory = sqlite3.Row
        return con

    def _init_db(self, start_equity: float, max_concurrent: int) -> None:
        with self._connect() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS account (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    start_equity REAL NOT NULL,
                    cash_equity REAL NOT NULL,
                    peak_equity REAL NOT NULL,
                    max_concurrent INTEGER NOT NULL,
                    created_ts TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS open_positions (
                    pos_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT UNIQUE NOT NULL,
                    side TEXT NOT NULL,
                    tag TEXT NOT NULL,
                    entry_ts TEXT NOT NULL,
                    entry_price REAL NOT NULL,
                    initial_sl REAL NOT NULL,
                    current_sl REAL NOT NULL,
                    tp1_price REAL NOT NULL,
                    tp2_price REAL NOT NULL,
                    tp1_reached INTEGER NOT NULL DEFAULT 0,
                    qty_initial REAL NOT NULL,
                    qty_remaining REAL NOT NULL,
                    notional_initial REAL NOT NULL,
                    risk_usd REAL NOT NULL,
                    realized_pnl REAL NOT NULL DEFAULT 0.0,
                    fees_paid REAL NOT NULL DEFAULT 0.0,
                    funding_paid REAL NOT NULL DEFAULT 0.0,
                    bars_held INTEGER NOT NULL DEFAULT 0,
                    last_bar_ts TEXT NOT NULL,
                    why_tr TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS closed_trades (
                    trade_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    tag TEXT NOT NULL,
                    entry_ts TEXT NOT NULL,
                    exit_ts TEXT NOT NULL,
                    entry_price REAL NOT NULL,
                    exit_price REAL NOT NULL,
                    initial_sl REAL NOT NULL,
                    tp1_price REAL NOT NULL,
                    tp2_price REAL NOT NULL,
                    tp1_reached INTEGER NOT NULL,
                    qty_initial REAL NOT NULL,
                    notional_initial REAL NOT NULL,
                    risk_usd REAL NOT NULL,
                    gross_pnl REAL NOT NULL,
                    fees REAL NOT NULL,
                    funding REAL NOT NULL,
                    net_pnl REAL NOT NULL,
                    net_r REAL NOT NULL,
                    result TEXT NOT NULL,
                    bars_held INTEGER NOT NULL,
                    why_tr TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS equity_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    cash_equity REAL NOT NULL,
                    mtm_equity REAL NOT NULL,
                    open_count INTEGER NOT NULL,
                    closed_count INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cooldowns (
                    symbol TEXT PRIMARY KEY,
                    until_ts TEXT NOT NULL
                );
                """
            )
            row = con.execute("SELECT id FROM account WHERE id = 1").fetchone()
            if row is None:
                now = datetime.now(timezone.utc).isoformat()
                con.execute(
                    "INSERT INTO account (id, start_equity, cash_equity, peak_equity, max_concurrent, created_ts) VALUES (1, ?, ?, ?, ?, ?)",
                    (start_equity, start_equity, start_equity, max_concurrent, now),
                )
                con.execute(
                    "INSERT INTO equity_history (ts, cash_equity, mtm_equity, open_count, closed_count) VALUES (?, ?, ?, 0, 0)",
                    (now, start_equity, start_equity),
                )

    def _log(self, event: str, payload: dict) -> None:
        rec = {"ts": datetime.now(timezone.utc).isoformat(), "event": event, **payload}
        with self.jsonl_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def get_account(self) -> dict:
        with self._connect() as con:
            return dict(con.execute("SELECT * FROM account WHERE id = 1").fetchone())

    def get_open_positions(self) -> list[HawkPos]:
        with self._connect() as con:
            rows = con.execute("SELECT * FROM open_positions ORDER BY pos_id ASC").fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["tp1_reached"] = bool(d["tp1_reached"])
                out.append(HawkPos(**d))
            return out

    def get_closed_trades(self, limit: int = 100) -> list[ClosedHawkTrade]:
        with self._connect() as con:
            rows = con.execute("SELECT * FROM closed_trades ORDER BY trade_id DESC LIMIT ?", (limit,)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["tp1_reached"] = bool(d["tp1_reached"])
                out.append(ClosedHawkTrade(**d))
            return out

    def get_equity_history(self) -> list[dict]:
        with self._connect() as con:
            return [dict(r) for r in con.execute("SELECT * FROM equity_history ORDER BY id ASC").fetchall()]

    def _apply_slip(self, price: float, side: str, is_entry: bool) -> float:
        s = float(self.slip_bps) / 10000.0
        adverse_up = (side == "LONG" and is_entry) or (side == "SHORT" and not is_entry)
        return price * (1.0 + s) if adverse_up else price * (1.0 - s)

    def process_cycle(
        self,
        size_cfg: ScannerConfig,
        signals: list[HawkSignal],
        frames_15m: dict[str, pd.DataFrame],
        metas: dict[str, MarketMeta],
        batch_funding: dict[str, float],
        hawk_cfg: HawkConfig = HawkConfig(),
        taker_fees: dict[str, Decimal] | None = None,
    ) -> HawkCycleReport:
        opened: list[HawkPos] = []
        closed: list[ClosedHawkTrade] = []
        tp1_hits: list[tuple[str, str, float]] = []
        slip = float(self.slip_bps) / 10000.0
        tf_delta = pd.Timedelta("15min")

        with self._connect() as con:
            acc = dict(con.execute("SELECT * FROM account WHERE id = 1").fetchone())
            cash = float(acc["cash_equity"])
            peak_eq = float(acc["peak_equity"])
            max_conc = int(acc["max_concurrent"])

            # 1) Açık Hawk pozisyonlarını yeni kapanmış 15m barlarıyla güncelle
            for row in con.execute("SELECT * FROM open_positions ORDER BY pos_id ASC").fetchall():
                d = dict(row)
                d["tp1_reached"] = bool(d["tp1_reached"])
                pos = HawkPos(**d)
                df = frames_15m.get(pos.symbol)
                if df is None or df.empty:
                    continue
                taker = float((taker_fees or {}).get(pos.symbol, DEFAULT_TAKER_FEE))
                fr_rate = float(batch_funding.get(pos.symbol, 0.0) or 0.0)
                last_seen = pd.Timestamp(pos.last_bar_ts)
                if last_seen.tzinfo is None:
                    last_seen = last_seen.tz_localize("UTC")

                ts = df["ts"]
                o = df["open"].to_numpy(dtype=float)
                h = df["high"].to_numpy(dtype=float)
                l = df["low"].to_numpy(dtype=float)
                c = df["close"].to_numpy(dtype=float)

                cur_sl = pos.current_sl
                tp1_hit = pos.tp1_reached
                qty_rem = pos.qty_remaining
                real_pnl = pos.realized_pnl
                fees_tot = pos.fees_paid
                fund_tot = pos.funding_paid
                bars_held = pos.bars_held
                new_last_bar = pos.last_bar_ts

                result = ""
                exit_px = 0.0
                exit_ts_str = pos.last_bar_ts
                is_long = pos.side == "LONG"

                for i in range(len(c)):
                    bar_close = pd.Timestamp(ts.iloc[i]) + tf_delta
                    if bar_close <= last_seen:
                        continue
                    new_last_bar = bar_close.isoformat()
                    bars_held += 1

                    # 8 saatlik funding (00:00, 08:00, 16:00 UTC tam saatlerinde)
                    if bar_close.minute == 0 and bar_close.hour in (0, 8, 16) and fr_rate != 0.0:
                        sign = 1.0 if is_long else -1.0
                        fc = sign * fr_rate * (qty_rem * c[i])
                        fund_tot += fc
                        cash -= fc

                    sl_hit = (l[i] <= cur_sl) if is_long else (h[i] >= cur_sl)
                    tp1_touch = (h[i] >= pos.tp1_price) if is_long else (l[i] <= pos.tp1_price)
                    tp2_touch = (h[i] >= pos.tp2_price) if is_long else (l[i] <= pos.tp2_price)
                    timed_out = bars_held >= hawk_cfg.max_trade_bars

                    # Pine Script V4.0 kuralı: aynı mumda SL öncelikli!
                    if sl_hit:
                        if is_long:
                            raw_ex = o[i] if o[i] < cur_sl else cur_sl
                            exit_px = raw_ex * (1.0 - slip)
                        else:
                            raw_ex = o[i] if o[i] > cur_sl else cur_sl
                            exit_px = raw_ex * (1.0 + slip)
                        result = ("TP1 + BE" if hawk_cfg.use_be else "TP1 + STOP") if tp1_hit else "STOP"
                        exit_ts_str = new_last_bar
                        break

                    if (not tp1_hit) and tp1_touch:
                        tp1_hit = True
                        close_q = pos.qty_initial * hawk_cfg.tp1_frac
                        if close_q > 0 and close_q < qty_rem:
                            tp1_px = self._apply_slip(pos.tp1_price, pos.side, is_entry=False)
                            leg1_pnl = (tp1_px - pos.entry_price) * close_q if is_long else (pos.entry_price - tp1_px) * close_q
                            leg1_fee = close_q * tp1_px * taker
                            real_pnl += leg1_pnl
                            fees_tot += leg1_fee
                            cash += leg1_pnl - leg1_fee
                            qty_rem -= close_q
                        if hawk_cfg.use_be:
                            cur_sl = pos.entry_price
                        tp1_hits.append((pos.symbol, pos.side, pos.tp1_price))

                    if tp2_touch:
                        exit_px = self._apply_slip(pos.tp2_price, pos.side, is_entry=False)
                        result = "TP2"
                        exit_ts_str = new_last_bar
                        break

                    if timed_out:
                        exit_px = self._apply_slip(float(c[i]), pos.side, is_entry=False)
                        result = "SÜRE DOLDU"
                        exit_ts_str = new_last_bar
                        break

                if result:
                    leg2_pnl = (exit_px - pos.entry_price) * qty_rem if is_long else (pos.entry_price - exit_px) * qty_rem
                    leg2_fee = qty_rem * exit_px * taker
                    cash += leg2_pnl - leg2_fee
                    gross_tot = real_pnl + leg2_pnl
                    fees_tot += leg2_fee
                    net_tot = gross_tot - fees_tot - fund_tot
                    net_r = net_tot / pos.risk_usd if pos.risk_usd > 0 else 0.0

                    con.execute("DELETE FROM open_positions WHERE pos_id = ?", (pos.pos_id,))
                    cur = con.execute(
                        """
                        INSERT INTO closed_trades (
                            symbol, side, tag, entry_ts, exit_ts, entry_price, exit_price,
                            initial_sl, tp1_price, tp2_price, tp1_reached, qty_initial,
                            notional_initial, risk_usd, gross_pnl, fees, funding, net_pnl,
                            net_r, result, bars_held, why_tr
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            pos.symbol, pos.side, pos.tag, pos.entry_ts, exit_ts_str,
                            pos.entry_price, round(exit_px, 8), pos.initial_sl,
                            pos.tp1_price, pos.tp2_price, int(tp1_hit), pos.qty_initial,
                            pos.notional_initial, pos.risk_usd, round(gross_tot, 4),
                            round(fees_tot, 4), round(fund_tot, 4), round(net_tot, 4),
                            round(net_r, 3), result, bars_held, pos.why_tr,
                        ),
                    )
                    if result == "STOP":
                        cd_until = (pd.Timestamp(exit_ts_str) + tf_delta * hawk_cfg.sl_cooldown).isoformat()
                        con.execute(
                            "INSERT OR REPLACE INTO cooldowns (symbol, until_ts) VALUES (?, ?)",
                            (pos.symbol, cd_until),
                        )
                    ct = ClosedHawkTrade(
                        trade_id=int(cur.lastrowid), symbol=pos.symbol, side=pos.side, tag=pos.tag,
                        entry_ts=pos.entry_ts, exit_ts=exit_ts_str, entry_price=pos.entry_price,
                        exit_price=round(exit_px, 8), initial_sl=pos.initial_sl,
                        tp1_price=pos.tp1_price, tp2_price=pos.tp2_price, tp1_reached=tp1_hit,
                        qty_initial=pos.qty_initial, notional_initial=pos.notional_initial,
                        risk_usd=pos.risk_usd, gross_pnl=round(gross_tot, 4),
                        fees=round(fees_tot, 4), funding=round(fund_tot, 4),
                        net_pnl=round(net_tot, 4), net_r=round(net_r, 3),
                        result=result, bars_held=bars_held, why_tr=pos.why_tr,
                    )
                    closed.append(ct)
                    self._log("HAWK_EXIT", asdict(ct))
                else:
                    con.execute(
                        """
                        UPDATE open_positions
                        SET current_sl = ?, tp1_reached = ?, qty_remaining = ?, realized_pnl = ?,
                            fees_paid = ?, funding_paid = ?, bars_held = ?, last_bar_ts = ?
                        WHERE pos_id = ?
                        """,
                        (cur_sl, int(tp1_hit), qty_rem, round(real_pnl, 4),
                         round(fees_tot, 4), round(fund_tot, 4), bars_held, new_last_bar, pos.pos_id),
                    )

            # 2) Yeni RC Hawk V4.0 girişlerini aç (hacim öncelikli, maks max_conc)
            cur_open = [dict(r) for r in con.execute("SELECT * FROM open_positions").fetchall()]
            open_syms = {r["symbol"] for r in cur_open}
            cd_map = {r["symbol"]: pd.Timestamp(r["until_ts"]) for r in con.execute("SELECT * FROM cooldowns").fetchall()}
            dyn_cfg = ScannerConfig(
                timeframe="15min",
                equity=Decimal(f"{max(cash, 0.0):.4f}"),
                risk_pct=size_cfg.risk_pct,
                max_lev=size_cfg.max_lev,
            )

            for sig in sorted(signals, key=lambda s: -s.vol_ratio):
                if len(open_syms) >= max_conc:
                    break
                if sig.symbol in open_syms:
                    continue
                sig_ts = pd.Timestamp(sig.bar_close_ts)
                if sig.symbol in cd_map and sig_ts <= cd_map[sig.symbol]:
                    continue
                meta = metas.get(sig.symbol)
                if meta is None:
                    continue
                fill_px = self._apply_slip(sig.entry, sig.side, is_entry=True)
                qty_d, not_d, risk_d, _, ok = size_position(fill_px, sig.sl, meta, dyn_cfg)
                if not ok:
                    continue
                taker = float((taker_fees or {}).get(sig.symbol, DEFAULT_TAKER_FEE))
                entry_fee = float(not_d) * taker
                cash -= entry_fee

                cur = con.execute(
                    """
                    INSERT INTO open_positions (
                        symbol, side, tag, entry_ts, entry_price, initial_sl, current_sl,
                        tp1_price, tp2_price, tp1_reached, qty_initial, qty_remaining,
                        notional_initial, risk_usd, realized_pnl, fees_paid, funding_paid,
                        bars_held, last_bar_ts, why_tr
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, 0.0, ?, 0.0, 0, ?, ?)
                    """,
                    (
                        sig.symbol, sig.side, sig.tag, sig.bar_close_ts, round(fill_px, 8),
                        sig.sl, sig.sl, sig.tp1, sig.tp2, float(qty_d), float(qty_d),
                        round(float(not_d), 4), round(float(risk_d), 4), round(entry_fee, 4),
                        sig.bar_close_ts, sig.why_tr,
                    ),
                )
                hp = HawkPos(
                    pos_id=int(cur.lastrowid), symbol=sig.symbol, side=sig.side, tag=sig.tag,
                    entry_ts=sig.bar_close_ts, entry_price=round(fill_px, 8),
                    initial_sl=sig.sl, current_sl=sig.sl, tp1_price=sig.tp1, tp2_price=sig.tp2,
                    tp1_reached=False, qty_initial=float(qty_d), qty_remaining=float(qty_d),
                    notional_initial=round(float(not_d), 4), risk_usd=round(float(risk_d), 4),
                    realized_pnl=0.0, fees_paid=round(entry_fee, 4), funding_paid=0.0,
                    bars_held=0, last_bar_ts=sig.bar_close_ts, why_tr=sig.why_tr,
                )
                opened.append(hp)
                open_syms.add(sig.symbol)
                self._log("HAWK_ENTRY", asdict(hp))

            # 3) MTM equity snapshot
            final_open: list[HawkPos] = []
            upnl = 0.0
            for r in con.execute("SELECT * FROM open_positions ORDER BY pos_id ASC").fetchall():
                d = dict(r)
                d["tp1_reached"] = bool(d["tp1_reached"])
                hp = HawkPos(**d)
                final_open.append(hp)
                df = frames_15m.get(hp.symbol)
                if df is not None and not df.empty:
                    px = float(df["close"].iloc[-1])
                    upnl += (px - hp.entry_price) * hp.qty_remaining if hp.side == "LONG" else (hp.entry_price - px) * hp.qty_remaining

            mtm = cash + upnl
            peak_eq = max(peak_eq, mtm)
            closed_cnt = int(con.execute("SELECT COUNT(*) FROM closed_trades").fetchone()[0])
            con.execute("UPDATE account SET cash_equity = ?, peak_equity = ? WHERE id = 1", (round(cash, 4), round(peak_eq, 4)))
            con.execute(
                "INSERT INTO equity_history (ts, cash_equity, mtm_equity, open_count, closed_count) VALUES (?, ?, ?, ?, ?)",
                (datetime.now(timezone.utc).isoformat(), round(cash, 4), round(mtm, 4), len(final_open), closed_cnt),
            )

        return HawkCycleReport(opened=opened, closed=closed, tp1_hits=tp1_hits, open_positions=final_open)

    def scorecard(self, frames_15m: dict[str, pd.DataFrame] | None = None) -> dict:
        acc = self.get_account()
        opens = self.get_open_positions()
        closed = self.get_closed_trades(limit=5000)
        hist = self.get_equity_history()

        upnl = 0.0
        if frames_15m:
            for p in opens:
                df = frames_15m.get(p.symbol)
                if df is not None and not df.empty:
                    px = float(df["close"].iloc[-1])
                    upnl += (px - p.entry_price) * p.qty_remaining if p.side == "LONG" else (p.entry_price - px) * p.qty_remaining

        cash = float(acc["cash_equity"])
        start = float(acc["start_equity"])
        mtm = cash + upnl
        ret_pct = (mtm / start - 1.0) * 100.0 if start > 0 else 0.0

        peak = start
        max_dd = 0.0
        for h in hist:
            val = float(h["mtm_equity"])
            peak = max(peak, val)
            if peak > 0:
                max_dd = max(max_dd, (peak - val) / peak * 100.0)

        wins = [t for t in closed if t.net_pnl > 0]
        losses = [t for t in closed if t.net_pnl <= 0]
        g_win = sum(t.net_pnl for t in wins)
        g_loss = abs(sum(t.net_pnl for t in losses))
        pf = (g_win / g_loss) if g_loss > 0 else (99.9 if g_win > 0 else 0.0)
        wr = (len(wins) / len(closed) * 100.0) if closed else 0.0

        return {
            "start_equity": round(start, 2),
            "cash_equity": round(cash, 2),
            "unrealized_pnl": round(upnl, 2),
            "mtm_equity": round(mtm, 2),
            "return_pct": round(ret_pct, 2),
            "max_dd_pct": round(max_dd, 2),
            "open_count": len(opens),
            "closed_count": len(closed),
            "win_count": len(wins),
            "loss_count": len(losses),
            "win_rate_pct": round(wr, 1),
            "profit_factor": round(pf, 2),
            "total_net_r": round(sum(t.net_r for t in closed), 2),
            "total_fees": round(sum(t.fees for t in closed), 2),
            "total_funding": round(sum(t.funding for t in closed), 2),
        }
