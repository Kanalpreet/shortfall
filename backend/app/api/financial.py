"""Authenticated, organization-scoped financial endpoints."""

from hashlib import sha256
import logging
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, File, HTTPException, Query, UploadFile, status
from fastapi.responses import JSONResponse
import psycopg
from starlette.concurrency import run_in_threadpool

from app.core.auth import AuthenticatedUser, get_current_user
from app.core.database import load_database_settings
from app.repositories.postgres import (
    Conflict,
    ImportValidationFailure,
    NotFound,
    NotMember,
    PostgresRepository,
    RepositoryError,
)
from app.schemas.financial import (
    AllocationRecord,
    AllocationRequest,
    AllocationTransitionRequest,
    ImportResult,
    InvoiceBalance,
    MatchCandidate,
    MatchSuggestions,
    TransactionRecord,
)
from app.services.bank_csv import parse_bank_csv
from app.services.matching import score_candidates


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/financial", tags=["financial"])
MAX_CSV_BYTES = 5 * 1024 * 1024


def get_repository() -> PostgresRepository:
    settings = load_database_settings()
    if not settings.database_url:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Financial database is not configured.")
    return PostgresRepository(settings.database_url)


@router.post("/imports/bank-csv", response_model=ImportResult)
async def import_bank_csv(
    organization_id: UUID,
    bank_account_id: UUID,
    file: UploadFile = File(...),
    user: AuthenticatedUser = Depends(get_current_user),
    repository: PostgresRepository = Depends(get_repository),
) -> ImportResult:
    content = await file.read(MAX_CSV_BYTES + 1)
    if len(content) > MAX_CSV_BYTES:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="CSV file exceeds the 5 MiB limit.")
    file_hash = sha256(content).hexdigest()
    account_currency = await run_in_threadpool(
        repository.get_bank_account_currency,
        organization_id=organization_id,
        bank_account_id=bank_account_id,
        user_id=user.id,
    )
    parsed = parse_bank_csv(content, default_currency=account_currency)
    if parsed.issues:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={"detail": [issue.model_dump(mode="json") for issue in parsed.issues]},
        )  # type: ignore[return-value]
    try:
        result = await run_in_threadpool(
            repository.import_bank_transactions,
            organization_id=organization_id,
            bank_account_id=bank_account_id,
            user_id=user.id,
            file_sha256=file_hash,
            transactions=parsed.transactions,
            duplicates=parsed.duplicates,
        )
    except ImportValidationFailure as exc:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={"detail": [issue.model_dump(mode="json") for issue in exc.issues]},
        )  # type: ignore[return-value]
    return ImportResult(**result)


@router.get("/transactions", response_model=list[TransactionRecord])
def list_transactions(
    organization_id: UUID,
    limit: int = Query(default=100, ge=1, le=500),
    user: AuthenticatedUser = Depends(get_current_user),
    repository: PostgresRepository = Depends(get_repository),
) -> list[dict[str, object]]:
    return repository.list_transactions(organization_id=organization_id, user_id=user.id, limit=limit)


@router.get("/transactions/{payment_id}/matches", response_model=MatchSuggestions)
def suggest_matches(
    payment_id: UUID,
    organization_id: UUID,
    user: AuthenticatedUser = Depends(get_current_user),
    repository: PostgresRepository = Depends(get_repository),
) -> MatchSuggestions:
    payment, invoices = repository.get_match_context(organization_id=organization_id, payment_id=payment_id, user_id=user.id)
    candidates = score_candidates(payment, invoices)
    return MatchSuggestions(
        payment_id=payment.id,
        candidates=[MatchCandidate(
            invoice_id=candidate.invoice.id,
            invoice_number=candidate.invoice.invoice_number,
            customer_id=candidate.invoice.customer_id,
            customer_reference=candidate.invoice.customer_reference,
            outstanding_amount_paise=candidate.invoice.outstanding_amount_paise,
            suggested_allocation_paise=candidate.suggested_allocation_paise,
            currency=candidate.invoice.currency,
            score=candidate.score,
            reasons=list(candidate.reasons),
            ambiguous=candidate.ambiguous,
        ) for candidate in candidates],
        message="Suggestions are advisory. Every allocation requires an explicit human proposal and confirmation.",
    )


@router.post("/allocations", response_model=AllocationRecord, status_code=status.HTTP_201_CREATED)
def propose_allocation(
    body: AllocationRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    repository: PostgresRepository = Depends(get_repository),
) -> dict[str, object]:
    return repository.create_proposed_allocation(
        organization_id=body.organization_id,
        payment_id=body.payment_id,
        invoice_id=body.invoice_id,
        amount_paise=body.amount_paise,
        user_id=user.id,
    )


def _transition(
    allocation_id: UUID,
    body: AllocationTransitionRequest,
    transition: str,
    user: AuthenticatedUser,
    repository: PostgresRepository,
) -> dict[str, object]:
    return repository.transition_allocation(
        organization_id=body.organization_id,
        allocation_id=allocation_id,
        user_id=user.id,
        transition=transition,
    )


@router.post("/allocations/{allocation_id}/confirm", response_model=AllocationRecord)
def confirm_allocation(
    allocation_id: UUID,
    body: AllocationTransitionRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    repository: PostgresRepository = Depends(get_repository),
) -> dict[str, object]:
    return _transition(allocation_id, body, "confirm", user, repository)


@router.post("/allocations/{allocation_id}/reject", response_model=AllocationRecord)
def reject_allocation(
    allocation_id: UUID,
    body: AllocationTransitionRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    repository: PostgresRepository = Depends(get_repository),
) -> dict[str, object]:
    return _transition(allocation_id, body, "reject", user, repository)


@router.post("/allocations/{allocation_id}/reverse", response_model=AllocationRecord)
def reverse_allocation(
    allocation_id: UUID,
    body: AllocationTransitionRequest,
    user: AuthenticatedUser = Depends(get_current_user),
    repository: PostgresRepository = Depends(get_repository),
) -> dict[str, object]:
    return _transition(allocation_id, body, "reverse", user, repository)


@router.get("/invoices/{invoice_id}/outstanding", response_model=InvoiceBalance)
def invoice_outstanding(
    invoice_id: UUID,
    organization_id: UUID,
    user: AuthenticatedUser = Depends(get_current_user),
    repository: PostgresRepository = Depends(get_repository),
) -> dict[str, object]:
    return repository.get_invoice_balance(organization_id=organization_id, invoice_id=invoice_id, user_id=user.id)


def install_error_handlers(app: FastAPI) -> None:
    """Install generic, non-sensitive persistence error responses."""

    @app.exception_handler(NotMember)
    async def not_member_handler(_request: object, exc: NotMember) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": str(exc)})

    @app.exception_handler(NotFound)
    async def not_found_handler(_request: object, exc: NotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(Conflict)
    async def conflict_handler(_request: object, exc: Conflict) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(psycopg.IntegrityError)
    async def integrity_handler(_request: object, _exc: psycopg.IntegrityError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": "Database constraints rejected the requested financial operation."})

    @app.exception_handler(psycopg.OperationalError)
    async def operational_handler(_request: object, exc: psycopg.OperationalError) -> JSONResponse:
        logger.exception("Financial database operation failed", exc_info=exc)
        return JSONResponse(status_code=503, content={"detail": "Financial database is temporarily unavailable."})

    @app.exception_handler(RepositoryError)
    async def repository_handler(_request: object, exc: RepositoryError) -> JSONResponse:
        logger.exception("Financial repository error", exc_info=exc)
        return JSONResponse(status_code=500, content={"detail": "Financial operation failed."})

