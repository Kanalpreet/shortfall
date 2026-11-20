-- MANUAL RECOVERY ONLY. This is not a numbered migration and must not be run
-- automatically alongside 003_row_level_security.sql. Use it after 001_core.sql
-- and 002_investigation_and_operations.sql when 003 failed partway through.
--
-- The transaction preflights prerequisites, replaces only migration-owned helper
-- functions after checking their signatures, repairs only known trigger/policy
-- names, and reapplies grants. It does not delete or alter business rows.

BEGIN;
SET LOCAL search_path = public, extensions;

DO $$
DECLARE
    v_table_name text;
    missing_tables text[] := ARRAY[]::text[];
    existing_return_type oid;
    existing_language text;
    existing_arg_names text[];
    function_record record;
    secure_view boolean;
    unexpected_policies text;
    requirement record;
    expected_rls_tables text[] := ARRAY[
        'organizations', 'organization_members', 'customers', 'invoices', 'invoice_items',
        'bank_accounts', 'payments', 'payment_allocations', 'documents', 'cases',
        'customer_claims', 'hypotheses', 'evidence', 'extracted_fields', 'messages',
        'approvals', 'customer_patterns', 'customer_pattern_cases', 'ledger_entries',
        'jobs', 'audit_logs'
    ];
BEGIN
    -- Supabase-managed roles and auth objects are required by the original schema.
    IF to_regrole('anon') IS NULL OR to_regrole('authenticated') IS NULL
       OR to_regrole('service_role') IS NULL OR to_regrole('postgres') IS NULL THEN
        RAISE EXCEPTION 'Supabase roles anon/authenticated/service_role/postgres are required';
    END IF;
    IF to_regprocedure('auth.uid()') IS NULL THEN
        RAISE EXCEPTION 'Supabase auth.uid() is missing; apply this recovery only in Supabase';
    END IF;

    FOREACH v_table_name IN ARRAY expected_rls_tables LOOP
        IF to_regclass(format('public.%I', v_table_name)) IS NULL THEN
            missing_tables := array_append(missing_tables, v_table_name);
        END IF;
    END LOOP;
    IF cardinality(missing_tables) > 0 THEN
        RAISE EXCEPTION 'Required Go 2 tables are missing; do not rerun 001/002 blindly: %', missing_tables;
    END IF;
    IF to_regclass('public.invoice_payment_position') IS NULL THEN
        RAISE EXCEPTION 'Required view public.invoice_payment_position is missing; verify migration 002 first';
    END IF;
    IF to_regclass('public.audit_logs_id_seq') IS NULL THEN
        RAISE EXCEPTION 'Identity sequence public.audit_logs_id_seq is missing; verify migration 002 first';
    END IF;
    IF to_regprocedure('public.enforce_payment_allocation_capacity()') IS NULL
       OR to_regprocedure('public.enforce_parent_allocation_capacity()') IS NULL
       OR to_regprocedure('public.prevent_remittance_as_validity_proof()') IS NULL
       OR to_regprocedure('public.prevent_remittance_reclassification_as_proof()') IS NULL THEN
        RAISE EXCEPTION 'A Go 2 financial/evidence trigger function is missing; repair 001/002 before RLS recovery';
    END IF;

    SELECT COALESCE(c.reloptions @> ARRAY['security_invoker=true']::text[], false)
      INTO secure_view
      FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = 'public' AND c.relname = 'invoice_payment_position' AND c.relkind = 'v';
    IF secure_view IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'invoice_payment_position must be a security_invoker view; inspect migration 002 before recovery';
    END IF;

    -- Ensure the existing helper can be safely CREATE OR REPLACEd. In particular,
    -- PostgreSQL does not allow CREATE OR REPLACE to change its argument name/type
    -- or return type, and a same-name overload must not be silently repurposed.
    SELECT p.prorettype, l.lanname, p.proargnames
      INTO existing_return_type, existing_language, existing_arg_names
      FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
      JOIN pg_language l ON l.oid = p.prolang
     WHERE p.oid = to_regprocedure('public.is_organization_member(uuid)');
    IF FOUND AND (existing_return_type <> 'boolean'::regtype
                  OR existing_language <> 'sql'
                  OR existing_arg_names IS NULL
                  OR existing_arg_names[1] <> 'target_organization_id') THEN
        RAISE EXCEPTION 'Existing public.is_organization_member(uuid) has an incompatible signature; inspect it before recovery';
    END IF;

    -- Existing trigger helpers may be replaced only when their callable signatures
    -- match the Go 2 definitions. Their security mode/path is reset below.
    FOR function_record IN
        SELECT * FROM (VALUES
            ('public.set_updated_at()', 'trigger'::regtype, 'plpgsql'::text),
            ('public.reject_audit_log_mutation()', 'trigger'::regtype, 'plpgsql'::text)
        ) AS expected(signature, return_type, language_name)
    LOOP
        SELECT p.prorettype, l.lanname, p.proargnames
          INTO existing_return_type, existing_language, existing_arg_names
          FROM pg_proc p JOIN pg_language l ON l.oid = p.prolang
         WHERE p.oid = to_regprocedure(function_record.signature);
        IF FOUND AND (existing_return_type <> function_record.return_type
                      OR existing_language <> function_record.language_name
                      OR (existing_arg_names IS NOT NULL AND cardinality(existing_arg_names) <> 0)) THEN
            RAISE EXCEPTION 'Existing % has an incompatible signature; inspect it before recovery', function_record.signature;
        END IF;
    END LOOP;

    -- Do not silently preserve unknown policies that could broaden access. The
    -- script replaces only the named Shortfall policies below.
    WITH expected_policies(table_name, policy_name) AS (
        VALUES
            ('organizations', 'organizations_member_read'),
            ('organization_members', 'organization_members_read'),
            ('customers', 'customers_member_read'), ('invoices', 'invoices_member_read'),
            ('invoice_items', 'invoice_items_member_read'), ('bank_accounts', 'bank_accounts_member_read'),
            ('payments', 'payments_member_read'), ('payment_allocations', 'payment_allocations_member_read'),
            ('documents', 'documents_member_read'), ('cases', 'cases_member_read'),
            ('customer_claims', 'customer_claims_member_read'), ('hypotheses', 'hypotheses_member_read'),
            ('evidence', 'evidence_member_read'), ('extracted_fields', 'extracted_fields_member_read'),
            ('messages', 'messages_member_read'), ('approvals', 'approvals_member_read'),
            ('customer_patterns', 'customer_patterns_member_read'),
            ('customer_pattern_cases', 'customer_pattern_cases_member_read'),
            ('ledger_entries', 'ledger_entries_member_read'), ('jobs', 'jobs_member_read'),
            ('audit_logs', 'audit_logs_member_read')
    )
    SELECT string_agg(format('%I.%I', c.relname, p.polname), ', ' ORDER BY c.relname, p.polname)
      INTO unexpected_policies
      FROM pg_policy p JOIN pg_class c ON c.oid = p.polrelid
      JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = 'public'
       AND c.relname = ANY(expected_rls_tables)
       AND NOT EXISTS (
           SELECT 1 FROM expected_policies expected
           WHERE expected.table_name = c.relname AND expected.policy_name = p.polname
       );
    IF unexpected_policies IS NOT NULL THEN
        RAISE EXCEPTION 'Unexpected policies exist on Go 2 tables (%); review/remove intentionally before recovery', unexpected_policies;
    END IF;

    -- These 001/002 triggers are prerequisites rather than recreated by this
    -- migration-003 recovery. Stop if name, function, timing, events, row-level
    -- setting, or enabled state differs from the 001/002 definition.
    FOR requirement IN
        SELECT * FROM (VALUES
            ('payment_allocations', 'payment_allocation_capacity', 'public.enforce_payment_allocation_capacity()', 23),
            ('payments', 'payment_amount_allocation_guard', 'public.enforce_parent_allocation_capacity()', 19),
            ('invoices', 'invoice_amount_allocation_guard', 'public.enforce_parent_allocation_capacity()', 19),
            ('evidence', 'evidence_remittance_validity_guard', 'public.prevent_remittance_as_validity_proof()', 23),
            ('documents', 'document_remittance_reclassification_guard', 'public.prevent_remittance_reclassification_as_proof()', 19)
        ) AS required(table_name, trigger_name, function_signature, expected_tgtype)
    LOOP
        IF NOT EXISTS (
            SELECT 1 FROM pg_trigger t
            WHERE t.tgrelid = to_regclass(format('public.%I', requirement.table_name))
              AND t.tgname = requirement.trigger_name
              AND t.tgfoid = to_regprocedure(requirement.function_signature)
              AND t.tgtype = requirement.expected_tgtype
              AND (t.tgtype & 2) = 2 -- BEFORE timing
              AND (t.tgtype & 1) = 1 -- FOR EACH ROW
              AND NOT t.tgisinternal AND t.tgenabled = 'O'
        ) THEN
            RAISE EXCEPTION 'Required 001/002 trigger %.% is missing, disabled or inconsistent',
                requirement.table_name, requirement.trigger_name;
        END IF;
    END LOOP;

    -- Every mutable table in the 003 updated_at loop must have the column.
    FOREACH v_table_name IN ARRAY ARRAY[
        'organizations', 'organization_members', 'customers', 'invoices', 'invoice_items',
        'bank_accounts', 'payments', 'payment_allocations', 'documents', 'cases',
        'customer_claims', 'hypotheses', 'evidence', 'extracted_fields', 'messages',
        'approvals', 'customer_patterns', 'ledger_entries', 'jobs'
    ] LOOP
        IF NOT EXISTS (
            SELECT 1 FROM information_schema.columns AS columns
            WHERE columns.table_schema = 'public' AND columns.table_name = v_table_name
              AND columns.column_name = 'updated_at'
        ) THEN
            RAISE EXCEPTION 'Expected public.%.updated_at column is missing', v_table_name;
        END IF;
    END LOOP;
END;
$$;

-- CREATE OR REPLACE preserves the existing function OID/policy dependencies. The
-- preflight above rejects incompatible signatures instead of dropping functions.
CREATE OR REPLACE FUNCTION public.is_organization_member(target_organization_id uuid)
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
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
REVOKE ALL ON FUNCTION public.is_organization_member(uuid) FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.is_organization_member(uuid) TO authenticated;

CREATE OR REPLACE FUNCTION public.set_updated_at()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$;
ALTER FUNCTION public.set_updated_at() OWNER TO postgres;
REVOKE ALL ON FUNCTION public.set_updated_at() FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.set_updated_at() TO service_role;

-- Re-establish the Go 2 audit trigger function safely if 002's CREATE succeeded
-- before an interrupted attempt. Existing row data is untouched.
CREATE OR REPLACE FUNCTION public.reject_audit_log_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    RAISE EXCEPTION 'audit log records are immutable';
END;
$$;
ALTER FUNCTION public.reject_audit_log_mutation() OWNER TO postgres;
REVOKE ALL ON FUNCTION public.reject_audit_log_mutation() FROM PUBLIC, anon, authenticated, service_role;

-- Create each updated_at trigger only if the exact trigger is absent. A conflicting
-- trigger or a duplicate call to the same function aborts the transaction for review.
DO $$
DECLARE
    v_table_name text;
    table_oid oid;
    existing_trigger record;
    matching_trigger_count integer;
    trigger_function oid := 'public.set_updated_at()'::regprocedure;
BEGIN
    FOREACH v_table_name IN ARRAY ARRAY[
        'organizations', 'organization_members', 'customers', 'invoices', 'invoice_items',
        'bank_accounts', 'payments', 'payment_allocations', 'documents', 'cases',
        'customer_claims', 'hypotheses', 'evidence', 'extracted_fields', 'messages',
        'approvals', 'customer_patterns', 'ledger_entries', 'jobs'
    ] LOOP
        table_oid := to_regclass(format('public.%I', v_table_name));
        SELECT tgfoid, tgtype, tgenabled INTO existing_trigger
        FROM pg_trigger
        WHERE tgrelid = table_oid AND tgname = 'set_updated_at' AND NOT tgisinternal;

        IF FOUND THEN
            IF existing_trigger.tgfoid <> trigger_function OR existing_trigger.tgtype <> 19 THEN
                RAISE EXCEPTION 'public.%.set_updated_at exists with a conflicting definition', v_table_name;
            END IF;
            SELECT count(*) INTO matching_trigger_count
            FROM pg_trigger
            WHERE tgrelid = table_oid AND tgfoid = trigger_function AND tgtype = 19 AND NOT tgisinternal;
            IF matching_trigger_count <> 1 THEN
                RAISE EXCEPTION 'public.% has duplicate set_updated_at function triggers', v_table_name;
            END IF;
            IF existing_trigger.tgenabled = 'D' THEN
                EXECUTE format('ALTER TABLE public.%I ENABLE TRIGGER set_updated_at', v_table_name);
            END IF;
        ELSE
            SELECT count(*) INTO matching_trigger_count
            FROM pg_trigger
            WHERE tgrelid = table_oid AND tgfoid = trigger_function AND tgtype = 19 AND NOT tgisinternal;
            IF matching_trigger_count <> 0 THEN
                RAISE EXCEPTION 'public.% already invokes set_updated_at under another trigger name', v_table_name;
            END IF;
            EXECUTE format(
                'CREATE TRIGGER set_updated_at BEFORE UPDATE ON public.%I FOR EACH ROW EXECUTE FUNCTION public.set_updated_at()',
                v_table_name
            );
        END IF;
    END LOOP;

    -- Preserve/repair the named append-only audit trigger from migration 002.
    table_oid := 'public.audit_logs'::regclass;
    SELECT tgfoid, tgtype, tgenabled INTO existing_trigger
    FROM pg_trigger
    WHERE tgrelid = table_oid AND tgname = 'audit_logs_immutable' AND NOT tgisinternal;
    IF FOUND THEN
        IF existing_trigger.tgfoid <> 'public.reject_audit_log_mutation()'::regprocedure
           OR existing_trigger.tgtype <> 27 THEN
            RAISE EXCEPTION 'public.audit_logs_immutable exists with a conflicting definition';
        END IF;
        IF existing_trigger.tgenabled = 'D' THEN
            ALTER TABLE public.audit_logs ENABLE TRIGGER audit_logs_immutable;
        END IF;
    ELSE
        EXECUTE 'CREATE TRIGGER audit_logs_immutable BEFORE UPDATE OR DELETE ON public.audit_logs FOR EACH ROW EXECUTE FUNCTION public.reject_audit_log_mutation()';
    END IF;
END;
$$;

-- ALTER TABLE ENABLE is repeatable. Policies are migration-owned schema objects,
-- not business data; replace only these exact names inside this atomic transaction.
DO $$
DECLARE
    v_table_name text;
    policy_spec record;
BEGIN
    FOREACH v_table_name IN ARRAY ARRAY[
        'organizations', 'organization_members', 'customers', 'invoices', 'invoice_items',
        'bank_accounts', 'payments', 'payment_allocations', 'documents', 'cases',
        'customer_claims', 'hypotheses', 'evidence', 'extracted_fields', 'messages',
        'approvals', 'customer_patterns', 'customer_pattern_cases', 'ledger_entries',
        'jobs', 'audit_logs'
    ] LOOP
        EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', v_table_name);
    END LOOP;

    FOR policy_spec IN
        SELECT * FROM (VALUES
            ('organizations', 'organizations_member_read', 'public.is_organization_member(id)'),
            ('organization_members', 'organization_members_read', 'user_id = (SELECT auth.uid())'),
            ('customers', 'customers_member_read', 'public.is_organization_member(organization_id)'),
            ('invoices', 'invoices_member_read', 'public.is_organization_member(organization_id)'),
            ('invoice_items', 'invoice_items_member_read', 'public.is_organization_member(organization_id)'),
            ('bank_accounts', 'bank_accounts_member_read', 'public.is_organization_member(organization_id)'),
            ('payments', 'payments_member_read', 'public.is_organization_member(organization_id)'),
            ('payment_allocations', 'payment_allocations_member_read', 'public.is_organization_member(organization_id)'),
            ('documents', 'documents_member_read', 'public.is_organization_member(organization_id)'),
            ('cases', 'cases_member_read', 'public.is_organization_member(organization_id)'),
            ('customer_claims', 'customer_claims_member_read', 'public.is_organization_member(organization_id)'),
            ('hypotheses', 'hypotheses_member_read', 'public.is_organization_member(organization_id)'),
            ('evidence', 'evidence_member_read', 'public.is_organization_member(organization_id)'),
            ('extracted_fields', 'extracted_fields_member_read', 'public.is_organization_member(organization_id)'),
            ('messages', 'messages_member_read', 'public.is_organization_member(organization_id)'),
            ('approvals', 'approvals_member_read', 'public.is_organization_member(organization_id)'),
            ('customer_patterns', 'customer_patterns_member_read', 'public.is_organization_member(organization_id)'),
            ('customer_pattern_cases', 'customer_pattern_cases_member_read', 'public.is_organization_member(organization_id)'),
            ('ledger_entries', 'ledger_entries_member_read', 'public.is_organization_member(organization_id)'),
            ('jobs', 'jobs_member_read', 'public.is_organization_member(organization_id)'),
            ('audit_logs', 'audit_logs_member_read', 'public.is_organization_member(organization_id)')
        ) AS expected(table_name, policy_name, using_expression)
    LOOP
        EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I', policy_spec.policy_name, policy_spec.table_name);
        EXECUTE format(
            'CREATE POLICY %I ON public.%I FOR SELECT TO authenticated USING (%s)',
            policy_spec.policy_name, policy_spec.table_name, policy_spec.using_expression
        );
    END LOOP;
END;
$$;

-- Reconcile grants to the source-of-truth least-privilege set. GRANT and REVOKE
-- are repeatable, so this also repairs statements committed before the failure.
REVOKE ALL PRIVILEGES ON TABLE
    public.organizations, public.organization_members, public.customers, public.invoices,
    public.invoice_items, public.bank_accounts, public.payments, public.payment_allocations,
    public.documents, public.cases, public.customer_claims, public.hypotheses, public.evidence,
    public.extracted_fields, public.messages, public.approvals, public.customer_patterns,
    public.customer_pattern_cases, public.ledger_entries, public.jobs, public.audit_logs
    FROM PUBLIC, anon, authenticated;
GRANT SELECT ON TABLE
    public.organizations, public.organization_members, public.customers, public.invoices,
    public.invoice_items, public.bank_accounts, public.payments, public.payment_allocations,
    public.documents, public.cases, public.customer_claims, public.hypotheses, public.evidence,
    public.extracted_fields, public.messages, public.approvals, public.customer_patterns,
    public.customer_pattern_cases, public.ledger_entries, public.jobs, public.audit_logs
    TO authenticated;

REVOKE ALL PRIVILEGES ON TABLE
    public.organizations, public.organization_members, public.customers, public.invoices,
    public.invoice_items, public.bank_accounts, public.payments, public.payment_allocations,
    public.documents, public.cases, public.customer_claims, public.hypotheses, public.evidence,
    public.extracted_fields, public.messages, public.approvals, public.customer_patterns,
    public.customer_pattern_cases, public.ledger_entries, public.jobs
    FROM service_role;
GRANT SELECT, INSERT, UPDATE ON TABLE
    public.organizations, public.organization_members, public.customers, public.invoices,
    public.invoice_items, public.bank_accounts, public.payments, public.payment_allocations,
    public.documents, public.cases, public.customer_claims, public.hypotheses, public.evidence,
    public.extracted_fields, public.messages, public.approvals, public.customer_patterns,
    public.customer_pattern_cases, public.ledger_entries, public.jobs
    TO service_role;

REVOKE ALL PRIVILEGES ON TABLE public.audit_logs FROM service_role;
GRANT SELECT, INSERT ON TABLE public.audit_logs TO service_role;
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.audit_logs FROM anon, authenticated, service_role;

REVOKE ALL PRIVILEGES ON public.invoice_payment_position FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT ON public.invoice_payment_position TO authenticated, service_role;

REVOKE ALL PRIVILEGES ON SEQUENCE public.audit_logs_id_seq FROM PUBLIC, anon, authenticated, service_role;
GRANT USAGE ON SEQUENCE public.audit_logs_id_seq TO service_role;

COMMIT;

-- Verification queries: each should show only the expected state after COMMIT.
WITH expected(table_name) AS (
    VALUES
        ('organizations'), ('organization_members'), ('customers'), ('invoices'), ('invoice_items'),
        ('bank_accounts'), ('payments'), ('payment_allocations'), ('documents'), ('cases'),
        ('customer_claims'), ('hypotheses'), ('evidence'), ('extracted_fields'), ('messages'),
        ('approvals'), ('customer_patterns'), ('customer_pattern_cases'), ('ledger_entries'),
        ('jobs'), ('audit_logs')
)
SELECT e.table_name, COALESCE(c.relrowsecurity, false) AS rls_enabled
FROM expected e
LEFT JOIN pg_class c ON c.oid = to_regclass(format('public.%I', e.table_name))
ORDER BY e.table_name;

WITH expected(table_name, policy_name) AS (
    VALUES
        ('organizations', 'organizations_member_read'), ('organization_members', 'organization_members_read'),
        ('customers', 'customers_member_read'), ('invoices', 'invoices_member_read'),
        ('invoice_items', 'invoice_items_member_read'), ('bank_accounts', 'bank_accounts_member_read'),
        ('payments', 'payments_member_read'), ('payment_allocations', 'payment_allocations_member_read'),
        ('documents', 'documents_member_read'), ('cases', 'cases_member_read'),
        ('customer_claims', 'customer_claims_member_read'), ('hypotheses', 'hypotheses_member_read'),
        ('evidence', 'evidence_member_read'), ('extracted_fields', 'extracted_fields_member_read'),
        ('messages', 'messages_member_read'), ('approvals', 'approvals_member_read'),
        ('customer_patterns', 'customer_patterns_member_read'),
        ('customer_pattern_cases', 'customer_pattern_cases_member_read'),
        ('ledger_entries', 'ledger_entries_member_read'), ('jobs', 'jobs_member_read'),
        ('audit_logs', 'audit_logs_member_read')
)
SELECT e.table_name, e.policy_name, p.cmd, p.roles, p.qual, p.with_check,
       (p.policyname IS NOT NULL) AS installed
FROM expected e
LEFT JOIN pg_policies p
  ON p.schemaname = 'public' AND p.tablename = e.table_name AND p.policyname = e.policy_name
ORDER BY e.table_name;

SELECT p.proname, pg_get_userbyid(p.proowner) AS owner, p.prosecdef AS security_definer,
       p.proconfig AS function_settings,
       has_function_privilege('anon', p.oid, 'EXECUTE') AS anon_can_execute,
       has_function_privilege('authenticated', p.oid, 'EXECUTE') AS authenticated_can_execute
FROM pg_proc p
JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname = 'public' AND p.oid = 'public.is_organization_member(uuid)'::regprocedure;

SELECT c.relname AS table_name, t.tgname, t.tgtype, t.tgenabled,
       p.proname AS trigger_function
FROM pg_trigger t
JOIN pg_class c ON c.oid = t.tgrelid
JOIN pg_proc p ON p.oid = t.tgfoid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public'
  AND (t.tgname = 'set_updated_at' OR t.tgname = 'audit_logs_immutable')
ORDER BY c.relname, t.tgname;

SELECT role_name, table_name,
       has_table_privilege(role_name, format('public.%I', table_name), 'SELECT') AS can_select,
       has_table_privilege(role_name, format('public.%I', table_name), 'INSERT') AS can_insert,
       has_table_privilege(role_name, format('public.%I', table_name), 'UPDATE') AS can_update,
       has_table_privilege(role_name, format('public.%I', table_name), 'DELETE') AS can_delete,
       has_table_privilege(role_name, format('public.%I', table_name), 'TRUNCATE') AS can_truncate
FROM (VALUES
    ('authenticated'::name, 'messages'::text),
    ('authenticated'::name, 'payment_allocations'::text),
    ('service_role'::name, 'messages'::text),
    ('service_role'::name, 'payment_allocations'::text),
    ('service_role'::name, 'audit_logs'::text)
) AS checks(role_name, table_name)
ORDER BY role_name, table_name;

SELECT c.relname AS view_name,
       COALESCE(c.reloptions @> ARRAY['security_invoker=true']::text[], false) AS security_invoker
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relname = 'invoice_payment_position';
