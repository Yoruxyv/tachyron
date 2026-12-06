# Copyright (c) 2026 Hans Valerie
"""Small, process-scoped observations of actual stream operation boundaries."""

from collections import deque
from dataclasses import dataclass
from time import monotonic
from typing import Literal


@dataclass(frozen=True, slots=True)
class OfferObservation:
    """A returned producer outcome, with replay intent independent of confirmation."""

    event: str | None
    generation: int
    replay: bool
    status: str
    sequence: int | None = None
    first_confirmation: bool = False
    kind: Literal["offer"] = "offer"


@dataclass(frozen=True, slots=True)
class DeliveryObservation:
    """A transport boundary and, only after verification, its terminal reference."""

    sequence: int
    delivery_count: int
    status: str
    event: str | None = None
    generation: int | None = None
    terminal: str | None = None
    attempt: int | None = None
    result_digest: str | None = None
    kind: Literal["delivery"] = "delivery"


class StreamWindow:
    """Retain recent activity under the observation owner's existing lock."""

    def __init__(self, started: float) -> None:
        self.started = started
        self.records: deque[tuple[float, OfferObservation | DeliveryObservation]] = (
            deque(maxlen=128)
        )
        self.total = 0

    def record(self, event: OfferObservation | DeliveryObservation) -> None:
        """Capture a transport boundary without broker or ledger I/O."""
        self.total += 1
        self.records.append((monotonic() - self.started, event))

    def snapshot(self, *, full: bool) -> dict[str, object]:
        """Return a bounded suffix together with its omitted record count."""
        rows = list(self.records)
        if not full:
            rows = rows[-40:]
        return {
            "omitted": self.total - len(rows),
            "records": rows,
        }
