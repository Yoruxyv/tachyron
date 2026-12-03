# Copyright (c) 2026 Hans Valerie
"""Decode shared benchmark evidence without depending on export publication."""

from contextlib import suppress
from dataclasses import fields
from typing import cast

from tachyron.benchmarking.models import (
    BenchmarkError,
    Environment,
    Telemetry,
    finite,
    integer,
)


def _object(value: object) -> dict[str, object]:
    """Narrow a decoded JSON value to an object without coercion.

    Args:
        value: Untrusted decoded value or candidate to validate.

    Raises:
        BenchmarkError: Expected a JSON object.
    """
    if not isinstance(value, dict):
        raise BenchmarkError("Expected a JSON object")
    # json.loads guarantees string keys; field values remain untrusted objects.
    return cast("dict[str, object]", value)


def _exact(value: object, names: set[str]) -> dict[str, object]:
    """Require exactly the fields defined by the versioned evidence format.

    Args:
        value: Untrusted decoded value or candidate to validate.
        names: Exact allowed field names.

    Raises:
        BenchmarkError: Unsupported or missing export fields.
    """
    result = _object(value)
    if result.keys() != names:
        raise BenchmarkError("Unsupported or missing export fields")
    return result


def _string(value: object) -> str:
    """Accept a JSON string without coercing other scalar values.

    Args:
        value: Untrusted decoded value or candidate to validate.

    Raises:
        BenchmarkError: Expected a string.
    """
    if not isinstance(value, str):
        raise BenchmarkError("Expected a string")
    return value


def _integer(value: object) -> int:
    """Read a nonnegative JSON integer without accepting a boolean.

    Args:
        value: Untrusted decoded value or candidate to validate.

    Raises:
        BenchmarkError: Expected a nonnegative integer.
    """
    if not integer(value):
        raise BenchmarkError("Expected a nonnegative integer")
    return cast("int", value)  # integer() rejects bool and noninteger JSON values.


def _number(value: object) -> float:
    """Validate a finite nonnegative number while preserving its original JSON
    representation.

    Args:
        value: Untrusted decoded value or candidate to validate.

    Raises:
        BenchmarkError: Expected a finite nonnegative number.
    """
    with suppress(OverflowError):
        if finite(value):
            # Preserve JSON integer/float identity for historical receipt digests.
            return cast("float", value)
    raise BenchmarkError("Expected a finite nonnegative number")


def _boolean(value: object) -> bool:
    """Require a JSON boolean without accepting truthy substitutes.

    Args:
        value: Untrusted decoded value or candidate to validate.

    Returns:
        True when the check described above succeeds, otherwise False.

    Raises:
        BenchmarkError: Expected a boolean.
    """
    if not isinstance(value, bool):
        raise BenchmarkError("Expected a boolean")
    return value


def _list(value: object) -> list[object]:
    """Accept an ordered JSON array for element-by-element validation.

    Args:
        value: Untrusted decoded value or candidate to validate.

    Raises:
        BenchmarkError: Expected an array.
    """
    if not isinstance(value, list):
        raise BenchmarkError("Expected an array")
    return cast("list[object]", value)  # JSON array elements remain untrusted.


def parse_environment(
    value: object,
) -> Environment:  # Review LATER : confusing function name, consider renaming to _parse_environment or similar
    """Decode the exact recorded environment fields without observing the current host.

    Args:
        value: Untrusted decoded value or candidate to validate.

    Returns:
        Recorded host and runtime identity. Unavailable facts remain None.
    """
    data = _exact(value, {field.name for field in fields(Environment)})
    affinity = data["cpu_affinity"]
    return Environment(
        python_version=_string(data["python_version"]),
        pillow_version=_string(data["pillow_version"]),
        psutil_version=_string(data["psutil_version"]),
        tachyron_version=_string(data["tachyron_version"]),
        os_name=_string(data["os_name"]),
        os_release=_string(data["os_release"]),
        architecture=_string(data["architecture"]),
        host_id=_string(data["host_id"]),
        source_hash=_string(data["source_hash"]),
        cpu_model=None if data["cpu_model"] is None else _string(data["cpu_model"]),
        logical_cpus=None
        if data["logical_cpus"] is None
        else _integer(data["logical_cpus"]),
        physical_cpus=None
        if data["physical_cpus"] is None
        else _integer(data["physical_cpus"]),
        cpu_affinity=None
        if affinity is None
        else tuple(_integer(cpu) for cpu in _list(affinity)),
        total_memory_mib=None
        if data["total_memory_mib"] is None
        else _number(data["total_memory_mib"]),
        available_memory_mib=None
        if data["available_memory_mib"] is None
        else _number(data["available_memory_mib"]),
        git_commit=None if data["git_commit"] is None else _string(data["git_commit"]),
        git_dirty=None if data["git_dirty"] is None else _boolean(data["git_dirty"]),
    )


def parse_telemetry(value: object) -> Telemetry:
    """Decode saved resource observations and let the telemetry model enforce their
    accounting bounds.

    Args:
        value: Untrusted decoded value or candidate to validate.

    Returns:
        Resource observations with explicit availability and sample accounting.
    """
    data = _exact(value, {field.name for field in fields(Telemetry)})
    return Telemetry(
        observations=_integer(data["observations"]),
        cpu_samples=_integer(data["cpu_samples"]),
        memory_samples=_integer(data["memory_samples"]),
        missed_observations=_integer(data["missed_observations"]),
        cpu_observed_seconds=_number(data["cpu_observed_seconds"]),
        cpu_mean_core_percent=None
        if data["cpu_mean_core_percent"] is None
        else _number(data["cpu_mean_core_percent"]),
        cpu_peak_core_percent=None
        if data["cpu_peak_core_percent"] is None
        else _number(data["cpu_peak_core_percent"]),
        rss_peak_mib=None
        if data["rss_peak_mib"] is None
        else _number(data["rss_peak_mib"]),
        observed_descendants_peak=None
        if data["observed_descendants_peak"] is None
        else _integer(data["observed_descendants_peak"]),
        truncated=_boolean(data["truncated"]),
        unavailable_reason=None
        if data["unavailable_reason"] is None
        else _string(data["unavailable_reason"]),
    )
