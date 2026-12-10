"""Record the machine and model that produced a report. No estimates."""

from __future__ import annotations

import os
import platform
import urllib.request


def _cpu() -> str:
    try:
        text = open("/proc/cpuinfo", encoding="utf-8").read()
    except OSError:
        return platform.processor() or platform.machine()
    for line in text.splitlines():
        if line.lower().startswith("model name"):
            return line.split(":", 1)[1].strip()
    return platform.machine()


def _ram_gb() -> float | None:
    try:
        text = open("/proc/meminfo", encoding="utf-8").read()
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("MemTotal:"):
            kb = int(line.split()[1])
            return round(kb / 1024 / 1024, 2)
    return None


def _ollama_digest(model: str) -> str | None:
    try:
        with urllib.request.urlopen(
            "http://127.0.0.1:11434/api/tags", timeout=3
        ) as resp:
            import json

            data = json.loads(resp.read().decode())
    except Exception:
        return None
    for row in data.get("models") or []:
        if row.get("name") == model or row.get("model") == model:
            return row.get("digest")
    return None


def collect() -> dict:
    model = os.environ.get("PESTO_LLM_MODEL", "qwen2.5:3b")
    return {
        "cpu": _cpu(),
        "cores": os.cpu_count(),
        "ram_gb": _ram_gb(),
        "gpu": "none detected",
        "python": platform.python_version(),
        "platform": platform.platform(),
        "llm_model": model,
        "llm_base_url": os.environ.get("PESTO_LLM_BASE_URL", ""),
        "llm_digest": _ollama_digest(model),
        "embedder": "sentence-transformers/all-MiniLM-L6-v2",
        "embedder_revision": "c9745ed",
    }
