"""Janitor (1H S1+S3 & BingX VST Demo Cross FullX) vs RC Hawk V4.0 (15m) — 24/7 Canlı Arena.

Tek süreçte:
- Her 15 dk kapanışında (:00, :15, :30, :45 UTC): RC Hawk V4.0 (15m + 4H EMA100) taraması
  (kendi izole `logs/scanner/hawk_paper.db` defterinde — BingX VST'yi bozmaz).
- Her 1 saat kapanışında (:00 UTC, veya başlangıçta): Janitor 1H Donchian60 + 4H EMA50 + S3
  taraması (`paper_bot.db` + opsiyonel BingX VST Demo Cross FullX + doğrulanmış SL senkronu).
- Her döngüde: Birleşik Web Arena Panosu (`arena_dashboard.html` + `arena_summary.json`)
  güncellenir ve `--serve` açıksa tarayıcıdan/telefondan canlı izlenir.
- Günde 1 kez (00:00 UTC): Telegram'a Janitor vs RC Hawk kafa kafaya günlük karne gönderilir.
"""
from __future__ import annotations

import argparse
import atexit
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import ccxt
import pandas as pd

from scripts.scanner import (
    OHLCV_LIMIT,
    PAPER_DB_FILE,
    PAPER_JSONL_FILE,
    SCANNER_DIR,
    VST_STATUS_FILE,
    build_exchange,
    extract_meta,
    fetch_batch_funding,
    fetch_closed_ohlcv,
    run_scan,
    select_symbols,
)
from src.scanner.arena_board import write_arena_dashboard
from src.scanner.hawk_v4 import HawkConfig, HawkLedger, HawkSignal, evaluate_hawk_symbol
from src.scanner.notify import load_dotenv, send_telegram
from src.scanner.paper_bot import PaperLedger
from src.scanner.runtime_utils import (
    CloudflareTunnel,
    disable_windows_keep_awake,
    enable_windows_keep_awake,
    ensure_env_token,
)
from src.scanner.s1_donchian import MarketMeta, ScannerConfig, compute_btc_regime
from src.scanner.v5_hybrid import compute_leg_validator_stats
from src.scanner.vst_adapter import BingxVstDemoAdapter
from src.scanner.web_server import start_arena_web_server

HAWK_DB_FILE = SCANNER_DIR / "hawk_paper.db"
HAWK_JSONL_FILE = SCANNER_DIR / "hawk_trades.jsonl"
ARENA_BOARD_FILE = SCANNER_DIR / "arena_dashboard.html"
ARENA_SUMMARY_FILE = SCANNER_DIR / "arena_summary.json"
TUNNEL_URL_FILE = SCANNER_DIR / "tunnel_url.txt"


def seconds_until_next_15m(buffer_sec: int = 18) -> float:
    """Sonraki 15 dakikalık mum kapanışından `buffer_sec` sonraya kaç saniye kaldığını hesaplar."""
    now = datetime.now(timezone.utc)
    nxt_min = ((now.minute // 15) + 1) * 15
    if nxt_min >= 60:
        nxt = (now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1))
    else:
        nxt = now.replace(minute=nxt_min, second=0, microsecond=0)
    target = nxt + timedelta(seconds=buffer_sec)
    return max((target - now).total_seconds(), 5.0)


def run_hawk_cycle(
    ex: ccxt.Exchange,
    hawk_ledger: HawkLedger,
    size_cfg: ScannerConfig,
    hawk_top: int,
    min_quote_vol: float,
    cache_4h: dict[str, pd.DataFrame],
    refresh_4h: bool,
    hawk_cfg: HawkConfig = HawkConfig(),
) -> tuple[dict, int]:
    """RC Hawk V4.0 (15m + 4H EMA100) tek 15dk tarama ve paper güncelleme döngüsü."""
    symbols = select_symbols(ex, top_n=hawk_top, min_quote_vol=min_quote_vol, include_tradfi=False)
    open_syms = {p.symbol for p in hawk_ledger.get_open_positions()}
    all_needed = list(dict.fromkeys([*open_syms, *symbols]))

    print(f"[HAWK]   {len(symbols)} coin taranıyor (15m + 4H EMA100, 4H tazele={refresh_4h})...", flush=True)
    frames_15m: dict[str, pd.DataFrame] = {}
    metas: dict[str, MarketMeta] = {}
    taker_fees: dict[str, Decimal] = {}
    signals: list[HawkSignal] = []
    batch_funding = fetch_batch_funding(ex)

    for idx, sym in enumerate(all_needed, 1):
        if sym not in ex.markets:
            continue
        try:
            df15 = fetch_closed_ohlcv(ex, sym, timeframe="15m", limit=220)
            if df15.empty:
                continue
            frames_15m[sym] = df15
            meta = extract_meta(ex.markets[sym])
            metas[sym] = meta
            if ex.markets[sym].get("taker") is not None:
                taker_fees[sym] = Decimal(str(ex.markets[sym]["taker"]))

            if refresh_4h or (sym not in cache_4h):
                cache_4h[sym] = fetch_closed_ohlcv(ex, sym, timeframe="4h", limit=140)
            df4 = cache_4h.get(sym)

            if sym in symbols and df4 is not None and not df4.empty:
                sig = evaluate_hawk_symbol(sym, df15, df4, meta, hawk_cfg)
                if sig is not None:
                    signals.append(sig)
        except ccxt.BaseError:
            continue
        if idx % 20 == 0:
            print(f"  [HAWK] ... {idx}/{len(all_needed)} ({len(signals)} sinyal)", flush=True)

    rep = hawk_ledger.process_cycle(
        size_cfg, signals, frames_15m, metas, batch_funding, hawk_cfg=hawk_cfg, taker_fees=taker_fees,
    )
    score = hawk_ledger.scorecard(frames_15m)
    print(
        f"[HAWK]   Kasa: ${score['start_equity']:.0f} -> MTM ${score['mtm_equity']:.2f} ({score['return_pct']:+.2f}%) | "
        f"Açık: {score['open_count']} | Kapalı: {score['closed_count']} (WR %{score['win_rate_pct']}, PF {score['profit_factor']})",
        flush=True,
    )
    for p in rep.opened:
        print(f"  [HAWK+] AÇILDI ({p.tag}): {p.symbol} {p.side} @ {p.entry_price} | SL={p.initial_sl} TP1={p.tp1_price} TP2={p.tp2_price}", flush=True)
    for ct in rep.closed:
        print(f"  [HAWK×] KAPANDI: {ct.symbol} {ct.side} -> {ct.result} | {ct.net_r:+.2f}R ({ct.net_pnl:+.2f}$)", flush=True)
    return score, len(symbols), frames_15m


def format_arena_daily_tg(jan_sc: dict, hawk_sc: dict, vst_snap: dict | None, btc_regime: str, btc_close: float) -> str:
    leader = "🏆 JANITOR ÖNDE" if jan_sc["mtm_equity"] >= hawk_sc["mtm_equity"] else "⚡ RC HAWK ÖNDE"
    vst_line = (
        f"\n🛡️ *BingX VST Demo:* `{vst_snap['balance_vst']:.2f} VST` (MTM `{vst_snap['equity_vst']:.2f}` | Açık: `{vst_snap['open_count']}`)"
        if vst_snap else ""
    )
    return (
        f"⚔️ *JANITOR v5.0 vs RC HAWK — GÜNLÜK ARENA KARNESİ*\n"
        f"{leader} · BTC 4H: `{btc_regime}` (`${btc_close:,.1f}`)\n\n"
        f"🟢 *JANITOR v5.0 (30m Multi-Regime + 3-Kademeli TP):*\n"
        f"• Kasa: `${jan_sc['start_equity']:.0f}` → *${jan_sc['mtm_equity']:.2f}* (`{jan_sc['return_pct']:+.2f}%`)\n"
        f"• İşlem: `{jan_sc['closed_count']}` (WR `%{jan_sc['win_rate_pct']}` · PF `{jan_sc['profit_factor']}` · `{jan_sc['total_net_r']:+.2f}R` · DD `%{jan_sc['max_dd_pct']}`)\n\n"
        f"🟠 *RC HAWK V4.0 (15m Wyckoff/OB/IFVG):*\n"
        f"• Kasa: `${hawk_sc['start_equity']:.0f}` → *${hawk_sc['mtm_equity']:.2f}* (`{hawk_sc['return_pct']:+.2f}%`)\n"
        f"• İşlem: `{hawk_sc['closed_count']}` (WR `%{hawk_sc['win_rate_pct']}` · PF `{hawk_sc['profit_factor']}` · `{hawk_sc['total_net_r']:+.2f}R` · DD `%{hawk_sc['max_dd_pct']}`)"
        f"{vst_line}"
    )


def _load_vst_snapshot() -> dict | None:
    if not VST_STATUS_FILE.exists():
        return None
    try:
        return json.loads(VST_STATUS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None


def rebuild_arena_outputs(
    jan_ledger: PaperLedger,
    hawk_ledger: HawkLedger,
    btc_regime: str,
    btc_close: float,
    jan_universe: int,
    hawk_universe: int,
    web_token: str,
    jan_frames: dict[str, pd.DataFrame] | None = None,
    hawk_frames: dict[str, pd.DataFrame] | None = None,
) -> dict:
    jan_sc = jan_ledger.scorecard(jan_frames)
    hawk_sc = hawk_ledger.scorecard(hawk_frames)
    vst_snap = _load_vst_snapshot()
    leg_val = compute_leg_validator_stats(jan_ledger.get_closed_trades(limit=1000))
    write_arena_dashboard(
        ARENA_BOARD_FILE,
        jan_score=jan_sc, jan_hist=jan_ledger.get_equity_history(),
        jan_open=jan_ledger.get_open_positions(), jan_closed=jan_ledger.get_closed_trades(limit=40),
        hawk_score=hawk_sc, hawk_hist=hawk_ledger.get_equity_history(),
        hawk_open=hawk_ledger.get_open_positions(), hawk_closed=hawk_ledger.get_closed_trades(limit=40),
        vst_snapshot=vst_snap, btc_regime=btc_regime, btc_close=btc_close,
        jan_universe=jan_universe, hawk_universe=hawk_universe, token_query=web_token,
        leg_validator=leg_val,
    )
    summary = {
        "updated_utc": datetime.now(timezone.utc).isoformat(),
        "btc_regime": btc_regime,
        "btc_close": btc_close,
        "janitor_universe": jan_universe,
        "hawk_universe": hawk_universe,
        "janitor": jan_sc,
        "janitor_leg_validator": leg_val,
        "rc_hawk_v4": hawk_sc,
        "bingx_vst_demo": vst_snap,
    }
    SCANNER_DIR.mkdir(parents=True, exist_ok=True)
    ARENA_SUMMARY_FILE.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return summary


def main() -> int:
    load_dotenv()
    ap = argparse.ArgumentParser(description="Janitor (1H) vs RC Hawk V4.0 (15m) — 24/7 Canlı Arena")
    ap.add_argument("--once", action="store_true", help="Tek tam Arena döngüsü (Janitor 1H + Hawk 15m) çalıştır ve çık")
    ap.add_argument("--watch", action="store_true", help="24/7 sürekli çalıştır (15dk Hawk + 1H Janitor)")
    ap.add_argument("--serve", action="store_true", help="Canlı Web Arena Panosu HTTP sunucusunu başlat")
    ap.add_argument("--tunnel", action="store_true", help="Cloudflare Quick Tunnel açıp telefondan erişim HTTPS linkini Telegram'a gönder")
    ap.add_argument("--no-keep-awake", action="store_true", help="Windows uyanık tutma (uyku engelleyici) kilidini kapat")
    ap.add_argument("--host", default="0.0.0.0", help="Web sunucusu dinleme adresi (varsayılan: 0.0.0.0)")
    ap.add_argument("--port", type=int, default=8080, help="Web sunucusu portu (varsayılan: 8080)")
    ap.add_argument("--vst-demo", action="store_true", help="Janitor işlemlerini BingX VST Sandbox Demo hesabına aynala")
    ap.add_argument("--full-lev", action="store_true", help="BingX VST'de Cross + coinin maks kaldıracını (FullX) kullan")
    ap.add_argument("--equity", type=Decimal, default=Decimal("10"), help="Başlangıç sanal kasa (varsayılan: 10)")
    ap.add_argument("--risk", type=Decimal, default=Decimal("1.0"), help="İşlem başına risk % (varsayılan: 1.0)")
    ap.add_argument("--max-floor-risk", type=Decimal, default=Decimal("2.5"), help="Küçük kasa ($10) min_cost tamamlama üst risk % (varsayılan: 2.5)")
    ap.add_argument("--max-lev", type=Decimal, default=Decimal("5"), help="Tek pozisyon kontrat tavanı (varsayılan: 5)")
    ap.add_argument("--max-pos", type=int, default=20, help="Güvenlik amaçlı üst pozisyon tavanı (varsayılan: 20)")
    ap.add_argument("--max-same-dir", type=int, default=10, help="Janitor aynı yönde maks riskli (BE altı) pozisyon (varsayılan: 10)")
    ap.add_argument("--max-total-risk", type=float, default=15.0, help="Janitor toplam açık kalan SL risk tavanı (% kasa, varsayılan: 15; BE üstü=0)")
    ap.add_argument("--max-total-lev", type=float, default=20.0, help="Janitor toplam açık kontrat/kasa tavanı (×, varsayılan: 20)")
    ap.add_argument("--engine", choices=("v5_hybrid", "v4_asym", "v3_donchian"), default="v5_hybrid", help="Janitor motoru (varsayılan: v5_hybrid)")
    ap.add_argument("--jan-tf", choices=("30m", "1h"), default="30m", help="Janitor tarama periyodu (varsayılan: 30m)")
    ap.add_argument("--daily-loss-cap", type=float, default=10.0, help="Günlük zarar kilidi % (00:00 UTC'ye kadar yeni işlem durur, varsayılan: 10.0)")
    ap.add_argument("--one-per-coin-day", action="store_true", help="Coin başına günde maks 1 işlem kısıtını aç (varsayılan: kapalı)")
    ap.add_argument("--min-adx4", type=float, default=24.0, help="Coin 4H ADX(14) alt eşiği (varsayılan: 24.0)")
    ap.add_argument("--max-ext-atr", type=float, default=1.25, help="Kırılım kovalama üst sınırı ATR (varsayılan: 1.25)")
    ap.add_argument("--min-stop-pct", type=float, default=1.0, help="Dar-stop komisyon kalkanı % (varsayılan: 1.0)")
    ap.add_argument("--min-vol", type=float, default=300_000.0, help="Janitor min 24s hacim (varsayılan: 300k)")
    ap.add_argument("--jan-top", type=int, default=220, help="Janitor taranacak en likit coin sayısı (varsayılan: 220; 0=tümü)")
    ap.add_argument("--hawk-top", type=int, default=50, help="RC Hawk 15m taranacak en likit coin sayısı (varsayılan: 50)")
    ap.add_argument("--no-telegram", action="store_true", help="Telegram bildirimlerini kapat")
    ap.add_argument("--reset-hawk", action="store_true", help="Yalnızca RC Hawk paper veritabanını sıfırla")
    args = ap.parse_args()

    if args.reset_hawk:
        for p in (HAWK_DB_FILE, HAWK_JSONL_FILE):
            if p.exists():
                p.unlink()
        HawkLedger(HAWK_DB_FILE, HAWK_JSONL_FILE, start_equity=float(args.equity), max_concurrent=args.max_pos)
        print(f"RC Hawk Paper sıfırlandı — başlangıç kasası: ${args.equity}")
        return 0

    if not args.once and not args.watch:
        ap.print_help()
        return 0

    if not args.no_keep_awake and enable_windows_keep_awake():
        atexit.register(disable_windows_keep_awake)
        print("[GÜÇ]    Windows uyku engelleyici aktif (ekran kapanabilir, sistem uyanık kalır).", flush=True)

    web_token = ensure_env_token() if args.serve else os.environ.get("ARENA_WEB_TOKEN", "").strip()
    if args.serve:
        start_arena_web_server(SCANNER_DIR, host=args.host, port=args.port, token=web_token)
        print(f"[WEB]    Canlı Arena Panosu yayında -> http://127.0.0.1:{args.port}/?token={web_token}", flush=True)

    tunnel: CloudflareTunnel | None = None
    if args.tunnel and args.serve:
        def _notify_tunnel(pub_url: str) -> None:
            full_link = f"{pub_url}/?token={web_token}"
            print(f"[TÜNEL]  Telefon / Uzak Erişim Linki: {full_link}", flush=True)
            if not args.no_telegram:
                send_telegram(
                    f"🌐 *JANITOR vs RC HAWK — CANLI PANO HAZIR*\n"
                    f"Telefon veya tarayıcıdan 7/24 izlemek için tıkla:\n"
                    f"[Canlı Arena Panosunu Aç]({full_link})\n\n"
                    f"_Not: Bilgisayar açık kaldıkça bu link çalışır; yeniden başlarsa yeni link otomatik buraya düşer._"
                )

        tunnel = CloudflareTunnel(port=args.port, url_file=TUNNEL_URL_FILE, on_url=_notify_tunnel)
        atexit.register(tunnel.stop)
        got = tunnel.start(wait_sec=20.0)
        if not got:
            print("[TÜNEL]  Uyarı: cloudflared bulunamadı veya 20 sn içinde link alınamadı (yerel ağ erişimi aktif).", flush=True)

    eff_tf = args.jan_tf if args.engine == "v5_hybrid" else "1h"
    jan_top_n = args.jan_top if (args.jan_top and args.jan_top > 0) else None
    jan_cfg = ScannerConfig(
        timeframe=eff_tf, don_len=40 if eff_tf == "30m" else 60,
        trail_mult=3.5, regime_mode="DUAL_4H",
        equity=args.equity, risk_pct=args.risk, max_lev=args.max_lev,
        min_vol_ratio=1.2, enable_s3=False, time_stop_bars=36 if eff_tf == "30m" else 24,
        enable_momentum=True,
        min_own_adx4=args.min_adx4, max_ext_atr=args.max_ext_atr, min_stop_pct=args.min_stop_pct,
        engine_mode=args.engine,
        max_floor_risk_pct=args.max_floor_risk,
    )
    jan_ledger = PaperLedger(
        PAPER_DB_FILE, PAPER_JSONL_FILE,
        start_equity=float(args.equity), max_concurrent=args.max_pos,
        max_total_risk_pct=args.max_total_risk, max_total_notional_lev=args.max_total_lev,
        max_same_dir=args.max_same_dir,
        daily_loss_cap_pct=args.daily_loss_cap,
        one_per_coin_day=args.one_per_coin_day,
    )
    hawk_ledger = HawkLedger(HAWK_DB_FILE, HAWK_JSONL_FILE, start_equity=float(args.equity), max_concurrent=min(args.max_pos, 10))
    vst_adapter = BingxVstDemoAdapter() if args.vst_demo else None
    ex = build_exchange()

    cache_4h: dict[str, pd.DataFrame] = {}
    last_jan_frames: dict[str, pd.DataFrame] = {}
    last_jan_slot: str | None = None
    last_daily_date: str | None = None
    jan_universe = 0
    hawk_universe = args.hawk_top
    btc_regime = "UNKNOWN"
    btc_close = 0.0

    def _one_tick(force_janitor: bool = False) -> None:
        nonlocal last_jan_slot, last_daily_date, jan_universe, hawk_universe, btc_regime, btc_close, last_jan_frames
        now = datetime.now(timezone.utc)
        if eff_tf == "30m":
            slot_key = now.strftime("%Y-%m-%dT%H:") + ("30" if now.minute >= 30 else "00")
        else:
            slot_key = now.strftime("%Y-%m-%dT%H")
        run_jan = force_janitor or (slot_key != last_jan_slot)

        if run_jan:
            if jan_cfg.engine_mode == "v5_hybrid":
                eng_hdr = f"JANITOR v5.0 HİBRİT 30M (3-Kademeli TP + 24s Kalkan + MinEmirTamamla | GünKilit %{args.daily_loss_cap:g})"
            elif jan_cfg.engine_mode == "v4_asym":
                eng_hdr = f"JANITOR v4.0 ASİMETRİK (4H_DON20_L + 1H_SWP2R_S + 4H_PB_S + 4H_S4_L | GünKilit %{args.daily_loss_cap:g})"
            else:
                eng_hdr = f"JANITOR v3.0 (1H DUAL_4H + ADX4>={jan_cfg.min_own_adx4:g})"
            print(f"\n[ARENA]  === {eff_tf.upper()} {eng_hdr} + VST ({now.strftime('%Y-%m-%d %H:%M UTC')}) ===", flush=True)
            res = run_scan(
                ex, jan_cfg, top_n=jan_top_n, min_quote_vol=args.min_vol,
                notify_tg=not args.no_telegram, include_tradfi=False,
                paper_ledger=jan_ledger, vst_adapter=vst_adapter, full_lev=args.full_lev,
            )
            btc_regime = res["btc_regime"]
            btc_close = float(res["btc_close"])
            jan_universe = int(res["scanned"])
            last_jan_frames = res.get("frames") or last_jan_frames
            last_jan_slot = slot_key
        else:
            btc_4h = fetch_closed_ohlcv(ex, "BTC/USDT:USDT", timeframe="4h", limit=120)
            btc_regime, btc_close, _ = compute_btc_regime(btc_4h, 50)

        print(f"\n[ARENA]  === 15DK RC HAWK V4.0 DÖNGÜSÜ ({now.strftime('%Y-%m-%d %H:%M UTC')}) ===", flush=True)
        _, hawk_universe, hawk_frames = run_hawk_cycle(
            ex, hawk_ledger, jan_cfg, hawk_top=args.hawk_top,
            min_quote_vol=max(args.min_vol, 1_000_000.0),
            cache_4h=cache_4h, refresh_4h=run_jan,
        )
        # Açık Janitor pozisyonları için en taze 15m/1H kapanış fiyatlarını MTM hesabına aktar
        mtm_jan_frames = {**last_jan_frames, **hawk_frames}

        summary = rebuild_arena_outputs(
            jan_ledger, hawk_ledger, btc_regime, btc_close,
            jan_universe, hawk_universe, web_token,
            jan_frames=mtm_jan_frames, hawk_frames=hawk_frames,
        )
        print(f"[ARENA]  Birleşik Pano güncellendi: {ARENA_BOARD_FILE.resolve()}", flush=True)

        # Günlük 00:00 UTC kafa kafaya Arena karnesi
        day_key = now.strftime("%Y-%m-%d")
        if (not args.no_telegram) and now.hour == 0 and last_daily_date != day_key:
            msg = format_arena_daily_tg(
                summary["janitor"], summary["rc_hawk_v4"], summary["bingx_vst_demo"],
                btc_regime, btc_close,
            )
            ok, info = send_telegram(msg)
            print(f"[BİLDİR] Günlük Arena Karnesi: {info}", flush=True)
            if ok:
                last_daily_date = day_key

    if args.once:
        _one_tick(force_janitor=True)
        return 0

    first = True
    while True:
        try:
            _one_tick(force_janitor=first)
            first = False
        except Exception as exc:
            print(f"[ARENA-HATA] Döngü hatası (sonraki 15dk'da devam edecek): {exc}", flush=True)
        wait_s = seconds_until_next_15m(buffer_sec=18)
        nxt = (datetime.now(timezone.utc) + timedelta(seconds=wait_s)).strftime("%H:%M:%S UTC")
        print(f"[BEKLE]  Sonraki 15dk Arena döngüsü: {nxt} ({wait_s/60:.1f} dk sonra)...", flush=True)
        time.sleep(wait_s)


if __name__ == "__main__":
    sys.exit(main())
