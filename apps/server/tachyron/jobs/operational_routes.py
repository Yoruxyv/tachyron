# Copyright (c) 2026 Hans Valerie
"""Explicit local operations and stateless bounded telemetry polling."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response

from tachyron.execution.diagnostics import DiagnosticSummary, diagnose_snapshot
from tachyron.execution.live import LiveSnapshot, RetainedOperation
from tachyron.jobs.models import ErrorResponse
from tachyron.jobs.operations import OperationRequest
from tachyron.jobs.routes import Manager

router = APIRouter(
    prefix="/api/operations",
    responses={
        status: {"model": ErrorResponse} for status in (403, 404, 409, 422, 503)
    },
)


@router.get("")
def retained_operations(
    manager: Manager, response: Response
) -> tuple[RetainedOperation, ...]:
    """List retained operational snapshots in reverse admission order.\f

    Args:
        manager: Coordinator owning the in-memory snapshot catalog.
        response: HTTP response whose caching is disabled for live observations.

    Returns:
        Bounded headers for attachable runs. Persisted receipts are read locally.
    """
    response.headers["Cache-Control"] = "no-store"
    return manager.retained_operations()


@router.post("", status_code=202)
def start_operation(
    body: OperationRequest, manager: Manager, response: Response
) -> LiveSnapshot:
    """Accept one registered operational workload into the coordinator.\f

    Args:
        body: Validated request body for admission.
        manager: Coordinator injected by the API request dependency.
        response: Response whose transport status or headers are adjusted by the
            handler.

    Returns:
        Bounded operation state and retained worker observations.
    """
    snapshot = manager.submit_operation(body)
    response.headers["Location"] = f"/api/operations/{snapshot.run_id}"
    response.headers["Cache-Control"] = "no-store"
    return snapshot


@router.get("/{run_id}")
def operation_status(
    run_id: UUID,
    manager: Manager,
    response: Response,
    after: Annotated[int | None, Query(ge=0, le=2**63 - 1)] = None,
) -> LiveSnapshot:
    """Read a current snapshot and a bounded suffix after the supplied cursor.\f

    Args:
        run_id: Identifier of the operational run.
        manager: Coordinator injected by the API request dependency.
        response: Response whose transport status or headers are adjusted by the
            handler.
        after: Last observed sequence cursor. None requests the current retained
            view.

    Returns:
        Bounded operation state and retained worker observations.
    """
    response.headers["Cache-Control"] = "no-store"
    return manager.operation(str(run_id), after)


@router.get("/{run_id}/diagnostics")
def operation_diagnostics(
    run_id: UUID, manager: Manager, response: Response
) -> DiagnosticSummary:
    """Return a shareable projection of the currently retained operation.\f

    Args:
        run_id: Identifier of the operational run.
        manager: Coordinator injected by the API request dependency.
        response: Response whose transport status or headers are adjusted by the
            handler.

    Returns:
        Shareable failure and coverage evidence.
    """
    response.headers["Cache-Control"] = "no-store"
    return diagnose_snapshot(manager.operation(str(run_id), None))


@router.post("/{run_id}/cancel", status_code=202)
def cancel_operation(
    run_id: UUID, manager: Manager, response: Response
) -> LiveSnapshot:
    """Request a cooperative stop and return the latest observed state.\f

    Args:
        run_id: Identifier of the operational run.
        manager: Coordinator injected by the API request dependency.
        response: Response whose transport status or headers are adjusted by the
            handler.

    Returns:
        Bounded operation state and retained worker observations.
    """
    response.headers["Cache-Control"] = "no-store"
    return manager.cancel_operation(str(run_id))
