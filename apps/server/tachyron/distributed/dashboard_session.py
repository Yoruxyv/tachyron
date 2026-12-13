# Copyright (c) 2026 Hans Valerie
"""One local operator session, with single-use proof of key possession on refresh."""

from dataclasses import dataclass
from hashlib import sha256
from hmac import digest
from secrets import compare_digest, token_hex, token_urlsafe
from threading import Lock
from time import monotonic

ABSOLUTE_SECONDS = 30 * 60
IDLE_SECONDS = 5 * 60
CHALLENGE_SECONDS = 15


def proof_message(session_id: str, nonce: str) -> bytes:
    """Bind a restoration proof to this endpoint and challenge."""
    return f"tachyron-dashboard-restore-v1:{session_id}:{nonce}".encode("ascii")


@dataclass
class _Session:
    identifier: str
    key: bytes
    access_digest: bytes
    deadline: float
    idle_deadline: float
    challenge: tuple[str, float] | None = None


class DashboardSession:
    """Keep restoration authority and expiry in the current API process only."""

    def __init__(self) -> None:
        self._session: _Session | None = None
        self._lock = Lock()

    def start(self, key: bytes) -> tuple[str, str]:
        """Replace the old browser session after a successful launcher redemption."""
        token = token_urlsafe(32)
        with self._lock:
            now = monotonic()
            self._session = _Session(
                token_hex(16),
                key,
                sha256(token.encode("ascii")).digest(),
                now + ABSOLUTE_SECONDS,
                now + IDLE_SECONDS,
            )
            return self._session.identifier, token

    def revoke(self) -> None:
        """Invalidate restoration and current access together."""
        with self._lock:
            self._session = None

    def _active(self, now: float) -> _Session | None:
        """Check both deadlines while the caller holds the session lock."""
        session = self._session
        if session is not None and now >= min(session.deadline, session.idle_deadline):
            self._session = None
            return None
        return session

    def authorized(self, authorization: str) -> bool:
        """Authenticate a short-lived page credential, never the stored key."""
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or len(token) != 43 or not token.isascii():
            return False
        with self._lock:
            now = monotonic()
            session = self._active(now)
            if session is None or not compare_digest(
                sha256(token.encode("ascii")).digest(), session.access_digest
            ):
                return False
            session.idle_deadline = now + IDLE_SECONDS
            return True

    def challenge(self, identifier: str) -> str | None:
        """Issue one short-lived restoration challenge without extending the session."""
        with self._lock:
            now = monotonic()
            session = self._active(now)
            if session is None or not compare_digest(identifier, session.identifier):
                return None
            nonce = token_hex(32)
            session.challenge = (nonce, now + CHALLENGE_SECONDS)
            return nonce

    def restore(self, identifier: str, proof: bytes) -> str | None:
        """Verify and consume a challenge, then replace the page credential."""
        with self._lock:
            now = monotonic()
            session = self._active(now)
            if session is None or not compare_digest(identifier, session.identifier):
                return None
            pending, session.challenge = session.challenge, None
            if pending is None or now >= pending[1]:
                return None
            expected = digest(
                session.key, proof_message(identifier, pending[0]), "sha256"
            )
            if not compare_digest(expected, proof):
                return None
            token = token_urlsafe(32)
            session.access_digest = sha256(token.encode("ascii")).digest()
            session.idle_deadline = now + IDLE_SECONDS
            return token
