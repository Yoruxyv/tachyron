# Copyright (c) 2026 Hans Valerie
"""Versioned, fenced task records backed by one Cassandra data center."""

import json
from collections.abc import Callable, Generator, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from importlib import import_module
from typing import Protocol, cast

from tachyron.remote.wire import IndeterminateError

_SHARDS = 16
_MAX_TASKS = 1000
_QUERY_TIMEOUT = 0.8
_KEYSPACE = "tachyron_batch"


@dataclass(frozen=True, slots=True)
class Task:
    """The full authoritative state of one task revision."""

    revision: int = 0
    attempt: int = 0
    state: str = "queued"
    fence: str = ""
    worker: str = ""
    incarnation: str = ""
    session: str = ""
    boot: str = ""
    lease_until_ms: int = 0
    digest: str = ""
    size: int = 0

    def encode(self) -> str:
        """Serialize the exact CAS comparison value."""
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))


class _Row(Protocol):
    ordinal: int
    payload: str


class _Result(Protocol):
    column_names: list[str]
    current_rows: list[tuple[object, ...]]

    @property
    def was_applied(self) -> bool: ...

    def __iter__(self) -> Iterator[_Row]: ...


class _Session(Protocol):
    def execute(
        self, statement: object, parameters: Sequence[str | int], *, timeout: float
    ) -> _Result: ...


class _Cluster(Protocol):
    def connect(self) -> _Session: ...

    def shutdown(self) -> None: ...


class _Driver(Protocol):
    DriverException: type[Exception]

    class ConsistencyLevel:
        LOCAL_QUORUM: int
        LOCAL_SERIAL: int


class _SimpleStatement(Protocol):
    def __call__(
        self, query: str, *, consistency_level: int, serial_consistency_level: int
    ) -> object: ...


class _Statements(Protocol):
    SimpleStatement: _SimpleStatement


class _ExecutionProfile(Protocol):
    def __call__(
        self, *, load_balancing_policy: object, retry_policy: object
    ) -> object: ...


class _ClusterFactory(Protocol):
    def __call__(
        self,
        *,
        contact_points: Sequence[str],
        connect_timeout: float,
        execution_profiles: dict[object, object],
    ) -> _Cluster: ...


class _Clusters(Protocol):
    EXEC_PROFILE_DEFAULT: object
    NoHostAvailable: type[Exception]
    ExecutionProfile: _ExecutionProfile
    Cluster: _ClusterFactory


class _LocalPolicy(Protocol):
    def __call__(self, *, local_dc: str) -> object: ...


class _Policies(Protocol):
    DCAwareRoundRobinPolicy: _LocalPolicy
    FallthroughRetryPolicy: Callable[[], object]


class Ledger:
    """Write at local quorum and reconcile every uncertain CAS at local serial."""

    def __init__(
        self,
        session: _Session,
        driver: _Driver,
        statements: _Statements,
        failures: tuple[type[Exception], ...],
    ) -> None:
        self._session = session
        self._driver = driver
        self._statements = statements
        self._failures = failures

    def _execute(
        self,
        query: str,
        *parameters: str | int,
        serial: bool = False,
        timeout: float = _QUERY_TIMEOUT,
    ) -> _Result:
        levels = self._driver.ConsistencyLevel
        statement = self._statements.SimpleStatement(
            query,
            consistency_level=levels.LOCAL_SERIAL if serial else levels.LOCAL_QUORUM,
            serial_consistency_level=levels.LOCAL_SERIAL,
        )
        return self._session.execute(statement, parameters, timeout=timeout)

    def _read(self, query: str, *key: str | int) -> list[_Row]:
        try:
            return list(self._execute(query, *key, serial=True))
        except self._failures as error:
            raise IndeterminateError("Authoritative ledger read unavailable") from error

    def initialize(self) -> None:
        """Create the versioned namespace and verify its replication contract."""
        self._execute(
            "CREATE KEYSPACE IF NOT EXISTS tachyron_batch WITH replication = "
            "{'class': 'NetworkTopologyStrategy', 'datacenter1': 3} "
            "AND durable_writes = true",
            timeout=15,
        )
        # Use the schema projection to validate both values through Cassandra.
        schema = self._session.execute(
            "SELECT JSON replication, durable_writes FROM system_schema.keyspaces "
            "WHERE keyspace_name = %s",
            (_KEYSPACE,),
            timeout=_QUERY_TIMEOUT,
        )
        rows = list(cast("Iterable[tuple[str]]", schema))
        if len(rows) != 1:
            raise ValueError("Distributed batch keyspace schema unavailable")
        settings = json.loads(rows[0][0])
        if settings != {
            "replication": {
                "class": "org.apache.cassandra.locator.NetworkTopologyStrategy",
                "datacenter1": "3",
            },
            "durable_writes": True,
        }:
            raise ValueError("Distributed batch requires RF3 and durable writes")
        self._execute(
            "CREATE TABLE IF NOT EXISTS tachyron_batch.batch_v1 "
            "(batch_id text PRIMARY KEY, payload text)",
            timeout=15,
        )
        self._execute(
            "CREATE TABLE IF NOT EXISTS tachyron_batch.task_v1 "
            "(batch_id text, shard int, ordinal int, payload text, "
            "PRIMARY KEY ((batch_id, shard), ordinal))",
            timeout=15,
        )

    def _cas(
        self,
        query: str,
        parameters: Sequence[str | int],
        read: str,
        key: Sequence[str | int],
        before: str | None,
        after: str,
    ) -> None:
        for _ in range(2):
            try:
                if self._execute(query, *parameters).was_applied:
                    return
            except self._failures:
                # The server could have accepted the transition before losing the reply.
                pass
            rows = self._read(read, *key)
            durable = rows[0].payload if rows else None
            if durable == after:
                return
            if durable != before:
                raise IndeterminateError("Conflicting authoritative ledger revision")
        raise IndeterminateError("Ledger did not confirm the conditional update")

    def admit(self, batch: str, seal: str, *, resume: bool) -> None:
        """Bind a stable workload to its original persistent namespace."""
        read = "SELECT payload FROM tachyron_batch.batch_v1 WHERE batch_id = %s"
        rows = self._read(read, batch)
        if rows:
            if rows[0].payload != seal:
                raise ValueError("Batch identity is bound to another durable manifest")
        elif resume:
            raise ValueError("Previously admitted batch is missing from the ledger")
        else:
            self._cas(
                "INSERT INTO tachyron_batch.batch_v1 (batch_id, payload) "
                "VALUES (%s, %s) IF NOT EXISTS",
                (batch, seal),
                read,
                (batch,),
                None,
                seal,
            )

    def recover(self, batch: str, count: int, *, resume: bool) -> dict[int, Task]:
        """Recover only the known partitions of this bounded workload."""
        if not 1 <= count <= _MAX_TASKS:
            raise ValueError("Distributed batch must have 1-1000 tasks")
        tasks: dict[int, Task] = {}
        for shard in range(min(count, _SHARDS)):
            tasks.update(self._read_task_partition(batch, shard, count))
        missing = set(range(count)) - tasks.keys()
        if missing and resume:
            raise ValueError("Previously admitted task is missing from the ledger")
        for ordinal in sorted(missing):
            task = Task()
            self.write(batch, ordinal, None, task)
            tasks[ordinal] = task
        return tasks

    def _read_task_partition(
        self, batch: str, shard: int, count: int
    ) -> dict[int, Task]:
        rows = self._read(
            "SELECT ordinal, payload FROM tachyron_batch.task_v1 "
            "WHERE batch_id = %s AND shard = %s LIMIT 64",
            batch,
            shard,
        )
        tasks: dict[int, Task] = {}
        for row in rows:
            ordinal = row.ordinal
            if not 0 <= ordinal < count or ordinal % _SHARDS != shard:
                raise ValueError("Ledger contains a task outside the sealed roster")
            tasks[ordinal] = Task(**json.loads(row.payload))
        return tasks

    def write(self, batch: str, ordinal: int, before: Task | None, after: Task) -> None:
        """Insert a task or compare its complete previous revision."""
        key = (batch, ordinal % _SHARDS, ordinal)
        encoded = after.encode()
        if before is None:
            query = (
                "INSERT INTO tachyron_batch.task_v1 (batch_id, shard, ordinal, payload) "
                "VALUES (%s, %s, %s, %s) IF NOT EXISTS"
            )
            parameters = (*key, encoded)
        else:
            query = (
                "UPDATE tachyron_batch.task_v1 SET payload = %s "
                "WHERE batch_id = %s AND shard = %s AND ordinal = %s IF payload = %s"
            )
            parameters = (encoded, *key, before.encode())
        self._cas(
            query,
            parameters,
            "SELECT payload FROM tachyron_batch.task_v1 "
            "WHERE batch_id = %s AND shard = %s AND ordinal = %s",
            key,
            before.encode() if before else None,
            encoded,
        )

    def read_task(self, batch: str, ordinal: int) -> Task:
        """Resolve the exact logical task at serial consistency."""
        task = self.find_task(batch, ordinal)
        if task is None:
            raise IndeterminateError(
                "Previously admitted task is missing from the ledger"
            )
        return task

    def find_task(self, batch: str, ordinal: int) -> Task | None:
        """Distinguish authoritative absence from an unavailable serial read."""
        rows = self._read(
            "SELECT payload FROM tachyron_batch.task_v1 "
            "WHERE batch_id = %s AND shard = %s AND ordinal = %s",
            batch,
            ordinal % _SHARDS,
            ordinal,
        )
        return Task(**json.loads(rows[0].payload)) if rows else None


@contextmanager
def connect(hosts: Sequence[str]) -> Generator[Ledger]:
    """Open the opt-in Cassandra dependency with bounded, non-speculative requests."""
    try:
        driver = cast("_Driver", import_module("cassandra"))
        clusters = cast("_Clusters", import_module("cassandra.cluster"))
        statements = cast("_Statements", import_module("cassandra.query"))
        policies = cast("_Policies", import_module("cassandra.policies"))
    except ModuleNotFoundError as error:
        raise ValueError(
            "Install the optional tachyron[distributed] dependencies"
        ) from error
    profile = clusters.ExecutionProfile(
        load_balancing_policy=policies.DCAwareRoundRobinPolicy(local_dc="datacenter1"),
        retry_policy=policies.FallthroughRetryPolicy(),
    )
    failures = (driver.DriverException, clusters.NoHostAvailable, OSError)
    cluster: _Cluster | None = None
    try:
        try:
            cluster = clusters.Cluster(
                contact_points=hosts,
                connect_timeout=3,
                execution_profiles={clusters.EXEC_PROFILE_DEFAULT: profile},
            )
            ledger = Ledger(cluster.connect(), driver, statements, failures)
            ledger.initialize()
        except failures as error:
            raise IndeterminateError("Cassandra setup unavailable") from error
        yield ledger
    finally:
        if cluster is not None:
            cluster.shutdown()
