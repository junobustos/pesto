"""Gemini client using Google AI (Generative Language) API with API key.

Uses the API key from Google AI Studio (https://aistudio.google.com/app/apikey).
Set GEMINI_API_KEY in your environment or in a .env file at the project root.
"""

import os

from ._env import load_env_if_needed


class GeminiClient:
    """LLM client using Gemini via the Google AI (Generative Language) API.

    Uses an API key from Google AI Studio (not Vertex AI). For Vertex AI,
    use a separate client that implements LLMClient with GCP credentials.
    """

    DEFAULT_MODEL = "gemini-3-flash-preview"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
    ) -> None:
        if api_key is None:
            load_env_if_needed()
            api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get(
                "GOOGLE_API_KEY"
            )
        if not api_key:
            raise ValueError(
                "Gemini API key required. Set GEMINI_API_KEY in the environment "
                "or in a .env file at the project root, or pass api_key=..."
            )
        try:
            from google import genai  # noqa: F401
        except ImportError as exc:
            raise ImportError(
                "Gemini support is optional. Run: pdm sync -G server -G gemini; "
                "for Docker, rebuild with --build-arg PESTO_INSTALL_GEMINI=true"
            ) from exc
        self._api_key = api_key
        self._model = model or self.DEFAULT_MODEL

    async def generate(
        self,
        prompt: str,
        *,
        model: str | None = None,
        temperature: float | None = None,
        response_schema: dict | None = None,
    ) -> str:
        """Generate text from the prompt using Gemini.

        A response_schema switches the call to structured output
        (application/json), constraining the response to the schema.
        """
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=self._api_key)
        model_name = model or self._model
        config = None
        if temperature is not None or response_schema is not None:
            config_kwargs: dict = {}
            if temperature is not None:
                config_kwargs["temperature"] = temperature
            if response_schema is not None:
                config_kwargs["response_mime_type"] = "application/json"
                config_kwargs["response_schema"] = response_schema
            config = types.GenerateContentConfig(**config_kwargs)
        response = await client.aio.models.generate_content(
            model=model_name,
            contents=prompt,
            config=config,
        )
        if not response.text:
            raise RuntimeError(
                "Gemini returned no text. "
                "Check model name and response for safety/block reasons."
            )
        return response.text
