# AI kullanım raporu

## Araçlar

- **Claude (Opus 5.6):** veri analizi, tasarım seçenekleri, kodun, testlerin ve belgelerin ilk hali
- **Ayrı Claude ajanları:** kodu yazan konuşmayı görmeden PR incelemesi
- **Claude Code:** yerel kurulum, tarayıcı testi, OpenAI desteği

Tasarım ve veri kararlarını karşılıklı konuşarak verdik.

## Önemli prompt'lar

Düzenlenmiş özetlerdir, birebir alıntı değildir.

| İstek | Sonuç |
|---|---|
| Kod yazmadan önce temel tasarım kararlarını birlikte değerlendirelim. | 5 karar için ikişer seçenek ve birer öneri |
| Ortak tablo yük altında yavaşlar mı? Banka başına şema ile karşılaştır. | Bankaya göre partition eklendi |
| Banka kimliği istek parametresinden alınmamalı. | Kimlik token'dan gelir |
| Bağımsız bir ajanla PR incelemesi yaptır. | 7 önemli hata bulundu ve düzeltildi |

## AI'ın hatalı veya riskli önerileri

| Sorun | Çözüm |
|---|---|
| Düzeltme, bankanın gönderdiği ilk değeri siliyordu | `fixed_` sütunları ve `bank_row` eklendi |
| Taksit süresi takvim ayı sayılarak yanlış hesaplandı | Ham satırlara bakıldı, gün farkıyla yeniden hesaplandı |
| Yarıda kesilen yükleme tam dosya sayılıyordu | Bayt sayısı `Content-Length` ile karşılaştırılır |
| Ödeme planı olmayan kredi sadece uyarıydı | Artık hata, yükleme reddedilir |
| 13 doğrulama kuralı kapatılınca bile testler geçiyordu | Her kurala test yazıldı |

## Çıktı nasıl doğrulandı?

- Rust ve Python testleri gerçek PostgreSQL ile çalışır.
- Kurallar bilerek tek tek kapatıldı, testler hepsini yakaladı.
- Uyarı sayıları ayrı bir pandas betiğiyle karşılaştırıldı.
- 209 MB dosya ile süre ve bellek ölçüldü.
- Yükleme, hatalı dosya ve OpenAI eşlemesi tarayıcıda denendi.

## Kendi incelemem

<!-- ŞABLON: köşeli parantezleri doldur, yapmadığın maddeyi sil, sonra bu satırı sil. -->

- **Okuduğum dosyalar:** [örnek: `adapter/sync.py`, `adapter/tenancy.py`]
- **Elle denediklerim:** [örnek: hatalı dosya yükleme, başka bankanın verisine erişim]
- **Değiştirdiğim veya değiştirttiğim yer:** [ne, neden]
- **Verdiğim kararlar:** Bankanın gönderdiği değerler saklanır. Taksit sayısında ödeme planı esas alınır. [ekle / düzelt]
