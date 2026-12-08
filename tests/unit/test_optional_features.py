"""Local operation must not require the optional Gemini SDK."""

import builtins
import tomllib
from pathlib import Path

import pytest

from pesto_core.llm import GeminiClient, LocalLLMClient, create_llm_client


@pytest.fixture
def without_optional_imports(monkeypatch):
    original = builtins.__import__

    def guarded(name, *args, **kwargs):
        if name == "google" or name.startswith("google.genai"):
            raise ImportError("Optional package absent in this test")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded)


def test_local_provider_needs_no_optional_imports(
    monkeypatch, without_optional_imports
):
    monkeypatch.setenv("PESTO_LLM_PROVIDER", "local")
    monkeypatch.setenv("PESTO_LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("PESTO_LLM_MODEL", "synthetic-model")
    assert isinstance(create_llm_client(), LocalLLMClient)


def test_gemini_fails_at_configuration_with_install_hint(without_optional_imports):
    with pytest.raises(ImportError, match="PESTO_INSTALL_GEMINI=true"):
        GeminiClient(api_key="synthetic-key")


def test_optional_packages_are_not_default_dependencies():
    root = Path(__file__).resolve().parents[2]
    config = tomllib.loads((root / "pyproject.toml").read_text())
    dependencies = config["project"]["dependencies"]
    for name in ("google-genai", "pyvis"):
        assert not any(dependency.startswith(name) for dependency in dependencies)
    lock = tomllib.loads((root / "pdm.lock").read_text())
    packages = {package["name"]: package for package in lock["package"]}
    assert "google-genai" in packages
    assert "gemini" in lock["metadata"]["groups"]
    assert any(
        dependency.startswith("google-genai")
        for dependency in config["project"]["optional-dependencies"]["gemini"]
    )
    # Without inherit_metadata, PDM resolves optional group membership at sync.
    if "inherit_metadata" in lock["metadata"]["strategy"]:
        assert packages["google-genai"]["groups"] == ["gemini"]
    assert "pyvis" not in packages
