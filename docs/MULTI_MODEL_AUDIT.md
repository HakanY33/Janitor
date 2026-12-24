# JANITOR v3.0 — Çoklu Model Kantitatif Denetim & Geliştirme Dosyası (Multi-Model Quant Lab)

> **Bu dosya ne işe yarar?**
> Antigravity içinde farklı yapay zeka modelleri (**Claude Opus 5.5, GPT-5.x, Gemini** vb.) arasında geçiş yaparak Janitor'u birbirinden bağımsız, kör ve kanıta dayalı biçimde denetlemek, yeni strateji/risk/çıkış deneyleri koşmak ve bulguları tek bir standartta toplamak için ortak protokoldür.
> Tüm incelemeler `docs/model_reviews/` klasöründe toplanır; ardından Baş Hakem (sentezleyici ajan) tüm önerileri kafa kafaya yarıştırıp yalnızca 5 kapıyı geçenleri `Janitor v3.0` olarak üretime alır.

---

## 0. Diğer Modellere Verilecek Hazır Prompt (Kullanıcı İçin Kopyala-Yapıştır)

Modeli değiştirdikten sonra şu promptu göndermen yeterli:

```text
CLAUDE.md ve docs/MULTI_MODEL_AUDIT.md dosyalarını oku.
Janitor'un mevcut kodunu (src/scanner/, scripts/scanner.py, scripts/arena.py), canlı işlem geçmişini (logs/scanner/paper_trades.jsonl, arena_summary.json) ve docs/model_reviews/ klasöründeki mevcut incelemeleri kendi bağımsız gözünle denetle.
Ardından kendi özgün hipotezlerini scripts/eval_lab.py (40 BingX coini: Train20 / OOS20 / Cold20 + 2bp & 6bp 3x slippage) üzerinde sıfır look-ahead ile test et.
Üretim koduna (src/, scripts/scanner.py, scripts/arena.py) ve canlı veritabanlarına (logs/scanner/*.db) DOKUNMA.
Tüm bulgularını, kod denetimini, tekrarlanabilir deney tablolarını ve Janitor v3.0 önerilerini docs/model_reviews/TEMPLATE.md formatında docs/model_reviews/<kendi_model_adin>_review.md olarak kaydet.
```

---

## 1. İnceleyen Model İçin Kesin Kurallar

1. **Üretim kodunu ve canlı DB'yi değiştirme:** `src/`, `scripts/scanner.py`, `scripts/arena.py`, `logs/scanner/*.db` dosyalarına **dokunma** (canlı BingX VST Demo botu bu dosyalarla çalışıyor). Yeni deney scriptlerini `scripts/experiments/` altına yazabilirsin.
2. **Sıfır look-ahead (`CLAUDE.md #3`):** Yalnızca kapanmış mumlar; üst zaman dilimi göstergeleri mutlaka `scripts/eval_lab.py` içindeki `align_regime()` ile `ref_close <= bar_close` şeklinde hizalanmalıdır.
3. **Gerçekçi sürtünme (`CLAUDE.md #2`):** Tüm deneyler `scripts/eval_lab.py` üzerinden **%100 taker komisyonu + gerçek BingX fonlaması + gap-fill stop + 2 bps ve 6 bps (3×) slippage** ile koşulmalıdır. Aynı mumda SL/TP çakışması her zaman **SL** olarak çözülür.
4. **Sadece kanıt konuşur:** *"Bence RSI eklesek iyi olur"* gibi testsiz spekülasyon yazma — her fikri `eval_lab.py` üzerinde koş, baz değerle (`docs/model_reviews/baseline_v21.json`) yan yana koy, başarısız olduysa da dürüstçe raporla.
5. **Çıktı yeri:** `docs/model_reviews/TEMPLATE.md` şablonuna uyarak `docs/model_reviews/<model_slug>_review.md` dosyasını oluştur.

---

## 2. Mevcut Sistem Haritası (`Janitor S1 v2.1 + Portfolio Risk Cap`)

- **Motor ([src/scanner/s1_donchian.py](file:///c:/Users/Hakan/Desktop/Projects/Janitor/src/scanner/s1_donchian.py)):**
  - `S1_BREAKOUT` (1H): `Donchian60` kırılımı + `ATR(14) >= SMA(ATR, 50)` + `Vol >= 1.2× SMA(Vol, 20)` + `DUAL_4H` (`BTC 4H EMA50` ve `Coin 4H EMA50` aynı yön). İlk SL `2.5×ATR`, dinamik çıkış `3.5×ATR` Chandelier Trail, ölü işlem kesici `24 saat` (`< +0.5R` ise kapat). `S3` 1H'de kapalı.
  - `S2_MOMENTUM` (1H): V-dönüş yakalayıcı — `Vol >= 3.5× SMA20`, `Body >= 1.5× ATR`, mumun üst/alt `%25`'inde kapanış, `20-bar` kırılımı, `BTC 1H EMA10` uyumu (yavaş 4H EMA'yı bypass eder).
  - Sıralama: Eşzamanlı sinyaller `RankVOL` (`vol_ratio` yüksekten düşüğe) ile önceliklendirilir.
- **Paper Defter & Portföy Risk Sigortası ([src/scanner/paper_bot.py](file:///c:/Users/Hakan/Desktop/Projects/Janitor/src/scanner/paper_bot.py)):**
  - Sabit 4-slot kaldırıldı. Yerine `--max-total-risk 25` (açık pozisyonların güncel SL'e göre **kalan risk** toplamı `<= %25`; Trail SL maliyeti/BE'yi geçince pozisyon **`$0` risk** sayılır!), `--max-total-lev 15` (toplam kontrat/kasa `<= 15×`), `--max-pos 12` güvenlik tavanı.
- **BingX VST Sandbox Adaptörü ([src/scanner/vst_adapter.py](file:///c:/Users/Hakan/Desktop/Projects/Janitor/src/scanner/vst_adapter.py)):**
  - `open-api-vst.bingx.com` üçlü kilitli (gerçek para yasak), Hedge Mode, `Cross + FullX` (`--full-lev`, `risk $` sabit), her döngüde `sync_stop_loss()` ile tekil SL doğrulaması, `TIME_STOP` piyasa kapanışı.
- **Canlı Çalıştırıcılar:** [scripts/scanner.py](file:///c:/Users/Hakan/Desktop/Projects/Janitor/scripts/scanner.py) ve [scripts/arena.py](file:///c:/Users/Hakan/Desktop/Projects/Janitor/scripts/arena.py) (`1H Janitor` vs `15m RC Hawk V4.0`).

---

## 3. Resmi Baz Performansı (`Janitor S1 v2.1` — `scripts/eval_lab.py`)

`python -m scripts.eval_lab --baseline` çıktısı (`risk_pct=1.5%`, `max_conc=10`, %100 taker + gerçek fonlama + gap-fill):

| Sürtünme | Küme | N (Gün/20) | WR% | PF | Net R (L / S) | `$100 →` | Maks DD | Calmar | Maliyet Yükü | CI95 |
|---|---|---:|---:|---:|---|---:|---:|---:|---:|---|
| **2 bps** | **Tr20** | 1997 (3.60/d) | 40.5% | **1.31** | `+272.1R` (+82.8 / +189.3) | `$1,415.2` | 58.9% | 8.01 | 28.1% | `[+138.4, +412.7]` |
| **2 bps** | **OO20** | 419 (3.35/d) | 42.7% | **1.73** | `+127.6R` (+137.2 / -9.6) | `$364.9` | 47.3% | 90.43 | 16.0% | `[+46.5, +220.3]` |
| **2 bps** | **Cd20** | 2008 (3.21/d) | 41.6% | **1.41** | `+351.9R` (+119.2 / +232.7) | `$3,314.4` | 69.8% | 9.64 | 20.9% | `[+219.4, +483.1]` |
| **6 bps (3×)** | **Tr20** | 1997 (3.60/d) | 39.4% | **1.24** | `+217.0R` (+54.0 / +163.1) | `$711.1` | 62.1% | 4.24 | 42.6% | `[+83.9, +358.1]` |
| **6 bps (3×)** | **OO20** | 419 (3.35/d) | 41.5% | **1.62** | `+113.7R` (+130.3 / -16.5) | `$301.2` | 51.3% | 46.78 | 25.1% | `[+32.8, +205.6]` |
| **6 bps (3×)** | **Cd20** | 2008 (3.21/d) | 41.1% | **1.34** | `+305.5R` (+95.9 / +209.6) | `$1,828.3` | 74.7% | 5.97 | 31.3% | `[+173.3, +436.8]` |

**5 Terfi Kapısı (`check_promotion_gate`):**
1. **G1:** 2 bps'te `Tr20`, `OO20`, `Cd20` üçünde de `CI95_low > 0`.
2. **G2:** 6 bps (3× slippage) stresinde `OO20` ve `Cd20` PF `>= 1.30`.
3. **G3:** `Tr20 + Cd20` toplamında hem `LONG` hem `SHORT` net pozitif.
4. **G4:** `OO20` VE `Cd20`'de mevcut bazın üstüne çık (daha iyi Calmar veya >=%90 Net R ile daha yüksek PF veya daha düşük/eşit DD ile daha yüksek Net R).
5. **G5:** Sıfır look-ahead (tam nedensellik doğrulaması).

---

## 4. Canlı Arena Bulguları (`2026-12-23` – `2026-12-24`) & RC Hawk 1.9 Analizi

### Canlı Gözlem (`logs/scanner/arena_summary.json` & `paper_trades.jsonl`):
- **Durum (`2026-12-24 11:45 UTC`):** Janitor Paper MTM `$9.32` (`-6.76%`, 8 açık, kalan risk sadece `$0.89` = `%11.2` kasa), **BingX VST Demo MTM `9.80 VST`** (`+$1.49` açık kâr, 7/8 açık işlem kârda: `ZIL +$0.59` ve Trail SL girişin üstünde `+2.58R` kilitli, `JTO +$0.38` BE+ kilitli, `VIRTUAL +$0.39`). **RC Hawk V4.0:** MTM `$8.42` (`-15.82%`, DD `%23.53`).
- **Yakalanan Canlı Zayıflıklar:**
  1. **`XAUT` Dar Stop Komisyon Tuzağı:** `XAUT/USDT` (`S2_MOMENTUM` SHORT) sadece `%0.85` stop mesafesiyle `5×` kontrat tavanına çarptı; tek işlemde gidiş-dönüş komisyon `$0.0476` (`risk_usd`'nin **`%11.7`'si!**) keserek `-1.00R` brütü `-1.135R` nete çekti.
  2. **Tek Yön Kümeleşmesi (Beta Yığılması):** Açık 8/8 işlemin tamamı `LONG`. Yukarıdaki `eval_lab.py` bazında da `max_conc=10` iken `Cd20 DD %69.9` çıkıyor — çünkü BTC sahte kırılımında 8–10 altcoin aynı anda stop oluyor!
  3. **Paper vs VST Küçük Senkron Farkı:** Paper `$9.32` iken VST `9.80 VST` (daha olumlu gerçek doluş + `ASTER`/`JASMY` farklı saatlerde açılıp kapanması); `paper_bot.py` ile `vst_adapter.py` arasındaki giriş/SL hizalaması denetlenmeye değer.

### RC Hawk 1.9 Sürüm Notlarına Bilimsel Bakış:
Rakip notu: *"15dk 500 coin hacim seçimi · 8 strateji ile 6 aylık geçmiş test · stopa göre marj · TP1 (fee+funding hesabı yapıp %50 kâr + BE) · TP2 (sonraki 2 zararı R ile karşılayan grafik hedefi) · %88 WR, günlük %21 kasa büyümesi."*
- **Zaten yaptığımız:** Stop uzaklığına göre `Decimal` risk boyutlandırma + hacim filtreleme (`RankVOL`).
- **1. Turda Çürütülen (Gemini Round 1):** `TP1 %50 kısmi + BE` (`B4_Partial50_at_2.0R_BE`) Janitor'da `OO20` Net R'yi `%32` budadı (`+127.6R → +86.2R`), `Cd20` kasasını yarıya indirdi (`$2,894 → $1,404`)!
- **Aşırı Uyum / İstatistiksel Uyarı:** *"6 aylık veride 8 stratejiyi test edip seçmek"* aynı pencerede ölçülürse klasik **in-sample seçim yanlılığıdır**; %88 WR + %21/gün bileşik büyüme gerçek kripto piyasasında kalıcı değildir (genellikle dar TP1 veya kısa boğa penceresi yanılmasıdır).
- **Test Edilmeye Değer Özgün Fikirler:** *Katı out-of-sample (nedensel kayan pencere)* ile coin/rejim başına strateji yönlendirme (Track C) ve BTC göreli güç / korelasyon kontrolü (Track D/E).

---

## 5. Zaten Çürütülen Fikirler Mezarlığı (Tekrar Deneme!)

| Fikir | Kanıt (40 Coin · 3 Küme) | Neden Elendi? |
|---|---|---|
| `ICT Sniper V4.0 (15m)` | `$100 → $24.6 / $43.1 / $20.4` (`-268 R`) | 15m komisyon + slippage brütü eritiyor |
| `PDH/PDL Sweep (15m)` | `$100 → $0.0` (3/3 küme, `-2,984 R`) | Filtreli hali bile PF `0.54–0.83` |
| `S3 Funding Squeeze (1H)` | Cold20 PF `0.66` (`-17.3 R`), canlı 3/3 stop | Yalnızca 4H'de kârlı (`PF 1.91–3.56`) |
| `30m Donchian` / `1H Squeeze` | 6bp OOS PF `0.98` / `0.56` | Gürültü + maliyet erimesi |
| `Sabit TP 4R/5R/6R` & `Step-Trail` | OOS PF `1.58 → 1.29–1.40`, Net R `-%30..50` | Sağ kuyruk kazananlarını erken kesiyor |
| `TP1 %30–%50 Kısmi + BE` (`1.5R–2.5R`) | `OO20` PF `1.73 → 1.49`, `Cd20` kasa yarıya düştü | Trend takipçisinin fat-tail motorunu boğuyor |
| `LowVol BB+RSI MR (1H)` | Train20 `-94.8 R` (`PF 0.81`) | Trend yapan altcoinlerde bıçak tutma |
| `BTC 4H EMA200 + Coin EMA100` | Tr20 `$264` vs `$511`, Cd20 `$382` vs `$426` | `EMA50/50`'ye göre çok geç dönüyor |

---

## 6. `Janitor v3.0` İçin 6 Yüksek Etkili Araştırma Kulvarı

İnceleyen modeller aşağıdaki 6 kulvardan istediklerini (veya tamamen kendi yeni fikirlerini) `scripts/eval_lab.py` üzerinde deneyebilir:

- **Kulvar A — Akıllı Maliyet / Dar-Stop Filtresi:** `A1_MinStop_1.2pct` `Cd20` kasasını `$2,894 → $4,555` sıçrattı ama `OO20`'de 11 majör işlemi kesti. Daha hassas bir eşik (`min_stop_pct = 0.8–1.0%` veya `fee_to_risk_ratio <= %10` veya `XAUT/PAXG` emtia/altın filtresi) 3/3 kümede kazanır mı?
- **Kulvar B — Dinamik Trail / Volatilite-Adaptif Çıkış:** Sabit `3.5×ATR` yerine kâr arttıkça sıkılaşan sürekli fonksiyon (ör. `+4R` sonrası `2.8×ATR`) veya `ATR(14)` yerine `min(ATR(14), ATR(50))` şok-dayanıklı trail, ya da `S2_MOMENTUM` için `S1`'den farklı optimize edilmiş çıkış (`time_stop`, `trail_mult`).
- **Kulvar C — Katı Nedensel Walk-Forward Rejim / Coin Seçici (Hawk 1.9'un Dürüst Versiyonu):** Son `N` günde (ör. 30–60 gün, sıfır look-ahead) `ADX`, `BTC volatilite rejimi` veya coin'in kendi trend verimliliği (Kaufman Efficiency Ratio / Hurst / göreceli güç) ile yüksek kaliteli coinleri seçmek `OO20` ve `Cd20`'yi iyileştirir mi, yoksa overfitting mi?
- **Kulvar D — Korelasyon / Aynı-Yön Dinamik Risk Ölçekleme (DD Kırıcı!):** `D1_SameDirCap_4` DD'yi `%69.9 → %51.8` ve `%59.4 → %34.6` düşürdü ama sert kesim yüzünden kârı kıstı. Sert kesmek yerine **azalan marjinal risk** (ilk 3 aynı-yön işlem `%1.5`, 4–6. işlem `%1.0`, 7+. işlem `%0.5`) veya **drawdown throttle** (DD > %15 iken riski yarıla) Calmar'ı uçurup DD'yi `< %30` yapar mı?
- **Kulvar E — Korelasyonsuz Yeni Alfa Motoru (`S4`):** Yatay/düşük-volatilite veya yüksek-beta ayrışma dönemlerinde `S1` ve `S2`'yi tamamlayacak (ör. `BTC-nötr göreli güç kırılımı`, `4H S3 Funding Squeeze`'in 1H portföyüne hibrit eklenmesi, `kapanış-içi 30m` giriş zamanlaması) ve 5 terfi kapısını geçen yeni bir motor var mı?
- **Kulvar F — Kod, Güvenlik & Canlı Yürütme Denetimi:** `src/scanner/s1_donchian.py`, `paper_bot.py`, `vst_adapter.py`, `scripts/scanner.py`, `scripts/arena.py` içinde gizli hata, race condition, Paper↔VST kayması, `Decimal`/rounding hatası veya API kenar durumu var mı?
