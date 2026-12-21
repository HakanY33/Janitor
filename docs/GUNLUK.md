# JANITOR — Gelişim & Deney Günlüğü (Gradient Descent Log)

> **Kural:** Her test, hata, iyileştirme ve canlı gözlem buraya kaydedilir. Çalışan bir sistemi
> bozmadan yalnızca veride kanıtlanmış adımlarla (eğitim + OOS + soğuk 20 + maliyet stresi)
> yukarı doğru ilerleriz.

---

## Mevcut Çalışan Taban (Checkpoint: `feat/fast-1h-scanner` · H-HIZ-2)

| Bileşen | Durum | Not |
|---|---|---|
| **Hızlı Strateji (`1H`)** | `S1-1H` (**1H Donchian60 + ATR genişleme + 4H BTC EMA50 + Chandelier 3.5×ATR**) + `S3` | 3 kümede net pozitif (`OOS PF 1.58`, `Soğuk +469.8 R`), **3× slippage'da OOS PF 1.49**; ~4–6 sinyal/gün (20 coin) |
| **Klasik Strateji (`4H`)** | `S1-4H` (4H Donchian40 + ATR genişleme + Chandelier 3.0×ATR) + `S3` | Korundu (`--tf 4h`), masaüstünde ayrı yedek kısayol |
| **Canlı yürütme** | `--watch --paper --vst-demo --tf 1h --all --min-vol 500000` (~140 likit kripto, 10 VST, `%5` risk, maks `5×`, maks 4 poz.) | Yalnızca `open-api-vst.bingx.com` üçlü kilitli; gerçek para kapalı |
| **Bildirim & Pano** | Telegram `@Janitorthetrader_bot` + Masaüstü `Janitor Paper Pano` | RC Hawk tarzı kart + TradingView 1H/4H linki + Lightweight Charts v5 |
| **Testler** | **556/556 geçiyor** | 1H + nedensel 4H resample + saatlik zamanlayıcı dahil, sıfır regresyon |

---

## Öğrenilenler — Pozitif & Negatif Gradyan Kaydı

### ✅ İşe Yarayanlar (Koru & Güçlendir)
1. **4H zaman dilimi + geniş ATR stop (`2.5×ATR`) + iz süren çıkış (`3.0×ATR`):** Komisyon/slippage oranını işlem başına `~0,01–0,02 R`'ye indirdi; 15 dk manuel gecikmede bile PF `1.58` korundu.
2. **Hem LONG hem SHORT çalışma:** Sadece tek yön ralli şansına bağlı değil; düşüşte de kazanıyor.
3. **Bağımsız (Forex) dayanıklılığı:** BTC filtresi kapansa bile (`OWN_4H` / `NONE`) 3 kümede de pozitif — kripto BTC'den ayrışsa bile model ayakta.
4. **Hacim önceliği (`RankVOL`):** Aynı barda birden fazla kırılım geldiğinde `vol / SMA(vol, 20)` en yüksek olanı seçmek getiriyi artırıp DD'yi düşürdü.
5. **Canlı entegrasyon korumaları:** BingX Hedge Mode (`dualSidePosition: true`) otomatik tespiti, `NC*2USD` sentetik TradFi filtresi, toplu `fetch_funding_rates` + rate-limit retry, SL kurulamazsa acil pozisyon kapama.
6. **1H + 4H Trend Onayı (`H-HIZ-2` kazananı — `F2c_1H_Don60_BTC4H`):** 40 coinlik 3 kümede gerçek taker komisyonu + slippage + funding ile kanıtlandı:
   - `F2c` (1H Donchian60 + 4H BTC EMA50 + 3.5×ATR Trail): Eğitim **`+306,3 R`** (PF 1.28, `100 $ → 511,7 $`, MDD %32,3), OOS **`+137,3 R`** (PF **1.58**, `100 $ → 151,8 $`), Soğuk 20 **`+469,8 R`** (PF 1.36, LONG `+287 R` / SHORT `+183 R`, `100 $ → 349,8 $`). **3× slippage (6 bps) stresinde** Eğitim `+241,8 R` (PF 1.22) · OOS **`+120,6 R` (PF 1.49)** · Soğuk **`+399,8 R` (PF 1.30)**.
   - Parametre platosu teyitli: `Don24`, `Don40`, `Don40 (OWN_4H)` ve `Don60` tümü 3 küme + 3× slippage'da artıda.
   - Evren genişletme (`--all --min-vol 500000`): BingX canlı taramasında **~140 aktif likit kripto perpetual** (sentetik `NC*2USD` hariç).

### ❌ İşe Yaramayanlar & Yakalanan Hatalar (Tekrarlama!)
1. **15m/30m mekanik ICT / OTE / OB / IFVG (`ICT Sniper V4.0` / `RC Hawk` & eski OTE):** 12.663 işlemlik 40-coin testinde gerçek BingX komisyonuyla sert negatif (`100 $ → 24,60 $` Train, `43,12 $` OOS, `20,40 $` Soğuk). Kısa 16–25 işlemlik şanslı pencerede `%84–100` WR illüzyonu verebiliyor.
2. **30m Donchian kırılım (`F4_30m_Don48`, `F4b_30m_Don80`) ve 1H Squeeze (`F3_1H_Squeeze12`):** `H-HIZ-2` testinde elendi — 30m OOS'ta PF `1.07–1.08`'e çöküp `%95 CI` eksiye (`-56 R`) sarktı, 3× slippage'da OOS doğrudan **negatife** (`-10,1 R`, PF 0.98) döndü. 1H Squeeze OOS'ta **`-39,0 R` (PF 0.56)** ile tamamen çöktü. **Bilimsel hız sınırı: 1H (30m altına inilmez!).**
2. **Kısmi TP (`3R`'de %40 kapat) ve DD'de risk yarılamak (`DDThrottle`):** Trend takibinde büyük ralli ayları yatay kayıpların hemen arkasından geldiği için ikisi de net getiriyi düşürdü.
3. **İşlem başı >%2,5 risk (büyük portföyde):** Variance drag yüzünden bileşik getiriyi artırmak yerine azaltıp DD'yi `%58+` yaptı. (10 VST demo'da yalnızca `2 $` min emir sınırını geçmek için geçici `%5` kullanılıyor.)
4. **Yakalanan teknik hatalar:**
   - Eski `costs.py` / `np.searchsorted` `datetime64[ms]` vs `[us]` uyumsuzluğu (~5.000× yavaşlama) → araştırma betiklerinde `ns` dökümüyle çözüldü.
   - BingX `100410` hız limiti → `rateLimit=350` + üstel retry + toplu funding ile çözüldü.
   - Sahte `@BotFather` (Manybot klonu) fark edilip gerçek mavi tikli `@BotFather` ile `@Janitorthetrader_bot` bağlandı.

---

## Sıradaki Hipotez Kuyruğu (Mevcut Sistemi Bozmadan!)

1. **[Canlı Gözlem — 1 Hafta]:** Yeni **1H Donchian60 + tüm ~140 likit coin** modunun 10 VST Demo + Telegram performansını, gerçek VST doluş farklarını ve günlük sinyal/işlem kalitesini kaydet.
2. **[Hızlandırma Hipotezi H-HIZ-1 & H-HIZ-2 — TAMAMLANDI ✅]:** `--all --min-vol 500000` (~140 coin) + `1H Donchian60 + 4H EMA50 + 3.5×ATR Trail` 3 kümede ve 3× slippage'da doğrulandı, canlı bota eklendi. 30m ve 1H Squeeze elendi.
3. **[İyileştirme Hipotezi H-KALITE-3 — İleriye Dönük]:** 1H + 4H canlı paper işlemlerinde gerçek spread/doluş verisi biriktikten sonra, 4H EMA50 yerine hem `BTC_4H` hem coin `OWN_4H` çift teyit veya likidite/spread filtresinin canlı VST doluşuna etkisi ölçülecek.
4. **[İleride]:** Gerçek paraya geçiş olgunluğu sonrası Google AI Pro aylık \$10 GCP kredisiyle `europe-west1` (`e2-micro`) 24/7 sunucu + isteğe bağlı hafif web arayüzü.

---

## Tarihli Notlar

- **2026-12-21 (1):** İlk canlı 10 VST Demo + Telegram (`@Janitorthetrader_bot`) kurulumu tamamlandı ve kullanıcı PC'de `--watch` ile başlattı. Başlangıç bakiyesi `10.00 VST`, 0 açık pozisyon.
- **2026-12-21 (2 — `H-HIZ-2`):** 7 hızlı strateji 40 coin × 3 küme + 3× slippage ile test edildi. `1H Donchian60 + 4H BTC EMA50 + 3.5×ATR Trail` kazandı (`OOS PF 1.58`, `6 bps PF 1.49`, `Soğuk +469.8 R`); `30m` ve `1H Squeeze` reddedildi. Tarayıcı `--tf 1h` ve `--all --min-vol 500000` (~140 coin) ile güncellendi; masaüstü başlatıcı yükseltildi.
