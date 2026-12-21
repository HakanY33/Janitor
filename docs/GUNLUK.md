# JANITOR — Gelişim & Deney Günlüğü (Gradient Descent Log)

> **Kural:** Her test, hata, iyileştirme ve canlı gözlem buraya kaydedilir. Çalışan bir sistemi
> bozmadan yalnızca veride kanıtlanmış adımlarla (eğitim + OOS + soğuk 20 + maliyet stresi)
> yukarı doğru ilerleriz.

---

## Mevcut Çalışan Taban (Checkpoint: `1298067` · PR #66)

| Bileşen | Durum | Not |
|---|---|---|
| **Strateji çekirdeği** | `S1` (4H Donchian40 + ATR genişleme + Chandelier 3×ATR) + `S3` (Funding Squeeze) | 3 kümede net pozitif, 5× slippage dayanıklı, 27/27 parametre platosu |
| **Canlı yürütme** | `--watch --paper --vst-demo` (10 VST, `%5` risk, maks `5×`, maks 4 poz.) | Yalnızca `open-api-vst.bingx.com` üçlü kilitli; gerçek para kapalı |
| **Bildirim & Pano** | Telegram `@Janitorthetrader_bot` + Masaüstü `Janitor Paper Pano` | RC Hawk tarzı kart + TradingView 4H linki + Lightweight Charts v5 |
| **Testler** | **554/554 geçiyor** | Sıfır regresyon |

---

## Öğrenilenler — Pozitif & Negatif Gradyan Kaydı

### ✅ İşe Yarayanlar (Koru & Güçlendir)
1. **4H zaman dilimi + geniş ATR stop (`2.5×ATR`) + iz süren çıkış (`3.0×ATR`):** Komisyon/slippage oranını işlem başına `~0,01–0,02 R`'ye indirdi; 15 dk manuel gecikmede bile PF `1.58` korundu.
2. **Hem LONG hem SHORT çalışma:** Sadece tek yön ralli şansına bağlı değil; düşüşte de kazanıyor.
3. **Bağımsız (Forex) dayanıklılığı:** BTC filtresi kapansa bile (`OWN_4H` / `NONE`) 3 kümede de pozitif — kripto BTC'den ayrışsa bile model ayakta.
4. **Hacim önceliği (`RankVOL`):** Aynı barda birden fazla kırılım geldiğinde `vol / SMA(vol, 20)` en yüksek olanı seçmek getiriyi artırıp DD'yi düşürdü.
5. **Canlı entegrasyon korumaları:** BingX Hedge Mode (`dualSidePosition: true`) otomatik tespiti, `NC*2USD` sentetik TradFi filtresi, toplu `fetch_funding_rates` + rate-limit retry, SL kurulamazsa acil pozisyon kapama.

### ❌ İşe Yaramayanlar & Yakalanan Hatalar (Tekrarlama!)
1. **15m/30m mekanik ICT / OTE / OB / IFVG (`ICT Sniper V4.0` / `RC Hawk` & eski OTE):** 12.663 işlemlik 40-coin testinde gerçek BingX komisyonuyla sert negatif (`100 $ → 24,60 $` Train, `43,12 $` OOS, `20,40 $` Soğuk). Kısa 16–25 işlemlik şanslı pencerede `%84–100` WR illüzyonu verebiliyor.
2. **Kısmi TP (`3R`'de %40 kapat) ve DD'de risk yarılamak (`DDThrottle`):** Trend takibinde büyük ralli ayları yatay kayıpların hemen arkasından geldiği için ikisi de net getiriyi düşürdü.
3. **İşlem başı >%2,5 risk (büyük portföyde):** Variance drag yüzünden bileşik getiriyi artırmak yerine azaltıp DD'yi `%58+` yaptı. (10 VST demo'da yalnızca `2 $` min emir sınırını geçmek için geçici `%5` kullanılıyor.)
4. **Yakalanan teknik hatalar:**
   - Eski `costs.py` / `np.searchsorted` `datetime64[ms]` vs `[us]` uyumsuzluğu (~5.000× yavaşlama) → araştırma betiklerinde `ns` dökümüyle çözüldü.
   - BingX `100410` hız limiti → `rateLimit=350` + üstel retry + toplu funding ile çözüldü.
   - Sahte `@BotFather` (Manybot klonu) fark edilip gerçek mavi tikli `@BotFather` ile `@Janitorthetrader_bot` bağlandı.

---

## Sıradaki Hipotez Kuyruğu (Mevcut Sistemi Bozmadan!)

1. **[Canlı Gözlem — 1 Hafta]:** Mevcut `S1 + S3` 4H botunun 10 VST Demo + Telegram performansını, gerçek VST doluş farklarını ve sinyal sıklığını kaydet.
2. **[Hızlandırma Hipotezi H-HIZ-1]:** Tarama evrenini `--top 80`'den `--all --min-vol 500000` (~200+ kripto) kapsamına çıkarmanın sinyal sayısına ve rate-limit süresine etkisi.
3. **[Hızlandırma Hipotezi H-HIZ-2 — Önce Offline Backtest!]:** **1H kırılım + 4H EMA50 trend onayı** (günde 3–8 fırsat hedefi) — 40 coinlik Eğitim / OOS / Soğuk 20 verisinde gerçek komisyon + 3× slippage ile test edilecek. Yalnızca 3 kümede de net pozitif + parametre platosu geçerse ayrı modül olarak eklenecek.
4. **[İleride]:** Gerçek paraya geçiş olgunluğu sonrası Google AI Pro aylık $10 GCP kredisiyle `europe-west1` (`e2-micro`) 24/7 sunucu + isteğe bağlı hafif web arayüzü.

---

## Tarihli Notlar

- **2026-12-21:** İlk canlı 10 VST Demo + Telegram (`@Janitorthetrader_bot`) kurulumu tamamlandı ve kullanıcı PC'de `--watch` ile başlattı. Başlangıç bakiyesi `10.00 VST`, 0 açık pozisyon.
