# Copyright (c) 2026 Hans Valerie
"""Sample bounded observer state and serve historical pages off the live paths."""

import sqlite3
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Thread
from time import monotonic, time
from typing import TYPE_CHECKING

from tachyron.distributed.contracts import RetentionError
from tachyron.distributed.provenance import read_deployment_identity
from tachyron.distributed.retention_store import Store, open_store

if TYPE_CHECKING:
    from tachyron.distributed.observations import Observations

SAMPLE_SECONDS = 30
DROPS_LIMIT = 2**31 - 1


@dataclass(frozen=True)
class _Read:
    after: int
    limit: int
    store_id: str | None
    result: Future[dict[str, object]]


class Retention:
    """Own one sampler, store connection, and a bounded historical read queue."""

    def __init__(
        self,
        root: Path,
        state: Path,
        observer: "Observations",
        protected: tuple[Path, ...],
    ) -> None:
        self.root = root
        self.state = state
        self.observer = observer
        self.protected = protected
        self._reads: Queue[_Read] = Queue(maxsize=4)
        self._stop = Event()
        self._reason: str | None = "retention_starting"
        self._thread = Thread(
            target=self._run, name="distributed-retention", daemon=True
        )
        self._thread.start()

    def read(self, after: int, limit: int, store_id: str | None) -> dict[str, object]:
        """Request one bounded page; slow storage cannot hold a request indefinitely."""
        if self._reason is not None:
            raise RetentionError(self._reason)
        request = _Read(after, limit, store_id, Future())
        try:
            self._reads.put_nowait(request)
            return request.result.result(timeout=2)
        except (Full, TimeoutError) as error:
            request.result.cancel()
            raise RetentionError("retention_busy") from error

    def close(self) -> None:
        """Request a final scope marker without prolonging live-service shutdown."""
        self._stop.set()
        self._thread.join(timeout=0.5)

    def _verify_deployment(self) -> str:
        expected = self.observer.deployment_id
        actual = read_deployment_identity(self.state, self.observer.mode)
        if expected is None or actual is None:
            raise RetentionError("deployment_identity_unavailable")
        if actual != expected:
            raise RetentionError("foreign_store")
        return actual

    def _run(self) -> None:
        try:
            deployment = self._verify_deployment()
            with open_store(
                self.root, deployment, self.observer.mode, self.protected
            ) as store:
                self._serve(store)
        except RetentionError as error:
            self._reason = str(error)
        except (OSError, ValueError, sqlite3.Error):
            self._reason = "storage_unavailable"

    def _serve(self, store: Store) -> None:
        scope = self.observer.boot
        previous = store.mark
        self._verify_deployment()
        store.append(
            {
                "type": "scope_started",
                "clock_scope": scope,
                "elapsed_seconds": monotonic() - self.observer.started,
                "observed_at_unix_seconds": time(),
                "previous_scope": previous.scope or None,
                "previous_sequence": previous.sequence or None,
                "previous_tail": "unknown"
                if previous.scope and not previous.clean
                else None,
            },
            scope=scope,
        )
        self._reason = None
        deadline = monotonic()
        expiry = deadline
        missed = 0
        while not self._stop.is_set():
            now = monotonic()
            if now >= deadline:
                skipped = int((now - deadline) // SAMPLE_SECONDS)
                deadline += (skipped + 1) * SAMPLE_SECONDS
                missed = self._sample(store, min(DROPS_LIMIT, missed + skipped))
            if now >= expiry:
                expiry = now + self._expire(store)
            self._respond(
                store, min(0.25, max(0.0, min(expiry, deadline) - monotonic()))
            )
        self._reason = "retention_stopping"
        self._verify_deployment()
        store.append(
            {
                "type": "scope_ended",
                "clock_scope": scope,
                "missed_samples": missed,
                "elapsed_seconds": monotonic() - self.observer.started,
                "observed_at_unix_seconds": time(),
            },
            clean=True,
        )

    def _expire(self, store: Store) -> float:
        self._verify_deployment()
        try:
            return 0.01 if store.expire() else SAMPLE_SECONDS
        except (OSError, ValueError, sqlite3.Error):
            self._reason = "storage_unavailable"
            return SAMPLE_SECONDS

    def _sample(self, store: Store, missed: int) -> int:
        self._verify_deployment()
        sample = self.observer.retention_sample()
        try:
            if sample is None:
                return min(DROPS_LIMIT, missed + 1)
            sample["missed_samples"] = missed
            store.append(sample)
        except RetentionError as error:
            self._reason = str(error)
        except (OSError, ValueError, sqlite3.Error):
            self._reason = "storage_unavailable"
        else:
            self._reason = None
            return 0
        return min(DROPS_LIMIT, missed + 1)

    def _respond(self, store: Store, timeout: float) -> None:
        try:
            request = self._reads.get(timeout=timeout)
        except Empty:
            return
        if not request.result.set_running_or_notify_cancel():
            return
        try:
            self._verify_deployment()
            if self._reason is not None:
                raise RetentionError(self._reason)
            page = store.page(request.after, request.limit, request.store_id)
        except RetentionError as error:
            request.result.set_exception(error)
        except (OSError, ValueError, sqlite3.Error):
            request.result.set_exception(RetentionError("storage_unavailable"))
        else:
            request.result.set_result(page)
