"""Çevrimdışı birim testleri — Multi-Model Quant Lab (`scripts/eval_lab.py`)."""
from __future__ import annotations

import numpy as np
import pandas as pd

from scripts.eval_lab import align_regime, check_promotion_gate, summarize_trades


def test_align_regime_is_strictly_causal_no_lookahead():
    """Üst TF (4H) kapanışı yalnızca `ref_close <= bar_close` olduğunda görünür olmalıdır."""
    # 1H mumları: 00:00..07:00 open -> 01:00..08:00 close
    ts_1h = pd.Series(pd.date_range("2026-01-01 00:00", periods=8, freq="1h", tz="UTC"))
    bar_close_1h = ts_1h + pd.Timedelta("1h")

    # 4H mumları: 00:00 (04:00'te kapanır, değer=1.0), 04:00 (08:00'de kapanır, değer=0.0)
    ref_4h = pd.DataFrame({
        "ts": pd.date_range("2026-01-01 00:00", periods=2, freq="4h", tz="UTC"),
    })
    ref_vals = np.array([1.0, 0.0], dtype=float)

    aligned = align_regime(bar_close_1h, ref_4h, ref_vals, pd.Timedelta("4h"))
    # 01:00, 02:00, 03:00 kapanışlarında henüz 04:00 4H mumu kapanmadı -> NaN
    assert np.isnan(aligned[0]) and np.isnan(aligned[1]) and np.isnan(aligned[2])
    # 04:00, 05:00, 06:00, 07:00 kapanışlarında ilk 4H mumu (1.0) geçerli, 2. mumu (0.0) SIZDIRMAMALI
    assert list(aligned[3:7]) == [1.0, 1.0, 1.0, 1.0]
    # 08:00 kapanışında ikinci 4H mumu (0.0) görünür
    assert aligned[7] == 0.0


def test_summarize_trades_respects_same_direction_cap():
    """Aynı yönde eşzamanlı pozisyon sınırı (`max_same_dir`) fazla yığılmayı filtrelemeli."""
    t0 = pd.Timestamp("2026-01-01 00:00", tz="UTC")
    t1 = pd.Timestamp("2026-01-02 00:00", tz="UTC")
    trades = [
        {"symbol": f"C{i}", "side": "LONG", "entry_ts": t0, "exit_ts": t1, "gross_r": 1.2, "net_r": 1.0, "fee_r": 0.1, "slip_r": 0.05, "fund_r": 0.05}
        for i in range(6)
    ] + [
        {"symbol": "S0", "side": "SHORT", "entry_ts": t0, "exit_ts": t1, "gross_r": 1.2, "net_r": 1.0, "fee_r": 0.1, "slip_r": 0.05, "fund_r": 0.05}
    ]
    st_uncapped = summarize_trades(trades, risk_pct=0.02, max_conc=10, max_same_dir=0)
    st_capped = summarize_trades(trades, risk_pct=0.02, max_conc=10, max_same_dir=3)
    assert st_uncapped["taken_n"] == 7
    assert st_capped["taken_n"] == 4  # 3 LONG + 1 SHORT


def test_promotion_gate_rejects_weak_6bp_and_accepts_strong_candidate():
    def _blk(pf: float, net_r: float, calmar: float, ci_lo: float, long_r: float = 40.0, short_r: float = 30.0, mdd: float = 25.0):
        return {"pf": pf, "net_r": net_r, "calmar": calmar, "ci95": [ci_lo, ci_lo + 40.0], "long_r": long_r, "short_r": short_r, "mdd": mdd}

    base = {
        "name": "Base",
        "bps2": {"Tr20": _blk(1.5, 100, 2.0, 20), "OO20": _blk(1.6, 80, 2.2, 15), "Cd20": _blk(1.5, 120, 2.0, 25)},
        "bps6": {"Tr20": _blk(1.4, 80, 1.6, 10), "OO20": _blk(1.5, 65, 1.8, 10), "Cd20": _blk(1.4, 95, 1.6, 15)},
    }
    good = {
        "name": "Good",
        "bps2": {"Tr20": _blk(1.7, 115, 2.8, 30), "OO20": _blk(1.8, 85, 3.0, 20), "Cd20": _blk(1.7, 130, 2.9, 35)},
        "bps6": {"Tr20": _blk(1.5, 95, 2.1, 18), "OO20": _blk(1.65, 70, 2.3, 12), "Cd20": _blk(1.55, 105, 2.2, 22)},
    }
    bad_6bp = {
        "name": "Fragile",
        "bps2": good["bps2"],
        "bps6": {"Tr20": _blk(1.2, 40, 1.0, 5), "OO20": _blk(1.1, 10, 0.5, -5), "Cd20": _blk(1.2, 30, 0.8, 5)},
    }

    ok_g, reasons_g = check_promotion_gate(good, base)
    assert ok_g and not reasons_g

    ok_b, reasons_b = check_promotion_gate(bad_6bp, base)
    assert not ok_b and any("G2 FAIL" in r for r in reasons_b)
