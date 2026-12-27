//! Collects validation issues. Every issue is counted, a limited sample is kept.

use rustc_hash::FxHashMap;
use serde::Serialize;

#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug, PartialOrd, Ord, Serialize)]
#[serde(rename_all = "UPPERCASE")]
pub enum Severity {
    /// Blocks the load.
    Error,
    /// The value was wrong and a trusted source gave the right value.
    Corrected,
    /// Suspicious, but there is no safe correction.
    Warning,
}

#[derive(Serialize, Debug, Clone)]
pub struct Issue {
    pub severity: Severity,
    pub rule: &'static str,
    pub dataset: &'static str,
    pub field: &'static str,
    pub row: u64,
    pub key: String,
    pub raw: Option<String>,
    pub corrected: Option<String>,
    /// Example rows of an issue that belongs to the whole file (row 0).
    #[serde(skip)]
    pub pins: Vec<u64>,
}

type Group = (Severity, &'static str, &'static str, &'static str);

#[derive(Default)]
pub struct Issues {
    counts: FxHashMap<Group, u64>,
    pub samples: Vec<Issue>,
    pub cap: u64,
    pub errors: u64,
}

pub fn short(s: &str) -> String {
    // PostgreSQL cannot store NUL.
    s.chars().filter(|c| *c != '\0').take(200).collect()
}

impl Issues {
    pub fn new(cap: u64) -> Self {
        Self { cap, ..Default::default() }
    }

    #[allow(clippy::too_many_arguments)]
    pub fn add(
        &mut self,
        severity: Severity,
        rule: &'static str,
        dataset: &'static str,
        field: &'static str,
        row: u64,
        key: &str,
        raw: Option<&str>,
        corrected: Option<String>,
    ) {
        if severity == Severity::Error {
            self.errors += 1;
        }
        let n = self.counts.entry((severity, rule, dataset, field)).or_default();
        *n += 1;
        if *n <= self.cap {
            self.samples.push(Issue {
                severity, rule, dataset, field, row,
                key: short(key), raw: raw.map(short), corrected, pins: Vec::new(),
            });
        }
    }

    /// Adds example rows to the last sample, if it is the sample of this rule.
    pub fn pin(&mut self, rule: &str, rows: Vec<u64>) {
        if let Some(i) = self.samples.last_mut().filter(|i| i.rule == rule) {
            i.pins = rows;
        }
    }

    pub fn summary(&self) -> serde_json::Value {
        let mut v: Vec<_> = self.counts.iter().collect();
        v.sort_by(|a, b| a.0 .0.cmp(&b.0 .0).then(b.1.cmp(a.1)).then(a.0.cmp(b.0)));
        v.iter()
            .map(|((s, r, d, f), n)| serde_json::json!({"severity": s, "rule": r, "dataset": d, "field": f, "count": n}))
            .collect()
    }
}
