"""Canlı Web Arena Panosu — Janitor (1H S1+S3 & BingX VST Demo) vs RC Hawk V4.0 (15m).

TradingView Lightweight Charts v5 ile tek sayfada çift kasa eğrisi, canlı BingX VST Demo
pozisyon + SL doğrulama rozetleri, açık/kapalı işlem tabloları ve tek tıkla JSONL veri indirme
linkleri üretir. Hem lokalde hem Google Cloud canlı web sunucusunda sorunsuz çalışır.
"""
from __future__ import annotations

import html
import json
from datetime import datetime, timezone
from pathlib import Path


def _dedupe_line_points(history: list[dict]) -> list[dict]:
    by_ts: dict[int, float] = {}
    for row in history:
        try:
            dt = datetime.fromisoformat(str(row["ts"]).replace("Z", "+00:00"))
            t = int(dt.timestamp())
            by_ts[t] = round(float(row["mtm_equity"]), 4)
        except Exception:
            continue
    return [{"time": t, "value": v} for t, v in sorted(by_ts.items())]


def write_arena_dashboard(
    out_path: Path,
    jan_score: dict,
    jan_hist: list[dict],
    jan_open: list,
    jan_closed: list,
    hawk_score: dict,
    hawk_hist: list[dict],
    hawk_open: list,
    hawk_closed: list,
    vst_snapshot: dict | None,
    btc_regime: str,
    btc_close: float,
    jan_universe: int,
    hawk_universe: int,
    token_query: str = "",
    leg_validator: list[dict] | None = None,
) -> Path:
    """Birleşik Janitor vs RC Hawk canlı Arena HTML panosunu üretir."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    jan_pts = _dedupe_line_points(jan_hist)
    hawk_pts = _dedupe_line_points(hawk_hist)

    def _ret_cls(v: float) -> str:
        return "pos" if v >= 0 else "neg"

    # BingX VST Demo tablosu
    vst_rows_html = ""
    vst_summary_html = "<div class='muted'>BingX VST Demo bağlı değil veya henüz tarama yapılmadı.</div>"
    if vst_snapshot:
        v_eq = float(vst_snapshot.get("equity_vst", 0.0))
        v_bal = float(vst_snapshot.get("balance_vst", 0.0))
        v_upnl = float(vst_snapshot.get("unrealized_pnl", 0.0))
        vst_summary_html = (
            f"<div class='vst-kpi'>"
            f"<span>Bakiye: <b>{v_bal:.2f} VST</b></span>"
            f"<span>Açık PnL: <b class='{_ret_cls(v_upnl)}'>{v_upnl:+.2f} VST</b></span>"
            f"<span>Toplam MTM: <b>{v_eq:.2f} VST</b></span>"
            f"<span>Açık Poz: <b>{vst_snapshot.get('open_count', 0)}</b></span>"
            f"</div>"
        )
        for vp in vst_snapshot.get("positions", []):
            sls = vp.get("sl_orders") or []
            tps = vp.get("tp_orders") or []
            if len(sls) == 1:
                sl_badge = f"<span class='badge ok'>SL ✔ {sls[0]}</span>"
            elif len(sls) > 1:
                sl_badge = f"<span class='badge warn'>ÇİFT SL ({len(sls)}): {sls}</span>"
            else:
                sl_badge = "<span class='badge err'>SL EKSİK!</span>"
            if tps:
                sl_badge += f" <span class='badge ok'>TP ✔ {tps[0]}</span>"
            up = float(vp.get("unrealized_pnl", 0.0))
            vst_rows_html += (
                f"<tr>"
                f"<td><b>{html.escape(str(vp['symbol']).replace('/USDT:USDT', ''))}</b></td>"
                f"<td class='{ 'pos' if vp['side'] == 'LONG' else 'neg' }'>{html.escape(str(vp['side']))}</td>"
                f"<td>{vp.get('leverage', 0):.0f}× {html.escape(str(vp.get('margin_mode', 'cross')).upper())}</td>"
                f"<td>{vp.get('entry_price', 0)}</td>"
                f"<td>${vp.get('notional', 0):.2f}</td>"
                f"<td class='{_ret_cls(up)}'>{up:+.2f} VST</td>"
                f"<td>{sl_badge}</td>"
                f"</tr>"
            )
        if not vst_rows_html:
            vst_rows_html = "<tr><td colspan='7' class='muted'>Şu an açık BingX VST pozisyonu yok.</td></tr>"

    # Janitor açık & kapalı satırları
    jan_open_rows = ""
    for p in jan_open:
        sym = html.escape(p.symbol.replace("/USDT:USDT", ""))
        tp_badge = ""
        if getattr(p, "tp2_hit", 0):
            tp_badge = " <span class='badge ok'>TP2✔ BE</span>"
        elif getattr(p, "tp1_hit", 0):
            tp_badge = " <span class='badge ok'>TP1✔ BE</span>"
        jan_open_rows += (
            f"<tr><td><b>{sym}</b></td>"
            f"<td class='{'pos' if p.side=='LONG' else 'neg'}'>{p.side}</td>"
            f"<td>{html.escape(p.kind)}{tp_badge}</td><td>{p.entry_price}</td>"
            f"<td>{p.current_sl}</td><td>${p.notional:.1f}</td></tr>"
        )
    if not jan_open_rows:
        jan_open_rows = "<tr><td colspan='6' class='muted'>Açık pozisyon yok.</td></tr>"

    hawk_open_rows = ""
    for p in hawk_open:
        sym = html.escape(p.symbol.replace("/USDT:USDT", ""))
        tp1_b = " <span class='badge ok'>TP1✔ BE</span>" if p.tp1_reached else ""
        hawk_open_rows += (
            f"<tr><td><b>{sym}</b></td>"
            f"<td class='{'pos' if p.side=='LONG' else 'neg'}'>{p.side}</td>"
            f"<td>{html.escape(p.tag)}{tp1_b}</td><td>{p.entry_price}</td>"
            f"<td>{p.current_sl}</td><td>{p.tp2_price}</td></tr>"
        )
    if not hawk_open_rows:
        hawk_open_rows = "<tr><td colspan='6' class='muted'>Açık pozisyon yok.</td></tr>"

    jan_closed_rows = ""
    for t in jan_closed[:20]:
        sym = html.escape(t.symbol.replace("/USDT:USDT", ""))
        jan_closed_rows += (
            f"<tr><td>{html.escape(t.exit_ts[5:16].replace('T',' '))}</td>"
            f"<td><b>{sym}</b> {t.side}</td><td>{html.escape(t.reason)}</td>"
            f"<td class='{_ret_cls(t.net_pnl)}'>{t.net_r:+.2f}R ({t.net_pnl:+.2f}$)</td></tr>"
        )
    if not jan_closed_rows:
        jan_closed_rows = "<tr><td colspan='4' class='muted'>Henüz kapanan işlem yok.</td></tr>"

    hawk_closed_rows = ""
    for t in hawk_closed[:20]:
        sym = html.escape(t.symbol.replace("/USDT:USDT", ""))
        hawk_closed_rows += (
            f"<tr><td>{html.escape(t.exit_ts[5:16].replace('T',' '))}</td>"
            f"<td><b>{sym}</b> {t.side}</td><td>{html.escape(t.result)}</td>"
            f"<td class='{_ret_cls(t.net_pnl)}'>{t.net_r:+.2f}R ({t.net_pnl:+.2f}$)</td></tr>"
        )
    if not hawk_closed_rows:
        hawk_closed_rows = "<tr><td colspan='4' class='muted'>Henüz kapanan işlem yok.</td></tr>"

    q = f"?token={html.escape(token_query)}" if token_query else ""
    lead = "JANITOR ÖNDE 🏆" if jan_score["mtm_equity"] >= hawk_score["mtm_equity"] else "RC HAWK ÖNDE ⚡"

    doc = f"""<!doctype html>
<html lang="tr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="60">
<title>Janitor vs RC Hawk — Canlı Arena</title>
<script src="https://unpkg.com/lightweight-charts@5.0.8/dist/lightweight-charts.standalone.production.js"></script>
<style>
  :root {{ --bg:#0b1019; --card:#131b29; --bd:#223047; --txt:#e6edf7; --mut:#8ea0b8; --grn:#00e676; --red:#ff5252; --org:#ffab40; --blu:#40c4ff; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:16px; background:var(--bg); color:var(--txt); font:14px/1.45 -apple-system,Segoe UI,Roboto,sans-serif; }}
  h1,h2,h3 {{ margin:0 0 10px; }}
  .top {{ display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:10px; margin-bottom:14px; border-bottom:1px solid var(--bd); padding-bottom:10px; }}
  .pill {{ background:#182438; border:1px solid var(--bd); padding:4px 10px; border-radius:999px; font-size:12px; color:var(--blu); }}
  .grid2 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(320px,1fr)); gap:14px; margin-bottom:14px; }}
  .card {{ background:var(--card); border:1px solid var(--bd); border-radius:10px; padding:14px; }}
  .kpis {{ display:grid; grid-template-columns:repeat(3,1fr); gap:8px; margin-top:8px; }}
  .kpi {{ background:#0e1522; border:1px solid #1c273b; border-radius:8px; padding:8px; }}
  .kpi .lbl {{ font-size:11px; color:var(--mut); }}
  .kpi .val {{ font-size:16px; font-weight:700; margin-top:2px; }}
  .pos {{ color:var(--grn); }} .neg {{ color:var(--red); }} .muted {{ color:var(--mut); }}
  .badge {{ display:inline-block; padding:2px 7px; border-radius:6px; font-size:11px; font-weight:600; }}
  .badge.ok {{ background:#0d3b26; color:var(--grn); }}
  .badge.warn {{ background:#422c0c; color:var(--org); }}
  .badge.err {{ background:#471419; color:var(--red); }}
  table {{ width:100%; border-collapse:collapse; font-size:12.5px; margin-top:8px; }}
  th,td {{ padding:6px 7px; border-bottom:1px solid #1c273b; text-align:left; }}
  th {{ color:var(--mut); font-weight:600; }}
  #chart {{ width:100%; height:290px; }}
  .vst-kpi {{ display:flex; flex-wrap:wrap; gap:16px; margin-bottom:8px; font-size:13px; }}
  .exports {{ display:flex; flex-wrap:wrap; gap:8px; margin-top:6px; }}
  .btn {{ display:inline-block; background:#1c2c47; color:var(--txt); text-decoration:none; padding:6px 11px; border-radius:7px; font-size:12px; border:1px solid var(--bd); }}
  .btn:hover {{ background:#263b5e; }}
</style>
</head>
<body>
<div class="top">
  <div>
    <h1>⚔️ JANITOR vs RC HAWK — CANLI ARENA</h1>
    <div class="muted">Son güncelleme: {now_str} · BTC 4H EMA50: <b>{html.escape(btc_regime)}</b> (${btc_close:,.1f}) · 60sn otomatik yenileme</div>
  </div>
  <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
    <span class="pill">{lead}</span>
    <span class="pill">Janitor: {jan_universe} coin (1H)</span>
    <span class="pill">RC Hawk: {hawk_universe} coin (15m)</span>
  </div>
</div>

<div class="grid2">
  <div class="card" style="border-top:3px solid var(--grn);">
    <h2>🟢 JANITOR v5.0 (30m Multi-Regime: Sweep30m 3-TP · Don40 L · 4H PB S · S4 Flush)</h2>
    <div class="kpis">
      <div class="kpi"><div class="lbl">MTM Kasa</div><div class="val">${jan_score['mtm_equity']:.2f} <span class="{_ret_cls(jan_score['return_pct'])}">({jan_score['return_pct']:+.1f}%)</span></div></div>
      <div class="kpi"><div class="lbl">Net R / PF</div><div class="val">{jan_score['total_net_r']:+.2f}R · PF {jan_score['profit_factor']}</div></div>
      <div class="kpi"><div class="lbl">İşlem / WR / DD</div><div class="val">{jan_score['closed_count']} · %{jan_score['win_rate_pct']} · DD %{jan_score['max_dd_pct']}</div></div>
    </div>
  </div>
  <div class="card" style="border-top:3px solid var(--org);">
    <h2>🟠 RC HAWK V4.0 (15m Wyckoff + OB + IFVG)</h2>
    <div class="kpis">
      <div class="kpi"><div class="lbl">MTM Kasa</div><div class="val">${hawk_score['mtm_equity']:.2f} <span class="{_ret_cls(hawk_score['return_pct'])}">({hawk_score['return_pct']:+.1f}%)</span></div></div>
      <div class="kpi"><div class="lbl">Net R / PF</div><div class="val">{hawk_score['total_net_r']:+.2f}R · PF {hawk_score['profit_factor']}</div></div>
      <div class="kpi"><div class="lbl">İşlem / WR / DD</div><div class="val">{hawk_score['closed_count']} · %{hawk_score['win_rate_pct']} · DD %{hawk_score['max_dd_pct']}</div></div>
    </div>
  </div>
</div>

<div class="card" style="margin-bottom:14px;">
  <h3>📈 Kasa Büyüme Karşılaştırması (Yeşil: Janitor · Turuncu: RC Hawk)</h3>
  <div id="chart"></div>
</div>

<div class="card" style="margin-bottom:14px;border-left:3px solid var(--blu);">
  <h3>🛡️ BingX VST Demo (Canlı Sandbox Hesap & Doğrulanmış Borsa SL Durumu)</h3>
  {vst_summary_html}
  <table>
    <thead><tr><th>Coin</th><th>Yön</th><th>Kaldıraç</th><th>Giriş</th><th>Kontrat</th><th>Anlık PnL</th><th>Borsa SL Emri</th></tr></thead>
    <tbody>{vst_rows_html}</tbody>
  </table>
</div>

<div class="grid2">
  <div class="card">
    <h3>🟢 Janitor Açık Pozisyonlar ({len(jan_open)})</h3>
    <table><thead><tr><th>Coin</th><th>Yön</th><th>Tip</th><th>Giriş</th><th>Trail SL</th><th>Kontrat</th></tr></thead><tbody>{jan_open_rows}</tbody></table>
  </div>
  <div class="card">
    <h3>🟠 RC Hawk Açık Pozisyonlar ({len(hawk_open)})</h3>
    <table><thead><tr><th>Coin</th><th>Yön</th><th>Setup</th><th>Giriş</th><th>Aktif SL</th><th>TP2</th></tr></thead><tbody>{hawk_open_rows}</tbody></table>
  </div>
</div>

<div class="grid2">
  <div class="card">
    <h3>🟢 Janitor Son Kapananlar ({jan_score['closed_count']})</h3>
    <table><thead><tr><th>Tarih</th><th>İşlem</th><th>Sebep</th><th>Net</th></tr></thead><tbody>{jan_closed_rows}</tbody></table>
  </div>
  <div class="card">
    <h3>🟠 RC Hawk Son Kapananlar ({hawk_score['closed_count']})</h3>
    <table><thead><tr><th>Tarih</th><th>İşlem</th><th>Sonuç</th><th>Net</th></tr></thead><tbody>{hawk_closed_rows}</tbody></table>
  </div>
</div>

<div class="card">
  <h3>🧪 Janitor Canlı Doğrulayıcı (Bacak Bazlı 14g / 30g / 90g Performans)</h3>
  <table>
    <thead><tr><th>Strateji Bacağı</th><th>Yön</th><th>İşlem</th><th>WR%</th><th>14g Ort R</th><th>30g Ort R</th><th>90g Ort R</th><th>Toplam R</th></tr></thead>
    <tbody>{"".join(
        f"<tr><td><b>{html.escape(str(r['kind']))}</b></td>"
        f"<td class='{'pos' if r['side']=='LONG' else 'neg'}'>{html.escape(str(r['side']))}</td>"
        f"<td>{r['count']}</td><td>%{r['win_rate_pct']}</td>"
        f"<td class='{_ret_cls(r['exp_14d'])}'>{r['exp_14d']:+.3f}R</td>"
        f"<td class='{_ret_cls(r['exp_30d'])}'>{r['exp_30d']:+.3f}R</td>"
        f"<td class='{_ret_cls(r['exp_90d'])}'>{r['exp_90d']:+.3f}R</td>"
        f"<td class='{_ret_cls(r['total_r'])}'>{r['total_r']:+.2f}R</td></tr>"
        for r in (leg_validator or [])
    ) or "<tr><td colspan='8' class='muted'>Henüz kapanmış bacak verisi yok — ilk kapanan işlemlerle dolar.</td></tr>"}</tbody>
  </table>
</div>

<div class="card" style="margin-top:14px;">
  <h3>📦 Ham Veri Dışa Aktarma (AI Analizi İçin — Gemini / Claude / GPT)</h3>
  <div class="exports">
    <a class="btn" href="/api/summary{q}">JSON Özet</a>
    <a class="btn" href="/export/janitor.jsonl{q}">Janitor İşlem Günlüğü (.jsonl)</a>
    <a class="btn" href="/export/hawk.jsonl{q}">RC Hawk İşlem Günlüğü (.jsonl)</a>
  </div>
</div>

<script>
const el = document.getElementById('chart');
const chart = LightweightCharts.createChart(el, {{
  layout: {{ background: {{ color: '#131b29' }}, textColor: '#c9d7ea' }},
  grid: {{ vertLines: {{ color: '#1d293d' }}, horzLines: {{ color: '#1d293d' }} }},
  timeScale: {{ timeVisible: true, secondsVisible: false }},
  width: el.clientWidth, height: 290
}});
const sJan = chart.addSeries(LightweightCharts.LineSeries, {{ color: '#00e676', lineWidth: 2, title: 'Janitor' }});
const sHawk = chart.addSeries(LightweightCharts.LineSeries, {{ color: '#ffab40', lineWidth: 2, title: 'RC Hawk' }});
const janData = {json.dumps(jan_pts)};
const hawkData = {json.dumps(hawk_pts)};
if (janData.length) sJan.setData(janData);
if (hawkData.length) sHawk.setData(hawkData);
chart.timeScale().fitContent();
window.addEventListener('resize', () => chart.applyOptions({{ width: el.clientWidth }}));
</script>
</body>
</html>"""
    out_path.write_text(doc, encoding="utf-8")
    return out_path
