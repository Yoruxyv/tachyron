# Copyright (c) 2026 Hans Valerie
"""Read bounded service cgroup samples without privileged host access."""

from dataclasses import dataclass
from pathlib import Path
from time import time

_ROOT = Path("/run/tachyron-nodes")


@dataclass(frozen=True, slots=True)
class Cgroup:
    """Two consecutive samples can establish a CPU rate within one lifetime."""

    boot: str
    start_ticks: int
    uptime_us: int
    unix_seconds: int
    usage_us: int
    memory_bytes: int
    memory_limit_bytes: int | None
    quota_us: int | None
    period_us: int
    container: str | None = None


def _read(path: Path) -> Cgroup | None:
    try:
        with path.open(encoding="ascii") as stream:
            fields = stream.read(256).split()
        boot, start, elapsed, utc, cpu, memory, limit, quota, period, *suffix = fields
        if len(suffix) > 1:
            return None
        values = tuple(
            int(value) for value in (start, elapsed, utc, cpu, memory, period)
        )
        if len(boot) != 36 or min(values) < 0 or int(period) <= 0:
            return None
        return Cgroup(
            boot,
            int(start),
            int(elapsed),
            int(utc),
            int(cpu),
            int(memory),
            None if limit == "max" else int(limit),
            None if quota == "max" else int(quota),
            int(period),
            suffix[0] if suffix else None,
        )
    except (OSError, ValueError):
        return None


def _cpu(old: Cgroup | None, new: Cgroup) -> float | None:
    if old is None or (old.boot, old.start_ticks, old.container) != (
        new.boot,
        new.start_ticks,
        new.container,
    ):
        return None
    elapsed = new.uptime_us - old.uptime_us
    used = new.usage_us - old.usage_us
    return 100 * used / elapsed if 0 < elapsed <= 90_000_000 and used >= 0 else None


def node_resources(
    nodes: tuple[str, ...], *, root: Path = _ROOT
) -> list[dict[str, object]]:
    """Read only the fixed Compose resources selected by the operator."""
    now = time()
    resources: list[dict[str, object]] = []
    for name in nodes:
        if name not in ("db1", "db2", "db3", "db4", "broker"):
            resources.append({"node": name, "status": "unavailable"})
            continue
        current = _read(root / name / "current")
        if current is None:
            resources.append({"node": name, "status": "unavailable"})
            continue
        previous = _read(root / name / "previous")
        age = now - current.unix_seconds
        fresh = 0 <= age <= 35
        resources.append(
            {
                "node": name,
                "status": "observed" if fresh else "stale",
                "source": "container_cgroup_v2",
                "age_seconds": age if age >= 0 else None,
                "cpu_core_percent": _cpu(previous, current) if fresh else None,
                "memory_bytes": current.memory_bytes if fresh else None,
                "memory_limit_bytes": current.memory_limit_bytes,
                "cpu_limit_cores": None
                if current.quota_us is None
                else current.quota_us / current.period_us,
                "current": current,
                "previous": previous,
            }
        )
    return resources
