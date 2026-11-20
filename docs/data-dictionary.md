# Data dictionary

All timestamps use `timestamptz` in UTC. UUID primary keys are generated with `gen_random_uuid()` unless noted. Business tables have a direct `organization_id`; mutable entity tables generally include `created_at` and `updated_at`. Join and append-only audit tables are exceptions. Composite foreign keys enforce tenant consistency. Monetary values are `BIGINT` integer **paise** and carry a three-letter currency code, default `INR`.

| Table | Purpose and important fields |
|---|---|
| `organizations` | Tenant and default currency. |
| `organization_members` | Tenant membership: `user_id` references Supabase `auth.users`; `role` is owner/admin/analyst/viewer; `status` controls active membership. |
| `customers` | Tenant-scoped customer, optional external reference, email and tax identifier. |
| `invoices` | Invoice number, customer, issue/due dates, `total_amount_paise`, currency and lifecycle status. |
| `invoice_items` | Invoice lines with `quantity`, `unit_amount_paise`, and `line_amount_paise`; quantity is decimal, amounts remain integer paise. |
| `bank_accounts` | Private account display metadata and currency; account reference is limited to a last-four display field. |
| `payments` | Bank transaction record, amount/currency/date, optional customer and remittance document. It may remain unallocated. |
| `payment_allocations` | Explicit payment-to-invoice matching, positive amount and proposed/confirmed/reversed/rejected status. A partial unique index permits one proposed/confirmed allocation per pair while allowing a new row after reversal/rejection. |
| `documents` | Original filename, media type, private bucket/key, source reference, SHA-256, and optional customer/invoice/case links. |
| `extracted_fields` | JSON field value, source locator, confidence, and human review state; never authoritative money by itself. |
| `cases` | Customer/invoice investigation, case status, and case-scoped claimed/explained/disputed paise amounts. |
| `customer_claims` | Customer assertion text, optional claimed amount and source provenance; separate from verified evidence. |
| `hypotheses` | Proposed explanation, rationale, review status, and optional confidence. |
| `evidence` | Evidence statement, case/hypothesis/document/claim references, required `source_reference`, optional locator, verification status and `supports_deduction_validity`. Customer assertions cannot be marked verified; remittance advice cannot set validity support. |
| `messages` | Inbound/outbound case correspondence or draft, channel/status and optional source document. |
| `approvals` | Decision state, requester/decider and decision timestamps for messages. |
| `customer_patterns` | Tenant/customer pattern description, key, frequency and confidence. |
| `customer_pattern_cases` | Tenant-scoped many-to-many links from patterns to supporting cases. |
| `ledger_entries` | One-sided debit or credit in paise, effective time, reference, and optional invoice/payment/allocation/case context. |
| `jobs` | Tenant-scoped queued work, optional case, idempotency key, status, attempt count and lifecycle times. |
| `audit_logs` | Append-only application audit event with tenant, actor, action, entity reference, request ID, timestamp and JSON details. Identity `bigint` key. |
| `invoice_payment_position` (view) | Tenant, invoice, total, confirmed recovered amount and outstanding amount in paise. Source is confirmed payment allocations only. |

## Amount semantics

- `invoices.total_amount_paise`: invoice face value.
- `payments.amount_paise`: observed payment value; it is not evidence of which invoice it settles.
- `payment_allocations.amount_paise`: explicit amount matched to one invoice. Proposed allocations reserve capacity but do not count as recovered; only `confirmed` counts.
- `cases.claimed_amount_paise`, `explained_amount_paise`, `disputed_amount_paise`: investigation classifications for a single case. They can be null until known, are not payment records, and must not be summed with recovered or outstanding balances.
- `ledger_entries.debit_paise` / `credit_paise`: one positive side per entry. Currency must be interpreted with each row; cross-currency aggregation is invalid without a later explicit FX model.
