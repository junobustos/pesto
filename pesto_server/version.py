"""The running server version, with a fallback for the container image.

The image installs dependencies with ``--no-self`` and copies ``pyproject.toml``
next to the code, so the installed ``pesto-core`` metadata is absent there.
"""

import tomllib
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path


def server_version() -> str:
    try:
        return version("pesto-core")
    except PackageNotFoundError:
        pass
    try:
        pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
        return str(tomllib.loads(pyproject.read_text())["project"]["version"])
    except (OSError, KeyError, ValueError):
        return "unknown"
