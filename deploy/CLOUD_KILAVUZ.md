# Google Cloud (GCP) 7/24 Kurulum & Kontrol Kılavuzu

Bu kılavuzla **Google AI Pro'nun aylık \$10 GCP kredisini** kullanarak `Janitor (1H + BingX VST Demo Cross FullX)` ve `RC Hawk V4.0 (15m)` botlarını **aynı anda 7/24 bulutta** çalıştırabilir, **canlı web panosundan telefon/tarayıcıyla** izleyebilir ve yapay zekâya gerek kalmadan kendin kontrol edebilirsin.

> **Önemli Bölge Kuralı:** BingX vadeli API'si ABD IP'lerini kısıtlayabildiği için sanal makineyi mutlaka **`europe-west1` (Belçika)** bölgesinde aç. `e2-micro` bu bölgede ayda **~\$6,50** tutar — Google AI Pro'nun aylık **\$10** kredisi tamamen karşılar.

---

## Adım 1 — Google Cloud'da Sanal Makine (VM) Açma (3 Dakika)

1. [Google Cloud Console → Compute Engine → VM instances](https://console.cloud.google.com/compute/instances) sayfasına gir (Google AI Pro hesabınla).
2. **Create Instance** (Örnek Oluştur) butonuna tıkla:
   - **Name:** `janitor-arena`
   - **Region:** `europe-west1 (Belgium)`
   - **Machine type:** `e2-micro` (2 vCPU paylaşımlı, 1 GB RAM)
   - **Boot disk:** `Ubuntu 24.04 LTS` · `20 GB` Standart disk
   - **Firewall:** İsteğe bağlı olarak şimdilik boş bırakabilirsin; aşağıda sadece `8080` portunu açacağız.
3. **Create**'e bas ve makine yeşil olunca **External IP** adresini (ör: `34.76.123.45`) not et.

## Adım 2 — Canlı Pano İçin `8080` Portunu Açma (1 Dakika)

1. [VPC Network → Firewall](https://console.cloud.google.com/networking/firewalls/list) → **Create Firewall Rule**:
   - **Name:** `allow-janitor-8080`
   - **Targets:** `All instances in the network` (veya `janitor-arena` etiketi)
   - **Source IPv4 ranges:** `0.0.0.0/0`
   - **Protocols and ports:** TCP → `8080`
2. **Create**'e tıkla. *(Pano `ARENA_WEB_TOKEN` şifresi olmadan açılmaz, yani dışarıdan kimse göremez.)*

## Adım 3 — Tek Komutla Kurulum (2 Dakika)

VM listesinde `janitor-arena` satırının sağındaki **SSH** butonuna tıkla (tarayıcıda siyah terminal açılır) ve şu komutu yapıştır:

```bash
curl -sSL https://raw.githubusercontent.com/HakanY33/Janitor/main/deploy/setup_gcp_vm.sh | bash
```

Kurulum bitince kendi `.env` dosyanı düzenle:

```bash
nano ~/Janitor/.env
```

İçine yerel PC'ndeki `.env` satırlarını ve kendin belirleyeceğin bir `ARENA_WEB_TOKEN` (ör: `hakan2026gizli`) yazıp `Ctrl+O` → `Enter` → `Ctrl+X` ile kaydet:

```env
BINGX_SANDBOX_ONLY=true
BINGX_API_KEY=...
BINGX_SECRET_KEY=...
TELEGRAM_BOT_TOKEN=...
TELEGRAM_CHAT_ID=...
ARENA_WEB_TOKEN=kendin_belirledigin_sifre
```

Son olarak botu başlat:

```bash
sudo systemctl restart janitor-arena
```

---

## Adım 4 — Canlı Web Panosunu Açma (Telefon / Bilgisayar)

Tarayıcına şu adresi yaz ve yer imlerine ekle:

```text
http://<EXTERNAL_IP>:8080/?token=<ARENA_WEB_TOKEN>
```

Bu sayfada:
- **Janitor vs RC Hawk** canlı kasa grafiği (60 saniyede bir otomatik yenilenir),
- **BingX VST Demo** gerçek bakiye, açık pozisyonlar ve **Borsa SL Emri doğrulama rozeti (`SL ✔`)**,
- **Tek tıkla ham veri indirme** (`Janitor .jsonl`, `RC Hawk .jsonl`, `JSON Özet`) — 2–7 gün sonra bu dosyaları indirip Gemini / Claude / GPT'ye vererek stratejiyi birlikte tırmandırabiliriz!

---

## Bensiz Kontrol & Yönetim Komutları (Kopyala-Yapıştır)

GCP Console'daki **SSH** penceresini açıp istediğin zaman şu komutları kullanabilirsin:

| Ne yapmak istiyorsun? | Komut |
|---|---|
| **Bot çalışıyor mu?** | `sudo systemctl status janitor-arena` |
| **Canlı logları izle (çıkmak için `Ctrl+C`)** | `journalctl -u janitor-arena -f` |
| **Botu yeniden başlat** | `sudo systemctl restart janitor-arena` |
| **Botu tamamen durdur** | `sudo systemctl stop janitor-arena` |
| **GitHub'daki yeni güncellemeyi çek & başlat** | `cd ~/Janitor && git pull --ff-only origin main && sudo systemctl restart janitor-arena` |
| **Son 50 satır hatayı gör** | `journalctl -u janitor-arena -n 50 --no-pager` |
