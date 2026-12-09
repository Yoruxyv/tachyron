# Copyright (c) 2026 Hans Valerie
"""Input available in the optional HTTP feature without the distributed runtime."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

HISTORY_PAGE_LIMIT = 32


class RetentionError(RuntimeError):
    """A safe public reason why history is unavailable."""


class PublishRequest(BaseModel):
    """Offer only an approved input or a previously staged logical event."""

    model_config = ConfigDict(extra="forbid")
    event_id: UUID
    generation: int = Field(default=0, strict=True, ge=0, le=2**31 - 1)
    input_id: str | None = Field(default=None, min_length=1, max_length=32)
    replay: bool = Field(default=False, strict=True)
