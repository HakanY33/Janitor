# JANITOR — Gelişim & Deney Günlüğü (Gradient Descent Log)

> **Kural:** Her test, hata, iyileştirme ve canlı gözlem buraya kaydedilir. Çalışan bir sistemi
> bozmadan yalnızca veride kanıtlanmış adımlarla (eğitim + OOS + soğuk 20 + maliyet stresi)
> yukarı doğru ilerleriz.

---

## Mevcut Çalışan Taban (Checkpoint: `feat/arena-fullx-cloud`)

| Bileşen | Durum | Not |
|---|---|---|
| **Canlı Arena (`Janitor` vs `RC Hawk`)** | `scripts/arena.py` — Tek süreçte **1H Janitor (~140 coin + BingX VST Demo)** ve **15m RC Hawk V4.0 (50 coin, izole Paper)** | Aynı BingX canlı verisi ve komisyonlarıyla kafa kafaya veri toplama |
| **Kaldıraç & SL Koruması** | `--full-lev` (**Cross + coinin BingX maks kaldıracı**, sabit `$0.50` risk) + `sync_stop_loss` | BingX CCXT `info.type="STOP_MARKET"` çift-SL hatası giderildi; her döngüde tek doğru SL doğrulanır |
| **Canlı Web Pano & Veri Dışa Aktarma** | `src/scanner/web_server.py` (`--serve --port 8080`, `ARENA_WEB_TOKEN` korumalı) + `arena_dashboard.html` | Çift kasa eğrisi, canlı VST SL rozeti, `/export/janitor.jsonl` & `/export/hawk.jsonl` |
| **Bulut Dağıtım (GCP)** | `deploy/setup_gcp_vm.sh` + `deploy/CLOUD_KILAVUZ.md` | Google AI Pro `\$10/ay` kredisiyle `europe-west1` `e2-micro` (`~\$6,50/ay`) 7/24 `systemd` |
| **Testler** | **561/561 geçiyor** | Cross FullX, BingX SL tekilleştirme, Hawk TP1+BE/TP2 ve Web sunucu testleri dahil |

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
- **2026-12-21 (3 — Canlı Hata Yakalama + Arena + Cross FullX + GCP Kiti):**
  - **Yakalanan canlı hata:** BingX CCXT `fetch_open_orders` içinde `STOP_MARKET` emrini `type="market"`, `info.type="STOP_MARKET"` olarak döndürdüğü için `QNT` Trail SL güncellemesinde eski stop iptal edilmeden 2. stop açılmıştı. `vst_adapter.py` `_is_stop_order_for_pos` + her döngüde çalışan `sync_stop_loss` ile tamamen giderildi.
  - **İlk canlı gözlem (20:20):** 3 ters-trend `S3` LONG'u (`BIGTIME`, `OPENEDEN`, `MMT`) stop olurken (`-\$0.51`, `-\$0.33`, `-\$0.19`), BTC 4H BEAR yönündeki 3 `S1` SHORT'u (`QNT +\$0.57`, `ETC +\$0.17`, `ONDO +\$0.01`) aynı anda kâra geçti ve `QNT` Trail SL maliyeti kilitledi (`120.40 → 120.14`).
  - **Temizlik & Mimari:** ~1,25 GB eski Ekim 2026 OTE log/inceleme çöpü temizlendi; Cross + FullX (`--full-lev`), izole `RC Hawk V4.0` canlı 15m motoru (`src/scanner/hawk_v4.py`), birleşik Arena web panosu (`arena_board.py` + `web_server.py`) ve Google Cloud 7/24 kurulum kiti (`deploy/`) eklendi.
- **2026-12-21 (4 — Yerel 7/24 Arka Plan + Cloudflare Tüneli):** GCP 2.500 TL ön ödeme ve Oracle ödeme doğrulama engeli nedeniyle bulut geçici ertelendi; yerel Windows PC'de sıfır maliyetli 7/24 düzen kuruldu: Windows `SetThreadExecutionState` uyku engelleyici (`src/scanner/runtime_utils.py`), ücretsiz `cloudflared` Quick Tunnel (`--tunnel` → canlı HTTPS telefon linkini otomatik Telegram'a atar), arka plan oto-restart watchdog (`deploy/run_local_arena.ps1`) ve oturum açılışında çalışan `JanitorArena24x7` Görev Zamanlayıcı görevi.
- **2026-12-22 (5 — `H-IMP` Büyük İyileştirme Deneyi → `Janitor S1 v2.0`):**
  - **40 BingX coini × 3 küme + 3× slippage kanıtı:**
    - ✅ **KAZANAN (`S1 v2.0` — `DUAL_4H` + `vol ≥ 1.2×` + `24h Time-Stop < +0.5R` + 1H'de `S3` kapalı):** OOS WR `%36.7 → %43.1`, OOS PF `1.58 → 1.75` (`6 bps`: `1.65`), OOS DD `%48.2 → %32.9` (-15.3p!), Soğuk 20 kasa `\$253 → \$426` (`6 bps`: `\$155 → \$297`!).
    - ✅ **`S3` 1H vs 4H denetimi:** `S3` 1H'de Soğuk 20 PF **`0.66` (`-17.3 R`)** çıkıp dünkü 3 canlı `S3` kaybını doğruladı → 1H'de kapatıldı (4H'de PF `1.91–3.56` ile açık kalır).
    - ❌ **Reddedilenler:** Umut abi'nin `PDH/PDL Sweep 15m` (`\$100 → \$0` 3 kümede, `-2.984 R`), sabit TP `4R/5R/6R`, `Step-Trail`, `TP1 1.5R+BE`, `LowVol BB+RSI 1H`.
  - **Kod & Pano:** `S1 v2.0` canlı koda ve VST `TIME_STOP` piyasa kapanışına işlendi; Arena üst kartındaki MTM açık PnL eksikliği düzeltildi; Umut abi / Claude 5.6 bağımsız denetimi için `logs/janitor_s1_v2_ozet.md` + `logs/janitor_s1_v2.pine` üretildi.
- **2026-12-23 (6 — `Janitor S1 v2.1`: Hawk v5 Fikirleri Testi + `S2_MOMENTUM` + `NCFX` Fix):**
  - **40-coin test sonucu (`H-V2.1`):**
    - ✅ **`S2_MOMENTUM` V-Dönüş (`vol ≥ 3.5× SMA20`, `body ≥ 1.5× ATR`, üst/alt `%25` kapanış, 20-bar kırılım, `BTC 1H EMA10` uyumlu):** Tek başına 3 kümede **PF `1.56` / `2.09` / `1.86`**, WR `%40–46`, DD `%20–28`, 3/3 CI95 > 0! `S1 v2.0` ile birleşince (`S1 v2.1`): Eğitim `\$511 → \$571`, Soğuk 20 `\$426 → \$516`, Soğuk DD `%57.6 → %51.2`, OOS `+127.6 R` (PF `1.73`)!
    - ❌ **Elendi:** Hawk v5'in `BTC 4H EMA200 + Coin 4H EMA100`'ü bizim `EMA50/50`'nin altında kaldı (`\$264` vs `\$511`); `BTC 1H` filtresi `S1`'de getiriyi hafif düşürdü (yalnızca `S2_MOMENTUM`'da kullanılıyor).
  - **Bug Fix:** BingX sentetik Forex kontratı `NCFXUSD2CHF` sızıntısı yakalandı → `is_tradfi_synthetic()` tüm `NCFX/NCSK/NCCO/NCSI` ve `NC*2*` sentetiklerini bloklayacak şekilde sıkılaştırıldı.
- **2026-12-23 (7 — Portföy Risk & Toplam Kontrat Tavanı — Sabit 4-Slot Yerine Dinamik Kapasite):**
  - **Neden:** Sabit `max_pos=4` sınırı hem güçlü kırılımları atlıyor hem de marjin/kontrat yerine yapay işlem adedi sayıyordu.
  - **Yeni Mimari (`paper_bot.py`, `scanner.py`, `arena.py`):** İki bağımsız portföy sigortası eklendi:
    1. `--max-total-risk` (varsayılan `%25`): tüm açık pozisyonların güncel Trail SL'e göre **kalan aşağı yönlü risk** toplamı. Trail SL maliyeti (BE) geçip kâr kilitleyen pozisyon **`\$0` risk** sayılır ve otomatik olarak yeni işlem bütçesi açar!
    2. `--max-total-lev` (varsayılan `15×`): tüm açık pozisyonların **toplam kontrat bedeli / kasa** tavanı (Cross FullX ani flash-crash likidasyon sigortası).
    3. `--max-pos` güvenlik üst tavanı `12` yapıldı; `10 VST` için masaüstü başlatıcı `--risk 2.5 --max-pos 12 --max-total-risk 25 --max-total-lev 15` olarak güncellendi (işlem başı `\$0.25` risk → BingX `\$2` min emri rahat geçer, ~10+ pozisyona kadar riski dağıtarak ölçeklenir).
- **2026-12-24 (8 — Çoklu Model Kantitatif Denetim Laboratuvarı (`Multi-Model Quant Lab`) + 1. Tur Bulguları):**
  - **Canlı Arena Kanıtı:** Yeni portföy risk tavanı ilk gecede meyvesini verdi — Janitor 8 eşzamanlı pozisyonda (`7/8` kârda, `ZIL` `+2.58R` ve `JTO` BE+ kilitli, toplam kalan risk yalnızca `%11.2`) **BingX VST Demo'yu `9.80 VST`**'ye (`+\$1.49` açık kâr) taşıdı; RC Hawk V4.0 `\$8.42` (`-15.82%`, DD `%23.53`).
  - **Resmi Hakem Altyapısı (`scripts/eval_lab.py` + `docs/MULTI_MODEL_AUDIT.md` + `docs/model_reviews/`):** Opus 5.5, GPT, Gemini gibi farklı modellerin aynı 40-coin (Train20 / OOS20 / Cold20 + 2bp/6bp 3× slippage + gerçek fonlama + 5 Terfi Kapısı) standardında bağımsız denetim ve deney yazabilmesi için ortak laboratuvar kuruldu.
  - **1. Tur Deney Sonucu (`gemini_round1_review.md`):** RC Hawk 1.9 tarzı `TP1 %50 kısmi + BE` 3/3 kümede ağır kaybetti (`Cd20` kasa `\$2,894 → \$1,404`, `OO20` Net R `-%32`); `A1_MinStop_1.2pct` `Cd20` kasasını `\$4,555`'e sıçrattı (`OO20`'de daha ince eşik gerekli); aynı-yön beta kümeleşmesi (`D1_SameDirCap_4`) DD'yi `-11p..-25p` düşürdü (dinamik risk ölçekleme için en büyük `v3.0` fırsatı).
- **2026-12-24 (9 — Çoklu Model Sentezi → `Janitor v3.0` Üretim Yükseltmesi):**
  - **Büyük Bulgu (`Opus 5.5` Fresh40 Q4-2026 Holdout + `Gemini Carbon` Denetimi):** Son 90 günlük gerçek görülmemiş Q4-2026 testeresinde (`2026-09-26 → 2026-12-24`) eski `v2.1` `-124.3R` (6 bps `-141.2R`) kaybetmiş; ayrıca `eval_lab.py` çıkış-anı bileşik kasa şişirmesi ve `%25` toplam riskin Kelly aşırı-bahis yıkımı (`6 bps Tr20 DD %84`) ortaya çıkarıldı.
  - **Üretime Alınan 5 Kritik Hata Düzeltmesi + 3 Yeni Kalkan (`s1_donchian.py`, `paper_bot.py`, `scanner.py`, `arena.py`, `eval_lab.py`):**
    1. `OHLCV_LIMIT = 220 → 620` (1H'de `~154` tam 4H mumu, `SMA50` sapması bitti) + `< 51` 4H barda sessiz 1H fallback yerine fail-closed `"UNKNOWN"`.
    2. `S2_MOMENTUM` içinde `BTC 1H == "UNKNOWN"` fail-open açığı kapatıldı.
    3. `scanner.py` VST aynalaması artık yalnızca `TIME_STOP`'u değil Paper'da kapanan **tüm** pozisyonları uzlaştırıyor (Last-Price vs Mark-Price yetim VST pozisyon koruması) + `paper_bot.py` bar-içi `cur_sl` tick yuvarlaması.
    4. **Testere & Komisyon Kalkanı (Plato Merkezi):** `Own 4H ADX(14) >= 24.0` + `max_ext_atr <= 1.25` + `min_stop_pct >= 1.0%` (`6 bps` `OO20 PF 1.66`, `Cd20 \$450.5`, `Fr40` kanaması **`-%87`** azaldı!).
    5. **Kelly-Güvenli Korelasyon Sigortası:** `PaperLedger`'a `max_same_dir = 3` (yalnızca BE altı riskli aynı-yön işlemleri sayar; BE+ kazananlar serbest!) ve `max_total_risk = %8` (`10 VST` için `--risk 2.0 --max-same-dir 3 --max-total-risk 8 --max-total-lev 12`). `eval_lab.py` gerçek giriş-anı olay sıralı muhasebeye düzeltildi.
- **2026-12-24 (10 — Salt-Okuma Manuel Pozisyon Danışmanı (`Copilot`) + Telegram Canlı VST Senkronu):**
  - **Telegram Çıkış Kartı Düzeltmesi (PR #77):** `TRAIL_WIN`/`STOP_LOSS` tek alt-çizgi Markdown HTTP 400 hatası düzeltildi; artık her çıkış ve günlük karne kartında **canlı BingX VST bakiye/MTM** satırı da görünür.
  - **Manuel Pozisyon Danışmanı (`src/scanner/copilot.py`):** Bot, BingX VST'de kendisi dışında manuel açılmış pozisyonları otomatik tespit eder; borsaya hiçbir emir atmadan `v3.0` göstergeleriyle (Çift 4H EMA50, 4H ADX, Chandelier Trail SL, TP1/TP2) **TUT / DİKKAT / ÇIKIŞ DÜŞÜN** tavsiyesini anti-spam korumasıyla Telegram'a gönderir.
