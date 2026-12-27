# Kredi Veri Adaptörü

Bankalardan kredi verisi çeker, doğrular, tek formata çevirir ve veri ambarına yazar.
Her banka sadece kendi verisini görür.

- **Python / Django:** API, sync kuyruğu, web arayüzü
- **Rust (PyO3):** okuma, normalizasyon, doğrulama, profil
- **PostgreSQL:** veri ambarı (`warehouse` şeması) ve kontrol tabloları
- **FastAPI:** simüle edilen banka servisi

Tasarımın nedenleri: [Architecture.md](Architecture.md). AI kullanımı: [AI_USAGE.md](AI_USAGE.md).

## Kurulum

Gerekli: Docker ve Docker Compose.

```sh
cp .env.example .env      # değerleri değiştir
docker compose up --build
```

Arayüz: http://localhost:8000. Demo kullanıcılar `bank001`, `bank002`, `bank003`. Şifre, `.env` dosyasındaki `DEMO_PASSWORD`.

Kısa kontrol (BANK001'in bireysel verisini sentetik veriyle değiştirir):

```sh
DEMO_PASSWORD=... scripts/smoke.sh
```

Örnek CSV dosyaları repoda yok, çünkü banka verisi Git'e girmemeli. Dosyaları arayüzden yükle: **Yükleme ve sync**, önce krediler, sonra ödeme planı.

<details>
<summary>Docker olmadan kurulum</summary>

Gerekli: Python 3.12+, Rust, PostgreSQL 16.

```sh
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt && pip install ./adapter/rust_core
cp .env.example .env && set -a && . ./.env && set +a
psql -U postgres -v owner_password=$DB_OWNER_PASSWORD -v app_password=$DB_APP_PASSWORD \
     -v db=teamsec -v db_test=teamsec_test -f deploy/init.sql
python manage.py migrate --database owner
python manage.py seed_demo
python manage.py collectstatic --noinput
```

Sonra üç terminalde (her birinde `.env` yüklü):

```sh
uvicorn external_bank.app:app --port 9000
gunicorn config.wsgi --threads 4 --timeout 600
python manage.py run_worker
```
</details>

## Testler

```sh
cargo test --manifest-path adapter/rust_core/Cargo.toml   # normalizasyon, her kural için test
pytest                                                    # API, izolasyon, sync, LLM
```

`pytest` gerçek PostgreSQL ister (`teamsec_test` veritabanı, kurulumda oluşur). RLS, COPY ve transaction projenin temelidir, mock ile kanıtlanamaz. LLM testleri sahte model kullanır, dış servise bağlanmaz.

Case dokümanındaki 4 senaryo: [tests/test_scenarios.py](tests/test_scenarios.py).

## Multi-tenant kararı

**Ortak tablo + bankaya göre partition + Row-Level Security (RLS).**

| | Ortak tablo + partition + RLS | Banka başına şema |
|---|---|---|
| Sorgu hızı | Sadece ilgili partition okunur | Tablo zaten ayrı |
| İzolasyon | Veritabanı kuralı, tek yerde | Güçlü, ama her bankaya ayrı DB yetkisi gerekir |
| Tablo değişikliği | Bir kez | Her banka için ayrı |
| Banka bazında yedek | Daha zahmetli | Kolay |
| Django | Doğal çalışır | Ek paket ister |

Yük konusunda iki tasarım da aynı sunucuyu kullanır. Partition, bir bankanın yüklemesini kendi tablosunda tutar. Az sayıda büyük banka olsaydı ve sözleşme ayrı yedek isteseydi ayrı şemayı seçerdik.

İzolasyon iki katmanlıdır:

1. **API:** Banka kimliği token'dan gelir. `tenant_id` parametresi sadece karşılaştırılır, farklıysa 403 döner.
2. **Veritabanı:** Kod `WHERE` yazmayı unutsa bile RLS başka bankanın satırını göstermez.

## API

Token al:

```sh
TOKEN=$(curl -s localhost:8000/api/auth/token -H 'Content-Type: application/json' \
  -d '{"username":"bank001","password":"..."}' | python3 -c 'import json,sys;print(json.load(sys.stdin)["token"])')
AUTH="Authorization: Bearer $TOKEN"
```

Dosya yükle (`-T` dosyayı belleğe almadan gönderir):

```sh
curl -T retail_credit.csv "localhost:8000/api/upload?loan_type=RETAIL&dataset=credits" -H "$AUTH"
curl -T retail_payment_plan.csv "localhost:8000/api/upload?loan_type=RETAIL&dataset=payments" -H "$AUTH"
# Sadece değişen satırlar:
curl -X PATCH -T delta.csv "localhost:8000/api/upload?loan_type=RETAIL&dataset=credits" -H "$AUTH"
```

Sync başlat. Cevap 202'dir, iş arka planda çalışır:

```sh
curl localhost:8000/api/sync -H "$AUTH" -H 'Content-Type: application/json' \
  -d '{"tenant_id":"BANK001","loan_type":"RETAIL"}'
curl localhost:8000/api/sync/<id> -H "$AUTH"     # durum ve doğrulama hataları
```

| Endpoint | İş |
|---|---|
| `POST /api/auth/token` | Token verir |
| `PUT, PATCH /api/upload?loan_type=&dataset=` | CSV'yi bankaya yükler ya da günceller |
| `POST /api/sync` | Sync'i sıraya koyar. `"force": true` aynı sürümü tekrar yükler |
| `GET /api/sync?loan_type=`, `GET /api/sync/<id>` | Son sync'ler, tek sync, hataları ve dosyadan örnek satırlar |
| `GET /api/data?tenant_id=&loan_type=` | Veri. `dataset`, `limit` (en çok 1000), `after`, `loan_account_number` |
| `GET /api/profiling?tenant_id=&loan_type=` | İstatistikler |
| `GET /api/summary?loan_type=` | Grafik verisi |
| `GET /api/category-mappings` | LLM eşleme kaydı |
| `GET /api/column-mappings` | Sütun adı önerileri ve kararlar |
| `POST /api/column-mappings/<id>` | Öneriyi onayla, düzelt ya da reddet: `{"accept": true, "target": "..."}` |

Sonraki sayfa için cevaptaki `next_after` değerini `after` olarak gönder. Tutarlar JSON'da metindir, böylece kuruş kaybı olmaz. Her kayıttaki `bank_row`, bankanın gönderdiği değerlerdir. Dosyada adı farklı olan sütunlar `column_names` alanındadır.

## Oran birimi ayarı

Bir bankanın oranlarında birim yazmıyorsa ve sütunda 1'in altında ve üstünde değerler karışıksa yükleme reddedilir. Bankanın birimini `.env` dosyasına yaz:

```sh
BANK_RATE_UNITS=BANK001=percent,BANK002=fraction
```

## LLM ile kategori eşleme (bonus)

`ANTHROPIC_API_KEY` ve `OPENAI_API_KEY` boşsa kapalıdır. İkisi de doluysa Anthropic kullanılır. Kural tablosunda olmayan durum değerleri ("KPL", "Kapandı") için çalışır.

- **Neden sadece kategori değeri gönderiliyor?** Kredi ve müşteri verisi banka sırrıdır ve eşleme için gerekmez. İstekte sadece bu kelime vardır.
- Müşteri adı yanlışlıkla durum sütununa düşebilir. Bu yüzden değer ancak şu üç şartla gönderilir:
  - Tek ve kısa bir kelimedir. Ad soyad, cümle ve müşteri numarası gönderilmez.
  - Dosyada en az 3 satırda geçer. Kategori tekrar eder, kişisel bilgi genelde etmez.
  - Dosyada başka hata yoktur.
- Kalan risk: en az 3 satırda geçen tek kelimelik bir ad bu filtreden geçer.
- LLM'e ulaşılamazsa yükleme reddedilir, worker aynı dosyayı 5 dakika sonra tekrar dener.
- Cevap `ACTIVE`, `CLOSED`, `DEFAULTED` listesinde değilse kabul edilmez. Değer `UNKNOWN` olur ve yükleme reddedilir.
- Her değer modele bir kez sorulur. Cevap, zamanıyla birlikte kaydedilir ve arayüzde görünür.

## LLM ile sütun adı eşleme

Dosyada tanınmayan ve eksik sütun varsa çalışır. LLM sadece sütun adlarını görür ve öneri yapar. Sütun adı kredi ya da müşteri verisi değildir. Uzun ya da dört haneli sayı içeren adlar gönderilmez, çünkü başlıksız bir dosyada ilk satır müşteri verisi olabilir. Kararı `adapter/columns.py` verir:

1. **İsim:** iki ad aynı anlama gelir ve bu anlam tek bir alana uyar. `kalan_taksit` → `paid_installment_count` burada durur.
2. **Değer:** Rust motoru sütunu yeni adıyla okur. Tip ya da değer hatası olmamalıdır.

İki kontrolden de geçen öneri kabul edilir. Diğerleri "AI eşlemeleri" sekmesinde kullanıcıyı bekler. Karar banka ve dosya yapısına göre saklanır, aynı yapı için LLM tekrar çağrılmaz. `loan_account_number` ve `installment_number` adları değişemez, çünkü banka servisi bu sütunlar olmadan dosyayı kabul etmez.

## 200 MB testi

```sh
python scripts/multiply_csv.py retail_credit.csv retail_payment_plan.csv /tmp/big 9
```

2 çekirdekli bir makinede ölçülen sonuç: 209 MB ödeme planı + 35 MB kredi dosyası (2.424.978 + 228.870 satır).

| | |
|---|---|
| Sync süresi (indirme + doğrulama + yükleme) | 55-62 sn |
| Worker'ın en yüksek belleği | 171 MB |
| Banka servisinin en yüksek belleği | 55 MB |
