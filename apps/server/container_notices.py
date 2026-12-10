# Copyright (c) 2026 Hans Valerie
"""Index original notice files and native binaries in a built Python image."""

import sys
from collections.abc import Iterable
from importlib.metadata import Distribution, distributions
from pathlib import Path

_NOTICE_PREFIXES = ("license", "licence", "notice", "copying", "copyright", "authors")


def installed_notice_lines(packages: Iterable[Distribution]) -> list[str]:
    """List component identities and paths from their installed file records."""
    lines = [
        "Python distributions and their installed files",
        "Review the final image and its source delivery before distribution.",
        "See the original texts for the rights applicable to native components.",
    ]
    for package in sorted(packages, key=lambda item: item.metadata["Name"].casefold()):
        name = package.metadata["Name"]
        expression = package.metadata.get_all("License-Expression")
        lines.append(f"\n{name} {package.version}")
        lines.append(
            f"  License-Expression: {expression[0] if expression else 'see original texts'}"
        )
        notices: list[str] = []
        binaries: list[str] = []
        for file in package.files or ():
            filename = file.name.lower()
            if "licenses" in file.parts or filename.startswith(_NOTICE_PREFIXES):
                path = Path(file.locate())
                if path.is_file():
                    notices.append(str(path))
            elif (
                filename.endswith((".so", ".dll", ".dylib", ".pyd"))
                or ".so." in filename
            ):
                binaries.append(str(file.locate()))
        lines.extend(f"  Notice: {path}" for path in sorted(notices))
        if not notices:
            lines.append("  Notice: review required, no installed text identified")
        lines.extend(f"  Native file: {path}" for path in sorted(binaries))
        if name.casefold() == "uv":
            # The uv wheel installs an extensionless executable into bin/.
            lines.extend(
                f"  Native file: {file.locate()}"
                for file in package.files or ()
                if file.name in {"uv", "uvx"}
            )
    return lines


if __name__ == "__main__":
    sys.stdout.write("\n".join(installed_notice_lines(distributions())) + "\n")
