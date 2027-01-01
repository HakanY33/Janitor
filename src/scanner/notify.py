"""Opsiyonel Telegram bildirim modülü (yalnızca ortam değişkeni / .env üzerinden, sır yok — CLAUDE.md #10)."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from src.scanner.s1_donchian import SignalCard, TrailUpdate


def load_dotenv(path: Path = Path(".env")) -> None:
    """Basit, bağımlılıksız `.env` yükleyici (zaten tanımlı ortam değişkenlerini ezmez)."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def tradingview_url(symbol: str, interval: str = "240") -> str:
    """BingX USDT perpetual için doğrudan TradingView 4H grafik linki üretir."""
    base = symbol.split("/", 1)[0].upper()
    tv_sym = urllib.parse.quote(f"BINGX:{base}USDT.P", safe="")
    return f"https://www.tradingview.com/chart/?symbol={tv_sym}&interval={interval}"


def format_paper_entry_card(pos, card: SignalCard | None, btc_regime: str, timeframe: str = "4h") -> str:
    """RC Hawk tarzı temiz, madde madde okunabilir Paper Giriş kartı."""
    icon = "🟢" if pos.side == "LONG" else "🔴"
    base = pos.symbol.split("/", 1)[0].upper()
    tf_lbl = timeframe.upper()
    tv_int = "30" if timeframe in ("30m", "30min") else ("60" if timeframe == "1h" else "240")
    setup_map = {
        "S1_BREAKOUT": "Donchian60 Kırılım + Dual 4H + Hacim≥1.2×",
        "S2_MOMENTUM": "Momentum V-Dönüş (3.5× Hacim Patlaması)",
        "S3_FUNDING_SQUEEZE": "Funding Squeeze + Momentum",
        "V4_SWP_1H_SHORT": "v4.0 1H Üst Likidite Süpürme Reddi (Sabit 2R TP)",
        "V4_DON20_4H_LONG": "v4.0 4H Donchian20 Momentum LONG (4H Trail)",
        "V4_PB_4H_SHORT": "v4.0 4H EMA20 Ayı Pullback Reddi (4H Trail)",
        "V4_S4_FLUSH_4H_LONG": "v4.0 S4 Sistemik Panik Çöküşü LONG (Sabit 2R TP)",
        "V5_SWP_30M_SHORT": "v5.1 30M Üst Likidite Süpürme Reddi + 24s Kalkan (Kademeli/2.25R TP)",
        "V5_DON40_30M_LONG": "v5.1 30M Donchian40 Momentum LONG (Temiz SL + Kademeli/2.25R TP)",
        "V5_TEPKI_30M_LONG": "v5.1 30M Sistemik Tepki LONG (-%15 + Dip Sweep Yeşil Dönüş)",
        "V5_PB_4H_SHORT": "v5.1 4H EMA20 Ayı Pullback Reddi (Kademeli/2.25R TP)",
        "V5_S4_FLUSH_4H_LONG": "v5.1 S4 Sistemik Panik Çöküşü LONG (Kademeli TP)",
    }
    setup_lbl = setup_map.get(pos.kind, pos.kind.replace("_", " "))
    stop_pct = abs(pos.entry_price - pos.initial_sl) / pos.entry_price * 100.0 if pos.entry_price > 0 else 0.0
    tp_val = getattr(pos, "take_profit", None)
    tp2_val = getattr(pos, "tp2", None)
    tp3_val = getattr(pos, "tp3", None)
    if getattr(pos, "exit_mode", "") == "LADDER_3TP" and tp_val and tp2_val and tp3_val:
        exit_line = (
            f"🎯 TP1 (1.5R %50+BE): `{tp_val}`\n"
            f"🎯 TP2 (3.0R %25): `{tp2_val}` · TP3 (4.5R %25): `{tp3_val}`"
        )
    elif tp_val is not None and tp_val > 0:
        exit_line = f"🎯 Hedef (TP): `{tp_val}` (`+2.0R` doğrudan borsa emri · 48s sınır)"
    else:
        exit_line = "🛡️ Çıkış: Chandelier Trail"
    fund_line = f"\n• Funding: `{card.funding_rate:+.4f}%`" if (card and card.funding_rate is not None) else ""
    reg_line = card.regime_label if card else f"BTC 4H EMA50: {btc_regime}"
    tv = tradingview_url(pos.symbol, interval=tv_int)

    return (
        f"{icon} *JANITOR v5.0 PAPER | {pos.side}*\n"
        f"*{base}USDT* · BingX Futures · {tf_lbl}\n"
        f"Setup: *{setup_lbl}*\n\n"
        f"📍 Entry: `{pos.entry_price}`\n"
        f"🛑 İlk Stop: `{pos.initial_sl}` (`-%{stop_pct:.2f}`)\n"
        f"{exit_line}\n"
        f"💼 Sanal Poz: `{pos.qty}` (~`${pos.notional:.1f}` | Risk `${pos.risk_usd:.2f}`)\n\n"
        f"*Neye göre?*\n"
        f"• Referans seviye: `{pos.breakout_level}`\n"
        f"• Rejim: {reg_line}\n"
        f"• Hacim gücü (RankVOL): `{pos.vol_ratio:.2f}×` (20-bar ort.){fund_line}\n"
        f"• Detay: {pos.why_tr}\n\n"
        f"Mum kapanışı: `{pos.entry_ts[:16].replace('T', ' ')} UTC`\n"
        f"[TradingView Grafiği]({tv})\n"
        f"_Paper simülasyon · gerçek para değil._"
    )


def format_paper_exit_card(
    trade,
    score: dict,
    timeframe: str = "4h",
    vst_snapshot: dict | None = None,
) -> str:
    """Kapanan sanal işlem için anlık karne bildirimi (+ canlı BingX VST bakiyesi)."""
    icon = "✅" if trade.net_pnl > 0 else "🛑"
    base = trade.symbol.split("/", 1)[0].upper()
    tv_int = "60" if timeframe == "1h" else "240"
    tv = tradingview_url(trade.symbol, interval=tv_int)
    reason_lbl = str(trade.reason).replace("_", " ")
    vst_line = (
        f"\n🛡️ BingX VST Canlı: *{vst_snapshot['balance_vst']:.2f} VST* "
        f"(MTM `{vst_snapshot['equity_vst']:.2f} VST` | Açık: `{vst_snapshot['open_count']}`)"
        if vst_snapshot else ""
    )
    return (
        f"{icon} *JANITOR PAPER KAPANDI | {base}USDT {trade.side}*\n"
        f"Sonuç: *{reason_lbl}* · `{trade.net_r:+.2f} R` (`{trade.net_pnl:+.2f}$`)\n"
        f"Giriş `{trade.entry_price}` → Çıkış `{trade.exit_price}`\n"
        f"Maliyet: Komisyon `-${trade.fees:.2f}` | Funding `{-trade.funding:+.2f}$`\n\n"
        f"💰 Paper Kasa: *${score['cash_equity']:.2f}* (MTM `${score['mtm_equity']:.2f}` | `{score['return_pct']:+.1f}%`)"
        f"{vst_line}\n"
        f"📈 Karne: `{score['closed_count']}` işlem | WR `%{score['win_rate_pct']}` | PF `{score['profit_factor']}`\n"
        f"[TradingView Grafiği]({tv})"
    )


def format_daily_scorecard(
    score: dict,
    btc_regime: str,
    btc_close: float,
    open_positions: list,
    vst_snapshot: dict | None = None,
) -> str:
    """Günlük tek bakışta kontrol özeti (+ canlı BingX VST bakiyesi)."""
    lines = [
        "📊 *JANITOR PAPER — GÜNLÜK KARNE*",
        f"BTC Rejim: `{btc_regime}` (`${btc_close:,.1f}`)",
        "",
        f"💰 Paper Kasa: `${score['start_equity']:.0f}` → *${score['mtm_equity']:.2f}* (`{score['return_pct']:+.2f}%`)",
        f"• Nakit: `${score['cash_equity']:.2f}` | Açık MTM: `{score['unrealized_pnl']:+.2f}$`",
    ]
    if vst_snapshot:
        lines.append(
            f"🛡️ BingX VST Canlı: *{vst_snapshot['balance_vst']:.2f} VST* "
            f"(MTM `{vst_snapshot['equity_vst']:.2f} VST` | Açık: `{vst_snapshot['open_count']}`)"
        )
    lines.extend([
        f"• Maks DD: `%{score['max_dd_pct']}` | Toplam Net R: `{score['total_net_r']:+.2f} R`",
        f"• Kapalı İşlem: `{score['closed_count']}` ({score['win_count']}W / {score['loss_count']}L · WR `%{score['win_rate_pct']}` · PF `{score['profit_factor']}`)",
        f"• Komisyon+Funding: `-${score['total_fees'] + score['total_funding']:.2f}`",
        "",
        f"📂 *Açık Pozisyonlar ({len(open_positions)}):*",
    ])
    if not open_positions:
        lines.append("• Şu an açık pozisyon yok.")
    for p in open_positions[:8]:
        base = p.symbol.split("/", 1)[0].upper()
        lines.append(f"• `{base}` {p.side} | Giriş `{p.entry_price}` | Aktif SL `{p.current_sl}`")
    return "\n".join(lines)


def format_telegram_message(
    btc_regime: str,
    btc_close: float,
    signals: list[SignalCard],
    watchlist: list[SignalCard],
    trail_updates: list[TrailUpdate],
    timeframe: str = "4h",
) -> str:
    tf_lbl = timeframe.upper()
    tv_int = "60" if timeframe == "1h" else "240"
    lines = [f"🎯 *JANITOR SNIPER {tf_lbl} TARAMA*", f"BTC Rejim: `{btc_regime}` ({btc_close:,.1f})", ""]

    if signals:
        lines.append(f"🔥 *AKTİF SİNYALLER ({len(signals)})* — Hacim Öncelikli (RankVOL):")
        for s in signals[:8]:
            icon = "🟢" if s.side == "LONG" else "🔴"
            tag = "S1 KIRILIM" if s.kind == "S1_BREAKOUT" else "S3 FUNDING"
            sym_short = s.symbol.replace("/USDT:USDT", "")
            fund_txt = f" | Fund: `{s.funding_rate:+.4f}%`" if s.funding_rate is not None else ""
            tv = tradingview_url(s.symbol, interval=tv_int)
            lines.append(
                f"{icon} *{sym_short} {s.side}* [{tag}]\n"
                f"  Giriş: `{s.entry}` | İlk SL: `{s.initial_sl}` (`-%{s.stop_pct}`)\n"
                f"  Lot: `{s.qty}` (~`${s.notional}`, Risk `${s.risk_usd}`) | Vol: `{s.vol_ratio}x`{fund_txt}\n"
                f"  [TradingView]({tv})"
            )
        lines.append("")
    else:
        lines.append("⏳ Bu 4H kapanışında yeni aktif kırılım yok.\n")

    moved_trails = [u for u in trail_updates if u.moved or u.stopped_out]
    if moved_trails:
        lines.append("🛡️ *AÇIK POZİSYON STOP GÜNCELLEMELERİ:*")
        for u in moved_trails:
            sym_short = u.symbol.replace("/USDT:USDT", "")
            lines.append(f"• *{sym_short} {u.side}* ({u.current_r:+.2f}R): {u.note_tr}")
        lines.append("")

    if watchlist:
        lines.append("👀 *PUSUDA BEKLENENLER (≤%1.5 uzaklık, ilk 5):*")
        for w in watchlist[:5]:
            sym_short = w.symbol.replace("/USDT:USDT", "")
            lines.append(
                f"• `{sym_short}` {w.side} → Seviye `{w.breakout_level}` (`%{w.dist_to_breakout_pct}` kaldı, Vol `{w.vol_ratio}x`)"
            )

    return "\n".join(lines).strip()


def send_telegram(text: str, timeout: int = 10) -> tuple[bool, str]:
    """`TELEGRAM_BOT_TOKEN` ve `TELEGRAM_CHAT_ID` varsa Telegram'a gönderir; yoksa sessizce atlar."""
    load_dotenv()
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False, "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID tanımlı değil (atlandı)"

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for parse_mode in ("Markdown", None):
        payload: dict = {
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": True,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status == 200:
                    suffix = "" if parse_mode else " (düz metin yedek)"
                    return True, f"Telegram bildirimi gönderildi{suffix}"
                return False, f"Telegram HTTP {resp.status}"
        except urllib.error.HTTPError as exc:
            if exc.code == 400 and parse_mode is not None:
                continue  # Markdown parse hatasında düz metinle yeniden dene (bildirim asla düşmesin)
            return False, f"Telegram hatası: HTTP {exc.code}"
        except urllib.error.URLError as exc:
            return False, f"Telegram hatası: {exc}"
    return False, "Telegram bildirimi gönderilemedi"
