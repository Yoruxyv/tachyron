# Copyright (c) 2026 Hans Valerie
"""Check grant expiry, single consumption and the local HTTP boundary."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from hmac import digest
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from fastapi.testclient import TestClient

from tachyron import api
from tachyron.distributed import dashboard_grant, dashboard_session
from tachyron.distributed.dashboard_session import proof_message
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


@pytest.mark.parametrize("expired_at", [16, 301, 1801])
def test_managed_session_rejects_expired_proof_or_session(
    monkeypatch: pytest.MonkeyPatch, expired_at: int
) -> None:
    monkeypatch.setattr(dashboard_session, "monotonic", lambda: 0)
    session = dashboard_session.DashboardSession()
    key = bytes(range(32))
    identifier, token = session.start(key)
    nonce = session.challenge(identifier)
    assert nonce is not None
    proof = digest(key, dashboard_session.proof_message(identifier, nonce), "sha256")
    if expired_at == 1801:
        for touch in range(240, 1801, 240):
            monkeypatch.setattr(
                dashboard_session, "monotonic", lambda touch=touch: touch
            )
            assert session.authorized(f"Bearer {token}")
        nonce = session.challenge(identifier)
        assert nonce is not None
        proof = digest(
            key, dashboard_session.proof_message(identifier, nonce), "sha256"
        )
    monkeypatch.setattr(dashboard_session, "monotonic", lambda: expired_at)
    assert session.restore(identifier, proof) is None
    assert session.authorized(f"Bearer {token}") == (expired_at == 16)


def test_managed_session_http_restoration_and_revocation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "operator.token"
    path.write_text(_TOKEN, encoding="ascii")
    slot = dashboard_grant.DashboardGrant()
    preview = SimpleNamespace(
        config=SimpleNamespace(mode="batch", operator_token_file=path),
        obs=Observations("batch", (), "managed-session-fixture"),
        operator_key=sha256(_TOKEN.encode()).digest(),
        dashboard_grant=slot,
        authorized=lambda authorization: authorization == f"Bearer {_TOKEN}",
        start=lambda: True,
        close=lambda: None,
    )

    def load(_path: Path) -> Preview:
        return cast("Preview", preview)

    monkeypatch.setattr(api, "load_preview", load)
    settings = Settings(data_dir=tmp_path / "state", distributed_config=path)
    with TestClient(api.create_app(settings), base_url=_ORIGIN) as client:
        key = bytes(range(32))
        browser = {**_MARKER, "Origin": _ORIGIN, "Sec-Fetch-Site": "same-origin"}
        registration = {
            **browser,
            "Authorization": f"Bearer {slot.issue()}",
            "X-Tachyron-Session-Key": key.hex(),
        }
        redeem = _PATH + "/redeem"
        assert (
            client.post(
                redeem, headers={**registration, "Origin": "http://127.0.0.1:4173"}
            ).status_code
            == 403
        )
        response = client.post(redeem, headers=registration)
        assert response.status_code == 200
        assert _TOKEN not in response.text
        assert key.hex() not in response.text
        access = response.json()["token"]
        identifier: str = response.json()["session"]
        original = {**browser, "Authorization": f"Bearer {access}"}
        assert client.post(_PATH, headers=original).status_code == 401
        action = "/api/distributed/v1/start"
        assert client.post(action, headers=original).is_success
        assert (
            client.post(
                action, headers={**_MARKER, "Authorization": f"Bearer {access}"}
            ).status_code
            == 401
        )
        assert (
            client.post(
                action, headers={**original, "Host": "127.0.0.1:4173"}
            ).status_code
            == 401
        )
        session_headers = {**browser, "X-Tachyron-Session": identifier}
        session_path = "/api/distributed/v1/dashboard-session"
        challenge = session_path + "/challenge"
        restore = session_path + "/restore"
        assert (
            client.post(
                challenge, headers={**session_headers, "X-Tachyron-Session": "0" * 32}
            ).status_code
            == 401
        )
        assert (
            client.post(
                challenge, headers={**session_headers, "Sec-Fetch-Site": "same-site"}
            ).status_code
            == 403
        )
        assert (
            client.post(
                challenge,
                headers={**session_headers, "Origin": "http://127.0.0.1:4173"},
            ).status_code
            == 403
        )
        nonce = client.post(challenge, headers=session_headers).json()["nonce"]
        proof = digest(key, proof_message(identifier, nonce), "sha256").hex()
        signed = {**session_headers, "X-Tachyron-Session-Proof": proof}
        assert (
            client.post(
                restore, headers={**signed, "X-Tachyron-Session-Proof": "0" * 64}
            ).status_code
            == 401
        )
        assert client.post(restore, headers=signed).status_code == 401
        nonce = client.post(challenge, headers=session_headers).json()["nonce"]
        signed["X-Tachyron-Session-Proof"] = digest(
            key, proof_message(identifier, nonce), "sha256"
        ).hex()
        restored = client.post(restore, headers=signed)
        assert restored.status_code == 200
        assert restored.headers["cache-control"] == "no-store"
        assert client.post(restore, headers=signed).status_code == 401
        assert client.post(action, headers=original).status_code == 401
        renewed = {**browser, "Authorization": f"Bearer {restored.json()['token']}"}
        assert client.post(action, headers=renewed).is_success
        path.write_text("rotated-" + _TOKEN, encoding="ascii")
        assert client.post(action, headers=renewed).status_code == 401
        path.write_text(_TOKEN, encoding="ascii")
        assert client.post(action, headers=renewed).status_code == 401
        assert client.post(challenge, headers=session_headers).status_code == 401
