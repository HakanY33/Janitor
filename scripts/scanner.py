"""Canlı BingX 4H Sniper Tarayıcı — S1 (Donchian40 + Chandelier Trail) & S3 (Funding Squeeze).

Kullanım örnekleri:
    # En likit 50 BingX USDT vadeli coini tek sefer tara, HTML pano + terminal çıktısı üret:
    python -m scripts.scanner --once --top 50 --equity 100 --risk 1.5 --regime BTC_4H

    # Tüm aktif BingX USDT vadeli coinlerini tara (bağımsız / Forex modu):
    python -m scripts.scanner --once --all --equity 100 --risk 1.5 --regime OWN_4H

    # Her 4H mum kapanışından 15 sn sonra otomatik tara (+ .env varsa Telegram'a bildir):
    python -m scripts.scanner --watch --top 60 --equity 100 --risk 1.5

    # Açık pozisyonunu kaydet (her 4H kapanışında Chandelier Trail SL güncellemesi al):
    python -m scripts.scanner --add-pos SOL/USDT:USDT LONG 145.20 138.10
    python -m scripts.scanner --list-pos
    python -m scripts.scanner --close-pos SOL/USDT:USDT
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import ccxt
import pandas as pd

from src.scanner.copilot import (
    evaluate_manual_position,
    format_manual_advice_card,
    load_copilot_state,
    save_copilot_state,
    should_notify_manual,
)
from src.scanner.html_board import write_live_board, write_paper_dashboard
from src.scanner.notify import (
    format_daily_scorecard,
    format_paper_entry_card,
    format_paper_exit_card,
    format_telegram_message,
    send_telegram,
)
from src.scanner.paper_bot import PaperLedger
from src.scanner.s1_donchian import (
    REGIME_MODES,
    MarketMeta,
    OpenPosition,
    ScannerConfig,
    SignalCard,
    TrailUpdate,
    compute_btc_regime,
    compute_trail_update,
    evaluate_symbol,
)
from src.scanner.v4_asymmetric import compute_market_flush_breadth, evaluate_v4_symbol
from src.scanner.v5_hybrid import compute_market_72h_median, compute_v5_flush_breadth, evaluate_v5_symbol
from src.scanner.vst_adapter import BingxVstDemoAdapter

SCANNER_DIR = Path("logs/scanner")
POSITIONS_FILE = SCANNER_DIR / "positions.json"
BOARD_FILE = SCANNER_DIR / "live_board.html"
PAPER_BOARD_FILE = SCANNER_DIR / "paper_dashboard.html"
PAPER_DB_FILE = SCANNER_DIR / "paper_bot.db"
PAPER_JSONL_FILE = SCANNER_DIR / "paper_trades.jsonl"
LAST_SCAN_FILE = SCANNER_DIR / "last_scan.json"
VST_STATUS_FILE = SCANNER_DIR / "vst_status.json"
COPILOT_STATE_FILE = SCANNER_DIR / "copilot_state.json"
OHLCV_LIMIT = 620  # 1H'de ~154 tam 4H mumu (>3x EMA50 + ADX14 hafızası); tek BingX REST çağrısı (v3.0)


def build_exchange() -> ccxt.Exchange:
    ex = ccxt.bingx({
        "enableRateLimit": True,
        "rateLimit": 550,
        "options": {"defaultType": "swap"},
    })
    ex.load_markets()
    return ex


def extract_meta(market: dict) -> MarketMeta:
    """Borsa market nesnesinden hassasiyet ve limitleri okur (CLAUDE.md #5)."""
    prec = market.get("precision") or {}
    lims = market.get("limits") or {}
    amt_lims = lims.get("amount") or {}
    cost_lims = lims.get("cost") or {}

    def _dec(val, default: str = "0") -> Decimal:
        if val is None:
            return Decimal(default)
        return Decimal(str(val))

    return MarketMeta(
        tick=_dec(prec.get("price"), "0"),
        step=_dec(prec.get("amount"), "0"),
        min_qty=_dec(amt_lims.get("min"), "0"),
        min_cost=_dec(cost_lims.get("min"), "2"),
    )


def is_tradfi_synthetic(symbol: str) -> bool:
    """BingX sentetik hisse/emtia/endeks/forex kontratlarını (NCFX*, NCSK*, NCCO*, NCSI*, NC*2*) ayıklar."""
    base = symbol.split("/", 1)[0].upper()
    return base.startswith(("NCFX", "NCSK", "NCCO", "NCSI")) or (base.startswith("NC") and "2" in base)


def _retry_api(fn, *args, retries: int = 5, **kwargs):
    """Geçici hız limiti (100410) veya ağ hatalarında üstel bekleme ile tekrar dener."""
    delay = 1.5
    for attempt in range(retries):
        try:
            return fn(*args, **kwargs)
        except (ccxt.RateLimitExceeded, ccxt.DDoSProtection, ccxt.NetworkError, ccxt.ExchangeError) as exc:
            msg = str(exc).lower()
            retryable = isinstance(exc, (ccxt.RateLimitExceeded, ccxt.DDoSProtection, ccxt.NetworkError)) or (
                "100410" in msg or "too many requests" in msg
            )
            if not retryable or attempt == retries - 1:
                raise
            time.sleep(delay)
            delay *= 2.0


def select_symbols(
    ex: ccxt.Exchange,
    top_n: int | None,
    min_quote_vol: float,
    include_tradfi: bool = False,
) -> list[str]:
    """Aktif BingX USDT perpetual swap sembollerini 24s USDT hacmine göre sıralar."""
    active_swaps = {
        sym for sym, m in ex.markets.items()
        if m.get("swap") and m.get("linear") and m.get("quote") == "USDT" and m.get("active", True)
        and (include_tradfi or not is_tradfi_synthetic(sym))
    }
    tickers = _retry_api(ex.fetch_tickers, list(active_swaps)) if active_swaps else {}
    ranked: list[tuple[float, str]] = []
    for sym in active_swaps:
        t = tickers.get(sym) or {}
        qv = t.get("quoteVolume")
        if qv is None:
            base_v = t.get("baseVolume") or 0.0
            last_p = t.get("last") or 0.0
            qv = float(base_v) * float(last_p)
        qv = float(qv or 0.0)
        if qv >= min_quote_vol:
            ranked.append((qv, sym))
    ranked.sort(key=lambda x: -x[0])
    syms = [s for _, s in ranked]
    if top_n is not None and top_n > 0:
        syms = syms[:top_n]
    if "BTC/USDT:USDT" in active_swaps and "BTC/USDT:USDT" not in syms:
        syms.insert(0, "BTC/USDT:USDT")
    return syms


def fetch_closed_ohlcv(ex: ccxt.Exchange, symbol: str, timeframe: str = "4h", limit: int = OHLCV_LIMIT) -> pd.DataFrame:
    """Son kapanmış `timeframe` mumlarını çeker; kapanmamış son mumu kesinlikle atar (CLAUDE.md #3)."""
    step_ms = int(pd.Timedelta(timeframe).total_seconds() * 1000)
    now_ms = ex.milliseconds()
    closed_until = (now_ms // step_ms) * step_ms  # Oluşmakta olan mumun başlangıcı

    raw = _retry_api(ex.fetch_ohlcv, symbol, timeframe=timeframe, limit=limit)
    rows = [r for r in raw if r[0] < closed_until]
    if not rows:
        return pd.DataFrame(columns=["ts", "open", "high", "low", "close", "volume"])
    df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])
    df["ts"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    df = df.drop_duplicates(subset=["ts"]).sort_values("ts").reset_index(drop=True)
    return df


def fetch_closed_4h(ex: ccxt.Exchange, symbol: str, limit: int = OHLCV_LIMIT) -> pd.DataFrame:
    """Geriye dönük uyumluluk için 4H kısayolu."""
    return fetch_closed_ohlcv(ex, symbol, timeframe="4h", limit=limit)


def fetch_batch_funding(ex: ccxt.Exchange) -> dict[str, float]:
    """Tek çağrıda tüm BingX swap'larının anlık funding oranlarını alır (rate-limit dostu)."""
    try:
        all_f = _retry_api(ex.fetch_funding_rates)
        return {
            sym: float(v["fundingRate"])
            for sym, v in all_f.items()
            if isinstance(v, dict) and v.get("fundingRate") is not None
        }
    except ccxt.BaseError:
        return {}


def fetch_recent_funding(ex: ccxt.Exchange, symbol: str, batch_rate: float | None = None) -> list[float] | None:
    """Anlık funding aşırı değilse tekil geçmiş çağrısı yapmaz; aşırıysa son 3 dönemi doğrular."""
    if batch_rate is not None and -0.00010 < batch_rate < 0.00020:
        return [batch_rate]
    try:
        hist = _retry_api(ex.fetch_funding_rate_history, symbol, limit=3)
        if hist:
            rates = [float(x["fundingRate"]) for x in hist if x.get("fundingRate") is not None]
            if rates:
                return rates
    except ccxt.BaseError:
        pass
    return [batch_rate] if batch_rate is not None else None


# ── Açık Pozisyon Takibi (logs/scanner/positions.json) ───────────────────────

def load_positions(path: Path = POSITIONS_FILE) -> list[OpenPosition]:
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [OpenPosition(**row) for row in raw]


def save_positions(positions: list[OpenPosition], path: Path = POSITIONS_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([asdict(p) for p in positions], indent=2, ensure_ascii=False), encoding="utf-8")


def normalize_symbol(raw: str) -> str:
    s = raw.strip().upper()
    if "/" not in s:
        return f"{s}/USDT:USDT"
    if ":" not in s:
        return f"{s}:USDT"
    return s


# ── Tek Tarama Döngüsü ───────────────────────────────────────────────────────

def run_scan(
    ex: ccxt.Exchange,
    cfg: ScannerConfig,
    top_n: int | None,
    min_quote_vol: float,
    notify_tg: bool,
    include_tradfi: bool = False,
    paper_ledger: PaperLedger | None = None,
    vst_adapter: BingxVstDemoAdapter | None = None,
    full_lev: bool = False,
) -> dict:
    symbols = select_symbols(ex, top_n=top_n, min_quote_vol=min_quote_vol, include_tradfi=include_tradfi)
    positions = load_positions()
    pos_syms = {p.symbol for p in positions}
    paper_syms = {p.symbol for p in paper_ledger.get_open_positions()} if paper_ledger else set()
    all_needed = list(dict.fromkeys(["BTC/USDT:USDT", *pos_syms, *paper_syms, *symbols]))

    tf_u = cfg.timeframe.upper()
    if cfg.engine_mode == "v5_hybrid":
        mode_lbl = "v5.0 HİBRİT 3-KADEMELİ TP (30M_SWP_S + 30M_DON40_L + 4H_PB_S + 4H_S4_L)"
    elif cfg.engine_mode == "v4_asym":
        mode_lbl = "v4.0 ASİMETRİK (4H_DON20_L + 1H_SWP2R_S + 4H_PB_S + 4H_S4_L)"
    else:
        mode_lbl = f"v3.0 don={cfg.don_len}"
    print(f"[TARAMA] {len(symbols)} BingX USDT vadeli sembol taranıyor (tf={tf_u}, motor={mode_lbl}, rejim={cfg.regime_mode})...", flush=True)

    frames: dict[str, pd.DataFrame] = {}
    metas: dict[str, MarketMeta] = {}
    taker_fees: dict[str, Decimal] = {}
    errors: list[str] = []

    # 1) Önce BTC 4H rejim + BTC 1H kısa vade momentum verisini ve toplu anlık funding oranlarını çek
    btc_4h = fetch_closed_ohlcv(ex, "BTC/USDT:USDT", timeframe="4h", limit=180)
    btc_1h = fetch_closed_ohlcv(ex, "BTC/USDT:USDT", timeframe="1h", limit=60) if (cfg.enable_momentum and cfg.engine_mode == "v3_donchian") else None
    if cfg.timeframe == "4h":
        frames["BTC/USDT:USDT"] = btc_4h
    btc_regime, btc_close, btc_ema = compute_btc_regime(btc_4h, cfg.regime_len)
    batch_funding = fetch_batch_funding(ex)
    print(f"[REJİM]  BTC 4H EMA{cfg.regime_len}: {btc_regime} (Close={btc_close:,.2f} | EMA={btc_ema:,.2f})", flush=True)

    # 2) Sembolleri tara
    signals: list[SignalCard] = []
    watchlist: list[SignalCard] = []

    if cfg.engine_mode == "v5_hybrid":
        fetch_tf = "30m" if cfg.timeframe in ("30m", "30min") else "1h"
        for idx, sym in enumerate(all_needed, 1):
            if sym not in ex.markets:
                continue
            try:
                df = frames[sym] if sym in frames else fetch_closed_ohlcv(ex, sym, timeframe=fetch_tf, limit=OHLCV_LIMIT)
                frames[sym] = df
                metas[sym] = extract_meta(ex.markets[sym])
                if ex.markets[sym].get("taker") is not None:
                    taker_fees[sym] = Decimal(str(ex.markets[sym]["taker"]))
            except ccxt.BaseError as exc:
                errors.append(f"{sym}: {exc}")
            if idx % 40 == 0:
                print(f"  ... {idx}/{len(all_needed)} veri indirildi", flush=True)

        scanned_frames = {s: frames[s] for s in symbols if s in frames}
        tf_pd = "30min" if fetch_tf == "30m" else "1h"
        flush_breadth, valid_br = compute_v5_flush_breadth(scanned_frames, tf=tf_pd)
        mkt_72h_med, valid_72 = compute_market_72h_median(scanned_frames, tf=tf_pd)
        print(
            f"[PİYASA] 72s Medyan: {mkt_72h_med*100:+.2f}% ({valid_72} coin) | "
            f"48s Sistemik Çöküş Breadth: %{flush_breadth*100:.1f} ({valid_br} coin; S4>=%25, Tepki<=-%5)",
            flush=True,
        )

        for sym in symbols:
            df = frames.get(sym)
            meta = metas.get(sym)
            if df is None or meta is None or df.empty:
                continue
            fund = [batch_funding[sym]] if sym in batch_funding else None
            sigs, near = evaluate_v5_symbol(
                sym, df, btc_4h, meta, cfg,
                market_flush_breadth=flush_breadth,
                market_72h_median=mkt_72h_med,
                funding_rates=fund,
            )
            signals.extend(sigs)
            if near is not None:
                watchlist.append(near)

        signals.sort(key=lambda s: (0 if s.kind in ("V5_S4_FLUSH_4H_LONG", "V5_TEPKI_30M_LONG") else 1, -s.vol_ratio))
    elif cfg.engine_mode == "v4_asym":
        # v4.0 Asimetrik: Önce tüm 1H mumları çek -> nedensel S4 piyasa panik yaygınlığını (breadth) hesapla -> değerlendir
        for idx, sym in enumerate(all_needed, 1):
            if sym not in ex.markets:
                continue
            try:
                df = frames[sym] if sym in frames else fetch_closed_ohlcv(ex, sym, timeframe="1h", limit=OHLCV_LIMIT)
                frames[sym] = df
                metas[sym] = extract_meta(ex.markets[sym])
                if ex.markets[sym].get("taker") is not None:
                    taker_fees[sym] = Decimal(str(ex.markets[sym]["taker"]))
            except ccxt.BaseError as exc:
                errors.append(f"{sym}: {exc}")
            if idx % 30 == 0:
                print(f"  ... {idx}/{len(all_needed)} veri indirildi", flush=True)

        scanned_frames = {s: frames[s] for s in symbols if s in frames}
        flush_breadth, valid_br = compute_market_flush_breadth(scanned_frames)
        print(f"[PANİK]  48s Sistemik Çöküş Breadth: %{flush_breadth*100:.1f} ({valid_br} geçerli coin; S4 eşiği >=%25)", flush=True)

        for sym in symbols:
            df = frames.get(sym)
            meta = metas.get(sym)
            if df is None or meta is None or df.empty:
                continue
            fund = [batch_funding[sym]] if sym in batch_funding else None
            sigs, near = evaluate_v4_symbol(
                sym, df, btc_4h, meta, cfg,
                market_flush_breadth=flush_breadth, funding_rates=fund,
            )
            signals.extend(sigs)
            if near is not None:
                watchlist.append(near)

        # Öncelik: 1) V4_S4_FLUSH_4H_LONG (PF 2.25) -> 2) Diğer v4 bacakları RankVOL hacim sırası
        signals.sort(key=lambda s: (0 if s.kind == "V4_S4_FLUSH_4H_LONG" else 1, -s.vol_ratio))
    else:
        for idx, sym in enumerate(all_needed, 1):
            if sym not in ex.markets:
                continue
            try:
                df = frames[sym] if sym in frames else fetch_closed_ohlcv(ex, sym, timeframe=cfg.timeframe, limit=OHLCV_LIMIT)
                frames[sym] = df
                meta = extract_meta(ex.markets[sym])
                metas[sym] = meta
                if ex.markets[sym].get("taker") is not None:
                    taker_fees[sym] = Decimal(str(ex.markets[sym]["taker"]))
                if sym not in symbols:
                    continue
                fund = fetch_recent_funding(ex, sym, batch_rate=batch_funding.get(sym))
                sigs, near = evaluate_symbol(sym, df, btc_4h, meta, cfg, funding_rates=fund, btc_1h=btc_1h)
                signals.extend(sigs)
                if near is not None:
                    watchlist.append(near)
            except ccxt.BaseError as exc:
                errors.append(f"{sym}: {exc}")
            if idx % 20 == 0:
                print(f"  ... {idx}/{len(all_needed)} tarandı ({len(signals)} sinyal, {len(watchlist)} pusuda)", flush=True)

        # RankVOL önceliği: S1 ve S2 Momentum eşit öncelikli, en yüksek hacim sıçraması en üste!
        signals.sort(key=lambda s: (0 if s.kind in ("S1_BREAKOUT", "S2_MOMENTUM") else 1, -s.vol_ratio))
    watchlist.sort(key=lambda w: (w.dist_to_breakout_pct, -w.vol_ratio))

    # 3) Açık pozisyonların Chandelier Trail SL güncellemelerini hesapla
    trail_updates: list[TrailUpdate] = []
    updated_positions: list[OpenPosition] = []
    for pos in positions:
        df = frames.get(pos.symbol)
        if df is None or df.empty or pos.symbol not in ex.markets:
            updated_positions.append(pos)
            continue
        meta = extract_meta(ex.markets[pos.symbol])
        upd = compute_trail_update(pos, df, cfg, meta.tick)
        trail_updates.append(upd)
        # Pozisyon dosyasını yeni peak/SL ile güncel tut (stopped_out olanları kullanıcı kapatır)
        new_peak = max(pos.peak, float(df["high"].iloc[-1])) if pos.side == "LONG" else min(pos.peak, float(df["low"].iloc[-1]))
        updated_positions.append(OpenPosition(
            symbol=pos.symbol, side=pos.side, entry=pos.entry,
            initial_sl=pos.initial_sl, current_sl=upd.new_sl if upd.moved else pos.current_sl,
            peak=new_peak, opened_ts=pos.opened_ts,
        ))
    if positions:
        save_positions(updated_positions)

    # 4) Terminal özeti
    print("\n" + "=" * 96)
    print(f"AKTİF SİNYALLER ({len(signals)}) — RankVOL Hacim Öncelikli | Kasa=${cfg.equity} Risk=%{cfg.risk_pct}")
    print("=" * 96)
    if not signals:
        print(f"  (Bu {tf_u} kapanışında yeni aktif kırılım yok.)")
    for s in signals:
        fund_s = f"Fund {s.funding_rate:+.4f}%" if s.funding_rate is not None else "Fund -"
        ok_s = "" if s.min_order_ok else " [MİN EMİR ALTI]"
        print(
            f"  [{s.kind:18s}] {s.symbol:18s} {s.side:5s} | Giriş={s.entry:<10g} SL={s.initial_sl:<10g} (-%{s.stop_pct:.2f}) | "
            f"Lot={s.qty:<8g} (~${s.notional:<6.1f}) | Vol={s.vol_ratio:.2f}x | {fund_s}{ok_s}"
        )
        print(f"      Neden: {s.why_tr}")

    print("\n" + "-" * 96)
    print(f"PUSUDA BEKLENENLER — Kırılıma <=%{cfg.near_pct} Kalanlar ({len(watchlist)}, ilk 10):")
    print("-" * 96)
    for w in watchlist[:10]:
        print(
            f"  {w.symbol:18s} {w.side:5s} | Güncel={w.entry:<10g} Seviye={w.breakout_level:<10g} "
            f"(%{w.dist_to_breakout_pct:.2f} kaldı) | Vol={w.vol_ratio:.2f}x"
        )

    if trail_updates:
        print("\n" + "-" * 96)
        print("AÇIK POZİSYONLAR — CHANDELIER TRAIL SL GÜNCELLEMELERİ:")
        print("-" * 96)
        for u in trail_updates:
            print(f"  {u.symbol:18s} {u.side:5s} | Anlık {u.current_r:+.2f}R | {u.note_tr}")

    if errors:
        print(f"\n[UYARI] {len(errors)} sembolde borsa hatası (ilk 3): {errors[:3]}")

    # 5) Canlı HTML Pano, Paper Bot döngüsü & JSON kayıt
    board = write_live_board(
        BOARD_FILE, cfg, len(symbols), btc_regime, btc_close, btc_ema,
        signals, watchlist, trail_updates, frames,
    )
    paper_summary = None
    if paper_ledger is not None:
        sig_by_sym = {s.symbol: s for s in signals}
        rep = paper_ledger.process_cycle(cfg, signals, frames, metas, batch_funding, taker_fees=taker_fees)
        score = paper_ledger.scorecard(frames)
        paper_board = write_paper_dashboard(
            PAPER_BOARD_FILE, cfg, len(symbols), btc_regime, btc_close,
            score, paper_ledger.get_equity_history(), rep.open_positions,
            paper_ledger.get_closed_trades(limit=60), signals, watchlist, frames,
        )
        print("\n" + "=" * 96)
        print(
            f"[PAPER]  Kasa: ${score['start_equity']:.0f} -> MTM ${score['mtm_equity']:.2f} ({score['return_pct']:+.2f}%) | "
            f"Açık: {score['open_count']} | Kapalı: {score['closed_count']} (WR %{score['win_rate_pct']}, PF {score['profit_factor']}) | "
            f"Maks DD: %{score['max_dd_pct']}"
        )
        if rep.opened:
            for p in rep.opened:
                print(f"  + AÇILDI: {p.symbol} {p.side} @ {p.entry_price} | SL={p.initial_sl} | Lot={p.qty} (Risk ${p.risk_usd:.2f})")
        if rep.closed:
            for ct in rep.closed:
                print(f"  × KAPANDI: {ct.symbol} {ct.side} -> {ct.reason} | {ct.net_r:+.2f}R ({ct.net_pnl:+.2f}$)")
        if rep.trail_moved:
            for sym, sd, osl, nsl, cr in rep.trail_moved:
                print(f"  ~ TRAIL SL: {sym} {sd} ({cr:+.2f}R) | {osl} -> {nsl}")
        print(f"[PAPER]  Günlük Kontrol Panosu: {paper_board.resolve()}", flush=True)
        paper_summary = {"score": score, "opened": len(rep.opened), "closed": len(rep.closed), "board": str(paper_board)}

        # Opsiyonel BingX VST Demo (Sandbox-Only) aynalama
        vst_snap: dict | None = None
        if vst_adapter is not None:
            try:
                vst_bal = vst_adapter.fetch_vst_balance()
                vst_open = vst_adapter.fetch_open_positions()
                print(f"[VST]    Demo Bakiye: {vst_bal:.2f} VST | Açık VST Pozisyon: {len(vst_open)}", flush=True)
                vst_cfg = ScannerConfig(
                    timeframe=cfg.timeframe,
                    don_len=cfg.don_len, atr_len=cfg.atr_len, vol_sma_len=cfg.vol_sma_len,
                    init_mult=cfg.init_mult, trail_mult=cfg.trail_mult,
                    regime_mode=cfg.regime_mode, regime_len=cfg.regime_len,
                    equity=vst_bal if vst_bal > 0 else cfg.equity,
                    risk_pct=cfg.risk_pct, max_lev=cfg.max_lev, near_pct=cfg.near_pct,
                    min_vol_ratio=cfg.min_vol_ratio, enable_s3=cfg.enable_s3,
                    time_stop_bars=cfg.time_stop_bars, enable_momentum=cfg.enable_momentum,
                    min_own_adx4=cfg.min_own_adx4, max_ext_atr=cfg.max_ext_atr, min_stop_pct=cfg.min_stop_pct,
                    engine_mode=cfg.engine_mode, max_floor_risk_pct=cfg.max_floor_risk_pct,
                )
                for p in rep.opened:
                    if p.symbol in vst_open:
                        continue
                    card = sig_by_sym.get(p.symbol)
                    meta = metas.get(p.symbol)
                    if card and meta:
                        res_vst = vst_adapter.open_position_with_sl(
                            card, meta, vst_cfg, leverage=int(cfg.max_lev), full_leverage=full_lev,
                        )
                        if res_vst:
                            tp_txt = f" | TP={res_vst.tp_price}" if res_vst.tp_price else ""
                            print(
                                f"  [VST+] DEMO EMİR AÇILDI ({res_vst.leverage_used}× Cross): {res_vst.symbol} {res_vst.side} "
                                f"Qty={res_vst.qty} @ {res_vst.entry_price} | SL={res_vst.sl_price}{tp_txt}",
                                flush=True,
                            )
                        else:
                            print(f"  [VST!] {p.symbol} min emir/bakiye sınırı nedeniyle VST'de atlandı", flush=True)
                # Paper'da kapanan (TIME_STOP veya Last-Price vs Mark-Price farkıyla VST'de açık kalan) pozisyonları kapat
                for ct in rep.closed:
                    if ct.symbol in vst_open:
                        vpos = vst_open[ct.symbol]
                        vqty = float(vpos.get("contracts") or 0.0)
                        if vqty > 0:
                            vst_adapter.close_position_market(ct.symbol, ct.side, vqty)
                            print(f"  [VST×] DEMO SENKRON KAPATILDI ({ct.reason}): {ct.symbol} {ct.side} Qty={vqty}", flush=True)
                # Her açık VST pozisyonunun borsadaki SL (+ sabit hedefliyse TP) emrini doğrula / tekilleştir
                vst_open_after = vst_adapter.fetch_open_positions()
                for p in rep.open_positions:
                    if p.symbol in vst_open_after and p.symbol in metas:
                        vpos = vst_open_after[p.symbol]
                        vqty = float(vpos.get("contracts") or 0.0)
                        if vqty > 0:
                            changed, sl_px = vst_adapter.sync_stop_loss(
                                p.symbol, p.side, vqty, p.current_sl, metas[p.symbol].tick,
                            )
                            if changed:
                                print(f"  [VST~] DEMO SL SENKRONİZE EDİLDİ: {p.symbol} {p.side} -> {sl_px}", flush=True)
                            if p.take_profit is not None and p.take_profit > 0:
                                if getattr(p, "exit_mode", "") == "LADDER_3TP":
                                    fb_mid = (
                                        (p.take_profit + p.tp2) / 2.0
                                        if (p.tp2 is not None and p.tp2 > 0 and p.notional < 4.0)
                                        else p.take_profit
                                    )
                                    next_tp = (
                                        (p.tp3 or p.take_profit)
                                        if getattr(p, "tp2_hit", 0)
                                        else ((p.tp2 or p.take_profit) if getattr(p, "tp1_hit", 0) else fb_mid)
                                    )
                                    tp_chg, tp_px = vst_adapter.ensure_ladder_tp_present(
                                        p.symbol, p.side, vqty, next_tp, metas[p.symbol].tick,
                                    )
                                else:
                                    tp_chg, tp_px = vst_adapter.sync_take_profit(
                                        p.symbol, p.side, vqty, p.take_profit, metas[p.symbol].tick,
                                    )
                                if tp_chg:
                                    print(f"  [VST~] DEMO TP SENKRONİZE EDİLDİ: {p.symbol} {p.side} -> {tp_px}", flush=True)
                snap = vst_adapter.fetch_live_snapshot()
                snap["ts"] = datetime.now(timezone.utc).isoformat()
                vst_snap = snap
                SCANNER_DIR.mkdir(parents=True, exist_ok=True)
                VST_STATUS_FILE.write_text(json.dumps(snap, indent=2, ensure_ascii=False), encoding="utf-8")

                # Salt-Okuma Manuel Pozisyon Danışmanı (Copilot): Bot dışında açılmış VST işlemlerini analiz et
                bot_syms = {p.symbol for p in rep.open_positions}
                cop_state = load_copilot_state(COPILOT_STATE_FILE)
                active_manual_syms: set[str] = set()
                for vp in snap.get("positions") or []:
                    msym = vp.get("symbol") or ""
                    if not msym or msym in bot_syms:
                        continue
                    active_manual_syms.add(msym)
                    mdf = frames.get(msym) if cfg.timeframe == "1h" else None
                    if mdf is None or mdf.empty:
                        try:
                            mdf = fetch_closed_ohlcv(ex, msym, timeframe="1h", limit=OHLCV_LIMIT)
                        except ccxt.BaseError:
                            continue
                    mtick = metas[msym].tick if msym in metas else (
                        extract_meta(ex.markets[msym]).tick if msym in ex.markets else Decimal("0")
                    )
                    sl_list = vp.get("sl_orders") or []
                    ex_sl = float(sl_list[0]) if sl_list else None
                    adv = evaluate_manual_position(
                        symbol=msym,
                        side=str(vp.get("side") or "LONG"),
                        entry_price=float(vp.get("entry_price") or 0.0),
                        notional=float(vp.get("notional") or 0.0),
                        unrealized_pnl=float(vp.get("unrealized_pnl") or 0.0),
                        exchange_sl=ex_sl,
                        df_1h=mdf,
                        btc_4h=btc_4h,
                        tick=mtick,
                        regime_len=cfg.regime_len,
                        atr_len=cfg.atr_len,
                    )
                    if adv is None:
                        continue
                    print(
                        f"  [DANIŞMAN] Manuel {adv.symbol} {adv.side} -> {adv.verdict} | "
                        f"SL öneri={adv.suggested_sl} TP1={adv.tp1_ref} TP2={adv.tp2_ref}",
                        flush=True,
                    )
                    if notify_tg and should_notify_manual(adv, cop_state):
                        ok, info = send_telegram(format_manual_advice_card(adv))
                        print(f"  [BİLDİR] Danışman ({adv.symbol}): {info}", flush=True)
                        if ok:
                            cop_state[msym] = {"side": adv.side, "verdict": adv.verdict, "suggested_sl": adv.suggested_sl}
                # Kapanan manuel işlemleri durum dosyasından temizle
                cop_state = {k: v for k, v in cop_state.items() if k in active_manual_syms}
                save_copilot_state(COPILOT_STATE_FILE, cop_state)
            except Exception as exc:
                print(f"[VST-HATA] Demo senkronizasyon hatası (Paper devam eder): {exc}", flush=True)

        if notify_tg:
            for p in rep.opened:
                ok, info = send_telegram(format_paper_entry_card(p, sig_by_sym.get(p.symbol), btc_regime, timeframe=cfg.timeframe))
                print(f"[BİLDİR] Paper Giriş ({p.symbol}): {info}", flush=True)
            for ct in rep.closed:
                ok, info = send_telegram(format_paper_exit_card(ct, score, timeframe=cfg.timeframe, vst_snapshot=vst_snap))
                print(f"[BİLDİR] Paper Çıkış ({ct.symbol}): {info}", flush=True)
            # 00:00 UTC döngüsünde günlük karne gönder
            if datetime.now(timezone.utc).hour == 0:
                ok, info = send_telegram(format_daily_scorecard(score, btc_regime, btc_close, rep.open_positions, vst_snapshot=vst_snap))
                print(f"[BİLDİR] Günlük Karne: {info}", flush=True)

    summary = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "scanned": len(symbols),
        "btc_regime": btc_regime,
        "btc_close": btc_close,
        "signals": [s.to_dict() for s in signals],
        "watchlist": [w.to_dict() for w in watchlist],
        "trail_updates": [asdict(u) for u in trail_updates],
        "paper": paper_summary,
        "errors_count": len(errors),
        "board": str(board),
    }
    SCANNER_DIR.mkdir(parents=True, exist_ok=True)
    LAST_SCAN_FILE.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n[PANO]   Canlı grafik panosu yazıldı: {board.resolve()}", flush=True)

    # 6) Opsiyonel Telegram bildirimi (yalnızca --paper kapalıyken özet tarama mesajı)
    if notify_tg and paper_ledger is None:
        msg = format_telegram_message(btc_regime, btc_close, signals, watchlist, trail_updates)
        ok, info = send_telegram(msg)
        print(f"[BİLDİR] {info}", flush=True)

    summary["frames"] = frames
    return summary


def seconds_until_next_close(timeframe: str = "4h", buffer_sec: int = 15) -> float:
    """Sonraki `30m`, `1h` veya `4h` UTC mum kapanışına + `buffer_sec` saniye kalana kadar bekleme süresi."""
    now = datetime.now(timezone.utc)
    if timeframe in ("30m", "30min"):
        nxt_min = ((now.minute // 30) + 1) * 30
        if nxt_min >= 60:
            nxt = (now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1))
        else:
            nxt = now.replace(minute=nxt_min, second=0, microsecond=0)
        return max((nxt - now).total_seconds() + buffer_sec, 5.0)
    step_h = 1 if timeframe == "1h" else 4
    next_hour = ((now.hour // step_h) + 1) * step_h
    if next_hour >= 24:
        nxt = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        nxt = now.replace(hour=next_hour, minute=0, second=0, microsecond=0)
    return max((nxt - now).total_seconds() + buffer_sec, 5.0)


def seconds_until_next_4h_close(buffer_sec: int = 15) -> float:
    return seconds_until_next_close("4h", buffer_sec=buffer_sec)


def main() -> int:
    ap = argparse.ArgumentParser(description="Janitor Canlı BingX 4H Sniper Tarayıcı")
    ap.add_argument("--once", action="store_true", help="Tek seferlik tarama yap ve çık")
    ap.add_argument("--watch", action="store_true", help="Her 4H UTC kapanışında sürekli tara")
    ap.add_argument("--tf", choices=("30m", "1h", "4h"), default="30m", help="Tarama mum dilimi: 30m, 1h veya 4h (varsayılan: 30m)")
    ap.add_argument("--engine", choices=("v5_hybrid", "v4_asym", "v3_donchian"), default="v5_hybrid", help="Strateji motoru (varsayılan: v5_hybrid)")
    ap.add_argument("--max-floor-risk", type=Decimal, default=Decimal("1.35"), help="Küçük kasa ($10) min_cost tamamlama üst risk % (0=kapalı, varsayılan: 1.35)")
    ap.add_argument("--daily-loss-cap", type=float, default=10.0, help="Günlük zarar kilidi % (0=kapalı, varsayılan: 10.0)")
    ap.add_argument("--one-per-coin-day", action="store_true", help="Coin başına günde maks 1 işlem kısıtını aç (varsayılan: kapalı, kapanınca yeniden girer)")
    ap.add_argument("--don-len", type=int, default=None, help="Donchian periyodu (varsayılan: 1h için 60, 4h için 40)")
    ap.add_argument("--trail-mult", type=float, default=None, help="Chandelier Trail ATR çarpanı (varsayılan: 1h için 3.5, 4h için 3.0)")
    ap.add_argument("--top", type=int, default=80, help="24s hacme göre en likit N sembol (varsayılan: 80)")
    ap.add_argument("--all", action="store_true", help="Tüm aktif BingX USDT vadeli coinlerini tara")
    ap.add_argument("--min-vol", type=float, default=2_000_000.0, help="Minimum 24s USDT hacmi (varsayılan: 2M)")
    ap.add_argument("--equity", type=Decimal, default=Decimal("100"), help="Kasa büyüklüğü (USDT)")
    ap.add_argument("--risk", type=Decimal, default=Decimal("1.5"), help="İşlem başına risk yüzdesi (varsayılan: 1.5)")
    ap.add_argument("--max-lev", type=Decimal, default=Decimal("3"), help="Pozisyon başına maks kaldıraç (varsayılan: 3)")
    ap.add_argument("--regime", choices=REGIME_MODES, default=None, help="Rejim filtresi modu (varsayılan: 1h için DUAL_4H, 4h için BTC_4H)")
    ap.add_argument("--min-vol-ratio", type=float, default=None, help="S1 kırılım minimum hacim/SMA20 oranı (varsayılan: 1h için 1.2, 4h için 0.0)")
    ap.add_argument("--time-stop", type=int, default=None, help="Ölü işlem kesici bar sayısı (varsayılan: 1h için 24, 4h için 0)")
    ap.add_argument("--min-adx4", type=float, default=None, help="v3.0 Coin 4H ADX(14) alt eşiği (varsayılan: 1h için 24.0, 4h için 0.0)")
    ap.add_argument("--max-ext-atr", type=float, default=None, help="v3.0 Kırılım kovalama üst sınırı ATR (varsayılan: 1h için 1.25, 4h için 0.0)")
    ap.add_argument("--min-stop-pct", type=float, default=None, help="v3.0 Dar-stop komisyon kalkanı % (varsayılan: 1h için 1.0, 4h için 0.0)")
    ap.add_argument("--enable-s3", action="store_true", help="1H modunda S3 Funding Squeeze'i zorla aç (varsayılan: 1H'de kapalı, 4H'de açık)")
    ap.add_argument("--near-pct", type=float, default=1.5, help="İzleme listesi yakınlık eşiği (%)")
    ap.add_argument("--include-tradfi", action="store_true", help="BingX sentetik hisse/emtia (NC*2USD) kontratlarını da dahil et")
    ap.add_argument("--no-telegram", action="store_true", help="Telegram bildirimini devre dışı bırak")

    # Otomatik Paper Bot komutları
    ap.add_argument("--paper", action="store_true", help="Otomatik sanal kasa (Paper Bot) modunu etkinleştir")
    ap.add_argument("--vst-demo", action="store_true", help="Paper işlemlerini BingX VST Sandbox Demo hesabına aynala (gerçek para yok)")
    ap.add_argument("--full-lev", action="store_true", help="VST Demo'da Çapraz (CROSS) + coinin BingX maks kaldıracını (FullX) kullan (risk $ sabit kalır)")
    ap.add_argument("--max-pos", type=int, default=12, help="Paper modunda güvenlik amaçlı üst pozisyon tavanı (varsayılan: 12)")
    ap.add_argument("--max-same-dir", type=int, default=3, help="Aynı yönde eşzamanlı maks riskli (BE altı) pozisyon (varsayılan: 3; 0=sınırsız)")
    ap.add_argument("--max-total-risk", type=float, default=8.0, help="Tüm açık işlemlerin toplam kalan SL risk tavanı (% kasa, varsayılan: 8; 0=sınırsız)")
    ap.add_argument("--max-total-lev", type=float, default=12.0, help="Tüm açık işlemlerin toplam kontrat/kasa oran tavanı (×, varsayılan: 12; 0=sınırsız)")
    ap.add_argument("--paper-status", action="store_true", help="Otomatik Paper Bot güncel karnesini yazdır (ağa çıkmaz)")
    ap.add_argument("--paper-reset", action="store_true", help="Paper Bot veritabanını sıfırla (yeni kasa ile başla)")
    ap.add_argument("--tg-setup", metavar="BOT_TOKEN", help="Gerçek @BotFather tokeni ile Chat ID bulup .env dosyasına kaydet")

    # Pozisyon takip komutları
    ap.add_argument("--add-pos", nargs=4, metavar=("SYMBOL", "SIDE", "ENTRY", "INIT_SL"),
                    help="Açık pozisyon kaydet (ör: --add-pos SOL LONG 145.2 138.1)")
    ap.add_argument("--close-pos", metavar="SYMBOL", help="Kapanan pozisyonu takipten çıkar")
    ap.add_argument("--list-pos", action="store_true", help="Takipteki açık pozisyonları listele")

    args = ap.parse_args()

    if args.add_pos:
        sym_raw, side_raw, ent_s, sl_s = args.add_pos
        sym = normalize_symbol(sym_raw)
        side = side_raw.upper()
        if side not in ("LONG", "SHORT"):
            raise SystemExit("SIDE yalnızca LONG veya SHORT olabilir.")
        ent, sl = float(ent_s), float(sl_s)
        pos_list = [p for p in load_positions() if p.symbol != sym]
        pos_list.append(OpenPosition(
            symbol=sym, side=side, entry=ent, initial_sl=sl, current_sl=sl,
            peak=ent, opened_ts=datetime.now(timezone.utc).isoformat(),
        ))
        save_positions(pos_list)
        print(f"Pozisyon kaydedildi: {sym} {side} Giriş={ent} İlkSL={sl}")
        return 0

    if args.close_pos:
        sym = normalize_symbol(args.close_pos)
        before = load_positions()
        after = [p for p in before if p.symbol != sym]
        save_positions(after)
        print(f"Takipten çıkarıldı: {sym} (kalan: {len(after)})")
        return 0

    if args.list_pos:
        pos_list = load_positions()
        if not pos_list:
            print("Takipte açık pozisyon yok.")
        for p in pos_list:
            print(f"{p.symbol:18s} {p.side:5s} | Giriş={p.entry} | İlkSL={p.initial_sl} | GüncelSL={p.current_sl} | Açılış={p.opened_ts[:16]}")
        return 0

    if args.tg_setup:
        import urllib.request
        tok = args.tg_setup.strip()
        url = f"https://api.telegram.org/bot{tok}/getUpdates"
        with urllib.request.urlopen(url, timeout=10) as r:
            data = json.loads(r.read().decode("utf-8"))
        chat_id = None
        for upd in reversed(data.get("result") or []):
            msg_obj = upd.get("message") or upd.get("channel_post") or {}
            chat = msg_obj.get("chat") or {}
            if chat.get("id") is not None:
                chat_id = str(chat["id"])
                break
        if not chat_id:
            print("Chat ID bulunamadı! Önce Telegram'da kendi botunu açıp '/start' yaz, sonra bu komutu tekrar çalıştır.")
            return 1
        env_path = Path(".env")
        lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
        out_lines, has_tok, has_cid = [], False, False
        for ln in lines:
            if ln.startswith("TELEGRAM_BOT_TOKEN="):
                out_lines.append(f"TELEGRAM_BOT_TOKEN={tok}")
                has_tok = True
            elif ln.startswith("TELEGRAM_CHAT_ID="):
                out_lines.append(f"TELEGRAM_CHAT_ID={chat_id}")
                has_cid = True
            else:
                out_lines.append(ln)
        if not has_tok:
            out_lines.append(f"TELEGRAM_BOT_TOKEN={tok}")
        if not has_cid:
            out_lines.append(f"TELEGRAM_CHAT_ID={chat_id}")
        env_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
        import os
        os.environ["TELEGRAM_BOT_TOKEN"] = tok
        os.environ["TELEGRAM_CHAT_ID"] = chat_id
        ok, info = send_telegram("✅ *Janitor Telegram bağlantısı hazır!* Yeni sinyaller ve günlük karneler buraya düşecek.")
        print(f"Telegram kurulumu tamamlandı (Chat ID={chat_id}): {info}")
        return 0 if ok else 1

    if args.paper_reset:
        for p in (PAPER_DB_FILE, PAPER_JSONL_FILE):
            if p.exists():
                p.unlink()
        PaperLedger(PAPER_DB_FILE, PAPER_JSONL_FILE, start_equity=float(args.equity), max_concurrent=args.max_pos)
        print(f"Paper Bot sıfırlandı — yeni başlangıç kasası: ${args.equity}")
        return 0

    if args.paper_status:
        if not PAPER_DB_FILE.exists():
            print("Henüz başlatılmış Paper Bot yok. Örnek: python -m scripts.scanner --once --paper --equity 100")
            return 0
        led = PaperLedger(PAPER_DB_FILE, PAPER_JSONL_FILE)
        sc = led.scorecard()
        opens = led.get_open_positions()
        closed = led.get_closed_trades(limit=10)
        print(f"=== JANITOR PAPER BOT KARNE ===")
        print(f"Kasa: ${sc['start_equity']} -> Nakit ${sc['cash_equity']:.2f} | Maks DD: %{sc['max_dd_pct']} | Net R: {sc['total_net_r']:+.2f}R")
        print(f"Açık Portföy Yükü: Risk ${sc['open_risk_usd']:.2f} (%{sc['open_risk_pct']}) | Kontrat ${sc['open_notional_usd']:.2f} ({sc['open_notional_lev']:.2f}× kasa)")
        print(f"Kapalı: {sc['closed_count']} ({sc['win_count']}W/{sc['loss_count']}L · WR %{sc['win_rate_pct']} · PF {sc['profit_factor']}) | Ücret+Fund: -${sc['total_fees']+sc['total_funding']:.2f}")
        print(f"Açık Pozisyonlar ({len(opens)}):")
        for p in opens:
            print(f"  {p.symbol:18s} {p.side:5s} | Giriş={p.entry_price} | İlkSL={p.initial_sl} | TrailSL={p.current_sl} | Lot={p.qty}")
        if closed:
            print("Son Kapananlar:")
            for t in closed[:5]:
                print(f"  {t.symbol:18s} {t.side:5s} | {t.net_r:+.2f}R ({t.net_pnl:+.2f}$) | {t.reason}")
        return 0

    if not args.once and not args.watch:
        ap.print_help()
        return 0

    don_len = args.don_len if args.don_len is not None else (60 if args.tf == "1h" else 40)
    trail_mult = args.trail_mult if args.trail_mult is not None else (3.5 if args.tf == "1h" else 3.0)
    regime_mode = args.regime if args.regime is not None else ("DUAL_4H" if args.tf == "1h" else "BTC_4H")
    min_vol_ratio = args.min_vol_ratio if args.min_vol_ratio is not None else (1.2 if args.tf == "1h" else 0.0)
    time_stop_bars = args.time_stop if args.time_stop is not None else (24 if args.tf == "1h" else 0)
    min_own_adx4 = args.min_adx4 if args.min_adx4 is not None else (24.0 if args.tf == "1h" else 0.0)
    max_ext_atr = args.max_ext_atr if args.max_ext_atr is not None else (1.25 if args.tf == "1h" else 0.0)
    min_stop_pct = args.min_stop_pct if args.min_stop_pct is not None else (1.0 if args.tf == "1h" else 0.0)
    enable_s3 = True if (args.tf == "4h" or args.enable_s3) else False
    enable_momentum = True if args.tf == "1h" else False
    cfg = ScannerConfig(
        timeframe=args.tf,
        don_len=don_len,
        trail_mult=trail_mult,
        regime_mode=regime_mode,
        equity=args.equity,
        risk_pct=args.risk,
        max_lev=args.max_lev,
        near_pct=args.near_pct,
        min_vol_ratio=min_vol_ratio,
        enable_s3=enable_s3,
        time_stop_bars=time_stop_bars,
        enable_momentum=enable_momentum,
        min_own_adx4=min_own_adx4,
        max_ext_atr=max_ext_atr,
        min_stop_pct=min_stop_pct,
        engine_mode=args.engine,
        max_floor_risk_pct=args.max_floor_risk,
    )
    top_n = None if args.all else args.top
    paper_ledger = (
        PaperLedger(
            PAPER_DB_FILE, PAPER_JSONL_FILE,
            start_equity=float(args.equity), max_concurrent=args.max_pos,
            max_total_risk_pct=args.max_total_risk, max_total_notional_lev=args.max_total_lev,
            max_same_dir=args.max_same_dir,
            daily_loss_cap_pct=args.daily_loss_cap,
            one_per_coin_day=args.one_per_coin_day,
        )
        if args.paper else None
    )
    vst_adapter = BingxVstDemoAdapter() if args.vst_demo else None
    if args.vst_demo and paper_ledger is None:
        paper_ledger = PaperLedger(
            PAPER_DB_FILE, PAPER_JSONL_FILE,
            start_equity=float(args.equity), max_concurrent=args.max_pos,
            max_total_risk_pct=args.max_total_risk, max_total_notional_lev=args.max_total_lev,
            max_same_dir=args.max_same_dir,
            daily_loss_cap_pct=args.daily_loss_cap,
            one_per_coin_day=args.one_per_coin_day,
        )
    ex = build_exchange()

    if args.once:
        run_scan(
            ex, cfg, top_n=top_n, min_quote_vol=args.min_vol,
            notify_tg=not args.no_telegram, include_tradfi=args.include_tradfi,
            paper_ledger=paper_ledger, vst_adapter=vst_adapter, full_lev=args.full_lev,
        )
        return 0

    while True:
        run_scan(
            ex, cfg, top_n=top_n, min_quote_vol=args.min_vol,
            notify_tg=not args.no_telegram, include_tradfi=args.include_tradfi,
            paper_ledger=paper_ledger, vst_adapter=vst_adapter, full_lev=args.full_lev,
        )
        wait_s = seconds_until_next_close(args.tf, buffer_sec=15)
        nxt_ts = (datetime.now(timezone.utc) + timedelta(seconds=wait_s)).strftime("%Y-%m-%d %H:%M:%S UTC")
        print(f"\n[BEKLE]  Sonraki {args.tf.upper()} kapanış taraması: {nxt_ts} ({wait_s/60:.1f} dk sonra)...", flush=True)
        time.sleep(wait_s)


if __name__ == "__main__":
    sys.exit(main())
