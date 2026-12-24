"""Janitor Multi-Model Quant Lab — Canonical 40-Coin Zero-Look-Ahead Benchmark Harness.

Bu modül, farklı yapay zeka modellerinin (Opus, GPT, Gemini vb.) ürettiği strateji ve
risk/çıkış iyileştirmelerini **tam olarak aynı, dürüst ve tekrarlanabilir** şartlarda
ölçmek için tek resmi hakemdir (`CLAUDE.md` #1, #2, #3, #9).

Kurallar (Sabit — Değiştirilmez):
  - Evren: 40 gerçek BingX USDT perpetual coin (`data/bingx/`):
      1) Train20 : İlk 20 likit coin, ilk %80 dönem (~17 ay)
      2) OOS20   : Aynı 20 coin, son %20 görülmemiş dönem (~4 ay)
      3) Cold20  : Tamamen farklı 20 soğuk altcoin, tam dönem (~21 ay)
  - Maliyet: %100 Taker komisyonu (gerçek `fees.json`) + 2 bps slippage (ve 6 bps 3× stres)
    + gerçek 8 saatlik BingX fonlama eğrisi + gap-fill stop gerçekçiliği.
  - Aynı mumda SL/TP çakışması HER ZAMAN SL (aleyhe) çözülür.
  - Sıfır look-ahead: üst zaman dilimi sinyalleri yalnızca `close_ts <= bar_close_ts`
    koşuluyla hizalanır (`align_regime`).

Kullanım:
  python -m scripts.eval_lab --baseline
  python -m scripts.eval_lab --baseline --save-baseline
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

from src.backtest.costs import build_cost_model
from src.backtest.loader import TRAIN_FRAC
from src.data import collect
from src.scanner.s1_donchian import calc_atr, ema, rma, sma

BASELINE_JSON = Path("docs/model_reviews/baseline_v21.json")


# ── Strictly Causal Helpers ──────────────────────────────────────────────────

def resample_ohlcv(df: pd.DataFrame, tf: str) -> pd.DataFrame:
    """Strictly left-labeled causal OHLCV resampling."""
    r = df.set_index("ts").resample(tf, label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    )
    return r.dropna(subset=["open", "high", "low", "close"]).reset_index()


def align_regime(
    bar_close_ts: pd.Series,
    ref_df: pd.DataFrame,
    ref_vals: np.ndarray,
    ref_tf: pd.Timedelta,
) -> np.ndarray:
    """Align strictly closed bars of `ref_df` (`ref_close <= bar_close`) onto target timestamps."""
    ref_close = (ref_df["ts"] + ref_tf).dt.tz_convert("UTC").dt.tz_localize(None).to_numpy(dtype="datetime64[ns]")
    tgt_close = bar_close_ts.dt.tz_convert("UTC").dt.tz_localize(None).to_numpy(dtype="datetime64[ns]")
    idx = np.searchsorted(ref_close, tgt_close, side="right") - 1
    out = np.full(len(bar_close_ts), np.nan, dtype=float)
    valid = idx >= 0
    out[valid] = ref_vals[idx[valid]]
    return out


def fast_funding_cost(
    cost_model,
    symbol: str,
    side: str,
    notional: float,
    start: pd.Timestamp,
    end: pd.Timestamp,
) -> float:
    """Exact BingX funding PnL cost (positive = paid by trader, negative = received)."""
    curve = cost_model.funding.get(symbol)
    if curve is None or end <= start:
        return 0.0
    sign = 1.0 if side == "LONG" else -1.0
    s_ns = np.datetime64(start.tz_convert("UTC").tz_localize(None), "ns")
    e_ns = np.datetime64(end.tz_convert("UTC").tz_localize(None), "ns")
    if not len(curve.times):
        step_ns = np.timedelta64(int(curve.interval.value), "ns")
        cnt = int((e_ns - s_ns) // step_ns)
        return notional * curve.imputed_rate * max(cnt, 0)
    times_ns = getattr(curve, "_times_ns", None)
    if times_ns is None:
        times_ns = curve.times.astype("datetime64[ns]")
        curve._times_ns = times_ns
    t0, t1 = times_ns[0], times_ns[-1]
    i0 = int(np.searchsorted(times_ns, s_ns, side="right"))
    i1 = int(np.searchsorted(times_ns, e_ns, side="right"))
    measured_cost = float(np.sum(curve.rates[i0:i1])) * sign * notional if i1 > i0 else 0.0
    step_ns = int(curve.interval.value)
    imp_cnt = 0
    if s_ns < t0:
        hi = min(e_ns, t0 - np.timedelta64(step_ns, "ns"))
        if hi > s_ns:
            imp_cnt += int((hi.astype("int64") - s_ns.astype("int64")) // step_ns) + 1
    if e_ns > t1:
        lo = max(s_ns, t1)
        if e_ns > lo:
            imp_cnt += int((e_ns.astype("int64") - lo.astype("int64")) // step_ns)
    return measured_cost + imp_cnt * curve.imputed_rate * notional


def score_trade_r(
    cm,
    symbol: str,
    side: int,
    ent: float,
    init_sl: float,
    exit_px: float,
    ent_ts: pd.Timestamp,
    exit_ts: pd.Timestamp,
    slip_bps: float = 2.0,
    partial_tp: tuple[float, float, pd.Timestamp] | None = None,
    tag: str = "S1",
    vol_ratio: float = 1.0,
) -> dict | None:
    """Compute realistic 100%-taker + slippage + funding net R for a single trade.

    Args:
        partial_tp: optional `(frac_closed, tp1_price, tp1_ts)` for partial take-profit leg.
    """
    rd = abs(ent - init_sl)
    if rd <= 0 or ent <= 0:
        return None
    qty = 1.0 / rd
    d_s = 1.0 if side == 1 else -1.0
    side_str = "LONG" if side == 1 else "SHORT"
    taker = float(cm.fees[symbol].taker)
    slip = slip_bps / 10000.0
    stop_pct = rd / ent * 100.0

    if partial_tp is not None:
        frac, tp1_px, tp1_ts = partial_tp
        q1, q2 = qty * frac, qty * (1.0 - frac)
        gross_r = q1 * d_s * (tp1_px - ent) + q2 * d_s * (exit_px - ent)
        fee_r = (qty * ent + q1 * tp1_px + q2 * exit_px) * taker
        slip_r = (qty * ent + q1 * tp1_px + q2 * exit_px) * slip
        fund_r = (
            fast_funding_cost(cm, symbol, side_str, q1 * ent, ent_ts, tp1_ts)
            + fast_funding_cost(cm, symbol, side_str, q2 * ent, ent_ts, exit_ts)
        )
    else:
        gross_r = qty * d_s * (exit_px - ent)
        fee_r = qty * (ent + exit_px) * taker
        slip_r = qty * (ent + exit_px) * slip
        fund_r = fast_funding_cost(cm, symbol, side_str, qty * ent, ent_ts, exit_ts)

    return {
        "symbol": symbol,
        "side": side_str,
        "tag": tag,
        "vol_ratio": round(vol_ratio, 3),
        "entry_ts": ent_ts,
        "exit_ts": exit_ts,
        "stop_pct": round(stop_pct, 3),
        "gross_r": gross_r,
        "net_r": gross_r - fee_r - slip_r - fund_r,
        "fee_r": fee_r,
        "slip_r": slip_r,
        "fund_r": fund_r,
    }


# ── Dataset Container ────────────────────────────────────────────────────────

@dataclass
class Dataset40:
    orig20: list[str]
    cold20: list[str]
    cm_orig: object
    cm_cold: object
    d30m: dict[str, pd.DataFrame]
    d1h: dict[str, pd.DataFrame]
    d4h: dict[str, pd.DataFrame]
    split_ts: dict[str, pd.Timestamp]

    @property
    def btc_1h(self) -> pd.DataFrame:
        return self.d1h["BTC/USDT:USDT"]

    @property
    def btc_4h(self) -> pd.DataFrame:
        return self.d4h["BTC/USDT:USDT"]

    def cost_model(self, sym: str):
        return self.cm_orig if sym in self.orig20 else self.cm_cold


def load_dataset(include_30m: bool = False) -> Dataset40:
    """Load the canonical 40 BingX coins from `data/bingx/`."""
    orig20 = json.loads(Path("data/bingx/liquidity.json").read_text(encoding="utf-8"))["symbols"]
    cold20 = json.loads(Path("data/bingx/liquidity_soguk.json").read_text(encoding="utf-8"))["symbols"]
    cm_o = build_cost_model(orig20, "bingx")
    cm_s = build_cost_model(cold20, "bingx")

    d30m: dict[str, pd.DataFrame] = {}
    d1h: dict[str, pd.DataFrame] = {}
    d4h: dict[str, pd.DataFrame] = {}
    split_ts: dict[str, pd.Timestamp] = {}

    for sym in orig20 + cold20:
        r30 = collect.read_parquet("bingx", sym, "30m")
        if include_30m:
            d30m[sym] = r30
        d1h[sym] = resample_ohlcv(r30, "1h")
        d4h[sym] = resample_ohlcv(r30, "4h")
        if sym in orig20:
            split_ts[sym] = r30["ts"].iloc[int(len(r30) * TRAIN_FRAC) - 1]

    return Dataset40(
        orig20=orig20, cold20=cold20, cm_orig=cm_o, cm_cold=cm_s,
        d30m=d30m, d1h=d1h, d4h=d4h, split_ts=split_ts,
    )


# ── Portfolio Metrics & Promotion Gate ───────────────────────────────────────

def summarize_trades(
    trades: list[dict],
    risk_pct: float = 0.015,
    max_conc: int = 10,
    max_same_dir: int = 0,
) -> dict:
    """Compute portfolio metrics + symbol-month block bootstrap 95% CI."""
    if not trades:
        return {"n": 0, "wr": 0.0, "pf": 0.0, "net_r": 0.0, "eq100": 100.0, "mdd": 0.0, "calmar": 0.0, "ci95": [0.0, 0.0]}

    nr = [t["net_r"] for t in trades]
    gr = [t["gross_r"] for t in trades]
    fr = [t["fee_r"] + t["slip_r"] + t["fund_r"] for t in trades]
    wins = [x for x in nr if x > 0]
    loss = [x for x in nr if x <= 0]
    pf = sum(wins) / (-sum(loss)) if loss and sum(loss) < 0 else 9.9
    days = max((max(t["exit_ts"] for t in trades) - min(t["entry_ts"] for t in trades)).days, 1)

    ordered = sorted(trades, key=lambda t: (t["entry_ts"], -float(t.get("vol_ratio", 0.0))))
    eq, pk, mdd = 100.0, 100.0, 0.0
    taken: list[dict] = []
    open_pos: list[tuple[pd.Timestamp, str, float, float]] = []  # (exit_ts, side, risk_usd_at_entry, net_r)

    def _flush_until(cutoff: pd.Timestamp | None) -> None:
        nonlocal eq, pk, mdd, open_pos
        due = sorted([p for p in open_pos if cutoff is None or p[0] <= cutoff], key=lambda p: p[0])
        open_pos = [p for p in open_pos if not (cutoff is None or p[0] <= cutoff)]
        for _, _, r_usd, r_mult in due:
            eq = max(eq + r_usd * r_mult, 0.01)
            pk = max(pk, eq)
            mdd = max(mdd, (pk - eq) / pk if pk > 0 else 0.0)

    for t in ordered:
        _flush_until(t["entry_ts"])
        if len(open_pos) >= max_conc:
            continue
        if max_same_dir > 0 and sum(1 for _, sd, _, _ in open_pos if sd == t["side"]) >= max_same_dir:
            continue
        taken.append(t)
        open_pos.append((t["exit_ts"], t["side"], eq * risk_pct, t["net_r"]))
    _flush_until(None)

    cagr = ((eq / 100.0) ** (365.0 / days) - 1.0) if eq > 0.01 else -1.0
    calmar = (cagr / mdd) if mdd > 1e-6 else (99.0 if cagr > 0 else 0.0)

    blocks: dict[tuple[str, str], float] = {}
    for t in trades:
        k = (t["symbol"], t["entry_ts"].strftime("%Y-%m"))
        blocks[k] = blocks.get(k, 0.0) + t["net_r"]
    bv = np.array(list(blocks.values()), dtype=float)
    rng = np.random.default_rng(20261224)
    idx = rng.integers(0, len(bv), size=(3000, len(bv)))
    bs = bv[idx].sum(axis=1)
    ci = [round(float(np.percentile(bs, 2.5)), 1), round(float(np.percentile(bs, 97.5)), 1)]

    long_r = sum(t["net_r"] for t in trades if t["side"] == "LONG")
    short_r = sum(t["net_r"] for t in trades if t["side"] == "SHORT")
    cost_drag_pct = (sum(fr) / max(sum(gr), 1e-9) * 100.0) if sum(gr) > 0 else 999.0

    return {
        "n": len(trades),
        "taken_n": len(taken),
        "per_day_20": round(len(trades) / days, 2),
        "wr": round(len(wins) / len(trades) * 100.0, 1),
        "pf": round(pf, 2),
        "gross_r": round(sum(gr), 1),
        "net_r": round(sum(nr), 1),
        "mean_r": round(statistics.mean(nr), 3),
        "long_r": round(long_r, 1),
        "short_r": round(short_r, 1),
        "cost_drag_pct": round(cost_drag_pct, 1),
        "eq100": round(eq, 1),
        "mdd": round(mdd * 100.0, 1),
        "calmar": round(calmar, 2),
        "ci95": ci,
    }


def evaluate_strategy(
    name: str,
    ds: Dataset40,
    run_symbol_fn: Callable[[str, Dataset40, float], list[dict]],
    risk_pct: float = 0.015,
    max_conc: int = 10,
    max_same_dir: int = 0,
) -> dict:
    """Evaluate a candidate strategy across Train20/OOS20/Cold20 at BOTH 2 bps and 6 bps."""
    out = {"name": name, "bps2": {}, "bps6": {}}
    for slip_key, slip_bps in (("bps2", 2.0), ("bps6", 6.0)):
        tr, oo, cd = [], [], []
        for sym in ds.orig20:
            for t in run_symbol_fn(sym, ds, slip_bps):
                (tr if t["entry_ts"] < ds.split_ts[sym] else oo).append(t)
        for sym in ds.cold20:
            cd.extend(run_symbol_fn(sym, ds, slip_bps))
        out[slip_key] = {
            "Tr20": summarize_trades(tr, risk_pct=risk_pct, max_conc=max_conc, max_same_dir=max_same_dir),
            "OO20": summarize_trades(oo, risk_pct=risk_pct, max_conc=max_conc, max_same_dir=max_same_dir),
            "Cd20": summarize_trades(cd, risk_pct=risk_pct, max_conc=max_conc, max_same_dir=max_same_dir),
        }
    return out


def check_promotion_gate(cand: dict, base: dict | None = None) -> tuple[bool, list[str]]:
    """Verify the 5 institutional promotion gates for Janitor v3.0."""
    reasons: list[str] = []
    b2, b6 = cand["bps2"], cand["bps6"]

    # Gate 1: CI95 > 0 on all 3 splits at 2 bps
    for sp in ("Tr20", "OO20", "Cd20"):
        ci_lo = b2[sp]["ci95"][0]
        if ci_lo <= 0:
            reasons.append(f"G1 FAIL: {sp} CI95_low={ci_lo:+.1f}R <= 0")

    # Gate 2: Survives 3x slippage (6 bps) with PF >= 1.30 on OOS20 & Cold20
    for sp in ("OO20", "Cd20"):
        if b6[sp]["pf"] < 1.30:
            reasons.append(f"G2 FAIL: 6bp {sp} PF={b6[sp]['pf']:.2f} < 1.30")

    # Gate 3: Both LONG and SHORT net positive across Tr20 + Cd20
    tot_l = b2["Tr20"]["long_r"] + b2["Cd20"]["long_r"]
    tot_s = b2["Tr20"]["short_r"] + b2["Cd20"]["short_r"]
    if tot_l <= 0 or tot_s <= 0:
        reasons.append(f"G3 FAIL: tek yön bağımlılığı (LONG={tot_l:+.1f}R, SHORT={tot_s:+.1f}R)")

    # Gate 4: Beats baseline on OOS20 AND Cold20 (either higher Calmar OR higher PF with >=90% Net R)
    if base is not None:
        for sp in ("OO20", "Cd20"):
            c_m, b_m = b2[sp], base["bps2"][sp]
            better_calmar = c_m["calmar"] > b_m["calmar"]
            better_pf = (c_m["pf"] > b_m["pf"]) and (c_m["net_r"] >= b_m["net_r"] * 0.90)
            better_r_same_dd = (c_m["net_r"] > b_m["net_r"]) and (c_m["mdd"] <= b_m["mdd"] + 1.0)
            if not (better_calmar or better_pf or better_r_same_dd):
                reasons.append(
                    f"G4 FAIL: {sp} bazın gerisinde (PF {c_m['pf']} vs {b_m['pf']}, "
                    f"Calmar {c_m['calmar']} vs {b_m['calmar']}, DD {c_m['mdd']}% vs {b_m['mdd']}%)"
                )

    return (len(reasons) == 0), reasons


def print_result_table(res: dict, base: dict | None = None) -> None:
    print(f"\n=== {res['name']} ===", flush=True)
    for slip_lbl, blk in (("2 bps", res["bps2"]), ("6 bps (3x)", res["bps6"])):
        for sp in ("Tr20", "OO20", "Cd20"):
            s = blk[sp]
            print(
                f"  {slip_lbl:10s} | {sp} | n={s['n']:4d} ({s['per_day_20']:4.2f}/d) | "
                f"WR {s['wr']:4.1f}% | PF {s['pf']:4.2f} | Net {s['net_r']:+6.1f}R "
                f"(L:{s['long_r']:+5.1f} S:{s['short_r']:+5.1f}) | $100->{s['eq100']:7.1f} | "
                f"DD {s['mdd']:4.1f}% | Cal {s['calmar']:5.2f} | Drag {s['cost_drag_pct']:4.1f}% | "
                f"CI [{s['ci95'][0]:+5.1f},{s['ci95'][1]:+5.1f}]",
                flush=True,
            )
    passed, reasons = check_promotion_gate(res, base)
    status = "PASS" if passed else "FAIL -> " + " ; ".join(reasons)
    print(f"  [GATE] {status}", flush=True)


# ── Current Production Champion: Janitor S1 v2.1 ─────────────────────────────

def run_janitor_v21_symbol(
    sym: str,
    ds: Dataset40,
    slip_bps: float = 2.0,
    *,
    min_stop_pct: float = 0.0,
    be_trigger_r: float = 0.0,
    be_fee_buffer_r: float = 0.05,
    partial_tp_r: float = 0.0,
    partial_frac: float = 0.5,
    partial_move_be: bool = True,
    trail_mult: float = 3.5,
    init_mult: float = 2.5,
    time_stop_bars: int = 24,
) -> list[dict]:
    """Exact causal simulation of current production Janitor S1 v2.1 (+ optional Track A/B knobs)."""
    df1h = ds.d1h[sym]
    btc1h, btc4 = ds.btc_1h, ds.btc_4h
    cm = ds.cost_model(sym)

    o = df1h["open"].to_numpy(dtype=float)
    h = df1h["high"].to_numpy(dtype=float)
    l = df1h["low"].to_numpy(dtype=float)
    c = df1h["close"].to_numpy(dtype=float)
    v = df1h["volume"].to_numpy(dtype=float)
    ts = df1h["ts"]
    tf = pd.Timedelta("1h")

    a = calc_atr(h, l, c, 14)
    a_sma = sma(a, 50)
    v20 = sma(v, 20)
    hi60 = pd.Series(h).shift(1).rolling(60).max().to_numpy()
    lo60 = pd.Series(l).shift(1).rolling(60).min().to_numpy()
    hi20 = pd.Series(h).shift(1).rolling(20).max().to_numpy()
    lo20 = pd.Series(l).shift(1).rolling(20).min().to_numpy()

    bc = btc4["close"].to_numpy(dtype=float)
    be = ema(bc, 50)
    bb = (bc > be).astype(float)
    bb[np.isnan(be)] = np.nan
    reg_btc = align_regime(ts + tf, btc4, bb, pd.Timedelta("4h"))

    own4 = ds.d4h[sym]
    oc = own4["close"].to_numpy(dtype=float)
    oe = ema(oc, 50)
    ob = (oc > oe).astype(float)
    ob[np.isnan(oe)] = np.nan
    reg_own = align_regime(ts + tf, own4, ob, pd.Timedelta("4h"))

    b1c = btc1h["close"].to_numpy(dtype=float)
    b1e = ema(b1c, 10)
    b1b = (b1c > b1e).astype(float)
    b1b[np.isnan(b1e)] = np.nan
    reg_b1 = align_regime(ts + tf, btc1h, b1b, tf)

    trades: list[dict] = []
    active = False
    side = 0
    tag = "S1"
    ent = init_sl = sl = peak = rd = ent_vr = 0.0
    ent_ts = None
    ent_i = 0
    tp1_info = None

    for i in range(62, len(c)):
        t_close = pd.Timestamp(ts.iloc[i]) + tf
        if active:
            hit = False
            exit_px = sl
            # 1) Same-bar SL check ALWAYS first (pessimistic)
            if side == 1:
                if o[i] <= sl:
                    hit, exit_px = True, o[i]
                elif l[i] <= sl:
                    hit, exit_px = True, sl
                else:
                    peak = max(peak, h[i])
                    if partial_tp_r > 0 and tp1_info is None:
                        tp1_px = ent + partial_tp_r * rd
                        if h[i] >= tp1_px:
                            tp1_info = (partial_frac, tp1_px, t_close)
                            if partial_move_be:
                                sl = max(sl, ent + be_fee_buffer_r * rd)
                    if be_trigger_r > 0 and (peak - ent) >= be_trigger_r * rd:
                        sl = max(sl, ent + be_fee_buffer_r * rd)
                    sl = max(sl, peak - trail_mult * a[i])
                    if time_stop_bars > 0 and (i - ent_i) >= time_stop_bars and (c[i] - ent) / rd < 0.5:
                        hit, exit_px = True, c[i]
            else:
                if o[i] >= sl:
                    hit, exit_px = True, o[i]
                elif h[i] >= sl:
                    hit, exit_px = True, sl
                else:
                    peak = min(peak, l[i])
                    if partial_tp_r > 0 and tp1_info is None:
                        tp1_px = ent - partial_tp_r * rd
                        if l[i] <= tp1_px:
                            tp1_info = (partial_frac, tp1_px, t_close)
                            if partial_move_be:
                                sl = min(sl, ent - be_fee_buffer_r * rd)
                    if be_trigger_r > 0 and (ent - peak) >= be_trigger_r * rd:
                        sl = min(sl, ent - be_fee_buffer_r * rd)
                    sl = min(sl, peak + trail_mult * a[i])
                    if time_stop_bars > 0 and (i - ent_i) >= time_stop_bars and (ent - c[i]) / rd < 0.5:
                        hit, exit_px = True, c[i]

            if hit:
                rec = score_trade_r(cm, sym, side, ent, init_sl, exit_px, ent_ts, t_close, slip_bps=slip_bps, partial_tp=tp1_info, tag=tag, vol_ratio=ent_vr)
                if rec:
                    trades.append(rec)
                active = False
                tp1_info = None

        if active or math.isnan(a[i]) or math.isnan(a_sma[i]) or math.isnan(hi60[i]) or math.isnan(v20[i]) or v20[i] <= 0:
            continue

        vr = v[i] / v20[i]
        trig = 0
        cand_tag = "S1"

        # 1) S1 v2.0 (Dual 4H EMA50 + ATR exp + Vol >= 1.2x + Donchian60)
        if a[i] >= a_sma[i] and vr >= 1.2 and (not math.isnan(reg_btc[i])) and (not math.isnan(reg_own[i])):
            if reg_btc[i] == 1.0 and reg_own[i] == 1.0 and c[i] > hi60[i]:
                trig = 1
            elif reg_btc[i] == 0.0 and reg_own[i] == 0.0 and c[i] < lo60[i]:
                trig = -1

        # 2) S2_MOMENTUM V-Reversal (Vol >= 3.5x + Body >= 1.5xATR + 20-bar break + BTC 1H EMA10)
        if trig == 0 and a[i] >= a_sma[i] and vr >= 3.5 and (not math.isnan(reg_b1[i])):
            body = abs(c[i] - o[i])
            rng = max(h[i] - l[i], 1e-12)
            if body >= 1.5 * a[i]:
                if c[i] > o[i] and (h[i] - c[i]) <= 0.25 * rng and reg_b1[i] == 1.0 and c[i] > hi20[i]:
                    trig, cand_tag = 1, "S2_MOM"
                elif c[i] < o[i] and (c[i] - l[i]) <= 0.25 * rng and reg_b1[i] == 0.0 and c[i] < lo20[i]:
                    trig, cand_tag = -1, "S2_MOM"

        if trig != 0:
            cand_sl = c[i] - trig * init_mult * a[i]
            stop_pct = abs(c[i] - cand_sl) / c[i] * 100.0 if c[i] > 0 else 0.0
            if min_stop_pct > 0 and stop_pct < min_stop_pct:
                continue
            active, side, tag = True, trig, cand_tag
            ent = c[i]
            init_sl = sl = cand_sl
            rd = abs(ent - init_sl)
            peak = h[i] if trig == 1 else l[i]
            ent_ts = t_close
            ent_i = i
            ent_vr = vr
            tp1_info = None

    return trades


def main() -> int:
    ap = argparse.ArgumentParser(description="Janitor Multi-Model Quant Lab Benchmark")
    ap.add_argument("--baseline", action="store_true", help="Mevcut şampiyon Janitor S1 v2.1 baz skorunu hesapla")
    ap.add_argument("--save-baseline", action="store_true", help="Baz skorunu docs/model_reviews/baseline_v21.json olarak kaydet")
    ap.add_argument("--track-ab", action="store_true", help="Track A (min_stop_pct) & Track B (BE+fee / Partial Runner) deneylerini koş")
    args = ap.parse_args()

    if not args.baseline and not args.track_ab:
        ap.print_help()
        return 0

    print("[LAB] 40 BingX coini (1H & 4H) yükleniyor...", flush=True)
    ds = load_dataset()
    base = evaluate_strategy("Janitor_S1_v2.1_Baseline", ds, run_janitor_v21_symbol)
    print_result_table(base)

    if args.save_baseline:
        BASELINE_JSON.parent.mkdir(parents=True, exist_ok=True)
        BASELINE_JSON.write_text(json.dumps(base, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\n[LAB] Resmi baz kaydedildi -> {BASELINE_JSON}")

    if args.track_ab:
        experiments = [
            ("A1_MinStop_1.2pct",          dict(min_stop_pct=1.2)),
            ("A2_MinStop_1.5pct",          dict(min_stop_pct=1.5)),
            ("B1_FeeBE_at_1.5R",           dict(be_trigger_r=1.5, be_fee_buffer_r=0.06)),
            ("B2_FeeBE_at_2.0R",           dict(be_trigger_r=2.0, be_fee_buffer_r=0.06)),
            ("B3_Partial30_at_2.0R_BE",    dict(partial_tp_r=2.0, partial_frac=0.30, partial_move_be=True, be_fee_buffer_r=0.06)),
            ("B4_Partial50_at_2.0R_BE",    dict(partial_tp_r=2.0, partial_frac=0.50, partial_move_be=True, be_fee_buffer_r=0.06)),
            ("B5_Partial30_at_2.5R_NoBE",  dict(partial_tp_r=2.5, partial_frac=0.30, partial_move_be=False)),
            ("D1_SameDirCap_4",            dict(_max_same_dir=4)),
            ("D2_SameDirCap_5",            dict(_max_same_dir=5)),
        ]
        for nm, kw in experiments:
            kw_copy = dict(kw)
            msd = kw_copy.pop("_max_same_dir", 0)
            res = evaluate_strategy(
                nm, ds,
                lambda s, d, sl, _kw=kw_copy: run_janitor_v21_symbol(s, d, sl, **_kw),
                max_same_dir=msd,
            )
            print_result_table(res, base=base)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
