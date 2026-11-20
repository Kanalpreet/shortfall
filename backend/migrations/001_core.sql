-- Core business records. Amounts are integer paise; no floating point money.
SET search_path = public, extensions;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE organizations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL CHECK (length(trim(name)) > 0),
    default_currency char(3) NOT NULL DEFAULT 'INR' CHECK (default_currency ~ '^[A-Z]{3}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, default_currency)
);

CREATE TABLE organization_members (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    role text NOT NULL CHECK (role IN ('owner', 'admin', 'analyst', 'viewer')),
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'invited', 'suspended')),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (organization_id, user_id),
    UNIQUE (id, organization_id)
);
CREATE INDEX organization_members_user_org_idx ON organization_members(user_id, organization_id) WHERE status = 'active';

CREATE TABLE customers (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name text NOT NULL CHECK (length(trim(name)) > 0),
    external_reference text,
    email text,
    tax_identifier text,
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'inactive')),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, organization_id),
    UNIQUE (organization_id, external_reference)
);
CREATE INDEX customers_org_name_idx ON customers(organization_id, name);

CREATE TABLE invoices (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    customer_id uuid NOT NULL,
    invoice_number text NOT NULL,
    issue_date date,
    due_date date,
    currency char(3) NOT NULL DEFAULT 'INR' CHECK (currency ~ '^[A-Z]{3}$'),
    total_amount_paise bigint NOT NULL CHECK (total_amount_paise >= 0),
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('draft', 'open', 'disputed', 'partially_paid', 'paid', 'void')),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, organization_id),
    UNIQUE (id, organization_id, customer_id),
    UNIQUE (organization_id, invoice_number),
    FOREIGN KEY (customer_id, organization_id) REFERENCES customers(id, organization_id) ON DELETE RESTRICT
);
CREATE INDEX invoices_org_customer_idx ON invoices(organization_id, customer_id);
CREATE INDEX invoices_org_status_due_idx ON invoices(organization_id, status, due_date);

CREATE TABLE invoice_items (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    invoice_id uuid NOT NULL,
    description text NOT NULL,
    quantity numeric(18, 4) NOT NULL CHECK (quantity >= 0),
    unit_amount_paise bigint NOT NULL CHECK (unit_amount_paise >= 0),
    line_amount_paise bigint NOT NULL CHECK (line_amount_paise >= 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (invoice_id, organization_id) REFERENCES invoices(id, organization_id) ON DELETE CASCADE,
    UNIQUE (id, organization_id)
);
CREATE INDEX invoice_items_invoice_idx ON invoice_items(organization_id, invoice_id);

CREATE TABLE bank_accounts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    display_name text NOT NULL,
    account_reference_last4 text,
    currency char(3) NOT NULL DEFAULT 'INR' CHECK (currency ~ '^[A-Z]{3}$'),
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'inactive')),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, organization_id)
);

CREATE TABLE payments (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    bank_account_id uuid NOT NULL,
    customer_id uuid,
    transaction_reference text,
    transaction_date date NOT NULL,
    currency char(3) NOT NULL DEFAULT 'INR' CHECK (currency ~ '^[A-Z]{3}$'),
    amount_paise bigint NOT NULL CHECK (amount_paise > 0),
    status text NOT NULL DEFAULT 'unallocated' CHECK (status IN ('unallocated', 'partially_allocated', 'allocated', 'reversed')),
    remittance_document_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, organization_id),
    FOREIGN KEY (bank_account_id, organization_id) REFERENCES bank_accounts(id, organization_id) ON DELETE RESTRICT,
    FOREIGN KEY (customer_id, organization_id) REFERENCES customers(id, organization_id) ON DELETE RESTRICT
);
CREATE INDEX payments_org_date_idx ON payments(organization_id, transaction_date DESC);
CREATE INDEX payments_org_customer_idx ON payments(organization_id, customer_id);
CREATE UNIQUE INDEX payments_org_transaction_ref_idx ON payments(organization_id, transaction_reference) WHERE transaction_reference IS NOT NULL;

CREATE TABLE payment_allocations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    payment_id uuid NOT NULL,
    invoice_id uuid NOT NULL,
    amount_paise bigint NOT NULL CHECK (amount_paise > 0),
    status text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed', 'confirmed', 'reversed', 'rejected')),
    allocated_at timestamptz NOT NULL DEFAULT now(),
    confirmed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (payment_id, organization_id) REFERENCES payments(id, organization_id) ON DELETE RESTRICT,
    FOREIGN KEY (invoice_id, organization_id) REFERENCES invoices(id, organization_id) ON DELETE RESTRICT,
    UNIQUE (id, organization_id),
    CHECK (status <> 'confirmed' OR confirmed_at IS NOT NULL),
    CHECK (status NOT IN ('proposed', 'rejected') OR confirmed_at IS NULL)
);
-- One active attempt per payment/invoice pair. Historical reversed/rejected attempts
-- remain immutable records and do not block a later attempt.
CREATE UNIQUE INDEX payment_allocations_one_active_pair_idx
    ON payment_allocations(organization_id, payment_id, invoice_id)
    WHERE status IN ('proposed', 'confirmed');
CREATE INDEX payment_allocations_invoice_idx ON payment_allocations(organization_id, invoice_id, status);
CREATE INDEX payment_allocations_payment_idx ON payment_allocations(organization_id, payment_id, status);

-- Proposed and confirmed allocations reserve capacity. Reversed/rejected rows do not.
-- Parent locks serialize concurrent allocations so aggregate limits cannot race.
CREATE FUNCTION public.enforce_payment_allocation_capacity() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    payment_limit bigint;
    invoice_limit bigint;
    payment_currency char(3);
    invoice_currency char(3);
    payment_status text;
    invoice_status text;
    payment_used bigint;
    invoice_used bigint;
BEGIN
    -- A reversal must serialize with a concurrent replacement attempt. Allocation
    -- identity is immutable; retrying after reversal creates a new allocation row.
    IF TG_OP = 'UPDATE' THEN
        IF NEW.id <> OLD.id
           OR NEW.organization_id <> OLD.organization_id
           OR NEW.payment_id <> OLD.payment_id
           OR NEW.invoice_id <> OLD.invoice_id
           OR NEW.allocated_at IS DISTINCT FROM OLD.allocated_at
           OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
            RAISE EXCEPTION 'allocation tenant and parent references are immutable' USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.status IN ('reversed', 'rejected') THEN
            RAISE EXCEPTION 'reversed and rejected allocation history is immutable' USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.status <> NEW.status AND NOT (
            (OLD.status = 'proposed' AND NEW.status IN ('confirmed', 'reversed', 'rejected'))
            OR (OLD.status = 'confirmed' AND NEW.status = 'reversed')
        ) THEN
            RAISE EXCEPTION 'invalid payment allocation status transition' USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.status = 'confirmed'
           AND (NEW.amount_paise <> OLD.amount_paise
                OR NEW.confirmed_at IS DISTINCT FROM OLD.confirmed_at) THEN
            RAISE EXCEPTION 'confirmed allocation details are immutable; reverse and create a new attempt' USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.status <> 'confirmed' AND NEW.confirmed_at IS DISTINCT FROM OLD.confirmed_at THEN
            RAISE EXCEPTION 'confirmation timestamp is controlled by the status transition' USING ERRCODE = 'check_violation';
        END IF;
        IF OLD.status = 'proposed' AND NEW.status = 'confirmed' THEN
            IF NEW.amount_paise <> OLD.amount_paise THEN
                RAISE EXCEPTION 'confirm the proposed amount as recorded' USING ERRCODE = 'check_violation';
            END IF;
            NEW.confirmed_at := now();
        END IF;
        IF OLD.status = 'proposed' AND NEW.status <> 'proposed'
           AND NEW.amount_paise <> OLD.amount_paise THEN
            RAISE EXCEPTION 'close the proposed allocation at its recorded amount' USING ERRCODE = 'check_violation';
        END IF;
    END IF;

    -- Always take locks, including when reversing, so a replacement attempt cannot
    -- observe stale active capacity while the reversal is still committing.
    PERFORM 1 FROM public.payments WHERE id = NEW.payment_id AND organization_id = NEW.organization_id FOR UPDATE;
    PERFORM 1 FROM public.invoices WHERE id = NEW.invoice_id AND organization_id = NEW.organization_id FOR UPDATE;
    IF TG_OP = 'INSERT' AND NEW.status = 'confirmed' THEN
        NEW.confirmed_at := now();
    ELSIF NEW.status = 'confirmed' AND NEW.confirmed_at IS NULL THEN
        NEW.confirmed_at := now();
    END IF;

    IF NEW.status IN ('proposed', 'confirmed') THEN
        SELECT amount_paise, currency, status INTO payment_limit, payment_currency, payment_status FROM public.payments WHERE id = NEW.payment_id AND organization_id = NEW.organization_id;
        SELECT total_amount_paise, currency, status INTO invoice_limit, invoice_currency, invoice_status FROM public.invoices WHERE id = NEW.invoice_id AND organization_id = NEW.organization_id;
        IF payment_status = 'reversed' THEN
            RAISE EXCEPTION 'cannot allocate a reversed payment' USING ERRCODE = 'check_violation';
        END IF;
        IF invoice_status = 'void' THEN
            RAISE EXCEPTION 'cannot allocate a payment to a void invoice' USING ERRCODE = 'check_violation';
        END IF;
        IF payment_currency <> invoice_currency THEN
            RAISE EXCEPTION 'payment and invoice currencies must match' USING ERRCODE = 'check_violation';
        END IF;
        SELECT COALESCE(sum(amount_paise), 0) INTO payment_used FROM public.payment_allocations
          WHERE organization_id = NEW.organization_id AND payment_id = NEW.payment_id
            AND status IN ('proposed', 'confirmed') AND id <> NEW.id;
        SELECT COALESCE(sum(amount_paise), 0) INTO invoice_used FROM public.payment_allocations
          WHERE organization_id = NEW.organization_id AND invoice_id = NEW.invoice_id
            AND status IN ('proposed', 'confirmed') AND id <> NEW.id;
        IF payment_used + NEW.amount_paise > payment_limit THEN
            RAISE EXCEPTION 'active allocations exceed payment amount' USING ERRCODE = 'check_violation';
        END IF;
        IF invoice_used + NEW.amount_paise > invoice_limit THEN
            RAISE EXCEPTION 'active allocations exceed invoice amount' USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER payment_allocation_capacity
BEFORE INSERT OR UPDATE
ON payment_allocations FOR EACH ROW EXECUTE FUNCTION public.enforce_payment_allocation_capacity();

CREATE FUNCTION public.enforce_parent_allocation_capacity() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    allocated bigint;
BEGIN
    IF TG_TABLE_NAME = 'payments' THEN
        SELECT COALESCE(sum(amount_paise), 0) INTO allocated FROM public.payment_allocations
          WHERE organization_id = NEW.organization_id AND payment_id = NEW.id
            AND status IN ('proposed', 'confirmed');
        IF allocated > NEW.amount_paise THEN
            RAISE EXCEPTION 'payment amount cannot be less than its active allocations' USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.status = 'reversed' AND EXISTS (
            SELECT 1 FROM public.payment_allocations
            WHERE organization_id = NEW.organization_id AND payment_id = NEW.id
              AND status IN ('proposed', 'confirmed')
        ) THEN
            RAISE EXCEPTION 'reverse active allocations before reversing the payment' USING ERRCODE = 'check_violation';
        END IF;
        IF EXISTS (SELECT 1 FROM public.payment_allocations a JOIN public.invoices i
                   ON i.id = a.invoice_id AND i.organization_id = a.organization_id
                   WHERE a.organization_id = NEW.organization_id AND a.payment_id = NEW.id
                     AND a.status IN ('proposed', 'confirmed') AND i.currency <> NEW.currency) THEN
            RAISE EXCEPTION 'payment currency cannot differ from an allocated invoice currency' USING ERRCODE = 'check_violation';
        END IF;
    ELSE
        SELECT COALESCE(sum(amount_paise), 0) INTO allocated FROM public.payment_allocations
          WHERE organization_id = NEW.organization_id AND invoice_id = NEW.id
            AND status IN ('proposed', 'confirmed');
        IF allocated > NEW.total_amount_paise THEN
            RAISE EXCEPTION 'invoice amount cannot be less than its active allocations' USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.status = 'void' AND EXISTS (
            SELECT 1 FROM public.payment_allocations
            WHERE organization_id = NEW.organization_id AND invoice_id = NEW.id
              AND status IN ('proposed', 'confirmed')
        ) THEN
            RAISE EXCEPTION 'reverse active allocations before voiding the invoice' USING ERRCODE = 'check_violation';
        END IF;
        IF EXISTS (SELECT 1 FROM public.payment_allocations a JOIN public.payments p
                   ON p.id = a.payment_id AND p.organization_id = a.organization_id
                   WHERE a.organization_id = NEW.organization_id AND a.invoice_id = NEW.id
                     AND a.status IN ('proposed', 'confirmed') AND p.currency <> NEW.currency) THEN
            RAISE EXCEPTION 'invoice currency cannot differ from an allocated payment currency' USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER payment_amount_allocation_guard
BEFORE UPDATE OF amount_paise, currency, status ON payments
FOR EACH ROW EXECUTE FUNCTION public.enforce_parent_allocation_capacity();
CREATE TRIGGER invoice_amount_allocation_guard
BEFORE UPDATE OF total_amount_paise, currency, status ON invoices
FOR EACH ROW EXECUTE FUNCTION public.enforce_parent_allocation_capacity();

RESET search_path;
