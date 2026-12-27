# AI kullanım raporu

## Araçlar

| Araç | İş |
|---|---|
| Claude (Opus 5.6, claude.ai) | Veri analizi, tasarım seçenekleri, kodun, testlerin ve bu dokümanların yazılması |
| Claude Code (Opus 5.6) | Yerel kurulum, tarayıcı testi, OpenAI desteği ve testleri, bu rapordaki prompt özetlerinin düzenlenmesi |
| Ayrı bir Claude ajanı (Opus 5.6) | Tarafsız PR incelemesi. Kodu yazan sohbeti görmedi, sadece case dokümanını, kodu ve veriyi aldı |

Kodun ilk halini Claude yazdı. Kararları karşılıklı konuşarak verdik.

## Önemli prompt'lar

Aşağıdaki metinler, konuşmadaki isteklerin düzenlenmiş özetidir. Birebir alıntı değildir.

| Konu | İstek | Sonuç |
|---|---|---|
| Tasarım kararları | Private bir repo aç. Kod yazmadan önce temel tasarım kararlarını birlikte değerlendirelim. | Claude 5 karar için ikişer seçenek ve birer öneri sundu |
| Yük ve ölçek | Ortak tablo, yoğun işlem altında yavaşlar mı? Banka başına ayrı şema ile artılarını ve eksilerini karşılaştır. | Tasarıma bankaya göre partition eklendi |
| Tenant kimliği | Banka kimliği istek parametresinden alınmamalı. İzolasyonu endpoint seviyesinde sağla. | Kimlik token'dan gelir. Case'deki `tenant_id` parametresi sadece karşılaştırılır |
| Tarafsız inceleme | Kodu yazan konuşmadan bağımsız bir ajan başlat ve PR incelemesi yaptır. | Birleştirmeden önce 7 önemli hata bulundu ve düzeltildi |

## AI'ın yanlış, eksik veya riskli önerileri

| Sorun | Nasıl fark edildi | Çözüm |
|---|---|---|
| İlk öneri düz bir ortak tabloydu. Yük altında bir bankanın yüklemesi diğerlerinin tablosunu da büyütürdü | Berkay yükü sordu | Bankaya ve kredi tipine göre partition |
| Düzeltme, bankanın ilk değerini siliyordu | Berkay'ın kararı: banka verisi mutlaka saklanmalı | `fixed_` sütunları ve `bank_row` |
| Yanlış şifre 401 yerine 403 dönüyordu | Otomatik test | `TokenView` düzeltildi |
| AI, taksit süresini takvim ayı sayarak hesapladı ve kredilerin %3'ünde kredi dosyasını haklı gösterdi. `LOAN_004692` planında Temmuz ayında iki taksit var, yöntem yanlıştı | Berkay ham satırları istedi, örnek satırlarda görüldü | Gün farkıyla yeniden hesaplandı: oran %1,3 |
| LLM filtresi iki kelimelik bir müşteri adını kategori sanabiliyordu. Kayık bir satırda ad dış servise giderdi | Claude, kendi kodunu ikinci kez incelerken | Dosyada başka hata varsa model çağrılmaz, testi eklendi |

### Tarafsız incelemenin bulduğu hatalar

İlk sürümde bütün testler geçiyordu ve CI yeşildi. Buna rağmen ikinci ajan, sistemi çalıştırıp bozmayı deneyerek şunları buldu:

| AI'ın hatası | Düzeltme |
|---|---|
| Yarıda kesilen yükleme tam dosya sayılıyordu. 2.000 ödemenin 997'si "başarılı" yüklendi | Gelen bayt sayısı `Content-Length` ile karşılaştırılır |
| Ödeme planı olmayan kredi sadece uyarıydı. Yarım ödeme dosyası yüklenebiliyordu | `NO_PAYMENT_PLAN`, `PLAN_HAS_GAPS`, `PLAN_ENDS_EARLY` artık hata |
| Ticari dosya bireysel olarak yüklenebiliyordu | Sütun adları kontrol edilir |
| Tek bir yüksek oran, bütün sütunu 100'e böldürüyordu | Karışık sütun hatadır, birim ayardan verilir |
| 13 doğrulama kuralı kapatılınca bile testler geçiyordu | Her kurala test yazıldı |
| Bir bankanın bozuk cevabı diğer bankaların kontrolünü durduruyordu | Hata banka bazında yakalanır |
| Bankadaki satır güncelleme, başlığında boşluk olan dosyada veriyi siliyordu | Başlık her yerde aynı şekilde okunur |

**Ders:** Testlerin geçmesi, testlerin iyi olduğunu göstermez. Bu yüzden düzeltmeden sonra kod bilerek bozuldu: 35 Rust kuralı ve Python tarafında 22 kontrol teker teker kapatıldı. Testler hepsini yakaladı.

## AI ile birlikte verilen veri kararı

AI, taksit sayılarını ödeme planından düzelten kuralı yazdı ve bunun iddialı bir karar olduğunu belirtti. Berkay kabul etmeden önce örnek ve ham satır istedi. Berkay'ın değerlendirmesi:

> Kredi dosyası kendi içinde bile tutarsız duruyor. İlk ödeme ve vade tarihleri ise ödeme planıyla örtüşüyor. Ay hesabı yapınca da ödeme planı doğru görünüyor. Sonuç olarak krediler eşleştiği takdirde ödeme planını doğru kabul edebiliriz, ancak bunu raporda belirtelim.

AI'ın ilk kodu bankanın taksit sayısını düzeltilmiş sayıyla değiştiriyordu ve ilk değer ambarda kalmıyordu. Berkay bunu kabul etmedi:

> Veride bulunan bankanın satırları ve değerleri mutlaka saklanmalı. Bizden istenen görevi fixed, normalized vb. bir isimle bir sütun oluşturarak tamamlayalım.

Sonuç: `fixed_` sütunları ve bankanın satırını olduğu gibi tutan `bank_row` eklendi (migration `0003`).

Sayılar ve sınırlar: [Architecture.md](Architecture.md), "Taksit sayılarında ödeme planı esas alınır".

## Çıktı nasıl doğrulandı?

- **Bağımsız sayım:** Uyarı sayıları ayrı bir pandas betiğiyle karşılaştırıldı. Kalan borç uyarıları (1.447 + 1.555) ve ilk ödeme uyarıları (1.274) aynı çıktı.
- **Testler:** Case'deki 4 senaryo ve izolasyon testleri gerçek PostgreSQL ile çalışır.
- **İstatistik:** Rust'ın hesapladığı min, max, ortalama ve standart sapma PostgreSQL sonucuyla karşılaştırılır.
- **Büyük dosya:** 209 MB ile süre ve bellek ölçüldü.
- **Kodu bilerek bozma:** Kurallar teker teker kapatıldı, testlerin bunu yakaladığı görüldü.
- **Tarayıcı:** Yükleme, hatalı dosya ve eski verinin korunması arayüzden denendi.
- **LLM:** Sentetik dosyadaki `Kapandı` ve `Takipte` değerleri gerçek OpenAI anahtarıyla eşlendi (`CLOSED`, `DEFAULTED`).

## Berkay'ın doldurması gereken kısım

> Teslimden önce bu bölümü kendi cümlelerinle yaz ve bu notu sil.

- **Kendi incelemem:** TODO. Hangi dosyaları okudun, neyi değiştirdin?
- **AI'a katılmadığım yer:** TODO.
- **Bilinçli olarak AI kullanmadığım kısımlar:** TODO
