SET search_path = public, extensions;

-- Membership lookup is SECURITY DEFINER to avoid RLS recursion through
-- organization_members. It accepts only the caller's own auth.uid().
CREATE FUNCTION public.is_organization_member(target_organization_id uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.organization_members member
        WHERE member.organization_id = target_organization_id
          AND member.user_id = (SELECT auth.uid())
          AND member.status = 'active'
    );
$$;
ALTER FUNCTION public.is_organization_member(uuid) OWNER TO postgres;
REVOKE ALL ON FUNCTION public.is_organization_member(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.is_organization_member(uuid) TO authenticated;

CREATE FUNCTION public.set_updated_at() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$;

DO $$
DECLARE
    table_name text;
BEGIN
    FOREACH table_name IN ARRAY ARRAY[
        'organizations', 'organization_members', 'customers', 'invoices', 'invoice_items',
        'bank_accounts', 'payments', 'payment_allocations', 'documents', 'cases',
        'customer_claims', 'hypotheses', 'evidence', 'extracted_fields', 'messages',
        'approvals', 'customer_patterns', 'ledger_entries', 'jobs'
    ] LOOP
        EXECUTE format(
            'CREATE TRIGGER set_updated_at BEFORE UPDATE ON public.%I FOR EACH ROW EXECUTE FUNCTION public.set_updated_at()',
            table_name
        );
    END LOOP;
END;
$$;

ALTER TABLE organizations ENABLE ROW LEVEL SECURITY;
ALTER TABLE organization_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE customers ENABLE ROW LEVEL SECURITY;
ALTER TABLE invoices ENABLE ROW LEVEL SECURITY;
ALTER TABLE invoice_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE bank_accounts ENABLE ROW LEVEL SECURITY;
ALTER TABLE payments ENABLE ROW LEVEL SECURITY;
ALTER TABLE payment_allocations ENABLE ROW LEVEL SECURITY;
ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE cases ENABLE ROW LEVEL SECURITY;
ALTER TABLE customer_claims ENABLE ROW LEVEL SECURITY;
ALTER TABLE hypotheses ENABLE ROW LEVEL SECURITY;
ALTER TABLE evidence ENABLE ROW LEVEL SECURITY;
ALTER TABLE extracted_fields ENABLE ROW LEVEL SECURITY;
ALTER TABLE messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE approvals ENABLE ROW LEVEL SECURITY;
ALTER TABLE customer_patterns ENABLE ROW LEVEL SECURITY;
ALTER TABLE customer_pattern_cases ENABLE ROW LEVEL SECURITY;
ALTER TABLE ledger_entries ENABLE ROW LEVEL SECURITY;
ALTER TABLE jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_logs ENABLE ROW LEVEL SECURITY;

-- Organization bootstrap and membership administration are backend-only.
CREATE POLICY organizations_member_read ON organizations
    FOR SELECT TO authenticated USING (public.is_organization_member(id));
CREATE POLICY organization_members_read ON organization_members
    FOR SELECT TO authenticated
    USING (user_id = (SELECT auth.uid()));

-- Authenticated clients receive tenant-scoped reads only. All writes go through
-- trusted backend execution using the service role, where API policy can be applied.
CREATE POLICY customers_member_read ON customers FOR SELECT TO authenticated
    USING (public.is_organization_member(organization_id));
CREATE POLICY invoices_member_read ON invoices FOR SELECT TO authenticated
    USING (public.is_organization_member(organization_id));
CREATE POLICY invoice_items_member_read ON invoice_items FOR SELECT TO authenticated
    USING (public.is_organization_member(organization_id));
CREATE POLICY bank_accounts_member_read ON bank_accounts FOR SELECT TO authenticated
    USING (public.is_organization_member(organization_id));
CREATE POLICY payments_member_read ON payments FOR SELECT TO authenticated
    USING (public.is_organization_member(organization_id));
CREATE POLICY payment_allocations_member_read ON payment_allocations FOR SELECT TO authenticated
    USING (public.is_organization_member(organization_id));
CREATE POLICY documents_member_read ON documents FOR SELECT TO authenticated
    USING (public.is_organization_member(organization_id));
CREATE POLICY cases_member_read ON cases FOR SELECT TO authenticated
    USING (public.is_organization_member(organization_id));
CREATE POLICY customer_claims_member_read ON customer_claims FOR SELECT TO authenticated
    USING (public.is_organization_member(organization_id));
CREATE POLICY hypotheses_member_read ON hypotheses FOR SELECT TO authenticated
    USING (public.is_organization_member(organization_id));
CREATE POLICY evidence_member_read ON evidence FOR SELECT TO authenticated
    USING (public.is_organization_member(organization_id));
CREATE POLICY extracted_fields_member_read ON extracted_fields FOR SELECT TO authenticated
    USING (public.is_organization_member(organization_id));
CREATE POLICY messages_member_read ON messages FOR SELECT TO authenticated
    USING (public.is_organization_member(organization_id));
CREATE POLICY approvals_member_read ON approvals FOR SELECT TO authenticated
    USING (public.is_organization_member(organization_id));
CREATE POLICY customer_patterns_member_read ON customer_patterns FOR SELECT TO authenticated
    USING (public.is_organization_member(organization_id));
CREATE POLICY customer_pattern_cases_member_read ON customer_pattern_cases FOR SELECT TO authenticated
    USING (public.is_organization_member(organization_id));
CREATE POLICY ledger_entries_member_read ON ledger_entries FOR SELECT TO authenticated
    USING (public.is_organization_member(organization_id));
CREATE POLICY jobs_member_read ON jobs FOR SELECT TO authenticated
    USING (public.is_organization_member(organization_id));

-- Audit history is member-readable and written only by trusted backend execution.
CREATE POLICY audit_logs_member_read ON audit_logs FOR SELECT TO authenticated
    USING (public.is_organization_member(organization_id));
-- Remove default table grants, then grant clients read-only access. RLS policies
-- above scope those reads to the caller's active organization memberships.
REVOKE ALL PRIVILEGES ON TABLE
    organizations, organization_members, customers, invoices, invoice_items,
    bank_accounts, payments, payment_allocations, documents, cases, customer_claims,
    hypotheses, evidence, extracted_fields, messages, approvals, customer_patterns,
    customer_pattern_cases, ledger_entries, jobs, audit_logs
    FROM anon, authenticated;
GRANT SELECT ON TABLE
    organizations, organization_members, customers, invoices, invoice_items,
    bank_accounts, payments, payment_allocations, documents, cases, customer_claims,
    hypotheses, evidence, extracted_fields, messages, approvals, customer_patterns,
    customer_pattern_cases, ledger_entries, jobs, audit_logs
    TO authenticated;
GRANT SELECT ON public.invoice_payment_position TO authenticated;

-- Only the trusted server role writes business data. It must not be exposed to
-- the browser. Messages can be marked sent only by this controlled backend path.
REVOKE ALL PRIVILEGES ON TABLE
    organizations, organization_members, customers, invoices, invoice_items,
    bank_accounts, payments, payment_allocations, documents, cases, customer_claims,
    hypotheses, evidence, extracted_fields, messages, approvals, customer_patterns,
    customer_pattern_cases, ledger_entries, jobs
    FROM service_role;
GRANT SELECT, INSERT, UPDATE ON TABLE
    organizations, organization_members, customers, invoices, invoice_items,
    bank_accounts, payments, payment_allocations, documents, cases, customer_claims,
    hypotheses, evidence, extracted_fields, messages, approvals, customer_patterns,
    customer_pattern_cases, ledger_entries, jobs
    TO service_role;
REVOKE ALL PRIVILEGES ON TABLE audit_logs FROM service_role;
GRANT SELECT, INSERT ON audit_logs TO service_role;
REVOKE UPDATE, DELETE, TRUNCATE ON audit_logs FROM anon, authenticated, service_role;
GRANT USAGE ON SEQUENCE audit_logs_id_seq TO service_role;
GRANT SELECT ON public.invoice_payment_position TO service_role;

RESET search_path;
