# Copyright (c) 2026 Hans Valerie
"""Check grant expiry, single consumption and the local HTTP boundary."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from fastapi.testclient import TestClient

from tachyron import api
from tachyron.distributed import dashboard_grant
from tachyron.distributed.observations import Observations
from tachyron.distributed.runtime import Preview
from tachyron.settings import Settings

_PATH = "/api/distributed/v1/dashboard-grant"
_ORIGIN = "http://127.0.0.1:8000"
_MARKER = {"X-Tachyron-Request": "1"}
_TOKEN = "synthetic-dashboard-token-" * 2


def test_grant_expiry_replacement_and_concurrent_consumption(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(dashboard_grant, "monotonic", lambda: 1)
    slot = dashboard_grant.DashboardGrant()
    first = slot.issue()
    second = slot.issue()
    assert first != second
    assert not slot.consume(f"Bearer {first}")
    with ThreadPoolExecutor(max_workers=2) as clients:
        outcomes = clients.map(slot.consume, [f"Bearer {second}"] * 2)
        assert sorted(outcomes) == [False, True]
    third = slot.issue()
    monkeypatch.setattr(dashboard_grant, "monotonic", lambda: 61)
    assert not slot.consume(f"Bearer {third}")


def test_grant_http_checks_ownership_target_origin_and_token_generation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "operator.token"
    path.write_text(_TOKEN, encoding="ascii")
    slot = dashboard_grant.DashboardGrant()
    preview = SimpleNamespace(
        config=SimpleNamespace(mode="batch", operator_token_file=path),
        obs=Observations("batch", (), "deployment-fixture"),
        operator_key=sha256(_TOKEN.encode()).digest(),
        dashboard_grant=slot,
        authorized=lambda authorization: authorization == f"Bearer {_TOKEN}",
        close=lambda: None,
    )

    def load(_path: Path) -> Preview:
        return cast("Preview", preview)

    monkeypatch.setattr(api, "load_preview", load)
    settings = Settings(data_dir=tmp_path / "state", distributed_config=path)
    with TestClient(api.create_app(settings), base_url=_ORIGIN) as client:
        summary_path = "/api/distributed/v1/summary"
        mode_header = "X-Tachyron-Deployment-Mode"
        challenge = client.get(summary_path, headers=_MARKER)
        assert challenge.status_code == 401
        assert challenge.headers[mode_header] == "batch"
        target = client.get(_PATH, headers=_MARKER).json()["target"]
        refused = client.post(_PATH, headers=_MARKER)
        assert refused.status_code == 401
        assert mode_header not in refused.headers
        issue = {**_MARKER, "Authorization": f"Bearer {_TOKEN}"}
        assert client.post(_PATH, headers=issue).status_code == 409
        issue["X-Tachyron-Dashboard-Target"] = target
        issued = client.post(_PATH, headers=issue)
        assert issued.status_code == 200
        assert issued.headers["cache-control"] == "no-store"
        grant = issued.json()["grant"]
        assert _TOKEN not in issued.text
        path_ = _PATH + "/redeem"
        capability = {"Authorization": f"Bearer {grant}"}
        browser = {**_MARKER, **capability, "Origin": _ORIGIN}
        workload_refusal = client.get(summary_path, headers=browser)
        assert workload_refusal.status_code == 401
        assert mode_header not in workload_refusal.headers
        for headers in (
            {**capability, "Origin": _ORIGIN},
            {**browser, "Origin": "https://example.org"},
            {**browser, "Sec-Fetch-Site": "cross-site"},
            {**_MARKER, **capability},
            {**browser, "Host": "example.org"},
        ):
            assert client.post(path_, headers=headers).status_code == 403
        redeemed = client.post(path_, headers=browser)
        assert redeemed.json() == {"token": _TOKEN}
        assert redeemed.headers["cache-control"] == "no-store"
        denied = client.post(path_, headers=browser)
        assert denied.status_code == 401
        assert _TOKEN not in denied.text
        assert grant not in denied.text

        second = client.post(_PATH, headers=issue).json()["grant"]
        path.write_text("rotated-" + _TOKEN, encoding="ascii")
        browser["Authorization"] = f"Bearer {second}"
        assert client.post(path_, headers=browser).status_code == 401
        preview.dashboard_grant = dashboard_grant.DashboardGrant()
        preview.obs = Observations("batch", (), "deployment-fixture")
        assert client.get(_PATH, headers=_MARKER).json()["target"] != target
        assert client.post(_PATH, headers=issue).status_code == 409
        assert client.post(path_, headers=browser).status_code == 401
        preview.obs.deployment_id = None
        assert client.get(_PATH, headers=_MARKER).status_code == 409
