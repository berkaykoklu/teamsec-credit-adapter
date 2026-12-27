# Working notes

- Read `Architecture.md` first. It has the reasons for the design.
- Tenant data: only inside `tenant_scope(...)`. Never add `tenant_id` from a request parameter to a query.
- Money and rates are `Decimal` / `numeric`. Never float, except in the profile.
- A new validation rule: add it in `adapter/rust_core/src/engine.rs`, add a line to `every_credit_rule` or `every_payment_rule`, then add its Turkish label in `api/static/app.js` and its explanation in `api/static/rules.js`.
- A new column: `schema.rs`, a new migration for `warehouse.credit` or `warehouse.payment`, and `tests/data.py`.
- After a Rust change: `pip install ./adapter/rust_core`, then `pytest`.
- Checks before a commit: `cargo test`, `pytest`, `ruff check .`, `ruff format .`.
- Never commit bank CSV files or `.env`.
