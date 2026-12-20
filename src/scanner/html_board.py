"""Canlı interaktif TradingView Lightweight Charts v5 Sniper Panosu üretici."""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from src.scanner.s1_donchian import ScannerConfig, SignalCard, TrailUpdate


def _frame_to_chart_data(df_4h: pd.DataFrame, don_len: int, tail_bars: int = 120) -> dict:
    sub = df_4h.tail(tail_bars + don_len).copy()
    sub["hi"] = sub["high"].shift(1).rolling(don_len).max()
    sub["lo"] = sub["low"].shift(1).rolling(don_len).min()
    sub = sub.tail(tail_bars)

    candles, hi_line, lo_line = [], [], []
    for r in sub.itertuples():
        t_sec = int(pd.Timestamp(r.ts).timestamp())
        candles.append({
            "time": t_sec,
            "open": float(r.open),
            "high": float(r.high),
            "low": float(r.low),
            "close": float(r.close),
        })
        if pd.notna(r.hi):
            hi_line.append({"time": t_sec, "value": float(r.hi)})
        if pd.notna(r.lo):
            lo_line.append({"time": t_sec, "value": float(r.lo)})
    return {"candles": candles, "hi": hi_line, "lo": lo_line}


def write_live_board(
    out_path: Path,
    cfg: ScannerConfig,
    scanned_count: int,
    btc_regime: str,
    btc_close: float,
    btc_ema: float,
    signals: list[SignalCard],
    watchlist: list[SignalCard],
    trail_updates: list[TrailUpdate],
    frames: dict[str, pd.DataFrame],
) -> Path:
    items = []
    for card in signals + watchlist:
        df = frames.get(card.symbol)
        if df is None or df.empty:
            continue
        rec = card.to_dict()
        rec["short_symbol"] = card.symbol.replace("/USDT:USDT", "")
        rec["chart"] = _frame_to_chart_data(df, cfg.don_len)
        items.append(rec)

    payload = json.dumps({
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "scanned_count": scanned_count,
        "btc_regime": btc_regime,
        "btc_close": round(btc_close, 2) if pd.notna(btc_close) else None,
        "btc_ema": round(btc_ema, 2) if pd.notna(btc_ema) else None,
        "equity": float(cfg.equity),
        "risk_pct": float(cfg.risk_pct),
        "max_lev": float(cfg.max_lev),
        "regime_mode": cfg.regime_mode,
        "signals_count": len(signals),
        "watchlist_count": len(watchlist),
        "items": items,
        "trails": [asdict(u) for u in trail_updates],
    }, ensure_ascii=False)

    html = f"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="UTF-8" />
<title>Janitor Canlı 4H Sniper Tarayıcı</title>
<script src="https://unpkg.com/lightweight-charts@5.0.8/dist/lightweight-charts.standalone.production.js"></script>
<style>
  :root {{
    --bg: #0d1117; --card: #161b22; --border: #30363d;
    --text: #e6edf3; --muted: #8b949e; --green: #3fb950; --red: #f85149; --blue: #58a6ff; --amber: #d29922;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: var(--bg); color: var(--text); }}
  header {{ padding: 14px 22px; border-bottom: 1px solid var(--border); display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; }}
  h1 {{ margin: 0; font-size: 18px; }}
  .sub {{ color: var(--muted); font-size: 12px; }}
  .pill {{ padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 600; background: #21262d; border: 1px solid var(--border); }}
  .bull {{ color: var(--green); border-color: rgba(63,185,80,0.5); }}
  .bear {{ color: var(--red); border-color: rgba(248,81,73,0.5); }}
  .wrap {{ padding: 16px 22px; display: grid; grid-template-columns: 360px 1fr; gap: 16px; }}
  .panel {{ background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 14px; }}
  .list {{ max-height: 620px; overflow-y: auto; display: flex; flex-direction: column; gap: 8px; }}
  .item {{ padding: 10px 12px; background: #0d1117; border: 1px solid var(--border); border-radius: 6px; cursor: pointer; }}
  .item:hover, .item.active {{ border-color: var(--blue); background: #1c222b; }}
  .row {{ display: flex; justify-content: space-between; align-items: center; font-size: 13px; }}
  .badge {{ padding: 2px 6px; border-radius: 4px; font-size: 11px; font-weight: 700; }}
  .b-long {{ background: rgba(63,185,80,0.18); color: var(--green); }}
  .b-short {{ background: rgba(248,81,73,0.18); color: var(--red); }}
  .b-sig {{ background: rgba(88,166,255,0.2); color: var(--blue); }}
  .b-near {{ background: rgba(210,153,34,0.2); color: var(--amber); }}
  #chart {{ width: 100%; height: 430px; }}
  .why {{ margin-top: 12px; padding: 12px 14px; background: #0d1117; border-left: 3px solid var(--blue); border-radius: 4px; font-size: 13px; line-height: 1.5; }}
  .mgrid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; margin-top: 10px; }}
  .mcell {{ background: #0d1117; border: 1px solid var(--border); border-radius: 6px; padding: 8px 10px; font-size: 13px; }}
  .mcell span {{ display: block; color: var(--muted); font-size: 11px; margin-bottom: 2px; }}
  .trails {{ margin: 0 22px 16px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; }}
  th {{ color: var(--muted); font-weight: 600; }}
  @media (max-width: 920px) {{ .wrap {{ grid-template-columns: 1fr; }} .mgrid {{ grid-template-columns: repeat(2, 1fr); }} }}
</style>
</head>
<body>
<header>
  <div>
    <h1>JANITOR CANLI 4H SNIPER TARAYICI (S1 Donchian40 + S3 Funding)</h1>
    <div class="sub" id="metaLine"></div>
  </div>
  <div style="display:flex; gap:8px; align-items:center;" id="pills"></div>
</header>

<div class="trails" id="trailsWrap" style="display:none;">
  <div class="panel">
    <div style="font-weight:600; margin-bottom:8px;">Açık Pozisyonlar — Chandelier İz Süren Stop Güncellemeleri</div>
    <table>
      <thead><tr><th>Sembol</th><th>Yön</th><th>Giriş</th><th>Son Fiyat</th><th>Anlık R</th><th>Eski SL → Yeni SL</th><th>Durum</th></tr></thead>
      <tbody id="trailsBody"></tbody>
    </table>
  </div>
</div>

<div class="wrap">
  <div class="panel">
    <div style="font-weight:600; margin-bottom:8px;" id="listHeader">Fırsatlar</div>
    <div class="list" id="itemList"></div>
  </div>
  <div class="panel">
    <div id="chart"></div>
    <div class="why" id="whyBox">İncelemek için soldan bir fırsat seçin.</div>
    <div class="mgrid" id="metaGrid"></div>
  </div>
</div>

<script>
const DATA = {payload};
document.getElementById('metaLine').textContent =
  `Tarama: ${{DATA.generated_at}} · Taranan: ${{DATA.scanned_count}} BingX USDT Swap · Kasa: $${{DATA.equity}} · Risk: %${{DATA.risk_pct}} · Maks Kaldıraç: ${{DATA.max_lev}}x · Rejim Modu: ${{DATA.regime_mode}}`;

const regCls = DATA.btc_regime === 'BULL' ? 'bull' : (DATA.btc_regime === 'BEAR' ? 'bear' : '');
document.getElementById('pills').innerHTML = `
  <span class="pill ${{regCls}}">BTC 4H EMA50: ${{DATA.btc_regime}} ($${{DATA.btc_close ?? '-'}})</span>
  <span class="pill" style="color:var(--blue)">Aktif Sinyal: ${{DATA.signals_count}}</span>
  <span class="pill" style="color:var(--amber)">Pusuda: ${{DATA.watchlist_count}}</span>
`;

if (DATA.trails && DATA.trails.length) {{
  document.getElementById('trailsWrap').style.display = 'block';
  document.getElementById('trailsBody').innerHTML = DATA.trails.map(u => `
    <tr>
      <td><b>${{u.symbol.replace('/USDT:USDT','')}}</b></td>
      <td><span class="badge ${{u.side === 'LONG' ? 'b-long' : 'b-short'}}">${{u.side}}</span></td>
      <td>${{u.entry}}</td>
      <td>${{u.last_close}}</td>
      <td style="color:${{u.current_r >= 0 ? 'var(--green)' : 'var(--red)'}}"><b>${{u.current_r >= 0 ? '+' : ''}}${{u.current_r}} R</b></td>
      <td>${{u.old_sl}} → <b>${{u.new_sl}}</b></td>
      <td>${{u.note_tr}}</td>
    </tr>
  `).join('');
}}

const chart = LightweightCharts.createChart(document.getElementById('chart'), {{
  autoSize: true,
  layout: {{ background: {{ color: '#161b22' }}, textColor: '#8b949e' }},
  grid: {{ vertLines: {{ color: '#21262d' }}, horzLines: {{ color: '#21262d' }} }},
  timeScale: {{ timeVisible: true, secondsVisible: false }},
  rightPriceScale: {{ borderColor: '#30363d' }},
}});
const cSeries = chart.addSeries(LightweightCharts.CandlestickSeries, {{
  upColor: '#3fb950', downColor: '#f85149', borderVisible: false, wickUpColor: '#3fb950', wickDownColor: '#f85149',
}});
const hiSeries = chart.addSeries(LightweightCharts.LineSeries, {{ color: 'rgba(88,166,255,0.65)', lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dotted }});
const loSeries = chart.addSeries(LightweightCharts.LineSeries, {{ color: 'rgba(210,153,34,0.65)', lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dotted }});
const markersPrim = LightweightCharts.createSeriesMarkers(cSeries, []);
let lines = [];

function selectItem(idx) {{
  const it = DATA.items[idx];
  document.querySelectorAll('.item').forEach((el, i) => el.classList.toggle('active', i === idx));
  cSeries.setData(it.chart.candles);
  hiSeries.setData(it.chart.hi);
  loSeries.setData(it.chart.lo);

  lines.forEach(ln => cSeries.removePriceLine(ln));
  lines = [
    cSeries.createPriceLine({{ price: it.entry, color: '#58a6ff', lineWidth: 2, title: (it.kind === 'NEAR_BREAKOUT' ? 'GÜNCEL ' : 'GİRİŞ ') + it.entry }}),
    cSeries.createPriceLine({{ price: it.initial_sl, color: '#f85149', lineWidth: 2, lineStyle: LightweightCharts.LineStyle.Dashed, title: 'İLK SL (-2.5 ATR) ' + it.initial_sl }}),
    cSeries.createPriceLine({{ price: it.breakout_level, color: '#d29922', lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dotted, title: 'KIRILIM ' + it.breakout_level }}),
  ];

  const lastBar = it.chart.candles[it.chart.candles.length - 1];
  if (lastBar) {{
    markersPrim.setMarkers([{{
      time: lastBar.time,
      position: it.side === 'LONG' ? 'belowBar' : 'aboveBar',
      color: it.kind === 'NEAR_BREAKOUT' ? '#d29922' : (it.side === 'LONG' ? '#3fb950' : '#f85149'),
      shape: it.side === 'LONG' ? 'arrowUp' : 'arrowDown',
      text: it.kind === 'NEAR_BREAKOUT' ? 'PUSULA' : it.side,
    }}]);
  }}
  chart.timeScale().fitContent();

  const tag = it.kind === 'S1_BREAKOUT' ? '🔥 AKTİF S1 KIRILIM' : (it.kind === 'S3_FUNDING_SQUEEZE' ? '⚡ S3 FUNDING SQUEEZE' : '👀 PUSUDA (YAKLAŞAN)');
  document.getElementById('whyBox').innerHTML = `<b>${{tag}} · ${{it.short_symbol}} ${{it.side}}</b><br>${{it.why_tr}}`;

  const fundStr = it.funding_rate !== null ? `${{it.funding_rate >= 0 ? '+' : ''}}${{it.funding_rate}}%` : '—';
  const minWarn = it.min_order_ok ? '' : ' <span style="color:var(--red)">(Min emir altı!)</span>';
  document.getElementById('metaGrid').innerHTML = `
    <div class="mcell"><span>Giriş / İlk Stop</span><b>${{it.entry}}</b> / <b style="color:var(--red)">${{it.initial_sl}}</b> (-%${{it.stop_pct}})</div>
    <div class="mcell"><span>Önerilen Lot / Notional</span><b>${{it.qty}}</b> (~$${{it.notional}})${{minWarn}}</div>
    <div class="mcell"><span>Risk / Gereken Marjin (${{DATA.max_lev}}x)</span><b>$${{it.risk_usd}}</b> / $${{it.margin_at_max_lev}}</div>
    <div class="mcell"><span>Hacim Gücü (RankVOL) / Funding</span><b>${{it.vol_ratio}}x</b> / ${{fundStr}}</div>
  `;
}}

document.getElementById('listHeader').textContent = `Aktif Sinyaller (${{DATA.signals_count}}) & Pusuda (${{DATA.watchlist_count}})`;
if (!DATA.items.length) {{
  document.getElementById('itemList').innerHTML = '<div class="sub" style="padding:12px;">Şu an aktif kırılım veya yakın izleme fırsatı yok.</div>';
}} else {{
  document.getElementById('itemList').innerHTML = DATA.items.map((it, i) => `
    <div class="item" onclick="selectItem(${{i}})">
      <div class="row">
        <span><b>${{it.short_symbol}}</b> <span class="badge ${{it.side === 'LONG' ? 'b-long' : 'b-short'}}">${{it.side}}</span></span>
        <span class="badge ${{it.kind === 'NEAR_BREAKOUT' ? 'b-near' : 'b-sig'}}">${{it.kind === 'NEAR_BREAKOUT' ? ('%' + it.dist_to_breakout_pct + ' kaldı') : (it.kind === 'S3_FUNDING_SQUEEZE' ? 'S3 FUND' : 'S1 AKTİF')}}</span>
      </div>
      <div class="row" style="margin-top:5px; color:var(--muted); font-size:12px;">
        <span>Giriş: ${{it.entry}} | SL: -%${{it.stop_pct}}</span>
        <span>Vol: <b>${{it.vol_ratio}}x</b></span>
      </div>
    </div>
  `).join('');
  selectItem(0);
}}
</script>
</body>
</html>
"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html, encoding="utf-8")
    return out_path


def write_paper_dashboard(
    out_path: Path,
    cfg: ScannerConfig,
    scanned_count: int,
    btc_regime: str,
    btc_close: float,
    score: dict,
    eq_history: list[dict],
    open_positions: list,
    closed_trades: list,
    signals: list[SignalCard],
    watchlist: list[SignalCard],
    frames: dict[str, pd.DataFrame],
) -> Path:
    """Günlük kontrol için Otomatik Paper Bot Panosu (Lightweight Charts v5)."""
    from src.scanner.notify import tradingview_url

    eq_points = []
    seen_t = set()
    for row in eq_history:
        t_sec = int(pd.Timestamp(row["ts"]).timestamp())
        if t_sec in seen_t:
            t_sec += 1
        seen_t.add(t_sec)
        eq_points.append({"time": t_sec, "value": round(float(row["mtm_equity"]), 2)})

    open_rows = []
    for p in open_positions:
        df = frames.get(p.symbol)
        last_px = float(df["close"].iloc[-1]) if (df is not None and not df.empty) else p.entry_price
        d_s = 1.0 if p.side == "LONG" else -1.0
        unr = p.qty * d_s * (last_px - p.entry_price) - p.entry_fee - p.funding_paid
        cur_r = (unr / p.risk_usd) if p.risk_usd > 0 else 0.0
        open_rows.append({
            **asdict(p),
            "short_symbol": p.symbol.split("/", 1)[0],
            "last_price": round(last_px, 6),
            "unreal_usd": round(unr, 2),
            "cur_r": round(cur_r, 2),
            "tv_url": tradingview_url(p.symbol),
            "chart": _frame_to_chart_data(df, cfg.don_len) if (df is not None and not df.empty) else None,
        })

    radar_items = []
    for card in signals + watchlist[:15]:
        df = frames.get(card.symbol)
        if df is None or df.empty:
            continue
        rec = card.to_dict()
        rec["short_symbol"] = card.symbol.split("/", 1)[0]
        rec["tv_url"] = tradingview_url(card.symbol)
        rec["chart"] = _frame_to_chart_data(df, cfg.don_len)
        radar_items.append(rec)

    closed_rows = [
        {**asdict(t), "short_symbol": t.symbol.split("/", 1)[0], "tv_url": tradingview_url(t.symbol)}
        for t in closed_trades[:60]
    ]

    payload = json.dumps({
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "scanned_count": scanned_count,
        "btc_regime": btc_regime,
        "btc_close": round(btc_close, 2) if pd.notna(btc_close) else None,
        "regime_mode": cfg.regime_mode,
        "risk_pct": float(cfg.risk_pct),
        "score": score,
        "eq_points": eq_points,
        "open_rows": open_rows,
        "closed_rows": closed_rows,
        "radar_items": radar_items,
    }, ensure_ascii=False)

    html = f"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="UTF-8" />
<title>Janitor Otomatik Paper Bot — Günlük Kontrol Panosu</title>
<script src="https://unpkg.com/lightweight-charts@5.0.8/dist/lightweight-charts.standalone.production.js"></script>
<style>
  :root {{
    --bg:#0d1117; --card:#161b22; --border:#30363d; --text:#e6edf3;
    --muted:#8b949e; --green:#3fb950; --red:#f85149; --blue:#58a6ff; --amber:#d29922;
  }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; background:var(--bg); color:var(--text); }}
  header {{ padding:14px 22px; border-bottom:1px solid var(--border); display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; }}
  h1 {{ margin:0; font-size:18px; }}
  .sub {{ color:var(--muted); font-size:12px; }}
  .kpis {{ display:grid; grid-template-columns:repeat(5, 1fr); gap:10px; padding:14px 22px 0; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:8px; padding:12px 14px; }}
  .kt {{ font-size:11px; color:var(--muted); text-transform:uppercase; }}
  .kv {{ font-size:20px; font-weight:700; margin:5px 0 2px; }}
  .pos {{ color:var(--green); }} .neg {{ color:var(--red); }} .neu {{ color:var(--blue); }}
  .sec {{ padding:14px 22px 0; }}
  #eqChart {{ width:100%; height:190px; }}
  #cChart {{ width:100%; height:360px; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ padding:8px 10px; border-bottom:1px solid var(--border); text-align:left; }}
  th {{ color:var(--muted); font-size:12px; }}
  tr.clickable:hover {{ background:#1c222b; cursor:pointer; }}
  .badge {{ padding:2px 6px; border-radius:4px; font-size:11px; font-weight:700; }}
  .b-long {{ background:rgba(63,185,80,0.18); color:var(--green); }}
  .b-short {{ background:rgba(248,81,73,0.18); color:var(--red); }}
  .b-near {{ background:rgba(210,153,34,0.2); color:var(--amber); }}
  .b-sig {{ background:rgba(88,166,255,0.2); color:var(--blue); }}
  a {{ color:var(--blue); text-decoration:none; }} a:hover {{ text-decoration:underline; }}
  .split {{ display:grid; grid-template-columns:340px 1fr; gap:14px; }}
  .rlist {{ max-height:430px; overflow-y:auto; display:flex; flex-direction:column; gap:6px; }}
  .ritem {{ padding:9px 11px; background:#0d1117; border:1px solid var(--border); border-radius:6px; cursor:pointer; }}
  .ritem.active, .ritem:hover {{ border-color:var(--blue); background:#1c222b; }}
  .why {{ margin-top:10px; padding:10px 12px; background:#0d1117; border-left:3px solid var(--blue); border-radius:4px; font-size:13px; line-height:1.45; }}
  @media (max-width:960px) {{ .kpis {{ grid-template-columns:repeat(2,1fr); }} .split {{ grid-template-columns:1fr; }} }}
</style>
</head>
<body>
<header>
  <div>
    <h1>🤖 JANITOR OTOMATİK PAPER BOT — GÜNLÜK KONTROL PANOSU</h1>
    <div class="sub" id="subLine"></div>
  </div>
  <div id="regBadge" style="font-size:13px; font-weight:600;"></div>
</header>

<div class="kpis" id="kpis"></div>

<div class="sec"><div class="card">
  <div style="font-weight:600; font-size:13px; margin-bottom:6px;">Sanal Kasa Eğrisi (MTM Equity $)</div>
  <div id="eqChart"></div>
</div></div>

<div class="sec"><div class="card">
  <div style="font-weight:600; font-size:13px; margin-bottom:8px;">Açık Sanal Pozisyonlar (Tıkla → Grafikte Gör)</div>
  <table>
    <thead><tr><th>Sembol</th><th>Yön</th><th>Giriş</th><th>Anlık</th><th>İlk SL</th><th>Aktif Trail SL</th><th>Anlık R / $</th><th>Lot / Notional</th><th>Grafik</th></tr></thead>
    <tbody id="openBody"></tbody>
  </table>
</div></div>

<div class="sec"><div class="split">
  <div class="card">
    <div style="font-weight:600; font-size:13px; margin-bottom:8px;">Son Sinyaller & Pusuda Beklenenler</div>
    <div class="rlist" id="radarList"></div>
  </div>
  <div class="card">
    <div id="cChart"></div>
    <div class="why" id="whyBox">Grafikte görmek için bir açık pozisyon veya radar fırsatı seçin.</div>
  </div>
</div></div>

<div class="sec" style="padding-bottom:24px;"><div class="card">
  <div style="font-weight:600; font-size:13px; margin-bottom:8px;">Kapanan Sanal İşlemler Karnesi (Son 60)</div>
  <table>
    <thead><tr><th>Sembol</th><th>Yön</th><th>Giriş → Çıkış</th><th>Fiyat</th><th>Net R</th><th>Net $</th><th>Ücret+Fund</th><th>Sebep</th><th>TV</th></tr></thead>
    <tbody id="closedBody"></tbody>
  </table>
</div></div>

<script>
const D = {payload};
const S = D.score;
document.getElementById('subLine').textContent =
  `Son Tarama: ${{D.generated_at}} · Taranan: ${{D.scanned_count}} BingX USDT Swap · Rejim: ${{D.regime_mode}} · Risk: %${{D.risk_pct}} · Başlangıç: ${{S.created_at.slice(0,10)}}`;
document.getElementById('regBadge').innerHTML =
  `BTC 4H EMA50: <span class="${{D.btc_regime==='BULL'?'pos':'neg'}}">${{D.btc_regime}} ($${{D.btc_close ?? '-'}})</span>`;

const retCls = S.return_pct >= 0 ? 'pos' : 'neg';
document.getElementById('kpis').innerHTML = `
  <div class="card"><div class="kt">Sanal Kasa (MTM)</div><div class="kv ${{retCls}}">$${{S.mtm_equity.toFixed(2)}}</div><div class="sub">Başlangıç $${{S.start_equity}} (${{S.return_pct>=0?'+':''}}${{S.return_pct}}%)</div></div>
  <div class="card"><div class="kt">Nakit / Açık MTM</div><div class="kv">$${{S.cash_equity.toFixed(2)}}</div><div class="sub">Açık: ${{S.unrealized_pnl>=0?'+':''}}$${{S.unrealized_pnl.toFixed(2)}} (${{S.open_count}} poz.)</div></div>
  <div class="card"><div class="kt">Kazanma / Profit Factor</div><div class="kv neu">%${{S.win_rate_pct}} · PF ${{S.profit_factor}}</div><div class="sub">${{S.win_count}}W / ${{S.loss_count}}L (${{S.closed_count}} kapalı)</div></div>
  <div class="card"><div class="kt">Toplam Net R</div><div class="kv ${{S.total_net_r>=0?'pos':'neg'}}">${{S.total_net_r>=0?'+':''}}${{S.total_net_r}} R</div><div class="sub">Ücret+Fund: -$${{(S.total_fees+S.total_funding).toFixed(2)}}</div></div>
  <div class="card"><div class="kt">Maks Drawdown</div><div class="kv neg">%${{S.max_dd_pct}}</div><div class="sub">Gerçek BingX taker + 2bp slip</div></div>
`;

// Equity chart (v5)
const eqC = LightweightCharts.createChart(document.getElementById('eqChart'), {{
  autoSize:true, layout:{{background:{{color:'#161b22'}}, textColor:'#8b949e'}},
  grid:{{vertLines:{{color:'#21262d'}}, horzLines:{{color:'#21262d'}}}},
  timeScale:{{timeVisible:true, secondsVisible:false}},
}});
const eqS = eqC.addSeries(LightweightCharts.AreaSeries, {{
  lineColor:'#3fb950', topColor:'rgba(63,185,80,0.28)', bottomColor:'rgba(63,185,80,0.02)', lineWidth:2,
}});
if (D.eq_points.length) {{
  eqS.setData(D.eq_points);
  eqS.createPriceLine({{price:S.start_equity, color:'#8b949e', lineWidth:1, lineStyle:LightweightCharts.LineStyle.Dashed, title:'Başlangıç'}});
  eqC.timeScale().fitContent();
}}

// Candlestick inspector (v5)
const cC = LightweightCharts.createChart(document.getElementById('cChart'), {{
  autoSize:true, layout:{{background:{{color:'#161b22'}}, textColor:'#8b949e'}},
  grid:{{vertLines:{{color:'#21262d'}}, horzLines:{{color:'#21262d'}}}},
  timeScale:{{timeVisible:true, secondsVisible:false}},
}});
const cs = cC.addSeries(LightweightCharts.CandlestickSeries, {{upColor:'#3fb950',downColor:'#f85149',borderVisible:false,wickUpColor:'#3fb950',wickDownColor:'#f85149'}});
const hiS = cC.addSeries(LightweightCharts.LineSeries, {{color:'rgba(88,166,255,0.6)',lineWidth:1,lineStyle:LightweightCharts.LineStyle.Dotted}});
const loS = cC.addSeries(LightweightCharts.LineSeries, {{color:'rgba(210,153,34,0.6)',lineWidth:1,lineStyle:LightweightCharts.LineStyle.Dotted}});
let pLines = [];

function showChart(chartData, entryPx, slPx, trailPx, whyHtml) {{
  if (!chartData) return;
  cs.setData(chartData.candles);
  hiS.setData(chartData.hi);
  loS.setData(chartData.lo);
  pLines.forEach(l => cs.removePriceLine(l));
  pLines = [
    cs.createPriceLine({{price:entryPx, color:'#58a6ff', lineWidth:2, title:'GİRİŞ ' + entryPx}}),
    cs.createPriceLine({{price:slPx, color:'#f85149', lineWidth:1, lineStyle:LightweightCharts.LineStyle.Dashed, title:'İLK SL ' + slPx}}),
  ];
  if (trailPx && trailPx !== slPx) {{
    pLines.push(cs.createPriceLine({{price:trailPx, color:'#3fb950', lineWidth:2, title:'TRAIL SL ' + trailPx}}));
  }}
  cC.timeScale().fitContent();
  document.getElementById('whyBox').innerHTML = whyHtml;
}}

// Open positions table
document.getElementById('openBody').innerHTML = D.open_rows.length ? D.open_rows.map((p, i) => `
  <tr class="clickable" onclick="pickOpen(${{i}})">
    <td><b>${{p.short_symbol}}</b></td>
    <td><span class="badge ${{p.side==='LONG'?'b-long':'b-short'}}">${{p.side}}</span></td>
    <td>${{p.entry_price}}</td>
    <td>${{p.last_price}}</td>
    <td style="color:var(--red)">${{p.initial_sl}}</td>
    <td style="color:var(--green)"><b>${{p.current_sl}}</b></td>
    <td class="${{p.unreal_usd>=0?'pos':'neg'}}"><b>${{p.cur_r>=0?'+':''}}${{p.cur_r}} R</b> (${{p.unreal_usd>=0?'+':''}}$${{p.unreal_usd}})</td>
    <td>${{p.qty}} (~$${{p.notional.toFixed(1)}})</td>
    <td><a href="${{p.tv_url}}" target="_blank" onclick="event.stopPropagation()">TV ↗</a></td>
  </tr>
`).join('') : '<tr><td colspan="9" class="sub">Şu an açık sanal pozisyon yok — yeni 4H kırılım bekleniyor.</td></tr>';

function pickOpen(i) {{
  const p = D.open_rows[i];
  showChart(p.chart, p.entry_price, p.initial_sl, p.current_sl,
    `<b>AÇIK POZİSYON · ${{p.short_symbol}} ${{p.side}}</b> (Anlık ${{p.cur_r>=0?'+':''}}${{p.cur_r}}R) — <a href="${{p.tv_url}}" target="_blank">TradingView ↗</a><br>${{p.why_tr}}`);
}}

// Radar list
document.getElementById('radarList').innerHTML = D.radar_items.length ? D.radar_items.map((r, i) => `
  <div class="ritem" onclick="pickRadar(${{i}}, this)">
    <div style="display:flex; justify-content:space-between; font-size:13px;">
      <span><b>${{r.short_symbol}}</b> <span class="badge ${{r.side==='LONG'?'b-long':'b-short'}}">${{r.side}}</span></span>
      <span class="badge ${{r.kind==='NEAR_BREAKOUT'?'b-near':'b-sig'}}">${{r.kind==='NEAR_BREAKOUT'?('%'+r.dist_to_breakout_pct+' kaldı'):r.kind.replace('_',' ')}}</span>
    </div>
    <div style="display:flex; justify-content:space-between; font-size:11px; color:var(--muted); margin-top:4px;">
      <span>Fiyat: ${{r.entry}} | SL -%${{r.stop_pct}}</span>
      <span>Vol: <b>${{r.vol_ratio}}x</b></span>
    </div>
  </div>
`).join('') : '<div class="sub">Şu an yeni sinyal veya yakın kırılım yok.</div>';

function pickRadar(i, el) {{
  document.querySelectorAll('.ritem').forEach(x => x.classList.remove('active'));
  if (el) el.classList.add('active');
  const r = D.radar_items[i];
  showChart(r.chart, r.entry, r.initial_sl, null,
    `<b>${{r.short_symbol}} ${{r.side}} [${{r.kind}}]</b> — <a href="${{r.tv_url}}" target="_blank">TradingView ↗</a><br>${{r.why_tr}}`);
}}

// Closed trades
document.getElementById('closedBody').innerHTML = D.closed_rows.length ? D.closed_rows.map(t => `
  <tr>
    <td><b>${{t.short_symbol}}</b></td>
    <td><span class="badge ${{t.side==='LONG'?'b-long':'b-short'}}">${{t.side}}</span></td>
    <td class="sub">${{t.entry_ts.slice(5,16).replace('T',' ')}} → ${{t.exit_ts.slice(5,16).replace('T',' ')}}</td>
    <td>${{t.entry_price}} → ${{t.exit_price}}</td>
    <td class="${{t.net_r>=0?'pos':'neg'}}"><b>${{t.net_r>=0?'+':''}}${{t.net_r}} R</b></td>
    <td class="${{t.net_pnl>=0?'pos':'neg'}}">${{t.net_pnl>=0?'+':''}}$${{t.net_pnl.toFixed(2)}}</td>
    <td class="sub">-$${{(t.fees+t.funding).toFixed(2)}}</td>
    <td>${{t.reason}}</td>
    <td><a href="${{t.tv_url}}" target="_blank">TV ↗</a></td>
  </tr>
`).join('') : '<tr><td colspan="9" class="sub">Henüz kapanan sanal işlem yok.</td></tr>';

if (D.open_rows.length) pickOpen(0);
else if (D.radar_items.length) pickRadar(0);
</script>
</body>
</html>
"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html, encoding="utf-8")
    return out_path

