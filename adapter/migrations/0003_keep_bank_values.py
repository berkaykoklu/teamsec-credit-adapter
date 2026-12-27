"""Keeps the bank values: the fixed counts get their own columns, and every row has its source."""

from django.db import migrations

ADD = """
-- The new columns need the source file. The data is only a copy of the bank data,
-- so it is removed here, and the worker loads it again.
TRUNCATE warehouse.credit, warehouse.payment, adapter_datasetprofile;

ALTER TABLE warehouse.credit
    ADD COLUMN fixed_total_installment_count integer NOT NULL,
    ADD COLUMN fixed_outstanding_installment_count integer NOT NULL,
    ADD COLUMN fixed_paid_installment_count integer NOT NULL,
    ADD COLUMN bank_row jsonb NOT NULL;
ALTER TABLE warehouse.payment ADD COLUMN bank_row jsonb NOT NULL;

COMMENT ON COLUMN warehouse.credit.total_installment_count
    IS 'Bank value. For analysis use fixed_total_installment_count.';
COMMENT ON COLUMN warehouse.credit.outstanding_installment_count
    IS 'Bank value. For analysis use fixed_outstanding_installment_count.';
COMMENT ON COLUMN warehouse.credit.paid_installment_count
    IS 'Bank value. For analysis use fixed_paid_installment_count.';
COMMENT ON COLUMN warehouse.credit.bank_row IS 'The row as the bank sent it, before normalisation.';
COMMENT ON COLUMN warehouse.payment.bank_row IS 'The row as the bank sent it, before normalisation.';
"""

DROP = """
ALTER TABLE warehouse.payment DROP COLUMN bank_row;
ALTER TABLE warehouse.credit
    DROP COLUMN bank_row,
    DROP COLUMN fixed_paid_installment_count,
    DROP COLUMN fixed_outstanding_installment_count,
    DROP COLUMN fixed_total_installment_count;
"""


class Migration(migrations.Migration):
    dependencies = [("adapter", "0002_warehouse")]
    operations = [migrations.RunSQL(ADD, DROP)]
