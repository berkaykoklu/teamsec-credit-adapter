"use strict";
// Bank text goes to the page only as textContent. This file does not use innerHTML.

const $ = (s) => document.querySelector(s);
const main = $("#main");
const state = { token: sessionStorage.getItem("token"), type: "RETAIL", tab: "overview", view: 0, charts: [] };

const LABELS = {
  // rules
  MISSING_REQUIRED: "Zorunlu alan boş", INVALID_DATE: "Geçersiz tarih", INVALID_NUMBER: "Geçersiz sayı",
  AMBIGUOUS_NUMBER: "Belirsiz sayı (1.234 bin mi, ondalık mı?)", NEGATIVE_VALUE: "Negatif değer",
  OUT_OF_RANGE: "Aralık dışı değer", INVALID_TEXT: "Geçersiz metin", UNKNOWN_CODE: "Tanınmayan kod",
  UNKNOWN_CATEGORY: "Tanınmayan durum değeri", INVALID_ROW: "Bozuk satır", EMPTY_DATASET: "Dosya boş",
  ORPHAN_PAYMENT: "Ödemenin kredisi yok", DUPLICATE_LOAN: "Tekrar eden kredi", DUPLICATE_INSTALLMENT: "Tekrar eden taksit",
  MATURITY_BEFORE_START: "Vade, başlangıçtan önce", FIRST_PAYMENT_BEFORE_START: "İlk ödeme, başlangıçtan önce",
  BALANCE_ABOVE_ORIGINAL: "Kalan borç, ilk tutardan büyük", INSTALLMENT_COUNT_FROM_PLAN: "Taksit sayısı ödeme planından düzeltildi",
  CATEGORY_MAPPED_BY_LLM: "Durum değeri AI ile eşlendi", NO_PAYMENT_PLAN: "Ödeme planı yok",
  FIRST_PAYMENT_NOT_IN_PLAN: "İlk ödeme tarihi planla uyuşmuyor", MATURITY_NOT_IN_PLAN: "Vade tarihi planla uyuşmuyor",
  RATE_UNIT_MIXED: "Oran birimi belirsiz (1'in altında ve üstünde değerler var)", RATE_UNIT_ASSUMED: "Oranlar ondalık kabul edildi (0,85 = %85)",
  MISSING_COLUMN: "Sütun eksik (yanlış kredi tipi olabilir)", UNKNOWN_COLUMN: "Tanınmayan sütun, kullanılmadı",
  PLAN_HAS_GAPS: "Ödeme planında eksik taksit var", PLAN_ENDS_EARLY: "Ödeme planı vadeden önce bitiyor",
  ROUNDED: "Fazla ondalık basamak yuvarlandı", CLOSED_WITH_BALANCE: "Kapalı kredinin borcu var", CLOSED_WITHOUT_DATE: "Kapalı kredinin kapanış tarihi yok",
  PAID_WITHOUT_DATE: "Ödenmiş taksitin ödeme tarihi yok", OPEN_WITH_PAYMENT_DATE: "Açık taksitte ödeme tarihi var",
  // others
  ERROR: "Hata", WARNING: "Uyarı", CORRECTED: "Düzeltildi", credits: "Krediler", payments: "Ödeme planı",
  QUEUED: "Sırada", RUNNING: "Çalışıyor", SUCCEEDED: "Yüklendi", REJECTED: "Reddedildi", FAILED: "Teknik hata",
  SKIPPED: "Yeni veri yok", ACCEPTED: "Kabul edildi", BLOCKED: "Gönderilmedi", PENDING: "Onay bekliyor",
  NAME_NOT_CLEAR: "İsimler aynı anlama gelmiyor olabilir", TARGET_NOT_UNIQUE: "Aynı alan iki sütuna önerildi", manual: "Elle", poll: "Otomatik",
};
const TONE = {
  SUCCEEDED: "good", ACCEPTED: "good", CORRECTED: "good", REJECTED: "bad", FAILED: "bad", ERROR: "bad", WARNING: "warn", BLOCKED: "warn", PENDING: "warn",
};
const label = (v) => LABELS[v] ?? v;
const int = new Intl.NumberFormat("tr-TR");
const dec = new Intl.NumberFormat("tr-TR", { maximumFractionDigits: 4 });
const compactFormat = new Intl.NumberFormat("tr-TR", { notation: "compact", maximumFractionDigits: 1 });
// "30 B" means 30 thousand in Turkish, but many people read it as billion.
const compact = { format: (v) => compactFormat.format(v).replace(/B$/, "bin") };
const pct = new Intl.NumberFormat("tr-TR", { style: "percent", maximumFractionDigits: 2 });
const time = (v) => (v ? new Date(v).toLocaleString("tr-TR", { dateStyle: "short", timeStyle: "medium" }) : "");

/** el("p.muted", "text") or el("div", {id: "x"}, child, child) */
function el(spec, ...args) {
  const [tag, ...classes] = spec.split(".");
  const node = document.createElement(tag);
  if (classes.length) node.className = classes.join(" ");
  if (args[0] && typeof args[0] === "object" && !(args[0] instanceof Node) && !Array.isArray(args[0])) {
    for (const [k, v] of Object.entries(args.shift())) k in node ? (node[k] = v) : node.setAttribute(k, v);
  }
  node.append(...args.flat().filter((c) => c !== null && c !== undefined));
  return node;
}

async function api(path, options = {}) {
  const r = await fetch(`/api/${path}`, { ...options, headers: { Authorization: `Bearer ${state.token}`, ...options.headers } });
  if (r.status === 401) { signOut(); throw new Error("Oturum bitti. Tekrar giriş yap."); }
  const body = await r.json().catch(() => ({}));
  if (!r.ok) {
    const e = new Error(typeof body.detail === "string" ? body.detail : `Sunucu ${r.status} döndü`);
    e.status = r.status;
    throw e;
  }
  return body;
}

// ---------- parts ----------

const panel = (title, note, ...children) =>
  el("section.panel", title ? el("h2", title) : null, note ? el("p.muted", note) : null, ...children);
const status = (s) => el(`span.status.${TONE[s] ?? "plain"}`, label(s));

/** columns: [title, row => value, "num"?] */
function table(columns, rows) {
  return el(rows.length > 40 ? "div.scroll.long" : "div.scroll", el("table",
    el("thead", el("tr", columns.map(([t, , c]) => el(c ? `th.${c}` : "th", { scope: "col" }, t)))),
    el("tbody", rows.map((r) => el("tr", columns.map(([, f, c]) => el(c ? `td.${c}` : "td", f(r) ?? "")))))));
}

function chart(title, note, config, tableView, tall = false) {
  const canvas = el("canvas", { role: "img", "aria-label": title });
  const node = panel(title, note, el(tall ? "div.chart.tall" : "div.chart", canvas),
    el("details", el("summary", "Tablo olarak göster"), tableView));
  // Chart.js needs the canvas in the page to read its size.
  requestAnimationFrame(() => { if (canvas.isConnected) state.charts.push(new Chart(canvas, config)); });
  return node;
}

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const bar = (name, data, color) => ({ label: name, data, backgroundColor: css(color), borderColor: css("--surface"), borderRadius: 4, maxBarThickness: 36 });
function barConfig(labels, datasets, { horizontal = false, stacked = false } = {}) {
  const value = { beginAtZero: true, stacked, grid: { color: css("--line") }, border: { display: false }, ticks: { callback: (v) => compact.format(v), maxTicksLimit: 6 } };
  const category = { stacked, grid: { display: false }, ticks: { autoSkip: !horizontal, maxRotation: 0 } };
  return {
    type: "bar", data: { labels, datasets },
    options: {
      indexAxis: horizontal ? "y" : "x", maintainAspectRatio: false, animation: false,
      interaction: { mode: "index", intersect: false, axis: horizontal ? "y" : "x" },
      scales: horizontal ? { x: value, y: category } : { x: category, y: value },
      plugins: {
        legend: { display: datasets.length > 1, position: "top", align: "start", labels: { boxWidth: 12, boxHeight: 12 } },
        tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${int.format(Math.round(c.raw))} TL` } },
      },
    },
  };
}

// ---------- validation examples ----------

/** A part of the bank file. The line numbers are those of the CSV. */
function sheet(dataset, note, columns, rows, names = {}) {
  return el("figure.sheet",
    el("figcaption", el("strong", `${label(dataset)} dosyası`), note ? ` · ${note}` : null),
    el(rows.length > 8 ? "div.scroll.short" : "div.scroll", { tabIndex: 0, role: "region", "aria-label": `${label(dataset)} dosyasından satırlar` }, el("table",
      el("thead", el("tr", el("th.line", { scope: "col" }, "Satır"),
        columns.map((c) => el("th", { scope: "col" }, columnName(c.name), el("code", names[c.name] ?? c.name))))),
      el("tbody", rows.map((r) => (r.gap
        ? el("tr", el("td.line", "?"), el("td.bad", { colSpan: columns.length }, r.gap))
        : el("tr", el("th.line", { scope: "row" }, int.format(r.line)), columns.map((c) => {
          const mark = c.mark?.(r);
          const missing = !(c.name in r.values);
          return el(mark ? `td.${mark}` : "td", missing ? "(yok)" : orEmpty(r.values[c.name]));
        }))))))));
}

function example(ex, renamed = {}) {
  const rule = RULES[ex.rule] ?? {};
  const rowsOf = (test) => ex.rows.filter((r) => r.values && test(r));
  const isPlan = (r) => r.dataset === "payments" && (ex.dataset === "credits" || rule.planColumn);
  const own = rowsOf((r) => !isPlan(r));
  const plan = rowsOf(isPlan).sort((a, b) => a.values.installment_number - b.values.installment_number);
  const parts = [];
  if (rule.say) parts.push(el("p.say", rule.say(own[0]?.values ?? {}, ex, plan)));

  if (own.length) {
    const bad = rule.onlyBad?.(ex) ?? rule.bad ?? [ex.field];
    const keys = ex.dataset === "payments" ? ["loan_account_number", "installment_number"] : ["loan_account_number"];
    const names = [...new Set([...keys, ...(rule.bad ?? []), ...bad, ...(rule.compare ?? [])])].filter((n) => n && (n !== "_extra" || own.some((r) => n in r.values)));
    parts.push(sheet(ex.dataset, ex.key, names.map((name) => ({ name, mark: () => (bad.includes(name) ? "bad" : rule.compare?.includes(name) ? "compare" : null) })), own, renamed[ex.dataset]));
  }
  if (plan.length) {
    const marked = new Set(rule.mark?.(plan, ex));
    const rows = [];
    let next = 1;
    for (const r of plan) {
      const n = Number(r.values.installment_number);
      if (rule.gaps && n > next) rows.push({ gap: n - next === 1 ? `${next}. taksit yok` : `${next}-${n - 1}. taksitler yok` });
      next = n + 1;
      rows.push(r);
    }
    const names = ["installment_number", "scheduled_payment_date", "actual_payment_date", "installment_status"];
    parts.push(sheet("payments", `${ex.key}, ${int.format(plan.length)} taksit satırı${plan.every((r) => /^[KA]$/.test(r.values.installment_status)) ? ". K: ödenmiş, A: açık" : ""}`,
      names.map((name) => ({ name, mark: (r) => (name === rule.planColumn && marked.has(r) ? "compare" : null) })), rows, renamed.payments));
  }
  for (const r of ex.rows.filter((r) => r.text)) parts.push(el("figure.sheet", el("figcaption", `${label(r.dataset)} dosyası, satır ${int.format(r.line)}`), el("pre", r.text)));

  const full = own[0];
  if (full) {
    const order = Object.keys(COLUMN_NAMES);
    const place = (n) => (order.indexOf(n) + 1 || order.length + 1);
    parts.push(el("details", el("summary", `${int.format(full.line)}. satırın tamamını göster`),
      table([["Alan", ([n]) => columnName(n)], ["Dosyadaki sütun", ([n]) => renamed[full.dataset]?.[n] ?? n], ["Bankanın gönderdiği", ([, v]) => orEmpty(v), "wrap"]],
        Object.entries(full.values).sort(([a], [b]) => place(a) - place(b)))));
  }
  return parts;
}

function ruleCard(group, examples, renamed) {
  const rule = RULES[group.rule] ?? {};
  const body = el("div.example", { "aria-live": "polite" });
  const position = el("span.muted");
  let at = 0;
  const draw = () => {
    body.replaceChildren(...example(examples[at], renamed));
    position.textContent = `Örnek ${at + 1} / ${examples.length}`;
  };
  const step = (d) => () => { at = (at + d + examples.length) % examples.length; draw(); };
  if (examples.length) draw();
  return el("section.panel.rule",
    el("div.rule-head", status(group.severity), el("h2", label(group.rule)), el("span.count", `${int.format(group.count)} kayıt`)),
    el("p", rule.what ?? null),
    rule.fix ? el("p", el("strong", "Ne yapmalı? "), rule.fix) : null,
    examples.length ? body : null,
    examples.length > 1 ? el("div.row.pager", el("button", { onclick: step(-1), "aria-label": "Önceki örnek" }, "Önceki"), position, el("button", { onclick: step(1), "aria-label": "Sonraki örnek" }, "Sonraki")) : null);
}

const empty = () => panel("Henüz veri yok", "Önce kredi ve ödeme planı dosyalarını yükle, sonra sync başlat.",
  el("button.primary", { onclick: () => open("load") }, "Yükleme ekranına git"));

// ---------- views ----------

const views = {
  async overview() {
    const [s, { items: runs }] = await Promise.all([api(`summary?loan_type=${state.type}`), api(`sync?loan_type=${state.type}`)]);
    const loaded = runs.find((r) => r.status === "SUCCEEDED");
    const last = runs.find((r) => ["SUCCEEDED", "REJECTED", "FAILED"].includes(r.status));
    const t = s.totals;
    if (!t.loans) return [empty()];
    const figures = [
      ["Kredi", int.format(t.loans)], ["Müşteri", int.format(t.customers)],
      ["Kalan anapara", `${compact.format(t.balance)} TL`], ["İlk tutar", `${compact.format(t.original)} TL`],
      ["Ağırlıklı ortalama faiz", pct.format(t.weighted_rate ?? 0)],
      ["30+ gün gecikmedeki bakiye", pct.format(t.balance > 0 ? t.balance_30_plus / t.balance : 0)],
    ];
    const late = s.delinquency.filter((b) => b.label !== "0");
    const anyLate = late.some((b) => b.loans > 0);
    const area = state.type === "RETAIL" ? "İl" : "Bölge";
    const money = (k) => (r) => int.format(Math.round(r[k]));
    return [
      last && last.status !== "SUCCEEDED" ? el("p.error", { role: "status" }, `Son yükleme başarısız (${label(last.status)}, ${time(last.finished_at)}). Ekrandaki veri eski.`) : null,
      loaded ? el("p.muted", `Verinin yüklenme zamanı: ${time(loaded.finished_at)}`) : null,
      el("dl.figures.panel", figures.map(([k, v]) => el("div", el("dt", k), el("dd", v)))),
      chart("Beklenen nakit akışı", "Açık taksitlerin vade ayına göre toplamı",
        barConfig(s.cash_flow.map((m) => m.month), [
          bar("Anapara", s.cash_flow.map((m) => +m.principal), "--series-1"),
          bar("Faiz", s.cash_flow.map((m) => +m.interest), "--series-2"),
        ], { stacked: true }),
        table([["Ay", (r) => r.month], ["Anapara (TL)", money("principal"), "num"], ["Faiz (TL)", money("interest"), "num"]], s.cash_flow)),
      el("div.grid",
        anyLate
          ? chart("Gecikmedeki bakiye", "Gecikme gününe göre kalan anapara. Gecikmesi olmayan krediler dahil değil.",
            barConfig(late.map((b) => `${b.label} gün`), [bar("Kalan anapara", late.map((b) => +b.balance), "--series-1")]),
            table([["Gecikme (gün)", (r) => r.label], ["Kredi", (r) => int.format(r.loans), "num"], ["Kalan anapara (TL)", money("balance"), "num"]], s.delinquency), true)
          : panel("Gecikmedeki bakiye", "Bu portföyde gecikmede kredi yok."),
        chart(`En yüksek bakiyeli 10 ${area.toLocaleLowerCase("tr")}`, "Kalan anapara",
          barConfig(s.areas.map((a) => a.label ?? "Boş"), [bar("Kalan anapara", s.areas.map((a) => +a.balance), "--series-1")], { horizontal: true }),
          table([[area, (r) => r.label ?? "Boş"], ["Kredi", (r) => int.format(r.loans), "num"], ["Kalan anapara (TL)", money("balance"), "num"]], s.areas), true)),
    ];
  },

  async load() {
    const runs = (await api("sync")).items;
    const message = el("p", { role: "status" });
    const bar = el("progress", { hidden: true, max: 1, value: 0, "aria-label": "Yükleme durumu" });
    const form = el("form", {
      onsubmit: async (e) => {
        e.preventDefault();
        const file = form.elements.file.files[0];
        const button = form.querySelector("button");
        button.disabled = true;
        message.className = "";
        message.textContent = "Yükleniyor...";
        try {
          const r = await upload(form.elements.dataset.value, form.elements.mode.value, file, bar);
          message.textContent = `${label(r.dataset)} bankaya yüklendi: ${int.format(r.rows)} satır. ` +
            (r.version ? "Sync kısa sürede kendiliğinden başlar." : "Diğer dosyayı da yükle.");
        } catch (err) {
          message.className = "error";
          message.textContent = err.message;
        }
        bar.hidden = true;
        button.disabled = false;
      },
    },
    el("div.row",
      el("label", "Dosya tipi", el("select", { name: "dataset" }, el("option", { value: "credits" }, "Krediler"), el("option", { value: "payments" }, "Ödeme planı"))),
      el("label", "İşlem", el("select", { name: "mode" }, el("option", { value: "PUT" }, "Dosyayı değiştir"), el("option", { value: "PATCH" }, "Satırları güncelle"))),
      el("label", "CSV dosyası", el("input", { name: "file", type: "file", accept: ".csv,text/csv", required: true })),
      el("button", "Bankaya yükle")));
    const start = el("button.primary", {
      onclick: async () => {
        start.disabled = true;
        try {
          await api("sync", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ loan_type: state.type }) });
          open("load");
        } catch (err) { message.className = "error"; message.textContent = err.message; start.disabled = false; }
      },
    }, "Sync başlat");
    if (runs.some((r) => ["QUEUED", "RUNNING"].includes(r.status))) refreshLater(1500);
    else refreshLater(5000, runs[0]?.id);
    return [
      panel("Bankaya dosya yükle", `${state.type === "RETAIL" ? "Bireysel" : "Ticari"} krediler için. En çok 300 MB.`, form, bar, message),
      panel("Sync", "Bankadaki veriyi doğrular ve veri ambarına alır. Yeni veri otomatik olarak da alınır.", start,
        runs.length ? table([
          ["Başlangıç", (r) => time(r.created_at)], ["Kredi tipi", (r) => (r.loan_type === "RETAIL" ? "Bireysel" : "Ticari")],
          ["Tetikleyen", (r) => label(r.trigger)], ["Sonuç", (r) => status(r.status)],
          ["Kredi", (r) => int.format(r.credit_rows), "num"], ["Ödeme", (r) => int.format(r.payment_rows), "num"],
          ["Hata", (r) => int.format(r.error_count), "num"], ["Düzeltme", (r) => int.format(r.corrected_count), "num"], ["Uyarı", (r) => int.format(r.warning_count), "num"],
          ["Süre", (r) => (r.finished_at && r.started_at ? `${dec.format(((new Date(r.finished_at) - new Date(r.started_at)) / 1000).toFixed(1))} sn` : ""), "num"],
          ["Açıklama", (r) => r.message, "wrap"],
        ], runs) : el("p.muted", "Henüz sync yok.")),
    ];
  },

  async issues() {
    const runs = (await api(`sync?loan_type=${state.type}`)).items.filter((r) => ["SUCCEEDED", "REJECTED"].includes(r.status));
    if (!runs.length) return [empty()];
    const run = await api(`sync/${runs[0].id}`);
    const rejected = run.status === "REJECTED";
    const head = panel("Son doğrulama", `${time(run.finished_at)}, ${int.format(run.credit_rows)} kredi, ${int.format(run.payment_rows)} ödeme satırı`,
      el("p", status(run.status), rejected ? " Veri ambarındaki eski veri korundu." : ""),
      run.summary.length ? el("ul.legend",
        el("li", status("ERROR"), " Yükleme durur, eski veri kalır."),
        el("li", status("CORRECTED"), " Yükleme durmaz. Yeni değer kaydedilir, bankanın değeri de saklanır."),
        el("li", status("WARNING"), " Yükleme durmaz. Değer şüpheli, kontrol et."),
        el("li", el("span.key.bad"), " Sorunlu hücre ", el("span.key.compare"), " Karşılaştırılan hücre")) : el("p", "Hiç sorun bulunmadı."));
    const same = (a) => (b) => ["severity", "rule", "dataset", "field"].every((k) => a[k] === b[k]);
    const cards = run.summary.map((g) => ruleCard(g, run.examples.filter(same(g)), run.column_names));
    const formats = Object.entries(run.formats).map(([k, n]) => { const [field, format] = k.split("|"); return { field, format, n }; });
    return [
      head,
      ...cards,
      run.issues.length ? panel("Bütün örnekler", null, el("details", el("summary", `${int.format(run.issues.length)} satırı listele (her kural için en çok 100)`), table([
        ["Seviye", (r) => status(r.severity)], ["Kural", (r) => label(r.rule), "wrap"], ["Kredi no", (r) => r.record_key],
        ["Kayıt no", (r) => (r.row ? int.format(r.row) : ""), "num"], ["Alan", (r) => r.field], ["Gelen değer", (r) => r.raw_value ?? "(boş)", "wrap"], ["Yeni değer", (r) => r.corrected_value ?? "", "wrap"],
      ], run.issues))) : null,
      panel("Bulunan formatlar", "Hepsi tek formata çevrildi: tarih YYYY-MM-DD, oran ondalık sayı.", table([
        ["Alan", (r) => r.field], ["Format", (r) => r.format], ["Adet", (r) => int.format(r.n), "num"],
      ], formats)),
    ];
  },

  async data(dataset = "credits", trail = [""], loan = "") {
    const q = new URLSearchParams({ loan_type: state.type, dataset, limit: 50, after: trail.at(-1), loan_account_number: loan });
    const d = await api(`data?${q}`);
    const go = (...a) => open("data", ...a);
    const names = d.items.length ? Object.keys(d.items[0]).filter((n) => n !== "bank_row") : [];
    const numeric = /amount|balance|component|remaining|rate$|count$|number$|probability|past_due|rating$/;
    const show = (n, v) => (v === null ? "" : typeof v === "boolean" ? (v ? "Evet" : "Hayır")
      : /_rate$|probability/.test(n) ? pct.format(v) : /amount|balance|component|remaining/.test(n) ? dec.format(v) : String(v));
    const search = el("form.row", { onsubmit: (e) => { e.preventDefault(); go(search.elements.d.value, [""], search.elements.loan.value.trim()); } },
      el("label", "Tablo", el("select", { name: "d", onchange: () => go(search.elements.d.value, [""], loan) },
        el("option", { value: "credits" }, "Krediler"), el("option", { value: "payments", selected: dataset === "payments" }, "Ödeme planı"))),
      el("label", "Kredi no", el("input", { name: "loan", value: loan, placeholder: "LOAN_000001" })),
      el("button", "Ara"));
    return [panel(null, null, search),
      panel(`${label(dataset)}: ${loan ? loan : `${int.format(d.total)} satır`}`, `Sayfa ${int.format(trail.length)}`,
        d.items.length ? table(names.map((n) => [n, (r) => show(n, r[n]), numeric.test(n) && n !== "loan_account_number" ? "num" : ""]), d.items) : el("p", "Kayıt bulunamadı."),
        el("div.row",
          el("button", { disabled: trail.length < 2, onclick: () => go(dataset, trail.slice(0, -1), loan) }, "Önceki"),
          el("button", { disabled: !d.next_after, onclick: () => go(dataset, [...trail, d.next_after], loan) }, "Sonraki"))),
      loan && dataset === "credits" && d.items.length ? panel("Bankanın değeri ve bizim değerimiz", "Bankanın gönderdiği değerler değiştirilmeden saklanır. fixed_ ile başlayan alanları biz hesaplarız.",
        table([["Alan", (n) => n], ["Dosyadaki sütun", (n) => (n.startsWith("fixed_") ? "" : d.column_names[n] ?? n)], ["Bankanın gönderdiği", (n) => (n.startsWith("fixed_") ? "" : d.items[0].bank_row[n] || "(boş)")], ["Veri ambarında", (n) => show(n, d.items[0][n])]], names)) : null];
  },

  async profile() {
    let p;
    try { p = await api(`profiling?loan_type=${state.type}`); } catch (e) { if (e.status === 404) return [empty()]; throw e; }
    const part = (key, rows) => {
      const of = (t) => p[key].filter((f) => f.type === t);
      const missing = ["Boş", (f) => pct.format(f.null_ratio), "num"];
      const n = (k) => (f) => (f[k] === null ? "" : dec.format(f[k]));
      return panel(`${label(key)} (${int.format(rows)} satır)`, "Değerler, düzeltilmiş veri üzerinden hesaplandı. Oranlar ondalık: 0,185 = %18,5.",
        el("h2", "Sayısal alanlar"),
        table([["Alan", (f) => f.field], ["Min", n("min"), "num"], ["Maks", n("max"), "num"], ["Ortalama", n("avg"), "num"], ["Std sapma", n("stddev"), "num"], missing], of("numeric")),
        el("h2", "Kategorik alanlar"),
        table([["Alan", (f) => f.field], ["Farklı değer", (f) => (f.unique_is_exact ? "" : "en az ") + int.format(f.unique), "num"], ["En sık değer", (f) => f.most_frequent ?? ""],
          ["En sık adet", (f) => (f.most_frequent_count ? int.format(f.most_frequent_count) : ""), "num"], missing], of("categorical")),
        el("h2", "Tarih alanları"),
        table([["Alan", (f) => f.field], ["En eski", (f) => f.min ?? ""], ["En yeni", (f) => f.max ?? ""], missing], of("date")));
    };
    return [part("credits", p.credit_rows), part("payments", p.payment_rows)];
  },

  async mappings() {
    const [{ items }, { items: columns, targets }] = await Promise.all([api("category-mappings"), api("column-mappings")]);
    const message = el("p.error", { role: "alert" });
    const decide = (m, body) => async () => {
      try {
        await api(`column-mappings/${m.id}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body()) });
        open("mappings");
      } catch (err) { message.textContent = err.message; }
    };
    const button = (m, text, body) => el("button", { onclick: decide(m, body), "aria-label": `${m.source}: ${text}` }, text);
    const field = (n) => `${columnName(n)} (${n})`;
    // An accepted column can be refused, and every other column can get a different field.
    for (const m of columns) {
      m.pick = m.status === "ACCEPTED" ? null : el("select", { "aria-label": `${m.source} için alan` },
        el("option", { value: "" }, "Alan seç"), targets[m.loan_type][m.dataset].map((n) => el("option", { value: n, selected: n === m.target }, field(n))));
    }
    const order = (m) => (m.status === "PENDING" ? 0 : m.target ? 2 : 1);
    return [panel("Sütun adı eşlemeleri", "AI sadece sütun adlarını görür ve öneri yapar. İsim ve değer kontrolünden geçmeyen öneri senin onayını bekler. Öneri yanlışsa doğru alanı seç ve onayla. Son karardan sonra sync kendiliğinden başlar.",
      message,
      columns.length ? table([["Bankanın sütunu", (m) => m.source], ["Alan", (m) => m.pick ?? field(m.target)],
        ["Sonuç", (m) => (m.target ? status(m.status) : "Eşleşme yok")],
        ["Karar", (m) => el("div.row", m.pick ? button(m, "Onayla", () => ({ accept: true, target: m.pick.value })) : null,
          m.status === "REJECTED" ? null : button(m, "Reddet", () => ({ accept: false })))],
        ["Örnek değerler", (m) => m.samples.join(" · "), "wrap"], ["Neden", (m) => m.reasons.map(label).join(", "), "wrap"],
        ["Karar veren", (m) => m.decided_by || (m.status === "PENDING" ? "" : "Otomatik")],
        ["Dosya", (m) => `${m.loan_type === "RETAIL" ? "Bireysel" : "Ticari"}, ${label(m.dataset)}`],
      ], [...columns].sort((a, b) => order(a) - order(b))) : el("p", "Henüz eşleme yok.")),
    panel("AI ile yapılan eşlemeler", "Kurallarda olmayan durum değerleri. AI'a sadece bu değer gönderilir, kredi ya da müşteri verisi gönderilmez.",
      items.length ? table([["Gelen değer", (r) => r.source_value], ["Atanan kod", (r) => r.code || "UNKNOWN"], ["Sonuç", (r) => status(r.status)],
        ["Model", (r) => r.model], ["Zaman", (r) => time(r.created_at)]], items) : el("p", "Henüz eşleme yok."))];
  },
};

// ---------- navigation ----------

function upload(dataset, method, file, bar) {
  // fetch has no upload progress, so this one call uses XMLHttpRequest.
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open(method, `/api/upload?loan_type=${state.type}&dataset=${dataset}`);
    x.setRequestHeader("Authorization", `Bearer ${state.token}`);
    x.setRequestHeader("Content-Type", "text/csv");
    x.responseType = "json";
    bar.hidden = false;
    x.upload.onprogress = (e) => { bar.value = e.loaded / e.total; };
    x.onload = () => (x.status === 200 ? resolve(x.response) : reject(new Error(x.response?.detail ?? `Sunucu ${x.status} döndü`)));
    x.onerror = () => reject(new Error("Bağlantı koptu."));
    x.send(file);
  });
}

async function open(tab, ...args) {
  const view = ++state.view; // an old answer must not replace a new view
  state.tab = tab;
  document.querySelectorAll("[data-tab]").forEach((b) => (b.dataset.tab === tab ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current")));
  document.querySelectorAll("[data-type]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.type === state.type));
  let nodes;
  try { nodes = await views[tab](...args); } catch (e) { nodes = [panel("Bir sorun oldu", null, el("p.error", e.message))]; }
  if (view !== state.view || !state.token) return;
  state.charts.splice(0).forEach((c) => c.destroy());
  main.replaceChildren(...nodes.filter(Boolean));
}

/** Refreshes the sync list, but not while the user works in the upload form. */
function refreshLater(ms, lastId) {
  const view = state.view;
  setTimeout(async () => {
    if (view !== state.view) return;
    if (lastId !== undefined || main.querySelector("input[type=file]")?.files.length) {
      const { items } = await api("sync").catch(() => ({ items: [] }));
      if (view !== state.view) return;
      const changed = items[0] && (items[0].id !== lastId || ["QUEUED", "RUNNING"].includes(items[0].status));
      if (!changed || main.querySelector("form button")?.disabled) return refreshLater(ms, lastId ?? null);
    }
    open("load");
  }, ms);
}

function signOut() {
  sessionStorage.removeItem("token");
  state.token = null;
  state.view++;
  main.replaceChildren();
  show();
}

function show() {
  $("#login").hidden = !!state.token;
  $("#app").hidden = !state.token;
  if (!state.token) return;
  $("#bank").textContent = sessionStorage.getItem("bank");
  open(state.tab);
}

$("#login").onsubmit = async (e) => {
  e.preventDefault();
  const form = e.target;
  const error = form.querySelector(".error");
  error.textContent = "";
  const r = await fetch("/api/auth/token", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: form.username.value, password: form.password.value }),
  }).catch(() => null);
  if (!r?.ok) {
    error.textContent = !r ? "Sunucuya ulaşılamadı." : r.status === 429 ? "Çok fazla deneme. Bir dakika bekle." : "Kullanıcı adı veya şifre yanlış.";
    return;
  }
  const body = await r.json();
  state.token = body.token;
  sessionStorage.setItem("token", body.token);
  sessionStorage.setItem("bank", body.tenant_id);
  form.reset();
  state.tab = "overview";
  show();
};
$("#logout").onclick = signOut;
document.querySelectorAll("[data-tab]").forEach((b) => (b.onclick = () => open(b.dataset.tab)));
document.querySelectorAll("[data-type]").forEach((b) => (b.onclick = () => { state.type = b.dataset.type; open(state.tab); }));
Chart.defaults.font.family = "system-ui, sans-serif";
Chart.defaults.color = css("--muted");
show();
