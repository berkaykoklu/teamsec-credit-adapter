# AI kullanımı

Bu projede Claude ve Claude Code kullandım. Veri analizini, kodun, testlerin ve belgelerin ilk halini onlarla hazırladım. Kodu yazan konuşmayı görmeyen ayrı Claude ajanlarına da inceleme yaptırdım.

## Önemli prompt'lar (özet)

1. "Kod yazmadan önce tasarım kararlarını birlikte değerlendirelim."
2. "Bağımsız bir ajanla PR incelemesi yaptır."
3. "Uyarıları dosyadan örnekle göster, kullanıcı sorunu başka türlü anlayamaz."
4. "LLM'in sütun önerisini doğrudan kabul etme, şüpheliyi kullanıcıya sor."

## AI'ın hataları

İlk kod taksit sayısını düzeltirken bankanın gönderdiği değeri siliyordu. Bunu kabul etmedim, şimdi iki değer ayrı sütunlarda duruyor. Taksit süresini de takvim ayı sayarak yanlış hesaplamıştı. Ham satırları isteyince fark ettik ve gün farkıyla yeniden hesaplattım. Testler yeşildi ama bağımsız inceleme, 13 kural kapatılınca bile geçtiklerini gösterdi. Bunun üzerine her kurala test eklendi.

## Nasıl doğruladım?

Testler gerçek PostgreSQL ile çalışıyor. Kuralları tek tek kapatarak testlerin bunu yakaladığını gördük, uyarı sayılarını da ayrı bir betikle karşılaştırdık. Sync, veri ambarı, banka izolasyonu, LLM ve Rust doğrulama kodunu inceledim. Tarayıcıda hatalı dosya yükledim, hata örneklerine ve sütun eşlemeye baktım, verinin ambara doğru geçtiğini kontrol ettim.

## Kararlarım

Bankanın ham verisi hiçbir zaman kaybolmamalı. Taksit sayılarında ödeme planını esas aldım. Finansal toplamları etkileyebilecek eksik veri uyarı olarak geçmiyor, yüklemeyi durduruyor. LLM'i de karar veren değil, öneri sunan bir parça olarak bıraktım.
