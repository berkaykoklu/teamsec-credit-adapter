//! Validates and normalises one (credits, payments) pair.
//!
//! Three passes, each line by line:
//!   1. credits  - loan numbers and the unit of each rate column
//!   2. payments - cross-file check, plan totals per loan
//!   3. credits  - field rules, corrections that need the plan
//!
//! Memory use depends on the number of loans, not on the file size.

use rust_decimal::prelude::ToPrimitive;
use rust_decimal::Decimal;
use rustc_hash::{FxHashMap, FxHashSet};
use serde_json::{json, Value};
use std::borrow::Cow;
use std::collections::BTreeMap;
use std::fs::File;
use std::io::{self, BufWriter, Write};
use std::path::Path;

use crate::evidence;
use crate::issues::{Issues, Severity::*};
use crate::normalize::{self as norm, Bad, RateUnit, Ymd};
use crate::profile::Profile;
use crate::record::{Columns, Lines};
use crate::schema::{credit_schema, index_of, Field, Kind, PAYMENT};

const CREDITS: &str = "credits";
const PAYMENTS: &str = "payments";
const MAX_UNKNOWN: usize = 200;
const MAX_TEXT: usize = 100;

pub struct Options<'a> {
    pub loan_type: &'a str,
    pub credits_in: &'a Path,
    pub payments_in: &'a Path,
    pub credits_out: &'a Path,
    pub payments_out: &'a Path,
    /// Approved mappings for unknown status values: category_key(raw) -> code.
    pub mapping: FxHashMap<String, String>,
    pub sample_cap: u64,
    /// Unit of rates without a unit in the text. None: find it from the column.
    pub plain_rate_is_percent: Option<bool>,
}

/// A normalised value.
#[derive(Clone, Debug, PartialEq)]
enum Cell {
    Null,
    Text(String),
    Bool(bool),
    Date(Ymd),
    Number(Decimal),
    Int(i64),
}

impl Cell {
    fn date(&self) -> Option<Ymd> {
        if let Cell::Date(v) = self { Some(*v) } else { None }
    }
    fn number(&self) -> Option<Decimal> {
        if let Cell::Number(v) = self { Some(*v) } else { None }
    }
    fn int(&self) -> Option<i64> {
        if let Cell::Int(v) = self { Some(*v) } else { None }
    }
    fn is(&self, code: &str) -> bool {
        matches!(self, Cell::Text(t) if t == code)
    }
}

#[derive(Default, Clone)]
struct Plan {
    rows: u32,
    closed: u32,
    last_no: u32,
    first_due: Ymd,
    last_due: Ymd,
    /// False when a plan row has an error or a duplicate. Then the plan is not used for corrections.
    broken: bool,
}

struct State<'a> {
    issues: Issues,
    mapping: &'a FxHashMap<String, String>,
    unknown: BTreeMap<String, u64>,
    formats: BTreeMap<String, u64>,
    percent_columns: FxHashSet<&'static str>,
}

impl State<'_> {
    /// Applies the field rules. A bad value gives an error and a null cell.
    fn cell(&mut self, dataset: &'static str, f: &Field, raw: Option<&str>, row: u64, key: &str) -> Cell {
        if f.derived {
            return Cell::Null; // filled after the field rules
        }
        let Some(raw) = raw else {
            if f.required {
                self.issues.add(Error, "MISSING_REQUIRED", dataset, f.name, row, key, None, None);
            }
            return Cell::Null;
        };
        let fail = |st: &mut Self, rule: &'static str| {
            st.issues.add(Error, rule, dataset, f.name, row, key, Some(raw), None);
            Cell::Null
        };
        let number_rule = |b: Bad| if b == Bad::AmbiguousNumber { "AMBIGUOUS_NUMBER" } else { "INVALID_NUMBER" };
        match f.kind {
            Kind::Text => {
                if raw.chars().count() > MAX_TEXT || raw.chars().any(char::is_control) {
                    return fail(self, "INVALID_TEXT");
                }
                Cell::Text(raw.to_string())
            }
            Kind::Code(allowed) => {
                let up = raw.to_uppercase();
                if allowed.contains(&up.as_str()) { Cell::Text(up) } else { fail(self, "UNKNOWN_CODE") }
            }
            Kind::YesNo => match norm::yes_no(&norm::category_key(raw)) {
                Some(b) => Cell::Bool(b),
                None => fail(self, "UNKNOWN_CODE"),
            },
            Kind::Status => {
                let k = norm::category_key(raw);
                if let Some(code) = norm::status(&k) {
                    return Cell::Text(code.to_string());
                }
                if let Some(code) = self.mapping.get(&k).cloned() {
                    self.issues.add(Corrected, "CATEGORY_MAPPED_BY_LLM", dataset, f.name, row, key, Some(raw), Some(code.clone()));
                    return Cell::Text(code);
                }
                if self.unknown.len() < MAX_UNKNOWN || self.unknown.contains_key(raw) {
                    *self.unknown.entry(raw.chars().take(200).collect()).or_default() += 1;
                }
                self.issues.add(Error, "UNKNOWN_CATEGORY", dataset, f.name, row, key, Some(raw), Some("UNKNOWN".into()));
                Cell::Text("UNKNOWN".into())
            }
            Kind::Date => match norm::date(raw) {
                Ok((v, format)) => {
                    self.count_format(dataset, f.name, format);
                    Cell::Date(v)
                }
                Err(_) => fail(self, "INVALID_DATE"),
            },
            Kind::Money => match norm::number(raw, true) {
                Err(b) => fail(self, number_rule(b)),
                Ok(v) if v.is_sign_negative() && !v.is_zero() => fail(self, "NEGATIVE_VALUE"),
                Ok(v) if v >= Decimal::from(1_000_000_000_000_000i64) => fail(self, "OUT_OF_RANGE"),
                Ok(v) => self.rounded(dataset, f, raw, row, key, v, 4),
            },
            Kind::Rate { max } => match norm::rate(raw, self.percent_columns.contains(f.name)) {
                Err(b) => fail(self, number_rule(b)),
                Ok((v, _)) if v.is_sign_negative() && !v.is_zero() => fail(self, "NEGATIVE_VALUE"),
                // A higher rate is a unit error.
                Ok((v, _)) if v > Decimal::from(max) => fail(self, "OUT_OF_RANGE"),
                Ok((v, unit)) => {
                    self.count_format(dataset, f.name, match unit {
                        RateUnit::Percent => "with %",
                        RateUnit::Bps => "bps",
                        RateUnit::Bare if self.percent_columns.contains(f.name) => "number, percent",
                        RateUnit::Bare => "number, fraction",
                    });
                    self.rounded(dataset, f, raw, row, key, v, 8)
                }
            },
            Kind::Probability => match norm::number(raw, false) {
                Err(b) => fail(self, number_rule(b)),
                Ok(v) if v < Decimal::ZERO || v > Decimal::ONE => fail(self, "OUT_OF_RANGE"),
                Ok(v) => Cell::Number(v),
            },
            Kind::Int { min, max } => match whole(raw) {
                Err(b) => fail(self, number_rule(b)),
                Ok(v) if v < min || v > max => fail(self, "OUT_OF_RANGE"),
                Ok(v) => Cell::Int(v),
            },
            Kind::IntCode => match whole(raw) {
                Err(b) => fail(self, number_rule(b)),
                Ok(v) if !(0..1_000_000).contains(&v) => fail(self, "OUT_OF_RANGE"),
                Ok(v) => Cell::Int(v),
            },
        }
    }

    /// The warehouse has a fixed number of decimals. A lost decimal is reported.
    #[allow(clippy::too_many_arguments)]
    fn rounded(&mut self, dataset: &'static str, f: &Field, raw: &str, row: u64, key: &str, v: Decimal, decimals: u32) -> Cell {
        let short = v.round_dp(decimals);
        if short != v {
            self.issues.add(Warning, "ROUNDED", dataset, f.name, row, key, Some(raw), Some(short.to_string()));
        }
        Cell::Number(short)
    }

    /// Checks the column names once per file. This finds a file of the wrong loan type.
    fn check_columns(&mut self, dataset: &'static str, cols: &Columns, line: &[u8]) {
        let (missing, unknown) = cols.compare(line);
        for name in missing {
            self.issues.add(Error, "MISSING_COLUMN", dataset, name, 0, "", None, None);
            self.issues.pin("MISSING_COLUMN", vec![1]);
        }
        for name in unknown.iter().filter(|n| !["_extra", "_line"].contains(&n.as_str())) {
            self.issues.add(Warning, "UNKNOWN_COLUMN", dataset, "", 0, "", Some(name), None);
            self.issues.pin("UNKNOWN_COLUMN", vec![1]);
        }
    }

    fn count_format(&mut self, dataset: &str, field: &str, format: &str) {
        // The key is built only for the first row of each format.
        thread_local! { static BUF: std::cell::RefCell<String> = const { std::cell::RefCell::new(String::new()) }; }
        BUF.with_borrow_mut(|b| {
            b.clear();
            b.extend([dataset, ".", field, "|", format]);
            match self.formats.get_mut(b.as_str()) {
                Some(n) => *n += 1,
                None => {
                    self.formats.insert(b.clone(), 1);
                }
            }
        });
    }
}

/// "12" and "12.0" are whole numbers, "12.5" is not. "1.000" can be 1 or 1000, so it is refused.
fn whole(raw: &str) -> Result<i64, Bad> {
    if let Ok(v) = raw.parse() {
        return Ok(v);
    }
    if raw.contains(char::is_alphabetic) {
        return Err(Bad::Number);
    }
    let v = norm::number(raw, true)?;
    if !v.fract().is_zero() {
        return Err(Bad::Number);
    }
    v.to_i64().ok_or(Bad::Number)
}

/// Writes the normalised values and, as the last column, the row exactly as the bank sent it.
fn write_row(out: &mut impl Write, line: &mut String, cells: &[Cell], bank_row: &[u8]) -> io::Result<()> {
    use std::fmt::Write as _;
    line.clear();
    for (i, c) in cells.iter().enumerate() {
        if i > 0 {
            line.push('\t');
        }
        match c {
            Cell::Null => line.push_str("\\N"),
            // Control characters were rejected before. Only the backslash is special here.
            Cell::Text(t) => t.chars().for_each(|ch| {
                if ch == '\\' {
                    line.push('\\');
                }
                line.push(ch);
            }),
            Cell::Bool(b) => line.push(if *b { 't' } else { 'f' }),
            Cell::Date(d) => line.push_str(&norm::iso(*d)),
            Cell::Number(n) => write!(line, "{n}").expect("write to a string"),
            Cell::Int(n) => write!(line, "{n}").expect("write to a string"),
        }
    }
    line.push('\t');
    out.write_all(line.as_bytes())?;
    // One JSON object without line breaks. Only the backslash is special in a COPY file,
    // because JSON itself does not allow a raw tab or line break in a text.
    let mut parts = bank_row.trim_ascii().split(|&b| b == b'\\');
    out.write_all(parts.next().unwrap_or_default())?;
    for p in parts {
        out.write_all(b"\\\\")?;
        out.write_all(p)?;
    }
    out.write_all(b"\n")
}

fn profile_row(p: &mut Profile, schema: &[Field], cells: &[Cell]) {
    for (i, c) in cells.iter().enumerate() {
        match c {
            Cell::Null => p.null(i),
            Cell::Text(t) => p.category(i, t),
            Cell::Bool(b) => p.category(i, if *b { "true" } else { "false" }),
            Cell::Date(d) => p.date(i, *d),
            Cell::Number(n) => p.number(i, n.to_f64().unwrap_or(f64::NAN)),
            Cell::Int(n) if schema[i].kind.is_categorical() => p.category(i, &n.to_string()),
            Cell::Int(n) => p.number(i, *n as f64),
        }
    }
}

/// Checks the row and splits it into fields.
fn parse_row<'a>(cols: &Columns, line: &'a [u8]) -> Result<Vec<Option<Cow<'a, str>>>, String> {
    // A tab between two JSON values is legal, but it is the column separator of a COPY file.
    // PostgreSQL cannot store the NUL character.
    if line.contains(&b'\t') || line.windows(6).any(|w| w == b"\\u0000") {
        return Err("the row has a tab or a NUL character".into());
    }
    cols.parse(line).map_err(|e| e.to_string())
}

fn text<'r>(row: &'r [Option<Cow<str>>], i: usize) -> Option<&'r str> {
    row[i].as_deref()
}

pub fn run(o: &Options) -> io::Result<Value> {
    let schema = credit_schema(o.loan_type)
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "loan_type must be RETAIL or COMMERCIAL"))?;
    let mut st = State {
        issues: Issues::new(o.sample_cap),
        mapping: &o.mapping,
        unknown: BTreeMap::new(),
        formats: BTreeMap::new(),
        percent_columns: FxHashSet::default(),
    };

    let (loans, credit_rows) = scan_credits(o, schema, &mut st)?;
    let mut plans = vec![Plan::default(); loans.len()];
    let (payment_rows, payment_profile) = load_payments(o, &loans, &mut plans, &mut st)?;
    let credit_profile = load_credits(o, schema, &loans, &plans, &mut st)?;

    for (rows, dataset) in [(credit_rows, CREDITS), (payment_rows, PAYMENTS)] {
        if rows == 0 {
            st.issues.add(Error, "EMPTY_DATASET", dataset, "", 0, "", None, None);
        }
    }
    let total = |s| st.issues.summary().as_array().unwrap().iter().filter(|v| v["severity"] == s).map(|v| v["count"].as_u64().unwrap()).sum::<u64>();
    Ok(json!({
        "credit_rows": credit_rows,
        "payment_rows": payment_rows,
        "error_count": st.issues.errors,
        "warning_count": total("WARNING"),
        "corrected_count": total("CORRECTED"),
        "summary": st.issues.summary(),
        "samples": st.issues.samples,
        "examples": evidence::collect(&st.issues.samples, o.credits_in, o.payments_in)?,
        "unknown_categories": st.unknown,
        "formats": st.formats,
        "profile": {"credits": credit_profile, "payments": payment_profile},
    }))
}

/// Pass 1. Bad lines are reported in pass 3, so they are skipped here.
fn scan_credits(o: &Options, schema: &'static [Field], st: &mut State) -> io::Result<(FxHashMap<Box<str>, u32>, u64)> {
    let cols = Columns::new(schema);
    let rates: Vec<usize> = (0..schema.len()).filter(|&i| matches!(schema[i].kind, Kind::Rate { .. })).collect();
    let mut above_one = vec![0u64; rates.len()];
    let mut below_one = vec![0u64; rates.len()];
    let mut examples = vec![[Vec::new(), Vec::new()]; rates.len()]; // rows above 1, rows from 0 to 1
    let mut loans: FxHashMap<Box<str>, u32> = FxHashMap::default();
    let mut lines = Lines::open(o.credits_in)?;
    while let Some((n, line)) = lines.next_line()? {
        let line_no = n;
        if n == 1 {
            st.check_columns(CREDITS, &cols, line);
        }
        let Ok(row) = cols.parse(line) else { continue };
        if let Some(id) = text(&row, 0) {
            let next = loans.len() as u32;
            loans.entry(id.into()).or_insert(next);
        }
        for (n, &i) in rates.iter().enumerate() {
            if let Some(Ok((v, RateUnit::Bare))) = text(&row, i).map(norm::rate_parts) {
                if v > Decimal::ONE {
                    above_one[n] += 1;
                } else if v > Decimal::ZERO {
                    below_one[n] += 1;
                } else {
                    continue;
                }
                let rows = &mut examples[n][usize::from(v <= Decimal::ONE)];
                if rows.len() < 2 {
                    rows.push(line_no);
                }
            }
        }
    }
    // One column has one unit. If the bank has a configured unit, use it. If not:
    // all above 1 = percent, all from 0 to 1 = fraction (with a warning), mixed = error.
    // We do not guess for a mixed column: 0.85 can be 0.85 % or 85 %, a factor of 100.
    for (n, &i) in rates.iter().enumerate() {
        let name = schema[i].name;
        let percent = o.plain_rate_is_percent.unwrap_or(above_one[n] > 0);
        if percent {
            st.percent_columns.insert(name);
        }
        if o.plain_rate_is_percent.is_none() && below_one[n] > 0 {
            let note = format!("{} rows above 1, {} rows from 0 to 1", above_one[n], below_one[n]);
            let (severity, rule) = if percent { (Error, "RATE_UNIT_MIXED") } else { (Warning, "RATE_UNIT_ASSUMED") };
            st.issues.add(severity, rule, CREDITS, name, 0, "", Some(&note), (!percent).then(|| "fraction".into()));
            st.issues.pin(rule, examples[n].concat());
        }
    }
    Ok((loans, lines.row))
}

/// Pass 2.
fn load_payments(o: &Options, loans: &FxHashMap<Box<str>, u32>, plans: &mut [Plan], st: &mut State) -> io::Result<(u64, Value)> {
    let cols = Columns::new(PAYMENT);
    let at = |n| index_of(PAYMENT, n);
    let (no, paid_on, due, status) = (at("installment_number"), at("actual_payment_date"), at("scheduled_payment_date"), at("installment_status"));
    let mut profile = Profile::new(PAYMENT);
    let mut seen: FxHashSet<u64> = FxHashSet::default();
    let mut out = BufWriter::with_capacity(1 << 20, File::create(o.payments_out)?);
    let mut buf = String::new();
    let mut lines = Lines::open(o.payments_in)?;
    while let Some((n, line)) = lines.next_line()? {
        if n == 1 {
            st.check_columns(PAYMENTS, &cols, line);
        }
        let row = match parse_row(&cols, line) {
            Ok(r) => r,
            Err(e) => {
                st.issues.add(Error, "INVALID_ROW", PAYMENTS, "", n, "", Some(&e), None);
                continue;
            }
        };
        let key = text(&row, 0).unwrap_or("").to_string();
        let before = st.issues.errors;
        let cells: Vec<Cell> = PAYMENT.iter().enumerate().map(|(i, f)| st.cell(PAYMENTS, f, text(&row, i), n, &key)).collect();
        let raw_no = text(&row, no);
        match loans.get(key.as_str()) {
            None if !key.is_empty() => {
                st.issues.add(Error, "ORPHAN_PAYMENT", PAYMENTS, "loan_account_number", n, &key, Some(&key), None);
            }
            None => {}
            Some(&loan) => {
                let plan = &mut plans[loan as usize];
                if let Some(number) = cells[no].int() {
                    if !seen.insert(u64::from(loan) << 16 | number as u64) {
                        st.issues.add(Error, "DUPLICATE_INSTALLMENT", PAYMENTS, "installment_number", n, &key, raw_no, None);
                    }
                    plan.last_no = plan.last_no.max(number as u32);
                }
                plan.rows += 1;
                plan.closed += u32::from(cells[status].is("CLOSED"));
                if let Some(d) = cells[due].date() {
                    plan.first_due = if plan.first_due == 0 { d } else { plan.first_due.min(d) };
                    plan.last_due = plan.last_due.max(d);
                }
                plan.broken |= st.issues.errors > before;
            }
        }
        if cells[status].is("CLOSED") && cells[paid_on] == Cell::Null && text(&row, paid_on).is_none() {
            st.issues.add(Warning, "PAID_WITHOUT_DATE", PAYMENTS, "actual_payment_date", n, &key, None, None);
        }
        if cells[status].is("ACTIVE") && cells[paid_on] != Cell::Null {
            st.issues.add(Warning, "OPEN_WITH_PAYMENT_DATE", PAYMENTS, "actual_payment_date", n, &key, text(&row, paid_on), None);
        }
        profile_row(&mut profile, PAYMENT, &cells);
        write_row(&mut out, &mut buf, &cells, line)?;
    }
    out.flush()?;
    Ok((lines.row, profile.finish()))
}

/// Pass 3.
fn load_credits(o: &Options, schema: &'static [Field], loans: &FxHashMap<Box<str>, u32>, plans: &[Plan], st: &mut State) -> io::Result<Value> {
    let cols = Columns::new(schema);
    let at = |n| index_of(schema, n);
    let (total, open, paid) = (at("total_installment_count"), at("outstanding_installment_count"), at("paid_installment_count"));
    let fixed = [at("fixed_total_installment_count"), at("fixed_outstanding_installment_count"), at("fixed_paid_installment_count")];
    let (start, first, maturity, closing) = (at("loan_start_date"), at("first_payment_date"), at("final_maturity_date"), at("loan_closing_date"));
    let (original, balance, status) = (at("original_loan_amount"), at("outstanding_principal_balance"), at("loan_status_code"));
    let mut seen = vec![false; loans.len()];
    let mut profile = Profile::new(schema);
    let mut out = BufWriter::with_capacity(1 << 20, File::create(o.credits_out)?);
    let mut buf = String::new();
    let mut lines = Lines::open(o.credits_in)?;
    while let Some((n, line)) = lines.next_line()? {
        let row = match parse_row(&cols, line) {
            Ok(r) => r,
            Err(e) => {
                st.issues.add(Error, "INVALID_ROW", CREDITS, "", n, "", Some(&e), None);
                continue;
            }
        };
        let key = text(&row, 0).unwrap_or("").to_string();
        let mut cells: Vec<Cell> = schema.iter().enumerate().map(|(i, f)| st.cell(CREDITS, f, text(&row, i), n, &key)).collect();

        let mut plan = None;
        if let Some(&loan) = loans.get(key.as_str()) {
            if std::mem::replace(&mut seen[loan as usize], true) {
                st.issues.add(Error, "DUPLICATE_LOAN", CREDITS, "loan_account_number", n, &key, Some(&key), None);
            }
            plan = Some(&plans[loan as usize]);
        }

        if let (Some(s), Some(m)) = (cells[start].date(), cells[maturity].date()) {
            if m < s {
                st.issues.add(Error, "MATURITY_BEFORE_START", CREDITS, "final_maturity_date", n, &key, text(&row, maturity), None);
            }
        }
        if let (Some(s), Some(f)) = (cells[start].date(), cells[first].date()) {
            if f < s {
                st.issues.add(Warning, "FIRST_PAYMENT_BEFORE_START", CREDITS, "first_payment_date", n, &key, text(&row, first), None);
            }
        }
        if let (Some(b), Some(a)) = (cells[balance].number(), cells[original].number()) {
            if b > a {
                st.issues.add(Warning, "BALANCE_ABOVE_ORIGINAL", CREDITS, "outstanding_principal_balance", n, &key, text(&row, balance), None);
            }
        }
        if cells[status].is("CLOSED") && cells[balance].number().is_some_and(|b| !b.is_zero()) {
            st.issues.add(Warning, "CLOSED_WITH_BALANCE", CREDITS, "outstanding_principal_balance", n, &key, text(&row, balance), None);
        }
        if cells[status].is("CLOSED") && cells[closing] == Cell::Null {
            st.issues.add(Warning, "CLOSED_WITHOUT_DATE", CREDITS, "loan_closing_date", n, &key, None, None);
        }

        // The bank columns are never changed. The fixed columns start with the bank values.
        for (to, from) in fixed.into_iter().zip([total, open, paid]) {
            cells[to] = cells[from].clone();
        }
        match plan {
            Some(p) if p.rows == 0 => {
                st.issues.add(Error, "NO_PAYMENT_PLAN", CREDITS, "loan_account_number", n, &key, Some(&key), None);
            }
            // A missing installment is missing cash flow, so the load stops.
            // The plan is trusted only if it is complete: installments 1..n, up to the maturity.
            Some(p) if !p.broken && p.last_no != p.rows => {
                let note = format!("{} rows, last installment {}", p.rows, p.last_no);
                st.issues.add(Error, "PLAN_HAS_GAPS", CREDITS, "loan_account_number", n, &key, Some(&note), None);
            }
            Some(p) if !p.broken && cells[maturity].date().is_some_and(|m| p.last_due < m) => {
                let note = format!("plan ends {}, maturity {}", norm::iso(p.last_due), text(&row, maturity).unwrap_or(""));
                st.issues.add(Error, "PLAN_ENDS_EARLY", CREDITS, "final_maturity_date", n, &key, Some(&note), None);
            }
            Some(p) if !p.broken => {
                let want = [i64::from(p.rows), i64::from(p.rows - p.closed), i64::from(p.closed)];
                let have = [cells[total].int(), cells[open].int(), cells[paid].int()];
                if have.iter().all(Option::is_some) && have != want.map(Some) {
                    let show = |v: [i64; 3]| format!("total={} open={} paid={}", v[0], v[1], v[2]);
                    let old = show(have.map(|v| v.unwrap_or_default()));
                    st.issues.add(Corrected, "INSTALLMENT_COUNT_FROM_PLAN", CREDITS, "fixed_total_installment_count", n, &key, Some(&old), Some(show(want)));
                }
                for (i, v) in fixed.into_iter().zip(want) {
                    cells[i] = Cell::Int(v);
                }
                for (i, due, rule) in [(first, p.first_due, "FIRST_PAYMENT_NOT_IN_PLAN"), (maturity, p.last_due, "MATURITY_NOT_IN_PLAN")] {
                    if cells[i].date().is_some_and(|d| d != due) {
                        st.issues.add(Warning, rule, CREDITS, schema[i].name, n, &key, text(&row, i), None);
                    }
                }
            }
            _ => {}
        }
        profile_row(&mut profile, schema, &cells);
        write_row(&mut out, &mut buf, &cells, line)?;
    }
    out.flush()?;
    Ok(profile.finish())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn credit(id: &str, change: &[(&str, &str)]) -> String {
        let mut v = json!({
            "loan_account_number": id, "customer_id": "C1", "customer_type": "I", "loan_status_code": "A",
            "days_past_due": "0", "final_maturity_date": "20250301", "total_installment_count": "2",
            "outstanding_installment_count": "1", "paid_installment_count": "1", "first_payment_date": "20250201",
            "original_loan_amount": "1000", "outstanding_principal_balance": "500", "nominal_interest_rate": "50",
            "total_interest_amount": "10", "kkdf_rate": "15", "kkdf_amount": "1", "bsmv_rate": "15",
            "bsmv_amount": "1", "loan_start_date": "20250101", "loan_closing_date": "", "grace_period_months": "0",
            "installment_frequency": "1", "internal_rating": "3", "external_rating": "", "insurance_included": "H",
            "customer_district_code": "D1", "customer_province_code": "P1",
        });
        for (k, x) in change {
            v[*k] = json!(x);
        }
        v.to_string()
    }

    fn payment(id: &str, no: u32, change: &[(&str, &str)]) -> String {
        let mut v = json!({
            "loan_account_number": id, "installment_number": no, "scheduled_payment_date": format!("2025-0{}-01", no + 1),
            "installment_amount": "500", "principal_component": "490", "interest_component": "10", "kkdf_component": "0",
            "bsmv_component": "0", "installment_status": "A", "remaining_principal": "0", "remaining_interest": "0",
            "remaining_kkdf": "0", "remaining_bsmv": "0", "actual_payment_date": "",
        });
        if no == 1 {
            v["installment_status"] = json!("K");
            v["actual_payment_date"] = json!("20250201");
        }
        for (k, x) in change {
            v[*k] = json!(x);
        }
        v.to_string()
    }

    fn check(credits: &[String], payments: &[String], mapping: &[(&str, &str)]) -> (Value, String) {
        check_with("RETAIL", credits, payments, mapping, None)
    }

    fn check_with(loan_type: &str, credits: &[String], payments: &[String], mapping: &[(&str, &str)], percent: Option<bool>) -> (Value, String) {
        let dir = tempfile::tempdir().unwrap();
        let p = |n: &str| dir.path().join(n);
        std::fs::write(p("c"), credits.join("\n")).unwrap();
        std::fs::write(p("p"), payments.join("\n")).unwrap();
        let report = run(&Options {
            loan_type,
            plain_rate_is_percent: percent,
            credits_in: &p("c"),
            payments_in: &p("p"),
            credits_out: &p("co"),
            payments_out: &p("po"),
            mapping: mapping.iter().map(|(a, b)| (a.to_string(), b.to_string())).collect(),
            sample_cap: 10,
        })
        .unwrap();
        (report, std::fs::read_to_string(p("co")).unwrap())
    }

    fn rules(r: &Value) -> Vec<&str> {
        r["summary"].as_array().unwrap().iter().map(|v| v["rule"].as_str().unwrap()).collect()
    }

    fn plan(id: &str) -> Vec<String> {
        vec![payment(id, 1, &[]), payment(id, 2, &[])]
    }

    #[test]
    fn clean_data_has_no_issues() {
        let (r, out) = check(&[credit("L1", &[])], &plan("L1"), &[]);
        assert_eq!(rules(&r), Vec::<&str>::new());
        assert!(out.starts_with("L1\tC1\tI\tACTIVE\t0\t2025-03-01\t2\t1\t1\t2\t1\t1\t2025-02-01\t1000\t500\t0.50\t"), "{out}");
    }

    #[test]
    fn payment_without_loan_is_an_error() {
        let mut p = plan("L1");
        p.push(payment("L9", 1, &[]));
        let (r, _) = check(&[credit("L1", &[])], &p, &[]);
        assert_eq!(rules(&r), ["ORPHAN_PAYMENT"]);
        assert_eq!(r["error_count"], 1);
    }

    #[test]
    fn duplicates_are_errors() {
        let mut p = plan("L1");
        p.push(payment("L1", 2, &[]));
        let (r, _) = check(&[credit("L1", &[]), credit("L1", &[])], &p, &[]);
        assert!(rules(&r).contains(&"DUPLICATE_LOAN") && rules(&r).contains(&"DUPLICATE_INSTALLMENT"));
    }

    #[test]
    fn installment_counts_come_from_a_complete_plan() {
        let (r, out) = check(&[credit("L1", &[("total_installment_count", "0")])], &plan("L1"), &[]);
        assert_eq!(rules(&r), ["INSTALLMENT_COUNT_FROM_PLAN"]);
        assert_eq!(r["error_count"], 0);
        assert_eq!(r["samples"][0]["raw"], "total=0 open=1 paid=1");
        // The bank value (0) stays. The fixed columns follow it.
        assert!(out.contains("\t0\t1\t1\t2\t1\t1\t"), "{out}");
    }

    #[test]
    fn examples_show_the_source_rows() {
        // Own row and the plan of the same loan only.
        let credits = [credit("L0", &[]), credit("L1", &[("total_installment_count", "9")])];
        let payments = [plan("L0"), plan("L1")].concat();
        let (r, _) = check(&credits, &payments, &[]);
        let e = &r["examples"][0];
        assert_eq!((&e["rule"], &e["key"]), (&json!("INSTALLMENT_COUNT_FROM_PLAN"), &json!("L1")));
        let rows: Vec<_> = e["rows"].as_array().unwrap().iter().map(|x| (x["dataset"].as_str().unwrap(), x["line"].as_u64().unwrap())).collect();
        assert_eq!(rows, [("credits", 3), ("payments", 4), ("payments", 5)]);
        assert_eq!(e["rows"][0]["values"]["total_installment_count"], "9");

        // Both rows of a duplicate loan, each one time.
        let (r, _) = check(&[credit("L1", &[]), credit("L1", &[])], &plan("L1"), &[]);
        assert_eq!(r["examples"][0]["rule"], "DUPLICATE_LOAN");
        assert_eq!(r["examples"][0]["rows"].as_array().unwrap().len(), 2);

        // A mixed rate column shows rows from both sides.
        let mixed = [credit("L1", &[]), credit("L2", &[("nominal_interest_rate", "0.85")])];
        let (r, _) = check(&mixed, &[plan("L1"), plan("L2")].concat(), &[]);
        assert_eq!(r["examples"][0]["rule"], "RATE_UNIT_MIXED");
        assert_eq!(r["examples"][0]["rows"].as_array().unwrap().len(), 2);
    }

    #[test]
    fn examples_are_limited_and_safe_to_store() {
        let bad: Vec<_> = (0..9).map(|i| credit(&format!("L{i}"), &[("loan_start_date", "x")])).collect();
        let plans: Vec<_> = (0..9).flat_map(|i| plan(&format!("L{i}"))).collect();
        assert_eq!(check(&bad, &plans, &[]).0["examples"].as_array().unwrap().len(), 3);
        let (r, _) = check(&[credit("L1", &[]), "{\"a\":\"\\u0000\"}".into(), "{\0".into()], &plan("L1"), &[]);
        assert_eq!(r["examples"].as_array().unwrap().len(), 2);
        for e in r["examples"].as_array().unwrap() {
            assert!(e["rows"][0]["text"].is_string() && !e["rows"][0]["text"].as_str().unwrap().contains('\0'));
        }
    }

    #[test]
    fn examples_of_a_gap_a_missing_column_and_a_moved_line() {
        // Installment 2 is in a damaged row, so it is not a part of the plan.
        let damaged = payment("L1", 2, &[]).replace('}', ",\"_extra\":[\"x\"]}");
        let (r, _) = check(&[credit("L1", &[])], &[payment("L1", 1, &[]), damaged, payment("L1", 3, &[])], &[]);
        let gap = r["examples"].as_array().unwrap().iter().find(|e| e["rule"] == "PLAN_HAS_GAPS").unwrap();
        let plan_rows = gap["rows"].as_array().unwrap().iter().filter(|x| x["dataset"] == "payments");
        assert_eq!(plan_rows.map(|x| x["values"]["installment_number"].as_str().unwrap()).collect::<Vec<_>>(), ["1", "3"]);

        let short = credit("L1", &[]).replace("\"customer_id\":\"C1\",", "").replace('}', ",\"_line\":7}");
        let (r, _) = check(&[short], &plan("L1"), &[]);
        let e = r["examples"].as_array().unwrap().iter().find(|e| e["rule"] == "MISSING_COLUMN").unwrap();
        assert_eq!((&e["field"], &e["rows"][0]["line"]), (&json!("customer_id"), &json!(7)));
        assert!(e["rows"][0]["values"].get("_line").is_none() && !rules(&r).contains(&"UNKNOWN_COLUMN"));
    }

    #[test]
    fn bank_row_is_kept_as_it_was_sent() {
        let row = credit("L1", &[("nominal_interest_rate", "%18,5"), ("customer_id", "a\\b\"c"), ("fixed_paid_installment_count", "77")]);
        let (r, out) = check(&[row.clone()], &plan("L1"), &[]);
        assert_eq!(r["error_count"], 0);
        let last = out.trim_end().rsplit('\t').next().unwrap().replace("\\\\", "\\");
        assert_eq!(last, row);
        assert!(out.contains("\t2\t1\t1\t2\t1\t1\t"), "a fixed column in the bank file is ignored: {out}");
    }

    #[test]
    fn row_that_cannot_be_stored_is_an_error() {
        for bad in ["{\"a\":\t1}", "{\"a\":\"\\u0000\"}"] {
            let (r, _) = check(&[credit("L1", &[]), bad.into()], &plan("L1"), &[]);
            assert!(rules(&r).contains(&"INVALID_ROW"), "{bad}");
        }
    }

    /// One wrong value per rule. The data is clean except for this value,
    /// so the test fails if the rule is removed or if a different rule reacts.
    #[test]
    fn every_credit_rule() {
        let long = "x".repeat(101);
        for (rule, severity, field, value) in [
            ("MISSING_REQUIRED", "ERROR", "customer_id", " "),
            ("INVALID_TEXT", "ERROR", "customer_id", "a\u{7}b"),
            ("INVALID_TEXT", "ERROR", "customer_id", long.as_str()),
            ("UNKNOWN_CODE", "ERROR", "customer_type", "Z"),
            ("UNKNOWN_CODE", "ERROR", "insurance_included", "belki"),
            ("UNKNOWN_CATEGORY", "ERROR", "loan_status_code", "KPL"),
            ("INVALID_DATE", "ERROR", "loan_start_date", "31.02.2025"),
            ("INVALID_NUMBER", "ERROR", "original_loan_amount", "abc"),
            ("AMBIGUOUS_NUMBER", "ERROR", "original_loan_amount", "1.234"),
            ("NEGATIVE_VALUE", "ERROR", "total_interest_amount", "-1"),
            ("OUT_OF_RANGE", "ERROR", "original_loan_amount", "1000000000000000"),
            ("NEGATIVE_VALUE", "ERROR", "nominal_interest_rate", "-5%"),
            ("OUT_OF_RANGE", "ERROR", "nominal_interest_rate", "1001%"),
            ("OUT_OF_RANGE", "ERROR", "bsmv_rate", "500"),
            ("OUT_OF_RANGE", "ERROR", "kkdf_rate", "101%"),
            ("OUT_OF_RANGE", "ERROR", "days_past_due", "-1"),
            ("OUT_OF_RANGE", "ERROR", "days_past_due", "20001"),
            ("AMBIGUOUS_NUMBER", "ERROR", "days_past_due", "1.000"),
            ("INVALID_NUMBER", "ERROR", "days_past_due", "1.5"),
            ("INVALID_NUMBER", "ERROR", "days_past_due", "5 TL"),
            ("MATURITY_BEFORE_START", "ERROR", "loan_start_date", "20260101"),
            ("PLAN_ENDS_EARLY", "ERROR", "final_maturity_date", "20250401"),
            ("MATURITY_NOT_IN_PLAN", "WARNING", "final_maturity_date", "20250215"),
            ("FIRST_PAYMENT_NOT_IN_PLAN", "WARNING", "first_payment_date", "20250202"),
            ("FIRST_PAYMENT_BEFORE_START", "WARNING", "loan_start_date", "20250210"),
            ("BALANCE_ABOVE_ORIGINAL", "WARNING", "outstanding_principal_balance", "1001"),
            ("CLOSED_WITH_BALANCE", "WARNING", "loan_status_code", "K"),
            ("CLOSED_WITHOUT_DATE", "WARNING", "loan_status_code", "K"),
            ("ROUNDED", "WARNING", "original_loan_amount", "12345.67899"),
            ("ROUNDED", "WARNING", "nominal_interest_rate", "50.1234567"),
            ("INSTALLMENT_COUNT_FROM_PLAN", "CORRECTED", "paid_installment_count", "0"),
        ] {
            let (r, _) = check(&[credit("L1", &[(field, value)])], &plan("L1"), &[]);
            let found = r["summary"].as_array().unwrap();
            assert!(found.iter().any(|v| v["rule"] == rule && v["severity"] == severity), "{rule} {field}={value}: {found:?}");
            assert_eq!(r["error_count"].as_u64().unwrap() > 0, severity == "ERROR", "{rule} {field}={value}: {found:?}");
        }
    }

    #[test]
    fn every_payment_rule() {
        for (rule, severity, no, field, value) in [
            ("MISSING_REQUIRED", "ERROR", 1, "installment_amount", ""),
            ("INVALID_DATE", "ERROR", 1, "actual_payment_date", "20251301"),
            ("NEGATIVE_VALUE", "ERROR", 1, "principal_component", "-490"),
            ("OUT_OF_RANGE", "ERROR", 1, "installment_number", "0"),
            ("OUT_OF_RANGE", "ERROR", 1, "installment_number", "601"),
            ("UNKNOWN_CATEGORY", "ERROR", 1, "installment_status", "?"),
            ("PAID_WITHOUT_DATE", "WARNING", 1, "actual_payment_date", ""),
            ("OPEN_WITH_PAYMENT_DATE", "WARNING", 2, "actual_payment_date", "20250228"),
        ] {
            let change = [(field, value)];
            let rows: Vec<_> = (1..=2).map(|i| payment("L1", i, if i == no { &change[..] } else { &[] })).collect();
            let (r, _) = check(&[credit("L1", &[])], &rows, &[]);
            let found = r["summary"].as_array().unwrap();
            assert!(found.iter().any(|v| v["rule"] == rule && v["severity"] == severity), "{rule} {field}={value}: {found:?}");
            assert_eq!(r["error_count"].as_u64().unwrap() > 0, severity == "ERROR", "{rule} {field}={value}: {found:?}");
        }
    }

    #[test]
    fn broken_payment_line_is_an_error() {
        let (r, _) = check(&[credit("L1", &[])], &[plan("L1"), vec!["{\"x\"".into()]].concat(), &[]);
        assert_eq!((rules(&r), r["error_count"].as_u64()), (vec!["INVALID_ROW"], Some(1)));
    }

    #[test]
    fn commercial_codes_and_probability_have_a_range() {
        let more = [
            ("loan_product_type", "4"), ("loan_status_flag", "A"), ("customer_region_code", "R1"), ("sector_code", "4"),
            ("internal_credit_rating", "3"), ("risk_class", "1"), ("customer_segment", "1"),
        ];
        for (value, sector, errors) in [("0.02", "4", 0), ("1.01", "4", 1), ("-0.1", "4", 1), ("0.02", "1000000", 1), ("0.02", "-4", 1)] {
            let c = credit("L1", &[&more[..], &[("default_probability", value), ("sector_code", sector)]].concat());
            let (r, _) = check_with("COMMERCIAL", &[c], &plan("L1"), &[], None);
            assert_eq!(r["error_count"], errors, "{value} {sector}");
        }
    }

    #[test]
    fn missing_payments_stop_the_load() {
        let two = [credit("L1", &[]), credit("L2", &[])];
        let (r, _) = check(&two, &plan("L1"), &[]);
        assert_eq!(rules(&r), ["NO_PAYMENT_PLAN"]);
        // The middle of the plan is missing.
        let (r, _) = check(&two[..1], &[payment("L1", 2, &[])], &[]);
        assert_eq!(rules(&r), ["PLAN_HAS_GAPS"]);
        // The end of the plan is missing. The numbers 1..n alone do not show it.
        let (r, out) = check(&two[..1], &[payment("L1", 1, &[])], &[]);
        assert_eq!(rules(&r), ["PLAN_ENDS_EARLY"]);
        assert!(out.contains("\t2\t1\t1\t2\t1\t1\t"), "the short plan does not correct the loan: {out}");
        assert_eq!(r["error_count"], 1);
    }

    #[test]
    fn broken_plan_does_not_correct_the_loan() {
        let c = [credit("L1", &[("total_installment_count", "9")])];
        let p = [payment("L1", 1, &[]), payment("L1", 2, &[("installment_amount", "x")])];
        let (r, out) = check(&c, &p, &[]);
        assert_eq!(rules(&r), ["INVALID_NUMBER"]);
        assert!(out.contains("\t9\t1\t1\t9\t1\t1\t"), "{out}");
    }

    #[test]
    fn file_of_the_other_loan_type_is_refused() {
        let (r, _) = check_with("COMMERCIAL", &[credit("L1", &[])], &plan("L1"), &[], None);
        let of = |rule: &str| r["samples"].as_array().unwrap().iter().filter(|s| s["rule"] == rule).count();
        assert_eq!(of("MISSING_COLUMN"), 8);
        assert_eq!(of("UNKNOWN_COLUMN"), 3);
    }

    #[test]
    fn unknown_column_is_a_warning() {
        let (r, _) = check(&[credit("L1", &[("branch", "x")])], &plan("L1"), &[]);
        assert_eq!((rules(&r), r["error_count"].as_u64()), (vec!["UNKNOWN_COLUMN"], Some(0)));
    }

    #[test]
    fn unit_of_a_mixed_rate_column_is_not_guessed() {
        let p: Vec<_> = [plan("L1"), plan("L2")].concat();
        let c = [credit("L1", &[("nominal_interest_rate", "0.45")]), credit("L2", &[("nominal_interest_rate", "1.05")])];
        let first_rate = |out: &str| out.lines().next().unwrap().split('\t').nth(15).unwrap().to_string();
        let (r, _) = check(&c, &p, &[]);
        assert_eq!((rules(&r), r["error_count"].as_u64()), (vec!["RATE_UNIT_MIXED"], Some(1)));
        // The unit of the bank is configured, so there is nothing to guess.
        let (r, out) = check_with("RETAIL", &c, &p, &[], Some(true));
        assert_eq!((rules(&r).len(), first_rate(&out).as_str()), (0, "0.0045"));
        let (r, out) = check_with("RETAIL", &[c[0].clone()], &plan("L1"), &[], Some(false));
        assert!(first_rate(&out) == "0.45" && !rules(&r).contains(&"RATE_UNIT_ASSUMED"));
        // Only values below 1: a fraction, and the user sees the assumption.
        let (r, out) = check(&c[..1], &plan("L1"), &[]);
        assert_eq!((rules(&r), first_rate(&out).as_str()), (vec!["RATE_UNIT_ASSUMED"], "0.45"));
    }

    #[test]
    fn unknown_status_blocks_the_load_until_it_is_mapped() {
        let c = [credit("L1", &[("loan_status_code", "KPL")])];
        let (r, _) = check(&c, &plan("L1"), &[]);
        assert_eq!(rules(&r), ["UNKNOWN_CATEGORY"]);
        assert_eq!(r["unknown_categories"]["KPL"], 1);
        let (r, out) = check(&c, &plan("L1"), &[("kpl", "CLOSED")]);
        assert_eq!(r["error_count"], 0);
        assert!(rules(&r).contains(&"CATEGORY_MAPPED_BY_LLM") && out.contains("\tCLOSED\t"));
    }

    #[test]
    fn broken_line_and_missing_field_are_errors() {
        let (r, _) = check(&[credit("L1", &[("customer_id", " ")]), "{\"a\":".into()], &plan("L1"), &[]);
        assert!(rules(&r).contains(&"MISSING_REQUIRED") && rules(&r).contains(&"INVALID_ROW"));
    }

    #[test]
    fn empty_files_are_errors() {
        let (r, _) = check(&[], &[], &[]);
        assert_eq!(r["error_count"], 2);
    }

    #[test]
    fn every_issue_is_counted_but_the_sample_is_limited() {
        let c: Vec<_> = (0..50).map(|i| credit(&format!("L{i}"), &[("days_past_due", "x")])).collect();
        let p: Vec<_> = (0..50).flat_map(|i| plan(&format!("L{i}"))).collect();
        let (r, _) = check(&c, &p, &[]);
        assert_eq!(r["error_count"], 50);
        assert_eq!(r["samples"].as_array().unwrap().len(), 10);
    }

    #[test]
    fn profile_statistics() {
        let p: Vec<_> = [plan("L1"), plan("L2")].concat();
        let (r, _) = check(&[credit("L1", &[]), credit("L2", &[("original_loan_amount", "3000")])], &p, &[]);
        let f = r["profile"]["credits"].as_array().unwrap().iter().find(|f| f["field"] == "original_loan_amount").unwrap().clone();
        assert_eq!((f["min"].as_f64(), f["max"].as_f64(), f["avg"].as_f64()), (Some(1000.0), Some(3000.0), Some(2000.0)));
        assert!((f["stddev"].as_f64().unwrap() - 1414.2135).abs() < 0.001);
        let c = r["profile"]["credits"].as_array().unwrap().iter().find(|f| f["field"] == "loan_closing_date").unwrap().clone();
        assert_eq!(c["null_ratio"], 1.0);
    }

    #[test]
    fn text_with_a_backslash_is_escaped() {
        let (_, out) = check(&[credit("L1", &[("customer_id", "a\\Nb")])], &plan("L1"), &[]);
        assert!(out.contains("\ta\\\\Nb\t"));
    }
}
