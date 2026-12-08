"""User configuration — reads/writes ~/.config/pesto/credentials."""

from __future__ import annotations

import os
from pathlib import Path

_CONFIG_DIR = Path.home() / ".config" / "pesto"
_CREDENTIALS_FILE = _CONFIG_DIR / "credentials"

# Keys the CLI cares about, in display order.
CREDENTIAL_KEYS = (
    "DATABASE_URL",
    "GEMINI_API_KEY",
    "PESTO_LLM_PROVIDER",
    "PESTO_LLM_BASE_URL",
    "PESTO_LLM_MODEL",
    "PESTO_LLM_API_KEY",
    "PESTO_TENANT_ID",
    "PESTO_AGENT_ID",
)


def _read_credentials() -> dict[str, str]:
    """Parse the credentials file into a dict."""
    creds: dict[str, str] = {}
    if not _CREDENTIALS_FILE.is_file():
        return creds
    for line in _CREDENTIALS_FILE.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        creds[key.strip()] = value.strip()
    return creds


def _write_credentials(creds: dict[str, str]) -> None:
    """Persist *creds* to the credentials file."""
    _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    lines = [f"{k}={v}" for k, v in creds.items() if v]
    _CREDENTIALS_FILE.write_text("\n".join(lines) + "\n")
    _CREDENTIALS_FILE.chmod(0o600)


def load_credentials() -> None:
    """Load credentials file into the environment (does not overwrite)."""
    for key, value in _read_credentials().items():
        os.environ.setdefault(key, value)


def set_credential(key: str, value: str) -> None:
    """Set a single credential, persisting to disk and updating env."""
    creds = _read_credentials()
    creds[key] = value
    _write_credentials(creds)
    os.environ[key] = value


def get_credential_status() -> list[tuple[str, str, str]]:
    """Return (key, source, masked_value) for each credential key."""
    file_creds = _read_credentials()
    result: list[tuple[str, str, str]] = []
    for key in CREDENTIAL_KEYS:
        env_val = os.environ.get(key)
        file_val = file_creds.get(key)
        if env_val:
            masked = _mask(env_val)
            source = "credentials" if file_val == env_val else "env / .env"
            result.append((key, source, masked))
        elif file_val:
            result.append((key, "credentials", _mask(file_val)))
        else:
            result.append((key, "", ""))
    return result


def _mask(value: str) -> str:
    """Show first 4 and last 4 chars, mask the middle."""
    if len(value) <= 4:
        return "***"
    if len(value) <= 12:
        return value[:4] + "***"
    return value[:4] + "***" + value[-4:]
