"""Synthetic loans for the tests. No bank data is in this repository."""

import csv
import io

COMMON = {
    "customer_type": "I",
    "loan_status_code": "A",
    "days_past_due": "0",
    "final_maturity_date": "20250301",
    "total_installment_count": "2",
    "outstanding_installment_count": "1",
    "paid_installment_count": "1",
    "first_payment_date": "20250201",
    "original_loan_amount": "1000",
    "outstanding_principal_balance": "500",
    "nominal_interest_rate": "50",
    "total_interest_amount": "10",
    "kkdf_rate": "15",
    "kkdf_amount": "1",
    "bsmv_rate": "15",
    "bsmv_amount": "1",
    "grace_period_months": "0",
    "installment_frequency": "1",
    "loan_start_date": "20250101",
    "loan_closing_date": "",
    "internal_rating": "3",
    "external_rating": "",
}
RETAIL = {"insurance_included": "H", "customer_district_code": "DISTRICT_1", "customer_province_code": "PROVINCE_1"}
COMMERCIAL = {
    "loan_product_type": "4",
    "loan_status_flag": "A",
    "customer_region_code": "REGION_1",
    "sector_code": "4",
    "internal_credit_rating": "3",
    "default_probability": "0.02",
    "risk_class": "1",
    "customer_segment": "1",
}


def _csv(rows: list[dict]) -> bytes:
    out = io.StringIO()
    w = csv.DictWriter(out, rows[0].keys(), delimiter=";")
    w.writeheader()
    w.writerows(rows)
    return out.getvalue().encode()


def credits(n: int, loan_type: str = "RETAIL", prefix: str = "L", **change) -> bytes:
    extra = RETAIL if loan_type == "RETAIL" else COMMERCIAL
    return _csv(
        [
            {"loan_account_number": f"{prefix}{i:05}", "customer_id": f"C{i % 7}"} | COMMON | extra | change
            for i in range(n)
        ]
    )


def payments(n: int, prefix: str = "L", **change) -> bytes:
    rows = []
    for i in range(n):
        for number in (1, 2):
            paid = number == 1
            rows.append(
                {
                    "loan_account_number": f"{prefix}{i:05}",
                    "installment_number": number,
                    "actual_payment_date": "20250201" if paid else "",
                    "scheduled_payment_date": f"2025-0{number + 1}-01",
                    "installment_amount": "505",
                    "principal_component": "500",
                    "interest_component": "4",
                    "kkdf_component": "0.50",
                    "bsmv_component": "0.50",
                    "installment_status": "K" if paid else "A",
                    "remaining_principal": "0" if paid else "500",
                    "remaining_interest": "0",
                    "remaining_kkdf": "0",
                    "remaining_bsmv": "0",
                }
                | change
            )
    return _csv(rows)
