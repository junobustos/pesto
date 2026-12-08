"""Model-agnostic interface for LLM clients."""

from typing import Protocol, runtime_checkable


@runtime_checkable
class LLMClient(Protocol):
    """Protocol for text-generation clients (Gemini, Vertex, etc.)."""

    async def generate(
        self,
        prompt: str,
        *,
        model: str | None = None,
        temperature: float | None = None,
        response_schema: dict | None = None,
    ) -> str:
        """Generate text from a prompt. Returns the generated text.

        temperature: sampling temperature; None uses the provider default.
        response_schema: JSON schema the output must conform to; implies a
        JSON response. None means unconstrained text.
        """
        ...
