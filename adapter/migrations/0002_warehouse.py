"""Warehouse tables, partitions, row-level security and rights of the application role."""

from django.db import migrations

CREATE = """
CREATE SCHEMA warehouse;

CREATE TABLE warehouse.credit (
    tenant_id varchar(20) NOT NULL,
    loan_type varchar(10) NOT NULL,
    loan_account_number varchar(100) NOT NULL,
    customer_id varchar(100) NOT NULL,
    customer_type varchar(10) NOT NULL,
    loan_status_code varchar(10) NOT NULL CHECK (loan_status_code IN ('ACTIVE', 'CLOSED', 'DEFAULTED')),
    days_past_due integer NOT NULL,
    final_maturity_date date NOT NULL,
    total_installment_count integer NOT NULL,
    outstanding_installment_count integer NOT NULL,
    paid_installment_count integer NOT NULL,
    first_payment_date date NOT NULL,
    original_loan_amount numeric(20, 4) NOT NULL,
    outstanding_principal_balance numeric(20, 4) NOT NULL,
    nominal_interest_rate numeric(12, 8) NOT NULL,
    total_interest_amount numeric(20, 4) NOT NULL,
    kkdf_rate numeric(12, 8) NOT NULL,
    kkdf_amount numeric(20, 4) NOT NULL,
    bsmv_rate numeric(12, 8) NOT NULL,
    bsmv_amount numeric(20, 4) NOT NULL,
    grace_period_months integer,
    installment_frequency integer,
    loan_start_date date NOT NULL,
    loan_closing_date date,
    internal_rating integer,
    external_rating integer,
    -- retail only
    insurance_included boolean,
    customer_district_code varchar(100),
    customer_province_code varchar(100),
    -- commercial only
    loan_product_type integer,
    loan_status_flag varchar(10),
    customer_region_code varchar(100),
    sector_code integer,
    internal_credit_rating integer,
    default_probability numeric(12, 8),
    risk_class integer,
    customer_segment integer,
    PRIMARY KEY (tenant_id, loan_type, loan_account_number)
) PARTITION BY LIST (tenant_id);

CREATE TABLE warehouse.payment (
    tenant_id varchar(20) NOT NULL,
    loan_type varchar(10) NOT NULL,
    loan_account_number varchar(100) NOT NULL,
    installment_number integer NOT NULL,
    actual_payment_date date,
    scheduled_payment_date date NOT NULL,
    installment_amount numeric(20, 4) NOT NULL,
    principal_component numeric(20, 4) NOT NULL,
    interest_component numeric(20, 4) NOT NULL,
    kkdf_component numeric(20, 4) NOT NULL,
    bsmv_component numeric(20, 4) NOT NULL,
    installment_status varchar(10) NOT NULL CHECK (installment_status IN ('ACTIVE', 'CLOSED', 'DEFAULTED')),
    remaining_principal numeric(20, 4) NOT NULL,
    remaining_interest numeric(20, 4) NOT NULL,
    remaining_kkdf numeric(20, 4) NOT NULL,
    remaining_bsmv numeric(20, 4) NOT NULL,
    PRIMARY KEY (tenant_id, loan_type, loan_account_number, installment_number)
) PARTITION BY LIST (tenant_id);

-- One partition per bank and loan type. A sync of one bank touches only its own partitions.
CREATE FUNCTION warehouse.add_tenant(tenant text) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    fact text;
    kind text;
    part text;
BEGIN
    IF tenant !~ '^[A-Z0-9]{1,20}$' THEN
        RAISE EXCEPTION 'invalid tenant id: %', tenant;
    END IF;
    FOREACH fact IN ARRAY ARRAY['credit', 'payment'] LOOP
        part := fact || '_' || lower(tenant);
        EXECUTE format('CREATE TABLE IF NOT EXISTS warehouse.%I PARTITION OF warehouse.%I
                        FOR VALUES IN (%L) PARTITION BY LIST (loan_type)', part, fact, tenant);
        FOREACH kind IN ARRAY ARRAY['RETAIL', 'COMMERCIAL'] LOOP
            EXECUTE format('CREATE TABLE IF NOT EXISTS warehouse.%I PARTITION OF warehouse.%I
                            FOR VALUES IN (%L)', part || '_' || lower(kind), part, kind);
        END LOOP;
    END LOOP;
END $$;
REVOKE ALL ON FUNCTION warehouse.add_tenant(text) FROM PUBLIC;

-- Row-level security: a row is visible only if it belongs to the bank of this transaction.
-- Without `app.tenant_id` the comparison is not true, so no row is visible.
DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['warehouse.credit', 'warehouse.payment', 'adapter_syncrun', 'adapter_syncissue',
                             'adapter_datasetprofile', 'adapter_categorymapping'] LOOP
        EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %s FORCE ROW LEVEL SECURITY', t);
        EXECUTE format('CREATE POLICY tenant_isolation ON %s
                        USING (tenant_id = current_setting(''app.tenant_id'', true))
                        WITH CHECK (tenant_id = current_setting(''app.tenant_id'', true))', t);
        EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %s TO teamsec_app', t);
    END LOOP;
END $$;

-- The application gets rights on the parent tables only, never on a partition.
GRANT USAGE ON SCHEMA warehouse TO teamsec_app;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO teamsec_app;
GRANT SELECT ON adapter_tenant, adapter_tenantuser, auth_user, django_migrations TO teamsec_app;
"""

DROP = "DROP SCHEMA warehouse CASCADE;"


class Migration(migrations.Migration):
    dependencies = [("adapter", "0001_initial")]
    operations = [migrations.RunSQL(CREATE, DROP)]
