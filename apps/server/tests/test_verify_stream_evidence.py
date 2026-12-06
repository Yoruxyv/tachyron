# Copyright (c) 2026 Hans Valerie
"""Check stream evidence without importing the observation producer."""

import json
from pathlib import Path
from typing import cast

import pytest

from scripts.verify_stream_evidence import verify_stream

_ID = "a" * 32
_DEPLOYMENT = "b" * 32
_SCOPE = "c" * 32
_DIGEST = "d" * 64
_REPEATED_SEQUENCE: list[list[object]] = [[10, _ID, _DIGEST], [10, _ID, _DIGEST]]


def _broker() -> dict[str, object]:
    return {
        "limit_records": 256,
        "limit_bytes": 16777216,
        "limit_ack_pending": 16,
        "limit_deliveries": 5,
        "retained": 2,
        "first_sequence": 10,
        "last_sequence": 12,
        "retained_bytes": 500,
        "pending": 2,
        "ack_pending": 0,
        "redelivered_pending": 0,
        "exhausted_advisories": None,
        "ack_floor": 9,
        "delivered_sequence": 9,
    }


def _audit() -> dict[str, object]:
    return {
        "status": "verified",
        "logical_backlog": 1,
        "first_sequence": 10,
        "through_sequence": 12,
        "records": {_ID: "pending"},
        "variant_counts": {_ID: 1},
        "broker_records": 2,
        "inventory": [[10, _ID, _DIGEST], [12, _ID, _DIGEST]],
        "duplicate_records": 1,
        "invalid_records": 0,
        "horizon_stable": True,
    }


def _data(broker: dict[str, object], audit: dict[str, object]) -> dict[str, object]:
    return {
        "mode": "stream",
        "clock_scope": _SCOPE,
        "observed_at_unix_seconds": 12,
        "broker_status": "observed",
        "broker_sampled_at_unix_seconds": 11,
        "provenance": {"deployment_id": _DEPLOYMENT},
        "broker": broker,
        "logical_backlog": audit,
        "rows": [],
        "stream_diagnostics": {
            "version": 1,
            "clock_scope": _SCOPE,
            "deployment_id": _DEPLOYMENT,
            "observed_at_unix_seconds": 12,
            "broker_status": "observed",
            "broker_sampled_at_unix_seconds": 11,
            "records": [],
            "omitted": 0,
        },
    }


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("retained", 4, "retained count"),
        ("ack_pending", 17, "ack_pending"),
        ("ack_floor", 10, "ACK and delivered"),
    ],
)
def test_contradictory_broker_observations(
    field: str, value: object, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        verify_stream(_data({**_broker(), field: value}, _audit()), None)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("through_sequence", 11, "outside watermark"),
        ("duplicate_records", 0, "duplicate retained"),
        ("logical_backlog", 2, "unsupported logical backlog"),
        ("horizon_stable", False, "audit coverage status"),
        ("inventory", _REPEATED_SEQUENCE, "duplicated"),
    ],
)
def test_contradictory_audit_claims(field: str, value: object, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        verify_stream(_data(_broker(), {**_audit(), field: value}), None)


def test_unstable_audit_cannot_claim_a_logical_total() -> None:
    audit: dict[str, object] = {
        **_audit(),
        "status": "partial",
        "horizon_stable": False,
    }
    with pytest.raises(ValueError, match="unsupported logical backlog"):
        verify_stream(_data(_broker(), audit), None)
    audit["logical_backlog"] = None
    checked = verify_stream(_data(_broker(), audit), None)
    assert checked is not None
    assert checked["independent"] is None


def test_reference_scope_and_independent_horizon(tmp_path: Path) -> None:
    reference: dict[str, object] = {
        "version": 1,
        "clock_scope": _SCOPE,
        "deployment_id": _DEPLOYMENT,
        "ledger_consistency": "LOCAL_SERIAL",
        "broker": _broker(),
        "inventory": _audit()["inventory"],
        "dispositions": _audit()["records"],
    }
    path = tmp_path / "stream.json"
    path.write_text(json.dumps(reference), encoding="utf-8")
    result = verify_stream(_data(_broker(), _audit()), path)
    assert result is not None
    assert result["independent"] == {
        "broker_state_matched": True,
        "retained_horizon_matched": True,
        "ingress_receipts_matched": 0,
        "terminal_rows_matched": 0,
    }
    reference["clock_scope"] = "0" * 32
    path.write_text(json.dumps(reference), encoding="utf-8")
    with pytest.raises(ValueError, match="independent reference scope"):
        verify_stream(_data(_broker(), _audit()), path)


def test_summary_cannot_bind_a_different_stream_deployment() -> None:
    evidence = _data(_broker(), _audit())
    evidence["stream_deployment_id"] = "0" * 32
    with pytest.raises(ValueError, match="summary deployment scope"):
        verify_stream(evidence, None)


def test_exhausted_redeliveries_are_independent_of_the_ack_pending_limit() -> None:
    broker: dict[str, object] = {**_broker(), "redelivered_pending": 17}
    result = verify_stream(_data(broker, _audit()), None)
    assert result is not None
    assert result["internal_consistency"] == "checked"


def test_repeated_logical_ids_cannot_exceed_observed_deliveries() -> None:
    evidence = _data(_broker(), _audit())
    evidence["stream_counts"] = {
        "deliveries": 1,
        "repeated_logical_ids": 2,
        "first_confirmations": 0,
    }
    with pytest.raises(ValueError, match="repeated delivery count"):
        verify_stream(evidence, None)


def _task(state: str, attempt: int, digest: str | None) -> dict[str, object]:
    return {
        "workload": _ID,
        "ordinal": 0,
        "state": state,
        "revision": attempt + 1,
        "attempt": attempt,
        "digest": digest,
    }


def _delivery_evidence(
    status: str, task: dict[str, object] | None
) -> dict[str, object]:
    evidence = _data(_broker(), _audit())
    view = cast("dict[str, object]", evidence["stream_diagnostics"])
    view["omitted"] = 1
    view["records"] = [
        [
            1,
            {
                "kind": "delivery",
                "status": status,
                "sequence": 10,
                "delivery_count": 2,
                "event": _ID,
                "generation": 0,
                "terminal": None if task is None else task["state"],
                "attempt": None if task is None else task["attempt"],
                "result_digest": None if task is None else task["digest"],
            },
        ]
    ]
    return evidence


@pytest.mark.parametrize("status", ["acknowledged", "ack_indeterminate"])
@pytest.mark.parametrize("wrong_ordinal", [False, True])
def test_ack_outcome_requires_exported_task(status: str, wrong_ordinal: bool) -> None:
    task = _task("succeeded", 1, _DIGEST)
    evidence = _delivery_evidence(status, task)
    if wrong_ordinal:
        evidence["rows"] = [{**task, "ordinal": 1}]
    with pytest.raises(ValueError, match="terminal observation missing ledger row"):
        verify_stream(evidence, None)


@pytest.mark.parametrize(
    "change",
    [{"state": "image_failed", "digest": None}, {"attempt": 2}, {"digest": "e" * 64}],
)
def test_ack_outcome_must_match_exported_task(change: dict[str, object]) -> None:
    task = _task("succeeded", 1, _DIGEST)
    evidence = _delivery_evidence("ack_indeterminate", task)
    evidence["rows"] = [{**task, **change, "revision": 3}]
    with pytest.raises(ValueError, match="verified terminal and ledger row"):
        verify_stream(evidence, None)


@pytest.mark.parametrize(
    ("state", "attempt", "digest", "match"),
    [
        ("succeeded", 0, _DIGEST, "state, attempt, and revision"),
        ("exhausted", 2, None, "state, attempt, and revision"),
        ("succeeded", 1, "g" * 64, "Invalid stream evidence identity"),
        ("image_failed", 0, _DIGEST, "unsuccessful stream result digest"),
    ],
)
def test_matching_ack_cannot_validate_an_impossible_task(
    state: str, attempt: int, digest: str | None, match: str
) -> None:
    task = _task(state, attempt, digest)
    evidence = _delivery_evidence("acknowledged", task)
    evidence["rows"] = [task]
    with pytest.raises(ValueError, match=match):
        verify_stream(evidence, None)


@pytest.mark.parametrize(
    ("status", "state", "attempt", "digest"),
    [
        ("acknowledged", "succeeded", 1, _DIGEST),
        ("ack_indeterminate", "succeeded", 2, _DIGEST),
        ("acknowledged", "exhausted", 3, None),
        ("acknowledged", "image_failed", 0, None),
        ("acknowledged", "cancelled", 0, None),
    ],
)
def test_matching_ack_outcome_in_partial_activity_window(
    status: str, state: str, attempt: int, digest: str | None
) -> None:
    task = _task(state, attempt, digest)
    evidence = _delivery_evidence(status, task)
    evidence["rows"] = [task]
    result = verify_stream(evidence, None)
    assert result is not None
    assert result["activity_records"] == 1
    assert result["activity_omitted"] == 1
    assert result["independent"] is None


@pytest.mark.parametrize(
    "status", ["delivered", "identity_conflict_retained", "processing_indeterminate"]
)
def test_unsettled_delivery_does_not_require_exported_task(status: str) -> None:
    result = verify_stream(_delivery_evidence(status, None), None)
    assert result is not None
    assert result["activity_records"] == 1


def test_ambiguous_exported_task_identity_is_rejected() -> None:
    task = _task("succeeded", 1, _DIGEST)
    evidence = _delivery_evidence("acknowledged", task)
    evidence["rows"] = [_task("cancelled", 0, None), task]
    with pytest.raises(ValueError, match="duplicate stream ledger row"):
        verify_stream(evidence, None)


def test_independent_terminal_match_without_activity(tmp_path: Path) -> None:
    task = _task("succeeded", 1, _DIGEST)
    reference: dict[str, object] = {
        "version": 1,
        "clock_scope": _SCOPE,
        "deployment_id": _DEPLOYMENT,
        "ledger_consistency": "LOCAL_SERIAL",
        "terminal_rows": [task],
    }
    path = tmp_path / "stream.json"
    path.write_text(json.dumps(reference), encoding="utf-8")
    evidence = _data(_broker(), _audit())
    evidence["rows"] = [task]
    result = verify_stream(evidence, path)
    assert result is not None
    assert result["activity_records"] == 0
    assert result["independent"] == {
        "broker_state_matched": False,
        "retained_horizon_matched": False,
        "ingress_receipts_matched": 0,
        "terminal_rows_matched": 1,
    }

    reference["terminal_rows"] = [{**task, "attempt": True}]
    path.write_text(json.dumps(reference), encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid stream evidence counter"):
        verify_stream(evidence, path)
