"""Explainable, deterministic payment-to-invoice candidate scoring."""

from dataclasses import dataclass
from datetime import date
import re
from uuid import UUID


@dataclass(frozen=True)
class PaymentContext:
    id: UUID
    customer_id: UUID | None
    amount_paise: int
    currency: str
    transaction_date: date
    transaction_reference: str | None
    customer_reference: str | None
    description: str | None


@dataclass(frozen=True)
class InvoiceContext:
    id: UUID
    invoice_number: str
    customer_id: UUID
    customer_reference: str | None
    total_amount_paise: int
    outstanding_amount_paise: int
    currency: str
    issue_date: date | None
    due_date: date | None


@dataclass(frozen=True)
class Candidate:
    invoice: InvoiceContext
    score: int
    reasons: tuple[str, ...]
    suggested_allocation_paise: int
    ambiguous: bool = False


def _contains_reference(text: str | None, reference: str) -> bool:
    if not text or not reference:
        return False
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(reference)}(?![A-Za-z0-9])", text, re.IGNORECASE) is not None


def score_candidates(payment: PaymentContext, invoices: list[InvoiceContext]) -> list[Candidate]:
    """Score only deterministic identifiers and financial evidence; names are not inputs."""
    candidates: list[Candidate] = []
    for invoice in invoices:
        if invoice.currency != payment.currency or invoice.outstanding_amount_paise <= 0:
            continue
        reference_match = _contains_reference(payment.transaction_reference, invoice.invoice_number) or _contains_reference(payment.description, invoice.invoice_number)
        customer_id_match = payment.customer_id is not None and payment.customer_id == invoice.customer_id
        external_reference_match = (
            payment.customer_reference is not None
            and invoice.customer_reference is not None
            and payment.customer_reference.casefold() == invoice.customer_reference.casefold()
        )
        # A customer name is deliberately unavailable to this scorer. Require
        # either exact customer identity or an explicit invoice reference.
        if not (reference_match or customer_id_match or external_reference_match):
            continue

        score = 0
        reasons: list[str] = []
        if customer_id_match:
            score += 40
            reasons.append("Payment is linked to the same customer record.")
        if external_reference_match:
            score += 35
            reasons.append("Bank row customer reference exactly matches the customer external reference.")
        if reference_match:
            score += 35
            reasons.append("Invoice number appears in the bank reference or transaction description.")
        if payment.amount_paise == invoice.outstanding_amount_paise:
            score += 25
            reasons.append("Transaction amount exactly equals the invoice outstanding balance.")
        elif payment.amount_paise < invoice.outstanding_amount_paise:
            score += 18
            reasons.append("Transaction can be applied as a partial payment without exceeding the balance.")
        else:
            score += 5
            reasons.append("Transaction exceeds this invoice balance; only the outstanding portion is suggested.")
        relevant_date = invoice.due_date or invoice.issue_date
        if relevant_date is not None:
            days = abs((payment.transaction_date - relevant_date).days)
            if days <= 7:
                score += 15
                reasons.append("Transaction date is within 7 days of the invoice due/issue date.")
            elif days <= 30:
                score += 8
                reasons.append("Transaction date is within 30 days of the invoice due/issue date.")

        candidates.append(Candidate(
            invoice=invoice,
            score=min(score, 100),
            reasons=tuple(reasons),
            suggested_allocation_paise=min(payment.amount_paise, invoice.outstanding_amount_paise),
        ))

    candidates.sort(key=lambda candidate: (-candidate.score, candidate.invoice.invoice_number, str(candidate.invoice.id)))
    if candidates:
        top_score = candidates[0].score
        top_count = sum(candidate.score == top_score for candidate in candidates)
        candidates = [
            Candidate(
                invoice=candidate.invoice,
                score=candidate.score,
                reasons=candidate.reasons,
                suggested_allocation_paise=candidate.suggested_allocation_paise,
                ambiguous=top_count > 1 and candidate.score == top_score or candidate.score < 50,
            )
            for candidate in candidates
        ]
    return candidates
