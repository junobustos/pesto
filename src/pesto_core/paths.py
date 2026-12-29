"""User data directory for the default SQLite database.

The file lives in the platform data directory unless ``PESTO_DATA_DIR`` or
``PESTO_SQLITE_PATH`` overrides it. The layout is a single file so a later
embedded or mobile build can open the same database.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def user_data_dir() -> Path:
    """Return the Pesto data directory for this user.

    ``PESTO_DATA_DIR`` wins when set. Otherwise:

    - macOS: ``~/Library/Application Support/Pesto``
    - Windows: ``%LOCALAPPDATA%\\Pesto``
    - Linux and other Unix: ``$XDG_DATA_HOME/pesto``, or
      ``~/.local/share/pesto`` when ``XDG_DATA_HOME`` is unset
    """
    override = os.environ.get("PESTO_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Pesto"
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "").strip()
        if local:
            return Path(local) / "Pesto"
        return Path.home() / "AppData" / "Local" / "Pesto"
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    if xdg:
        return Path(xdg) / "pesto"
    return Path.home() / ".local" / "share" / "pesto"


def sqlite_path() -> Path:
    """Return the SQLite database file path.

    ``PESTO_SQLITE_PATH`` wins when set. Otherwise the file is
    ``pesto.db`` inside :func:`user_data_dir`.
    """
    override = os.environ.get("PESTO_SQLITE_PATH", "").strip()
    if override:
        return Path(override).expanduser()
    return user_data_dir() / "pesto.db"
