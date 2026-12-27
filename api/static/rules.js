"use strict";
// Explains each validation rule to the user of the bank. app.js shows it with the source rows.
//
// what: what the rule found. fix: what the user can do.
// bad: columns with the problem (default: the field of the issue). compare: columns it is compared with.
// say(v, ex, plan): one sentence about this example. v = the source row, plan = the plan rows in order.
// mark(plan, ex): plan rows to highlight in the column `planColumn`.

const COLUMN_NAMES = {
  loan_account_number: "Kredi no", customer_id: "Müşteri no", customer_type: "Müşteri tipi", loan_status_code: "Kredi durumu",
  days_past_due: "Gecikme günü", final_maturity_date: "Vade tarihi", total_installment_count: "Toplam taksit",
  outstanding_installment_count: "Kalan taksit", paid_installment_count: "Ödenen taksit", first_payment_date: "İlk ödeme tarihi",
  original_loan_amount: "İlk tutar", outstanding_principal_balance: "Kalan anapara", nominal_interest_rate: "Faiz oranı",
  total_interest_amount: "Toplam faiz", kkdf_rate: "KKDF oranı", kkdf_amount: "KKDF tutarı", bsmv_rate: "BSMV oranı", bsmv_amount: "BSMV tutarı",
  grace_period_months: "Ödemesiz dönem (ay)", installment_frequency: "Taksit sıklığı", loan_start_date: "Başlangıç tarihi",
  loan_closing_date: "Kapanış tarihi", internal_rating: "İç derecelendirme", external_rating: "Dış derecelendirme", insurance_included: "Sigorta",
  customer_district_code: "İlçe", customer_province_code: "İl", loan_product_type: "Ürün tipi", loan_status_flag: "Durum bayrağı",
  customer_region_code: "Bölge", sector_code: "Sektör", internal_credit_rating: "İç kredi notu", default_probability: "Temerrüt olasılığı",
  risk_class: "Risk sınıfı", customer_segment: "Segment",
  installment_number: "Taksit no", scheduled_payment_date: "Planlanan tarih", actual_payment_date: "Ödeme tarihi", installment_amount: "Taksit tutarı",
  principal_component: "Anapara payı", interest_component: "Faiz payı", kkdf_component: "KKDF payı", bsmv_component: "BSMV payı",
  installment_status: "Taksit durumu", remaining_principal: "Kalan anapara", remaining_interest: "Kalan faiz", remaining_kkdf: "Kalan KKDF",
  remaining_bsmv: "Kalan BSMV", _extra: "Fazla değerler",
};
const columnName = (c) => COLUMN_NAMES[c] ?? c;
const orEmpty = (v) => (v === undefined || v === null || v.trim() === "" ? "(boş)" : v);
const counts = (s) => (/total=(\d+) open=(\d+) paid=(\d+)/.exec(s ?? "") ?? []).slice(1).map(Number);
/** "2025-02-08", "20250208" and "08.02.2025" give the same key. */
function dateKey(s) {
  const p = s?.match(/\d+/g) ?? [];
  return p.length === 3 && p[0].length < 3 ? p[2] + p[1].padStart(2, "0") + p[0].padStart(2, "0") : p.join("");
}
const byDate = (plan) => plan.filter((r) => dateKey(r.values.scheduled_payment_date))
  .sort((a, b) => dateKey(a.values.scheduled_payment_date).localeCompare(dateKey(b.values.scheduled_payment_date)));
const COUNT_COLUMNS = ["total_installment_count", "outstanding_installment_count", "paid_installment_count"];
const cellSays = (v, ex) => `${columnName(ex.field)} alanında “${orEmpty(v[ex.field])}” yazıyor.`;
const CHECK_CELL = "Dosyada işaretli hücreyi düzelt ve dosyayı tekrar yükle.";

const RULES = {
  MISSING_REQUIRED: { what: "Bu alan zorunlu ama dosyada boş.", fix: "İşaretli hücreyi doldur ve dosyayı tekrar yükle.",
    say: (v, ex) => `${columnName(ex.field)} hücresi boş.` },
  INVALID_DATE: { what: "Değer gerçek bir tarih değil ya da formatı tanınmıyor.", fix: "Tarihi 20250131, 31.01.2025 ya da 2025-01-31 şeklinde yaz.", say: cellSays },
  INVALID_NUMBER: { what: "Bu alanda sayı olmalı ama değer sayı değil.", fix: CHECK_CELL, say: cellSays },
  AMBIGUOUS_NUMBER: { what: "Sayı iki farklı şekilde okunabilir: “1.234” hem bin iki yüz otuz dört hem 1,234 olabilir. Tahmin etmiyoruz.",
    fix: "Binlik ayırıcı kullanma ya da ondalık kısmı da yaz: 1234 veya 1.234,00.", say: cellSays },
  NEGATIVE_VALUE: { what: "Bu alan sıfırdan küçük olamaz.", fix: CHECK_CELL, say: cellSays },
  OUT_OF_RANGE: { what: "Değer bu alan için kabul edilen aralığın dışında.", fix: "Birimi ve basamak sayısını kontrol et, sonra dosyayı tekrar yükle.", say: cellSays },
  INVALID_TEXT: { what: "Metin 100 karakterden uzun ya da görünmeyen karakter içeriyor.", fix: CHECK_CELL, say: cellSays },
  UNKNOWN_CODE: { what: "Bu kod, alanın kabul edilen kod listesinde yok.", fix: "Kodu banka kod listesiyle karşılaştır.", say: cellSays },
  UNKNOWN_CATEGORY: { what: "Bu durum kelimesinin anlamını bilmiyoruz. Açık, kapalı ya da temerrüt olduğuna karar veremedik.",
    fix: "Bilinen bir değer kullan: A (açık), K (kapalı) ya da Takip (temerrüt).", say: cellSays },
  INVALID_ROW: { what: "Satır okunamadı. Genelde bir değerin içinde fazladan ayırıcı (;) vardır.", fix: "Satırdaki ayırıcı sayısını başlık satırıyla karşılaştır.",
    bad: ["_extra"], say: (v, ex) => (v._extra ? "Satırda, başlıktaki sütunlardan fazla değer var." : `Okuma hatası: ${ex.raw ?? ""}`) },
  EMPTY_DATASET: { what: "Dosyada başlık dışında satır yok.", fix: "Doğru dosyayı seçtiğini kontrol et." },
  ORPHAN_PAYMENT: { what: "Ödeme planında bir kredi var ama kredi dosyasında bu kredi yok.", fix: "Eksik krediyi kredi dosyasına ekle ya da bu ödemeyi çıkar.",
    say: (v, ex) => `${ex.key} numarası kredi dosyasında bulunamadı.` },
  DUPLICATE_LOAN: { what: "Aynı kredi numarası dosyada birden fazla satırda var. Hangisinin doğru olduğunu bilemeyiz.", fix: "Fazla satırı sil.",
    compare: ["customer_id", "original_loan_amount", "outstanding_principal_balance"], say: (v, ex) => `${ex.key} birden fazla satırda geçiyor.` },
  DUPLICATE_INSTALLMENT: { what: "Aynı kredinin aynı taksiti ödeme planında birden fazla satırda var.", fix: "Fazla satırı sil.",
    planColumn: "installment_number", mark: (plan, ex) => plan.filter((r) => r.values.installment_number?.trim() === ex.raw),
    say: (v, ex) => `${ex.key} kredisinin ${ex.raw}. taksiti tekrar ediyor.` },
  MATURITY_BEFORE_START: { what: "Vade tarihi, kredinin başlangıcından önce.", fix: "İki tarihi kontrol et.", compare: ["loan_start_date"],
    say: (v) => `Vade ${v.final_maturity_date}, başlangıç ${v.loan_start_date}.` },
  FIRST_PAYMENT_BEFORE_START: { what: "İlk ödeme tarihi, kredinin başlangıcından önce.", fix: "İki tarihi bankayla kontrol et.", compare: ["loan_start_date"],
    say: (v) => `İlk ödeme ${v.first_payment_date}, başlangıç ${v.loan_start_date}.` },
  BALANCE_ABOVE_ORIGINAL: { what: "Kalan anapara, kredinin ilk tutarından büyük. Normalde ödeme yapıldıkça azalır.",
    fix: "Tutarları bankayla kontrol et. Doğru değeri bilmediğimiz için veriyi değiştirmedik.", compare: ["original_loan_amount"],
    say: (v) => `Kalan anapara ${v.outstanding_principal_balance}, ilk tutar ise ${v.original_loan_amount}.` },
  INSTALLMENT_COUNT_FROM_PLAN: { what: "Kredi dosyasındaki taksit sayıları, ödeme planındaki satırlarla uyuşmuyor. Ödeme planı tam olduğu için onu esas aldık.",
    fix: "Bir şey yapman gerekmez. Bankanın sayısı saklandı, doğru sayı fixed_ sütunlarına yazıldı.",
    bad: COUNT_COLUMNS, onlyBad: (ex) => { const [a, b] = [counts(ex.raw), counts(ex.corrected)]; return COUNT_COLUMNS.filter((_, i) => a[i] !== b[i]); },
    say: (v, ex) => {
      const [a, b] = [counts(ex.raw), counts(ex.corrected)];
      return `Kredi dosyası: ${a[0]} taksit, ${a[2]} ödenmiş, ${a[1]} kalan. Ödeme planı: ${b[0]} taksit, ${b[2]} ödenmiş, ${b[1]} kalan.`;
    } },
  CATEGORY_MAPPED_BY_LLM: { what: "Bu durum kelimesi kural tablomuzda yoktu. AI, kelimeyi standart bir koda çevirdi.",
    fix: "Eşlemenin doğru olduğunu kontrol et. Hepsi “AI eşlemeleri” sekmesinde.", say: (v, ex) => `“${ex.raw}” değeri ${ex.corrected} olarak kaydedildi.` },
  NO_PAYMENT_PLAN: { what: "Kredinin ödeme planında hiç satırı yok. Bu, eksik dosya belirtisi olabilir.", fix: "Ödeme planı dosyasının tam olduğunu kontrol et.",
    say: (v, ex) => `${ex.key} için ödeme planında 0 satır bulundu.` },
  FIRST_PAYMENT_NOT_IN_PLAN: { what: "Kredi dosyasındaki ilk ödeme tarihi, ödeme planının ilk taksitiyle aynı değil.", fix: "Hangi tarihin doğru olduğunu bankaya sor. Veriyi değiştirmedik.",
    planColumn: "scheduled_payment_date", mark: (plan) => byDate(plan).slice(0, 1),
    say: (v, ex, plan) => `Kredi dosyası ${v.first_payment_date} diyor. Planın ilk taksiti ${byDate(plan)[0]?.values.scheduled_payment_date ?? "?"}.` },
  MATURITY_NOT_IN_PLAN: { what: "Kredi dosyasındaki vade tarihi, ödeme planının son taksitiyle aynı değil.", fix: "Hangi tarihin doğru olduğunu bankaya sor. Veriyi değiştirmedik.",
    planColumn: "scheduled_payment_date", mark: (plan) => byDate(plan).slice(-1),
    say: (v, ex, plan) => `Kredi dosyası ${v.final_maturity_date} diyor. Planın son taksiti ${byDate(plan).at(-1)?.values.scheduled_payment_date ?? "?"}.` },
  PLAN_HAS_GAPS: { what: "Ödeme planında aradan bir taksit eksik. Eksik taksit, eksik nakit akışı demektir.", fix: "Eksik taksit satırını ödeme planına ekle.",
    bad: [], planColumn: "installment_number", mark: () => [], gaps: true, say: (v, ex) => `${ex.key} planında atlanan taksit numarası var.` },
  PLAN_ENDS_EARLY: { what: "Ödeme planı, kredinin vade tarihinden önce bitiyor. Son taksitler eksik olabilir.", fix: "Ödeme planı dosyasının tam olduğunu kontrol et.",
    planColumn: "scheduled_payment_date", mark: (plan) => byDate(plan).slice(-1),
    say: (v, ex, plan) => `Vade ${v.final_maturity_date}. Planın son taksiti ${byDate(plan).at(-1)?.values.scheduled_payment_date ?? "?"}.` },
  RATE_UNIT_MIXED: { what: "Aynı sütunda hem 1'den büyük hem 1'den küçük oranlar var. “0,85” hem %0,85 hem %85 olabilir. Arada 100 kat fark olduğu için tahmin etmiyoruz.",
    fix: "Bütün sütunu aynı birimle gönder ya da bankanın birimini BANK_RATE_UNITS ayarına yaz.", say: (v, ex) => `${columnName(ex.field)} sütunundan örnek satırlar: birimler farklı görünüyor.` },
  RATE_UNIT_ASSUMED: { what: "Oranların birimi yazmıyor ve hepsi 0 ile 1 arasında. Ondalık kabul ettik: 0,85 = %85.", fix: "Banka yüzde gönderiyorsa BANK_RATE_UNITS ayarına “percent” yaz.",
    say: (v, ex) => `İlk örnek “${orEmpty(v[ex.field])}” olarak geldi.` },
  MISSING_COLUMN: { what: "Beklenen bir sütun dosyada yok. Yanlış kredi tipinin dosyası yüklenmiş olabilir.", fix: "Üstteki Bireysel / Ticari seçimini kontrol et. Sütunun adı farklıysa “AI eşlemeleri” sekmesinde onay bekleyen öneriye bak.",
    say: (v, ex) => `Dosyada ${ex.field} adlı sütun yok.` },
  UNKNOWN_COLUMN: { what: "Dosyada tanımadığımız bir sütun var. Bu sütunu kullanmadık.", fix: "Sütun adı yanlış yazılmışsa düzelt. Fazladan bir sütunsa bir şey yapma.",
    onlyBad: (ex) => [ex.raw], bad: [], say: (v, ex) => `Kullanılmayan sütun: ${ex.raw}.` },
  ROUNDED: { what: "Değerde sakladığımızdan fazla ondalık basamak var, değeri yuvarladık.", fix: "Genelde bir şey yapman gerekmez.", say: (v, ex) => `${ex.raw} değeri ${ex.corrected} olarak kaydedildi.` },
  CLOSED_WITH_BALANCE: { what: "Kredi kapalı görünüyor ama hâlâ borcu var.", fix: "Kredi durumunu ve kalan anaparayı bankayla kontrol et.", compare: ["loan_status_code"],
    say: (v) => `Durum “${v.loan_status_code}”, kalan anapara ${v.outstanding_principal_balance}.` },
  CLOSED_WITHOUT_DATE: { what: "Kredi kapalı görünüyor ama geçerli bir kapanış tarihi yok.", fix: "Kapanış tarihini bankadan iste.", compare: ["loan_status_code"],
    say: (v) => `Durum “${v.loan_status_code}”, kapanış tarihi: ${orEmpty(v.loan_closing_date)}.` },
  PAID_WITHOUT_DATE: { what: "Taksit ödenmiş görünüyor ama ödeme tarihi yok.", fix: "Ödeme tarihini bankadan iste.", compare: ["installment_status", "scheduled_payment_date"],
    say: (v) => `Taksit durumu “${v.installment_status}”, ödeme tarihi boş.` },
  OPEN_WITH_PAYMENT_DATE: { what: "Taksit açık görünüyor ama ödeme tarihi dolu.", fix: "Taksit durumunu bankayla kontrol et.", compare: ["installment_status", "scheduled_payment_date"],
    say: (v) => `Taksit durumu “${v.installment_status}”, ödeme tarihi ${v.actual_payment_date}.` },
};
