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

from src.scanner.html_board import write_live_board
from src.scanner.notify import format_telegram_message, send_telegram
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

SCANNER_DIR = Path("logs/scanner")
POSITIONS_FILE = SCANNER_DIR / "positions.json"
BOARD_FILE = SCANNER_DIR / "live_board.html"
LAST_SCAN_FILE = SCANNER_DIR / "last_scan.json"
OHLCV_LIMIT = 180  # 4H x 180 = 30 gün (Donchian40 + ATR14 + SMA50 + EMA50 için fazlasıyla yeterli)


def build_exchange() -> ccxt.Exchange:
    ex = ccxt.bingx({
        "enableRateLimit": True,
        "rateLimit": 350,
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
    """BingX sentetik hisse/emtia/endeks kontratlarını (NCSK*, NCCO*, NCFX*, NCIN*) ayıklar."""
    base = symbol.split("/", 1)[0].upper()
    return base.startswith(("NCSK", "NCCO", "NCFX", "NCIN")) and base.endswith("2USD")


def _retry_api(fn, *args, retries: int = 3, **kwargs):
    """Geçici hız limiti (100410) veya ağ hatalarında üstel bekleme ile tekrar dener."""
    delay = 0.8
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


def fetch_closed_4h(ex: ccxt.Exchange, symbol: str, limit: int = OHLCV_LIMIT) -> pd.DataFrame:
    """Son kapanmış 4H mumlarını çeker; kapanmamış son mumu kesinlikle atar (CLAUDE.md #3)."""
    step_ms = 4 * 3600 * 1000
    now_ms = ex.milliseconds()
    closed_until = (now_ms // step_ms) * step_ms  # Oluşmakta olan mumun başlangıcı

    raw = _retry_api(ex.fetch_ohlcv, symbol, timeframe="4h", limit=limit)
    rows = [r for r in raw if r[0] < closed_until]
    if not rows:
        return pd.DataFrame(columns=["ts", "open", "high", "low", "close", "volume"])
    df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])
    df["ts"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    df = df.drop_duplicates(subset=["ts"]).sort_values("ts").reset_index(drop=True)
    return df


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
) -> dict:
    symbols = select_symbols(ex, top_n=top_n, min_quote_vol=min_quote_vol, include_tradfi=include_tradfi)
    positions = load_positions()
    pos_syms = {p.symbol for p in positions}
    all_needed = list(dict.fromkeys(["BTC/USDT:USDT", *pos_syms, *symbols]))

    print(f"[TARAMA] {len(symbols)} BingX USDT vadeli sembol taranıyor (rejim={cfg.regime_mode})...", flush=True)

    frames: dict[str, pd.DataFrame] = {}
    errors: list[str] = []

    # 1) Önce BTC 4H verisini ve toplu anlık funding oranlarını çek
    btc_4h = fetch_closed_4h(ex, "BTC/USDT:USDT")
    frames["BTC/USDT:USDT"] = btc_4h
    btc_regime, btc_close, btc_ema = compute_btc_regime(btc_4h, cfg.regime_len)
    batch_funding = fetch_batch_funding(ex)
    print(f"[REJİM]  BTC 4H EMA{cfg.regime_len}: {btc_regime} (Close={btc_close:,.2f} | EMA={btc_ema:,.2f})", flush=True)

    # 2) Sembolleri tara
    signals: list[SignalCard] = []
    watchlist: list[SignalCard] = []

    for idx, sym in enumerate(all_needed, 1):
        if sym not in ex.markets:
            continue
        try:
            df = frames[sym] if sym in frames else fetch_closed_4h(ex, sym)
            frames[sym] = df
            if sym not in symbols:
                continue
            meta = extract_meta(ex.markets[sym])
            fund = fetch_recent_funding(ex, sym, batch_rate=batch_funding.get(sym))
            sigs, near = evaluate_symbol(sym, df, btc_4h, meta, cfg, funding_rates=fund)
            signals.extend(sigs)
            if near is not None:
                watchlist.append(near)
        except ccxt.BaseError as exc:
            errors.append(f"{sym}: {exc}")
        if idx % 20 == 0:
            print(f"  ... {idx}/{len(all_needed)} tarandı ({len(signals)} sinyal, {len(watchlist)} pusuda)", flush=True)

    # RankVOL önceliği: en yüksek hacim sıçramalı kırılımlar en üste!
    signals.sort(key=lambda s: (0 if s.kind == "S1_BREAKOUT" else 1, -s.vol_ratio))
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
        print("  (Bu 4H kapanışında yeni aktif kırılım yok.)")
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

    # 5) Canlı HTML Pano & JSON kayıt
    board = write_live_board(
        BOARD_FILE, cfg, len(symbols), btc_regime, btc_close, btc_ema,
        signals, watchlist, trail_updates, frames,
    )
    summary = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "scanned": len(symbols),
        "btc_regime": btc_regime,
        "btc_close": btc_close,
        "signals": [s.to_dict() for s in signals],
        "watchlist": [w.to_dict() for w in watchlist],
        "trail_updates": [asdict(u) for u in trail_updates],
        "errors_count": len(errors),
        "board": str(board),
    }
    SCANNER_DIR.mkdir(parents=True, exist_ok=True)
    LAST_SCAN_FILE.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\n[PANO]   Canlı grafik panosu yazıldı: {board.resolve()}", flush=True)

    # 6) Opsiyonel Telegram bildirimi
    if notify_tg:
        msg = format_telegram_message(btc_regime, btc_close, signals, watchlist, trail_updates)
        ok, info = send_telegram(msg)
        print(f"[BİLDİR] {info}", flush=True)

    return summary


def seconds_until_next_4h_close(buffer_sec: int = 15) -> float:
    now = datetime.now(timezone.utc)
    next_hour = ((now.hour // 4) + 1) * 4
    if next_hour >= 24:
        nxt = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        nxt = now.replace(hour=next_hour, minute=0, second=0, microsecond=0)
    return max((nxt - now).total_seconds() + buffer_sec, 5.0)


def main() -> int:
    ap = argparse.ArgumentParser(description="Janitor Canlı BingX 4H Sniper Tarayıcı")
    ap.add_argument("--once", action="store_true", help="Tek seferlik tarama yap ve çık")
    ap.add_argument("--watch", action="store_true", help="Her 4H UTC kapanışında sürekli tara")
    ap.add_argument("--top", type=int, default=50, help="24s hacme göre en likit N sembol (varsayılan: 50)")
    ap.add_argument("--all", action="store_true", help="Tüm aktif BingX USDT vadeli coinlerini tara")
    ap.add_argument("--min-vol", type=float, default=2_000_000.0, help="Minimum 24s USDT hacmi (varsayılan: 2M)")
    ap.add_argument("--equity", type=Decimal, default=Decimal("100"), help="Kasa büyüklüğü (USDT)")
    ap.add_argument("--risk", type=Decimal, default=Decimal("1.5"), help="İşlem başına risk yüzdesi (varsayılan: 1.5)")
    ap.add_argument("--max-lev", type=Decimal, default=Decimal("3"), help="Pozisyon başına maks kaldıraç (varsayılan: 3)")
    ap.add_argument("--regime", choices=REGIME_MODES, default="BTC_4H", help="Rejim filtresi modu")
    ap.add_argument("--near-pct", type=float, default=1.5, help="İzleme listesi yakınlık eşiği (%)")
    ap.add_argument("--include-tradfi", action="store_true", help="BingX sentetik hisse/emtia (NC*2USD) kontratlarını da dahil et")
    ap.add_argument("--no-telegram", action="store_true", help="Telegram bildirimini devre dışı bırak")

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

    if not args.once and not args.watch:
        ap.print_help()
        return 0

    cfg = ScannerConfig(
        regime_mode=args.regime,
        equity=args.equity,
        risk_pct=args.risk,
        max_lev=args.max_lev,
        near_pct=args.near_pct,
    )
    top_n = None if args.all else args.top
    ex = build_exchange()

    if args.once:
        run_scan(ex, cfg, top_n=top_n, min_quote_vol=args.min_vol, notify_tg=not args.no_telegram, include_tradfi=args.include_tradfi)
        return 0

    while True:
        run_scan(ex, cfg, top_n=top_n, min_quote_vol=args.min_vol, notify_tg=not args.no_telegram, include_tradfi=args.include_tradfi)
        wait_s = seconds_until_next_4h_close(buffer_sec=15)
        nxt_ts = (datetime.now(timezone.utc) + timedelta(seconds=wait_s)).strftime("%Y-%m-%d %H:%M:%S UTC")
        print(f"\n[BEKLE]  Sonraki 4H kapanış taraması: {nxt_ts} ({wait_s/60:.1f} dk sonra)...", flush=True)
        time.sleep(wait_s)


if __name__ == "__main__":
    sys.exit(main())
