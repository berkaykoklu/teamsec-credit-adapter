//! Column statistics in one pass and in constant memory.

use rustc_hash::FxHashMap;
use serde_json::{json, Value};

use crate::normalize::{iso, Ymd};
use crate::schema::{Field, Kind};

/// Above this number of different values the unique count is a lower limit.
const MAX_UNIQUE: usize = 200_000;

#[derive(Default)]
struct Column {
    nulls: u64,
    count: u64,
    mean: f64,
    m2: f64,
    min: f64,
    max: f64,
    date_min: Ymd,
    date_max: Ymd,
    values: FxHashMap<Box<str>, u64>,
    capped: bool,
}

pub struct Profile {
    schema: &'static [Field],
    cols: Vec<Column>,
}

impl Profile {
    pub fn new(schema: &'static [Field]) -> Self {
        Self { schema, cols: schema.iter().map(|_| Column::default()).collect() }
    }

    pub fn null(&mut self, i: usize) {
        self.cols[i].nulls += 1;
    }

    /// Welford's method: stable for large sums.
    pub fn number(&mut self, i: usize, v: f64) {
        let c = &mut self.cols[i];
        if c.count == 0 {
            (c.min, c.max) = (v, v);
        } else {
            (c.min, c.max) = (c.min.min(v), c.max.max(v));
        }
        c.count += 1;
        let delta = v - c.mean;
        c.mean += delta / c.count as f64;
        c.m2 += delta * (v - c.mean);
    }

    pub fn date(&mut self, i: usize, v: Ymd) {
        let c = &mut self.cols[i];
        if c.count == 0 {
            (c.date_min, c.date_max) = (v, v);
        } else {
            (c.date_min, c.date_max) = (c.date_min.min(v), c.date_max.max(v));
        }
        c.count += 1;
    }

    pub fn category(&mut self, i: usize, v: &str) {
        let c = &mut self.cols[i];
        c.count += 1;
        if let Some(n) = c.values.get_mut(v) {
            *n += 1;
        } else if c.values.len() < MAX_UNIQUE {
            c.values.insert(v.into(), 1);
        } else {
            c.capped = true;
        }
    }

    pub fn finish(&self) -> Value {
        let fields = self.schema.iter().zip(&self.cols).map(|(f, c)| {
            let total = c.nulls + c.count;
            let ratio = if total == 0 { 0.0 } else { c.nulls as f64 / total as f64 };
            let mut out = json!({
                "field": f.name, "count": c.count, "null_count": c.nulls, "null_ratio": ratio,
            });
            let extra = match f.kind {
                Kind::Date => json!({
                    "type": "date",
                    "min": (c.count > 0).then(|| iso(c.date_min)),
                    "max": (c.count > 0).then(|| iso(c.date_max)),
                }),
                k if k.is_categorical() => {
                    let mut top: Vec<_> = c.values.iter().collect();
                    top.sort_by(|a, b| b.1.cmp(a.1).then(a.0.cmp(b.0)));
                    json!({
                        "type": "categorical",
                        "unique": c.values.len(),
                        "unique_is_exact": !c.capped,
                        "most_frequent": top.first().map(|t| t.0),
                        "most_frequent_count": top.first().map(|t| t.1),
                        "top": top.iter().take(5).map(|(v, n)| json!({"value": v, "count": n})).collect::<Vec<_>>(),
                    })
                }
                _ => json!({
                    "type": "numeric",
                    "min": (c.count > 0).then_some(c.min),
                    "max": (c.count > 0).then_some(c.max),
                    "avg": (c.count > 0).then_some(c.mean),
                    // Sample standard deviation, the same as stddev() in PostgreSQL.
                    "stddev": (c.count > 1).then(|| (c.m2 / (c.count - 1) as f64).sqrt()),
                }),
            };
            out.as_object_mut().unwrap().extend(extra.as_object().unwrap().clone());
            out
        });
        Value::Array(fields.collect())
    }
}
