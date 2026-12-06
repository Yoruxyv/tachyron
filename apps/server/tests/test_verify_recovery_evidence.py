# Copyright (c) 2026 Hans Valerie
"""Exercise the independently verified scope and revision invariants."""

import json
from pathlib import Path

import pytest

from scripts.verify_recovery_evidence import verify_recovery

_SCOPE = "a" * 32
_DEPLOYMENT = "b" * 32
_TASK: dict[str, object] = {"workload": "c" * 32, "ordinal": 0}
_OLD = "d" * 32
_NEW = "e" * 32


def _export(changes: dict[str, object] | None = None) -> dict[str, object]:
    owner: dict[str, object] = {
        "worker": "worker1",
        "attempt": 1,
        "owner_boot": _OLD,
        "incarnation": "1" * 32,
    }
    transition: dict[str, object] = {
        **_TASK,
        **owner,
        "revision": 3,
        "previous_revision": 2,
        "previous_attempt": 1,
        "before_state": "active",
        "after_state": "queued",
        "reason": "coordinator_recovery",
        "clock_scope": _SCOPE,
        "boot": _NEW,
        "previous_owner_boot": _OLD,
        "elapsed_seconds": 0.25,
    }
    return {
        "clock_scope": _SCOPE,
        "mode": "batch",
        "ledger_status": "observed",
        "provenance": {"deployment_id": _DEPLOYMENT},
        "transitions": [{**transition, **(changes or {})}],
        "rows": [{**_TASK, **owner, "state": "queued", "revision": 3, "digest": None}],
        "recovery": {
            "version": 1,
            "profile": "batch",
            "deployment_id": _DEPLOYMENT,
            "clock_scope": _SCOPE,
            "ledger_status": "observed",
            "stale_uploads": [],
            "stale_uploads_omitted": 0,
            "transitions_omitted": 0,
        },
    }


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"previous_revision": 1}, "nonconsecutive revision"),
        ({"clock_scope": "9" * 32}, "cross-clock recovery interval"),
        ({"boot": _OLD}, "previous coordinator boot"),
        ({"incarnation": "9" * 32}, "ledger row and transition identity"),
        ({"attempt": 2}, "attempt progression"),
        ({"elapsed_seconds": -1}, "clock reading"),
    ],
)
def test_contradictory_recovery_claims_fail(
    changes: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        verify_recovery(_export(changes), None)


@pytest.mark.parametrize(
    ("state", "reason"), [("active", "lease_renewed"), ("succeeded", "succeeded")]
)
def test_transition_rejects_zero_attempt_without_an_owner(
    state: str, reason: str
) -> None:
    evidence = _export(
        {
            "after_state": state,
            "reason": reason,
            "attempt": 0,
            "previous_attempt": 0,
            "worker": "",
            "owner_boot": "",
            "previous_owner_boot": "",
            "incarnation": "",
        }
    )
    evidence["rows"] = []
    with pytest.raises(ValueError, match="state, attempt, and revision"):
        verify_recovery(evidence, None)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"worker": ""}, "assigned worker identity"),
        ({"incarnation": ""}, "assigned worker incarnation"),
        ({"owner_boot": "", "previous_owner_boot": ""}, "assigned owner boot"),
        (
            {
                "before_state": "queued",
                "reason": "claimed",
                "attempt": 2,
                "owner_boot": _NEW,
                "lease_until_ms": 1,
                "previous_owner_boot": "",
            },
            "assigned owner boot",
        ),
    ],
)
def test_attempt_requires_complete_ownership_without_a_predecessor(
    changes: dict[str, object],
    message: str,
) -> None:
    fields: dict[str, object] = {
        "after_state": "active",
        "reason": "lease_renewed",
        **changes,
    }
    evidence = _export(fields)
    evidence["rows"] = []
    with pytest.raises(ValueError, match=message):
        verify_recovery(evidence, None)


@pytest.mark.parametrize("state", ["active", "succeeded", "exhausted"])
def test_ledger_row_rejects_impossible_unassigned_state_without_history(
    state: str,
) -> None:
    data = _export()
    data["rows"] = [
        {
            **_TASK,
            "state": state,
            "revision": 3,
            "attempt": 0,
            "worker": "",
            "owner_boot": None,
            "incarnation": None,
        }
    ]
    data["transitions"] = []
    with pytest.raises(ValueError, match="state, attempt, and revision"):
        verify_recovery(data, None)


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ("queued", None),
        ("image_failed", "invalid_input"),
        ("cancelled", "operator_cancelled"),
        ("cancelled", "recovered_cancellation"),
    ],
)
def test_legitimate_unassigned_rows(state: str, reason: str | None) -> None:
    evidence = _export(
        {
            "before_state": "queued",
            "after_state": state,
            "reason": reason,
            "revision": 1,
            "previous_revision": 0,
            "attempt": 0,
            "previous_attempt": 0,
            "worker": "",
            "owner_boot": "",
            "previous_owner_boot": "",
            "incarnation": "",
        }
    )
    evidence["rows"] = [
        {
            **_TASK,
            "state": state,
            "revision": 0 if reason is None else 1,
            "attempt": 0,
            "worker": "",
            "owner_boot": None,
            "incarnation": None,
        }
    ]
    if reason is None:
        evidence["transitions"] = []
    checked = verify_recovery(evidence, None)
    assert checked is not None
    assert checked["transitions_observed"] == (0 if reason is None else 1)


def test_terminal_row_can_retain_its_previous_coordinator_with_no_history() -> None:
    evidence = _export()
    evidence["rows"] = [
        {
            **_TASK,
            "state": "succeeded",
            "revision": 4,
            "attempt": 2,
            "worker": "worker1",
            "owner_boot": _OLD,
            "incarnation": "1" * 32,
        }
    ]
    evidence["transitions"] = []
    checked = verify_recovery(evidence, None)
    assert checked is not None
    assert checked["transitions_observed"] == 0


def test_reference_only_corroborates_matching_records(tmp_path: Path) -> None:
    data = _export()
    internal = verify_recovery(data, None)
    assert internal is not None
    assert internal["matched_serial_revisions"] == 0
    assert internal["independent_reference"] == "not_supplied"
    reference: dict[str, object] = {
        "version": 1,
        "profile": "batch",
        "deployment_id": _DEPLOYMENT,
        "consistency": "LOCAL_SERIAL",
        "rows": data["rows"],
    }
    path = tmp_path / "serial.json"
    path.write_text(json.dumps(reference), encoding="utf-8")
    independent = verify_recovery(data, path)
    assert independent is not None
    assert independent["scope"] == "historical"
    assert independent["matched_serial_revisions"] == 1
    reference["deployment_id"] = "0" * 32
    path.write_text(json.dumps(reference), encoding="utf-8")
    with pytest.raises(ValueError, match="reference deployment or profile"):
        verify_recovery(data, path)


def test_predecessor_join_uses_revision_across_observer_clocks(tmp_path: Path) -> None:
    earlier = _export()
    old_scope = "7" * 32
    earlier["clock_scope"] = old_scope
    earlier["recovery"] = {
        "version": 1,
        "profile": "batch",
        "deployment_id": _DEPLOYMENT,
        "clock_scope": old_scope,
        "ledger_status": "observed",
    }
    earlier["transitions"] = []
    owner: dict[str, object] = {
        **_TASK,
        "revision": 2,
        "state": "active",
        "attempt": 1,
        "worker": "worker1",
        "owner_boot": _OLD,
        "incarnation": "1" * 32,
    }
    earlier["rows"] = [owner]
    path = tmp_path / "previous.json"
    path.write_text(json.dumps(earlier), encoding="utf-8")
    result = verify_recovery(_export(), None, path)
    assert result is not None
    assert result["matched_prior_owner_revisions"] == 1
    owner["owner_boot"] = "9" * 32
    path.write_text(json.dumps(earlier), encoding="utf-8")
    with pytest.raises(ValueError, match="previous coordinator owner and revision"):
        verify_recovery(_export(), None, path)
