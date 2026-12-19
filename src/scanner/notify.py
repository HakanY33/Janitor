"""Opsiyonel Telegram bildirim modülü (yalnızca ortam değişkeni / .env üzerinden, sır yok — CLAUDE.md #10)."""
from __future__ import annotations

import json
import os
import urllib.error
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


def format_telegram_message(
    btc_regime: str,
    btc_close: float,
    signals: list[SignalCard],
    watchlist: list[SignalCard],
    trail_updates: list[TrailUpdate],
) -> str:
    lines = [f"🎯 *JANITOR SNIPER 4H TARAMA*", f"BTC Rejim: `{btc_regime}` ({btc_close:,.1f})", ""]

    if signals:
        lines.append(f"🔥 *AKTİF SİNYALLER ({len(signals)})* — Hacim Öncelikli (RankVOL):")
        for s in signals[:8]:
            icon = "🟢" if s.side == "LONG" else "🔴"
            tag = "S1 KIRILIM" if s.kind == "S1_BREAKOUT" else "S3 FUNDING"
            sym_short = s.symbol.replace("/USDT:USDT", "")
            fund_txt = f" | Fund: `{s.funding_rate:+.4f}%`" if s.funding_rate is not None else ""
            lines.append(
                f"{icon} *{sym_short} {s.side}* [{tag}]\n"
                f"  Giriş: `{s.entry}` | İlk SL: `{s.initial_sl}` (`-%{s.stop_pct}`)\n"
                f"  Lot: `{s.qty}` (~`${s.notional}`, Risk `${s.risk_usd}`) | Vol: `{s.vol_ratio}x`{fund_txt}"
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
        lines.append(f"👀 *PUSUDA BEKLENENLER (≤%1.5 uzaklık, ilk 5):*")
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
    body = json.dumps({"chat_id": chat_id, "text": text, "parse_mode": "Markdown"}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return True, "Telegram bildirimi gönderildi"
            return False, f"Telegram HTTP {resp.status}"
    except urllib.error.URLError as exc:
        return False, f"Telegram hatası: {exc}"
