# Copyright (c) 2026 Hans Valerie
"""Check bounded recovery observations and optional independent operator records."""

import json
from collections.abc import Mapping
from math import isfinite
from pathlib import Path
from typing import cast
from uuid import UUID

_ATTEMPT_RANGES = {
    "queued": (0, 2),
    "active": (1, 3),
    "succeeded": (1, 3),
    "exhausted": (3, 3),
    "cancelled": (0, 3),
    "image_failed": (0, 3),
}


def _record(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise TypeError("Expected a recovery evidence object")
    return cast("dict[str, object]", value)


def _records(value: object, limit: int) -> list[dict[str, object]]:
    if not isinstance(value, list):
        raise TypeError("Expected a recovery evidence array")
    rows = cast("list[object]", value)
    if len(rows) > limit:
        raise ValueError("Invalid recovery evidence window size")
    return [_record(row) for row in rows]


def _require(condition: bool, claim: str) -> None:
    if not condition:
        raise ValueError(f"Recovery evidence mismatch: {claim}")


def _uuid(value: object) -> str:
    if not isinstance(value, str) or UUID(value).hex != value:
        raise ValueError("Invalid recovery identity")
    return value


def _integer(value: object, max_value: int = 2**53 - 1) -> int:
    if type(value) is not int or not 0 <= value <= max_value:
        raise ValueError("Invalid recovery evidence integer")
    return value


def _key(row: Mapping[str, object]) -> tuple[str, int]:
    return _uuid(row["workload"]), _integer(row["ordinal"], 999)


def _elapsed(row: Mapping[str, object], scope: object) -> float:
    _require(row["clock_scope"] == scope, "cross-clock recovery interval")
    stamp = row["elapsed_seconds"]
    if (
        isinstance(stamp, bool)
        or not isinstance(stamp, (float, int))
        or not 0 <= stamp < 2**53
        or not isfinite(stamp)
    ):
        raise ValueError("Invalid recovery clock reading")
    return stamp


def _owner(row: Mapping[str, object]) -> tuple[object, ...]:
    return (row["worker"], row["owner_boot"] or None, row["incarnation"] or None)


def _state(row: Mapping[str, object], state_field: str) -> tuple[object, ...]:
    return (row[state_field], row["attempt"], *_owner(row))


def check_task_attempt(state: object, attempt: int, revision: int) -> None:
    """Enforce durable scheduler state, attempt, and revision invariants."""
    limits = _ATTEMPT_RANGES.get(state) if isinstance(state, str) else None
    if limits is None:
        raise ValueError("Invalid recovery task state")
    minimum, maximum = limits
    _require(
        minimum <= attempt <= maximum and revision >= attempt,
        "state, attempt, and revision",
    )


def _owner_boot(value: object, attempt: int) -> str | None:
    if attempt == 0:
        _require(value in (None, ""), "unassigned owner boot")
        return None
    _require(value not in (None, ""), "missing assigned owner boot")
    return _uuid(value)


def _check_task_owner(row: Mapping[str, object], attempt: int) -> str | None:
    owner = _owner_boot(row["owner_boot"], attempt)
    worker, incarnation = row["worker"], row["incarnation"]
    if attempt == 0:
        _require(
            worker == "" and incarnation in (None, ""), "unassigned worker identity"
        )
        return owner
    _require(
        isinstance(worker, str) and 0 < len(worker) <= 128, "assigned worker identity"
    )
    _require(incarnation not in (None, ""), "missing assigned worker incarnation")
    _uuid(incarnation)
    return owner


def _check_transition(row: Mapping[str, object]) -> None:
    revision = _integer(row["revision"])
    previous_revision = _integer(row["previous_revision"])
    attempt = _integer(row["attempt"], 3)
    previous_attempt = _integer(row["previous_attempt"], 3)
    before, after = row["before_state"], row["after_state"]
    reason = row["reason"]
    _require(revision == previous_revision + 1, "nonconsecutive revision")
    _require(before in ("queued", "active"), "unknown or terminal prior state")
    _require(attempt == previous_attempt + (reason == "claimed"), "attempt progression")
    check_task_attempt(before, previous_attempt, previous_revision)
    check_task_attempt(after, attempt, revision)
    _ownership_transition(row, previous_attempt, attempt)
    _transition_reason(reason, before, after, attempt)


def _ownership_transition(
    row: Mapping[str, object], previous_attempt: int, attempt: int
) -> None:
    acting = _uuid(row["boot"])
    old = _owner_boot(row["previous_owner_boot"], previous_attempt)
    owner = _check_task_owner(row, attempt)
    if row["reason"] == "claimed":
        _require(owner == acting, "claim owner identity")
        _require(_integer(row["lease_until_ms"]) > 0, "claim lease")
    else:
        _require(owner == old, "changed owner outside claim")
    if row["reason"] == "coordinator_recovery":
        _require(
            bool(old) and old != acting, "recovery without previous coordinator boot"
        )


def _transition_reason(
    reason: object, before: object, after: object, attempt: int
) -> None:
    retry = "queued" if attempt < 3 else "exhausted"
    expected: dict[str, tuple[object, str]] = {
        "claimed": ("queued", "active"),
        "lease_renewed": ("active", "active"),
        "lease_expired": ("active", retry),
        "coordinator_recovery": ("active", retry),
        "worker_failed": ("active", retry),
        "resource_limit": ("active", retry),
        "cancelled": ("active", retry),
        "operator_cancelled": (before, "cancelled"),
        "recovered_cancellation": (before, "cancelled"),
        "invalid_input": ("queued", "image_failed"),
        "image_failed": ("active", "image_failed"),
        "succeeded": ("active", "succeeded"),
    }
    _require(
        isinstance(reason, str) and expected.get(reason) == (before, after),
        "transition reason and state",
    )


def _revision_rows(
    data: Mapping[str, object], scope: object
) -> dict[tuple[str, int, int], dict[str, object]]:
    latest: dict[tuple[str, int], dict[str, object]] = {}
    revisions: dict[tuple[str, int, int], dict[str, object]] = {}
    elapsed = 0.0
    for row in _records(data["transitions"], 256):
        _check_transition(row)
        since = _elapsed(row, scope)
        _require(since >= elapsed, "nonmonotonic transition timestamps")
        elapsed = since
        key = _key(row)
        previous = latest.get(key)
        if previous is not None:
            _check_successor(previous, row)
        latest[key] = row
        revisions[(*key, _integer(row["revision"]))] = row
    return revisions


def _check_successor(previous: Mapping[str, object], row: Mapping[str, object]) -> None:
    prior = (
        previous["revision"],
        previous["after_state"],
        previous["attempt"],
        previous["owner_boot"],
    )
    expected = (
        row["previous_revision"],
        row["before_state"],
        row["previous_attempt"],
        row["previous_owner_boot"],
    )
    _require(prior == expected, "contradictory task revisions")
    if row["reason"] != "claimed":
        _require(_owner(row) == _owner(previous), "owner changed within an attempt")


def _check_rows(
    rows: list[dict[str, object]],
    revisions: Mapping[tuple[str, int, int], dict[str, object]],
) -> None:
    for row in rows:
        revision = _integer(row["revision"])
        attempt = _integer(row["attempt"], 3)
        check_task_attempt(row["state"], attempt, revision)
        _check_task_owner(row, attempt)
        transition = revisions.get((*_key(row), revision))
        if transition is not None:
            _require(
                _state(row, "state") == _state(transition, "after_state"),
                "ledger row and transition identity",
            )


def _check_prior(
    previous: Path,
    current: Mapping[str, object],
    revisions: Mapping[tuple[str, int, int], dict[str, object]],
) -> int:
    with previous.open("rb") as stream:
        payload = stream.read(4 * 1024 * 1024 + 1)
    if len(payload) > 4 * 1024 * 1024:
        raise ValueError("Previous recovery export exceeds 4 MiB")
    saved = _record(json.loads(payload))
    prior = _recovery_scope(saved)
    _require(
        prior["deployment_id"] is not None
        and prior["deployment_id"] == current["deployment_id"]
        and prior["profile"] == current["profile"]
        and prior["clock_scope"] != current["clock_scope"],
        "previous observer deployment, profile, or clock",
    )
    prior_revisions = _revision_rows(saved, prior["clock_scope"])
    prior_rows = _records(saved["rows"], 1000)
    _check_rows(prior_rows, prior_revisions)
    for row in prior_rows:
        prior_revisions.setdefault((*_key(row), _integer(row["revision"])), row)
    return _match_predecessors(revisions, prior_revisions)


def _match_predecessors(
    current: Mapping[tuple[str, int, int], dict[str, object]],
    prior: Mapping[tuple[str, int, int], dict[str, object]],
) -> int:
    matches = 0
    for (workload, ordinal, revision), row in current.items():
        predecessor = prior.get((workload, ordinal, revision - 1))
        if row["reason"] != "coordinator_recovery" or predecessor is None:
            continue
        _require(
            (
                predecessor.get("after_state", predecessor.get("state")),
                predecessor["attempt"],
                predecessor["owner_boot"],
            )
            == (
                row["before_state"],
                row["previous_attempt"],
                row["previous_owner_boot"],
            )
            and _owner(predecessor) == _owner(row),
            "previous coordinator owner and revision",
        )
        matches += 1
    return matches


def _refusal_key(row: Mapping[str, object]) -> tuple[object, ...]:
    return (*_key(row), _integer(row["attempt"], 3), row["worker"], row["status"])


def _check_refusals(
    recovery: Mapping[str, object],
    revisions: Mapping[tuple[str, int, int], dict[str, object]],
) -> set[tuple[object, ...]]:
    observed: set[tuple[object, ...]] = set()
    claims = {
        (*_key(row), row["attempt"]): row
        for row in revisions.values()
        if row["reason"] == "claimed"
    }
    for row in _records(recovery["stale_uploads"], 48):
        _elapsed(row, recovery["clock_scope"])
        _uuid(row["boot"])
        _uuid(row["incarnation"])
        attempt = _integer(row["attempt"], 3)
        current_attempt = _integer(row["current_attempt"], 3)
        _require(0 < attempt <= current_attempt, "stale attempt")
        claim = claims.get((*_key(row), attempt))
        revision = revisions.get((*_key(row), _integer(row["current_revision"])))
        _check_refused_owner(row, claim, revision)
        _require(row["status"] == "FAILED_PRECONDITION", "stale upload RPC status")
        observed.add(_refusal_key(row))
    return observed


def _check_refused_owner(
    row: Mapping[str, object],
    claim: Mapping[str, object] | None,
    revision: Mapping[str, object] | None,
) -> None:
    if claim is not None:
        _require(
            (claim["worker"], claim["incarnation"], claim["boot"])
            == (row["worker"], row["incarnation"], row["boot"]),
            "refused claimant identity",
        )
    if revision is not None:
        _require(
            row["current_attempt"] == revision["attempt"]
            and (
                row["current_attempt"] != row["attempt"]
                or revision["after_state"] != "active"
            ),
            "refusal ledger attempt",
        )


def _read_reference(path: Path, recovery: Mapping[str, object]) -> dict[str, object]:
    with path.open("rb") as stream:
        data = stream.read(262145)
    if len(data) > 262144:
        raise ValueError("Recovery reference exceeds 256 KiB")
    reference = _record(json.loads(data))
    _require(
        reference["version"] == 1 and reference["consistency"] == "LOCAL_SERIAL",
        "independent ledger scope",
    )
    _require(
        reference["profile"] == recovery["profile"]
        and _uuid(reference["deployment_id"]) == recovery["deployment_id"],
        "reference deployment or profile",
    )
    return reference


def _compare_reference(
    reference: Mapping[str, object],
    rows: list[dict[str, object]],
    refusals: set[tuple[object, ...]],
    revisions: Mapping[tuple[str, int, int], dict[str, object]],
) -> tuple[int, int]:
    refs = _records(reference["rows"], 1000)
    _check_rows(refs, revisions)
    saved = {(*_key(row), _integer(row["revision"])): row for row in rows}
    matched = set[tuple[str, int, int]]()
    for row in refs:
        key = (*_key(row), _integer(row["revision"]))
        other = saved.get(key)
        if other is not None:
            _require(
                _state(row, "state") == _state(other, "state")
                and row["digest"] == other["digest"],
                "independent serial row",
            )
        if other is not None or key in revisions:
            matched.add(key)
    rpc = {_refusal_key(row) for row in _records(reference.get("rpc_refusals", []), 48)}
    _require(rpc <= refusals, "independent RPC refusal missing from observer window")
    return len(matched), len(rpc)


def _recovery_scope(data: Mapping[str, object]) -> dict[str, object]:
    recovery = _record(data["recovery"])
    provenance = _record(data["provenance"])
    scope = _uuid(data["clock_scope"])
    _require(
        recovery["version"] == 1 and recovery["clock_scope"] == scope,
        "observer scope or version",
    )
    _require(
        recovery["profile"] == data["mode"]
        and recovery["deployment_id"] == provenance["deployment_id"],
        "deployment or profile",
    )
    _require(recovery["ledger_status"] == data["ledger_status"], "ledger status")
    if "observed_at_unix_seconds" in recovery:
        _require(
            recovery["observed_at_unix_seconds"] == data["observed_at_unix_seconds"],
            "capture timestamp",
        )
    return recovery


def verify_recovery(
    data: Mapping[str, object],
    path: Path | None,
    previous: Path | None = None,
) -> dict[str, object] | None:
    """Report internal consistency separately from corroborated historical facts."""
    if "recovery" not in data and path is None and previous is None:
        return None
    recovery = _recovery_scope(data)
    revisions = _revision_rows(data, recovery["clock_scope"])
    rows = _records(data["rows"], 1000)
    _check_rows(rows, revisions)
    refusals = _check_refusals(recovery, revisions)
    verified_rows, verified_rpc = (
        (0, 0)
        if path is None
        else _compare_reference(
            _read_reference(path, recovery), rows, refusals, revisions
        )
    )
    return {
        "scope": "historical",
        "internal_consistency": "checked",
        "transitions_observed": len(revisions),
        "transitions_omitted": _integer(recovery["transitions_omitted"]),
        "refusals_omitted": _integer(recovery["stale_uploads_omitted"]),
        "matched_serial_revisions": verified_rows,
        "matched_rpc_refusals": verified_rpc,
        "matched_prior_owner_revisions": None
        if previous is None
        else _check_prior(previous, recovery, revisions),
        "independent_reference": "not_supplied"
        if path is None
        else "limited_to_matched_records",
    }
