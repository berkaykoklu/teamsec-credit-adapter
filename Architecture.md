# Mimari

```mermaid
flowchart LR
  UI[Web arayüzü] -->|JWT| API[Django API]
  API -->|CSV, parça parça| BANK[Banka servisi]
  API -->|sync isteği| Q[(sync_run)]
  W[Worker] -->|sırayı okur| Q
  W -->|sürüm kontrolü, NDJSON indirme| BANK
  W --> R[Rust çekirdeği]
  R -->|temiz dosya + rapor| W
  W -->|tek transaction| DW[(warehouse)]
  API -->|RLS ile okuma| DW
```

| Klasör | İş |
|---|---|
| `external_bank/` | Simüle edilen banka. Veriyi temizlemez, CSV'deki metni aynen verir. Satır numarası kaymışsa `_line` ile gerçek satırı ekler |
| `adapter/rust_core/` | `normalize.rs` tek değer, `engine.rs` dosya kuralları, `evidence.rs` örnek satırlar, `profile.rs` istatistik |
| `adapter/sync.py` | Kuyruk ve sync adımları |
| `adapter/warehouse.py` | Atomik değiştirme ve okuma |
| `adapter/tenancy.py` | Banka verisine giden tek kapı |
| `adapter/llm.py` | Opsiyonel LLM eşleme (Anthropic ya da OpenAI) |
| `adapter/columns.py` | LLM'in sütun adı önerilerini kontrol eder ve saklar |
| `api/` | REST API, JWT, arayüz |

## Sync adımları

1. Bankadan sürümü al. Sürüm, iki dosyanın içerik özetidir. Aynıysa bitir.
2. Kredi ve ödeme dosyalarını diske indir (gzip NDJSON).
3. Sürümü tekrar sor. Değiştiyse dur, çünkü iki dosya farklı sürümden olabilir.
4. Tanınmayan sütun adı varsa kayıtlı ya da kontrolden geçen eşlemeyi uygula.
5. Rust dosyaları okur, düzeltir, doğrular ve temiz dosya üretir.
6. Satır sayısını bankanın verdiği sayıyla karşılaştır.
7. Hata varsa **reddet**. Veri ambarına hiç dokunulmaz.
8. Hata yoksa tek transaction'da eskiyi sil, yeniyi yaz, profili güncelle.

Worker her 10 saniyede bir bankalara sürüm sorar. Banka iki dosyayı art arda gönderir ve yeni krediler eski ödemelerle birleşmemelidir. Bu yüzden:

- İki dosya da yeniyse worker, sürüm iki kontrolde aynı kalınca başlar.
- Sadece biri yeniyse 2 dakika bekler, çünkü diğeri yolda olabilir.

Bu bir önlemdir, kesin çözüm değildir. Kesin çözüm, bankanın "paket hazır" bilgisi vermesidir. Yeni kredinin ödeme planı yoksa yükleme zaten reddedilir.

Compose iki worker başlatır. Böylece bir bankanın büyük dosyası diğer bankaları bekletmez.

## Kararlar

### Tek kritik hata bütün yüklemeyi reddeder
ABS analizinde portföy toplamı önemlidir. Hatalı satırı atlarsak toplam sessizce eksik kalır. Eski ve doğru veri, yeni ve eksik veriden iyidir. Şüpheli ama kesin olmayan durumlar **uyarı** olur ve yüklemeyi durdurmaz.

Eksik veri de hatadır, çünkü toplamı aynı şekilde bozar:

| Kural | Ne zaman |
|---|---|
| `NO_PAYMENT_PLAN` | Kredinin hiç ödeme satırı yok |
| `PLAN_HAS_GAPS` | Aradan bir taksit eksik |
| `PLAN_ENDS_EARLY` | Plan, vade tarihinden önce bitiyor |
| `MISSING_COLUMN` | Beklenen sütun yok, örneğin ticari dosya bireysel olarak yüklenmiş |

Yarım kalan yükleme bankaya hiç kaydedilmez: gelen bayt sayısı `Content-Length` ile karşılaştırılır.

### Taksit sayılarında ödeme planı esas alınır

Kredi dosyası ile ödeme planı 29.870 kredinin 26.043'ünde farklı taksit sayısı verir. **Aynı kredi iki dosyada da varsa ödeme planını doğru kabul ettik.** Nedenleri:

| Kontrol | Sonuç |
|---|---|
| Kredi dosyası kendi içinde tutarlı mı? (toplam = ödenen + kalan) | 18.851 kredide tutarsız |
| Vade tarihi, planın son taksitine eşit mi? | 29.870 kredinin hepsinde eşit |
| İlk ödeme tarihi, planın ilk taksitine eşit mi? | 28.596 kredide eşit, 1.274 kredide farklı |
| İlk ödeme ile vade arasındaki süre kaç taksit eder? | Toplamı farklı olan 16.507 kredinin %96'sında planla aynı |

Örnek (`LOAN_004499`): Kredi dosyası toplam 4, ödenen 2, kalan 1 der. Planda 5 taksit vardır, 3'ü ödenmiştir. İlk ödeme 07.05.2025, vade 05.09.2025: bu 5 aylık taksit eder.

Kural:

- Bankanın sayıları kendi sütununda kalır (`total_installment_count` vb.). Doğru sayı `fixed_total_installment_count`, `fixed_outstanding_installment_count` ve `fixed_paid_installment_count` sütunlarına yazılır. Analizde `fixed_` sütunları kullanılır.
- Düzeltme sadece plan eksiksizse yapılır: taksitler 1'den n'e kadar tam, plan vade tarihine kadar gidiyor, hatalı satır yok.
- Her düzeltme raporda `INSTALLMENT_COUNT_FROM_PLAN` olarak sayılır. İki değer de ambarda durur.
- İlk ödeme tarihi planla uyuşmayan krediler ayrıca uyarı alır (`FIRST_PAYMENT_NOT_IN_PLAN`).

Bu bir varsayımdır. 220 kredide süre hesabı kredi dosyasına, 429 kredide ikisine de uymaz. Canlı kullanımdan önce bankayla doğrulanmalıdır.

### Bankanın verisi her zaman saklanır

Her satırda `bank_row` sütunu vardır. Bankanın gönderdiği değerleri, normalizasyondan önceki haliyle JSON olarak tutar (sütun sırası korunmaz). Anahtarlar bizim sütun adlarımızdır, dosyadaki farklı adlar `SyncRun.column_names` içindedir. Böylece `2025-09-05` tarihinin bankadan `20250905` olarak geldiği görülebilir. Arayüzde bir kredi aranınca iki değer yan yana çıkar.

Bedeli: 200 MB testinde ödeme tablosu yaklaşık 1 GB büyüdü ve yükleme 40 saniyeden yaklaşık 60 saniyeye çıktı. Denetlenebilir veri için kabul ettik.

### Atomik değiştirme
`DELETE` ve `INSERT` aynı transaction içindedir. Okuyan kullanıcı commit'e kadar eski veriyi görür. PostgreSQL, RLS açık tabloda `COPY FROM` komutuna izin vermez. Bu yüzden veri önce geçici tabloya `COPY` ile, sonra `INSERT ... SELECT` ile RLS kuralından geçerek yazılır.

`TRUNCATE` daha hızlıdır ama okuyanları bekletir. O yüzden kullanmadık.

### Row-Level Security
- Uygulama `teamsec_app` rolüyle bağlanır. Bu rol tablo sahibi değildir ve RLS'i kapatamaz.
- Banka kimliği `set_config(..., true)` ile sadece o transaction için geçerlidir. Bağlantı havuzunda bir sonraki isteğe taşınmaz.
- Kimlik yoksa hiçbir satır görünmez.
- RLS unutulan bir `WHERE` için korumadır. Uygulama rolü kimliği kendisi seçtiği için SQL injection'a karşı tek başına yetmez. Ona karşı bütün sorgular parametrelidir.
- RLS kuralı ana tablodadır. Partition'a doğrudan erişim yetkisi yoktur.
- Tablo sahibinin şifresi sadece kurulum adımında kullanılır.

### Rust dosyaları sırayla okur
1. **Krediler:** kredi numaraları ve oran sütunlarının birimi
2. **Ödemeler:** kredisi var mı, tekrar var mı, plan toplamları
3. **Krediler:** alan kuralları ve plana göre düzeltme
4. **İki dosya, sadece sorun varsa:** doğrulama ekranı için örnek satırlar. 209 MB'lık planda en çok yaklaşık 3 saniye sürer

Satırlar tek tek okunur. Bellekte sadece kredi numaraları, tekrar kontrolü için taksit başına küçük bir anahtar ve seçilen örnekler kalır.

### Her sorun dosyadan örnekle gösterilir
Kural adı tek başına sorunu anlatmaz. Doğrulama ekranı her kural için açıklama ve en çok 3 örnek gösterir: ham CSV satırı, satır numarası ve işaretli hücre. Plana bağlı kurallarda kredinin taksitleri de görünür.

Örnekler `sync_run.examples` alanında saklanır ve RLS ile korunur. Reddedilen dosya ambara yazılmadığı için örnekler ambardan okunamaz.

### Kuyruk PostgreSQL'dedir
Celery ve Redis eklemedik. İş sayısı az, sıra tablosu yeterli. Aynı banka ve kredi tipi için tek sync çalışır (advisory lock). Worker ölürse kilit kendiliğinden açılır ve yarım kalan iş "teknik hata" olur.

## Normalizasyon

| Tip | Kabul edilen | Sonuç |
|---|---|---|
| Tarih | `20240115`, `15.01.2024`, `2024-01-15`, `15/01/2024` | `2024-01-15` |
| Oran | `18.5%`, `%18,5`, `1850 bps`, `0.185`, `18.5` | `0.185` |
| Tutar | `1234.56`, `1.234,56`, `1,234.56`, `12 500 TL` | ondalık sayı |
| Durum | `K`, `Kapalı`, `Paid` | `CLOSED` |

**Oran birimi tahmin edilmez.** Birimi yazılmamış `0.85` hem %0,85 hem %85 olabilir, arada 100 kat fark var. Kural sütunun tamamına bakar:

- Hepsi 1'den büyük: yüzde
- Hepsi 0 ile 1 arası: ondalık kabul edilir, uyarı verilir
- Karışık: **hata**. Bankanın birimi `BANK_RATE_UNITS` ayarına yazılınca yüklenir

**Belirsiz sayı tahmin edilmez.** `1.234` hem 1234 hem 1,234 olabilir. Bu değer hatadır. Fazla ondalık basamak yuvarlanırsa uyarı verilir.

## Örnek verideki bulgular

- Tarihler iki formatta: kredilerde `20250901`, planda `2025-09-01`.
- 26.043 kredide taksit sayıları ödeme planıyla uyuşmuyor. Kararımız yukarıda, "Taksit sayılarında ödeme planı esas alınır" bölümünde.
- 3.002 kredide kalan anapara ilk tutardan büyük. Alan anaparadır, faiz içermez: ortanca kredide planın kalan anaparasıyla aynıdır. Bu kredilerin 934'ü faizsizdir, yani fark sadece faizle açıklanamaz. Neden büyük olasılıkla maskeleme. Doğru değer bilinmediği için veri değiştirilmez, uyarı verilir.
- Ticari faiz en çok 8,03, bireysel faiz 44 ile 100 arasında. Ticari faiz aylık olabilir. Bankaya sorulmalı, veri değiştirilmedi.
- `customer_type` için `T` ve `V` kodlarının anlamı belgede yok. Kodlar olduğu gibi saklanır.

## Sınırlar

- `bank_row` disk alanını büyütür. Çok büyük portföylerde ayrı bir ham veri tablosu ya da dosya deposu daha uygun olur.
- Sorun listesi her kural için en çok 100 örnek saklar. Toplam sayılar tamdır.
- `sync_run.examples` eski sync'ler için de kalır. Uzun süreli kullanımda silme süresi belirlenmelidir.
- Veri ambarı sadece son durumu tutar, çünkü istenen budur. Geçmiş analizi için sürüm tablosu gerekir.
- İndirilen dosya geçici olarak diske yazılır. Disk alanı gerekir.
- Banka servisi tek süreç çalışır. Bu bir simülasyondur.
- Canlı kullanım için önüne HTTPS gerekir. Token tarayıcıda `sessionStorage` içindedir, sayfada sadece kendi script'lerimiz çalışır (CSP).
- Tutarlar arası mantık kontrolü sınırlıdır. Örneğin taksit tutarı ile bileşenlerinin toplamı karşılaştırılmaz, çünkü maskeli veride bu toplam çoğu satırda tutmaz.
- Kabul edilen yanlış bir LLM durum değeri eşlemesi için arayüzde silme ekranı yoktur, kayıt veritabanından silinir.
- Şifre deneme sınırı her web süreci için ayrı sayılır.
- LLM bağlantısı gerçek anahtarla sadece OpenAI (`gpt-6-luna`) ile denendi. Anthropic bağlantısı sahte servisle test edildi.
