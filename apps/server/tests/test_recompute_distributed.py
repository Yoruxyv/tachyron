# Copyright (c) 2026 Hans Valerie
"""Exercise the offline verifier independently of the observation producer."""

import json
from pathlib import Path
from typing import cast

import pytest

from scripts.recompute_distributed import main


def _source(
    kind: str,
    authority: str,
    *,
    coverage: str | None = None,
    observed: float | None = None,
    reason: str | None = None,
) -> dict[str, object]:
    return {
        "kind": kind,
        "authority": authority,
        "status": "available" if reason is None else "unavailable",
        "freshness": "not_applicable"
        if kind != "runtime"
        else "fresh"
        if reason is None
        else "unknown",
        "observed_at_unix_seconds": observed,
        "coverage": coverage,
        "reason": reason,
    }


@pytest.fixture
def evidence() -> dict[str, object]:
    observer = "a" * 32
    return {
        "version": 1,
        "mode": "stream",
        "clock_scope": observer,
        "observed_at_unix_seconds": 100.0,
        "ledger_status": "observed",
        "ledger_age_seconds": 2.0,
        "ledger_coverage": "partial",
        "broker_status": "observed",
        "broker": {"pending": 0},
        "workers": [{"incarnation": "c" * 32}],
        "logical_backlog": {"status": "verified", "observed_at_unix_seconds": 90.0},
        "rows": [],
        "states": None,
        "attempts": None,
        "retries": None,
        "samples": [],
        "latency_intervals": [],
        "latencies": {},
        "node_resources": [],
        "provenance": {
            "schema_version": 1,
            "profile": "stream",
            "observer_scope": observer,
            "deployment_id": "b" * 32,
            "captured_at_unix_seconds": 100.0,
            "sources": {
                "configuration": _source(
                    "configuration", "operator_preview_config", coverage="configured"
                ),
                "ledger": _source(
                    "runtime",
                    "cassandra_task_ledger",
                    coverage="partial",
                    observed=98.0,
                ),
                "workers": _source(
                    "runtime",
                    "authenticated_worker_sessions",
                    coverage="bounded_sessions",
                    observed=98.0,
                ),
                "broker": _source(
                    "runtime",
                    "jetstream_consumer_and_stream",
                    coverage="transport_counters",
                    observed=99.0,
                ),
                "logical_backlog": _source(
                    "historical",
                    "paused_backlog_audit",
                    coverage="audited_watermark",
                    observed=90.0,
                ),
                "node_resources": _source(
                    "runtime", "container_cgroup_v2", reason="service_lifetime_unbound"
                ),
            },
        },
    }


def _run(
    evidence: dict[str, object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "export.json"
    path.write_text(json.dumps(evidence), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["recompute_distributed.py", str(path)])
    main()


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("provenance.deployment_id", None, "requires a deployment identity"),
        (
            "provenance.sources.ledger.authority",
            "container_cgroup_v2",
            "kind or authority",
        ),
        ("provenance.sources.workers.freshness", "stale", "Evidence mismatch"),
        (
            "provenance.sources.workers.observed_at_unix_seconds",
            97.0,
            "Evidence mismatch",
        ),
        (
            "provenance.sources.logical_backlog.observed_at_unix_seconds",
            91.0,
            "Evidence mismatch",
        ),
        ("provenance.sources.broker.coverage", "bounded_sessions", "Evidence mismatch"),
        ("provenance.captured_at_unix_seconds", 101.0, "Evidence mismatch"),
        ("ledger_age_seconds", 12.0, "Evidence mismatch"),
        ("workers", [], "Evidence mismatch"),
        ("broker", None, "Evidence mismatch"),
        ("logical_backlog", None, "Evidence mismatch"),
    ],
)
def test_contradictory_provenance_is_rejected_without_reference(
    evidence: dict[str, object],
    field: str,
    value: object,
    message: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    *parents, leaf = field.split(".")
    target = evidence
    for parent in parents:
        target = cast("dict[str, object]", target[parent])
    target[leaf] = value
    with pytest.raises(SystemExit) as rejected:
        _run(evidence, tmp_path, monkeypatch)
    assert rejected.value.code == 2
    assert message in capsys.readouterr().err


@pytest.mark.parametrize(
    "case", ["fresh", "stale", "unbound", "indeterminate", "legacy"]
)
def test_consistent_provenance_and_legacy_exports_are_accepted(
    evidence: dict[str, object],
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    provenance = cast("dict[str, object]", evidence["provenance"])
    sources = cast("dict[str, dict[str, object]]", provenance["sources"])
    if case == "stale":
        evidence.update(
            ledger_status="stale", ledger_age_seconds=12.0, broker_status="stale"
        )
        for name in ("ledger", "workers", "broker"):
            sources[name]["freshness"] = "stale"
    elif case == "unbound":
        provenance["deployment_id"] = None
        for name in ("ledger", "workers", "broker"):
            sources[name].update(
                status="unavailable",
                freshness="unknown",
                coverage=None,
                observed_at_unix_seconds=None,
                reason="deployment_identity_unavailable",
            )
    elif case == "indeterminate":
        evidence.update(
            ledger_status="indeterminate",
            workers=[],
            broker_status="unavailable",
            broker=None,
            logical_backlog={"status": "indeterminate"},
        )
        for name, observed in (
            ("ledger", 98.0),
            ("workers", None),
            ("logical_backlog", None),
        ):
            sources[name].update(
                status="indeterminate",
                coverage=None,
                observed_at_unix_seconds=observed,
                reason="unconfirmed_read",
                freshness="not_applicable" if name == "logical_backlog" else "unknown",
            )
        sources["broker"] = _source(
            "runtime", "jetstream_consumer_and_stream", reason="observation_missing"
        )
    elif case == "legacy":
        del evidence["provenance"]
    _run(evidence, tmp_path, monkeypatch)
    assert '"verified": true' in capsys.readouterr().out


def test_cli_separates_d5_from_uncorroborated_topology(
    evidence: dict[str, object],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workers = cast("list[dict[str, object]]", evidence["workers"])
    workers[0]["identity"] = "worker1"
    evidence["topology"] = {
        "version": 1,
        "source": "docker_inspect",
        "status": "observed",
        "deployment_id": "b" * 32,
        "observer_scope": evidence["clock_scope"],
        "project": "fixture",
        "captured_at": 99.0,
        "evaluated_at": 100.0,
        "services": [
            {"role": role, "container": None, "status": "missing"}
            for role in (
                "worker1",
                "worker2",
                "dashboard",
                "consumer",
                "broker",
                "stream-init",
            )
        ],
        "participation": [
            {
                "worker": "worker1",
                "successful_rows": 0,
                "matching_service": "unavailable",
            }
        ],
        "resources": [],
    }
    _run(evidence, tmp_path, monkeypatch)
    output = capsys.readouterr().out
    assert '"d5_measurements_verified": true' in output
    assert '"operator_snapshot": "reference_required"' in output
    assert '"verified":' not in output
