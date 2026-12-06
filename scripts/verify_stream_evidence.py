# Copyright (c) 2026 Hans Valerie
"""Corroborate JetStream diagnostics against independent retained observations."""

import json
from collections import Counter, defaultdict
from collections.abc import Mapping
from pathlib import Path
from typing import cast

if __package__:
    from .verify_recovery_evidence import check_task_attempt
else:
    from verify_recovery_evidence import check_task_attempt

_LIMITS = {
    "limit_records": 256,
    "limit_bytes": 16 * 1024 * 1024,
    "limit_ack_pending": 16,
    "limit_deliveries": 5,
}
_OFFERS = {
    "offered",
    "accepted",
    "rejected",
    "indeterminate",
    "capacity_refused",
    "producer_busy",
    "identity_conflict",
}
_DELIVERIES = {
    "delivered",
    "acknowledged",
    "ack_indeterminate",
    "invalid_event_retained",
    "identity_conflict_retained",
    "unresolved_retained",
    "capacity_deferred",
    "processing_indeterminate",
}
_TERMINAL = {"succeeded", "image_failed", "exhausted", "cancelled"}


def _record(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise TypeError("Expected a stream evidence object")
    return cast("dict[str, object]", value)


def _items(value: object, limit: int) -> list[object]:
    if not isinstance(value, list):
        raise TypeError("Expected stream evidence rows")
    rows = cast("list[object]", value)
    if len(rows) > limit:
        raise ValueError("Stream evidence exceeds its row limit")
    return rows


def _need(condition: bool, claim: str) -> None:
    if not condition:
        raise ValueError(f"Stream evidence mismatch: {claim}")


def _count(value: object) -> int:
    if type(value) is not int or not 0 <= value < 2**53:
        raise ValueError("Invalid stream evidence counter")
    return value


def _hex(value: object, length: int) -> str:
    if (
        not isinstance(value, str)
        or len(value) != length
        or any(c not in "0123456789abcdef" for c in value)
    ):
        raise ValueError("Invalid stream evidence identity")
    return value


def _check_broker(broker: object) -> None:
    if broker is None:
        return
    observed = _record(broker)
    _need(
        all(observed.get(key) == cap for key, cap in _LIMITS.items()),
        "configured broker bounds",
    )
    retained = _count(observed["retained"])
    first, last = _count(observed["first_sequence"]), _count(observed["last_sequence"])
    _need(
        retained <= min(256, max(0, last - first + 1)),
        "retained count and sequence range",
    )
    for field, limit in (
        ("retained_bytes", _LIMITS["limit_bytes"]),
        ("pending", 256),
        ("ack_pending", 16),
        ("exhausted_advisories", 256),
    ):
        value = observed[field]
        if field != "exhausted_advisories" or value is not None:
            _need(_count(value) <= limit, f"broker {field}")
    _count(observed["redelivered_pending"])
    floor, delivered = observed["ack_floor"], observed["delivered_sequence"]
    if floor is not None and delivered is not None:
        _need(
            _count(floor) <= _count(delivered), "consumer ACK and delivered sequences"
        )


def _inventory(audit: Mapping[str, object]) -> dict[str, set[str]]:
    first, last = _count(audit["first_sequence"]), _count(audit["through_sequence"])
    scanned = _items(audit["inventory"], 256)
    _need(
        first <= last + 1 and len(scanned) == audit["broker_records"],
        "audit watermark and coverage",
    )
    groups: defaultdict[str, set[str]] = defaultdict(set)
    prior, invalid = first - 1, 0
    for item in scanned:
        sequence, key, digest = _items(item, 3)
        number = _count(sequence)
        _need(
            first <= number <= last and number > prior and number > 0,
            "audit sequence outside watermark or duplicated",
        )
        prior = number
        if key is None:
            _need(digest is None, "malformed record identity")
            invalid += 1
        else:
            groups[_hex(key, 32)].add(_hex(digest, 64))
    _need(invalid == audit["invalid_records"], "invalid record count")
    return dict(groups)


def _check_audit(value: object) -> None:
    if value is None:
        return
    audit = _record(value)
    status = audit["status"]
    if status in ("running", "indeterminate"):
        _need(audit.get("logical_backlog") is None, "unsupported logical backlog")
        return
    groups = _inventory(audit)
    _need(
        audit["duplicate_records"]
        == _count(audit["broker_records"])
        - _count(audit["invalid_records"])
        - sum(map(len, groups.values())),
        "duplicate retained record count",
    )
    dispositions = _record(audit["records"])
    _need(groups.keys() == dispositions.keys(), "audit distinct logical IDs")
    _need(
        {key: len(values) for key, values in groups.items()} == audit["variant_counts"],
        "audit identity variants",
    )
    _need(
        all(
            value in ("terminal", "pending", "unknown", "conflict")
            for value in dispositions.values()
        ),
        "audit dispositions",
    )
    counts = Counter(dispositions.values())
    complete = audit["horizon_stable"] is True and counts["unknown"] == 0
    _need(type(audit["horizon_stable"]) is bool, "audit horizon stability")
    _need(status == ("verified" if complete else "partial"), "audit coverage status")
    _need(
        audit["logical_backlog"] == (counts["pending"] if complete else None),
        "unsupported logical backlog",
    )


def _check_offer(row: Mapping[str, object]) -> None:
    status = row["status"]
    _need(status in _OFFERS and _count(row["generation"]) < 2**31, "producer outcome")
    _need(
        type(row["replay"]) is bool and type(row["first_confirmation"]) is bool,
        "producer intent",
    )
    if status == "accepted":
        _need(_count(row["sequence"]) > 0, "accepted broker sequence")
        _hex(row["event"], 32)
    else:
        _need(
            row["sequence"] is None and row["first_confirmation"] is False,
            "unconfirmed producer receipt",
        )


def _check_delivery(
    row: Mapping[str, object], ledger: Mapping[str, dict[str, object]]
) -> None:
    status = row["status"]
    _need(
        status in _DELIVERIES
        and _count(row["sequence"]) > 0
        and 1 <= _count(row["delivery_count"]) <= 5,
        "delivery metadata",
    )
    if status != "invalid_event_retained":
        _hex(row["event"], 32)
        _need(_count(row["generation"]) < 2**31, "delivery generation")
    if status not in ("acknowledged", "ack_indeterminate"):
        _need(
            all(row[key] is None for key in ("terminal", "attempt", "result_digest")),
            "unverified delivery outcome",
        )
        return
    matching = ledger.get(_hex(row["event"], 32))
    if matching is None:
        raise ValueError(
            "Stream evidence mismatch: terminal observation missing ledger row"
        )
    _need(
        row["terminal"] in _TERMINAL
        and (row["terminal"], _count(row["attempt"]), row["result_digest"])
        == (matching["state"], matching["attempt"], matching["digest"]),
        "verified terminal and ledger row",
    )


def _check_terminal_task(row: Mapping[str, object]) -> None:
    state = row["state"]
    if state not in _TERMINAL:
        return
    check_task_attempt(state, _count(row["attempt"]), _count(row["revision"]))
    if state == "succeeded":
        _hex(row["digest"], 64)
    else:
        _need(row["digest"] is None, "unsuccessful stream result digest")


def _ledger_rows(data: object) -> dict[str, dict[str, object]]:
    ledger: dict[str, dict[str, object]] = {}
    for row in map(_record, _items(data, 256)):
        if _count(row["ordinal"]) != 0:
            continue
        key = _hex(row["workload"], 32)
        _need(key not in ledger, "duplicate stream ledger row")
        _check_terminal_task(row)
        ledger[key] = row
    return ledger


def _activity(
    window: Mapping[str, object], ledger: Mapping[str, dict[str, object]]
) -> list[dict[str, object]]:
    previous = 0.0
    rows: list[dict[str, object]] = []
    for record in _items(window["records"], 128):
        age, values = _items(record, 2)
        if (
            isinstance(age, bool)
            or not isinstance(age, (int, float))
            or not previous <= age < 2**53
        ):
            raise ValueError("Invalid stream observer clock")
        previous = age
        row = _record(values)
        if row["kind"] == "offer":
            _check_offer(row)
        elif row["kind"] == "delivery":
            _check_delivery(row, ledger)
        else:
            raise ValueError("Invalid stream activity kind")
        rows.append(row)
    return rows


def _check_activity_counts(counts: object, rows: list[dict[str, object]]) -> None:
    if counts is None:
        return
    reported = _record(counts)
    delivered = _count(reported["deliveries"])
    first = _count(reported["first_confirmations"])
    _need(
        _count(reported["repeated_logical_ids"]) <= delivered, "repeated delivery count"
    )
    _need(
        sum(row["kind"] == "delivery" and row["status"] == "delivered" for row in rows)
        <= delivered,
        "observed delivery count",
    )
    _need(
        len(
            {
                row["event"]
                for row in rows
                if row["kind"] == "offer" and row["first_confirmation"] is True
            }
        )
        <= first
        <= 128,
        "first confirmation count",
    )


def _read_reference(path: Path, view: Mapping[str, object]) -> dict[str, object]:
    with path.open("rb") as stream:
        raw = stream.read(262145)
    if len(raw) > 262144:
        raise ValueError("Stream reference exceeds 256 KiB")
    source = _record(json.loads(raw))
    _need(
        source["version"] == 1
        and _hex(source["deployment_id"], 32) == view["deployment_id"]
        and source["clock_scope"] == view["clock_scope"],
        "independent reference scope",
    )
    if "inventory" in source or "terminal_rows" in source:
        _need(
            source.get("ledger_consistency") == "LOCAL_SERIAL",
            "independent ledger consistency",
        )
    return source


def _corroborate(
    source: Mapping[str, object],
    data: Mapping[str, object],
    activity: list[dict[str, object]],
    ledger: Mapping[str, dict[str, object]],
) -> dict[str, object]:
    broker_checked = "broker" in source
    if broker_checked:
        _need(
            source["broker"] is not None and source["broker"] == data["broker"],
            "independent broker state",
        )
    audit_checked = "inventory" in source
    if audit_checked:
        audit = _record(data["logical_backlog"])
        _need(
            source["inventory"] == audit["inventory"]
            and source["dispositions"] == audit["records"],
            "independent retained horizon",
        )
    receipts = {
        (row["event"], row["sequence"])
        for row in activity
        if row["kind"] == "offer" and row["status"] == "accepted"
    }
    expected = {
        (_hex(row["event"], 32), _count(row["sequence"]))
        for row in map(_record, _items(source.get("receipts", []), 128))
    }
    _need(expected <= receipts, "independent ingress receipts")
    terminal = _corroborate_terminal(
        ledger, _items(source.get("terminal_rows", []), 256)
    )
    return {
        "broker_state_matched": broker_checked,
        "retained_horizon_matched": audit_checked,
        "ingress_receipts_matched": len(expected),
        "terminal_rows_matched": terminal,
    }


def _corroborate_terminal(
    ledger: Mapping[str, dict[str, object]], references: list[object]
) -> int:
    matches: set[str] = set()
    for value in references:
        row = _record(value)
        key = _hex(row["workload"], 32)
        exported = ledger.get(key)
        if exported is None:
            continue
        _need(
            row["state"] in _TERMINAL
            and (
                row["state"],
                _count(row["revision"]),
                _count(row["attempt"]),
                row["digest"],
            )
            == (
                exported["state"],
                exported["revision"],
                exported["attempt"],
                exported["digest"],
            ),
            "independent terminal row",
        )
        matches.add(key)
    return len(matches)


def verify_stream(
    data: Mapping[str, object], path: Path | None
) -> dict[str, object] | None:
    """Separate internal consistency from an operator's independent references."""
    if "stream_diagnostics" not in data and path is None:
        return None
    view = _record(data["stream_diagnostics"])
    provenance = _record(data["provenance"])
    _need(
        view["version"] == 1
        and data["mode"] == "stream"
        and view["deployment_id"] == provenance["deployment_id"],
        "deployment and profile",
    )
    _need(
        data.get("stream_deployment_id", view["deployment_id"])
        == view["deployment_id"],
        "summary deployment scope",
    )
    _need(
        view["clock_scope"] == data["clock_scope"]
        and view["observed_at_unix_seconds"] == data["observed_at_unix_seconds"],
        "observer scope or timestamp",
    )
    _need(view["broker_status"] == data["broker_status"], "broker availability")
    _need(
        view["broker_sampled_at_unix_seconds"]
        == data["broker_sampled_at_unix_seconds"],
        "broker capture timestamp",
    )
    _check_broker(data["broker"])
    _check_audit(data["logical_backlog"])
    ledger = _ledger_rows(data["rows"])
    activity = _activity(view, ledger)
    _check_activity_counts(data.get("stream_counts"), activity)
    return {
        "scope": "historical",
        "internal_consistency": "checked",
        "activity_records": len(activity),
        "activity_omitted": _count(view["omitted"]),
        "independent": None
        if path is None
        else _corroborate(_read_reference(path, view), data, activity, ledger),
    }
