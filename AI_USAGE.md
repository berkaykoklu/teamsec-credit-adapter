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
| Yanlış şifre 401 yerine 403 dönüyordu | Otomatik test | `TokenView` düzeltildi |
| LLM filtresi iki kelimelik bir müşteri adını kategori sanabiliyordu. Kayık bir satırda ad dış servise giderdi | Claude, kendi kodunu ikinci kez incelerken | Dosyada başka hata varsa model çağrılmaz, testi eklendi |

## Çıktı nasıl doğrulandı?

- **Bağımsız sayım:** Uyarı sayıları ayrı bir pandas betiğiyle karşılaştırıldı. Kalan borç uyarıları (1.447 + 1.555) ve ilk ödeme uyarıları (1.274) aynı çıktı.
- **Testler:** Case'deki 4 senaryo ve izolasyon testleri gerçek PostgreSQL ile çalışır.
- **İstatistik:** Rust'ın hesapladığı min, max, ortalama ve standart sapma PostgreSQL sonucuyla karşılaştırılır.
- **Büyük dosya:** 209 MB ile süre ve bellek ölçüldü.
- **Tarayıcı:** Yükleme, hatalı dosya ve eski verinin korunması arayüzden denendi.

## Berkay'ın doldurması gereken kısım

> Teslimden önce bu bölümü kendi cümlelerinle yaz ve bu notu sil.

- **Kendi incelemem:** TODO. Hangi dosyaları okudun, neyi değiştirdin?
- **AI'a katılmadığım yer:** TODO. Örnek soru: Taksit sayısının plandan düzeltilmesi doğru mu, yoksa sadece uyarı mı olmalı?
- **Bilinçli olarak AI kullanmadığım kısımlar:** TODO
