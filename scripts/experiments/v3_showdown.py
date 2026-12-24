"""Final head-to-head showdown for Janitor v3.0 candidate lock (4 splits x 2bp & 6bp)."""
from __future__ import annotations

from scripts.eval_lab import load_dataset
from scripts.experiments.gemini_carbon_study import (
    HOLDOUT_START,
    load_fresh_40,
    precompute_pack,
    run_sim_on_pack,
    true_portfolio_stats,
)


def main() -> int:
    ds = load_dataset()
    syms = ds.orig20 + ds.cold20
    f1h, f4h = load_fresh_40(syms)
    p_lab = precompute_pack(ds.d1h, ds.d4h, "1h")
    p_fr = precompute_pack(f1h, f4h, "1h")

    def run_split(kw, slip, risk, max_tr, max_sd):
        tr, oo, cd, fr = [], [], [], []
        for sym in ds.orig20:
            for t in run_sim_on_pack(sym, p_lab[sym], ds.cost_model(sym), slip, **kw):
                (tr if t["entry_ts"] < ds.split_ts[sym] else oo).append(t)
        for sym in ds.cold20:
            cd.extend(run_sim_on_pack(sym, p_lab[sym], ds.cost_model(sym), slip, **kw))
        for sym in f1h:
            fr.extend(run_sim_on_pack(sym, p_fr[sym], ds.cost_model(sym), slip, entry_from=HOLDOUT_START, **kw))
        return {
            sp: true_portfolio_stats(arr, base_risk=risk, max_total_risk=max_tr, max_same_dir=max_sd, max_conc=10)
            for sp, arr in (("Tr20", tr), ("OO20", oo), ("Cd20", cd), ("Fr40", fr))
        }

    cands = [
        ("00_Base_r2_sd3_tr8",    dict(min_stop_pct=1.0),                                         0.02, 0.08, 3),
        ("V3a_ADX22_NC15_r15_sd4", dict(min_own_adx4=22.0, max_ext_atr=1.5, min_stop_pct=1.0),    0.015, 0.09, 4),
        ("V3b_ADX22_NC15_r2_sd3",  dict(min_own_adx4=22.0, max_ext_atr=1.5, min_stop_pct=1.0),    0.02, 0.08, 3),
        ("V3c_ADX22_NC125_r2_sd3", dict(min_own_adx4=22.0, max_ext_atr=1.25, min_stop_pct=1.0),   0.02, 0.08, 3),
        ("V3d_ADX24_NC125_r2_sd3", dict(min_own_adx4=24.0, max_ext_atr=1.25, min_stop_pct=1.0),   0.02, 0.08, 3),
        ("V3e_ADX25_NC10_r2_sd3",  dict(min_own_adx4=25.0, max_ext_atr=1.0, min_stop_pct=1.0),    0.02, 0.08, 3),
    ]
    for slip in (2.0, 6.0):
        print(f"\n=== FINAL SHOWDOWN @ {int(slip)} bps ===", flush=True)
        for nm, kw, r, mtr, msd in cands:
            res = run_split(kw, slip, r, mtr, msd)
            ln = f"{nm:24s} |"
            for sp in ("Tr20", "OO20", "Cd20", "Fr40"):
                s = res[sp]
                ln += f" {sp}: n={s['n']:4d} PF={s['pf']:4.2f} {s['net_r']:+6.1f}R (${s['eq']:5.1f}/DD{s['dd']:4.1f}%) |"
            print(ln, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
