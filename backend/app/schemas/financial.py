"""Typed API contracts for deterministic financial operations."""

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, StrictInt


class ValidationIssue(BaseModel):
    row_number: int | None = None
    code: str
    message: str
    fields: dict[str, str] = Field(default_factory=dict)


class ImportResult(BaseModel):
    import_id: UUID
    file_sha256: str
    imported_count: int
    duplicate_count: int
    debit_count: int
    payment_ids: list[UUID]
    issues: list[ValidationIssue] = Field(default_factory=list)


class TransactionRecord(BaseModel):
    id: UUID
    bank_account_id: UUID
    customer_id: UUID | None
    transaction_reference: str | None
    transaction_date: date
    currency: str
    amount_paise: int
    status: str


class MatchCandidate(BaseModel):
    invoice_id: UUID
    invoice_number: str
    customer_id: UUID
    customer_reference: str | None
    outstanding_amount_paise: int
    suggested_allocation_paise: int
    currency: str
    score: int
    reasons: list[str]
    ambiguous: bool
    requires_human_confirmation: Literal[True] = True


class MatchSuggestions(BaseModel):
    payment_id: UUID
    candidates: list[MatchCandidate]
    message: str


class AllocationRequest(BaseModel):
    organization_id: UUID
    payment_id: UUID
    invoice_id: UUID
    amount_paise: StrictInt = Field(gt=0)


class AllocationTransitionRequest(BaseModel):
    organization_id: UUID


class AllocationRecord(BaseModel):
    id: UUID
    organization_id: UUID
    payment_id: UUID
    invoice_id: UUID
    amount_paise: int
    status: str


class InvoiceBalance(BaseModel):
    invoice_id: UUID
    total_amount_paise: int
    recovered_amount_paise: int
    outstanding_amount_paise: int
    reserved_amount_paise: int
    currency: str
