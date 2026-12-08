"""Provider selection for LLM clients.

`PESTO_LLM_PROVIDER` picks the backend explicitly ("gemini" or "local").
When unset, the provider is local. A cloud key in the environment never
silently opts a user into sending memory text to a hosted service.
"""

import os

from ._env import load_env_if_needed
from .base import LLMClient
from .gemini_client import GeminiClient
from .local_client import LocalLLMClient

_PROVIDERS = ("gemini", "local")


def resolve_llm_provider() -> str:
    """Return the configured LLM provider: "gemini" or "local"."""
    load_env_if_needed()
    provider = os.environ.get("PESTO_LLM_PROVIDER", "").strip().lower()
    if provider:
        if provider not in _PROVIDERS:
            raise ValueError(
                f"Unknown PESTO_LLM_PROVIDER {provider!r}; "
                f"expected one of {_PROVIDERS}."
            )
        return provider
    return "local"


def create_llm_client(
    *,
    gemini_api_key: str | None = None,
    gemini_model: str | None = None,
) -> LLMClient:
    """Build the configured provider's client.

    The gemini_* args apply only when the provider resolves to "gemini";
    the local provider is configured entirely by its own PESTO_LLM_* env
    vars (see LocalLLMClient).
    """
    if resolve_llm_provider() == "local":
        return LocalLLMClient()
    return GeminiClient(api_key=gemini_api_key, model=gemini_model)
