# Copyright (c) 2026 Hans Valerie
"""Local versioned HTTP boundary for the opt-in distributed preview."""

from hashlib import sha256
from importlib import import_module
from pathlib import Path
from re import fullmatch
from secrets import compare_digest
from time import monotonic
from typing import TYPE_CHECKING, Annotated, Protocol, cast
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError

from tachyron.distributed.cassandra_diagnostics import cassandra_view
from tachyron.distributed.contracts import (
    HISTORY_PAGE_LIMIT,
    PublishRequest,
    RetentionError,
)
from tachyron.distributed.dashboard_grant import read_operator_token
from tachyron.distributed.matched_performance import performance_view, read_study
from tachyron.distributed.resources import node_resources
from tachyron.distributed.topology import topology_view
from tachyron.processing import ProcessingError

if TYPE_CHECKING:
    from tachyron.distributed.runtime import Preview

router = APIRouter(prefix="/api/distributed/v1")
_HEADERS = {"Cache-Control": "no-store"}
_STALE_SECONDS = 12


class _PreviewType(Protocol):
    def from_file(self, path: Path) -> "Preview": ...


def load_preview(path: Path) -> "Preview":
    """Load the optional Linux dependencies only when explicitly configured."""
    runtime = import_module("tachyron.distributed.runtime")
    return cast("_PreviewType", runtime.Preview).from_file(path)


def _running_preview(request: Request) -> "Preview":
    preview = cast("Preview | None", getattr(request.state, "distributed", None))
    if preview is None:
        raise HTTPException(404, "distributed_disabled")
    return preview


_MANAGED_HOST = "127.0.0.1:8000"
_MANAGED_ORIGIN = "http://" + _MANAGED_HOST


def _managed_request(request: Request, *, require_origin: bool = False) -> bool:
    origin = request.headers.get("origin")
    return (
        request.headers.get("host") == _MANAGED_HOST
        and (origin == _MANAGED_ORIGIN or (origin is None and not require_origin))
        and request.headers.get("sec-fetch-site") in {None, "same-origin"}
    )


def _current_operator(preview: "Preview") -> bytes | None:
    try:
        token = read_operator_token(preview.config.operator_token_file)
    except (OSError, ValueError):
        token = b""
    if token and compare_digest(sha256(token).digest(), preview.operator_key):
        return token
    preview.dashboard_grant.session.revoke()
    return None


def _preview(
    request: Request, *, onboarding_hint: bool = False, managed: bool = True
) -> "Preview":
    preview = _running_preview(request)
    supplied = request.headers.getlist("authorization")
    authorized = len(supplied) == 1 and (
        preview.authorized(supplied[0])
        or (
            managed
            and _managed_request(
                request, require_origin=request.method not in {"GET", "HEAD"}
            )
            and preview.dashboard_grant.session.authorized(supplied[0])
            and _current_operator(preview) is not None
        )
    )
    if not authorized:
        headers = {**_HEADERS, "WWW-Authenticate": "Bearer"}
        if onboarding_hint and not supplied:
            headers["X-Tachyron-Deployment-Mode"] = preview.config.mode
        raise HTTPException(401, "distributed_operator_required", headers=headers)
    return preview


def _dashboard_target(preview: "Preview") -> str:
    identity = preview.obs.deployment_id
    if identity is None:
        raise HTTPException(409, "deployment_identity_unavailable", headers=_HEADERS)
    return sha256(
        f"{preview.config.mode}:{identity}:{preview.obs.boot}".encode()
    ).hexdigest()


@router.get("/dashboard-grant")
def dashboard_target(request: Request) -> JSONResponse:
    """Expose only the current target challenge for the launcher's gateway check."""
    return JSONResponse(
        {"target": _dashboard_target(_running_preview(request))}, headers=_HEADERS
    )


@router.post("/dashboard-grant")
def issue_dashboard_grant(request: Request) -> JSONResponse:
    """Issue a single-use handoff only for the authenticated, verified target."""
    preview = _preview(request, managed=False)
    if request.headers.getlist("x-tachyron-dashboard-target") != [
        _dashboard_target(preview)
    ]:
        raise HTTPException(409, "dashboard_target_changed", headers=_HEADERS)
    return JSONResponse({"grant": preview.dashboard_grant.issue()}, headers=_HEADERS)


@router.post("/dashboard-grant/redeem")
def redeem_dashboard_grant(request: Request) -> JSONResponse:
    """Exchange a live grant for managed access or legacy in-memory access."""
    preview = _running_preview(request)
    if request.headers.get("origin") != "http://" + request.headers["host"]:
        raise HTTPException(403, "request_forbidden", headers=_HEADERS)
    keys = request.headers.getlist("x-tachyron-session-key")
    key = None
    if keys:
        if not _managed_request(request, require_origin=True):
            raise HTTPException(403, "request_forbidden", headers=_HEADERS)
        if len(keys) != 1 or not fullmatch("[0-9a-f]{64}", keys[0]):
            raise HTTPException(400, "invalid_session_key", headers=_HEADERS)
        key = bytes.fromhex(keys[0])
    supplied = request.headers.getlist("authorization")
    if len(supplied) != 1 or not preview.dashboard_grant.consume(supplied[0]):
        raise HTTPException(401, "dashboard_grant_refused", headers=_HEADERS)
    token = _current_operator(preview)
    if token is None:
        raise HTTPException(401, "dashboard_grant_refused", headers=_HEADERS)
    if key is not None:
        identifier, access = preview.dashboard_grant.session.start(key)
        return JSONResponse({"token": access, "session": identifier}, headers=_HEADERS)
    preview.dashboard_grant.session.revoke()
    return JSONResponse({"token": token.decode("ascii")}, headers=_HEADERS)


def _session_request(request: Request) -> tuple["Preview", str]:
    if not _managed_request(request, require_origin=True):
        raise HTTPException(403, "request_forbidden", headers=_HEADERS)
    preview = _running_preview(request)
    identifiers = request.headers.getlist("x-tachyron-session")
    if (
        len(identifiers) != 1
        or not fullmatch("[0-9a-f]{32}", identifiers[0])
        or _current_operator(preview) is None
    ):
        raise HTTPException(401, "dashboard_session_refused", headers=_HEADERS)
    return preview, identifiers[0]


@router.post("/dashboard-session/challenge")
def dashboard_session_challenge(request: Request) -> JSONResponse:
    """Begin a one-time restoration exchange for an existing browser session."""
    preview, identifier = _session_request(request)
    nonce = preview.dashboard_grant.session.challenge(identifier)
    if nonce is None:
        raise HTTPException(401, "dashboard_session_refused", headers=_HEADERS)
    return JSONResponse({"nonce": nonce}, headers=_HEADERS)


@router.post("/dashboard-session/restore")
def dashboard_session_restore(request: Request) -> JSONResponse:
    """Replace the page credential only after proof of browser-key possession."""
    preview, identifier = _session_request(request)
    proofs = request.headers.getlist("x-tachyron-session-proof")
    if len(proofs) != 1 or not fullmatch("[0-9a-f]{64}", proofs[0]):
        raise HTTPException(401, "dashboard_session_refused", headers=_HEADERS)
    access = preview.dashboard_grant.session.restore(
        identifier, bytes.fromhex(proofs[0])
    )
    if access is None:
        raise HTTPException(401, "dashboard_session_refused", headers=_HEADERS)
    return JSONResponse({"token": access}, headers=_HEADERS)


def _node_resources(preview: "Preview") -> list[dict[str, object]]:
    config = preview.config
    nodes = tuple(config.cassandra)
    return node_resources((*nodes, "broker") if config.broker is not None else nodes)


def _add_infrastructure(preview: "Preview", snapshot: dict[str, object]) -> None:
    nodes = _node_resources(preview)
    snapshot["node_resources"] = nodes
    if preview.topology_project:
        snapshot["topology"] = topology_view(
            preview.topology_project,
            preview.obs.deployment_id,
            snapshot,
            nodes,
            tuple(preview.config.cassandra),
        )
        snapshot["cassandra"] = cassandra_view(
            preview.topology_project, preview.obs.deployment_id, snapshot
        )


@router.get("/summary")
def summary(request: Request) -> JSONResponse:
    """Report capabilities and observations to an authenticated operator."""
    preview = _preview(request, onboarding_hint=True)
    config = preview.config
    snapshot = preview.obs.summary()
    snapshot.update(
        {
            "batch_id": None if config.batch_id is None else config.batch_id.hex,
            "deployment_id": preview.obs.deployment_id,
            "storage_nodes_configured": len(config.cassandra),
            "stream_inputs": []
            if config.broker is None
            else sorted(config.broker.inputs),
            "prometheus": config.prometheus,
        }
    )
    _add_infrastructure(preview, snapshot)
    return JSONResponse(jsonable_encoder(snapshot), headers=_HEADERS)


@router.get("/evidence")
def evidence(request: Request) -> JSONResponse:
    """Export the raw bounded observation window independently of the UI."""
    preview = _preview(request)
    snapshot = preview.obs.summary(evidence=True)
    _add_infrastructure(preview, snapshot)
    if preview.topology_project and (study := read_study()) is not None:
        snapshot["matched_performance"] = study
    data = jsonable_encoder(snapshot)
    return JSONResponse(
        data,
        headers={
            **_HEADERS,
            "Content-Disposition": 'attachment; filename="tachyron-distributed-v1.json"',
        },
    )


@router.get("/history")
def history(
    request: Request,
    after: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
    limit: Annotated[int, Query(ge=1, le=HISTORY_PAGE_LIMIT)] = HISTORY_PAGE_LIMIT,
    store_id: Annotated[UUID | None, Query()] = None,
) -> JSONResponse:
    """Return one authenticated page of explicitly historical observations."""
    preview = _preview(request)
    retention = preview.retention
    if retention is None:
        raise HTTPException(404, "retention_disabled", headers=_HEADERS)
    try:
        page = retention.read(after, limit, store_id.hex if store_id else None)
    except RetentionError as error:
        raise HTTPException(503, str(error), headers=_HEADERS) from error
    return JSONResponse(page, headers=_HEADERS)


@router.get("/performance")
def performance(request: Request) -> JSONResponse:
    """Return an authenticated historical comparison on explicit request."""
    preview = _preview(request)
    study = read_study() if preview.topology_project else None
    return JSONResponse(performance_view(study), headers=_HEADERS)


@router.get("/diagnostics")
def diagnostics(request: Request) -> JSONResponse:
    """Describe the current scoped evidence sources without collecting new samples."""
    return JSONResponse(
        jsonable_encoder(_preview(request).obs.provenance()), headers=_HEADERS
    )


@router.get("/recovery")
def recovery(request: Request) -> JSONResponse:
    """Read the bounded in-memory task window using existing operator access."""
    return JSONResponse(
        jsonable_encoder(_preview(request).obs.recovery()), headers=_HEADERS
    )


@router.get("/stream")
def stream_diagnostics(request: Request) -> JSONResponse:
    """Return bounded stream activity without polling dependencies."""
    view = _preview(request).obs.stream_diagnostics()
    if view is None:
        raise HTTPException(404, "distributed_stream_disabled")
    return JSONResponse(jsonable_encoder(view), headers=_HEADERS)


@router.post("/start")
def start(request: Request) -> JSONResponse:
    """Accept a start request for the sole configured deployment slot."""
    if not _preview(request).start():
        raise HTTPException(409, "distributed_workload_busy")
    return JSONResponse({"status": "starting"}, 202, headers=_HEADERS)


@router.post("/stop")
def stop(request: Request) -> JSONResponse:
    """Request owner-mediated batch cancellation or stream pause."""
    if not _preview(request).stop_work():
        raise HTTPException(409, "distributed_workload_inactive")
    return JSONResponse({"status": "stopping"}, 202, headers=_HEADERS)


@router.post("/backlog-audit")
def backlog_audit(request: Request) -> JSONResponse:
    """Start a bounded read-only reconciliation over the full retained stream."""
    if not _preview(request).start_audit():
        raise HTTPException(409, "distributed_consumer_must_be_stopped")
    return JSONResponse({"status": "auditing"}, 202, headers=_HEADERS)


@router.post("/publish")
async def publish(request: Request) -> JSONResponse:
    """Accept bounded, validated publishing metadata using operator-owned inputs."""
    preview = _preview(request)

    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 2048:
            raise HTTPException(413, "distributed_request_too_large")
        raw.extend(chunk)
    try:
        offer = PublishRequest.model_validate_json(raw)
        receipt = await preview.offer(offer)
    except BlockingIOError as error:
        raise HTTPException(429, "distributed_producer_busy") from error
    except (ValidationError, ValueError, ProcessingError) as error:
        raise HTTPException(422, "invalid_distributed_offer") from error
    status = 202 if receipt["status"] == "accepted" else 503
    return JSONResponse(receipt, status, headers=_HEADERS)


@router.get("/results/{workload}/{ordinal}")
def result(request: Request, workload: UUID, ordinal: int) -> Response:
    """Serve a digest-verified result identified by its logical task."""
    ref = _preview(request).obs.result(workload.hex, ordinal)
    if ref is None:
        raise HTTPException(404, "distributed_result_not_observed")
    try:
        data = ref.read()
    except (ValueError, OSError, ProcessingError) as error:
        raise HTTPException(503, "distributed_result_integrity_unavailable") from error
    return Response(
        data,
        media_type="image/png",
        headers={**_HEADERS, "ETag": f'"sha256-{ref.digest}"'},
    )


@router.get("/metrics")
def metrics(request: Request) -> Response:
    """Expose bounded gauges without dynamic labels."""
    preview = _preview(request)
    if not preview.config.prometheus:
        raise HTTPException(404, "distributed_metrics_disabled")
    with preview.obs.lock:
        rows = tuple(preview.obs.rows.values())
        broker = preview.obs.broker
        observed = preview.obs.sampled is not None
        fresh = (
            preview.obs.broker_at is not None
            and monotonic() - preview.obs.broker_at < _STALE_SECONDS
        )
    lines: list[str] = []
    if observed:
        lines.extend(
            [
                "# TYPE tachyron_distributed_observed_tasks gauge",
                f"tachyron_distributed_observed_tasks {len(rows)}",
                "# TYPE tachyron_distributed_observed_successes gauge",
                f"tachyron_distributed_observed_successes {sum(row.state == 'succeeded' for row in rows)}",
            ]
        )
    if fresh and broker is not None and broker.get("pending") is not None:
        lines.extend(
            [
                "# TYPE tachyron_distributed_broker_pending gauge",
                f"tachyron_distributed_broker_pending {broker['pending']}",
            ]
        )
    return Response(
        "\n".join(lines) + "\n",
        media_type="text/plain; version=0.0.4",
        headers=_HEADERS,
    )
