from pathlib import Path
import re

from app.core.database import load_database_settings


MIGRATIONS = Path(__file__).parents[1] / "migrations"
NUMBERED_MIGRATIONS = (
    "001_core.sql",
    "002_investigation_and_operations.sql",
    "003_row_level_security.sql",
    "004_storage_policies.sql",
)
CORE_TABLE_MIGRATIONS = NUMBERED_MIGRATIONS[:3]


def numbered_migration_files() -> list[Path]:
    return [MIGRATIONS / name for name in NUMBERED_MIGRATIONS]


def core_table_migration_files() -> list[Path]:
    return [MIGRATIONS / name for name in CORE_TABLE_MIGRATIONS]


def test_migrations_are_sequential_and_required_tables_are_present() -> None:
    migration_files = numbered_migration_files()
    assert all(path.is_file() for path in migration_files)
    sql = "\n".join(path.read_text(encoding="utf-8") for path in migration_files)
    tables = set(re.findall(r"CREATE TABLE\s+(\w+)", sql, flags=re.IGNORECASE))
    assert {
        "organizations", "organization_members", "customers", "invoices", "invoice_items",
        "bank_accounts", "payments", "payment_allocations", "documents", "extracted_fields",
        "cases", "customer_claims", "hypotheses", "evidence", "messages", "approvals",
        "customer_patterns", "customer_pattern_cases", "ledger_entries", "jobs", "audit_logs",
    } <= tables

    referenced_tables = set(re.findall(r"REFERENCES\s+((?:\w+\.)?\w+)\s*\(", sql, flags=re.IGNORECASE))
    assert referenced_tables <= tables | {"auth.users"}
    index_tables = set(re.findall(r"CREATE\s+(?:UNIQUE\s+)?INDEX\s+\w+\s+ON\s+(\w+)", sql, flags=re.IGNORECASE))
    assert index_tables <= tables
    for table, definition in re.findall(r"CREATE TABLE\s+(\w+)\s*\((.*?)\n\);", sql, flags=re.IGNORECASE | re.DOTALL):
        if table != "organizations":
            assert re.search(r"\borganization_id\s+uuid\s+NOT NULL\b", definition, flags=re.IGNORECASE), table


def test_money_uses_integer_paise_and_rls_covers_business_tables() -> None:
    sql = "\n".join(path.read_text(encoding="utf-8") for path in numbered_migration_files())
    assert re.search(r"\b(float|real|double\s+precision)\b", sql, flags=re.IGNORECASE) is None
    assert "amount_paise bigint" in sql
    assert "enforce_payment_allocation_capacity" in sql
    assert "payment_allocations_one_active_pair_idx" in sql
    assert "WHERE status IN ('proposed', 'confirmed')" in sql
    assert "reversed and rejected allocation history is immutable" in sql
    assert "allocation tenant and parent references are immutable" in sql
    assert "confirmed allocation details are immutable" in sql
    assert "PERFORM 1 FROM public.payments WHERE id = NEW.payment_id" in sql
    assert "PERFORM 1 FROM public.invoices WHERE id = NEW.invoice_id" in sql
    assert "cannot allocate a reversed payment" in sql
    assert "reverse active allocations before reversing the payment" in sql
    assert "reverse active allocations before voiding the invoice" in sql
    assert "CREATE POLICY payment_allocations_member_read" in sql
    assert "CREATE POLICY audit_logs_member_read" in sql
    assert "active allocations exceed payment amount" in sql
    assert "active allocations exceed invoice amount" in sql
    assert "remittance advice alone cannot establish deduction validity" in sql
    assert "evidence_type <> 'customer_assertion' OR verification_status <> 'verified'" in sql
    assert "CREATE FUNCTION public.set_updated_at()" in sql
    table_sql = "\n".join(path.read_text(encoding="utf-8") for path in core_table_migration_files())
    base_tables = set(re.findall(r"CREATE TABLE\s+(\w+)", table_sql, flags=re.IGNORECASE))
    secured_tables = set(re.findall(r"ALTER TABLE\s+(\w+)\s+ENABLE ROW LEVEL SECURITY", table_sql, flags=re.IGNORECASE))
    policy_tables = set(re.findall(r"CREATE\s+POLICY\s+\w+\s+ON\s+(\w+)", table_sql, flags=re.IGNORECASE))
    assert base_tables == secured_tables == policy_tables
    assert re.search(r"CREATE\s+VIEW\s+invoice_payment_position\s+WITH\s*\(\s*security_invoker\s*=\s*true\s*\)", sql, flags=re.IGNORECASE)


def test_updated_at_triggers_match_mutable_table_columns_once() -> None:
    sql = "\n".join(path.read_text(encoding="utf-8") for path in numbered_migration_files())
    table_blocks = re.findall(r"CREATE TABLE\s+(\w+)\s*\((.*?)\n\);", sql, flags=re.IGNORECASE | re.DOTALL)
    tables_with_updated_at = {
        table for table, definition in table_blocks
        if re.search(r"\bupdated_at\s+timestamptz\b", definition, flags=re.IGNORECASE)
    }
    updated_at_loop = re.search(r"FOREACH\s+table_name\s+IN\s+ARRAY\s+ARRAY\[(.*?)\]\s+LOOP", sql, flags=re.IGNORECASE | re.DOTALL)
    assert updated_at_loop is not None
    trigger_tables = set(re.findall(r"'([a-z_]+)'", updated_at_loop.group(1)))
    assert trigger_tables == tables_with_updated_at
    assert "CREATE TRIGGER set_updated_at BEFORE UPDATE" in sql


def test_authenticated_access_is_read_only_and_tenant_scoped() -> None:
    sql = "\n".join(path.read_text(encoding="utf-8") for path in numbered_migration_files())
    rls = (MIGRATIONS / "003_row_level_security.sql").read_text(encoding="utf-8")
    policy_commands = re.findall(
        r"CREATE\s+POLICY\s+\w+\s+ON\s+\w+\s+FOR\s+(\w+)\s+TO\s+authenticated",
        sql,
        flags=re.IGNORECASE,
    )
    assert policy_commands
    assert set(command.upper() for command in policy_commands) == {"SELECT"}
    assert re.search(r"FOR\s+ALL\s+TO\s+authenticated", sql, flags=re.IGNORECASE) is None
    assert "REVOKE ALL PRIVILEGES ON TABLE" in sql
    assert re.search(r"GRANT\s+(?:INSERT|UPDATE|DELETE|TRUNCATE|ALL(?:\s+PRIVILEGES)?)\b[^;]*\bTO\s+authenticated", sql, flags=re.IGNORECASE | re.DOTALL) is None
    assert "public.is_organization_member(organization_id)" in sql
    assert "USING (user_id = (SELECT auth.uid()))" in sql
    policy_blocks = re.findall(r"CREATE\s+POLICY\b.*?;", rls, flags=re.IGNORECASE | re.DOTALL)
    assert policy_blocks
    for policy in policy_blocks:
        assert re.search(r"FOR\s+SELECT\s+TO\s+authenticated", policy, flags=re.IGNORECASE)
        if "organization_members_read" in policy:
            assert "auth.uid()" in policy
        else:
            assert "public.is_organization_member" in policy


def test_sensitive_writes_and_messages_are_backend_only() -> None:
    sql = "\n".join(path.read_text(encoding="utf-8") for path in numbered_migration_files())
    assert "GRANT SELECT, INSERT, UPDATE ON TABLE" in sql and "TO service_role" in sql
    assert "FROM service_role;\nGRANT SELECT, INSERT, UPDATE ON TABLE" in sql
    assert re.search(r"GRANT\s+[^;]*\bDELETE\b[^;]*\bTO\s+service_role", sql, flags=re.IGNORECASE | re.DOTALL) is None
    assert "REVOKE ALL PRIVILEGES ON TABLE audit_logs FROM service_role" in sql
    assert "GRANT SELECT, INSERT ON audit_logs TO service_role" in sql
    assert "REVOKE UPDATE, DELETE, TRUNCATE ON audit_logs FROM anon, authenticated, service_role" in sql
    assert "CREATE TRIGGER audit_logs_immutable" in sql
    assert "id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY" in sql
    assert "GRANT USAGE ON SEQUENCE audit_logs_id_seq TO service_role" in sql
    assert "CREATE POLICY messages_member_read ON messages FOR SELECT TO authenticated" in sql
    assert "Messages can be marked sent only by this controlled backend path." in sql


def test_security_definer_and_storage_design_are_restricted() -> None:
    migration = (MIGRATIONS / "003_row_level_security.sql").read_text(encoding="utf-8")
    design = (MIGRATIONS.parents[1] / "docs" / "database-design.md").read_text(encoding="utf-8")
    assert "SECURITY DEFINER" in migration
    assert "SET search_path = pg_catalog, pg_temp" in migration
    assert "ALTER FUNCTION public.is_organization_member(uuid) OWNER TO postgres" in migration
    assert "REVOKE ALL ON FUNCTION public.is_organization_member(uuid) FROM PUBLIC" in migration
    assert "GRANT EXECUTE ON FUNCTION public.is_organization_member(uuid) TO authenticated" in migration
    assert "private_documents_member_read" in design
    storage_migration = (MIGRATIONS / "004_storage_policies.sql").read_text(encoding="utf-8")
    assert "bucket_id = 'private-documents'" in storage_migration
    assert "`public` flag set to `false`" in design
    assert r"NEW\.updated_at" not in "\n".join(path.read_text(encoding="utf-8") for path in numbered_migration_files())


def test_recovery_script_is_transactional_guarded_and_idempotent() -> None:
    recovery = (MIGRATIONS / "003_recovery.sql").read_text(encoding="utf-8")
    assert recovery.startswith("-- MANUAL RECOVERY ONLY.")
    assert "BEGIN;" in recovery and "COMMIT;" in recovery
    assert "CREATE OR REPLACE FUNCTION public.is_organization_member" in recovery
    assert "incompatible signature" in recovery
    assert "DROP POLICY IF EXISTS" in recovery
    assert "CREATE TRIGGER set_updated_at" in recovery
    assert "IF FOUND THEN" in recovery
    assert "unexpected_policies" in recovery
    assert "DROP CASCADE" not in recovery.upper()
    assert "DELETE FROM" not in recovery.upper()
    assert "Verification queries:" in recovery
    assert "REVOKE ALL PRIVILEGES ON TABLE" in recovery


def test_recovery_rejects_approved_policy_name_on_wrong_table() -> None:
    recovery = (MIGRATIONS / "003_recovery.sql").read_text(encoding="utf-8")
    mapping = re.search(
        r"WITH expected_policies\(table_name, policy_name\) AS \(\s*VALUES(.*?)\n\s*\)\s*SELECT string_agg",
        recovery,
        flags=re.IGNORECASE | re.DOTALL,
    )
    assert mapping is not None
    expected_pairs = set(re.findall(r"\('([a-z_]+)',\s*'([a-z_]+)'\)", mapping.group(1)))
    assert len(expected_pairs) == 21
    assert ("customers", "invoices_member_read") not in expected_pairs
    assert "expected.table_name = c.relname AND expected.policy_name = p.polname" in recovery
    assert "AND NOT EXISTS (" in recovery


def test_recovery_rejects_incorrect_prerequisite_trigger_definition() -> None:
    recovery = (MIGRATIONS / "003_recovery.sql").read_text(encoding="utf-8")
    trigger_values = re.search(
        r"FROM \(VALUES(.*?)\) AS required\(table_name, trigger_name, function_signature, expected_tgtype\)",
        recovery,
        flags=re.IGNORECASE | re.DOTALL,
    )
    assert trigger_values is not None
    requirements = re.findall(
        r"\('([a-z_]+)',\s*'([a-z_]+)',\s*'([^']+)',\s*(\d+)\)",
        trigger_values.group(1),
    )
    assert len(requirements) == 5
    expected_types = {(table, name): int(tgtype) for table, name, _function, tgtype in requirements}
    # payment_allocation_capacity must be BEFORE ROW INSERT OR UPDATE (23).
    # A BEFORE ROW UPDATE-only definition (19) must fail exact metadata matching.
    assert expected_types[("payment_allocations", "payment_allocation_capacity")] == 23
    assert 19 != expected_types[("payment_allocations", "payment_allocation_capacity")]
    assert "t.tgtype = requirement.expected_tgtype" in recovery
    assert "(t.tgtype & 2) = 2" in recovery
    assert "(t.tgtype & 1) = 1" in recovery
    assert "t.tgenabled = 'O'" in recovery


def test_recovery_updated_at_preflight_avoids_table_name_ambiguity() -> None:
    recovery = (MIGRATIONS / "003_recovery.sql").read_text(encoding="utf-8")
    updated_at_check = re.search(
        r"IF NOT EXISTS \(\s*SELECT 1 FROM information_schema\.columns AS columns(.*?)\) THEN",
        recovery,
        flags=re.IGNORECASE | re.DOTALL,
    )
    assert updated_at_check is not None
    check = updated_at_check.group(1)
    assert "columns.table_name = v_table_name" in check
    assert "columns.table_schema = 'public'" in check
    assert "columns.column_name = 'updated_at'" in check
    assert "information_schema.columns.table_name = table_name" not in recovery
    assert re.search(r"(?m)^\s*table_name\s+text;", recovery) is None


def test_storage_migration_uses_private_organization_scoped_read_policies() -> None:
    storage = (MIGRATIONS / "004_storage_policies.sql").read_text(encoding="utf-8")
    assert "BEGIN;" in storage and "COMMIT;" in storage
    assert "bucket.id = 'private-documents'" in storage
    assert "bucket.public" in storage
    assert "has_table_privilege('authenticated', 'storage.objects', 'SELECT')" in storage
    assert "CREATE POLICY private_documents_member_read ON storage.objects" in storage
    assert "CREATE POLICY private_documents_member_read_guard ON storage.objects" in storage
    assert "AS RESTRICTIVE FOR SELECT TO authenticated" in storage
    assert "bucket_id = 'private-documents'" in storage
    assert "bucket_id <> 'private-documents'" in storage
    assert "public.is_organization_member(((storage.foldername(name))[1])::uuid)" in storage
    assert re.search(r"storage\.foldername\(name\)\)\[1\].*\^\[0-9a-f\]\{8\}", storage, flags=re.IGNORECASE)
    policies = re.findall(
        r"CREATE\s+POLICY\s+(\w+)\s+ON\s+storage\.objects\s+(.*?);",
        storage,
        flags=re.IGNORECASE | re.DOTALL,
    )
    policies_by_name = {name: definition for name, definition in policies}
    assert set(policies_by_name) == {
        "private_documents_member_read",
        "private_documents_member_read_guard",
        "private_documents_no_authenticated_insert",
        "private_documents_no_authenticated_update",
        "private_documents_no_authenticated_delete",
    }
    assert "FOR SELECT TO authenticated" in policies_by_name["private_documents_member_read"]
    assert "AS RESTRICTIVE FOR SELECT TO authenticated" in policies_by_name["private_documents_member_read_guard"]
    for policy_name in (
        "private_documents_no_authenticated_insert",
        "private_documents_no_authenticated_update",
        "private_documents_no_authenticated_delete",
    ):
        assert "AS RESTRICTIVE" in policies_by_name[policy_name]
        assert "TO authenticated" in policies_by_name[policy_name]
        assert "'private-documents'" in policies_by_name[policy_name]
    assert "FOR INSERT TO authenticated\nWITH CHECK (bucket_id <> 'private-documents')" in storage
    assert "FOR UPDATE TO authenticated\nUSING (bucket_id <> 'private-documents')\nWITH CHECK (bucket_id <> 'private-documents')" in storage
    assert "FOR DELETE TO authenticated\nUSING (bucket_id <> 'private-documents')" in storage
    assert re.search(r"\bREVOKE\b[^;]*\bON\s+(?:TABLE\s+)?storage\.objects", storage, flags=re.IGNORECASE | re.DOTALL) is None
    assert re.search(r"\bGRANT\b[^;]*\bON\s+(?:TABLE\s+)?storage\.objects", storage, flags=re.IGNORECASE | re.DOTALL) is None
    assert "block authenticated INSERT, UPDATE and DELETE operations only for `private-documents`" in (MIGRATIONS.parents[1] / "docs" / "database-design.md").read_text(encoding="utf-8")
    assert "UPDATE storage.buckets" not in storage


def test_database_configuration_is_optional(monkeypatch) -> None:
    for key in ("DATABASE_URL", "SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_ROLE_KEY"):
        monkeypatch.delenv(key, raising=False)
    settings = load_database_settings()

    assert settings.database_url is None
    assert settings.supabase_url is None
    assert settings.supabase_anon_key is None
    assert settings.supabase_service_role_key is None
