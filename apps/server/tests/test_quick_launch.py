# Copyright (c) 2026 Hans Valerie
"""Check Quick Launch dispatch and failure gating without starting services."""

import json
from pathlib import Path
from unittest.mock import Mock, call

import pytest

from scripts import compose_launch, quick_launch
from scripts.compose_preflight import PreflightError


@pytest.mark.parametrize(
    ("choice", "native_args", "managed_args"),
    [
        ("1", ("uv",), None),
        ("2", None, ("uv", "batch")),
        ("3", None, ("uv", "stream")),
        ("", None, None),
    ],
)
def test_menu(
    monkeypatch: pytest.MonkeyPatch,
    choice: str,
    native_args: tuple[str, ...] | None,
    managed_args: tuple[str, ...] | None,
) -> None:
    """Dispatch just the selected mode and request no Docker checks for native."""
    monkeypatch.setattr(quick_launch.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", Mock(return_value=choice))
    monkeypatch.setattr(quick_launch, "executable", Mock(return_value="uv"))
    native, managed = Mock(), Mock()
    monkeypatch.setattr(quick_launch, "native", native)
    monkeypatch.setattr(quick_launch, "managed", managed)
    assert compose_launch.main(["quick"]) == 0
    assert native.call_args == (call(*native_args) if native_args else None)
    assert managed.call_args == (call(*managed_args) if managed_args else None)


@pytest.mark.parametrize("failure", ["prepare", "start", "open-dashboard", None])
def test_managed_order(monkeypatch: pytest.MonkeyPatch, failure: str | None) -> None:
    """Open only after successful start and never clean up a partial project."""
    selection = [
        "--mode",
        "stream",
        "--project",
        "demo",
        "--config-dir",
        "/private/demo",
    ]
    monkeypatch.setattr(quick_launch, "docker_client", Mock())
    monkeypatch.setattr(quick_launch, "engine_info", Mock())
    monkeypatch.setattr(quick_launch, "dashboard_port", lambda: "free")
    monkeypatch.setattr(
        quick_launch, "managed_selection", Mock(return_value=(selection, "/image.png"))
    )
    actions: list[str] = []

    def run(command: list[str], message: str) -> None:
        action = command[command.index("scripts.compose_launch") + 1]
        actions.append(action)
        tail = ["--input", "/image.png"] if action == "prepare" else []
        assert command[-len(selection + tail) :] == selection + tail
        if action == failure:
            raise PreflightError("test", message)

    monkeypatch.setattr(quick_launch, "run", run)
    if failure:
        with pytest.raises(PreflightError):
            quick_launch.managed("uv", "stream")
    else:
        quick_launch.managed("uv", "stream")
    expected = ["prepare", "start", "open-dashboard"]
    assert (
        actions == expected[: expected.index(failure) + 1]
        if failure
        else actions == expected
    )


def test_busy_managed_port_skips_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    """A local API port conflict is handled before provisioning."""
    monkeypatch.setattr(quick_launch, "docker_client", Mock())
    monkeypatch.setattr(quick_launch, "engine_info", Mock())
    monkeypatch.setattr(quick_launch, "dashboard_port", lambda: "occupied")
    prompt = Mock()
    monkeypatch.setattr(quick_launch, "managed_selection", prompt)
    with pytest.raises(PreflightError, match="Port 8000"):
        quick_launch.managed("uv", "batch")
    prompt.assert_not_called()


@pytest.mark.parametrize("mode", ["batch", "stream"])
def test_input_shape(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: str
) -> None:
    """Collect a folder for batch or a file for stream, with a separate private path."""
    image = tmp_path / "sample.png"
    image.touch()
    source = tmp_path if mode == "batch" else image
    monkeypatch.setattr("builtins.input", Mock(return_value=str(source)))
    args, selected = quick_launch.managed_selection(mode)
    assert args[:2] == ["--mode", mode]
    assert selected == str(source)
    assert Path(args[-1]).parent == Path.home().resolve()


@pytest.mark.parametrize("accepted", [True, False])
def test_reopen_uses_original_private_selection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, accepted: bool
) -> None:
    """Derive the existing project without provisioning or accepting arbitrary project flags."""
    marker: dict[str, object] = {
        "version": 1,
        "mode": "batch",
        "project": "owned-batch" if accepted else "--unknown",
        "topology": True,
        "fourth": False,
    }
    (tmp_path / "deployment.json").write_text(json.dumps(marker), encoding="utf-8")
    monkeypatch.setattr("builtins.input", Mock(return_value=str(tmp_path)))
    monkeypatch.setattr(quick_launch, "verify_private_root", Mock())
    run = Mock()
    monkeypatch.setattr(quick_launch, "run", run)
    if accepted:
        quick_launch.reopen_managed()
        assert run.call_args.args[0][3:] == [
            "open-dashboard",
            "--mode",
            "batch",
            "--project",
            "owned-batch",
            "--config-dir",
            str(tmp_path),
            "--topology",
        ]
    else:
        with pytest.raises(PreflightError, match="original private"):
            quick_launch.reopen_managed()
        run.assert_not_called()
