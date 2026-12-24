"""Opus 5.5 — Round-2 bağımsız deneyler (üretim koduna dokunmaz).

ÖN KAYIT (fresh holdout sonuçları görülmeden önce yazıldı, 2026-12-24):

Gerekçe: Lab verisi (data/bingx, 30m) 2026-09-11 / 09-25'te bitiyor. v2.0 ve v2.1 parametreleri
Tr20/OO20/Cd20 kümelerine en az 4 araştırma turunda bakılarak seçildi; OO20 ve Cd20 artık gerçek
anlamda görülmemiş veri değil. Tek gerçek holdout: 2026-09-26 -> bugün (Fresh40, aynı 40 coin,
BingX public 1H mumları).

Varyantlar (sinyal seviyesi):
  V0  = Janitor S1 v2.1 (üretim): DUAL_4H + Vol>=1.2 + TS24 + S2_MOMENTUM
  V1  = v2.0 ablasyonu: V0 eksi S2_MOMENTUM
  V2  = v1 ruhu: yalnız BTC_4H rejimi, hacim filtresi yok, time-stop yok, S2 yok
  V3  = V0 ama rejim yalnız BTC_4H (DUAL filtresinin katkısını izole eder)
  C1  = V0 + kovalama filtresi: kapanış kırılım seviyesinden en fazla 1.0 ATR uzakta
  C2  = V0 + min stop %1.0 (Round-1 açık sorusu)

Karar kuralı (sinyal varyantı): 6 bps'te hem Cd20 hem Fresh40'ta işlem başı ortalama net R (mean_r)
V0'dan yüksek olmalı VE Fresh40 net R, V0'ın %90'ının altına düşmemeli. Aksi hâlde öneri yok.

Boyutlandırma şemaları (aynı V0 işlemleri, olay sıralı, giriş anı özsermayesiyle):
  flat, samedir (aynı yönde 4-6. işlem x0.67, 7+ x0.33), ddthr (DD>%15 x0.5, DD>%30 x0.25), combo.
Karar kuralı (boyutlandırma): her şema için temel risk Tr20 6bp'de maks DD=%30 olacak şekilde
kalibre edilir; şema ancak bu kalibrasyonla OO20, Cd20 VE Fresh40'ın üçünde de flat'ten yüksek
nihai özsermaye verirse önerilir.

Kullanım:
  python -m scripts.experiments.opus55_round2 --fetch      # Fresh40 1H verisini çek (data/fresh_1h, gitignore)
  python -m scripts.experiments.opus55_round2              # tüm deneyleri koş
"""
from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path

import numpy as np
import pandas as pd

from scripts.eval_lab import align_regime, load_dataset, resample_ohlcv, score_trade_r, summarize_trades
from src.scanner.s1_donchian import calc_atr, ema, sma

FRESH_DIR = Path("data/fresh_1h")
FETCH_START = pd.Timestamp("2026-07-15", tz="UTC")
HOLDOUT_START = pd.Timestamp("2026-09-26", tz="UTC")
RESULTS_JSON = Path("docs/model_reviews/opus55_round2_results.json")


# ── Veri ─────────────────────────────────────────────────────────────────────

def _fp(sym: str) -> Path:
    return FRESH_DIR / (sym.replace("/", "-").replace(":", "-") + ".parquet")


def fetch_fresh(symbols: list[str]) -> None:
    import ccxt

    # Canlı bot aynı IP'den çalışıyor: yavaş ve nazik çek (100410 hız sınırına karşı)
    ex = ccxt.bingx({"enableRateLimit": True, "rateLimit": 1200, "options": {"defaultType": "swap"}})
    ex.load_markets()
    FRESH_DIR.mkdir(parents=True, exist_ok=True)
    now = pd.Timestamp.now(tz="UTC")
    for sym in symbols:
        if sym not in ex.markets:
            print(f"[FETCH] {sym}: BingX'te yok — ATLANDI (raporlanacak)", flush=True)
            continue
        if _fp(sym).exists():
            continue
        rows: list[list] = []
        since = int(FETCH_START.timestamp() * 1000)
        for _ in range(20):
            batch = None
            for attempt in range(6):
                try:
                    batch = ex.fetch_ohlcv(sym, "1h", since=since, limit=1000)
                    break
                except (ccxt.RateLimitExceeded, ccxt.OperationFailed, ccxt.NetworkError) as exc:
                    wait = 5 * (attempt + 1)
                    print(f"[FETCH] {sym}: {type(exc).__name__} — {wait}s bekleniyor", flush=True)
                    time.sleep(wait)
            if batch is None:
                raise RuntimeError(f"{sym}: 6 denemede veri alınamadı")
            if not batch:
                break
            rows.extend(batch)
            nxt = int(batch[-1][0]) + 3_600_000
            if nxt <= since or len(batch) < 5:
                break
            since = nxt
            if since >= int(now.timestamp() * 1000):
                break
        df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])
        df = df.drop_duplicates("ts").sort_values("ts").reset_index(drop=True)
        df["ts"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
        df = df[df["ts"] + pd.Timedelta("1h") <= now]  # yalnız kapanmış mumlar
        gaps = int((df["ts"].diff() > pd.Timedelta("1h")).sum())
        df.to_parquet(_fp(sym), index=False)
        print(f"[FETCH] {sym}: {len(df)} bar {df.ts.iloc[0]} -> {df.ts.iloc[-1]} (boşluk={gaps})", flush=True)


def load_fresh(symbols: list[str]) -> tuple[dict[str, pd.DataFrame], dict[str, pd.DataFrame]]:
    d1h, d4h = {}, {}
    for sym in symbols:
        fp = _fp(sym)
        if not fp.exists():
            print(f"[FRESH] {sym}: veri yok, holdout dışı", flush=True)
            continue
        df = pd.read_parquet(fp)
        df["ts"] = pd.to_datetime(df["ts"], utc=True)
        d1h[sym] = df
        d4h[sym] = resample_ohlcv(df, "4h")
    return d1h, d4h


# ── Simülasyon (eval_lab.run_janitor_v21_symbol ile birebir + düğmeler) ──────

def sim(
    sym: str,
    df1h: pd.DataFrame,
    own4: pd.DataFrame,
    btc1h: pd.DataFrame,
    btc4: pd.DataFrame,
    cm,
    slip_bps: float,
    *,
    regime: str = "DUAL",
    vol_min: float = 1.2,
    time_stop: int = 24,
    enable_s1: bool = True,
    enable_s2: bool = True,
    max_ext_atr: float = 0.0,
    min_stop_pct: float = 0.0,
    entry_from: pd.Timestamp | None = None,
) -> list[dict]:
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
    ent = init_sl = sl = peak = rd = ent_vr = ent_ext = 0.0
    ent_ts = None
    ent_i = 0

    for i in range(62, len(c)):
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
                    sl = max(sl, peak - 3.5 * a[i])
                    if time_stop > 0 and (i - ent_i) >= time_stop and (c[i] - ent) / rd < 0.5:
                        hit, exit_px = True, c[i]
            else:
                if o[i] >= sl:
                    hit, exit_px = True, o[i]
                elif h[i] >= sl:
                    hit, exit_px = True, sl
                else:
                    peak = min(peak, l[i])
                    sl = min(sl, peak + 3.5 * a[i])
                    if time_stop > 0 and (i - ent_i) >= time_stop and (ent - c[i]) / rd < 0.5:
                        hit, exit_px = True, c[i]
            if hit:
                rec = score_trade_r(cm, sym, side, ent, init_sl, exit_px, ent_ts, t_close,
                                    slip_bps=slip_bps, tag=tag, vol_ratio=ent_vr)
                if rec:
                    rec["ext_atr"] = round(ent_ext, 3)
                    trades.append(rec)
                active = False

        if active or math.isnan(a[i]) or math.isnan(a_sma[i]) or math.isnan(hi60[i]) or math.isnan(v20[i]) or v20[i] <= 0:
            continue
        if entry_from is not None and t_close < entry_from:
            continue

        vr = v[i] / v20[i]
        trig = 0
        cand_tag = "S1"
        lvl = 0.0

        if enable_s1 and a[i] >= a_sma[i] and vr >= vol_min and not math.isnan(reg_btc[i]):
            if regime == "DUAL":
                if math.isnan(reg_own[i]):
                    allow_l = allow_s = False
                else:
                    allow_l = reg_btc[i] == 1.0 and reg_own[i] == 1.0
                    allow_s = reg_btc[i] == 0.0 and reg_own[i] == 0.0
            else:
                allow_l = reg_btc[i] == 1.0
                allow_s = reg_btc[i] == 0.0
            if allow_l and c[i] > hi60[i]:
                trig, lvl = 1, hi60[i]
            elif allow_s and c[i] < lo60[i]:
                trig, lvl = -1, lo60[i]

        if trig == 0 and enable_s2 and a[i] >= a_sma[i] and vr >= 3.5 and not math.isnan(reg_b1[i]):
            body = abs(c[i] - o[i])
            rng = max(h[i] - l[i], 1e-12)
            if body >= 1.5 * a[i]:
                if c[i] > o[i] and (h[i] - c[i]) <= 0.25 * rng and reg_b1[i] == 1.0 and c[i] > hi20[i]:
                    trig, cand_tag, lvl = 1, "S2_MOM", hi20[i]
                elif c[i] < o[i] and (c[i] - l[i]) <= 0.25 * rng and reg_b1[i] == 0.0 and c[i] < lo20[i]:
                    trig, cand_tag, lvl = -1, "S2_MOM", lo20[i]

        if trig != 0:
            ext = abs(c[i] - lvl) / a[i]
            if max_ext_atr > 0 and ext > max_ext_atr:
                continue
            cand_sl = c[i] - trig * 2.5 * a[i]
            stop_pct = abs(c[i] - cand_sl) / c[i] * 100.0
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
            ent_ext = ext
    return trades


# ── Olay sıralı portföy (giriş anı özsermayesiyle boyutlandırma) ─────────────

def port_sim(trades: list[dict], base_risk: float, scheme: str = "flat", max_conc: int = 10) -> tuple[float, float]:
    ordered = sorted(trades, key=lambda t: (t["entry_ts"], -float(t.get("vol_ratio", 0.0))))
    eq, peak, mdd = 100.0, 100.0, 0.0
    open_pos: list[tuple[pd.Timestamp, str, float, float]] = []  # (exit_ts, side, risk_amt, net_r)

    def _close_until(t: pd.Timestamp | None) -> None:
        nonlocal eq, peak, mdd, open_pos
        due = sorted([p for p in open_pos if t is None or p[0] <= t], key=lambda p: p[0])
        open_pos = [p for p in open_pos if not (t is None or p[0] <= t)]
        for _, _, ramt, nr in due:
            eq = max(eq + ramt * nr, 0.01)
            peak = max(peak, eq)
            mdd = max(mdd, (peak - eq) / peak)

    for t in ordered:
        _close_until(t["entry_ts"])
        if len(open_pos) >= max_conc:
            continue
        mult = 1.0
        if scheme in ("samedir", "combo"):
            k = sum(1 for p in open_pos if p[1] == t["side"])
            mult *= 1.0 if k < 3 else (0.67 if k < 6 else 0.33)
        if scheme in ("ddthr", "combo"):
            dd = (peak - eq) / peak
            if dd > 0.15:
                mult *= 0.5
            if dd > 0.30:
                mult *= 0.5
        open_pos.append((t["exit_ts"], t["side"], eq * base_risk * mult, t["net_r"]))
    _close_until(None)
    return round(eq, 1), round(mdd * 100.0, 1)


def calibrate_risk(trades: list[dict], scheme: str, target_dd: float = 30.0) -> float:
    lo, hi = 0.001, 0.08
    for _ in range(30):
        mid = (lo + hi) / 2
        _, dd = port_sim(trades, mid, scheme)
        if dd > target_dd:
            hi = mid
        else:
            lo = mid
    return round(lo, 4)


# ── Koşu ─────────────────────────────────────────────────────────────────────

VARIANTS = {
    "V0_v21_prod":       dict(),
    "V1_v20_noS2":       dict(enable_s2=False),
    "V2_v1_btc_only":    dict(regime="BTC", vol_min=0.0, time_stop=0, enable_s2=False),
    "V3_v21_btc_regime": dict(regime="BTC"),
    "C1_noChase_1ATR":   dict(max_ext_atr=1.0),
    "C2_minStop_1pct":   dict(min_stop_pct=1.0),
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true")
    args = ap.parse_args()

    ds = load_dataset()
    syms = ds.orig20 + ds.cold20
    if args.fetch:
        fetch_fresh(syms)
        return 0

    f1h, f4h = load_fresh(syms)
    have_btc = "BTC/USDT:USDT" in f1h
    print(f"[FRESH] {len(f1h)}/40 coin yüklendi; holdout {HOLDOUT_START.date()} -> "
          f"{f1h['BTC/USDT:USDT'].ts.iloc[-1] if have_btc else '?'}", flush=True)

    results: dict = {"variants": {}, "sizing": {}, "parity": {}}
    trade_store: dict[str, dict[str, list[dict]]] = {}

    for name, kw in VARIANTS.items():
        results["variants"][name] = {}
        for slip in (2.0, 6.0):
            tr, oo, cd, fr = [], [], [], []
            for sym in ds.orig20:
                for t in sim(sym, ds.d1h[sym], ds.d4h[sym], ds.btc_1h, ds.btc_4h, ds.cost_model(sym), slip, **kw):
                    (tr if t["entry_ts"] < ds.split_ts[sym] else oo).append(t)
            for sym in ds.cold20:
                cd.extend(sim(sym, ds.d1h[sym], ds.d4h[sym], ds.btc_1h, ds.btc_4h, ds.cost_model(sym), slip, **kw))
            if have_btc:
                for sym in f1h:
                    fr.extend(sim(sym, f1h[sym], f4h[sym], f1h["BTC/USDT:USDT"], f4h["BTC/USDT:USDT"],
                                  ds.cost_model(sym), slip, entry_from=HOLDOUT_START, **kw))
            key = f"bps{int(slip)}"
            trade_store.setdefault(name, {})[key] = {"Tr20": tr, "OO20": oo, "Cd20": cd, "Fr40": fr}
            blk = {}
            for sp, arr in (("Tr20", tr), ("OO20", oo), ("Cd20", cd), ("Fr40", fr)):
                s = summarize_trades(arr, risk_pct=0.015, max_conc=10)
                s.pop("calmar", None)
                blk[sp] = s
                print(f"{name:18s} {key} {sp} | n={s['n']:4d} WR {s['wr']:4.1f}% PF {s['pf']:4.2f} "
                      f"mean {s.get('mean_r', 0):+.3f}R net {s['net_r']:+7.1f}R (L {s.get('long_r', 0):+6.1f} / S {s.get('short_r', 0):+6.1f}) "
                      f"CI {s['ci95']}", flush=True)
            results["variants"][name][key] = blk
        print("-" * 140, flush=True)

    # Eşdeğerlik kontrolü: V0 eski kümeler eval_lab resmi bazıyla birebir olmalı
    base = json.loads(Path("docs/model_reviews/baseline_v21.json").read_text(encoding="utf-8"))
    for sp in ("Tr20", "OO20", "Cd20"):
        mine = results["variants"]["V0_v21_prod"]["bps2"][sp]["net_r"]
        ref = base["bps2"][sp]["net_r"]
        print(f"[PARITY] V0 {sp} net_r mine={mine} eval_lab={ref} -> {'OK' if abs(mine - ref) < 0.15 else 'MISMATCH'}", flush=True)
        results["parity"][f"lab_{sp}"] = {"mine": mine, "eval_lab": ref}

    # Canlı paralellik: üretimde açılan ARB/LDO girişleri lab simülasyonunda da var mı?
    v0_fr = trade_store["V0_v21_prod"]["bps2"]["Fr40"]
    for sym in ("ARB/USDT:USDT", "LDO/USDT:USDT"):
        dec = [t for t in v0_fr if t["symbol"] == sym and t["entry_ts"] >= pd.Timestamp("2026-12-20", tz="UTC")]
        print(f"[LIVE-PARITY] {sym}: " + ", ".join(f"{t['side']} {t['entry_ts']} {t['tag']} -> {t['net_r']:+.2f}R" for t in dec), flush=True)
        results["parity"][sym] = [{"side": t["side"], "entry_ts": str(t["entry_ts"]), "tag": t["tag"], "net_r": round(t["net_r"], 3)} for t in dec]
    # Holdout sonundaki açık işlemler simülasyonda kapanmadığı için listelenmez (not edildi).

    # Boyutlandırma şemaları (V0, 6 bps)
    v0 = trade_store["V0_v21_prod"]["bps6"]
    print("\n=== BOYUTLANDIRMA (V0, 6 bps, olay sıralı, giriş anı özsermaye) ===", flush=True)
    for r in (0.015, 0.025):
        row = {sp: port_sim(v0[sp], r, "flat") for sp in ("Tr20", "OO20", "Cd20", "Fr40")}
        print(f"  flat risk={r*100:.1f}% -> " + " | ".join(f"{sp} $100->{e} DD {d}%" for sp, (e, d) in row.items()), flush=True)
        results["sizing"][f"flat_{r}"] = row
    for scheme in ("flat", "samedir", "ddthr", "combo"):
        rk = calibrate_risk(v0["Tr20"], scheme, 30.0)
        row = {sp: port_sim(v0[sp], rk, scheme) for sp in ("Tr20", "OO20", "Cd20", "Fr40")}
        print(f"  {scheme:8s} (Tr20 DD=%30 kalibre risk={rk*100:.2f}%) -> " + " | ".join(f"{sp} $100->{e} DD {d}%" for sp, (e, d) in row.items()), flush=True)
        results["sizing"][f"{scheme}_calibrated"] = {"risk": rk, **row}

    # S1 / S2 etiket bazında katkı (V0, 6 bps)
    print("\n=== ETİKET KATKISI (V0, 6 bps) ===", flush=True)
    results["tags"] = {}
    for sp in ("Tr20", "OO20", "Cd20", "Fr40"):
        for tg in ("S1", "S2_MOM"):
            arr = [t for t in v0[sp] if t["tag"] == tg]
            if arr:
                nr = [t["net_r"] for t in arr]
                wins = sum(x for x in nr if x > 0)
                loss = -sum(x for x in nr if x <= 0)
                pf = wins / loss if loss > 0 else 9.9
                print(f"  {sp} {tg:6s} n={len(arr):4d} net {sum(nr):+7.1f}R mean {np.mean(nr):+.3f}R PF {pf:.2f}", flush=True)
                results["tags"][f"{sp}_{tg}"] = {"n": len(arr), "net_r": round(sum(nr), 1), "mean_r": round(float(np.mean(nr)), 3), "pf": round(pf, 2)}

    RESULTS_JSON.write_text(json.dumps(results, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"\n[OK] Sonuçlar -> {RESULTS_JSON}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
