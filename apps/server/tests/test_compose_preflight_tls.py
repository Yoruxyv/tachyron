# Copyright (c) 2026 Hans Valerie
"""Exercise the operator's actual in-memory mTLS checks with ephemeral identities."""

import json
import socket
import traceback
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from scripts import preflight_config as config

SENTINEL = "preflight-tls-private-sentinel"


def issue(
    name: str,
    key: ec.EllipticCurvePrivateKey,
    *,
    issuer: tuple[x509.Certificate, ec.EllipticCurvePrivateKey] | None = None,
    san: str | None = None,
    expired: bool = False,
) -> x509.Certificate:
    """Sign a disposable CA or leaf with a validity window relative to the test."""
    now = datetime.now(UTC)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer[0].subject if issuer else subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=2))
        .not_valid_after(now + timedelta(days=-1 if expired else 1))
        .add_extension(
            x509.BasicConstraints(ca=issuer is None, path_length=None), critical=True
        )
    )
    if san is not None:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName(san)]), critical=False
        )
    return builder.sign(issuer[1] if issuer else key, hashes.SHA256())


def make_tls_fixture(root: Path, role: str, scenario: str) -> config.Model:
    """Write only synthetic TLS files under a caller-owned temporary directory."""
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca = issue(f"{SENTINEL}-trusted", ca_key)
    foreign_key = ec.generate_private_key(ec.SECP256R1())
    foreign_ca = issue(f"{SENTINEL}-foreign", foreign_key)
    worker_key = ec.generate_private_key(ec.SECP256R1())
    worker_leaf: x509.Certificate | None = None
    services: config.Model = {}
    pins: dict[str, str] = {}
    for name in (role, "worker1", "worker2"):
        folder = root / ("coordinator" if name == role else name)
        folder.mkdir(parents=True)
        (folder / "ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
        reuse_worker_key = name == "worker2" and scenario in {
            "duplicate-file",
            "alternate-encoding",
        }
        key = (
            worker_key
            if name == "worker1" or reuse_worker_key
            else ec.generate_private_key(ec.SECP256R1())
        )
        untrusted = (scenario == "untrusted-server" and name == role) or (
            scenario == "untrusted-worker" and name == "worker2"
        )
        leaf = issue(
            role if name == role else f"{SENTINEL}-{name}",
            key,
            issuer=(foreign_ca, foreign_key) if untrusted else (ca, ca_key),
            san=("wrong-host" if scenario == "wrong-san" else role)
            if name == role
            else None,
            expired=(scenario == "expired-server" and name == role)
            or (scenario == "expired-worker" and name == "worker2"),
        )
        if name == "worker1":
            worker_leaf = leaf
        if name == "worker2" and scenario == "duplicate-leaf":
            assert worker_leaf is not None
            leaf, key = worker_leaf, worker_key
        if name == "worker2" and scenario == "wrong-key":
            key = ec.generate_private_key(ec.SECP256R1())
        encoding = serialization.PrivateFormat.PKCS8
        if name == "worker2" and scenario == "alternate-encoding":
            encoding = serialization.PrivateFormat.TraditionalOpenSSL
        (folder / "key.pem").write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM, encoding, serialization.NoEncryption()
            )
        )
        (folder / "cert.pem").write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
        if name != role:
            pins[name] = leaf.fingerprint(hashes.SHA256()).hex()
        services[name] = {
            "volumes": [
                {
                    "target": "/tls",
                    "source": str(folder),
                    "type": "bind",
                    "read_only": True,
                }
            ]
        }
    if scenario == "wrong-pin":
        pins["worker2"] = "0" * 64
    (root / "coordinator" / "allow.json").write_text(json.dumps(pins), encoding="ascii")
    return services


@pytest.mark.parametrize(
    ("role", "scenario"),
    [
        ("coordinator", "valid"),
        ("consumer", "valid"),
        ("coordinator", "alternate-encoding"),
    ],
)
def test_preflight_tls_accepts_valid_mtls_without_a_listener(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    scenario: str,
) -> None:
    services = make_tls_fixture(tmp_path, role, scenario)
    listener = Mock(side_effect=AssertionError("TLS validation must stay in memory"))
    monkeypatch.setattr(socket, "socket", listener)
    if scenario == "alternate-encoding":
        first, second = (
            (tmp_path / worker / "key.pem").read_bytes()
            for worker in ("worker1", "worker2")
        )
        assert first != second
        first_key = serialization.load_pem_private_key(first, password=None)
        second_key = serialization.load_pem_private_key(second, password=None)
        assert first_key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        ) == second_key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    config.check_tls(services, role)
    listener.assert_not_called()


@pytest.mark.parametrize(
    "scenario",
    [
        "wrong-san",
        "untrusted-server",
        "untrusted-worker",
        "expired-server",
        "expired-worker",
        "wrong-key",
        "wrong-pin",
        "duplicate-leaf",
        "duplicate-file",
    ],
)
def test_preflight_tls_refuses_invalid_identity_with_sanitized_error(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    scenario: str,
) -> None:
    root = tmp_path / SENTINEL
    services = make_tls_fixture(root, "coordinator", scenario)
    with pytest.raises(
        config.ConfigError,
        match=r"^Check TLS files, key pairs, trusted chains, target SAN and distinct worker pins\.$",
    ) as error:
        config.check_tls(services, "coordinator")
    assert SENTINEL not in "".join(traceback.format_exception(error.value))
    assert capsys.readouterr() == ("", "")
