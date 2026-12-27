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
}

type Group = (Severity, &'static str, &'static str, &'static str);

#[derive(Default)]
pub struct Issues {
    counts: FxHashMap<Group, u64>,
    pub samples: Vec<Issue>,
    pub cap: u64,
    pub errors: u64,
}

fn short(s: &str) -> String {
    s.chars().take(200).collect()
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
                key: short(key), raw: raw.map(short), corrected,
            });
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
