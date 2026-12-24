# Model İnceleme & Deney Raporu — `Gemini (Round 1 — Baseline & Track A/B/D)`

- **İnceleyen Model:** `Gemini (Antigravity Lead Synthesizer — Round 1)`
- **Tarih (UTC):** `2026-12-24 12:15`
- **Baz Sürüm:** `Janitor S1 v2.1 + Portfolio Risk Cap` (`docs/model_reviews/baseline_v21.json`)
- **Üretim Koduna Dokunuldu mu?:** Hayır (yalnızca `scripts/eval_lab.py` hakem altyapısı kuruldu)

---

## 1. Kod & Canlı İşlem Denetimi (Hata / Risk / Sızıntı Bulguları)

- **[Orta — Canlı Komisyon Tuzağı]** `logs/scanner/paper_trades.jsonl` (`trade_id=2`, `XAUT/USDT:USDT` `S2_MOMENTUM` SHORT): Stop mesafesi yalnızca `%0.85` olduğu için pozisyon `5×` kaldıraç tavanına (`$47.44` kontrat) dayandı ve gidiş-dönüş taker komisyonu `$0.0476` (`risk_usd`'nin **`%11.7`'si**) oldu; `-1.00R` brüt kayıp `-1.135R` nete dönüştü. **Öneri:** Emtia/altın tokenları (`XAUT`, `PAXG`) veya `stop_pct` / `fee_to_risk_ratio` alt sınırı Kulvar A'da hassas test edilmeli.
- **[Orta — Aynı-Yön Beta Kümeleşmesi]** `logs/scanner/arena_summary.json` (`2026-12-24 11:45 UTC`): Dinamik portföy risk tavanı mükemmel çalıştı (8 açık işlem, `ZIL` `+2.58R` ve `JTO` BE+ kilitli olduğu için toplam kalan risk yalnızca `$0.89` = `%11.2`, BingX VST `9.80 VST`). Ancak 8/8 açık işlemin tamamı `LONG`. `eval_lab.py` bazında `max_conc=10` ile `Cd20 Maks DD %69.9` ölçülmesi de bu aynı-yön yığılmasını doğruluyor.
- **[Düşük — Paper vs VST Küçük Doluş Farkı]** `arena_summary.json`: Paper MTM `$9.32` iken VST Demo `9.80 VST` (`+$0.48` VST lehine). Sebep: Paper'da her emre `2 bps` aleyhe slippage + sabit `%0.05` taker kesilirken, VST'de anlık doluş fiyatları ve farklı açılış/kapanış zamanlamaları (`ASTER`/`JASMY` VST'de bir miktar farklı kâr/zarar) oluştu. Bu sağlıklı ve muhafazakâr (Paper gerçek borsadan daha iyimser değil, aksine biraz daha katı).
- **[Bilgi — `eval_lab.py` Sıralama Düzeltmesi]** İlk koşuda `summarize_trades()` aynı bardaki sinyalleri yalnızca `entry_ts` sırasıyla alıyordu; `RankVOL` (`-vol_ratio`) ikincil sıralaması eklendi.

---

## 2. Hipotez & Deney Sonuçları (`scripts/eval_lab.py` — 40 Coin × 3 Küme × 2bp/6bp)

**Tekrarlanabilir Komut:**
```bash
python -m scripts.eval_lab --baseline --save-baseline --track-ab
```

| Aday | Split | 2bp N | 2bp WR | 2bp PF | 2bp Net R | 2bp `$100→` | 2bp DD% | 2bp Calmar | 6bp PF | Gate |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| **`Baseline_v21`** | **Tr20 / OO20 / Cd20** | 1997 / 419 / 2008 | 40.5 / 42.7 / 41.6 | **1.31 / 1.73 / 1.41** | `+272.1 / +127.6 / +351.9` | `$1438 / $358 / $2894` | 59.4 / 47.3 / 69.9 | 8.03 / 85.3 / 8.78 | **1.24 / 1.62 / 1.34** | **REF** |
| `A1_MinStop_1.2pct` | Tr20 / OO20 / Cd20 | 1966 / 408 / 1962 | 40.4 / 42.6 / 41.9 | 1.31 / 1.67 / **1.42** | `+269.3 / +115.2 / +350.8` | `$1493 / $304 / $4555` | 59.4 / 45.7 / 66.4 | 8.28 / 53.9 / **12.51** | 1.24 / 1.57 / **1.36** | FAIL (OO20) |
| `A2_MinStop_1.5pct` | Tr20 / OO20 / Cd20 | 1913 / 381 / 1945 | 40.3 / 42.8 / 41.8 | 1.31 / 1.60 / 1.41 | `+257.6 / +95.9 / +342.5` | `$1532 / $241 / $4175` | 59.9 / 41.6 / 65.3 | 8.38 / 28.8 / 12.01 | 1.24 / 1.51 / 1.35 | FAIL (OO20) |
| `B1_FeeBE_at_1.5R` | Tr20 / OO20 / Cd20 | 2001 / 419 / 2010 | 41.2 / 43.9 / 43.1 | 1.31 / 1.74 / 1.40 | `+268.2 / +128.4 / +344.2` | `$1338 / $362 / $2641` | 61.5 / 47.2 / 73.0 | 7.33 / 88.7 / 7.90 | 1.24 / 1.63 / 1.34 | FAIL (Cd20) |
| `B2_FeeBE_at_2.0R` | Tr20 / OO20 / Cd20 | 1997 / 419 / 2008 | 40.5 / 42.7 / 41.7 | 1.31 / 1.73 / 1.41 | `+272.1 / +127.6 / +352.2` | `$1438 / $358 / $2897` | 59.4 / 47.3 / 69.8 | 8.03 / 85.3 / 8.79 | 1.24 / 1.62 / 1.34 | NÖTR |
| `B3_Partial30_at_2.0R_BE` | Tr20 / OO20 / Cd20 | 1997 / 419 / 2008 | 40.5 / 42.7 / 41.7 | 1.26 / 1.59 / 1.35 | `+228.8 / +102.8 / +305.5` | `$968 / $294 / $1897` | 58.1 / 44.8 / 68.3 | 5.94 / 49.6 / 6.70 | 1.19 / 1.49 / 1.29 | FAIL |
| `B4_Partial50_at_2.0R_BE` | Tr20 / OO20 / Cd20 | 1997 / 419 / 2008 | 40.5 / 42.7 / 41.7 | 1.23 / 1.49 / 1.32 | `+199.9 / +86.2 / +274.4` | `$730 / $254 / $1404` | 57.5 / 43.0 / 67.4 | 4.69 / 33.2 / 5.46 | 1.16 / 1.40 / 1.26 | **FAIL (AĞIR)** |
| `B5_Partial30_at_2.5R_NoBE` | Tr20 / OO20 / Cd20 | 1997 / 419 / 2008 | 40.5 / 42.7 / 41.6 | 1.28 / 1.58 / 1.37 | `+240.1 / +102.1 / +318.9` | `$1058 / $284 / $2303` | 58.7 / 46.2 / 68.2 | 6.33 / 43.3 / 7.69 | 1.20 / 1.48 / 1.31 | FAIL |
| `D1_SameDirCap_4` | Tr20 / OO20 / Cd20 | 1997 / 419 / 2008 | 40.5 / 42.7 / 41.6 | 1.31 / 1.73 / 1.41 | `+272.1 / +127.6 / +351.9` | `$575 / $217 / $507` | **34.6 / 36.3 / 51.8** | 6.24 / 23.8 / 3.05 | 1.24 / 1.62 / 1.34 | FAIL (kâr düştü) |
| `D2_SameDirCap_5` | Tr20 / OO20 / Cd20 | 1997 / 419 / 2008 | 40.5 / 42.7 / 41.6 | 1.31 / 1.73 / 1.41 | `+272.1 / +127.6 / +351.9` | `$706 / $204 / $627` | 38.5 / 40.2 / 59.7 | 6.80 / 17.5 / 3.22 | 1.24 / 1.62 / 1.34 | FAIL (kâr düştü) |

---

## 3. Eleştirel Analiz & Reddedilen Fikirler

1. **RC Hawk 1.9 tarzı "TP1'de %50 kâr al + maliyete stop at (`B4`)" KESİN REDDEDİLDİ:** 3 kümenin tamamında PF, Net R, 6bp dayanıklılığı ve bileşik kasa dramatik düştü (`Cd20` `$2,894 → $1,404`, `OO20` Net R `-%32`). Trend takipçisi sistemlerde sağ kuyruğu (fat-tail) erken kesmek sistemin ana motorunu öldürüyor.
2. **Erken BE (`B1_FeeBE_at_1.5R`) REDDEDİLDİ:** `OO20`'de küçük (+0.8R) katkı verse de `Tr20` ve `Cd20`'de normal geri çekilmelerde trendden erken atarak DD'yi `%69.9 → %73.0` artırdı.
3. **Sert Aynı-Yön Kesimi (`D1`/`D2`) tek başına yeterli değil:** DD'yi `-11p` ile `-25p` arası sert düşürmesi çok değerli, ancak `RankVOL` önceliği olmadan sert kesim yaptığı için bileşik getiriyi fazla törpüledi.

---

## 4. `Janitor v3.0` İçin Somut Öneriler (Diğer Modellere Paslanan Açık Sorular)

1. **[P0 — Kulvar D (Dinamik Aynı-Yön Risk Azaltma / Drawdown Throttle)]:** Sert 4-slot kesmek yerine, aynı yönde açık işlem sayısı arttıkça **azalan risk** (ör. 1–3. işlem `%1.5`, 4–6. işlem `%1.0`, 7+. işlem `%0.5`) veya **DD > %15 iken risk yarılaması** test edilmeli — hedef: `Cd20 DD < %35` iken `Eq100` ve `Calmar`'ı bazın üstüne çıkarmak!
2. **[P1 — Kulvar A (Hassas Komisyon/Stop Eşiği)]:** `A1_MinStop_1.2pct` `Cd20` kasasını `%57` (`$2,894 → $4,555`) uçurdu ama `OO20`'de 11 majörü kesti. `min_stop_pct = 0.8% / 0.9% / 1.0%` veya sadece `XAUT/PAXG` altın-peg bloklaması + `fee_to_risk <= %10` test edilmeli.
3. **[P1 — Kulvar C & E (Walk-Forward Rejim / Yeni Alfa Motoru `S4`)]:** Opus 5.5 ve GPT'nin kendi özgün bakış açılarıyla (örn. göreceli güç / cross-sectional momentum, 4H `S3` hibrit entegrasyonu, volatilite sıkışma-genişleme, dinamik trail veya nedensel walk-forward coin skoru) 5 terfi kapısını geçen yeni bir motor/yükseltme önermesi bekleniyor.

---

## 5. Tek Cümlelik Nihai Karar

`Janitor S1 v2.1` mevcut haliyle RC Hawk V4.0 ve kısmi TP/BE (`B3–B5`) varyantlarından açık ara üstün; `v3.0`'daki en büyük sıçrama **kısmi TP eklemek değil**, **aynı-yön beta DD'sini dinamik risk ölçekleme ile kırmak (Kulvar D)**, **dar-stop komisyon tuzağını hassas filtrelemek (Kulvar A)** ve **korelasyonsuz ikinci bir alfa / rejim katmanı (Kulvar C/E)** bulmak olacaktır.
