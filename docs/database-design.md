# Database design (Go 2)

## Scope and assumptions

This is a schema foundation for Supabase PostgreSQL, not an active database integration. It is designed for PostgreSQL 15+ features available on Supabase, including `auth.uid()`, `security_invoker` views, `pgcrypto`, RLS, and `jsonb`. The API only reads optional environment settings; it opens no connection. `auth.users` is provided by Supabase Auth and is referenced only for user identity, not as an authentication implementation in this repository.

Every tenant-owned row has an `organization_id`. Composite foreign keys include that organization ID so a record cannot reference a parent owned by another tenant. Membership uses one row per organization and Supabase auth user. The active member lookup is centralized in the security-definer `is_organization_member()` function to avoid recursive RLS evaluation. A shared trigger refreshes `updated_at` on updates for mutable tables.

## Entities and relationships

- An organization has members, customers, bank accounts, invoices, payments, cases, documents, ledger entries, jobs, and audit events.
- Customers own invoices and may be associated with payments, documents, cases, and customer patterns.
- Invoices contain line items. Payments belong to a bank account and may have an optional customer association.
- Payment allocations explicitly connect a payment to an invoice. A payment can have allocations to many invoices and an invoice can receive allocations from many payments. There is no automatic bank-transaction-to-invoice relationship.
- Documents retain the original filename, private storage bucket/key, content hash when available, source reference, and optional customer/invoice/case links. Extracted fields retain a source locator and review state.
- Cases belong to one customer and invoice. Customer claims are separately stored in `customer_claims`; hypotheses are assessments; evidence records provenance and verification state. Assertions do not become verified evidence by being stored.
- Messages belong to cases, and approvals belong to messages. Customer patterns link customers to supporting cases through a tenant-scoped join table.
- Ledger entries may refer to their invoice, payment, allocation, or case. Jobs may refer to cases. Audit logs are organization-scoped, append-only by application policy, and have no FK to a particular business table so deleted/archived entity references can still be recorded.

```mermaid
erDiagram
  ORGANIZATIONS ||--o{ ORGANIZATION_MEMBERS : contains
  ORGANIZATIONS ||--o{ CUSTOMERS : owns
  ORGANIZATIONS ||--o{ BANK_ACCOUNTS : owns
  CUSTOMERS ||--o{ INVOICES : receives
  INVOICES ||--o{ INVOICE_ITEMS : contains
  BANK_ACCOUNTS ||--o{ PAYMENTS : records
  CUSTOMERS o|--o{ PAYMENTS : associates
  DOCUMENTS o|--o{ PAYMENTS : remittance
  PAYMENTS ||--o{ PAYMENT_ALLOCATIONS : allocates
  INVOICES ||--o{ PAYMENT_ALLOCATIONS : receives
  CUSTOMERS ||--o{ CASES : subject
  INVOICES ||--o{ CASES : investigated
  CASES ||--o{ CUSTOMER_CLAIMS : records
  CASES ||--o{ HYPOTHESES : evaluates
  CASES ||--o{ EVIDENCE : contains
  HYPOTHESES o|--o{ EVIDENCE : supported_by
  DOCUMENTS o|--o{ EVIDENCE : sourced_from
  DOCUMENTS ||--o{ EXTRACTED_FIELDS : yields
  CASES ||--o{ MESSAGES : contains
  MESSAGES ||--o{ APPROVALS : requires
  CUSTOMERS ||--o{ CUSTOMER_PATTERNS : exhibits
  CUSTOMER_PATTERNS ||--o{ CUSTOMER_PATTERN_CASES : supported_by
  CASES ||--o{ CUSTOMER_PATTERN_CASES : supports
  INVOICES o|--o{ LEDGER_ENTRIES : references
  PAYMENTS o|--o{ LEDGER_ENTRIES : references
  PAYMENT_ALLOCATIONS o|--o{ LEDGER_ENTRIES : references
  CASES o|--o{ LEDGER_ENTRIES : references
  CASES o|--o{ JOBS : schedules
  ORGANIZATIONS ||--o{ AUDIT_LOGS : records
  ORGANIZATIONS ||--o{ DOCUMENTS : owns
```

## Financial integrity

- All monetary fields are signed `BIGINT` values in paise, constrained non-negative or positive as appropriate. Currency is an ISO-style three-letter code (`INR` by default). Quantity alone uses decimal precision because it is not money. Financial totals and allocation decisions must be calculated by deterministic backend code; model/agent output is never authoritative and cannot write totals directly.
- `payment_allocations` has a partial unique index for `(organization_id, payment_id, invoice_id)` while status is proposed or confirmed, positive amount, explicit transitions, and a trigger enforcing aggregate active allocations no greater than either payment amount or invoice total. Parent amount and currency updates are checked against existing active allocations.
- Proposed and confirmed allocations reserve capacity; reversed and rejected allocations do not. A confirmed allocation is the source of recovered-payment totals. One payment can be split across invoices and an invoice can be settled from multiple payments.
- `invoice_payment_position` derives recovered and outstanding amounts from confirmed allocations only. Case `claimed_amount_paise`, `explained_amount_paise`, and `disputed_amount_paise` describe an investigation and are not added to ledger or invoice balances. They are not globally summed across cases. This avoids counting the same recovery both as a case outcome and as cash received.
- A payment can exist without an invoice allocation. Remittance references are retained, but the evidence guard prevents a remittance advice alone from marking a deduction as valid.
- `ledger_entries` stores one-sided positive debit or credit rows (never a zero row or both sides); balancing policy and posting workflows belong to trusted backend logic in a later task.

## Tenant security and trusted operations

Migration `003_row_level_security.sql` enables RLS on every base table. Authenticated users have tenant-scoped **read-only** access and can read only their own membership row. Anonymous users have no table policies. No authenticated role receives insert, update, delete, or truncate privileges. All writes, including ordinary business writes, organization creation, membership provisioning/role changes, and setting a message to `sent`, must go through trusted backend execution using the server-side `service_role`. The service role can select, insert, and update operational tables but cannot delete or truncate them; audit logs are select/insert only, with an update/delete trigger and revoked truncate privilege preserving append-only history. The `is_organization_member(uuid)` SECURITY DEFINER function is owned by `postgres`, has a fixed `pg_catalog, pg_temp` search path with application/auth objects schema-qualified, revokes execution from PUBLIC, and grants execution only to `authenticated`. The service-role key and direct `DATABASE_URL` are backend secrets and must never be sent to browser code.

Authenticated clients have read-only table grants and only tenant-scoped SELECT policies. Role-specific write permissions are intentionally not exposed to clients yet. The trusted backend must authorize each user and organization and enforce role checks and business approval rules before writing: `service_role` bypasses RLS by design. Messages are also read-only to clients, so only the trusted service role can set `status = 'sent'`. Triggers protect allocation capacity and status transitions, remittance validity, audit immutability, and update timestamps. A reversal is terminal and confirmed details cannot be edited; a later match uses a new allocation row. A payment cannot be marked reversed or an invoice voided while it has active allocations; reverse those allocations first. A partial unique index allows one proposed/confirmed row per payment/invoice pair while retaining reversed/rejected history. Backend reversal transactions should lock the payment row first and invoice row second before updating allocation status, matching the allocation trigger's lock order. On a detected deadlock/serialization failure, retry the whole transaction; constraints keep totals safe if a transaction loses that race. Allocation rows cannot be deleted by the service role.

Uploaded files use the existing **private** Supabase Storage bucket `private-documents`; database RLS alone does not secure Storage objects. Create the bucket with its `public` flag set to `false` before applying migration `004_storage_policies.sql`. Objects must use the key format `<organization-uuid>/<document-uuid>/<filename>`. Migration 004 validates that the bucket exists and is private and that authenticated already has SELECT privilege on `storage.objects`; it does not alter table-wide Storage grants. It installs `private_documents_member_read` and the restrictive `private_documents_member_read_guard` so other permissive SELECT policies cannot expose this bucket across organizations. Three additional restrictive policies block authenticated INSERT, UPDATE and DELETE operations only for `private-documents`, even when another permissive policy would allow the operation. They do not change policy decisions for other buckets. The migration does not overwrite unrelated policies and fails on policy-name collisions. Uploads and deletions must use trusted FastAPI backend execution with the service-role key; never expose that key to browser code.

Database and Storage policies must both be tested with users from different organizations, including malformed paths and unauthenticated requests. Store only bucket/key references in `documents`, never public URLs as durable source references.

## Migration ordering and applying later

Apply files in lexical order, once, to an empty Supabase project:

1. `backend/migrations/001_core.sql`
2. `backend/migrations/002_investigation_and_operations.sql`
3. `backend/migrations/003_row_level_security.sql`

Manual Supabase setup when the project is ready:

1. Create a Supabase project and ensure its database is PostgreSQL 15 or newer. Keep the database password and service-role key in a server-side secret manager.
2. In the Supabase Dashboard, open **SQL Editor** and run the complete contents of `001_core.sql`; wait for a successful transaction.
3. Run `002_investigation_and_operations.sql`, then `003_row_level_security.sql`, each as a separate script and confirm success before continuing.
4. In **Storage**, create the private bucket `private-documents` with public access disabled.
5. Run `004_storage_policies.sql` after migration 003 and bucket creation. Confirm it succeeds before enabling document reads. It is a one-time migration and intentionally fails on policy-name collisions rather than overwriting existing policies.
6. Verify all expected tables, RLS flags, database and Storage policies, indexes, and functions in the Dashboard. Test with two authenticated users in different organizations before exposing data access.
7. Record these migrations as applied in the deployment's migration log/repository. Do not rerun scripts against a database where some objects already exist; numbered migrations are ordered and intentionally fail on duplicate application.

Do not put the service-role key or direct connection string in frontend configuration. No live project, database URL, or API credential is required for this repository's health endpoint or tests.

### Recovering a partially applied RLS migration

If the first run of `003_row_level_security.sql` fails after earlier statements succeeded (for example, because `is_organization_member(uuid)` already exists), do not blindly rerun that original file. Supabase SQL Editor can leave earlier statements committed, so the exact state must be reconciled. Inspect the objects and grants with the verification queries at the end of `backend/migrations/003_recovery.sql`, then run the **entire** `003_recovery.sql` as a single script after confirming migrations 001 and 002 are complete. It is a manual recovery script, not a numbered migration. It preflights its prerequisites and known object signatures, runs in one transaction, and rolls back on a conflict. Stop and review any preflight error or unexpected policy rather than removing unknown objects. It does not delete business rows. After the recovery commits, run its verification queries and record migration 003 as applied in your deployment log; do not then run the original 003 file. This script has only been statically reviewed in this repository and must be exercised in a disposable Supabase project before production use.

## Backend environment configuration

`backend/.env.example` lists blank placeholders for `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_ANON_KEY`, and `SUPABASE_SERVICE_ROLE_KEY`. `app.core.database.load_database_settings()` reads them optionally and does not connect or require them at startup. The direct database URL and service-role key are server-side secrets; the anon key is not a substitute for the service-role key. None of these values is required by `GET /health`.
