"""Shared .env loading for LLM clients."""

from pathlib import Path

from loguru import logger


def load_env_if_needed() -> None:
    """Load .env from project root (search upward from this file)."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    for parent in Path(__file__).resolve().parents:
        env_file = parent / ".env"
        if env_file.is_file():
            load_dotenv(env_file)
            logger.debug("Loaded .env from {}", env_file)
            return
