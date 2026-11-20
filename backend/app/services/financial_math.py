"""Small pure calculations shared by the financial API and tests."""

from collections.abc import Iterable
import re


def sum_confirmed_allocations(amounts_paise: Iterable[int]) -> int:
    amounts = list(amounts_paise)
    if any(not isinstance(amount, int) or amount < 0 for amount in amounts):
        raise ValueError("Allocation amounts must be non-negative integer paise.")
    return sum(amounts)


def calculate_invoice_total(line_amounts_paise: Iterable[int]) -> int:
    """Sum persisted, already-rounded integer-paise line amounts exactly."""
    amounts = list(line_amounts_paise)
    if any(not isinstance(amount, int) or amount < 0 for amount in amounts):
        raise ValueError("Invoice line amounts must be non-negative integer paise.")
    return sum(amounts)


def invoice_outstanding(total_amount_paise: int, confirmed_amounts_paise: Iterable[int]) -> int:
    if not isinstance(total_amount_paise, int) or total_amount_paise < 0:
        raise ValueError("Invoice total must be non-negative integer paise.")
    recovered = sum_confirmed_allocations(confirmed_amounts_paise)
    if recovered > total_amount_paise:
        raise ValueError("Confirmed allocations exceed the invoice total.")
    return total_amount_paise - recovered


def validate_allocation_amount(amount_paise: int, payment_remaining_paise: int, invoice_remaining_paise: int) -> None:
    if not isinstance(amount_paise, int) or amount_paise <= 0:
        raise ValueError("Allocation amount must be positive integer paise.")
    if amount_paise > payment_remaining_paise:
        raise ValueError("Allocation exceeds the payment's remaining amount.")
    if amount_paise > invoice_remaining_paise:
        raise ValueError("Allocation exceeds the invoice's outstanding amount.")


def validate_currency_pair(payment_currency: str, invoice_currency: str) -> None:
    if not re.fullmatch(r"[A-Z]{3}", payment_currency) or not re.fullmatch(r"[A-Z]{3}", invoice_currency):
        raise ValueError("Currencies must be three-letter uppercase codes.")
    if payment_currency != invoice_currency:
        raise ValueError("Payment and invoice currencies must match.")


def next_allocation_status(current: str, action: str) -> str:
    transitions = {
        ("proposed", "confirm"): "confirmed",
        ("proposed", "reject"): "rejected",
        ("proposed", "reverse"): "reversed",
        ("confirmed", "reverse"): "reversed",
    }
    try:
        return transitions[(current, action)]
    except KeyError as exc:
        raise ValueError(f"Cannot {action} an allocation in {current} status.") from exc
