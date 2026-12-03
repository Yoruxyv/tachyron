# Copyright (c) 2026 Hans Valerie
"""Exercise the public liveness contract without starting a network server."""

from pathlib import Path

import pytest

from tachyron.api import create_app
from tachyron.jobs.coordinator import Settings
from tests.job_helpers import local_client


def test_health_reports_process_liveness(tmp_path: Path) -> None:
    """Check health reports process liveness.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
    """
    with local_client(create_app(Settings(data_dir=tmp_path / "history"))) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [("POST", "/health", 405), ("GET", "/api/unknown", 404)],
)
def test_unsupported_requests_are_not_reported_healthy(
    tmp_path: Path, method: str, path: str, status: int
) -> None:
    """Check unsupported requests are not reported healthy.

    Args:
        tmp_path: Pytest-managed temporary workspace for the case.
        method: Method supplied by the current test fixture.
        path: Path supplied to the filesystem check or reader.
        status: HTTP response status or code expected by the caller.
    """
    with local_client(create_app(Settings(data_dir=tmp_path / "history"))) as client:
        response = client.request(method, path)

    assert response.status_code == status
