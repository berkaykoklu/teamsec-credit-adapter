# AI kullanım raporu

## Araçlar

| Araç | İş |
|---|---|
| Claude (Opus 5.6, claude.ai) | Veri analizi, tasarım seçenekleri, kodun, testlerin ve bu dokümanların yazılması |

Kodun ilk halini Claude yazdı. Kararları karşılıklı konuşarak verdik.

## Önemli prompt'lar

1. **Başlangıç:** "Evet bir private repo başlat benim githubda ve brainstorming yapalım birlikte."
   Claude kod yazmadan önce 5 karar için iki seçenek ve bir öneri sundu.
2. **Yük sorusu:** "Ortak tablo olursa database'de çok yüklü işlemlerde yavaşlık olmaz mı? Ayrı şema daha mantıklı değil mi, bana pros cons sıralar mısın?"
   Sonuç: tasarıma bankaya göre partition eklendi.
3. **Tenant kimliği:** "İzolasyon endpoint'te tenant id ile sağlandığı takdirde başka bankaların verilerini göremezler, zaten tenant id bir parametre olmaz."
   Sonuç: banka kimliği token'dan gelir. Case'deki `tenant_id` parametresi sadece karşılaştırılır.

## AI'ın yanlış, eksik veya riskli önerileri

| Sorun | Nasıl fark edildi | Çözüm |
|---|---|---|
| İlk öneri düz bir ortak tabloydu. Yük altında bir bankanın yüklemesi diğerlerinin tablosunu da büyütürdü | Berkay yükü sordu | Bankaya ve kredi tipine göre partition |
| Düzeltme, bankanın ilk değerini siliyordu | Berkay'ın kararı: banka verisi mutlaka saklanmalı | `fixed_` sütunları ve `bank_row` |
| Yanlış şifre 401 yerine 403 dönüyordu | Otomatik test | `TokenView` düzeltildi |
| AI, taksit süresini takvim ayı sayarak hesapladı ve kredilerin %3'ünde kredi dosyasını haklı gösterdi. `LOAN_004692` planında Temmuz ayında iki taksit var, yöntem yanlıştı | Berkay ham satırları istedi, örnek satırlarda görüldü | Gün farkıyla yeniden hesaplandı: oran %1,3 |
| LLM filtresi iki kelimelik bir müşteri adını kategori sanabiliyordu. Kayık bir satırda ad dış servise giderdi | Claude, kendi kodunu ikinci kez incelerken | Dosyada başka hata varsa model çağrılmaz, testi eklendi |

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
- **Tarayıcı:** Yükleme, hatalı dosya ve eski verinin korunması arayüzden denendi.

## Berkay'ın doldurması gereken kısım

> Teslimden önce bu bölümü kendi cümlelerinle yaz ve bu notu sil.

- **Kendi incelemem:** TODO. Hangi dosyaları okudun, neyi değiştirdin?
- **AI'a katılmadığım yer:** TODO.
- **Bilinçli olarak AI kullanmadığım kısımlar:** TODO
