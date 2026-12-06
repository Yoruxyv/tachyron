# Copyright (c) 2026 Hans Valerie
"""Read and independently validate Cassandra's bounded preview ring captures."""

import json
import re
from bisect import bisect_left
from collections.abc import Mapping
from hashlib import sha256
from ipaddress import IPv4Address
from struct import iter_unpack
from typing import cast

_RF3 = {
    "class": "org.apache.cassandra.locator.NetworkTopologyStrategy",
    "datacenter1": "3",
}

_MASK = (1 << 64) - 1
_SIGN_BIT = 1 << 63
_C1 = 0x87C37B91114253D5
_C2 = 0x4CF5AD432745937F


def _rotate(word: int, distance: int) -> int:
    return ((word << distance) | (word >> (64 - distance))) & _MASK


def _mix_word(word: int, multiplier: int, distance: int, final: int) -> int:
    return (_rotate((word * multiplier) & _MASK, distance) * final) & _MASK


def _mix_final(word: int) -> int:
    word = ((word ^ (word >> 33)) * 0xFF51AFD7ED558CCD) & _MASK
    word = ((word ^ (word >> 33)) * 0xC4CEB9FE1A85EC53) & _MASK
    return word ^ (word >> 33)


def _tail_word(chunk: bytes) -> int:
    # Cassandra folds tail bytes using Java's sign-extending byte conversion.
    word = 0
    for index, (byte,) in enumerate(iter_unpack("b", chunk)):
        word ^= byte << (8 * index)
    return word & _MASK


def murmur3_token(key: bytes) -> int:
    """Compute Cassandra's seed-zero x64 Murmur3 token as a signed integer."""
    if not key:
        return -_SIGN_BIT
    first = second = 0
    tail_start = len(key) - len(key) % 16
    for start in range(0, tail_start, 16):
        low = int.from_bytes(key[start : start + 8], "little")
        high = int.from_bytes(key[start + 8 : start + 16], "little")
        first ^= _mix_word(low, _C1, 31, _C2)
        first = ((_rotate(first, 27) + second) * 5 + 0x52DCE729) & _MASK
        second ^= _mix_word(high, _C2, 33, _C1)
        second = ((_rotate(second, 31) + first) * 5 + 0x38495AB5) & _MASK

    tail = key[tail_start:]
    first ^= _mix_word(_tail_word(tail[:8]), _C1, 31, _C2) ^ len(key)
    second ^= _mix_word(_tail_word(tail[8:]), _C2, 33, _C1) ^ len(key)
    first = (first + second) & _MASK
    second = (second + first) & _MASK
    unsigned = (_mix_final(first) + _mix_final(second)) & _MASK
    signed = ((unsigned + _SIGN_BIT) & _MASK) - _SIGN_BIT
    return _SIGN_BIT - 1 if signed == -_SIGN_BIT else signed


def _require(condition: bool, detail: str) -> None:
    if not condition:
        raise ValueError(f"Cassandra evidence mismatch: {detail}")


def record(value: object) -> dict[str, object]:
    """Read an object from an evidence document."""
    if not isinstance(value, dict):
        raise TypeError("Expected a Cassandra evidence object")
    return cast("dict[str, object]", value)


def _items(value: object, maximum: int) -> list[object]:
    if not isinstance(value, list):
        raise TypeError("Expected a Cassandra evidence array")
    rows = cast("list[object]", value)
    if len(rows) > maximum:
        raise ValueError("Invalid Cassandra evidence window")
    return rows


def _hex(value: object, length: int) -> str:
    if (
        not isinstance(value, str)
        or len(value) != length
        or not re.fullmatch(r"[0-9a-f]+", value)
    ):
        raise ValueError("Invalid Cassandra evidence identifier")
    return value


def _int(value: object, limit: int) -> int:
    if type(value) is not int or not 0 <= value < limit:
        raise ValueError("Invalid Cassandra evidence integer")
    return value


def _token(value: object) -> int:
    if not isinstance(value, str) or not re.fullmatch(r"-?(0|[1-9][0-9]{0,18})", value):
        raise ValueError("Invalid Cassandra token")
    token = int(value)
    _require(-(2**63) <= token < 2**63 and str(token) == value, "signed 64-bit token")
    return token


def fingerprint(partitioner: object, replication: object, members: object) -> str:
    """Hash ordered identities, membership state, and vnode ownership."""
    raw = json.dumps(
        [partitioner, replication, members], sort_keys=True, separators=(",", ":")
    )
    return sha256(raw.encode()).hexdigest()


def _replicas(value: object) -> set[str]:
    replicas = {_hex(item, 32) for item in _items(value, 3)}
    _require(len(replicas) == 3, "three distinct natural replicas")
    return replicas


def _ring(capture: Mapping[str, object]) -> list[tuple[int, str]]:
    _require(
        capture["partitioner"] == "org.apache.cassandra.dht.Murmur3Partitioner",
        "partitioner",
    )
    _require(
        capture["driver_version"] == "3.30.1"
        and capture["cassandra_version"] == "5.0.9",
        "pinned versions",
    )
    members = [record(node) for node in _items(capture["members"], 4)]
    ids = [_hex(member["host_id"], 32) for member in members]
    _require(
        len(ids) > 0 and ids == sorted(set(ids)) and capture["query_host"] in ids,
        "query-host ring membership",
    )
    _require(
        len({IPv4Address(str(member["endpoint"])) for member in members}) == len(ids),
        "unique endpoints",
    )
    _require(
        len({member["service"] for member in members}) == len(ids),
        "unique storage services",
    )
    owners = _owners(members)
    ring_id = fingerprint(capture["partitioner"], capture["replication"], members)
    _require(
        ring_id == capture["ring_id"] == capture["post_ring_id"], "stable ring identity"
    )
    return owners


def _owners(members: list[dict[str, object]]) -> list[tuple[int, str]]:
    owners: dict[int, str] = {}
    for member in members:
        tokens = _items(member["tokens"], 256)
        _require(bool(tokens), "empty token ownership")
        for value in tokens:
            token = _token(value)
            _require(token not in owners, "conflicting vnode ownership")
            owners[token] = _hex(member["host_id"], 32)
    return sorted(owners.items())


def _natural(owners: list[tuple[int, str]], token: int) -> set[str]:
    index = bisect_left(owners, token, key=lambda item: item[0])
    order = dict.fromkeys(host for _, host in owners[index:] + owners[:index])
    return set(list(order)[:3])


def _partition(
    placement: Mapping[str, object], owners: list[tuple[int, str]]
) -> tuple[str, int]:
    workload = _hex(placement["workload"], 32)
    shard = _int(placement["shard"], 16)
    _require(_int(placement["ordinal"], 1000) % 16 == shard, "task shard")
    expected = (
        b"\x00\x20"
        + workload.encode("ascii")
        + b"\x00\x00\x04"
        + shard.to_bytes(4, "big")
        + b"\x00"
    )
    _require(
        placement["routing_key_hex"] == expected.hex(), "typed composite routing bytes"
    )
    token = _token(placement["token"])
    _require(_token(placement["cql_token"]) == token, "driver and Cassandra token")
    _require(token == murmur3_token(expected), "independently derived Murmur3 token")
    _require(
        _replicas(placement["replicas"])
        == _replicas(placement["nodetool_replicas"])
        == _natural(owners, token),
        "driver, nodetool and ring replica placement",
    )
    return workload, shard


def check_capture(capture: Mapping[str, object]) -> int:
    """Recompute natural placement for the preview's single-rack RF3 ring."""
    owners = _ring(capture)
    placements = _items(capture["placements"], 8)
    requested = _int(capture["requested_partitions"], 9)
    _require(len(placements) <= requested, "placement coverage")
    if not placements:
        return 0
    members = [record(node) for node in _items(capture["members"], 4)]
    _require(
        capture["replication"] == _RF3
        and len(members) >= 3
        and {node["dc"] for node in members} == {"datacenter1"}
        and len({node["rack"] for node in members}) == 1
        and len({_hex(node["schema_version"], 32) for node in members}) == 1
        and all(node["status"] in ("UN", "DN") for node in members),
        "supported normal-membership RF3 ring",
    )
    keys = {_partition(record(value), owners) for value in placements}
    _require(len(keys) == len(placements), "duplicated partition")
    return len(keys)
