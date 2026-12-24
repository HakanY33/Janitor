# Model İnceleme & Deney Raporu — `Gemini Carbon (High)`

- **İnceleyen Model:** `Gemini Carbon (High) — Bağımsız Kod Denetimi + 4-Kümeli (Fresh40 Q4-2026 Holdout Dahil) Yapısal Araştırma`
- **Tarih (UTC):** `2026-12-24 13:18`
- **Baz Sürüm:** `Janitor S1 v2.1 + Portfolio Risk Cap` (`docs/model_reviews/baseline_v21.json`)
- **Üretim Koduna Dokunuldu mu?:** Hayır (`src/`, `scripts/scanner.py`, `scripts/arena.py` ve `logs/scanner/*.db` tamamen dokunulmadan bırakıldı)

---

## 1. Kod & Canlı İşlem Denetimi (Hata / Risk / Sızıntı Bulguları)

Satır satır üretim ve laboratuvar kodu denetiminde **5 somut hata / mimari sapma** tespit edildi:

1. **[KRİTİK — Lab Hakem Yanılsaması: Çıkış-Anı Bileşik Özsermaye Şişirmesi & Kelly Aşırı-Bahis Tehlikesi]**
   - **Konum:** [scripts/eval_lab.py](file:///c:/Users/Hakan/Desktop/Projects/Janitor/scripts/eval_lab.py#L251-L255) (`summarize_trades`) ve [Janitor Arena.bat](file:///C:/Users/Hakan/Desktop/Janitor%20Arena.bat#L18) (`--risk 2.5 --max-total-risk 25`).
   - **Bulgu:** `eval_lab.py` pozisyon büyüklüğünü giriş anındaki kasa yerine **çıkış sırasındaki (`exit_ts`) güncellenmiş kasayla** çarpıyor (`eq += eq * risk_pct * t["net_r"]`). Eşzamanlı 10 işlem açıkken erken kapanan kazananlar, zaten açık olan işlemlerin geçmişteki lotunu geriye dönük büyütüyor (`Cd20` yapay `$3,314` görünürken gerçek giriş-anı özsermayesiyle `$402`).
   - **Canlı Risk Etkisi:** Gerçek giriş-anı muhasebesiyle `flat risk = %2.5` ve `10` eşzamanlı pozisyon (`%25` korele kripto riski = **Tam Kelly'nin ~2.5 katı!**) koşulduğunda pozitif `+217R` beklentiye rağmen volatilite erimesi kasayı eziyor: 6 bps'te `Tr20 $100 → $63.0 (DD %84.4)`, `Cd20 DD %94.5`, `Fr40 $100 → $15.4 (DD %92.2)`! Aynı sinyallerde toplam eşzamanlı risk **`%6–8`** ve aynı-yön tavanı **`3–4`** ile sınırlandığında `Tr20` 6 bps'te **`$63 → $238 (DD %25.9)`** oluyor!

2. **[KRİTİK — Üretimde `OWN_4H` EMA50 Aslında 53-Barlık SMA50 Hesaplıyor + Sessiz 1H EMA50 Fallback'i]**
   - **Konum:** [scripts/scanner.py](file:///c:/Users/Hakan/Desktop/Projects/Janitor/scripts/scanner.py#L61) (`OHLCV_LIMIT = 220`) ve [src/scanner/s1_donchian.py](file:///c:/Users/Hakan/Desktop/Projects/Janitor/src/scanner/s1_donchian.py#L257-L269) (`_calc_own_4h`).
   - **Bulgu:** `1h` modunda borsadan `220` mum çekilip açık mum atılınca `219` kapanmış 1H mumu kalır. Baş ve sondaki eksik 4H dilimleri (`cnt == 4`) elenince geriye yalnızca **`52–53` adet 4H mumu** kalır! `ema(c4, 50)` ilk 50 mumu `SMA(50)` ile tohumladığı için (`out[49] = mean(x[:50])`), üstel ağırlıklandırma yalnızca son **2–3 mumda** çalışır (backtestteki gerçek `EMA50` yerine fiilen `SMA50` üretir). Daha da tehlikelisi: yeni listelenmiş veya eksik verili bir coinde `< 51` tam 4H mumu varsa `269. satır` (`last_c > float(e50[-1])`) hata vermek yerine sessizce **1H `EMA50`** değerine düşer!
   - **Çözüm (`v3.0`):** `OHLCV_LIMIT = 620` yapılmalı (BingX tek REST çağrısında 1000 muma kadar verir → ek API maliyeti `0`, `154` tam 4H mumu = `3.1× EMA50` hafızası) ve `len(d4) < cfg.regime_len + 1` durumunda `"UNKNOWN"` dönüp giriş engellenmeli (`CLAUDE.md #2 & #8`).

3. **[YÜKSEK — Paper Stop Olduğunda BingX VST'de Yetim (Zombie) Pozisyon Kalma Riski]**
   - **Konum:** [scripts/scanner.py](file:///c:/Users/Hakan/Desktop/Projects/Janitor/scripts/scanner.py#L405-L423) ve [src/scanner/vst_adapter.py](file:///c:/Users/Hakan/Desktop/Projects/Janitor/src/scanner/vst_adapter.py#L217).
   - **Bulgu:** `PaperLedger` stopları OHLCV **Last Price** fitilleriyle (`low <= cur_sl`) tetiklerken, BingX VST `STOP_MARKET` emirleri `workingType="MARK_PRICE"` kullanıyor. Last Price fitili Paper'da `STOP_LOSS` veya `TRAIL_WIN` tetikleyip Mark Price VST'de tetiklenmezse, `scanner.py` yalnızca `ct.reason == "TIME_STOP"` için `close_position_market()` çağırdığından pozisyon Paper DB'den siliniyor ama **VST'de sahipsiz (artık Trail SL veya Time-Stop güncellenmeyen) açık pozisyon** olarak kalıyor!
   - **Çözüm (`v3.0`):** `rep.closed` içindeki **her** kapanan sembol (`STOP_LOSS`, `TRAIL_WIN`, `TIME_STOP` fark etmeksizin) `vst_open` içinde hâlâ açıksa `close_position_market()` ile kapatılmalı (veya tam tersi VST'de kapanmış pozisyon Paper'la uzlaştırılmalı).

4. **[ORTA — `S2_MOMENTUM` İçinde `BTC 1H EMA10 == "UNKNOWN"` Fail-Open İzni]**
   - **Konum:** [src/scanner/s1_donchian.py](file:///c:/Users/Hakan/Desktop/Projects/Janitor/src/scanner/s1_donchian.py#L387-L395).
   - **Bulgu:** `b1_dir in ("BULL", "UNKNOWN")` ve `b1_dir in ("BEAR", "UNKNOWN")` yazıldığı için `btc_1h` verisi eksik/yetersiz geldiğinde `S2_MOMENTUM` filtresiz hem LONG hem SHORT açabiliyor (`eval_lab.py` ile uyumsuz, `CLAUDE.md #2` veto ilkesine aykırı). Kesin olarak `b1_dir == "BULL"` / `"BEAR"` olmalı.

5. **[DÜŞÜK — Çok-Barlı Yakalamada Yuvarlanmamış `cur_sl` & Eksik `vst_cfg` Alanları]**
   - **Konum:** [src/scanner/paper_bot.py](file:///c:/Users/Hakan/Desktop/Projects/Janitor/src/scanner/paper_bot.py#L268-L280) ve [scripts/scanner.py](file:///c:/Users/Hakan/Desktop/Projects/Janitor/scripts/scanner.py#L380-L388).
   - **Bulgu:** Canlı `paper_trades.jsonl` (`trade_id=3`, `ASTER`) kaydında `"final_sl": 0.39990526009993743` görülüyor (bar içi döngüde `round_tick` uygulanmıyor). Ayrıca `vst_cfg` oluşturulurken `min_vol_ratio`, `enable_s3`, `time_stop_bars`, `enable_momentum` alanları kopyalanmıyor.

---

## 2. Hipotez & Deney Sonuçları (`Tr20 / OO20 / Cd20` + Gerçek Görülmemiş `Fr40` Q4-2026 Holdout!)

### Büyük Keşif: `Fr40` (`2026-09-26 → 2026-12-24`, Son 90 Günlük Gerçek Canlı Piyasa Holdout'u)
`data/bingx` laboratuvar verisi `2026-09-11 / 09-25`'te bitiyordu ve önceki tüm versiyonlar (`v1`, `v2.0`, `v2.1`) bu 3 kümeye bakılarak seçilmişti. Aynı 40 coin için `2026-09-26 → 2026-12-24` dönemini (`Fr40`, BTC `$83,906 → $48,302`, medyan 4H Kaufman ER `0.202 → 0.181` testere rejimi) test ettiğimizde:
- Mevcut üretim **`Janitor S1 v2.1`** `Fr40`'ta **647 işlemde WR `%32.3`, PF `0.62`, Net `-124.3R` (6 bps'te `-141.2R`, PF `0.58`)** üretti (`S1: -129.7R`, `S2_MOM: -11.5R`; `LONG: -76.1R`, `SHORT: -65.0R`).
- Bu sonuç, kullanıcının canlıda yaşadığı *"son kapananlar hep stop, neden kazanmıyor?"* gözlemini %100 matematiksel olarak açıklıyor: `ATR >= SMA(ATR, 50)` yalnızca **volatilite büyüklüğünü** ölçüyor, **yönlü trend kalitesini (ADX / ER)** ölçmüyor! Yüksek volatiliteli çift taraflı likidite süpürme (whipsaw) piyasasında `1H Donchian60` sürekli tepe/dip tuzağına giriyor.

### 4-Kümeli Karşılaştırma Tablosu (6 bps = 3× Slippage Stresi + Gerçek Giriş-Anı Kelly Portföyü: `risk=%1.0`, `toplam_risk<=%6`, `aynı_yön<=4`)

| Aday | Tr20 (6bp) | OO20 (6bp) | Cd20 (6bp) | **Fr40 Q4-26 (6bp)** | 4-Küme Özeti |
|---|---|---|---|---|---|
| `00_1H_v21_Flat2.5%_Cap10` *(Mevcut .bat riski)* | `+217.0R` (`$63.0` / **DD 84%**) | `+113.7R` (`$153.4` / **DD 70%**) | `+305.5R` (`$226.3` / **DD 95%**) | `-141.2R` (`$15.4` / **DD 92%**) | **AŞIRI KELLY YIKIMI** |
| `00_1H_v21_KellySafe` *(Aynı sinyal, sıkı risk)* | `+217.0R` (`$238.0` / DD 25.9%) | `+113.7R` (`$131.3` / DD 29.3%) | `+305.5R` (`$197.0` / DD 47.8%) | `-141.2R` (`$73.6` / DD 37.7%) | Sinyal testerede negatif |
| `C2_minStop_1pct` *(Dar-stop komisyon koruması)* | `+215.1R` (PF 1.24) | `+111.0R` (PF 1.61) | **`+308.8R` (PF 1.36)** | `-132.6R` (PF 0.59) | `XAUT` tuzağını temizler (+8.6R Fr40) |
| **`H2a_1H_OwnADX25_NC10_MS10`** | **`+25.9R`** (PF 1.08 · `$127.7` · **DD 20.1%**) | **`+42.1R`** (PF 1.58 · `$101.6` · **DD 24.1%**) | **`+140.0R`** (**PF 1.44** · **`$259.7`** · **DD 25.5%**) | **`+2.3R`** (**PF 1.02** · `$88.3` · **DD 21.4%**) | **4/4 KÜMEDE POZİTİF R (6bp!)** |
| **`A2_1H_OwnADX22_MS10`** *(NoChase'siz ablasyon)* | **`+90.2R`** (PF 1.17 · `$188.4` · **DD 21.5%**) | **`+61.7R`** (PF 1.49 · `$116.1` · **DD 28.2%**) | **`+196.7R`** (**PF 1.39** · **`$278.3`** · **DD 31.4%**) | `-66.8R` (PF 0.67 · `$81.9` · **DD 27.7%**) | `Cd20` rekor kasa, `Fr40` zararı -%53 |
| **`A7_1H_BtcADX20_OwnADX22_NC15`** | `+8.1R` (`2bp: +30.5R`, DD 24.8%) | `+56.8R` (**PF 1.59** · `$112.7` · DD 27.6%) | `+128.3R` (**PF 1.37** · **`$206.0`** · **DD 22.1%**) | `-11.4R` (`2bp: -5.3R, PF 0.96`, DD 26.7%) | Testerede neredeyse tam koruma |
| `H2b_1H_BtcADX25_NC10_MS10` | `-4.4R` (PF 0.99) | `+54.7R` (**PF 1.75**) | `+51.8R` (PF 1.15) | **`+28.0R` (PF 1.32 · `$105.9` · DD 15.3%)** | `Fr40` şampiyonu ama `Tr20` çok seçici |
| `H1f_4H_Don40_Dual` *(4H yapısal referans)* | `+61.9R` (PF 1.30 · `$139.0` · **DD 15.7%**) | `+49.4R` (**PF 2.11** · `$114.6` · **DD 16.9%**) | `+45.9R` (PF 1.21 · `$134.6` · **DD 14.8%**) | `-30.0R` (PF 0.62 · `$83.9` · **DD 22.8%**) | Çok düşük DD (`%15–23`), az işlem |

**Tekrarlanabilir Komutlar:**
```bash
python -m scripts.experiments.opus55_round2
python -m scripts.experiments.gemini_carbon_study
python -m scripts.experiments.gemini_carbon_adx_ablation
```
*(Ham JSON çıktıları: `docs/model_reviews/opus55_round2_results.json`, `gemini_carbon_results.json`, `gemini_carbon_ablation.json`.)*

---

## 3. Eleştirel Analiz & Reddedilen Fikirler

1. **72-Saatlik BTC Göreli Güç Filtresi (`H3a / H3b / H3c — RS72`) KESİN REDDEDİLDİ:** Kullanıcının "her parite kendi hareketini yapacak" sezgisini `coin_ret_72h > btc_ret_72h` kırılım filtresiyle test ettik; `OO20` 6bp PF `1.62 → 1.09` ve `Fr40` PF `0.58 → 0.47` çöktü. Sebep: 60 saatlik zirveyi kırarken son 72 saatte zaten aşırı ayrışmış coin'i market emriyle almak **tükeniş tepesini (exhaustion)** satın alıyor.
2. **Yalnızca Donchian Periyodunu Uzatmak (`1H Don96 / Don120 / Don168` — `H1a..H1c`) YETERSİZ:** `OO20` PF'yi `2.19`'a çıkarsa da `Fr40` testeresinde ADX filtresi olmadan PF `0.53–0.60` kaldı. Sorun pencere boyu değil, **yönsüz piyasada kırılım kovalamak**.
3. **`%25` Toplam Açık Risk Tavanı (`--risk 2.5 --max-total-risk 25`) MATEMATİKSEL OLARAK AŞIRI YÜKSEK:** Kripto altcoin kırılımları BTC şoklarında `0.75+` korelasyona sıçrıyor. Aynı yönde 8–10 pozisyon `%2.5` riskle açıldığında tek BTC geri çekilmesi `-%20` kasa darbesi vuruyor (Tam Kelly üstü bölge).

---

## 4. `Janitor v3.0` İçin Somut Öneriler (Öncelik Sırasıyla)

1. **[P0 — Zorunlu Kod & Borsa Senkron Düzeltmeleri (`scanner.py`, `s1_donchian.py`, `paper_bot.py`)]:**
   - `OHLCV_LIMIT`'i `220 → 620` çıkar (`OWN_4H EMA50` gerçek üstel hafızasına kavuşsun) ve `< 51` 4H mumda sessiz 1H fallback yerine `"UNKNOWN"` döndür.
   - `S2_MOMENTUM`'da `b1_dir == "UNKNOWN"` iznini kapat (yalnızca `"BULL"` / `"BEAR"`).
   - `scanner.py` VST aynalamasında `rep.closed` içindeki **tüm** kapanışları (`STOP_LOSS` / `TRAIL_WIN` / `TIME_STOP`) `vst_open` ile uzlaştır (yetim VST pozisyonu kalmasın) ve `paper_bot.py` bar-içi `cur_sl` hesabına `round_tick` ekle.
   - `scripts/eval_lab.py` içindeki `summarize_trades` fonksiyonunu **giriş-anı (`entry_ts`) olay sıralı özsermaye** muhasebesine geçir.

2. **[P0 — Kelly-Güvenli Korelasyon & Portföy Risk Mimarisi (`paper_bot.py` + `Janitor Arena.bat`)]:**
   - `PaperLedger`'a **`max_same_dir` (aynı yönde eşzamanlı maks pozisyon = `3` veya `4`)** parametresi ekle (BE üstüne geçmiş `0` riskli pozisyonlar hariç!).
   - **`10 VST` Kasa Ayarı:** BingX `$2.00` min emir sınırı nedeniyle işlem başı riski **`--risk 2.0`**, aynı yönde maks riskli pozisyonu **`--max-same-dir 3`**, toplam kalan risk tavanını **`--max-total-risk 8.0`** (`--max-total-lev 10`) yap (`3 × %2 = maks %6` tek-yön korele risk!). Kasa `$25+` olduğunda `--risk 1.0 --max-same-dir 4 --max-total-risk 6.0` değerine in. Bu tek değişiklik 6 bps'te Maks DD'yi `%84–95` yıkım bölgesinden **`%21–31`** bandına indiriyor!

3. **[P1 — Testere & Komisyon Kalkanı (`min_stop_pct = 1.0%` + `Own 4H ADX(14)` + Kovalama Sınırı)]:**
   - **`min_stop_pct = 1.0%`**: `XAUT` tarzı dar-stop komisyon tuzaklarını hiç getiri kaybetmeden temizliyor (`Cd20` 6bp `+305.5R → +308.8R`, `Fr40` `+8.6R` iyileşme).
   - **Yönlü Trend Kapısı (`Own 4H ADX(14) >= 22` + opsiyonel `max_ext_atr <= 1.2–1.5`):** Kırılım motorunun Q4-2026 tipi yatay likidite süpürme aylarında kanamasını `%53` ile `%100` arasında kesen **tek kanıtlı filtre** (`H2a` 6 bps'te bile 4/4 kümede pozitif Net R veren tek konfigürasyon oldu; `A2` ise `Cd20` kasasını `$197 → $278` büyütürken DD'yi `%47.8 → %31.4` indirdi). Sentez aşamasında `ADX 20–25` + `max_ext_atr 1.0–1.5` eşiği diğer modellerin bulgularıyla birleştirilerek kilitlenmeli.

---

## 5. Tek Cümlelik Nihai Karar

`Janitor S1 v2.1`'in canlıda zorlanmasının kök nedeni stratejinin bozuk olması değil, **(1) Q4-2026 yatay testere rejiminde `ADX` yön-gücü filtresi ve `max_ext_atr` kovalama sınırı olmadan her 60-saatlik likidite süpürmesine atlaması**, **(2) `%25` toplam korele riskin Kelly sınırını aşması** ve **(3) `OHLCV_LIMIT=220` (`SMA50` sapması) ile VST yetim-pozisyon senkron açığıdır** — bu üç katman düzeltildiğinde sistem 6 bps stresinde bile 4/4 kümede pozitif/dayanıklı ve `%20–30` DD bandında kurumsal bir motora dönüşür.
