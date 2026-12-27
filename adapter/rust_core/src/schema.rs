//! Field definitions for the two loan types and the payment plan.

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Kind {
    /// Identifier or free code. Kept as text.
    Text,
    /// ACTIVE / CLOSED / DEFAULTED.
    Status,
    /// E/H (evet/hayir) -> true/false.
    YesNo,
    /// One of a closed list of codes. The code is kept as it is.
    Code(&'static [&'static str]),
    Date,
    Money,
    /// Percent, fraction or bps in the source. Decimal fraction in the output.
    /// `max` is the highest plausible fraction (1 = 100 %).
    Rate { max: u32 },
    /// Already a fraction between 0 and 1.
    Probability,
    Int { min: i64, max: i64 },
    /// A number that names a group. It is profiled as a category.
    IntCode,
}

impl Kind {
    pub fn is_categorical(self) -> bool {
        matches!(self, Kind::Text | Kind::Status | Kind::YesNo | Kind::Code(_) | Kind::IntCode)
    }
}

pub struct Field {
    pub name: &'static str,
    pub kind: Kind,
    pub required: bool,
    /// Calculated by us. A column with this name in the bank file is ignored.
    pub derived: bool,
}

const fn req(name: &'static str, kind: Kind) -> Field {
    Field { name, kind, required: true, derived: false }
}
const fn opt(name: &'static str, kind: Kind) -> Field {
    Field { name, kind, required: false, derived: false }
}
const fn fixed(name: &'static str, kind: Kind) -> Field {
    Field { name, kind, required: true, derived: true }
}

/// Interest can be above 100 % a year. A tax rate cannot.
const INTEREST: Kind = Kind::Rate { max: 10 };
const TAX: Kind = Kind::Rate { max: 1 };
const COUNT: Kind = Kind::Int { min: 0, max: 600 };
// The meaning of T and V is not documented by the bank, so the codes are kept.
const CUSTOMER_TYPE: Kind = Kind::Code(&["I", "T", "V"]);

pub static RETAIL: &[Field] = &[
    req("loan_account_number", Kind::Text),
    req("customer_id", Kind::Text),
    req("customer_type", CUSTOMER_TYPE),
    req("loan_status_code", Kind::Status),
    req("days_past_due", Kind::Int { min: 0, max: 20_000 }),
    req("final_maturity_date", Kind::Date),
    req("total_installment_count", COUNT),
    req("outstanding_installment_count", COUNT),
    req("paid_installment_count", COUNT),
    fixed("fixed_total_installment_count", COUNT),
    fixed("fixed_outstanding_installment_count", COUNT),
    fixed("fixed_paid_installment_count", COUNT),
    req("first_payment_date", Kind::Date),
    req("original_loan_amount", Kind::Money),
    req("outstanding_principal_balance", Kind::Money),
    req("nominal_interest_rate", INTEREST),
    req("total_interest_amount", Kind::Money),
    req("kkdf_rate", TAX),
    req("kkdf_amount", Kind::Money),
    req("bsmv_rate", TAX),
    req("bsmv_amount", Kind::Money),
    opt("grace_period_months", COUNT),
    opt("installment_frequency", COUNT),
    req("loan_start_date", Kind::Date),
    opt("loan_closing_date", Kind::Date),
    opt("internal_rating", Kind::Int { min: 0, max: 1_000 }),
    opt("external_rating", Kind::Int { min: 0, max: 10_000 }),
    opt("insurance_included", Kind::YesNo),
    opt("customer_district_code", Kind::Text),
    opt("customer_province_code", Kind::Text),
];

pub static COMMERCIAL: &[Field] = &[
    req("loan_account_number", Kind::Text),
    req("customer_id", Kind::Text),
    req("customer_type", CUSTOMER_TYPE),
    req("loan_status_code", Kind::Status),
    req("days_past_due", Kind::Int { min: 0, max: 20_000 }),
    req("final_maturity_date", Kind::Date),
    req("total_installment_count", COUNT),
    req("outstanding_installment_count", COUNT),
    req("paid_installment_count", COUNT),
    fixed("fixed_total_installment_count", COUNT),
    fixed("fixed_outstanding_installment_count", COUNT),
    fixed("fixed_paid_installment_count", COUNT),
    req("first_payment_date", Kind::Date),
    req("original_loan_amount", Kind::Money),
    req("outstanding_principal_balance", Kind::Money),
    req("nominal_interest_rate", INTEREST),
    req("total_interest_amount", Kind::Money),
    req("kkdf_rate", TAX),
    req("kkdf_amount", Kind::Money),
    req("bsmv_rate", TAX),
    req("bsmv_amount", Kind::Money),
    opt("grace_period_months", COUNT),
    opt("installment_frequency", COUNT),
    req("loan_start_date", Kind::Date),
    opt("loan_closing_date", Kind::Date),
    opt("internal_rating", Kind::Int { min: 0, max: 1_000 }),
    opt("external_rating", Kind::Int { min: 0, max: 10_000 }),
    opt("loan_product_type", Kind::IntCode),
    opt("loan_status_flag", Kind::Status),
    opt("customer_region_code", Kind::Text),
    opt("sector_code", Kind::IntCode),
    opt("internal_credit_rating", Kind::IntCode),
    opt("default_probability", Kind::Probability),
    opt("risk_class", Kind::IntCode),
    opt("customer_segment", Kind::IntCode),
];

pub static PAYMENT: &[Field] = &[
    req("loan_account_number", Kind::Text),
    req("installment_number", Kind::Int { min: 1, max: 600 }),
    opt("actual_payment_date", Kind::Date),
    req("scheduled_payment_date", Kind::Date),
    req("installment_amount", Kind::Money),
    req("principal_component", Kind::Money),
    req("interest_component", Kind::Money),
    req("kkdf_component", Kind::Money),
    req("bsmv_component", Kind::Money),
    req("installment_status", Kind::Status),
    req("remaining_principal", Kind::Money),
    req("remaining_interest", Kind::Money),
    req("remaining_kkdf", Kind::Money),
    req("remaining_bsmv", Kind::Money),
];

pub fn credit_schema(loan_type: &str) -> Option<&'static [Field]> {
    match loan_type {
        "RETAIL" => Some(RETAIL),
        "COMMERCIAL" => Some(COMMERCIAL),
        _ => None,
    }
}

pub fn index_of(schema: &[Field], name: &str) -> usize {
    schema.iter().position(|f| f.name == name).expect("field is in the schema")
}
