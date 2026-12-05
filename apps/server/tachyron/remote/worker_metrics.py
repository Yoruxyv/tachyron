# Copyright (c) 2026 Hans Valerie
"""Small opt-in per-incarnation samples on the worker's own monotonic clock."""

from collections.abc import Generator, Iterator
from pathlib import Path
from threading import Lock
from time import monotonic_ns
from typing import Literal

import psutil
from google.protobuf.wrappers_pb2 import BytesValue

_CGROUP = Path("/sys/fs/cgroup")
RpcMethod = Literal["register", "pull", "heartbeat", "fail"]
RPC_METHODS = ("register", "pull", "heartbeat", "fail")
RPC_FIELDS = tuple(
    f"rpc_{method}_{status}_{metric}"
    for method in RPC_METHODS
    for status in ("ok", "error")
    for metric in ("count", "elapsed_us")
)


def _limits(process: psutil.Process) -> dict[str, int]:
    limits: dict[str, int] = {}
    try:
        quota, period = (_CGROUP / "cpu.max").read_text().split()
        cores = len(process.cpu_affinity()) * 1000
        limits["cpu_limit_milli_cores"] = (
            cores if quota == "max" else min(cores, int(quota) * 1000 // int(period))
        )
    except (OSError, ValueError, psutil.Error):
        pass
    try:
        memory = (_CGROUP / "memory.max").read_text().strip()
        if memory != "max":
            limits["memory_limit_bytes"] = int(memory)
    except (OSError, ValueError):
        pass
    return limits


class WorkerMetrics:
    """Measure authenticated worker process-tree and transport activity."""

    def __init__(self) -> None:
        self.lock = Lock()
        self.root = psutil.Process()
        self.data = _limits(self.root)
        self.previous: dict[tuple[int, float], float] = {}
        self.sample_ns = 0

    def count(self, key: str, increment: int = 1) -> None:
        """Accumulate an incarnation-scoped counter safely across RPC threads."""
        with self.lock:
            self.data[key] = self.data.get(key, 0) + increment

    def rpc(self, method: RpcMethod, *, succeeded: bool, elapsed_us: int) -> None:
        """Accumulate one timed control attempt in its method and status group."""
        status = "ok" if succeeded else "error"
        with self.lock:
            for key, delta in (
                ("rpc_samples", 1),
                ("rpc_elapsed_us", elapsed_us),
                (f"rpc_{method}_{status}_count", 1),
                (f"rpc_{method}_{status}_elapsed_us", elapsed_us),
            ):
                self.data[key] = self.data.get(key, 0) + delta

    def _sample(self, now: int) -> None:
        self.data.pop("rss_bytes", None)
        self.data.pop("cpu_core_milli_percent", None)
        self.data.pop("interval_us", None)
        previous, self.previous = self.previous, {}
        duration = (now - self.sample_ns) // 1000
        self.sample_ns = now
        counters: dict[tuple[int, float], float] = {}
        rss = 0
        try:
            for process in (self.root, *self.root.children(recursive=True)):
                with process.oneshot():
                    usage = process.cpu_times()
                    counters[(process.pid, process.create_time())] = (
                        usage.user + usage.system
                    )
                    rss += process.memory_info().rss
        except psutil.Error:
            return
        self.previous = counters
        self.data["rss_bytes"] = rss
        if counters.keys() == previous.keys() and duration > 0:
            cpu = sum(counters[key] - previous[key] for key in counters)
            if cpu >= 0:
                self.data["cpu_core_milli_percent"] = round(cpu * 10**11 / duration)
                self.data["interval_us"] = duration

    def fields(self) -> dict[str, int]:
        """Report sampled gauges and counters with bounded sampling overhead."""
        with self.lock:
            now = monotonic_ns()
            if now - self.sample_ns >= 10**9:
                self._sample(now)
            return self.data.copy()

    def frames(
        self, frames: Iterator[BytesValue], direction: Literal["download", "upload"]
    ) -> Generator[BytesValue]:
        """Count application payload bytes and time from first to final observed frame."""
        started, latest, received = 0, 0, 0
        try:
            for frame in frames:
                latest = monotonic_ns()
                started = started or latest
                received += len(frame.value)
                yield frame
        finally:
            if started:
                self.count("transfer_bytes", received)
                self.count("transfer_elapsed_us", (latest - started) // 1000)
                self.count(f"{direction}_bytes", received)
                self.count(f"{direction}_elapsed_us", (latest - started) // 1000)
