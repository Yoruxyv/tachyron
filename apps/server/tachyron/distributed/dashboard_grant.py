# Copyright (c) 2026 Hans Valerie
"""Bounded, process-local handoff to the dashboard's existing operator client."""

from hashlib import sha256
from pathlib import Path
from secrets import compare_digest, token_urlsafe
from threading import Lock
from time import monotonic

from tachyron.distributed.dashboard_session import DashboardSession


def read_operator_token(path: Path) -> bytes:
    """Read a bounded operator token from its private mount."""
    with path.open("rb") as token_file:
        raw = token_file.read(131)
    token = raw.rstrip(b"\r\n")
    if (
        len(raw) > 130
        or not 32 <= len(token) <= 128
        or any(not 33 <= char <= 126 for char in token)
    ):
        raise ValueError("Invalid distributed operator token")
    return token


class DashboardGrant:
    """Keep one outstanding grant digest per running operator API."""

    def __init__(self) -> None:
        self.session = DashboardSession()
        self._lock = Lock()
        self._pending: tuple[bytes, float] | None = None

    def issue(self) -> str:
        """Replace the outstanding grant with a fresh 60-second capability."""
        grant = token_urlsafe(32)
        with self._lock:
            self._pending = (sha256(grant.encode("ascii")).digest(), monotonic() + 60)
        return grant

    def consume(self, authorization: str) -> bool:
        """Consume a matching, live grant exactly once, including concurrent requests."""
        scheme, _, grant = authorization.partition(" ")
        if scheme.lower() != "bearer" or len(grant) != 43 or not grant.isascii():
            return False
        digest = sha256(grant.encode("ascii")).digest()
        with self._lock:
            if self._pending is None:
                return False
            expected, deadline = self._pending
            if monotonic() >= deadline:
                self._pending = None
                return False
            if not compare_digest(digest, expected):
                return False
            self._pending = None
            return True
