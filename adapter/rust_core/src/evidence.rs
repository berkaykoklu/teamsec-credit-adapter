//! Finds the source rows for a few issues of each rule, so that the user sees the problem in the file.

use rustc_hash::FxHashMap;
use serde::{de::IgnoredAny, Deserialize};
use serde_json::{json, Map, Value};
use std::borrow::Cow;
use std::io;
use std::path::Path;

use crate::issues::{short, Issue};
use crate::record::Lines;

const PER_RULE: usize = 3;
/// The highest installment number is 600.
const MAX_PLAN: usize = 600;
/// The bank adds this key if blank lines or line breaks in a value moved the row in the CSV.
const LINE: &str = "_line";
/// A plan can be long, so only these columns of it are kept.
const PLAN_COLUMNS: [&str; 4] = ["installment_number", "scheduled_payment_date", "actual_payment_date", "installment_status"];

/// The dataset in which all rows of the same loan are necessary to understand the rule.
fn context(rule: &str) -> Option<&'static str> {
    match rule {
        "DUPLICATE_LOAN" => Some("credits"),
        "DUPLICATE_INSTALLMENT" | "INSTALLMENT_COUNT_FROM_PLAN" | "PLAN_HAS_GAPS" | "PLAN_ENDS_EARLY"
        | "FIRST_PAYMENT_NOT_IN_PLAN" | "MATURITY_NOT_IN_PLAN" => Some("payments"),
        _ => None,
    }
}

#[derive(Deserialize)]
struct Key<'a> {
    #[serde(borrow, default)]
    loan_account_number: Option<Cow<'a, str>>,
    /// Only in a damaged row. The engine does not use such a row, so it is not a part of the plan.
    #[serde(default, rename = "_extra")]
    extra: Option<IgnoredAny>,
}

/// The values as the bank sent them. PostgreSQL cannot store NUL, so such a row is kept as plain text.
fn source_row(dataset: &str, row: u64, line: &[u8], plan_only: bool) -> Value {
    let parsed = if line.windows(6).any(|w| w == b"\\u0000") { None } else { serde_json::from_slice::<Map<String, Value>>(line).ok() };
    let Some(mut values) = parsed else {
        return json!({"dataset": dataset, "line": row + 1, "text": short(&String::from_utf8_lossy(line))});
    };
    // Row 1 is on line 2, after the header.
    let at = values.remove(LINE).and_then(|v| v.as_u64()).unwrap_or(row + 1);
    let values: Map<String, Value> = values
        .into_iter()
        .filter(|(k, _)| !plan_only || PLAN_COLUMNS.contains(&k.as_str()))
        .map(|(k, v)| (k, Value::String(v.as_str().map_or_else(|| short(&v.to_string()), short))))
        .collect();
    json!({"dataset": dataset, "line": at, "values": values})
}

pub fn collect(samples: &[Issue], credits: &Path, payments: &Path) -> io::Result<Vec<Value>> {
    let mut taken: FxHashMap<_, usize> = FxHashMap::default();
    let chosen: Vec<&Issue> = samples
        .iter()
        .filter(|i| {
            let n = taken.entry((i.rule, i.dataset, i.field)).or_default();
            *n += 1;
            *n <= PER_RULE
        })
        .collect();

    let mut rows: Vec<Vec<Value>> = vec![Vec::new(); chosen.len()];
    for (dataset, path) in [("credits", credits), ("payments", payments)] {
        let mut by_row: FxHashMap<u64, Vec<usize>> = FxHashMap::default();
        let mut by_loan: FxHashMap<&str, Vec<usize>> = FxHashMap::default();
        for (at, i) in chosen.iter().enumerate() {
            if i.dataset == dataset {
                for row in i.pins.iter().chain((i.row > 0).then_some(&i.row)) {
                    by_row.entry(*row).or_default().push(at);
                }
            }
            if context(i.rule) == Some(dataset) {
                by_loan.entry(&i.key).or_default().push(at);
            }
        }
        let last = by_row.keys().max().copied().unwrap_or(0);
        let mut lines = Lines::open(path)?;
        while let Some((n, line)) = lines.next_line()? {
            if by_loan.is_empty() && n > last {
                break;
            }
            let own = by_row.get(&n).map_or(&[][..], Vec::as_slice);
            for &at in own {
                rows[at].push(source_row(dataset, n, line, false));
            }
            if by_loan.is_empty() {
                continue;
            }
            let Ok(Key { loan_account_number: Some(loan), extra: None }) = serde_json::from_slice(line) else { continue };
            for &at in by_loan.get(loan.trim()).map_or(&[][..], Vec::as_slice) {
                if !own.contains(&at) && rows[at].len() <= MAX_PLAN {
                    rows[at].push(source_row(dataset, n, line, dataset == "payments"));
                }
            }
        }
    }
    Ok(chosen
        .iter()
        .zip(rows)
        .map(|(i, rows)| {
            json!({"severity": i.severity, "rule": i.rule, "dataset": i.dataset, "field": i.field,
                   "key": i.key, "raw": i.raw, "corrected": i.corrected, "rows": rows})
        })
        .collect())
}
