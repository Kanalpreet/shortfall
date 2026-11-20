"""PostgreSQL repository using a privileged backend-only connection.

The repository does not connect until a method is called. Every operation checks
the authenticated user against organization_members before reading or writing.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.schemas.financial import ValidationIssue
from app.services.bank_csv import BankTransaction, DuplicateRow
from app.services.financial_math import next_allocation_status, validate_allocation_amount, validate_currency_pair
from app.services.matching import InvoiceContext, PaymentContext


class RepositoryError(Exception):
    """Base persistence or authorization failure."""


class NotFound(RepositoryError):
    pass


class NotMember(RepositoryError):
    pass


class Conflict(RepositoryError):
    pass


class ImportValidationFailure(RepositoryError):
    def __init__(self, issues: list[ValidationIssue]) -> None:
        self.issues = issues
        super().__init__("Bank import validation failed.")


class PostgresRepository:
    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    @contextmanager
    def _connection(self) -> Iterator[psycopg.Connection]:
        with psycopg.connect(self._database_url, row_factory=dict_row) as connection:
            connection.execute("SET LOCAL ROLE service_role")
            yield connection

    @staticmethod
    def _assert_member(connection: psycopg.Connection, organization_id: UUID, user_id: UUID) -> None:
        member = connection.execute(
            "SELECT 1 FROM public.organization_members WHERE organization_id = %s AND user_id = %s AND status = 'active'",
            (organization_id, user_id),
        ).fetchone()
        if member is None:
            raise NotMember("The authenticated user is not an active member of this organization.")

    @staticmethod
    def _audit(
        connection: psycopg.Connection,
        *,
        organization_id: UUID,
        actor_user_id: UUID,
        action: str,
        entity_type: str,
        entity_id: UUID | None,
        details: dict[str, object],
    ) -> None:
        connection.execute(
            """INSERT INTO public.audit_logs
               (organization_id, actor_user_id, action, entity_type, entity_id, details)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            (organization_id, actor_user_id, action, entity_type, entity_id, Jsonb(details)),
        )

    @staticmethod
    def _find_customer(connection: psycopg.Connection, organization_id: UUID, customer_reference: str | None) -> UUID | None:
        if not customer_reference:
            return None
        row = connection.execute(
            "SELECT id FROM public.customers WHERE organization_id = %s AND external_reference = %s AND status = 'active'",
            (organization_id, customer_reference),
        ).fetchone()
        return row["id"] if row else None

    def get_bank_account_currency(self, *, organization_id: UUID, bank_account_id: UUID, user_id: UUID) -> str:
        with self._connection() as connection:
            self._assert_member(connection, organization_id, user_id)
            row = connection.execute(
                "SELECT currency, status FROM public.bank_accounts WHERE organization_id = %s AND id = %s",
                (organization_id, bank_account_id),
            ).fetchone()
            if row is None:
                raise NotFound("Bank account was not found in this organization.")
            if row["status"] != "active":
                raise Conflict("Transactions cannot be imported to an inactive bank account.")
            return row["currency"].strip()

    def import_bank_transactions(
        self,
        *,
        organization_id: UUID,
        bank_account_id: UUID,
        user_id: UUID,
        file_sha256: str,
        transactions: list[BankTransaction],
        duplicates: list[DuplicateRow],
    ) -> dict[str, object]:
        import_id = uuid4()
        payment_ids: list[UUID] = []
        duplicate_count = len(duplicates)
        debit_count = 0
        issues: list[ValidationIssue] = []
        with self._connection() as connection:
            self._assert_member(connection, organization_id, user_id)
            bank_account = connection.execute(
                "SELECT currency, status FROM public.bank_accounts WHERE id = %s AND organization_id = %s FOR UPDATE",
                (bank_account_id, organization_id),
            ).fetchone()
            if bank_account is None:
                raise NotFound("Bank account was not found in this organization.")
            if bank_account["status"] != "active":
                raise Conflict("Transactions cannot be imported to an inactive bank account.")
            for transaction in transactions:
                if transaction.currency != bank_account["currency"].strip():
                    issues.append(ValidationIssue(
                        row_number=transaction.row_number,
                        code="bank_account_currency_mismatch",
                        message="Transaction currency does not match the selected bank account currency.",
                        fields={"currency": transaction.currency, "bank_account_currency": bank_account["currency"].strip()},
                    ))
            if issues:
                raise ImportValidationFailure(issues)

            payment_ids_by_reference: dict[str, UUID] = {}
            for transaction in transactions:
                customer_id = self._find_customer(connection, organization_id, transaction.customer_reference)
                details = {
                    "import_id": str(import_id),
                    "file_sha256": file_sha256,
                    "row_number": transaction.row_number,
                    "original_row": transaction.raw_fields,
                    "normalized": transaction.source_fields,
                }
                if transaction.direction == "debit":
                    debit_count += 1
                    self._audit(
                        connection,
                        organization_id=organization_id,
                        actor_user_id=user_id,
                        action="bank_csv_debit_not_imported",
                        entity_type="bank_statement_row",
                        entity_id=None,
                        details={**details, "reason": "schema_has_no_outgoing_transaction_entity"},
                    )
                    continue

                inserted = connection.execute(
                    """INSERT INTO public.payments
                       (organization_id, bank_account_id, customer_id, transaction_reference,
                        transaction_date, currency, amount_paise)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (organization_id, transaction_reference)
                       WHERE transaction_reference IS NOT NULL DO NOTHING
                       RETURNING id""",
                    (organization_id, bank_account_id, customer_id, transaction.reference,
                     transaction.transaction_date, transaction.currency, transaction.amount_paise),
                ).fetchone()
                if inserted is not None:
                    payment_id = inserted["id"]
                    self._audit(
                        connection,
                        organization_id=organization_id,
                        actor_user_id=user_id,
                        action="bank_csv_payment_imported",
                        entity_type="payment",
                        entity_id=payment_id,
                        details=details,
                    )
                    payment_ids.append(payment_id)
                    payment_ids_by_reference[transaction.reference] = payment_id
                    continue

                existing = connection.execute(
                    """SELECT id, bank_account_id, customer_id, transaction_date, currency, amount_paise
                       FROM public.payments WHERE organization_id = %s AND transaction_reference = %s""",
                    (organization_id, transaction.reference),
                ).fetchone()
                if existing is None:
                    raise Conflict("Bank transaction reference conflicted concurrently; retry the import.")
                same_transaction = (
                    existing["bank_account_id"] == bank_account_id
                    and existing["transaction_date"] == transaction.transaction_date
                    and existing["currency"].strip() == transaction.currency
                    and existing["amount_paise"] == transaction.amount_paise
                    and (existing["customer_id"] is None or customer_id is None or existing["customer_id"] == customer_id)
                )
                if not same_transaction:
                    raise Conflict(f"Bank reference {transaction.reference!r} already exists with different transaction data.")
                payment_id = existing["id"]
                payment_ids_by_reference[transaction.reference] = payment_id
                duplicate_count += 1
                self._audit(
                    connection,
                    organization_id=organization_id,
                    actor_user_id=user_id,
                    action="bank_csv_duplicate_skipped",
                    entity_type="payment",
                    entity_id=payment_id,
                    details=details,
                )

            for duplicate in duplicates:
                payment_id = payment_ids_by_reference.get(duplicate.reference)
                if payment_id is None:
                    existing = connection.execute(
                        "SELECT id FROM public.payments WHERE organization_id = %s AND transaction_reference = %s",
                        (organization_id, duplicate.reference),
                    ).fetchone()
                    payment_id = existing["id"] if existing else None
                self._audit(
                    connection,
                    organization_id=organization_id,
                    actor_user_id=user_id,
                    action="bank_csv_duplicate_row_skipped",
                    entity_type="bank_statement_row",
                    entity_id=payment_id,
                    details={
                        "import_id": str(import_id), "file_sha256": file_sha256,
                        "row_number": duplicate.row_number, "first_row_number": duplicate.first_row_number,
                        "original_row": duplicate.transaction.raw_fields,
                    },
                )
        return {
            "import_id": import_id,
            "file_sha256": file_sha256,
            "imported_count": len(payment_ids),
            "duplicate_count": duplicate_count,
            "debit_count": debit_count,
            "payment_ids": payment_ids,
            "issues": [],
        }

    def list_transactions(self, *, organization_id: UUID, user_id: UUID, limit: int) -> list[dict[str, object]]:
        with self._connection() as connection:
            self._assert_member(connection, organization_id, user_id)
            rows = connection.execute(
                """SELECT id, bank_account_id, customer_id, transaction_reference, transaction_date,
                          currency, amount_paise, status
                   FROM public.payments WHERE organization_id = %s
                   ORDER BY transaction_date DESC, id LIMIT %s""",
                (organization_id, limit),
            ).fetchall()
            return list(rows)

    def get_match_context(self, *, organization_id: UUID, payment_id: UUID, user_id: UUID) -> tuple[PaymentContext, list[InvoiceContext]]:
        with self._connection() as connection:
            self._assert_member(connection, organization_id, user_id)
            payment_row = connection.execute(
                """SELECT p.id, p.customer_id, p.amount_paise, p.currency, p.transaction_date,
                          p.transaction_reference,
                          import_event.details -> 'normalized' ->> 'customer_reference' AS customer_reference,
                          import_event.details -> 'normalized' ->> 'description' AS description
                   FROM public.payments AS p
                   LEFT JOIN LATERAL (
                       SELECT a.details FROM public.audit_logs AS a
                       WHERE a.organization_id = p.organization_id AND a.entity_id = p.id
                         AND a.action = 'bank_csv_payment_imported'
                       ORDER BY a.occurred_at DESC LIMIT 1
                   ) AS import_event ON true
                   WHERE p.organization_id = %s AND p.id = %s AND p.status <> 'reversed'""",
                (organization_id, payment_id),
            ).fetchone()
            if payment_row is None:
                raise NotFound("Payment was not found in this organization.")
            invoice_rows = connection.execute(
                """SELECT i.id, i.invoice_number, i.customer_id, customer.external_reference AS customer_reference,
                          i.total_amount_paise, position.outstanding_amount_paise, i.currency,
                          i.issue_date, i.due_date
                   FROM public.invoices AS i
                   JOIN public.customers AS customer
                     ON customer.id = i.customer_id AND customer.organization_id = i.organization_id
                   JOIN public.invoice_payment_position AS position
                     ON position.invoice_id = i.id AND position.organization_id = i.organization_id
                   WHERE i.organization_id = %s AND i.status IN ('open', 'disputed', 'partially_paid')
                     AND position.outstanding_amount_paise > 0
                   ORDER BY i.due_date NULLS LAST, i.invoice_number""",
                (organization_id,),
            ).fetchall()
        payment = PaymentContext(
            id=payment_row["id"], customer_id=payment_row["customer_id"],
            amount_paise=payment_row["amount_paise"], currency=payment_row["currency"].strip(),
            transaction_date=payment_row["transaction_date"], transaction_reference=payment_row["transaction_reference"],
            customer_reference=payment_row["customer_reference"], description=payment_row["description"],
        )
        invoices = [InvoiceContext(
            id=row["id"], invoice_number=row["invoice_number"], customer_id=row["customer_id"],
            customer_reference=row["customer_reference"], total_amount_paise=row["total_amount_paise"],
            outstanding_amount_paise=row["outstanding_amount_paise"], currency=row["currency"].strip(),
            issue_date=row["issue_date"], due_date=row["due_date"],
        ) for row in invoice_rows]
        return payment, invoices

    def create_proposed_allocation(
        self, *, organization_id: UUID, payment_id: UUID, invoice_id: UUID,
        amount_paise: int, user_id: UUID,
    ) -> dict[str, object]:
        with self._connection() as connection:
            self._assert_member(connection, organization_id, user_id)
            payment = connection.execute(
                "SELECT id, amount_paise, currency, status FROM public.payments WHERE organization_id = %s AND id = %s FOR UPDATE",
                (organization_id, payment_id),
            ).fetchone()
            if payment is None:
                raise NotFound("Payment was not found in this organization.")
            invoice = connection.execute(
                "SELECT id, total_amount_paise, currency, status FROM public.invoices WHERE organization_id = %s AND id = %s FOR UPDATE",
                (organization_id, invoice_id),
            ).fetchone()
            if invoice is None:
                raise NotFound("Invoice was not found in this organization.")
            try:
                validate_currency_pair(payment["currency"].strip(), invoice["currency"].strip())
            except ValueError as exc:
                raise Conflict(str(exc)) from exc
            if payment["status"] == "reversed" or invoice["status"] == "void":
                raise Conflict("Reversed payments and void invoices cannot be allocated.")
            payment_used = connection.execute(
                "SELECT COALESCE(sum(amount_paise), 0)::bigint AS total FROM public.payment_allocations WHERE organization_id = %s AND payment_id = %s AND status IN ('proposed', 'confirmed')",
                (organization_id, payment_id),
            ).fetchone()["total"]
            invoice_used = connection.execute(
                "SELECT COALESCE(sum(amount_paise), 0)::bigint AS total FROM public.payment_allocations WHERE organization_id = %s AND invoice_id = %s AND status IN ('proposed', 'confirmed')",
                (organization_id, invoice_id),
            ).fetchone()["total"]
            try:
                validate_allocation_amount(amount_paise, payment["amount_paise"] - payment_used, invoice["total_amount_paise"] - invoice_used)
            except ValueError as exc:
                raise Conflict(str(exc)) from exc
            row = connection.execute(
                """INSERT INTO public.payment_allocations (organization_id, payment_id, invoice_id, amount_paise)
                   VALUES (%s, %s, %s, %s)
                   RETURNING id, organization_id, payment_id, invoice_id, amount_paise, status""",
                (organization_id, payment_id, invoice_id, amount_paise),
            ).fetchone()
            self._audit(connection, organization_id=organization_id, actor_user_id=user_id, action="payment_allocation_proposed", entity_type="payment_allocation", entity_id=row["id"], details={"amount_paise": amount_paise})
            return row

    def transition_allocation(
        self, *, organization_id: UUID, allocation_id: UUID, user_id: UUID, transition: str,
    ) -> dict[str, object]:
        with self._connection() as connection:
            self._assert_member(connection, organization_id, user_id)
            reference = connection.execute(
                "SELECT payment_id, invoice_id FROM public.payment_allocations WHERE organization_id = %s AND id = %s",
                (organization_id, allocation_id),
            ).fetchone()
            if reference is None:
                raise NotFound("Payment allocation was not found in this organization.")
            # Match the database trigger's stable lock order: payment first, invoice second.
            payment = connection.execute(
                "SELECT id, amount_paise, status FROM public.payments WHERE organization_id = %s AND id = %s FOR UPDATE",
                (organization_id, reference["payment_id"]),
            ).fetchone()
            invoice = connection.execute(
                "SELECT id, total_amount_paise, status FROM public.invoices WHERE organization_id = %s AND id = %s FOR UPDATE",
                (organization_id, reference["invoice_id"]),
            ).fetchone()
            row = connection.execute(
                """SELECT id, organization_id, payment_id, invoice_id, amount_paise, status
                   FROM public.payment_allocations WHERE organization_id = %s AND id = %s FOR UPDATE""",
                (organization_id, allocation_id),
            ).fetchone()
            if payment is None or invoice is None or row is None or row["payment_id"] != payment["id"] or row["invoice_id"] != invoice["id"]:
                raise Conflict("Allocation parents changed; reload and retry.")
            try:
                new_status = next_allocation_status(row["status"], transition)
            except ValueError as exc:
                raise Conflict(str(exc)) from exc
            updated = connection.execute(
                """UPDATE public.payment_allocations SET status = %s
                   WHERE organization_id = %s AND id = %s
                   RETURNING id, organization_id, payment_id, invoice_id, amount_paise, status""",
                (new_status, organization_id, allocation_id),
            ).fetchone()
            self._refresh_statuses(connection, organization_id, payment, invoice)
            self._audit(connection, organization_id=organization_id, actor_user_id=user_id, action=f"payment_allocation_{new_status}", entity_type="payment_allocation", entity_id=allocation_id, details={"previous_status": row["status"], "amount_paise": row["amount_paise"]})
            return updated

    @staticmethod
    def _refresh_statuses(connection: psycopg.Connection, organization_id: UUID, payment: dict[str, object], invoice: dict[str, object]) -> None:
        confirmed_payment = connection.execute(
            "SELECT COALESCE(sum(amount_paise), 0)::bigint AS total FROM public.payment_allocations WHERE organization_id = %s AND payment_id = %s AND status = 'confirmed'",
            (organization_id, payment["id"]),
        ).fetchone()["total"]
        if payment["status"] != "reversed":
            payment_status = "allocated" if confirmed_payment >= payment["amount_paise"] else "partially_allocated" if confirmed_payment else "unallocated"
            connection.execute("UPDATE public.payments SET status = %s WHERE organization_id = %s AND id = %s", (payment_status, organization_id, payment["id"]))

        confirmed_invoice = connection.execute(
            "SELECT COALESCE(sum(amount_paise), 0)::bigint AS total FROM public.payment_allocations WHERE organization_id = %s AND invoice_id = %s AND status = 'confirmed'",
            (organization_id, invoice["id"]),
        ).fetchone()["total"]
        if invoice["status"] in {"open", "partially_paid", "paid"}:
            invoice_status = "paid" if confirmed_invoice >= invoice["total_amount_paise"] else "partially_paid" if confirmed_invoice else "open"
            connection.execute("UPDATE public.invoices SET status = %s WHERE organization_id = %s AND id = %s", (invoice_status, organization_id, invoice["id"]))

    def get_invoice_balance(self, *, organization_id: UUID, invoice_id: UUID, user_id: UUID) -> dict[str, object]:
        with self._connection() as connection:
            self._assert_member(connection, organization_id, user_id)
            row = connection.execute(
                """SELECT position.invoice_id, position.total_amount_paise, position.recovered_amount_paise,
                          position.outstanding_amount_paise, invoice.currency,
                          COALESCE(sum(allocation.amount_paise) FILTER (WHERE allocation.status = 'proposed'), 0)::bigint AS reserved_amount_paise
                   FROM public.invoice_payment_position AS position
                   JOIN public.invoices AS invoice
                     ON invoice.id = position.invoice_id AND invoice.organization_id = position.organization_id
                   LEFT JOIN public.payment_allocations AS allocation
                     ON allocation.organization_id = position.organization_id AND allocation.invoice_id = position.invoice_id
                   WHERE position.organization_id = %s AND position.invoice_id = %s
                   GROUP BY position.invoice_id, position.total_amount_paise, position.recovered_amount_paise,
                            position.outstanding_amount_paise, invoice.currency""",
                (organization_id, invoice_id),
            ).fetchone()
            if row is None:
                raise NotFound("Invoice was not found in this organization.")
            return {**row, "currency": row["currency"].strip()}
