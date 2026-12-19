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
