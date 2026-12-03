# Copyright (c) 2026 Hans Valerie
"""Bounded multipart transport; complete bodies finish independently of the client."""

import asyncio
import re
from collections.abc import AsyncIterator
from dataclasses import asdict
from functools import partial
from time import monotonic
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Request, Response
from python_multipart.multipart import parse_options_header
from starlette.requests import ClientDisconnect

from tachyron._owned_thread import owned_thread
from tachyron.imports.models import METADATA_BYTES, DatasetImportError, Operation
from tachyron.imports.service import Session
from tachyron.jobs.coordinator import Coordinator
from tachyron.jobs.routes import Manager

router = APIRouter(prefix="/api/dataset-imports")


@router.get("/policy")
def policy(manager: Manager) -> dict[str, object]:
    """Expose operational limits without promising hardware performance.\f

    Args:
        manager: Coordinator injected by the API request dependency.
    """
    return {
        "schema_version": 1,
        **asdict(manager.catalog.limits),
        "metadata_bytes": METADATA_BYTES,
        "formats": ["PNG", "JPEG"],
    }


@router.post("")
async def upload(
    request: Request,
    response: Response,
    manager: Manager,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    metadata_digest: Annotated[str, Header(alias="X-Tachyron-Metadata-SHA256")],
) -> Operation:
    """Receive one exact workload; disconnect before EOF fails, after EOF continues.\f

    Args:
        request: Incoming request or validated submission handled by this entry
            point.
        response: Response whose transport status or headers are adjusted by the
            handler.
        manager: Coordinator injected by the API request dependency.
        idempotency_key: Client key used to reconcile a repeated submission.
        metadata_digest: Digest that binds upload admission to the submitted
            metadata bytes.

    Returns:
        Import state and the evidence retained for that operation.
    """
    identifier, boundary = upload_identity(request, idempotency_key, metadata_digest)
    response.headers["Location"] = f"/api/dataset-imports/{identifier}"
    previous = await owned_thread(
        partial(manager.catalog.replay, identifier, metadata_digest)
    )
    if previous is not None:
        return previous
    return await receive_import(
        request, response, manager, identifier, metadata_digest, boundary
    )


def upload_identity(request: Request, key: str, digest: str) -> tuple[str, str]:
    """Validate framing and identity before creating a durable operation.

    Args:
        request: Incoming request or validated submission handled by this entry
            point.
        key: Lookup or idempotency key for the supplied record.
        digest: Expected SHA-256 digest for the bytes or metadata under validation.

    Raises:
        DatasetImportError: The operation cannot proceed under the above contract.
    """
    try:
        identifier = str(UUID(key))
    except ValueError as error:
        raise DatasetImportError("invalid_request") from error
    if identifier != key or re.fullmatch(r"[a-f0-9]{64}", digest) is None:
        raise DatasetImportError("invalid_request")
    content_type, parameters = parse_options_header(
        request.headers.get("content-type", "")
    )
    boundary = parameters.get(b"boundary", b"")
    if (
        content_type != b"multipart/form-data"
        or not 1 <= len(boundary) <= 70
        or any(value < 32 or value > 126 for value in boundary)
    ):
        raise DatasetImportError("invalid_multipart", 400)
    if request.headers.get("content-encoding", "identity") != "identity":
        raise DatasetImportError("invalid_multipart", 400)
    return identifier, boundary.decode("ascii")


async def receive_import(
    request: Request,
    response: Response,
    manager: Manager,
    identifier: str,
    metadata_digest: str,
    boundary: str,
) -> Operation:
    """Keep one request's owner through allocation, terminal transition and cleanup.

    Args:
        request: Incoming request or validated submission handled by this entry
            point.
        response: Response whose transport status or headers are adjusted by the
            handler.
        manager: Coordinator injected by the API request dependency.
        identifier: Operation ID bound to the multipart request.
        metadata_digest: Digest that binds upload admission to the submitted
            metadata bytes.
        boundary: Multipart framing boundary for the admitted upload.

    Returns:
        Import state and the evidence retained for that operation.
    """
    session: Session | None = None
    failure: DatasetImportError | None = None
    cancellation: asyncio.CancelledError | None = None

    def allocate() -> Session | Operation:
        """Reserve or recover the import operation and record ownership before starting its
        helper.
        """
        nonlocal session
        owner = manager.begin_import(identifier, metadata_digest, boundary)
        if isinstance(owner, Session):
            session = owner
        return owner

    try:
        owner = await owned_thread(allocate)
        if isinstance(owner, Operation):
            return owner
        session = owner
        await owned_thread(session.start)
        await receive_body(request, session)
        # No disconnect listener after EOF: lost response must not roll back a commit.
        document = await owned_thread(session.validate)
        result = await owned_thread(partial(session.publish, document))
        response.status_code = 201
        return result
    except (ClientDisconnect, TimeoutError) as error:
        failure = DatasetImportError(
            "upload_interrupted"
            if isinstance(error, ClientDisconnect)
            else "upload_timeout",
            408,
        )
        raise failure from error
    except DatasetImportError as error:
        failure = error
        raise
    except (EOFError, OSError, ValueError) as error:
        failure = DatasetImportError("worker_unavailable", 503)
        raise failure from error
    except asyncio.CancelledError as interrupted:
        cancellation = interrupted
        failure = DatasetImportError("server_interrupted")
        raise
    finally:
        if session is not None:
            await finish_import(manager, session, failure, cancellation)


async def finish_import(
    manager: Coordinator,
    session: Session,
    failure: DatasetImportError | None,
    cancellation: asyncio.CancelledError | None,
) -> None:
    """Settle the receipt before stopping the helper and releasing admission.

    Args:
        manager: Coordinator injected by the API request dependency.
        session: Owned import helper session for the operation.
        failure: Failure retained from the owned operation or supplied by the
            caller.
        cancellation: Cancellation already caught by the owner, if any.
    """

    def close() -> None:
        """Stop the owned import session and release its coordinator reservation."""
        try:
            session.close()
        finally:
            manager.release_import(session)

    try:
        if failure is not None:
            await owned_thread(
                partial(
                    session.catalog.finish,
                    session.identifier,
                    failure.code,
                    failure.index,
                ),
                cancellation=cancellation,
            )
    except asyncio.CancelledError as interrupted:
        cancellation = interrupted
        raise
    finally:
        await owned_thread(close, cancellation=cancellation)


@router.get("/{operation_id}")
def status(operation_id: UUID, manager: Manager) -> Operation:
    """Read durable state and optional current progress from its sole owner.\f

    Args:
        operation_id: Durable import operation identifier.
        manager: Coordinator injected by the API request dependency.

    Returns:
        Import state and the evidence retained for that operation.
    """
    operation = manager.catalog.get(str(operation_id))
    session = manager.import_session
    if (
        session is not None
        and session.identifier == str(operation_id)
        and operation.state not in ("READY", "FAILED", "CANCELLED")
    ):
        return operation.model_copy(update={"progress": session.progress})
    return operation


@router.post("/{operation_id}/cancel", status_code=202)
def cancel(operation_id: UUID, manager: Manager, response: Response) -> Operation:
    """Cancellation intent is distinct from resource cleanup and terminal state.\f

    Args:
        operation_id: Durable import operation identifier.
        manager: Coordinator injected by the API request dependency.
        response: Response whose transport status or headers are adjusted by the
            handler.

    Returns:
        Import state and the evidence retained for that operation.
    """
    operation = manager.cancel_import(str(operation_id))
    if operation.state in ("READY", "FAILED", "CANCELLED"):
        response.status_code = 200
    return operation


async def next_data(
    stream: AsyncIterator[bytes], session: Session, budget: float
) -> bytes:
    """Observe cancellation while an otherwise idle client still owns its socket.

    Args:
        stream: ASGI request body iterator owned by the current upload.
        session: Owned import helper session for the operation.
        budget: Remaining time allowed to read the next upload chunk, in seconds.

    Returns:
        Encoded bytes ready for the caller to write or send.

    Raises:
        DatasetImportError: The operation cannot proceed under the above contract.
        TimeoutError: The operation cannot proceed under the above contract.
    """
    task = asyncio.ensure_future(anext(stream))
    deadline = monotonic() + budget
    try:
        while True:
            if session.cancelled.is_set():
                raise DatasetImportError("import_cancelled", 409)
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            finished, _ = await asyncio.wait((task,), timeout=min(0.05, remaining))
            if finished:
                return task.result()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def receive_body(request: Request, session: Session) -> None:
    """Bound actual body bytes and client inactivity independently of pipe I/O.

    Args:
        request: Incoming request or validated submission handled by this entry
            point.
        session: Owned import helper session for the operation.

    Raises:
        DatasetImportError: The operation cannot proceed under the above contract.
    """
    limit = session.catalog.limits
    declared = request.headers.get("content-length")
    if declared is not None and (
        not declared.isdecimal() or int(declared) > limit.max_body_bytes
    ):
        raise DatasetImportError("upload_limit_exceeded", 413)
    stream = request.stream().__aiter__()
    total = 0
    deadline = monotonic() + limit.receive_seconds
    while True:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise DatasetImportError("upload_timeout", 408)
        try:
            data = await next_data(
                stream, session, min(limit.inactivity_seconds, remaining)
            )
        except StopAsyncIteration:
            return
        total += len(data)
        if total > limit.max_body_bytes:
            raise DatasetImportError("upload_limit_exceeded", 413)
        await owned_thread(partial(session.feed, data))
