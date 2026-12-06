# Copyright (c) 2026 Hans Valerie
"""Fixed read-only probe executed in the preview's private storage network."""

import json
import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager
from importlib import import_module
from typing import Protocol, cast
from uuid import UUID

_KEYSPACE = "tachyron_batch"
_QUERY = (
    "SELECT token(batch_id, shard) AS task_token FROM tachyron_batch.task_v1 "
    "WHERE batch_id=? AND shard=? AND ordinal=?"
)


class _Row(Protocol):
    host_id: UUID
    schema_version: UUID
    tokens: set[str]
    data_center: str
    rack: str
    peer: str
    broadcast_address: str
    release_version: str
    partitioner: str
    replication: Mapping[str, str]
    task_token: int


class _Result(Protocol):
    def one(self) -> _Row | None: ...
    def __iter__(self) -> Iterator[_Row]: ...


class _Bound(Protocol):
    routing_key: bytes


class _Prepared(Protocol):
    consistency_level: int

    def bind(self, parameters: tuple[str, int, int]) -> _Bound: ...


class _Session(Protocol):
    def execute(self, statement: str | _Bound) -> _Result: ...
    def prepare(self, query: str) -> _Prepared: ...


class _Host(Protocol):
    host_id: UUID


class _Token(Protocol):
    value: int


class _Hasher(Protocol):
    def from_key(self, key: bytes) -> _Token: ...


class _TokenMap(Protocol):
    token_to_host_owner: Mapping[_Token, _Host]


class _Metadata(Protocol):
    token_map: _TokenMap

    def get_replicas(self, keyspace: str, key: bytes) -> list[_Host]: ...


class _Cluster(Protocol):
    metadata: _Metadata

    def connect(self) -> _Session: ...


class _Driver(Protocol):
    __version__: str

    class ConsistencyLevel:
        LOCAL_QUORUM: int


class _ExecutionProfile(Protocol):
    def __call__(
        self,
        *,
        load_balancing_policy: object,
        retry_policy: object,
        request_timeout: int,
    ) -> object: ...


class _ClusterFactory(Protocol):
    def __call__(
        self,
        contact_points: list[str],
        *,
        connect_timeout: int,
        control_connection_timeout: int,
        execution_profiles: dict[object, object],
    ) -> AbstractContextManager[_Cluster]: ...


class _Clusters(Protocol):
    EXEC_PROFILE_DEFAULT: object
    ExecutionProfile: _ExecutionProfile
    Cluster: _ClusterFactory


class _Policies(Protocol):
    WhiteListRoundRobinPolicy: Callable[[list[str]], object]
    FallthroughRetryPolicy: Callable[[], object]


class _Tokens(Protocol):
    Murmur3Token: _Hasher


def _member(row: _Row, endpoint: str, roles: dict[str, str]) -> dict[str, object]:
    return {
        "host_id": row.host_id.hex,
        "endpoint": endpoint,
        "service": roles[endpoint],
        "dc": row.data_center,
        "rack": row.rack,
        "schema_version": row.schema_version.hex,
        "tokens": [str(token) for token in sorted(map(int, row.tokens))],
    }


def _ring(
    cluster: _Cluster, session: _Session, roles: dict[str, str]
) -> dict[str, object]:
    local = session.execute(
        "SELECT release_version, partitioner, host_id, broadcast_address, data_center, rack, tokens, schema_version FROM system.local"
    ).one()
    peers = session.execute(
        "SELECT host_id, peer, data_center, rack, tokens, schema_version FROM system.peers_v2"
    )
    keyspace = session.execute(
        "SELECT replication FROM system_schema.keyspaces WHERE keyspace_name='tachyron_batch'"
    ).one()
    if local is None or keyspace is None:
        raise ValueError("Missing local Cassandra or keyspace metadata")
    members = [_member(local, str(local.broadcast_address), roles)]
    members.extend(_member(peer, str(peer.peer), roles) for peer in peers)
    members.sort(key=lambda node: str(node["host_id"]))
    replication = dict(keyspace.replication)
    owners = {
        (str(token.value), host.host_id.hex)
        for token, host in cluster.metadata.token_map.token_to_host_owner.items()
    }
    observed_owners = {
        (token, node["host_id"])
        for node in members
        for token in cast("list[str]", node["tokens"])
    }
    if owners != observed_owners:
        raise ValueError("Driver and server token ownership differ")
    return {
        "cassandra_version": local.release_version,
        "partitioner": local.partitioner,
        "query_host": local.host_id.hex,
        "replication": replication,
        "members": members,
    }


def _placements(
    cluster: _Cluster,
    session: _Session,
    tasks: list[tuple[str, int]],
    *,
    hasher: _Hasher,
    consistency: int,
) -> list[dict[str, object]]:
    prepared = session.prepare(_QUERY)
    prepared.consistency_level = consistency
    rows: list[dict[str, object]] = []
    for workload, ordinal in tasks:
        shard = ordinal % 16
        statement = prepared.bind((workload, shard, ordinal))
        result = session.execute(statement).one()
        if result is None:
            continue
        key = statement.routing_key
        rows.append(
            {
                "workload": workload,
                "ordinal": ordinal,
                "shard": shard,
                "routing_key_hex": key.hex(),
                "token": str(hasher.from_key(key).value),
                "cql_token": str(result.task_token),
                "replicas": sorted(
                    replica.host_id.hex
                    for replica in cluster.metadata.get_replicas(_KEYSPACE, key)
                ),
            }
        )
    return rows


def main() -> None:
    """Capture typed routing keys and server metadata through one pinned host."""
    roles = cast("dict[str, str]", json.loads(sys.argv[1]))
    tasks = cast("list[tuple[str, int]]", json.loads(sys.argv[2]))
    address = next(endpoint for endpoint, role in roles.items() if role == "db1")
    driver = cast("_Driver", import_module("cassandra"))
    clusters = cast("_Clusters", import_module("cassandra.cluster"))
    policies = cast("_Policies", import_module("cassandra.policies"))
    tokens = cast("_Tokens", import_module("cassandra.metadata"))
    profile = clusters.ExecutionProfile(
        load_balancing_policy=policies.WhiteListRoundRobinPolicy([address]),
        retry_policy=policies.FallthroughRetryPolicy(),
        request_timeout=3,
    )
    with clusters.Cluster(
        [address],
        connect_timeout=4,
        control_connection_timeout=4,
        execution_profiles={clusters.EXEC_PROFILE_DEFAULT: profile},
    ) as cluster:
        session = cluster.connect()
        before = _ring(cluster, session, roles)
        placements = (
            _placements(
                cluster,
                session,
                tasks,
                hasher=tokens.Murmur3Token,
                consistency=driver.ConsistencyLevel.LOCAL_QUORUM,
            )
            if tasks
            else []
        )
        if before != _ring(cluster, session, roles):
            raise ValueError("Cassandra metadata changed during the CQL probe")
        sys.stdout.write(
            json.dumps(
                {
                    **before,
                    "driver_version": driver.__version__,
                    "placements": placements,
                }
            )
            + "\n"
        )


if __name__ == "__main__":
    main()
