"""Deterministic parser for imported bank statement CSV rows."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import StringIO
import re

from app.schemas.financial import ValidationIssue


@dataclass(frozen=True)
class BankTransaction:
    row_number: int
    transaction_date: date
    reference: str
    amount_paise: int
    direction: str
    currency: str
    description: str | None
    customer_reference: str | None
    source_fields: dict[str, str | None]
    raw_fields: dict[str, str | None]


@dataclass(frozen=True)
class DuplicateRow:
    row_number: int
    first_row_number: int
    reference: str
    transaction: BankTransaction


@dataclass
class ParsedStatement:
    transactions: list[BankTransaction] = field(default_factory=list)
    duplicates: list[DuplicateRow] = field(default_factory=list)
    issues: list[ValidationIssue] = field(default_factory=list)


_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "transaction_date": ("transaction date", "date", "txn date", "value date", "posting date"),
    "reference": ("reference", "utr", "utr number", "transaction id", "bank reference", "ref no", "cheque utr"),
    "debit": ("debit", "withdrawal", "withdrawal amt", "debit amount"),
    "credit": ("credit", "deposit", "deposit amt", "credit amount"),
    "amount": ("amount", "txn amount", "transaction amount"),
    "direction": ("direction", "dr cr", "type", "transaction type"),
    "currency": ("currency", "curr"),
    "description": ("description", "narration", "remarks", "particulars"),
    "customer_reference": ("customer reference", "customer code", "customer id", "party code"),
}
_HEADER_LOOKUP = {
    re.sub(r"[^a-z0-9]+", " ", alias.lower()).strip(): canonical
    for canonical, aliases in _HEADER_ALIASES.items()
    for alias in (canonical, *aliases)
}
_INDIAN_GROUPING = re.compile(r"^(?:\d+|\d{1,2}(?:,\d{2})*,\d{3}|\d{1,3}(?:,\d{3})+)(?:\.\d{1,2})?$")
_DIRECTION_MAP = {
    "credit": "credit", "cr": "credit", "deposit": "credit", "inward": "credit",
    "debit": "debit", "dr": "debit", "withdrawal": "debit", "outward": "debit",
}


def _parse_date(value: str) -> date:
    candidate = value.strip()
    for date_format in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d-%b-%Y", "%d-%b-%y"):
        try:
            return datetime.strptime(candidate, date_format).date()
        except ValueError:
            pass
    raise ValueError("Use YYYY-MM-DD, DD/MM/YYYY, DD-MM-YYYY or DD-MMM-YYYY.")


def _parse_amount(value: str, *, allow_blank: bool = False) -> int:
    candidate = value.strip().replace("₹", "").replace("INR", "").strip()
    if not candidate and allow_blank:
        return 0
    if not candidate or not _INDIAN_GROUPING.fullmatch(candidate):
        raise ValueError("Enter a non-negative amount with at most two decimal places.")
    try:
        decimal_amount = Decimal(candidate.replace(",", ""))
    except InvalidOperation as exc:
        raise ValueError("Enter a valid monetary amount.") from exc
    if not decimal_amount.is_finite() or decimal_amount < 0:
        raise ValueError("Transaction amounts cannot be negative or non-finite.")
    paise = decimal_amount * 100
    if paise != paise.to_integral_value():
        raise ValueError("Amounts with fractions smaller than one paisa are not supported.")
    return int(paise)


def _canonicalize_headers(fieldnames: list[str | None]) -> tuple[dict[str, str], list[ValidationIssue]]:
    headers: dict[str, str] = {}
    issues: list[ValidationIssue] = []
    for original in fieldnames:
        if original is None:
            continue
        normalized = re.sub(r"[^a-z0-9]+", " ", original.strip().lower()).strip()
        canonical = _HEADER_LOOKUP.get(normalized)
        if canonical is None:
            continue
        if canonical in headers:
            issues.append(ValidationIssue(code="duplicate_header", message=f"Multiple columns map to {canonical}.", fields={"header": original}))
        else:
            headers[canonical] = original
    return headers, issues


def parse_bank_csv(content: bytes, *, default_currency: str = "INR") -> ParsedStatement:
    """Parse all rows without doing I/O; all money values returned are integer paise."""
    result = ParsedStatement()
    if not re.fullmatch(r"[A-Z]{3}", default_currency):
        result.issues.append(ValidationIssue(code="invalid_default_currency", message="Bank account currency must be a three-letter uppercase code."))
        return result
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        result.issues.append(ValidationIssue(code="invalid_encoding", message="CSV must use UTF-8 encoding."))
        return result
    try:
        reader = csv.DictReader(StringIO(text, newline=""), strict=True)
        if not reader.fieldnames:
            result.issues.append(ValidationIssue(code="missing_header", message="CSV must include a header row."))
            return result
        headers, header_issues = _canonicalize_headers(reader.fieldnames)
        result.issues.extend(header_issues)
        required = {"transaction_date", "reference"}
        if not ("debit" in headers or "credit" in headers):
            required.update({"amount", "direction"})
        elif not {"debit", "credit"} <= headers.keys():
            result.issues.append(ValidationIssue(code="incomplete_amount_columns", message="Provide both debit and credit columns, or an amount and direction column."))
        missing_headers = sorted(required - headers.keys())
        if missing_headers:
            result.issues.append(ValidationIssue(code="missing_columns", message="Required CSV columns are missing.", fields={"columns": ", ".join(missing_headers)}))
        if result.issues:
            return result

        first_by_reference: dict[str, BankTransaction] = {}
        for raw_row in reader:
            row_number = reader.line_num
            if None in raw_row:
                result.issues.append(ValidationIssue(row_number=row_number, code="extra_columns", message="Row has more values than the header."))
                continue
            raw_fields = {str(key): (value.strip() if value is not None else None) for key, value in raw_row.items()}
            if not any(value and value.strip() for value in raw_row.values() if value is not None):
                continue
            values = {canonical: (raw_row.get(original) or "").strip() for canonical, original in headers.items()}
            row_issues: list[ValidationIssue] = []
            reference = values.get("reference", "").strip()
            if not reference:
                row_issues.append(ValidationIssue(row_number=row_number, code="missing_reference", message="Bank transaction reference is required.", fields={"reference": ""}))
            try:
                transaction_date = _parse_date(values.get("transaction_date", ""))
            except ValueError as exc:
                row_issues.append(ValidationIssue(row_number=row_number, code="invalid_date", message=str(exc), fields={"transaction_date": values.get("transaction_date", "")}))
                transaction_date = date.min

            direction = ""
            amount_paise = 0
            try:
                if "debit" in headers and "credit" in headers:
                    debit = _parse_amount(values.get("debit", ""), allow_blank=True)
                    credit = _parse_amount(values.get("credit", ""), allow_blank=True)
                    if debit > 0 and credit > 0:
                        raise ValueError("A row cannot contain both debit and credit amounts.")
                    if debit == 0 and credit == 0:
                        raise ValueError("Enter a positive debit or credit amount.")
                    direction, amount_paise = ("debit", debit) if debit else ("credit", credit)
                else:
                    amount_paise = _parse_amount(values.get("amount", ""))
                    direction_value = values.get("direction", "").lower().strip()
                    direction = _DIRECTION_MAP.get(direction_value, "")
                    if not direction:
                        raise ValueError("Direction must be debit/DR or credit/CR.")
                    if amount_paise == 0:
                        raise ValueError("Transaction amount must be greater than zero.")
                explicit_direction = values.get("direction")
                if explicit_direction:
                    normalized_direction = _DIRECTION_MAP.get(explicit_direction.lower().strip())
                    if normalized_direction != direction:
                        raise ValueError("Direction conflicts with the debit/credit columns.")
            except ValueError as exc:
                row_issues.append(ValidationIssue(row_number=row_number, code="invalid_amount_or_direction", message=str(exc), fields={"debit": values.get("debit", ""), "credit": values.get("credit", ""), "amount": values.get("amount", ""), "direction": values.get("direction", "")}))

            currency = values.get("currency", default_currency).upper().strip()
            if not re.fullmatch(r"[A-Z]{3}", currency):
                row_issues.append(ValidationIssue(row_number=row_number, code="invalid_currency", message="Currency must be a three-letter code.", fields={"currency": values.get("currency", "")}))
            if row_issues:
                result.issues.extend(row_issues)
                continue

            source_fields = {
                "customer_reference": values.get("customer_reference") or None,
                "description": values.get("description") or None,
            }
            transaction = BankTransaction(
                row_number=row_number,
                transaction_date=transaction_date,
                reference=reference,
                amount_paise=amount_paise,
                direction=direction,
                currency=currency,
                description=source_fields["description"],
                customer_reference=source_fields["customer_reference"],
                source_fields=source_fields,
                raw_fields=raw_fields,
            )
            prior = first_by_reference.get(reference)
            if prior is not None:
                if (prior.transaction_date, prior.amount_paise, prior.direction, prior.currency) != (transaction.transaction_date, transaction.amount_paise, transaction.direction, transaction.currency):
                    result.issues.append(ValidationIssue(row_number=row_number, code="conflicting_duplicate_reference", message="Bank reference is repeated with different transaction data.", fields={"reference": reference}))
                else:
                    result.duplicates.append(DuplicateRow(row_number, prior.row_number, reference, transaction))
                continue
            first_by_reference[reference] = transaction
            result.transactions.append(transaction)
    except csv.Error as exc:
        result.issues.append(ValidationIssue(row_number=getattr(reader, "line_num", None), code="malformed_csv", message=f"Malformed CSV: {exc}"))
    return result
