"""Create a database password once, inside the private Docker volume."""

import os
import secrets
from pathlib import Path


def initialize(directory: Path = Path("/run/pesto")) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "postgres_password"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if not path.read_text().strip():
            raise RuntimeError("Existing database password file is empty") from None
        print("Database credentials already initialized.")
        return
    with os.fdopen(fd, "w") as stream:
        stream.write(secrets.token_urlsafe(32) + "\n")
    print("Database credentials initialized in the private volume.")


if __name__ == "__main__":
    initialize()
