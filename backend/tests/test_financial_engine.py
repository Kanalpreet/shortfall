from datetime import date
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from app.repositories.postgres import NotMember, PostgresRepository
from app.services.bank_csv import parse_bank_csv
from app.services.financial_math import (
    calculate_invoice_total,
    invoice_outstanding,
    next_allocation_status,
    sum_confirmed_allocations,
    validate_allocation_amount,
    validate_currency_pair,
)
from app.services.matching import InvoiceContext, PaymentContext, score_candidates


FIXTURES = Path(__file__).parent / "fixtures"


def test_indian_bank_csv_parses_credit_debit_and_paise() -> None:
    parsed = parse_bank_csv((FIXTURES / "indian_bank_statement.csv").read_bytes())

    assert parsed.issues == []
    assert [row.amount_paise for row in parsed.transactions] == [1_234_567, 123_450, 12_345_678]
    assert [row.direction for row in parsed.transactions] == ["credit", "debit", "credit"]
    assert parsed.transactions[0].transaction_date == date(2026, 1, 15)
    assert parsed.transactions[0].reference == "SBIN126015000001"
    assert parsed.transactions[0].customer_reference == "CUST-001"
    assert parsed.transactions[0].raw_fields["UTR Number"] == "SBIN126015000001"


@pytest.mark.parametrize(
    ("csv_text", "expected_code"),
    [
        ("date,reference,amount,direction,currency\n31/02/2026,UTR1,10.00,CR,INR\n", "invalid_date"),
        ("date,reference,debit,credit,currency\n01/02/2026,,0,10.00,INR\n", "missing_reference"),
        ("date,reference,debit,credit,currency\n01/02/2026,UTR1,2.00,10.00,INR\n", "invalid_amount_or_direction"),
        ("date,reference,amount,direction,currency\n01/02/2026,UTR1,-10.00,CR,INR\n", "invalid_amount_or_direction"),
        ("date,reference,amount,direction,currency\n01/02/2026,UTR1,1.001,CR,INR\n", "invalid_amount_or_direction"),
        ("date,reference,amount,direction,currency\n01/02/2026,UTR1,10.00,CR,IN\n", "invalid_currency"),
    ],
)
def test_invalid_csv_rows_return_structured_row_errors(csv_text: str, expected_code: str) -> None:
    parsed = parse_bank_csv(csv_text.encode())
    assert expected_code in {issue.code for issue in parsed.issues}
    assert all(issue.row_number == 2 for issue in parsed.issues)


def test_csv_duplicate_references_are_deduplicated_or_rejected_when_conflicting() -> None:
    same = b"date,reference,amount,direction,currency\n01/02/2026,UTR1,10.00,CR,INR\n01/02/2026,UTR1,10.00,CR,INR\n"
    parsed = parse_bank_csv(same)
    assert len(parsed.transactions) == 1
    assert len(parsed.duplicates) == 1
    assert parsed.duplicates[0].row_number == 3

    conflict = b"date,reference,amount,direction,currency\n01/02/2026,UTR1,10.00,CR,INR\n02/02/2026,UTR1,11.00,CR,INR\n"
    conflicted = parse_bank_csv(conflict)
    assert "conflicting_duplicate_reference" in {issue.code for issue in conflicted.issues}


def test_csv_rejects_invalid_encoding_and_missing_required_columns() -> None:
    assert parse_bank_csv(b"\xff").issues[0].code == "invalid_encoding"
    missing = parse_bank_csv(b"date,amount\n01/01/2026,10.00\n")
    assert "missing_columns" in {issue.code for issue in missing.issues}


def test_integer_paise_calculations_support_multiple_partial_allocations() -> None:
    assert calculate_invoice_total([50_001, 99_999]) == 150_000
    assert sum_confirmed_allocations([25_000, 35_000, 40_000]) == 100_000
    assert invoice_outstanding(150_000, [25_000, 35_000]) == 90_000
    # One payment may be split across invoices; multiple payment amounts may
    # contribute to the same invoice's recovered total.
    assert sum_confirmed_allocations([60_000, 40_000]) == 100_000
    assert sum_confirmed_allocations([30_000, 20_000]) == 50_000
    validate_allocation_amount(25_000, 100_000, 125_000)
    with pytest.raises(ValueError, match="payment's remaining amount"):
        validate_allocation_amount(100_001, 100_000, 150_000)
    with pytest.raises(ValueError, match="invoice's outstanding amount"):
        validate_allocation_amount(125_001, 200_000, 125_000)
    with pytest.raises(ValueError, match="integer paise"):
        calculate_invoice_total([10, 2.5])  # type: ignore[list-item]


def test_allocation_transition_rules_cover_rejection_and_reversal() -> None:
    assert next_allocation_status("proposed", "confirm") == "confirmed"
    assert next_allocation_status("proposed", "reject") == "rejected"
    assert next_allocation_status("proposed", "reverse") == "reversed"
    assert next_allocation_status("confirmed", "reverse") == "reversed"
    with pytest.raises(ValueError, match="Cannot confirm"):
        next_allocation_status("rejected", "confirm")


def test_currency_validation_rejects_mismatch_and_invalid_codes() -> None:
    validate_currency_pair("INR", "INR")
    with pytest.raises(ValueError, match="must match"):
        validate_currency_pair("INR", "USD")
    with pytest.raises(ValueError, match="three-letter"):
        validate_currency_pair("inr", "INR")


def test_match_candidates_are_explainable_and_never_use_names_alone() -> None:
    customer_id = uuid4()
    payment = PaymentContext(
        id=uuid4(), customer_id=customer_id, amount_paise=40_000, currency="INR",
        transaction_date=date(2026, 2, 3), transaction_reference="NEFT-UTR-77",
        customer_reference="C-77", description="Invoice INV-77 part payment",
    )
    matching = InvoiceContext(
        id=uuid4(), invoice_number="INV-77", customer_id=customer_id,
        customer_reference="C-77", total_amount_paise=100_000,
        outstanding_amount_paise=100_000, currency="INR",
        issue_date=date(2026, 1, 2), due_date=date(2026, 2, 1),
    )
    wrong_currency = InvoiceContext(
        id=uuid4(), invoice_number="INV-77", customer_id=customer_id,
        customer_reference="C-77", total_amount_paise=100_000,
        outstanding_amount_paise=100_000, currency="USD",
        issue_date=date(2026, 1, 2), due_date=date(2026, 2, 1),
    )
    candidates = score_candidates(payment, [matching, wrong_currency])
    assert len(candidates) == 1
    assert candidates[0].invoice.id == matching.id
    assert candidates[0].suggested_allocation_paise == 40_000
    assert any("customer" in reason.lower() for reason in candidates[0].reasons)

    no_identity_payment = PaymentContext(
        id=uuid4(), customer_id=None, amount_paise=100_000, currency="INR",
        transaction_date=date(2026, 2, 1), transaction_reference="UTR-X",
        customer_reference=None, description="Customer name ACME LTD",
    )
    unrelated_invoice = InvoiceContext(
        id=uuid4(), invoice_number="INV-X", customer_id=uuid4(),
        customer_reference=None, total_amount_paise=100_000,
        outstanding_amount_paise=100_000, currency="INR",
        issue_date=date(2026, 1, 1), due_date=date(2026, 2, 1),
    )
    assert score_candidates(no_identity_payment, [unrelated_invoice]) == []


def test_tied_matching_candidates_are_flagged_ambiguous() -> None:
    customer_id = uuid4()
    payment = PaymentContext(uuid4(), customer_id, 1000, "INR", date(2026, 1, 2), "UTR", None, None)
    invoices = [
        InvoiceContext(uuid4(), f"INV-{index}", customer_id, None, 1000, 1000, "INR", None, None)
        for index in range(2)
    ]
    candidates = score_candidates(payment, invoices)
    assert len(candidates) == 2
    assert all(candidate.ambiguous for candidate in candidates)


def test_repository_checks_membership_and_uses_payment_then_invoice_lock_order() -> None:
    class EmptyConnection:
        def __init__(self) -> None:
            self.sql = ""
            self.params: tuple[object, ...] = ()

        def execute(self, sql: str, params: tuple[object, ...]) -> "EmptyConnection":
            self.sql, self.params = sql, params
            return self

        def fetchone(self) -> None:
            return None

    connection = EmptyConnection()
    organization_id, user_id = uuid4(), uuid4()
    with pytest.raises(NotMember):
        PostgresRepository._assert_member(connection, organization_id, user_id)  # type: ignore[arg-type]
    assert "organization_id = %s AND user_id = %s AND status = 'active'" in connection.sql
    assert connection.params == (organization_id, user_id)

    repository_source = Path(__file__).parents[1] / "app" / "repositories" / "postgres.py"
    source = repository_source.read_text(encoding="utf-8")
    create_body = source.split("def create_proposed_allocation(", 1)[1].split("def transition_allocation(", 1)[0]
    assert create_body.index("FROM public.payments") < create_body.index("FROM public.invoices")
    assert "FOR UPDATE" in create_body
    transition_body = source.split("def transition_allocation(", 1)[1].split("def _refresh_statuses", 1)[0]
    lock_sequence = transition_body.split("# Match the database trigger's stable lock order", 1)[1]
    assert lock_sequence.index("FROM public.payments") < lock_sequence.index("FROM public.invoices") < lock_sequence.index("FROM public.payment_allocations")
    assert transition_body.count("FOR UPDATE") >= 3


def test_import_idempotency_uses_existing_payment_reference_constraint_and_audits_source() -> None:
    repository_source = Path(__file__).parents[1] / "app" / "repositories" / "postgres.py"
    source = repository_source.read_text(encoding="utf-8")
    assert "ON CONFLICT (organization_id, transaction_reference)" in source
    assert "WHERE transaction_reference IS NOT NULL DO NOTHING" in source
    assert '"original_row": transaction.raw_fields' in source
    assert '"file_sha256": file_sha256' in source
    migration = (Path(__file__).parents[1] / "migrations" / "001_core.sql").read_text(encoding="utf-8")
    assert "CREATE UNIQUE INDEX payments_org_transaction_ref_idx" in migration
