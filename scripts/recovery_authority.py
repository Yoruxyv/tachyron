# Copyright (c) 2026 Hans Valerie
"""Single-engine, target-bound custody records for offline distributed recovery."""

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import cast

from scripts import deployment_ownership as ownership
from scripts.backup_archive import HEX64, open_private, unique_members
from scripts.compose_preflight import PROJECT, PreflightError

_OPERATION = re.compile(r"[0-9a-f]{32}")
_PHASES = {
    "capturing",
    "captured",
    "retiring",
    "retired",
    "restoring",
    "ready",
    "active",
}


@dataclass(frozen=True)
class Recovery:
    """One durable authority record for both local projects."""

    operation: str
    mode: str
    engine: str
    source: str
    destination: str
    selection: str
    resources: str
    phase: str = "capturing"
    manifest: str | None = None
    target_selection: str | None = None
    target_resources: str | None = None

    def __post_init__(self) -> None:
        if (
            self.phase not in _PHASES
            or self.mode not in {"batch", "stream"}
            or not _OPERATION.fullmatch(self.operation)
            or not PROJECT.fullmatch(self.source)
            or not PROJECT.fullmatch(self.destination)
            or self.source == self.destination
            or not self.engine
            or not HEX64.fullmatch(self.selection)
            or not HEX64.fullmatch(self.resources)
            or any(
                value is not None and not HEX64.fullmatch(value)
                for value in (
                    self.manifest,
                    self.target_selection,
                    self.target_resources,
                )
            )
        ):
            raise ValueError
        self._check_phase()

    def _check_phase(self) -> None:
        if self.phase == "capturing":
            if any((self.manifest, self.target_selection, self.target_resources)):
                raise ValueError
        elif self.manifest is None:
            raise ValueError
        if self.phase in {"captured", "retiring", "retired"} and (
            self.target_selection is not None or self.target_resources is not None
        ):
            raise ValueError
        if (
            self.phase in {"restoring", "ready", "active"}
            and self.target_selection is None
        ):
            raise ValueError
        if self.phase in {"ready", "active"} and self.target_resources is None:
            raise ValueError

    def write(self, folder: Path, *, exclusive: bool = False) -> None:
        ownership.write_record(
            source_record(folder / f"{self.source}.json"),
            asdict(self),
            exclusive=exclusive,
        )


def _record(path: Path) -> dict[str, object] | None:
    try:
        with open_private(path) as (stream, info):
            data = stream.read(4097)
            if len(data) > 4096 or len(data) != info.st_size:
                raise ValueError
        item: object = json.loads(data, object_pairs_hook=unique_members)
        if not isinstance(item, dict):
            raise TypeError
        return cast("dict[str, object]", item)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError) as error:
        raise PreflightError(
            "recovery-authority",
            "Distributed recovery evidence is unreadable. Keep both deployments stopped.",
        ) from error


def source_record(receipt: Path) -> Path:
    return receipt.with_suffix(".recovery.json")


def target_record(receipt: Path) -> Path:
    return receipt.with_suffix(".recovery-target.json")


def read_source(receipt: Path) -> Recovery | None:
    data = _record(source_record(receipt))
    if data is None:
        return None
    try:
        required = (
            "operation",
            "mode",
            "engine",
            "source",
            "destination",
            "selection",
            "resources",
            "phase",
        )
        optional = ("manifest", "target_selection", "target_resources")
        if set(data) != {*required, *optional} or any(
            not isinstance(data[key], str) for key in required
        ):
            raise ValueError
        value = Recovery(
            operation=cast("str", data["operation"]),
            mode=cast("str", data["mode"]),
            engine=cast("str", data["engine"]),
            source=cast("str", data["source"]),
            destination=cast("str", data["destination"]),
            selection=cast("str", data["selection"]),
            resources=cast("str", data["resources"]),
            phase=cast("str", data["phase"]),
            manifest=cast("str | None", data["manifest"]),
            target_selection=cast("str | None", data["target_selection"]),
            target_resources=cast("str | None", data["target_resources"]),
        )
        if value.source != receipt.stem:
            raise ValueError
    except (ValueError, TypeError) as error:
        raise PreflightError(
            "recovery-authority", "Distributed source evidence is invalid."
        ) from error
    return value


def bind_target(receipt: Path, state: Recovery) -> None:
    wanted = {"source": state.source, "operation": state.operation}
    path = target_record(receipt)
    current = _record(path)
    if current is None:
        ownership.write_record(path, wanted, exclusive=True)
    elif current != wanted:
        raise PreflightError(
            "recovery-conflict",
            "The destination belongs to another recovery operation.",
        )


def read_target(receipt: Path) -> Recovery | None:
    link = _record(target_record(receipt))
    if link is None:
        return None
    source = link.get("source")
    if not isinstance(source, str) or not PROJECT.fullmatch(source):
        raise PreflightError(
            "recovery-authority", "The destination authority link is invalid."
        )
    result = read_source(receipt.parent / f"{source}.json")
    if (
        result is None
        or link != {"source": result.source, "operation": result.operation}
        or result.destination != receipt.stem
    ):
        raise PreflightError(
            "recovery-authority", "The destination has no matching source release."
        )
    return result


def require_active(receipt: Path) -> None:
    """Refuse any source hold or destination without a committed activation."""
    source = read_source(receipt)
    if source is not None:
        raise PreflightError(
            "recovery-source-held",
            f"Distributed recovery holds this source in phase {source.phase}. Source startup is refused.",
        )
    target = read_target(receipt)
    if target is None:
        return
    if target.phase != "active":
        raise PreflightError(
            "recovery-destination-held",
            "Distributed restore is pending. The destination cannot start.",
        )
    if ownership.read_receipt(receipt) != {
        "selection": target.target_selection,
        "resources": target.target_resources,
    }:
        raise PreflightError(
            "recovery-authority",
            "The active destination receipt differs from the recovery record.",
        )
