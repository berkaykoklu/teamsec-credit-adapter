# AI kullanım raporu

## Araçlar

- **Claude (Opus 5.6):** veri analizi, tasarım seçenekleri, kodun, testlerin ve belgelerin ilk hali
- **Ayrı Claude ajanları:** kodu yazan konuşmayı görmeden PR incelemesi
- **Claude Code:** yerel kurulum, tarayıcı testi, OpenAI desteği, doğrulama ekranındaki örnekler, sütun adı eşleme

Tasarım ve veri kararlarını karşılıklı konuşarak verdik.

## Önemli prompt'lar

Düzenlenmiş özetlerdir, birebir alıntı değildir.

| İstek | Sonuç |
|---|---|
| Kod yazmadan önce temel tasarım kararlarını birlikte değerlendirelim. | 5 karar için ikişer seçenek ve birer öneri |
| Ortak tablo yük altında yavaşlar mı? Banka başına şema ile karşılaştır. | Bankaya göre partition eklendi |
| Banka kimliği istek parametresinden alınmamalı. | Kimlik token'dan gelir |
| Bağımsız bir ajanla PR incelemesi yaptır. | 7 önemli hata bulundu ve düzeltildi |
| Doğrulama ekranı uyarıları dosyadan örnekle göstersin. Kullanıcı sorunu başka türlü anlayamaz. | Her kural için açıklama, ham CSV satırı ve işaretli hücre |
| LLM'in sütun eşleme önerisini doğrudan kabul etme. Ad, tip ve değer kontrolü ekle, şüpheliyi kullanıcıya sor, sonucu sakla. | LLM önerir, sabit kurallar karar verir. 10 doğru ve 10 hatalı eşleştirme testi |

## AI'ın hatalı veya riskli önerileri

| Sorun | Çözüm |
|---|---|
| Düzeltme, bankanın gönderdiği ilk değeri siliyordu | `fixed_` sütunları ve `bank_row` eklendi |
| Taksit süresi takvim ayı sayılarak yanlış hesaplandı | Ham satırlara bakıldı, gün farkıyla yeniden hesaplandı |
| Yarıda kesilen yükleme tam dosya sayılıyordu | Bayt sayısı `Content-Length` ile karşılaştırılır |
| Ödeme planı olmayan kredi sadece uyarıydı | Artık hata, yükleme reddedilir |
| 13 doğrulama kuralı kapatılınca bile testler geçiyordu | Her kurala test yazıldı |
| Örnek satır numarası, CSV'de boş satır varsa yanlıştı | Banka servisi gerçek satır numarasını gönderir |
| `anapara_bakiyesi`, taksitin anapara payı olarak otomatik kabul edilebiliyordu | İsim kuralı düzeltildi, test eklendi |

## Çıktı nasıl doğrulandı?

- Rust ve Python testleri gerçek PostgreSQL ile çalışır.
- Kurallar bilerek tek tek kapatıldı, testler hepsini yakaladı.
- Uyarı sayıları ayrı bir pandas betiğiyle karşılaştırıldı.
- 209 MB dosya ile süre ve bellek ölçüldü.
- Yükleme, hatalı dosya, OpenAI eşlemesi ve doğrulama örnekleri tarayıcıda denendi.
- Ekrandaki örnek satır numaraları CSV dosyalarıyla karşılaştırıldı.
- Sütun eşleme, gerçek OpenAI modeliyle 28 sütun adında denendi: 25 beklenen cevap, 2 cevapsız, 1 yanlış. Yanlış öneri isim kontrolünden geçmedi.

## Kendi incelemem

- **İncelediğim dosyalar:** `adapter/sync.py`, `adapter/warehouse.py`, `adapter/tenancy.py`, `adapter/llm.py` ve Rust çekirdeğindeki normalizasyon ve doğrulama akışı.
- **Elle denediklerim:** Hatalı dosya yükleme, doğrulama ekranındaki hata örnekleri, LLM ile sütun eşleme ve yükleme sonrasında verilerin doğru şekilde ambara aktarılması. Tarayıcı üzerinden farklı senaryoları kontrol ettim.
- **Değiştirdiğim veya değiştirttiğim yer:** Doğrulama ekranı. Sadece hata kodu göstermek kullanıcı için yeterli değildi. Her hatanın hangi satırdan kaynaklandığını, ham veriyi ve sorunlu hücreyi gösterecek şekilde geliştirilmesini istedim. Ayrıca sütun eşlemede LLM önerilerinin doğrudan kabul edilmemesini sağladım.
- **Verdiğim kararlar:** Bankanın gönderdiği ham verinin hiçbir zaman kaybolmaması gerektiğine karar verdim. Bu yüzden orijinal ve düzeltilmiş değerleri ayrı tuttum. Taksit sayılarında ödeme planını esas aldım. Finansal toplamları etkileyebilecek eksik verilerin uyarı değil, yüklemeyi reddeden hata olması gerektiğini belirledim. LLM’in karar verici değil, öneri sunan bir bileşen olarak kalmasını tercih ettim.
