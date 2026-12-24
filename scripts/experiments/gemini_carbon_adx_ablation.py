"""Gemini Carbon — Focused Ablation on 4H ADX Chop Filter (Separating ADX from noChase)."""
from __future__ import annotations

import json
from pathlib import Path

from scripts.eval_lab import load_dataset
from scripts.experiments.gemini_carbon_study import (
    HOLDOUT_START,
    load_fresh_40,
    precompute_pack,
    run_sim_on_pack,
    true_portfolio_stats,
)

ABL_JSON = Path("docs/model_reviews/gemini_carbon_ablation.json")


def main() -> int:
    ds = load_dataset()
    syms = ds.orig20 + ds.cold20
    f1h, f4h = load_fresh_40(syms)
    p_lab = precompute_pack(ds.d1h, ds.d4h, "1h")
    p_fr = precompute_pack(f1h, f4h, "1h")

    cases = [
        ("A0_Base_v21",               dict()),
        ("A1_OwnADX20_only",          dict(min_own_adx4=20.0, min_stop_pct=1.0)),
        ("A2_OwnADX22_only",          dict(min_own_adx4=22.0, min_stop_pct=1.0)),
        ("A3_OwnADX25_only",          dict(min_own_adx4=25.0, min_stop_pct=1.0)),
        ("A4_BtcADX18_OwnADX20",      dict(min_btc_adx4=18.0, min_own_adx4=20.0, min_stop_pct=1.0)),
        ("A5_BtcADX20_OwnADX20",      dict(min_btc_adx4=20.0, min_own_adx4=20.0, min_stop_pct=1.0)),
        ("A6_BtcADX20_OwnADX22",      dict(min_btc_adx4=20.0, min_own_adx4=22.0, min_stop_pct=1.0)),
        ("A7_BtcADX20_OwnADX22_NC15", dict(min_btc_adx4=20.0, min_own_adx4=22.0, max_ext_atr=1.5, min_stop_pct=1.0)),
    ]

    out = {}
    for slip in (2.0, 6.0):
        print(f"\n=== ABLATION @ {int(slip)} bps (Kelly-Safe Portfolio: risk=1.0%, top_risk<=6%, same_dir<=4) ===", flush=True)
        for name, kw in cases:
            tr, oo, cd, fr = [], [], [], []
            for sym in ds.orig20:
                for t in run_sim_on_pack(sym, p_lab[sym], ds.cost_model(sym), slip, **kw):
                    (tr if t["entry_ts"] < ds.split_ts[sym] else oo).append(t)
            for sym in ds.cold20:
                cd.extend(run_sim_on_pack(sym, p_lab[sym], ds.cost_model(sym), slip, **kw))
            for sym in f1h:
                fr.extend(run_sim_on_pack(sym, p_fr[sym], ds.cost_model(sym), slip, entry_from=HOLDOUT_START, **kw))
            row = {
                sp: true_portfolio_stats(arr, base_risk=0.01, max_total_risk=0.06, max_same_dir=4, max_conc=10)
                for sp, arr in (("Tr20", tr), ("OO20", oo), ("Cd20", cd), ("Fr40", fr))
            }
            out.setdefault(name, {})[f"bps{int(slip)}"] = row
            line = f"{name:26s} |"
            for sp in ("Tr20", "OO20", "Cd20", "Fr40"):
                s = row[sp]
                line += f" {sp}: n={s['n']:4d} PF={s['pf']:4.2f} {s['net_r']:+6.1f}R (${s['eq']:5.1f}/DD{s['dd']:4.1f}%) |"
            print(line, flush=True)

    ABL_JSON.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
