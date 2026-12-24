# Model İnceleme & Deney Raporu — `<MODEL_ADI>`

- **İnceleyen Model:** `<örn. Claude Opus 5.5 / GPT-5.x / Gemini ...>`
- **Tarih (UTC):** `<YYYY-MM-DD HH:MM>`
- **Baz Sürüm:** `Janitor S1 v2.1 + Portfolio Risk Cap` (`docs/model_reviews/baseline_v21.json`)
- **Üretim Koduna Dokunuldu mu?:** Hayır (yalnızca salt-okuma denetim + `scripts/eval_lab.py` deneyleri)

---

## 1. Kod & Canlı İşlem Denetimi (Hata / Risk / Sızıntı Bulguları)
> `src/scanner/`, `scripts/scanner.py`, `scripts/arena.py` ve `logs/scanner/paper_trades.jsonl` incelemesinde tespit edilen gerçek hatalar, yürütme kaymaları veya eksik korumalar (dosya yolu + satır numarası ile).

- **[Kritik / Orta / Düşük]** ...

---

## 2. Hipotez & Deney Sonuçları (`scripts/eval_lab.py` — 40 Coin × 3 Küme × 2bp/6bp)
> Tüm deneyler `scripts/eval_lab.py` üzerinden sıfır look-ahead, %100 taker, gap-fill ve gerçek fonlama ile koşulmalıdır. Tekrarlanabilir komut veya deney dosyası yolunu mutlaka ekle.

| Aday | Split | 2bp N | 2bp WR | 2bp PF | 2bp Net R | 2bp `$100→` | 2bp DD% | 2bp Calmar | 6bp PF | Gate |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `Baseline_v21` | OO20 / Cd20 | | | | | | | | | REF |
| `<Aday_1>` | OO20 / Cd20 | | | | | | | | | PASS/FAIL |

**Tekrarlanabilir Komut / Script:**
```bash
python ...
```

---

## 3. Eleştirel Analiz & Reddedilen Fikirler
> Neyi denedin, neden başarısız oldu (aşırı uyum / komisyon erimesi / tek yön bağımlılığı)? Başka modellerin aynı hatayı tekrarlamaması için net yaz.

- ...

---

## 4. `Janitor v3.0` İçin Somut Öneriler (Öncelik Sırasıyla)
> Yalnızca **5 Terfi Kapısı (Promotion Gate)** veya somut kod/güvenlik kanıtı geçen öneriler.

1. **[P0 — Zorunlu / Kanıtlı]** ...
2. **[P1 — Yüksek Etki]** ...
3. **[P2 — İleri Araştırma]** ...

---

## 5. Tek Cümlelik Nihai Karar
> Baş hakemin (sentezleyici ajanın) sentez aşamasında tek bakışta okuyacağı net özet.
