# Go 3: Deterministic Financial Engine

This milestone adds deterministic CSV normalization, advisory matching, and explicit payment-allocation APIs over the existing Go 2 schema. The engine performs no LLM calls and does not create or alter migrations.

## Bank CSV format

The importer accepts UTF-8 CSV (up to 5 MiB at the API boundary) with a header row. It recognizes common bank labels:

| Canonical field | Accepted examples | Required |
|---|---|---|
| `transaction_date` | `Txn Date`, `Date`, `Value Date` | Yes |
| `reference` | `UTR Number`, `Reference`, `Bank Reference`, `Transaction ID` | Yes |
| `debit` and `credit` | `Withdrawal`, `Deposit` | Both together; or use amount + direction |
| `amount` and `direction` | `Amount` with `Dr/Cr`, `Type` | Required when debit/credit columns are absent |
| `currency` | `Currency`, `Curr` | Optional; defaults to selected account currency at persistence time (parser default INR) |
| `description` | `Narration`, `Remarks`, `Particulars` | Optional |
| `customer_reference` | `Customer Code`, `Customer Reference` | Optional |

Dates accept `YYYY-MM-DD`, `DD/MM/YYYY`, `DD-MM-YYYY`, `DD-MMM-YYYY`, and `DD-MMM-YY`. Amounts accept ordinary or Indian digit grouping with up to two decimal digits; values are converted using `Decimal` to integer paise. Negative amounts and fractions smaller than one paisa are rejected. Debit and credit columns must not both be positive. Direction aliases include credit/CR/deposit/inward and debit/DR/withdrawal/outward.

Rows with errors return structured issues with source row numbers. Identical repeated references within a file are counted and skipped; the same reference with conflicting date/amount/direction/currency is rejected. Across imports, the existing unique organization/reference constraint is the idempotency boundary; conflicting prior transaction data returns HTTP 409. Original row fields, normalized source fields, file SHA-256, import identifier and source row number are retained in `audit_logs.details` for imported payments and skipped rows.

## Direction and schema limits

The current schema models inbound `payments`, not arbitrary bank statement lines. Credits can be stored as payments. Debit rows are not falsely represented as customer payments; they are audit-recorded as `bank_csv_debit_not_imported` with their raw source row. They are counted in the import result but are not returned by the payment transaction-list endpoint. A dedicated bank-statement transaction table and corresponding migration will be needed to persist/query debit rows as first-class transactions. Credit notes, write-offs and other ledger entry types are not automatically generated: the schema has no approved posting workflow or sign/settlement policy for those cases.

## Matching

Candidate scoring is pure deterministic Python and filters out currency mismatches and invoices without outstanding balances. It scores exact existing customer identity, explicit customer external-reference equality, invoice-number occurrence in transaction reference/description, amount fit, and proximity to invoice due/issue date. Customer names are never read by the matcher. Results contain score and reason strings. Tied top scores and scores below 50 are flagged ambiguous. Every suggestion is advisory; only a user explicitly proposing and then confirming an allocation changes allocation state.

## Allocation rules

All amounts remain integer paise. Allocation proposal checks payment and invoice remaining capacity and exact currency match; existing database triggers, check constraints and the partial unique active-pair index remain authoritative. Allocation writes take a transaction and lock payment first, invoice second, then allocation row for transitions, matching migration 001's trigger lock order. The schema allows partial amounts and many-to-many payment/invoice allocation, but a duplicate active pair, reversed payment, void invoice, cross-currency allocation, or over-allocation fails. Rejected/reversed history is retained; a later attempt uses a new row. Status changes follow proposed -> confirmed/rejected/reversed or confirmed -> reversed. Invoice and payment statuses are refreshed from confirmed allocations only; no debit, credit-note or write-off accounting rule is inferred.

## API

All routes require a Supabase access token in `Authorization: Bearer ...`. The backend validates the token against Supabase Auth using `SUPABASE_URL` and `SUPABASE_ANON_KEY`, then checks active organization membership on each repository operation. The caller-supplied organization ID is never accepted without that check. PostgreSQL operations use backend-only `DATABASE_URL` and switch to `service_role` for persistence; never expose that credential to the frontend. Configure settings only in the backend environment.

| Method and path | Purpose |
|---|---|
| `POST /financial/imports/bank-csv?organization_id=...&bank_account_id=...` | Parse and import a CSV multipart `file` |
| `GET /financial/transactions?organization_id=...&limit=...` | List inbound payment records |
| `GET /financial/transactions/{payment_id}/matches?organization_id=...` | Return explainable advisory candidates |
| `POST /financial/allocations` | Create a proposed allocation; body includes organization, payment, invoice and amount paise |
| `POST /financial/allocations/{allocation_id}/confirm` | Human-confirm a proposed allocation |
| `POST /financial/allocations/{allocation_id}/reject` | Reject a proposed allocation |
| `POST /financial/allocations/{allocation_id}/reverse` | Reverse a proposed or confirmed allocation |
| `GET /financial/invoices/{invoice_id}/outstanding?organization_id=...` | Return face, confirmed recovered, outstanding and proposed reserved paise |

Missing database configuration returns 503; invalid Supabase credentials return 401; non-members receive 403; unknown tenant-scoped resources return 404; financial/database conflicts return 409. API operations are not simulated when dependencies are absent.

## Manual test guide

1. Apply migrations 001 through 004 to a disposable Supabase project and create a private `private-documents` bucket. Go 3 itself adds no migration.
2. Configure `DATABASE_URL`, `SUPABASE_URL`, and `SUPABASE_ANON_KEY` in the backend environment. Keep `SUPABASE_SERVICE_ROLE_KEY` server-side only (the current PostgreSQL repository uses the direct database URL with role switching).
3. Create an active organization member, bank account, customer, open invoice, and a valid Supabase test user. Obtain an access token for that user.
4. Start FastAPI with `uvicorn app.main:app --reload`. Upload `backend/tests/fixtures/indian_bank_statement.csv` with the organization/account query parameters and bearer token.
5. List transactions, request match suggestions, propose an allocation with integer paise, confirm it, and read invoice outstanding balance. Repeat with a second payment, partial amount, duplicate UTR, cross-currency invoice, over-allocation, and a non-member token; verify the expected results/HTTP errors.
6. Reverse a confirmed allocation and verify the original row remains reversed and the confirmed recovered amount changes. A retry creates a new allocation attempt, never updates terminal history.

Automated repository tests use fakes for database/auth boundaries and pure engine tests. No live Supabase integration test is included in this milestone.
