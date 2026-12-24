"""Gemini Carbon — Independent 4-Split Quant Audit & Structural v3.0 Study.

Tests structural hypotheses across ALL 4 datasets:
  - Tr20  (2024-12 -> 2026-05, 20 liquid coins)
  - OO20  (2026-05 -> 2026-09, 20 liquid coins)
  - Cd20  (2025-01 -> 2026-09, 20 unseen altcoins)
  - Fr40  (2026-09-26 -> 2026-12-24, 40 coins, true Q4 2026 post-design holdout!)

Strictly zero look-ahead, real BingX taker fees + real/imputed funding + gap-fill stops,
evaluated at 6 bps (3x slippage stress) AND 2 bps, using TRUE entry-time event-ordered
portfolio equity accounting (fixing eval_lab's exit-time compounding bias).
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

from scripts.eval_lab import align_regime, load_dataset, resample_ohlcv, score_trade_r
from src.scanner.s1_donchian import calc_atr, ema, rma, sma

FRESH_DIR = Path("data/fresh_1h")
HOLDOUT_START = pd.Timestamp("2026-09-26", tz="UTC")
OUT_JSON = Path("docs/model_reviews/gemini_carbon_results.json")


def calc_adx(h: np.ndarray, l: np.ndarray, c: np.ndarray, n: int = 14) -> np.ndarray:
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


def calc_er(c: np.ndarray, n: int = 20) -> np.ndarray:
    """Kaufman Efficiency Ratio in [0, 1]: |c[t] - c[t-n]| / sum_{k=1..n} |c[t-k+1] - c[t-k]|."""
    s = pd.Series(c)
    net = (s - s.shift(n)).abs()
    path = s.diff().abs().rolling(n, min_periods=n).sum()
    return np.divide(net.to_numpy(), path.to_numpy(), out=np.full(len(c), np.nan), where=path.to_numpy() > 1e-12)


def load_fresh_40(symbols: list[str]) -> tuple[dict[str, pd.DataFrame], dict[str, pd.DataFrame]]:
    d1h, d4h = {}, {}
    for sym in symbols:
        fp = FRESH_DIR / (sym.replace("/", "-").replace(":", "-") + ".parquet")
        if fp.exists():
            df = pd.read_parquet(fp)
            df["ts"] = pd.to_datetime(df["ts"], utc=True)
            d1h[sym] = df
            d4h[sym] = resample_ohlcv(df, "4h")
    return d1h, d4h


def precompute_pack(d_tf: dict[str, pd.DataFrame], d4h: dict[str, pd.DataFrame], tf_str: str) -> dict:
    """Precompute strictly causal arrays once per dataset & timeframe for fast grid-free testing."""
    tf = pd.Timedelta(tf_str)
    btc_tf = d_tf["BTC/USDT:USDT"]
    btc4 = d4h["BTC/USDT:USDT"]

    bc4 = btc4["close"].to_numpy(dtype=float)
    be50 = ema(bc4, 50)
    bb50 = np.where(np.isnan(be50), np.nan, (bc4 > be50).astype(float))
    b_adx4 = calc_adx(btc4["high"].to_numpy(float), btc4["low"].to_numpy(float), bc4, 14)
    b_er4 = calc_er(bc4, 20)

    bc1 = btc_tf["close"].to_numpy(dtype=float)
    be10 = ema(bc1, 10)
    bb10 = np.where(np.isnan(be10), np.nan, (bc1 > be10).astype(float))
    ret_bars = 18 if tf_str == "4h" else 72  # 72 hours causal return
    b_ret72 = pd.Series(bc1).pct_change(ret_bars).to_numpy(dtype=float)

    pack = {}
    for sym, df in d_tf.items():
        o = df["open"].to_numpy(dtype=float)
        h = df["high"].to_numpy(dtype=float)
        l = df["low"].to_numpy(dtype=float)
        c = df["close"].to_numpy(dtype=float)
        v = df["volume"].to_numpy(dtype=float)
        ts = df["ts"]
        t_close = ts + tf

        a = calc_atr(h, l, c, 14)
        a_sma = sma(a, 50)
        v20 = sma(v, 20)

        own4 = d4h[sym]
        oc4 = own4["close"].to_numpy(dtype=float)
        oe50 = ema(oc4, 50)
        ob50 = np.where(np.isnan(oe50), np.nan, (oc4 > oe50).astype(float))
        o_adx4 = calc_adx(own4["high"].to_numpy(float), own4["low"].to_numpy(float), oc4, 14)
        o_er4 = calc_er(oc4, 20)

        hs = pd.Series(h).shift(1)
        ls = pd.Series(l).shift(1)
        dons = {}
        for dl in (20, 40, 55, 60, 96, 120, 168):
            dons[dl] = (hs.rolling(dl).max().to_numpy(), ls.rolling(dl).min().to_numpy())

        c_ret72 = pd.Series(c).pct_change(ret_bars).to_numpy(dtype=float)
        b_ret_aligned = align_regime(t_close, btc_tf, b_ret72, tf)

        pack[sym] = {
            "o": o, "h": h, "l": l, "c": c, "v": v, "ts": ts, "tf": tf,
            "a": a, "a_sma": a_sma, "v20": v20, "dons": dons,
            "er_tf": calc_er(c, 20),
            "reg_btc4": align_regime(t_close, btc4, bb50, pd.Timedelta("4h")),
            "adx_btc4": align_regime(t_close, btc4, b_adx4, pd.Timedelta("4h")),
            "er_btc4": align_regime(t_close, btc4, b_er4, pd.Timedelta("4h")),
            "reg_own4": align_regime(t_close, own4, ob50, pd.Timedelta("4h")),
            "adx_own4": align_regime(t_close, own4, o_adx4, pd.Timedelta("4h")),
            "er_own4": align_regime(t_close, own4, o_er4, pd.Timedelta("4h")),
            "reg_b1": align_regime(t_close, btc_tf, bb10, tf),
            "rs72": c_ret72 - b_ret_aligned,
        }
    return pack


def run_sim_on_pack(
    sym: str,
    p: dict,
    cm,
    slip_bps: float,
    *,
    don_len: int = 60,
    init_mult: float = 2.5,
    trail_mult: float = 3.5,
    vol_min: float = 1.2,
    time_stop: int = 24,
    regime: str = "DUAL",       # "DUAL" | "BTC" | "OWN"
    enable_s2: bool = True,
    max_ext_atr: float = 0.0,
    min_stop_pct: float = 0.0,
    min_own_adx4: float = 0.0,
    min_btc_adx4: float = 0.0,
    min_own_er4: float = 0.0,
    min_er_tf: float = 0.0,
    require_rs72: bool = False,
    cooldown_bars: int = 0,
    entry_from: pd.Timestamp | None = None,
) -> list[dict]:
    o, h, l, c, v, ts, tf = p["o"], p["h"], p["l"], p["c"], p["v"], p["ts"], p["tf"]
    a, a_sma, v20 = p["a"], p["a_sma"], p["v20"]
    hi_n, lo_n = p["dons"][don_len]
    hi20, lo20 = p["dons"][20]
    reg_btc, reg_own, reg_b1 = p["reg_btc4"], p["reg_own4"], p["reg_b1"]
    adx_own, adx_btc, er_own, er_tf, rs72 = p["adx_own4"], p["adx_btc4"], p["er_own4"], p["er_tf"], p["rs72"]

    trades: list[dict] = []
    active = False
    side = 0
    tag = "S1"
    ent = init_sl = sl = peak = rd = ent_vr = 0.0
    ent_ts = None
    ent_i = 0
    last_loss_i = -99999

    start_i = max(don_len + 2, 62)
    for i in range(start_i, len(c)):
        t_close = pd.Timestamp(ts.iloc[i]) + tf
        if active:
            hit = False
            exit_px = sl
            if side == 1:
                if o[i] <= sl:
                    hit, exit_px = True, o[i]
                elif l[i] <= sl:
                    hit, exit_px = True, sl
                else:
                    peak = max(peak, h[i])
                    sl = max(sl, peak - trail_mult * a[i])
                    if time_stop > 0 and (i - ent_i) >= time_stop and (c[i] - ent) / rd < 0.5:
                        hit, exit_px = True, c[i]
            else:
                if o[i] >= sl:
                    hit, exit_px = True, o[i]
                elif h[i] >= sl:
                    hit, exit_px = True, sl
                else:
                    peak = min(peak, l[i])
                    sl = min(sl, peak + trail_mult * a[i])
                    if time_stop > 0 and (i - ent_i) >= time_stop and (ent - c[i]) / rd < 0.5:
                        hit, exit_px = True, c[i]
            if hit:
                rec = score_trade_r(cm, sym, side, ent, init_sl, exit_px, ent_ts, t_close,
                                    slip_bps=slip_bps, tag=tag, vol_ratio=ent_vr)
                if rec:
                    if rec["net_r"] < 0:
                        last_loss_i = i
                    trades.append(rec)
                active = False

        if active or (i - last_loss_i) < cooldown_bars:
            continue
        if entry_from is not None and t_close < entry_from:
            continue
        if math.isnan(a[i]) or math.isnan(a_sma[i]) or math.isnan(hi_n[i]) or math.isnan(v20[i]) or v20[i] <= 0:
            continue

        if min_own_adx4 > 0 and (math.isnan(adx_own[i]) or adx_own[i] < min_own_adx4):
            continue
        if min_btc_adx4 > 0 and (math.isnan(adx_btc[i]) or adx_btc[i] < min_btc_adx4):
            continue
        if min_own_er4 > 0 and (math.isnan(er_own[i]) or er_own[i] < min_own_er4):
            continue
        if min_er_tf > 0 and (math.isnan(er_tf[i]) or er_tf[i] < min_er_tf):
            continue

        vr = v[i] / v20[i]
        trig = 0
        cand_tag = "S1"
        lvl = 0.0

        if a[i] >= a_sma[i] and vr >= vol_min:
            if regime == "DUAL":
                allow_l = (not math.isnan(reg_btc[i])) and (not math.isnan(reg_own[i])) and reg_btc[i] == 1.0 and reg_own[i] == 1.0
                allow_s = (not math.isnan(reg_btc[i])) and (not math.isnan(reg_own[i])) and reg_btc[i] == 0.0 and reg_own[i] == 0.0
            elif regime == "OWN":
                allow_l = (not math.isnan(reg_own[i])) and reg_own[i] == 1.0
                allow_s = (not math.isnan(reg_own[i])) and reg_own[i] == 0.0
            else:
                allow_l = (not math.isnan(reg_btc[i])) and reg_btc[i] == 1.0
                allow_s = (not math.isnan(reg_btc[i])) and reg_btc[i] == 0.0
            if allow_l and c[i] > hi_n[i]:
                trig, lvl = 1, hi_n[i]
            elif allow_s and c[i] < lo_n[i]:
                trig, lvl = -1, lo_n[i]

        if trig == 0 and enable_s2 and a[i] >= a_sma[i] and vr >= 3.5 and not math.isnan(reg_b1[i]) and not math.isnan(hi20[i]):
            body = abs(c[i] - o[i])
            rng = max(h[i] - l[i], 1e-12)
            if body >= 1.5 * a[i]:
                if c[i] > o[i] and (h[i] - c[i]) <= 0.25 * rng and reg_b1[i] == 1.0 and c[i] > hi20[i]:
                    trig, cand_tag, lvl = 1, "S2_MOM", hi20[i]
                elif c[i] < o[i] and (c[i] - l[i]) <= 0.25 * rng and reg_b1[i] == 0.0 and c[i] < lo20[i]:
                    trig, cand_tag, lvl = -1, "S2_MOM", lo20[i]

        if trig != 0:
            if require_rs72:
                if math.isnan(rs72[i]) or (trig == 1 and rs72[i] <= 0.0) or (trig == -1 and rs72[i] >= 0.0):
                    continue
            if max_ext_atr > 0 and (abs(c[i] - lvl) / a[i]) > max_ext_atr:
                continue
            cand_sl = c[i] - trig * init_mult * a[i]
            if min_stop_pct > 0 and (abs(c[i] - cand_sl) / c[i] * 100.0) < min_stop_pct:
                continue
            active, side, tag = True, trig, cand_tag
            ent = c[i]
            init_sl = sl = cand_sl
            rd = abs(ent - init_sl)
            peak = h[i] if trig == 1 else l[i]
            ent_ts = t_close
            ent_i = i
            ent_vr = vr
    return trades


def true_portfolio_stats(
    trades: list[dict],
    base_risk: float = 0.01,
    max_total_risk: float = 0.06,
    max_same_dir: int = 4,
    max_conc: int = 10,
) -> dict:
    """TRUE entry-time event-ordered portfolio simulation with total risk cap & same-dir cap."""
    if not trades:
        return {"n": 0, "taken": 0, "wr": 0.0, "pf": 0.0, "net_r": 0.0, "mean_r": 0.0, "eq": 100.0, "dd": 0.0}
    nr = [t["net_r"] for t in trades]
    wins = sum(x for x in nr if x > 0)
    loss = -sum(x for x in nr if x <= 0)
    pf = wins / loss if loss > 0 else 9.9
    wr = sum(1 for x in nr if x > 0) / len(nr) * 100.0

    ordered = sorted(trades, key=lambda t: (t["entry_ts"], -float(t.get("vol_ratio", 0.0))))
    eq, peak, mdd = 100.0, 100.0, 0.0
    open_pos: list[tuple[pd.Timestamp, str, float, float]] = []  # (exit_ts, side, risk_usd, net_r)
    taken = 0

    def _flush(until_ts: pd.Timestamp | None) -> None:
        nonlocal eq, peak, mdd, open_pos
        due = sorted([x for x in open_pos if until_ts is None or x[0] <= until_ts], key=lambda x: x[0])
        open_pos = [x for x in open_pos if not (until_ts is None or x[0] <= until_ts)]
        for _, _, r_usd, r_mult in due:
            eq = max(eq + r_usd * r_mult, 0.01)
            peak = max(peak, eq)
            mdd = max(mdd, (peak - eq) / peak)

    for t in ordered:
        _flush(t["entry_ts"])
        if len(open_pos) >= max_conc:
            continue
        if max_same_dir > 0 and sum(1 for x in open_pos if x[1] == t["side"]) >= max_same_dir:
            continue
        cur_open_risk = sum(x[2] for x in open_pos)
        r_usd = eq * base_risk
        if max_total_risk > 0 and (cur_open_risk + r_usd) > eq * max_total_risk + 1e-9:
            continue
        open_pos.append((t["exit_ts"], t["side"], r_usd, t["net_r"]))
        taken += 1
    _flush(None)

    return {
        "n": len(trades),
        "taken": taken,
        "wr": round(wr, 1),
        "pf": round(pf, 2),
        "net_r": round(sum(nr), 1),
        "mean_r": round(sum(nr) / len(nr), 3),
        "eq": round(eq, 1),
        "dd": round(mdd * 100.0, 1),
    }


def main() -> int:
    print("[CARBON] Loading 40-coin Lab + Fresh40 Q4-2026 datasets...", flush=True)
    ds = load_dataset()
    syms = ds.orig20 + ds.cold20
    f1h, f4h = load_fresh_40(syms)

    # 1) Market Regime Diagnostic across the 4 splits
    btc_lab4 = ds.btc_4h
    btc_fr4 = f4h["BTC/USDT:USDT"]
    b_fr_sub = btc_fr4[btc_fr4["ts"] >= HOLDOUT_START]
    er_lab = calc_er(btc_lab4["close"].to_numpy(float), 20)
    er_fr = calc_er(btc_fr4["close"].to_numpy(float), 20)[-len(b_fr_sub):]
    print(
        f"[DIAG] BTC Lab (2024-12..2026-09): {btc_lab4['close'].iloc[0]:.0f} -> {btc_lab4['close'].iloc[-1]:.0f} "
        f"| median 4H ER20={np.nanmedian(er_lab):.3f}\n"
        f"[DIAG] BTC Fr40 (2026-09-26..2026-12-24): {b_fr_sub['close'].iloc[0]:.0f} -> {b_fr_sub['close'].iloc[-1]:.0f} "
        f"(min={b_fr_sub['low'].min():.0f}, max={b_fr_sub['high'].max():.0f}) | median 4H ER20={np.nanmedian(er_fr):.3f}",
        flush=True,
    )

    print("[CARBON] Precomputing causal 1H & 4H feature packs...", flush=True)
    pack_1h_lab = precompute_pack(ds.d1h, ds.d4h, "1h")
    pack_1h_fr = precompute_pack(f1h, f4h, "1h")
    pack_4h_lab = precompute_pack(ds.d4h, ds.d4h, "4h")
    pack_4h_fr = precompute_pack(f4h, f4h, "4h")

    configs = [
        # Baseline 1H v2.1
        ("00_1H_v21_Baseline",       "1h", dict(don_len=60, trail_mult=3.5, time_stop=24, enable_s2=True)),
        # H1: Structural Horizon Scaling (1H multi-day & 4H structural)
        ("H1a_1H_Don96_4d",          "1h", dict(don_len=96, trail_mult=3.5, time_stop=36, enable_s2=False)),
        ("H1b_1H_Don120_5d",         "1h", dict(don_len=120, trail_mult=3.5, time_stop=36, enable_s2=False)),
        ("H1c_1H_Don168_7d",         "1h", dict(don_len=168, trail_mult=4.0, time_stop=48, enable_s2=False)),
        ("H1d_4H_Don20_3.3d_Dual",   "4h", dict(don_len=20, trail_mult=3.0, vol_min=1.2, time_stop=12, enable_s2=False)),
        ("H1e_4H_Don40_6.7d_BTC",    "4h", dict(don_len=40, trail_mult=3.0, vol_min=0.0, time_stop=0, regime="BTC", enable_s2=False)),
        ("H1f_4H_Don40_6.7d_Dual",   "4h", dict(don_len=40, trail_mult=3.0, vol_min=1.2, time_stop=12, regime="DUAL", enable_s2=False)),
        ("H1g_4H_Don55_9.2d_Dual",   "4h", dict(don_len=55, trail_mult=3.0, vol_min=1.2, time_stop=12, regime="DUAL", enable_s2=False)),
        # H2: Anti-Chop Trend Efficiency / ADX Gates on 1H & 4H
        ("H2a_1H_v21_OwnADX25",      "1h", dict(don_len=60, min_own_adx4=25.0, max_ext_atr=1.0, min_stop_pct=1.0)),
        ("H2b_1H_v21_BtcADX25",      "1h", dict(don_len=60, min_btc_adx4=25.0, max_ext_atr=1.0, min_stop_pct=1.0)),
        ("H2c_1H_v21_OwnER030",      "1h", dict(don_len=60, min_own_er4=0.30, max_ext_atr=1.0, min_stop_pct=1.0)),
        ("H2d_1H_Don120_OwnER025",   "1h", dict(don_len=120, time_stop=36, enable_s2=False, min_own_er4=0.25, max_ext_atr=1.0, min_stop_pct=1.0)),
        ("H2e_4H_Don40_OwnER025",    "4h", dict(don_len=40, trail_mult=3.0, vol_min=1.2, time_stop=12, enable_s2=False, min_own_er4=0.25, max_ext_atr=1.0)),
        # H3: Cross-Sectional Relative Strength vs BTC ("Forex / Alpha Leaders")
        ("H3a_1H_v21_RS72_NoChase",  "1h", dict(don_len=60, require_rs72=True, max_ext_atr=1.0, min_stop_pct=1.0)),
        ("H3b_1H_Own4H_RS72_ER025",  "1h", dict(don_len=120, regime="OWN", time_stop=36, enable_s2=False, require_rs72=True, min_own_er4=0.25, max_ext_atr=1.0)),
        ("H3c_4H_Own4H_RS72_Don40",  "4h", dict(don_len=40, regime="OWN", trail_mult=3.0, vol_min=1.2, time_stop=12, enable_s2=False, require_rs72=True, max_ext_atr=1.0)),
        # H4: Cooldown after stop-out (anti-revenge whipsaw in chop)
        ("H4a_1H_v21_Cool12_NoChase","1h", dict(don_len=60, cooldown_bars=12, max_ext_atr=1.0, min_stop_pct=1.0)),
        ("H4b_1H_Don120_Cool12_NC",  "1h", dict(don_len=120, time_stop=36, enable_s2=False, cooldown_bars=12, max_ext_atr=1.0, min_stop_pct=1.0)),
    ]

    all_res = {}
    print("\n" + "=" * 142)
    print(" TÜM SONUÇLAR — 6 bps (3× SLIPPAGE STRESİ) + GERÇEK GİRİŞ-ANI KELLY-GÜVENLİ PORTFÖY (risk=1.0%, top_risk<=6%, same_dir<=4)")
    print("=" * 142, flush=True)

    for name, tf_mode, kw in configs:
        p_lab = pack_1h_lab if tf_mode == "1h" else pack_4h_lab
        p_fr = pack_1h_fr if tf_mode == "1h" else pack_4h_fr
        res_cfg = {}
        for slip in (2.0, 6.0):
            tr, oo, cd, fr = [], [], [], []
            for sym in ds.orig20:
                for t in run_sim_on_pack(sym, p_lab[sym], ds.cost_model(sym), slip, **kw):
                    (tr if t["entry_ts"] < ds.split_ts[sym] else oo).append(t)
            for sym in ds.cold20:
                cd.extend(run_sim_on_pack(sym, p_lab[sym], ds.cost_model(sym), slip, **kw))
            for sym in f1h:
                fr.extend(run_sim_on_pack(sym, p_fr[sym], ds.cost_model(sym), slip, entry_from=HOLDOUT_START, **kw))
            s_key = f"bps{int(slip)}"
            res_cfg[s_key] = {
                sp: true_portfolio_stats(arr, base_risk=0.01, max_total_risk=0.06, max_same_dir=4, max_conc=10)
                for sp, arr in (("Tr20", tr), ("OO20", oo), ("Cd20", cd), ("Fr40", fr))
            }
        all_res[name] = res_cfg
        b6 = res_cfg["bps6"]
        line = f"{name:26s} |"
        for sp in ("Tr20", "OO20", "Cd20", "Fr40"):
            s = b6[sp]
            line += f" {sp}: n={s['n']:4d} PF={s['pf']:4.2f} {s['net_r']:+6.1f}R (${s['eq']:5.1f}/DD{s['dd']:4.1f}%) |"
        print(line, flush=True)

    OUT_JSON.write_text(json.dumps(all_res, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n[CARBON] Kaydedildi -> {OUT_JSON}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
