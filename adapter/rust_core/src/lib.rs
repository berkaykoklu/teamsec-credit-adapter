//! Streaming validation, normalisation and profiling of loan files.

pub mod engine;
pub mod evidence;
pub mod issues;
pub mod normalize;
pub mod profile;
pub mod record;
pub mod schema;

#[cfg(feature = "python")]
mod python {
    use pyo3::exceptions::{PyOSError, PyValueError};
    use pyo3::prelude::*;
    use std::collections::HashMap;
    use std::path::PathBuf;

    use crate::{engine, normalize, schema};

    /// Reads two NDJSON files, writes two PostgreSQL COPY files, returns a JSON report.
    #[pyfunction]
    #[pyo3(signature = (loan_type, credits_in, payments_in, credits_out, payments_out, mapping, sample_cap=100, plain_rate_is_percent=None))]
    #[allow(clippy::too_many_arguments)]
    fn process(
        py: Python<'_>,
        loan_type: &str,
        credits_in: PathBuf,
        payments_in: PathBuf,
        credits_out: PathBuf,
        payments_out: PathBuf,
        mapping: HashMap<String, String>,
        sample_cap: u64,
        plain_rate_is_percent: Option<bool>,
    ) -> PyResult<String> {
        // The GIL is not needed here, so other Python threads continue.
        py.detach(|| {
            engine::run(&engine::Options {
                loan_type,
                credits_in: &credits_in,
                payments_in: &payments_in,
                credits_out: &credits_out,
                payments_out: &payments_out,
                mapping: mapping.into_iter().collect(),
                sample_cap,
                plain_rate_is_percent,
            })
        })
        .map(|v| v.to_string())
        .map_err(|e| PyOSError::new_err(e.to_string()))
    }

    /// Column names in the order of the COPY files.
    #[pyfunction]
    fn columns(dataset: &str) -> PyResult<Vec<&'static str>> {
        let s = if dataset == "PAYMENT" { Some(schema::PAYMENT) } else { schema::credit_schema(dataset) };
        Ok(s.ok_or_else(|| PyValueError::new_err("unknown dataset"))?.iter().map(|f| f.name).collect())
    }

    #[pyfunction]
    fn category_key(raw: &str) -> String {
        normalize::category_key(raw)
    }

    #[pymodule]
    fn credit_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
        m.add_function(wrap_pyfunction!(process, m)?)?;
        m.add_function(wrap_pyfunction!(columns, m)?)?;
        m.add_function(wrap_pyfunction!(category_key, m)?)
    }
}
