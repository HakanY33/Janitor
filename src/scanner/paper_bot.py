"""Otomatik Canlı Paper Trading Motoru (S1 4H Donchian + Chandelier Trail).

Gerçek BingX vadeli mum verisi + gerçek borsa hassasiyetleri (`tick`/`step`/`min_cost`) +
gerçek taker komisyonu (%0.05) + 2 bps slippage + funding kesintisi ile sanal kasa yönetir.
Durum SQLite'ta kalıcı tutulur; her karar/işlem append-only JSONL'ye yazılır.

Not: BingX VST demo defteri gerçek piyasadan saptığı için (STATUS.md: VST != gerçek piyasa),
canlı gerçek piyasa verisi üzerinde dürüst maliyetli lokal simülasyon çok daha gerçektir ve
borsa API anahtarı gerektirmez (CLAUDE.md #10).
"""
from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pandas as pd

from src.scanner.s1_donchian import (
    MarketMeta,
    ScannerConfig,
    SignalCard,
    calc_atr,
    round_down_step,
    round_tick,
    size_position,
)
from src.scanner.v4_asymmetric import V4_SIGNAL_KINDS
from src.scanner.v5_hybrid import V5_SIGNAL_KINDS, canonical_underlying, resample_complete_4h_from_tf

DEFAULT_TAKER_FEE = Decimal("0.0005")  # BingX standart taker %0.05 (borsadan da alınabilir)
DEFAULT_SLIP_BPS = Decimal("2")        # 2 bps aleyhte kayma
BE_FEE_BUFFER_PCT = 0.0012             # TP1 sonrası maliyete çekerken %0.12 komisyon+kayma koruma tamponu
ALLOWED_SIGNAL_KINDS = ("S1_BREAKOUT", "S2_MOMENTUM", "S3_FUNDING_SQUEEZE", *V4_SIGNAL_KINDS, *V5_SIGNAL_KINDS)


def plan_ladder_tiers(
    qty: float,
    entry: float,
    tp1: float | None,
    tp2: float | None,
    tp3: float | None,
    meta: MarketMeta | None,
    *,
    single_fallback_tp: float | None = None,
) -> list[tuple[float, float, str]]:
    """BingX min_cost ($2) kuralına göre 3 kademeli (50/25/25), 2 kademeli (50/50) veya tek parça böler."""
    if not tp1 or tp1 <= 0 or qty <= 0 or entry <= 0:
        return []
    min_cost = float(meta.min_cost) if (meta is not None and meta.min_cost > 0) else 2.0
    min_qty = float(meta.min_qty) if (meta is not None and meta.min_qty > 0) else 0.0
    step = meta.step if (meta is not None and meta.step > 0) else Decimal("0")
    qty_d = Decimal(str(qty))

    def _valid(q_f: float) -> bool:
        return q_f > 0 and q_f >= min_qty and (q_f * entry) >= min_cost

    # 1) 3 Parça: %50 TP1, %25 TP2, kalan %25 TP3
    if tp2 and tp3 and step >= 0:
        q1 = float(round_down_step(qty_d * Decimal("0.50"), step)) if step > 0 else qty * 0.50
        q2 = float(round_down_step(qty_d * Decimal("0.25"), step)) if step > 0 else qty * 0.25
        q3 = float(round_down_step(qty_d - Decimal(str(q1)) - Decimal(str(q2)), step)) if step > 0 else (qty - q1 - q2)
        if _valid(q1) and _valid(q2) and _valid(q3):
            return [(q1, tp1, "TP1"), (q2, tp2, "TP2"), (q3, tp3, "TP3")]

    # 2) 2 Parça: %50 TP1, kalan %50 TP2
    if tp2:
        q1 = float(round_down_step(qty_d * Decimal("0.50"), step)) if step > 0 else qty * 0.50
        q2 = float(round_down_step(qty_d - Decimal(str(q1)), step)) if step > 0 else (qty - q1)
        if _valid(q1) and _valid(q2):
            return [(q1, tp1, "TP1"), (q2, tp2, "TP2")]

    # 3) Küçük pozisyon ($2-$4): bölünemiyorsa 2.25R orta hedef (veya tp1) tek seferde kapanır
    full_tp = single_fallback_tp if (single_fallback_tp is not None and single_fallback_tp > 0) else tp1
    return [(qty, full_tp, "TP1_FULL")]


@dataclass
class PaperPos:
    pos_id: int
    symbol: str
    side: str               # "LONG" | "SHORT"
    kind: str               # "S1_BREAKOUT" | "S3_FUNDING_SQUEEZE"
    entry_ts: str           # ISO UTC (kapanmış 4H mum kapanışı)
    entry_price: float      # Slippage dahil fiili giriş
    initial_sl: float
    current_sl: float
    peak: float
    qty: float
    notional: float
    risk_usd: float
    entry_fee: float
    funding_paid: float
    last_bar_ts: str        # En son işlenen 4H bar kapanışı
    breakout_level: float
    vol_ratio: float
    why_tr: str
    take_profit: float | None = None
    exit_mode: str = "TRAIL_1H"
    trail_mult: float = 0.0
    max_hold_hours: int = 0
    tp2: float | None = None
    tp3: float | None = None
    tp1_hit: int = 0
    tp2_hit: int = 0
    qty_initial: float = 0.0
    realized_gross: float = 0.0
    realized_fees: float = 0.0


@dataclass
class ClosedPaperTrade:
    trade_id: int
    symbol: str
    side: str
    kind: str
    entry_ts: str
    exit_ts: str
    entry_price: float
    exit_price: float
    initial_sl: float
    final_sl: float
    qty: float
    notional: float
    risk_usd: float
    gross_pnl: float
    fees: float
    funding: float
    net_pnl: float
    net_r: float
    reason: str             # "TRAIL_WIN" | "STOP_LOSS"
    why_tr: str


@dataclass
class PaperCycleReport:
    ts: str
    opened: list[PaperPos]
    closed: list[ClosedPaperTrade]
    trail_moved: list[tuple[str, str, float, float, float]]  # (symbol, side, old_sl, new_sl, cur_r)
    open_positions: list[PaperPos]
    equity: float
    mtm_equity: float
    unrealized_pnl: float


class PaperLedger:
    """SQLite tabanlı kalıcı sanal portföy + append-only JSONL günlük."""

    def __init__(
        self,
        db_path: Path,
        jsonl_path: Path,
        start_equity: float = 100.0,
        max_concurrent: int = 12,
        taker_fee: Decimal = DEFAULT_TAKER_FEE,
        slip_bps: Decimal = DEFAULT_SLIP_BPS,
        max_total_risk_pct: float = 25.0,
        max_total_notional_lev: float = 15.0,
        max_same_dir: int = 0,
        daily_loss_cap_pct: float = 0.0,
        one_per_coin_day: bool = False,
    ):
        self.db_path = Path(db_path)
        self.jsonl_path = Path(jsonl_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        self.max_concurrent = max_concurrent
        self.taker_fee = taker_fee
        self.slip_bps = slip_bps
        self.max_total_risk_pct = max_total_risk_pct
        self.max_total_notional_lev = max_total_notional_lev
        self.max_same_dir = max_same_dir
        self.daily_loss_cap_pct = daily_loss_cap_pct
        self.one_per_coin_day = one_per_coin_day
        self._init_db(start_equity)

    @staticmethod
    def remaining_risk_usd(pos: PaperPos) -> float:
        """Güncel SL'e göre kalan aşağı yönlü risk (USD). Trail SL girişi geçtiyse (BE+) 0 olur."""
        raw = (
            max(0.0, (pos.entry_price - pos.current_sl) * pos.qty)
            if pos.side == "LONG"
            else max(0.0, (pos.current_sl - pos.entry_price) * pos.qty)
        )
        return min(pos.risk_usd, raw) if pos.risk_usd > 0 else raw

    def _conn(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path)
        con.row_factory = sqlite3.Row
        return con

    def _init_db(self, start_equity: float) -> None:
        with self._conn() as con:
            con.executescript("""
                CREATE TABLE IF NOT EXISTS account (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    start_equity REAL NOT NULL,
                    cash_equity REAL NOT NULL,
                    peak_mtm REAL NOT NULL,
                    max_dd_pct REAL NOT NULL,
                    created_at TEXT NOT NULL,
                    day_key TEXT NOT NULL DEFAULT '',
                    day_start_equity REAL NOT NULL DEFAULT 0.0,
                    daily_stopped_day TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS open_positions (
                    pos_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT UNIQUE NOT NULL,
                    side TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    entry_ts TEXT NOT NULL,
                    entry_price REAL NOT NULL,
                    initial_sl REAL NOT NULL,
                    current_sl REAL NOT NULL,
                    peak REAL NOT NULL,
                    qty REAL NOT NULL,
                    notional REAL NOT NULL,
                    risk_usd REAL NOT NULL,
                    entry_fee REAL NOT NULL,
                    funding_paid REAL NOT NULL,
                    last_bar_ts TEXT NOT NULL,
                    breakout_level REAL NOT NULL,
                    vol_ratio REAL NOT NULL,
                    why_tr TEXT NOT NULL,
                    take_profit REAL DEFAULT NULL,
                    exit_mode TEXT NOT NULL DEFAULT 'TRAIL_1H',
                    trail_mult REAL NOT NULL DEFAULT 0.0,
                    max_hold_hours INTEGER NOT NULL DEFAULT 0,
                    tp2 REAL DEFAULT NULL,
                    tp3 REAL DEFAULT NULL,
                    tp1_hit INTEGER NOT NULL DEFAULT 0,
                    tp2_hit INTEGER NOT NULL DEFAULT 0,
                    qty_initial REAL NOT NULL DEFAULT 0.0,
                    realized_gross REAL NOT NULL DEFAULT 0.0,
                    realized_fees REAL NOT NULL DEFAULT 0.0
                );
                CREATE TABLE IF NOT EXISTS closed_trades (
                    trade_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    entry_ts TEXT NOT NULL,
                    exit_ts TEXT NOT NULL,
                    entry_price REAL NOT NULL,
                    exit_price REAL NOT NULL,
                    initial_sl REAL NOT NULL,
                    final_sl REAL NOT NULL,
                    qty REAL NOT NULL,
                    notional REAL NOT NULL,
                    risk_usd REAL NOT NULL,
                    gross_pnl REAL NOT NULL,
                    fees REAL NOT NULL,
                    funding REAL NOT NULL,
                    net_pnl REAL NOT NULL,
                    net_r REAL NOT NULL,
                    reason TEXT NOT NULL,
                    why_tr TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS equity_history (
                    ts TEXT PRIMARY KEY,
                    cash_equity REAL NOT NULL,
                    mtm_equity REAL NOT NULL,
                    open_count INTEGER NOT NULL
                );
            """)
            # Eski paper_bot.db şemaları için geriye dönük güvenli sütun göçü (mevcut işlemleri korur)
            pos_cols = {r["name"] for r in con.execute("PRAGMA table_info(open_positions)").fetchall()}
            for col_name, col_def in (
                ("take_profit", "REAL DEFAULT NULL"),
                ("exit_mode", "TEXT NOT NULL DEFAULT 'TRAIL_1H'"),
                ("trail_mult", "REAL NOT NULL DEFAULT 0.0"),
                ("max_hold_hours", "INTEGER NOT NULL DEFAULT 0"),
                ("tp2", "REAL DEFAULT NULL"),
                ("tp3", "REAL DEFAULT NULL"),
                ("tp1_hit", "INTEGER NOT NULL DEFAULT 0"),
                ("tp2_hit", "INTEGER NOT NULL DEFAULT 0"),
                ("qty_initial", "REAL NOT NULL DEFAULT 0.0"),
                ("realized_gross", "REAL NOT NULL DEFAULT 0.0"),
                ("realized_fees", "REAL NOT NULL DEFAULT 0.0"),
            ):
                if col_name not in pos_cols:
                    con.execute(f"ALTER TABLE open_positions ADD COLUMN {col_name} {col_def}")
            acc_cols = {r["name"] for r in con.execute("PRAGMA table_info(account)").fetchall()}
            for col_name, col_def in (
                ("day_key", "TEXT NOT NULL DEFAULT ''"),
                ("day_start_equity", "REAL NOT NULL DEFAULT 0.0"),
                ("daily_stopped_day", "TEXT NOT NULL DEFAULT ''"),
            ):
                if col_name not in acc_cols:
                    con.execute(f"ALTER TABLE account ADD COLUMN {col_name} {col_def}")

            row = con.execute("SELECT id FROM account WHERE id = 1").fetchone()
            if row is None:
                now = datetime.now(timezone.utc).isoformat()
                con.execute(
                    "INSERT INTO account (id, start_equity, cash_equity, peak_mtm, max_dd_pct, created_at, day_key, day_start_equity, daily_stopped_day) "
                    "VALUES (1, ?, ?, ?, 0.0, ?, ?, ?, '')",
                    (start_equity, start_equity, start_equity, now, now[:10], start_equity),
                )
                con.execute(
                    "INSERT OR REPLACE INTO equity_history (ts, cash_equity, mtm_equity, open_count) VALUES (?, ?, ?, 0)",
                    (now, start_equity, start_equity),
                )

    def _log_event(self, event_type: str, payload: dict) -> None:
        rec = {"ts": datetime.now(timezone.utc).isoformat(), "event": event_type, **payload}
        with open(self.jsonl_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def get_account(self) -> dict:
        with self._conn() as con:
            row = con.execute("SELECT * FROM account WHERE id = 1").fetchone()
            return dict(row)

    def get_open_positions(self) -> list[PaperPos]:
        with self._conn() as con:
            rows = con.execute("SELECT * FROM open_positions ORDER BY pos_id ASC").fetchall()
            return [PaperPos(**dict(r)) for r in rows]

    def get_closed_trades(self, limit: int = 200) -> list[ClosedPaperTrade]:
        with self._conn() as con:
            rows = con.execute("SELECT * FROM closed_trades ORDER BY trade_id DESC LIMIT ?", (limit,)).fetchall()
            return [ClosedPaperTrade(**dict(r)) for r in rows]

    def get_equity_history(self) -> list[dict]:
        with self._conn() as con:
            rows = con.execute("SELECT * FROM equity_history ORDER BY ts ASC").fetchall()
            return [dict(r) for r in rows]

    def _apply_slip(self, price: float, side: str, opening: bool) -> float:
        adverse_up = (side == "LONG") == opening
        shift = price * float(self.slip_bps) / 10000.0
        return price + shift if adverse_up else price - shift

    def process_cycle(
        self,
        cfg: ScannerConfig,
        signals: list[SignalCard],
        frames: dict[str, pd.DataFrame],
        metas: dict[str, MarketMeta],
        funding_map: dict[str, float],
        taker_fees: dict[str, Decimal] | None = None,
    ) -> PaperCycleReport:
        """Tek bir 4H tarama döngüsünde:
        1) Açık pozisyonları yeni kapanan 4H mumlarına göre günceller (SL / Chandelier Trail / Funding).
        2) Boş slot varsa yeni S1/S3 sinyallerine RankVOL sırasıyla otomatik sanal giriş yapar.
        3) MTM equity, maks drawdown ve geçmiş eğrisini kaydeder.
        """
        now_iso = datetime.now(timezone.utc).isoformat()
        opened: list[PaperPos] = []
        closed: list[ClosedPaperTrade] = []
        trail_moved: list[tuple[str, str, float, float, float]] = []

        acc = self.get_account()
        cash_eq = float(acc["cash_equity"])
        open_list = self.get_open_positions()

        # Döngü UTC gün anahtarı (canlıda bugün, çevrimdışı testlerde en güncel mum günü)
        today_key = now_iso[:10]
        if signals:
            today_key = signals[0].bar_close_ts[:10]
        elif frames:
            latest_ts = max(
                (pd.Timestamp(df["ts"].iloc[-1]) + pd.Timedelta(cfg.timeframe) for df in frames.values() if df is not None and not df.empty),
                default=None,
            )
            if latest_ts is not None:
                today_key = latest_ts.strftime("%Y-%m-%d")

        day_key = str(acc.get("day_key") or "")
        day_start_eq = float(acc.get("day_start_equity") or 0.0)
        daily_stopped_day = str(acc.get("daily_stopped_day") or "")
        if day_key != today_key or day_start_eq <= 0.0:
            day_key = today_key
            day_start_eq = cash_eq
            if daily_stopped_day != today_key:
                daily_stopped_day = ""

        # ── 1) AÇIK POZİSYONLARI GÜNCELLE / KAPAT ───────────────────────────
        with self._conn() as con:
            for pos in open_list:
                df = frames.get(pos.symbol)
                if df is None or df.empty:
                    continue
                meta = metas.get(pos.symbol)
                tick = meta.tick if meta is not None else Decimal("0")
                taker = float((taker_fees or {}).get(pos.symbol, self.taker_fee))

                o = df["open"].to_numpy(dtype=float)
                h = df["high"].to_numpy(dtype=float)
                l = df["low"].to_numpy(dtype=float)
                c = df["close"].to_numpy(dtype=float)
                ts = df["ts"]
                a = calc_atr(h, l, c, cfg.atr_len)

                # TRAIL_4H pozisyonları için tam kapanmış 4H mumlarından 4H ATR(14) tablosu
                atr4_by_close: dict[pd.Timestamp, float] = {}
                if pos.exit_mode == "TRAIL_4H":
                    tf_norm = "30min" if cfg.timeframe in ("30m", "30min") else cfg.timeframe
                    d4 = resample_complete_4h_from_tf(df, tf=tf_norm)
                    if not d4.empty:
                        a4_arr = calc_atr(
                            d4["high"].to_numpy(dtype=float),
                            d4["low"].to_numpy(dtype=float),
                            d4["close"].to_numpy(dtype=float),
                            cfg.atr_len,
                        )
                        for j in range(len(d4)):
                            if not math.isnan(a4_arr[j]):
                                atr4_by_close[pd.Timestamp(d4["ts"].iloc[j]) + pd.Timedelta("4h")] = float(a4_arr[j])

                last_seen = pd.Timestamp(pos.last_bar_ts)
                if last_seen.tzinfo is None:
                    last_seen = last_seen.tz_localize("UTC")
                opened_dt = pd.Timestamp(pos.entry_ts)
                if opened_dt.tzinfo is None:
                    opened_dt = opened_dt.tz_localize("UTC")
                risk_dist = abs(pos.entry_price - pos.initial_sl)
                eff_trail_mult = pos.trail_mult if pos.trail_mult > 0 else cfg.trail_mult

                cur_sl = pos.current_sl
                old_sl = pos.current_sl
                peak = pos.peak
                cur_qty = pos.qty
                init_qty = pos.qty_initial if pos.qty_initial > 0 else pos.qty
                tp1_done = bool(pos.tp1_hit)
                tp2_done = bool(pos.tp2_hit)
                real_gross = pos.realized_gross
                real_fees = pos.realized_fees
                funding_paid = pos.funding_paid
                stopped = False
                exit_reason_override: str | None = None
                exit_px_raw = cur_sl
                exit_ts_str = pos.last_bar_ts
                new_last_bar = pos.last_bar_ts
                mid_fb = None
                if pos.take_profit and pos.tp2:
                    raw_mid = (pos.take_profit + pos.tp2) / 2.0
                    mid_fb = float(round_tick(Decimal(str(raw_mid)), tick)) if tick > 0 else raw_mid
                ladder_tiers = (
                    plan_ladder_tiers(
                        init_qty, pos.entry_price, pos.take_profit, pos.tp2, pos.tp3, meta,
                        single_fallback_tp=mid_fb,
                    )
                    if pos.exit_mode == "LADDER_3TP"
                    else []
                )

                tf_norm_td = "30min" if cfg.timeframe in ("30m", "30min") else cfg.timeframe
                tf_delta = pd.Timedelta(tf_norm_td)
                for i in range(len(c)):
                    bar_close = pd.Timestamp(ts.iloc[i]) + tf_delta
                    if bar_close <= last_seen or (pos.exit_mode == "TRAIL_1H" and math.isnan(a[i])):
                        continue
                    new_last_bar = bar_close.isoformat()

                    # Her 8 saatte bir funding kesintisi (00:00, 08:00, 16:00 UTC)
                    if bar_close.hour in (0, 8, 16) and bar_close.minute == 0:
                        fr = funding_map.get(pos.symbol, 0.0)
                        sign = 1.0 if pos.side == "LONG" else -1.0
                        funding_paid += (cur_qty * float(c[i])) * fr * sign

                    hours_held = (bar_close - opened_dt).total_seconds() / 3600.0

                    # ── A0) LADDER_3TP MODU (v5.0 1.5R %50+BE / 3.0R %25 / 4.5R %25) ──
                    if pos.exit_mode == "LADDER_3TP":
                        d_s = 1.0 if pos.side == "LONG" else -1.0
                        sl_gap = (o[i] <= cur_sl) if pos.side == "LONG" else (o[i] >= cur_sl)
                        sl_hit = (l[i] <= cur_sl) if pos.side == "LONG" else (h[i] >= cur_sl)
                        if sl_gap or sl_hit:
                            exit_px_raw = float(o[i]) if sl_gap else cur_sl
                            exit_ts_str = new_last_bar
                            exit_reason_override = "TP2_BE" if tp2_done else ("TP1_BE" if tp1_done else "STOP_LOSS")
                            stopped = True
                            break

                        # Tek parçalı küçük pozisyon (<$4): 1.5R'de %100 kapanır
                        if len(ladder_tiers) == 1:
                            _, tp1_px, _ = ladder_tiers[0]
                            t1_touch = (h[i] >= tp1_px) if pos.side == "LONG" else (l[i] <= tp1_px)
                            if t1_touch:
                                stopped, exit_px_raw, exit_ts_str, exit_reason_override = True, tp1_px, new_last_bar, "TAKE_PROFIT"
                                break
                        elif len(ladder_tiers) >= 2:
                            q1, tp1_px, _ = ladder_tiers[0]
                            q2, tp2_px, _ = ladder_tiers[1]
                            t1_touch = (h[i] >= tp1_px) if pos.side == "LONG" else (l[i] <= tp1_px)
                            t2_touch = (h[i] >= tp2_px) if pos.side == "LONG" else (l[i] <= tp2_px)

                            if (not tp1_done) and t1_touch and q1 < cur_qty:
                                fill_1 = self._apply_slip(tp1_px, pos.side, opening=False)
                                real_gross += q1 * d_s * (fill_1 - pos.entry_price)
                                real_fees += q1 * fill_1 * taker
                                cur_qty = round(cur_qty - q1, 8)
                                tp1_done = True
                                raw_be = pos.entry_price * (1.0 + d_s * BE_FEE_BUFFER_PCT)
                                be_rounded = float(round_tick(Decimal(str(raw_be)), tick)) if tick > 0 else raw_be
                                cur_sl = max(cur_sl, be_rounded) if pos.side == "LONG" else min(cur_sl, be_rounded)

                            if tp1_done and len(ladder_tiers) == 2 and t2_touch:
                                stopped, exit_px_raw, exit_ts_str, exit_reason_override = True, tp2_px, new_last_bar, "TP2_WIN"
                                break

                            if tp1_done and len(ladder_tiers) == 3:
                                _, tp3_px, _ = ladder_tiers[2]
                                t3_touch = (h[i] >= tp3_px) if pos.side == "LONG" else (l[i] <= tp3_px)
                                if (not tp2_done) and t2_touch and q2 < cur_qty:
                                    fill_2 = self._apply_slip(tp2_px, pos.side, opening=False)
                                    real_gross += q2 * d_s * (fill_2 - pos.entry_price)
                                    real_fees += q2 * fill_2 * taker
                                    cur_qty = round(cur_qty - q2, 8)
                                    tp2_done = True
                                if tp2_done and t3_touch:
                                    stopped, exit_px_raw, exit_ts_str, exit_reason_override = True, tp3_px, new_last_bar, "TP3_WIN"
                                    break

                        if pos.max_hold_hours > 0 and hours_held >= pos.max_hold_hours:
                            stopped, exit_px_raw, exit_ts_str, exit_reason_override = True, float(c[i]), new_last_bar, "TIME_STOP"
                            break
                        continue

                    # ── A) FIXED_TP MODU (V4_SWP_1H_SHORT, V4_S4_FLUSH_4H_LONG) ──
                    if pos.exit_mode == "FIXED_TP":
                        if pos.side == "LONG":
                            if o[i] <= cur_sl:
                                stopped, exit_px_raw, exit_ts_str, exit_reason_override = True, float(o[i]), new_last_bar, "STOP_LOSS"
                                break
                            if l[i] <= cur_sl:
                                stopped, exit_px_raw, exit_ts_str, exit_reason_override = True, cur_sl, new_last_bar, "STOP_LOSS"
                                break
                            if pos.take_profit is not None and h[i] >= pos.take_profit:
                                stopped, exit_px_raw, exit_ts_str, exit_reason_override = True, float(pos.take_profit), new_last_bar, "TAKE_PROFIT"
                                break
                        else:
                            if o[i] >= cur_sl:
                                stopped, exit_px_raw, exit_ts_str, exit_reason_override = True, float(o[i]), new_last_bar, "STOP_LOSS"
                                break
                            if h[i] >= cur_sl:
                                stopped, exit_px_raw, exit_ts_str, exit_reason_override = True, cur_sl, new_last_bar, "STOP_LOSS"
                                break
                            if pos.take_profit is not None and l[i] <= pos.take_profit:
                                stopped, exit_px_raw, exit_ts_str, exit_reason_override = True, float(pos.take_profit), new_last_bar, "TAKE_PROFIT"
                                break
                        if pos.max_hold_hours > 0 and hours_held >= pos.max_hold_hours:
                            stopped, exit_px_raw, exit_ts_str, exit_reason_override = True, float(c[i]), new_last_bar, "TIME_STOP"
                            break
                        continue

                    # ── B) TRAIL_1H & TRAIL_4H MODLARI ──
                    # Gap-fill gerçekçiliği: açılış stopun ötesindeyse açılıştan dol
                    if pos.side == "LONG":
                        if o[i] <= cur_sl:
                            stopped, exit_px_raw, exit_ts_str = True, float(o[i]), new_last_bar
                            break
                        if l[i] <= cur_sl:
                            stopped, exit_px_raw, exit_ts_str = True, cur_sl, new_last_bar
                            break
                        peak = max(peak, float(h[i]))
                        if pos.exit_mode == "TRAIL_4H":
                            a4_val = atr4_by_close.get(bar_close)
                            if a4_val is not None:
                                cand_sl = max(cur_sl, peak - eff_trail_mult * a4_val)
                                cur_sl = float(round_tick(Decimal(str(cand_sl)), tick)) if tick > 0 else cand_sl
                        else:
                            cand_sl = max(cur_sl, peak - eff_trail_mult * float(a[i]))
                            cur_sl = float(round_tick(Decimal(str(cand_sl)), tick)) if tick > 0 else cand_sl
                        cur_r = (float(c[i]) - pos.entry_price) / risk_dist if risk_dist > 0 else 0.0
                    else:
                        if o[i] >= cur_sl:
                            stopped, exit_px_raw, exit_ts_str = True, float(o[i]), new_last_bar
                            break
                        if h[i] >= cur_sl:
                            stopped, exit_px_raw, exit_ts_str = True, cur_sl, new_last_bar
                            break
                        peak = min(peak, float(l[i]))
                        if pos.exit_mode == "TRAIL_4H":
                            a4_val = atr4_by_close.get(bar_close)
                            if a4_val is not None:
                                cand_sl = min(cur_sl, peak + eff_trail_mult * a4_val)
                                cur_sl = float(round_tick(Decimal(str(cand_sl)), tick)) if tick > 0 else cand_sl
                        else:
                            cand_sl = min(cur_sl, peak + eff_trail_mult * float(a[i]))
                            cur_sl = float(round_tick(Decimal(str(cand_sl)), tick)) if tick > 0 else cand_sl
                        cur_r = (pos.entry_price - float(c[i])) / risk_dist if risk_dist > 0 else 0.0

                    # Ölü İşlem Kesici (Time-Stop): N saat/bar sonra kâr < +0.5R ise slotu boşalt
                    if pos.max_hold_hours > 0:
                        if hours_held >= pos.max_hold_hours and cur_r < 0.5:
                            stopped, exit_reason_override, exit_px_raw, exit_ts_str = True, "TIME_STOP", float(c[i]), new_last_bar
                            break
                    elif cfg.time_stop_bars > 0:
                        bars_held = int((bar_close - opened_dt) // tf_delta)
                        if bars_held >= cfg.time_stop_bars and cur_r < 0.5:
                            stopped = True
                            exit_reason_override = "TIME_STOP"
                            exit_px_raw = float(c[i])
                            exit_ts_str = new_last_bar
                            break

                if stopped:
                    exit_fill = self._apply_slip(exit_px_raw, pos.side, opening=False)
                    d_sign = 1.0 if pos.side == "LONG" else -1.0
                    rem_gross = cur_qty * d_sign * (exit_fill - pos.entry_price)
                    rem_fee = cur_qty * exit_fill * taker
                    gross = real_gross + rem_gross
                    total_fees = pos.entry_fee + real_fees + rem_fee
                    # Giriş komisyonu açılışta nakitten düşülmemişti, kapanışta toplam net nakde işlenir
                    net_pnl = gross - total_fees - funding_paid
                    net_r = (net_pnl / pos.risk_usd) if pos.risk_usd > 0 else 0.0
                    reason = exit_reason_override or ("TRAIL_WIN" if gross > 0 else "STOP_LOSS")

                    cash_eq += net_pnl
                    cur = con.execute(
                        "INSERT INTO closed_trades (symbol, side, kind, entry_ts, exit_ts, entry_price, exit_price, "
                        "initial_sl, final_sl, qty, notional, risk_usd, gross_pnl, fees, funding, net_pnl, net_r, reason, why_tr) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            pos.symbol, pos.side, pos.kind, pos.entry_ts, exit_ts_str,
                            pos.entry_price, round(exit_fill, 8), pos.initial_sl, cur_sl,
                            init_qty, round(init_qty * pos.entry_price, 4), pos.risk_usd,
                            round(gross, 4), round(total_fees, 4), round(funding_paid, 4),
                            round(net_pnl, 4), round(net_r, 3), reason, pos.why_tr,
                        ),
                    )
                    con.execute("DELETE FROM open_positions WHERE pos_id = ?", (pos.pos_id,))
                    ct = ClosedPaperTrade(
                        trade_id=int(cur.lastrowid), symbol=pos.symbol, side=pos.side, kind=pos.kind,
                        entry_ts=pos.entry_ts, exit_ts=exit_ts_str, entry_price=pos.entry_price,
                        exit_price=round(exit_fill, 8), initial_sl=pos.initial_sl, final_sl=cur_sl,
                        qty=init_qty, notional=round(init_qty * pos.entry_price, 4), risk_usd=pos.risk_usd,
                        gross_pnl=round(gross, 4), fees=round(total_fees, 4), funding=round(funding_paid, 4),
                        net_pnl=round(net_pnl, 4), net_r=round(net_r, 3), reason=reason, why_tr=pos.why_tr,
                    )
                    closed.append(ct)
                    self._log_event("PAPER_EXIT", asdict(ct))
                else:
                    new_sl = float(round_tick(Decimal(str(cur_sl)), tick)) if tick > 0 else cur_sl
                    moved = (new_sl > old_sl) if pos.side == "LONG" else (new_sl < old_sl)
                    if not moved:
                        new_sl = old_sl
                    con.execute(
                        "UPDATE open_positions SET current_sl = ?, peak = ?, qty = ?, notional = ?, "
                        "tp1_hit = ?, tp2_hit = ?, realized_gross = ?, realized_fees = ?, funding_paid = ?, last_bar_ts = ? "
                        "WHERE pos_id = ?",
                        (
                            new_sl, peak, cur_qty, round(cur_qty * pos.entry_price, 4),
                            int(tp1_done), int(tp2_done), round(real_gross, 6), round(real_fees, 6),
                            funding_paid, new_last_bar, pos.pos_id,
                        ),
                    )
                    if moved:
                        last_c = float(c[-1])
                        d_s = 1.0 if pos.side == "LONG" else -1.0
                        rd = abs(pos.entry_price - pos.initial_sl)
                        cur_r = (d_s * (last_c - pos.entry_price) / rd) if rd > 0 else 0.0
                        trail_moved.append((pos.symbol, pos.side, old_sl, new_sl, round(cur_r, 2)))
                        self._log_event("TRAIL_MOVE", {
                            "symbol": pos.symbol, "side": pos.side, "old_sl": old_sl, "new_sl": new_sl, "cur_r": round(cur_r, 2),
                        })

            # Günlük zarar freni kontrolü (gece 00:00 UTC'ye kadar yeni işlem kilidi)
            if (
                self.daily_loss_cap_pct > 0.0
                and day_start_eq > 0.0
                and ((day_start_eq - cash_eq) / day_start_eq * 100.0) >= self.daily_loss_cap_pct
            ):
                if daily_stopped_day != today_key:
                    daily_stopped_day = today_key
                    self._log_event("PAPER_DAILY_CAP_HIT", {
                        "day": today_key,
                        "day_start_eq": round(day_start_eq, 4),
                        "cash_eq": round(cash_eq, 4),
                        "cap_pct": self.daily_loss_cap_pct,
                    })

            # ── 2) YENİ SİNYALLERE OTOMATİK SANAL GİRİŞ (RankVOL + Portföy Risk/Kontrat Tavanı) ──
            cur_open = [PaperPos(**dict(r)) for r in con.execute("SELECT * FROM open_positions").fetchall()]
            open_syms = {p.symbol for p in cur_open}
            open_underlyings = {canonical_underlying(p.symbol) for p in cur_open}
            open_rem_risk = sum(self.remaining_risk_usd(p) for p in cur_open)
            open_notional = sum(p.notional for p in cur_open)
            risk_cap_usd = cash_eq * (self.max_total_risk_pct / 100.0) if self.max_total_risk_pct > 0 else 0.0
            notional_cap_usd = cash_eq * self.max_total_notional_lev if self.max_total_notional_lev > 0 else 0.0

            # Coin başına günde maks 1 işlem kontrolü için bugün açılmış semboller
            traded_today_syms: set[str] = set()
            if self.one_per_coin_day:
                for p in cur_open:
                    if p.entry_ts[:10] == today_key:
                        traded_today_syms.add(p.symbol)
                rows_td = con.execute(
                    "SELECT DISTINCT symbol FROM closed_trades WHERE substr(entry_ts, 1, 10) = ?",
                    (today_key,),
                ).fetchall()
                for r in rows_td:
                    traded_today_syms.add(str(r["symbol"]))

            # Aynı bar kapanışında zaten kapanmış veya daha önce girilmiş sembolleri kontrol et
            dyn_cfg = ScannerConfig(
                timeframe=cfg.timeframe,
                don_len=cfg.don_len, atr_len=cfg.atr_len, vol_sma_len=cfg.vol_sma_len,
                init_mult=cfg.init_mult, trail_mult=cfg.trail_mult,
                regime_mode=cfg.regime_mode, regime_len=cfg.regime_len,
                equity=Decimal(str(max(cash_eq, 0.01))), risk_pct=cfg.risk_pct,
                max_lev=cfg.max_lev, near_pct=cfg.near_pct,
                min_vol_ratio=cfg.min_vol_ratio, enable_s3=cfg.enable_s3,
                time_stop_bars=cfg.time_stop_bars, enable_momentum=cfg.enable_momentum,
                min_own_adx4=cfg.min_own_adx4, max_ext_atr=cfg.max_ext_atr, min_stop_pct=cfg.min_stop_pct,
                engine_mode=cfg.engine_mode, max_floor_risk_pct=cfg.max_floor_risk_pct,
            )

            for sig in signals:
                if sig.kind not in ALLOWED_SIGNAL_KINDS:
                    continue
                if self.daily_loss_cap_pct > 0.0 and daily_stopped_day == today_key:
                    self._log_event("PAPER_SKIP_DAILY_CAP", {"symbol": sig.symbol, "side": sig.side, "day": today_key})
                    break
                if len(cur_open) >= self.max_concurrent:
                    self._log_event("PAPER_SKIP_CAP", {"symbol": sig.symbol, "side": sig.side, "cap": self.max_concurrent})
                    break
                if sig.symbol in open_syms:
                    continue
                cand_under = canonical_underlying(sig.symbol)
                if cand_under in open_underlyings:
                    self._log_event("PAPER_SKIP_DUP_ASSET", {"symbol": sig.symbol, "underlying": cand_under})
                    continue
                if self.one_per_coin_day and sig.symbol in traded_today_syms:
                    self._log_event("PAPER_SKIP_COIN_DAY", {"symbol": sig.symbol, "side": sig.side, "day": today_key})
                    continue
                if self.max_same_dir > 0:
                    risky_same_dir = sum(
                        1 for p in cur_open if p.side == sig.side and self.remaining_risk_usd(p) > 1e-9
                    )
                    if risky_same_dir >= self.max_same_dir:
                        self._log_event("PAPER_SKIP_SAME_DIR_CAP", {
                            "symbol": sig.symbol, "side": sig.side,
                            "risky_same_dir": risky_same_dir, "cap": self.max_same_dir,
                        })
                        continue
                meta = metas.get(sig.symbol)
                if meta is None:
                    continue
                entry_fill = self._apply_slip(sig.entry, sig.side, opening=True)
                qty_d, not_d, risk_d, _, ok = size_position(entry_fill, sig.initial_sl, meta, dyn_cfg)
                if not ok:
                    self._log_event("PAPER_SKIP_MIN", {"symbol": sig.symbol, "side": sig.side, "notional": float(not_d)})
                    continue
                cand_risk = float(risk_d)
                cand_notional = float(not_d)
                if risk_cap_usd > 0 and (open_rem_risk + cand_risk) > risk_cap_usd + 1e-6:
                    self._log_event("PAPER_SKIP_RISK_CAP", {
                        "symbol": sig.symbol, "side": sig.side,
                        "open_risk_usd": round(open_rem_risk, 4),
                        "cand_risk_usd": round(cand_risk, 4),
                        "cap_usd": round(risk_cap_usd, 4),
                    })
                    continue
                if notional_cap_usd > 0 and (open_notional + cand_notional) > notional_cap_usd + 1e-6:
                    self._log_event("PAPER_SKIP_NOTIONAL_CAP", {
                        "symbol": sig.symbol, "side": sig.side,
                        "open_notional_usd": round(open_notional, 4),
                        "cand_notional_usd": round(cand_notional, 4),
                        "cap_usd": round(notional_cap_usd, 4),
                    })
                    continue
                taker = float((taker_fees or {}).get(sig.symbol, self.taker_fee))
                entry_fee = cand_notional * taker
                df = frames.get(sig.symbol)
                init_peak = float(df["high"].iloc[-1]) if (df is not None and not df.empty and sig.side == "LONG") else (
                    float(df["low"].iloc[-1]) if (df is not None and not df.empty) else entry_fill
                )
                cur = con.execute(
                    "INSERT INTO open_positions (symbol, side, kind, entry_ts, entry_price, initial_sl, current_sl, "
                    "peak, qty, notional, risk_usd, entry_fee, funding_paid, last_bar_ts, breakout_level, vol_ratio, why_tr, "
                    "take_profit, exit_mode, trail_mult, max_hold_hours, tp2, tp3, tp1_hit, tp2_hit, qty_initial, realized_gross, realized_fees) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0.0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, 0.0, 0.0)",
                    (
                        sig.symbol, sig.side, sig.kind, sig.bar_close_ts,
                        round(entry_fill, 8), sig.initial_sl, sig.initial_sl,
                        init_peak, float(qty_d), round(cand_notional, 4), round(cand_risk, 4),
                        round(entry_fee, 4), sig.bar_close_ts, sig.breakout_level, sig.vol_ratio, sig.why_tr,
                        sig.take_profit, sig.exit_mode, sig.trail_mult_override, sig.max_hold_hours,
                        sig.tp2, sig.tp3, float(qty_d),
                    ),
                )
                new_pos = PaperPos(
                    pos_id=int(cur.lastrowid), symbol=sig.symbol, side=sig.side, kind=sig.kind,
                    entry_ts=sig.bar_close_ts, entry_price=round(entry_fill, 8),
                    initial_sl=sig.initial_sl, current_sl=sig.initial_sl, peak=init_peak,
                    qty=float(qty_d), notional=round(cand_notional, 4), risk_usd=round(cand_risk, 4),
                    entry_fee=round(entry_fee, 4), funding_paid=0.0, last_bar_ts=sig.bar_close_ts,
                    breakout_level=sig.breakout_level, vol_ratio=sig.vol_ratio, why_tr=sig.why_tr,
                    take_profit=sig.take_profit, exit_mode=sig.exit_mode,
                    trail_mult=sig.trail_mult_override, max_hold_hours=sig.max_hold_hours,
                    tp2=sig.tp2, tp3=sig.tp3, qty_initial=float(qty_d),
                )
                cur_open.append(new_pos)
                open_syms.add(sig.symbol)
                open_underlyings.add(cand_under)
                traded_today_syms.add(sig.symbol)
                open_rem_risk += self.remaining_risk_usd(new_pos)
                open_notional += new_pos.notional
                opened.append(new_pos)
                self._log_event("PAPER_ENTRY", asdict(new_pos))

            # ── 3) MTM EQUITY & DRAWDOWN GÜNCELLE ───────────────────────────
            unreal = 0.0
            for p in cur_open:
                df = frames.get(p.symbol)
                if df is None or df.empty:
                    continue
                last_px = float(df["close"].iloc[-1])
                d_s = 1.0 if p.side == "LONG" else -1.0
                unreal += (p.realized_gross - p.realized_fees) + p.qty * d_s * (last_px - p.entry_price) - p.entry_fee - p.funding_paid

            mtm_eq = cash_eq + unreal
            peak_mtm = max(float(acc["peak_mtm"]), mtm_eq)
            dd_pct = ((peak_mtm - mtm_eq) / peak_mtm * 100.0) if peak_mtm > 0 else 0.0
            max_dd = max(float(acc["max_dd_pct"]), dd_pct)

            con.execute(
                "UPDATE account SET cash_equity = ?, peak_mtm = ?, max_dd_pct = ?, day_key = ?, day_start_equity = ?, daily_stopped_day = ? WHERE id = 1",
                (round(cash_eq, 4), round(peak_mtm, 4), round(max_dd, 3), day_key, round(day_start_eq, 4), daily_stopped_day),
            )
            con.execute(
                "INSERT OR REPLACE INTO equity_history (ts, cash_equity, mtm_equity, open_count) VALUES (?, ?, ?, ?)",
                (now_iso, round(cash_eq, 4), round(mtm_eq, 4), len(cur_open)),
            )

        return PaperCycleReport(
            ts=now_iso,
            opened=opened,
            closed=closed,
            trail_moved=trail_moved,
            open_positions=self.get_open_positions(),
            equity=round(cash_eq, 2),
            mtm_equity=round(mtm_eq, 2),
            unrealized_pnl=round(unreal, 2),
        )

    def scorecard(self, frames: dict[str, pd.DataFrame] | None = None) -> dict:
        """Günlük kontrol için eksiksiz performans karnesi."""
        acc = self.get_account()
        open_pos = self.get_open_positions()
        closed = self.get_closed_trades(limit=5000)

        unreal = 0.0
        for p in open_pos:
            if frames and p.symbol in frames and not frames[p.symbol].empty:
                last_px = float(frames[p.symbol]["close"].iloc[-1])
                d_s = 1.0 if p.side == "LONG" else -1.0
                unreal += (p.realized_gross - p.realized_fees) + p.qty * d_s * (last_px - p.entry_price) - p.entry_fee - p.funding_paid

        n = len(closed)
        wins = [t for t in closed if t.net_pnl > 0]
        losses = [t for t in closed if t.net_pnl <= 0]
        wr = (len(wins) / n * 100.0) if n else 0.0
        win_sum = sum(t.net_pnl for t in wins)
        loss_sum = -sum(t.net_pnl for t in losses)
        pf = (win_sum / loss_sum) if loss_sum > 0 else (float("inf") if win_sum > 0 else 0.0)
        tot_r = sum(t.net_r for t in closed)
        tot_fees = sum(t.fees for t in closed)
        tot_fund = sum(t.funding for t in closed)

        cash_eq = float(acc["cash_equity"])
        start_eq = float(acc["start_equity"])
        mtm_eq = cash_eq + unreal
        ret_pct = ((mtm_eq / start_eq) - 1.0) * 100.0 if start_eq > 0 else 0.0
        open_rem_risk = sum(self.remaining_risk_usd(p) for p in open_pos)
        open_notional = sum(p.notional for p in open_pos)
        open_risk_pct = (open_rem_risk / cash_eq * 100.0) if cash_eq > 0 else 0.0
        open_notional_lev = (open_notional / cash_eq) if cash_eq > 0 else 0.0
        open_long_risky = sum(1 for p in open_pos if p.side == "LONG" and self.remaining_risk_usd(p) > 1e-9)
        open_short_risky = sum(1 for p in open_pos if p.side == "SHORT" and self.remaining_risk_usd(p) > 1e-9)

        return {
            "start_equity": round(start_eq, 2),
            "cash_equity": round(cash_eq, 2),
            "mtm_equity": round(mtm_eq, 2),
            "unrealized_pnl": round(unreal, 2),
            "return_pct": round(ret_pct, 2),
            "max_dd_pct": round(float(acc["max_dd_pct"]), 2),
            "open_count": len(open_pos),
            "open_long_risky": open_long_risky,
            "open_short_risky": open_short_risky,
            "open_risk_usd": round(open_rem_risk, 2),
            "open_risk_pct": round(open_risk_pct, 1),
            "open_notional_usd": round(open_notional, 2),
            "open_notional_lev": round(open_notional_lev, 2),
            "closed_count": n,
            "win_count": len(wins),
            "loss_count": len(losses),
            "win_rate_pct": round(wr, 1),
            "profit_factor": round(pf, 2) if not math.isinf(pf) else 99.0,
            "total_net_r": round(tot_r, 2),
            "total_fees": round(tot_fees, 2),
            "total_funding": round(tot_fund, 2),
            "daily_stopped": bool(acc.get("daily_stopped_day") and acc.get("daily_stopped_day") == acc.get("day_key")),
            "created_at": acc["created_at"],
        }
