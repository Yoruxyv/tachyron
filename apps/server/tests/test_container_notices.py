# Copyright (c) 2026 Hans Valerie
"""Check that the runtime notice inventory identifies actual installed files."""

from importlib.metadata import distributions
from pathlib import Path

from apps.server.container_notices import installed_notice_lines


def test_python_runtime_notices_cover_uv_and_wheel_native_files(tmp_path: Path) -> None:
    def install(name: str, files: dict[str, str]) -> None:
        info = tmp_path / f"{name}-1.0.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(
            f"Name: {name}\nVersion: 1.0\nLicense-Expression: MIT\n", encoding="utf-8"
        )
        (info / "RECORD").write_text(
            "".join(f"{file},,\n" for file in files), encoding="utf-8"
        )
        for entry, text in files.items():
            path = tmp_path / entry
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    install(
        "uv",
        {
            "uv-1.0.dist-info/licenses/LICENSE-MIT": "MIT",
            "bin/uv": "binary",
            "bin/uvx": "binary",
        },
    )
    install(
        "codec", {"codec.libs/libcodec.so.1": "binary", "codec/NOTICE": "Attribution"}
    )
    install("unknown", {})

    lines = installed_notice_lines(distributions(path=[str(tmp_path)]))

    assert "\nuv 1.0" in lines
    assert f"  Notice: {tmp_path / 'uv-1.0.dist-info/licenses/LICENSE-MIT'}" in lines
    assert f"  Native file: {tmp_path / 'bin/uv'}" in lines
    assert f"  Native file: {tmp_path / 'bin/uvx'}" in lines
    assert f"  Notice: {tmp_path / 'codec/NOTICE'}" in lines
    assert f"  Native file: {tmp_path / 'codec.libs/libcodec.so.1'}" in lines
    assert "  Notice: review required, no installed text identified" in lines
