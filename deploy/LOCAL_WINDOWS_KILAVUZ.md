# Yerel Windows 7/24 Arena Kurulum & Kontrol Kılavuzu

Bulut sunucu ücreti ödemeden, kendi Windows bilgisayarını uyanık tutarak **Janitor (1H Cross FullX VST Demo)** ve **RC Hawk V4.0 (15m)** botlarını arka planda 7/24 çalıştırma ve **telefondan canlı web panosunu izleme** rehberi.

---

## Sistem Nasıl Çalışır?

1. **Arka Planda Görünmez & Otomatik Yeniden Başlar:**
   - Windows Görev Zamanlayıcı'da **`JanitorArena24x7`** görevi oturum açıldığında (PC yeniden başlasa bile) `deploy/run_local_arena.ps1` watchdog'unu sessizce başlatır.
   - Bot herhangi bir ağ hatasında veya çökmeyle durursa watchdog **15 saniye içinde otomatik yeniden başlatır**.
   - Aynı anda iki kopya çalışmasını engelleyen tekil kilit (`arena_watchdog.pid`) vardır.
2. **Uyku Modu Koruması (Ekran Kapanabilir!):**
   - `scripts/arena.py` çalışırken Windows `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` kilidini aktif eder.
   - Bilgisayarın **ekranı kapanabilir** (pil/ısınma tasarrufu için), ama **CPU ve internet uykuya geçmez**.
   - *(Öneri: Dizüstü bilgisayarın kapağını kapatacaksan Windows Denetim Masası → Güç Seçenekleri → "Kapak kapatıldığında yapılacakları seç" → Prize takılıyken **"Hiçbir şey yapma"** seç ve Armoury Crate'i gece **Silent (Sessiz)** moda al.)*
3. **Telefondan Canlı Pano (Cloudflare Quick Tunnel — Ücretsiz & Şifreli):**
   - Bot başladığında ücretsiz `cloudflared` tünelini otomatik açar ve **`https://....trycloudflare.com/?token=...`** linkini **doğrudan Telegram'daki `@Janitorthetrader_bot` sohbetine** yollar!
   - 4G/5G veya başka bir Wi-Fi'dan o linke tıklayarak Janitor vs RC Hawk canlı grafiğini ve BingX VST SL durumunu anlık görebilirsin.
   - Kendi PC'nde veya ev Wi-Fi'nda `http://127.0.0.1:8080/?token=<ARENA_WEB_TOKEN>` adresi her zaman sabit çalışır.

---

## Masaüstü Tek Tıkla Kontrol

- **`Janitor Durum & Kontrol.bat`:** Çift tıkladığında çıkan menüden bensiz her şeyi yönetebilirsin:
  1. Canlı Panoyu tarayıcıda aç (`localhost:8080`)
  2. Güncel telefon linkini (Cloudflare HTTPS) ve çalışma durumunu gör
  3. Canlı logları izle (`logs/scanner/arena_runtime.log`)
  4. Botu arka planda başlat / yeniden başlat
  5. Botu tamamen durdur
