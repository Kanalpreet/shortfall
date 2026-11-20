SET search_path = public, extensions;

CREATE TABLE documents (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    customer_id uuid,
    invoice_id uuid,
    case_id uuid,
    document_type text NOT NULL CHECK (document_type IN ('invoice', 'remittance_advice', 'bank_statement', 'contract', 'email', 'other')),
    original_filename text NOT NULL,
    media_type text,
    storage_bucket text NOT NULL DEFAULT 'private-documents',
    storage_key text NOT NULL,
    source_reference text,
    content_sha256 char(64),
    uploaded_by uuid REFERENCES auth.users(id) ON DELETE SET NULL,
    uploaded_at timestamptz NOT NULL DEFAULT now(),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (customer_id, organization_id) REFERENCES customers(id, organization_id) ON DELETE RESTRICT,
    FOREIGN KEY (invoice_id, organization_id) REFERENCES invoices(id, organization_id) ON DELETE RESTRICT,
    UNIQUE (id, organization_id),
    UNIQUE (organization_id, storage_bucket, storage_key)
);
CREATE INDEX documents_org_customer_idx ON documents(organization_id, customer_id);
CREATE INDEX documents_org_invoice_idx ON documents(organization_id, invoice_id);
CREATE INDEX documents_org_hash_idx ON documents(organization_id, content_sha256);

CREATE TABLE cases (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    customer_id uuid NOT NULL,
    invoice_id uuid NOT NULL,
    case_number text NOT NULL,
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'investigating', 'awaiting_review', 'resolved', 'closed')),
    claimed_amount_paise bigint CHECK (claimed_amount_paise >= 0),
    explained_amount_paise bigint CHECK (explained_amount_paise >= 0),
    disputed_amount_paise bigint CHECK (disputed_amount_paise >= 0),
    currency char(3) NOT NULL DEFAULT 'INR' CHECK (currency ~ '^[A-Z]{3}$'),
    opened_at timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (customer_id, organization_id) REFERENCES customers(id, organization_id) ON DELETE RESTRICT,
    FOREIGN KEY (invoice_id, organization_id, customer_id) REFERENCES invoices(id, organization_id, customer_id) ON DELETE RESTRICT,
    UNIQUE (id, organization_id),
    UNIQUE (id, organization_id, customer_id),
    UNIQUE (organization_id, case_number)
);
CREATE INDEX cases_org_status_idx ON cases(organization_id, status, opened_at DESC);
CREATE INDEX cases_org_invoice_idx ON cases(organization_id, invoice_id);

ALTER TABLE documents ADD CONSTRAINT documents_case_org_fk
    FOREIGN KEY (case_id, organization_id) REFERENCES cases(id, organization_id) ON DELETE RESTRICT;
CREATE INDEX documents_org_case_idx ON documents(organization_id, case_id);
ALTER TABLE payments ADD CONSTRAINT payments_remittance_document_org_fk
    FOREIGN KEY (remittance_document_id, organization_id) REFERENCES documents(id, organization_id) ON DELETE RESTRICT;

-- Customer assertions are recorded separately from evidence verified by the business.
CREATE TABLE customer_claims (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    case_id uuid NOT NULL,
    document_id uuid,
    claim_text text NOT NULL,
    claimed_amount_paise bigint CHECK (claimed_amount_paise >= 0),
    currency char(3) NOT NULL DEFAULT 'INR' CHECK (currency ~ '^[A-Z]{3}$'),
    source_reference text,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    recorded_by uuid REFERENCES auth.users(id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (case_id, organization_id) REFERENCES cases(id, organization_id) ON DELETE CASCADE,
    FOREIGN KEY (document_id, organization_id) REFERENCES documents(id, organization_id) ON DELETE RESTRICT,
    UNIQUE (id, organization_id),
    UNIQUE (id, organization_id, case_id)
);
CREATE INDEX customer_claims_case_idx ON customer_claims(organization_id, case_id, recorded_at);

CREATE TABLE hypotheses (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    case_id uuid NOT NULL,
    title text NOT NULL,
    rationale text,
    status text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'under_review', 'supported', 'rejected', 'inconclusive')),
    confidence numeric(5, 4) CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 1),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (case_id, organization_id) REFERENCES cases(id, organization_id) ON DELETE CASCADE,
    UNIQUE (id, organization_id),
    UNIQUE (id, organization_id, case_id)
);
CREATE INDEX hypotheses_case_status_idx ON hypotheses(organization_id, case_id, status);

CREATE TABLE evidence (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    case_id uuid NOT NULL,
    hypothesis_id uuid,
    document_id uuid,
    customer_claim_id uuid,
    evidence_type text NOT NULL CHECK (evidence_type IN ('document_fact', 'system_record', 'external_reference', 'customer_assertion', 'analyst_note')),
    verification_status text NOT NULL DEFAULT 'unverified' CHECK (verification_status IN ('unverified', 'verified', 'contradicted', 'not_applicable')),
    supports_deduction_validity boolean NOT NULL DEFAULT false,
    statement text NOT NULL,
    source_reference text NOT NULL,
    source_locator text,
    observed_at timestamptz,
    verified_at timestamptz,
    verified_by uuid REFERENCES auth.users(id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (case_id, organization_id) REFERENCES cases(id, organization_id) ON DELETE CASCADE,
    FOREIGN KEY (hypothesis_id, organization_id, case_id) REFERENCES hypotheses(id, organization_id, case_id) ON DELETE RESTRICT,
    FOREIGN KEY (document_id, organization_id) REFERENCES documents(id, organization_id) ON DELETE RESTRICT,
    FOREIGN KEY (customer_claim_id, organization_id, case_id) REFERENCES customer_claims(id, organization_id, case_id) ON DELETE RESTRICT,
    UNIQUE (id, organization_id),
    CHECK (customer_claim_id IS NULL OR evidence_type = 'customer_assertion'),
    CHECK (verification_status <> 'verified' OR (verified_at IS NOT NULL AND verified_by IS NOT NULL)),
    CHECK (NOT supports_deduction_validity OR verification_status = 'verified'),
    CHECK (evidence_type <> 'customer_assertion' OR verification_status <> 'verified')
);
CREATE INDEX evidence_case_status_idx ON evidence(organization_id, case_id, verification_status);
CREATE INDEX evidence_hypothesis_idx ON evidence(organization_id, hypothesis_id);

-- A remittance advice records a customer's assertion; it cannot alone verify that
-- a deduction is contractually or factually valid.
CREATE FUNCTION public.prevent_remittance_as_validity_proof() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF NEW.supports_deduction_validity AND NEW.document_id IS NOT NULL
       AND EXISTS (
           SELECT 1 FROM public.documents d
           WHERE d.id = NEW.document_id AND d.organization_id = NEW.organization_id
             AND d.document_type = 'remittance_advice'
       ) THEN
        RAISE EXCEPTION 'remittance advice alone cannot establish deduction validity'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER evidence_remittance_validity_guard
BEFORE INSERT OR UPDATE OF document_id, organization_id, supports_deduction_validity
ON evidence FOR EACH ROW EXECUTE FUNCTION public.prevent_remittance_as_validity_proof();

CREATE FUNCTION public.prevent_remittance_reclassification_as_proof() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF NEW.document_type = 'remittance_advice' AND EXISTS (
        SELECT 1 FROM public.evidence e
        WHERE e.document_id = NEW.id AND e.organization_id = NEW.organization_id
          AND e.supports_deduction_validity
    ) THEN
        RAISE EXCEPTION 'document cannot be reclassified as remittance while used to support deduction validity'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER document_remittance_reclassification_guard
BEFORE UPDATE OF document_type ON documents
FOR EACH ROW EXECUTE FUNCTION public.prevent_remittance_reclassification_as_proof();

CREATE TABLE extracted_fields (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    document_id uuid NOT NULL,
    field_name text NOT NULL,
    field_value jsonb NOT NULL,
    source_locator text,
    confidence numeric(5, 4) CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 1),
    review_status text NOT NULL DEFAULT 'unreviewed' CHECK (review_status IN ('unreviewed', 'accepted', 'rejected')),
    reviewed_by uuid REFERENCES auth.users(id) ON DELETE SET NULL,
    reviewed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (document_id, organization_id) REFERENCES documents(id, organization_id) ON DELETE CASCADE,
    UNIQUE (id, organization_id)
);
CREATE INDEX extracted_fields_document_idx ON extracted_fields(organization_id, document_id, field_name);

CREATE TABLE messages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    case_id uuid NOT NULL,
    direction text NOT NULL CHECK (direction IN ('inbound', 'outbound')),
    channel text NOT NULL CHECK (channel IN ('email', 'portal', 'note', 'other')),
    status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'pending_approval', 'approved', 'sent', 'received', 'cancelled')),
    subject text,
    body text NOT NULL,
    external_reference text,
    source_document_id uuid,
    created_by uuid REFERENCES auth.users(id) ON DELETE SET NULL,
    sent_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (case_id, organization_id) REFERENCES cases(id, organization_id) ON DELETE CASCADE,
    FOREIGN KEY (source_document_id, organization_id) REFERENCES documents(id, organization_id) ON DELETE RESTRICT,
    UNIQUE (id, organization_id)
);
CREATE INDEX messages_case_created_idx ON messages(organization_id, case_id, created_at DESC);

CREATE TABLE approvals (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    message_id uuid NOT NULL,
    requested_by uuid REFERENCES auth.users(id) ON DELETE SET NULL,
    decided_by uuid REFERENCES auth.users(id) ON DELETE SET NULL,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected', 'withdrawn')),
    decision_note text,
    requested_at timestamptz NOT NULL DEFAULT now(),
    decided_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (message_id, organization_id) REFERENCES messages(id, organization_id) ON DELETE CASCADE,
    UNIQUE (id, organization_id),
    CHECK ((status IN ('approved', 'rejected') AND decided_at IS NOT NULL AND decided_by IS NOT NULL)
        OR status NOT IN ('approved', 'rejected'))
);
CREATE INDEX approvals_org_status_idx ON approvals(organization_id, status, requested_at);

CREATE TABLE customer_patterns (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    customer_id uuid NOT NULL,
    pattern_key text NOT NULL,
    description text NOT NULL,
    occurrence_count integer NOT NULL DEFAULT 1 CHECK (occurrence_count > 0),
    confidence numeric(5, 4) CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 1),
    last_observed_at timestamptz NOT NULL DEFAULT now(),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (customer_id, organization_id) REFERENCES customers(id, organization_id) ON DELETE CASCADE,
    UNIQUE (organization_id, customer_id, pattern_key),
    UNIQUE (id, organization_id),
    UNIQUE (id, organization_id, customer_id)
);
CREATE INDEX customer_patterns_customer_idx ON customer_patterns(organization_id, customer_id);

CREATE TABLE customer_pattern_cases (
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    customer_id uuid NOT NULL,
    customer_pattern_id uuid NOT NULL,
    case_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (organization_id, customer_pattern_id, case_id),
    FOREIGN KEY (customer_pattern_id, organization_id, customer_id) REFERENCES customer_patterns(id, organization_id, customer_id) ON DELETE CASCADE,
    FOREIGN KEY (case_id, organization_id, customer_id) REFERENCES cases(id, organization_id, customer_id) ON DELETE CASCADE
);
CREATE INDEX customer_pattern_cases_case_idx ON customer_pattern_cases(organization_id, case_id);

CREATE TABLE ledger_entries (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    invoice_id uuid,
    payment_id uuid,
    payment_allocation_id uuid,
    case_id uuid,
    entry_type text NOT NULL CHECK (entry_type IN ('invoice', 'payment', 'credit_note', 'write_off', 'adjustment', 'reversal')),
    debit_paise bigint NOT NULL DEFAULT 0 CHECK (debit_paise >= 0),
    credit_paise bigint NOT NULL DEFAULT 0 CHECK (credit_paise >= 0),
    currency char(3) NOT NULL DEFAULT 'INR' CHECK (currency ~ '^[A-Z]{3}$'),
    effective_at timestamptz NOT NULL,
    reference text,
    created_by uuid REFERENCES auth.users(id) ON DELETE SET NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (invoice_id, organization_id) REFERENCES invoices(id, organization_id) ON DELETE RESTRICT,
    FOREIGN KEY (payment_id, organization_id) REFERENCES payments(id, organization_id) ON DELETE RESTRICT,
    FOREIGN KEY (payment_allocation_id, organization_id) REFERENCES payment_allocations(id, organization_id) ON DELETE RESTRICT,
    FOREIGN KEY (case_id, organization_id) REFERENCES cases(id, organization_id) ON DELETE RESTRICT,
    UNIQUE (id, organization_id),
    CHECK ((debit_paise > 0 AND credit_paise = 0) OR (credit_paise > 0 AND debit_paise = 0)),
    CHECK (num_nonnulls(invoice_id, payment_id, payment_allocation_id, case_id) >= 1)
);
CREATE INDEX ledger_entries_invoice_date_idx ON ledger_entries(organization_id, invoice_id, effective_at);
CREATE INDEX ledger_entries_payment_date_idx ON ledger_entries(organization_id, payment_id, effective_at);

CREATE TABLE jobs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    case_id uuid,
    job_type text NOT NULL,
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    idempotency_key text,
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    scheduled_at timestamptz NOT NULL DEFAULT now(),
    started_at timestamptz,
    finished_at timestamptz,
    error_summary text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (case_id, organization_id) REFERENCES cases(id, organization_id) ON DELETE RESTRICT,
    UNIQUE (id, organization_id),
    UNIQUE (organization_id, idempotency_key)
);
CREATE INDEX jobs_org_status_schedule_idx ON jobs(organization_id, status, scheduled_at);

CREATE TABLE audit_logs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    actor_user_id uuid REFERENCES auth.users(id) ON DELETE SET NULL,
    action text NOT NULL,
    entity_type text NOT NULL,
    entity_id uuid,
    occurred_at timestamptz NOT NULL DEFAULT now(),
    request_id text,
    details jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_logs_org_time_idx ON audit_logs(organization_id, occurred_at DESC);
CREATE INDEX audit_logs_entity_idx ON audit_logs(organization_id, entity_type, entity_id);

CREATE FUNCTION public.reject_audit_log_mutation() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    RAISE EXCEPTION 'audit log records are immutable';
END;
$$;
CREATE TRIGGER audit_logs_immutable
BEFORE UPDATE OR DELETE ON audit_logs FOR EACH ROW EXECUTE FUNCTION public.reject_audit_log_mutation();

-- One source of truth for payment realization: confirmed allocations. Case amounts
-- are investigation snapshots/claims and are not added to invoice balances.
CREATE VIEW invoice_payment_position WITH (security_invoker = true) AS
SELECT i.organization_id, i.id AS invoice_id, i.total_amount_paise,
       COALESCE(sum(pa.amount_paise) FILTER (WHERE pa.status = 'confirmed'), 0)::bigint AS recovered_amount_paise,
       GREATEST(i.total_amount_paise - COALESCE(sum(pa.amount_paise) FILTER (WHERE pa.status = 'confirmed'), 0), 0)::bigint AS outstanding_amount_paise
FROM invoices i
LEFT JOIN payment_allocations pa ON pa.invoice_id = i.id AND pa.organization_id = i.organization_id
GROUP BY i.organization_id, i.id, i.total_amount_paise;

RESET search_path;
