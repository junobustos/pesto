"""The meetup demo kit stays local, fictional, and free of real keys."""

import argparse
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "examples" / "meetup-demo"


def _seed_module():
    path = DEMO / "seed_demo.py"
    spec = importlib.util.spec_from_file_location("meetup_seed_demo", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_seed_demo_rejects_nonlocal_urls():
    seed = _seed_module()
    with pytest.raises(argparse.ArgumentTypeError):
        seed.local_url("https://example.com")
    assert seed.local_url("http://127.0.0.1:8080") == "http://127.0.0.1:8080"


def test_meetup_demo_files_are_fictional_and_document_mcp():
    seed = (DEMO / "seed_demo.py").read_text()
    walk = (DEMO / "demo_walkthrough.sh").read_text()
    readme = (DEMO / "README.md").read_text()
    module = _seed_module()
    assert "Harbor workshop" in seed
    assert "Garden plot" in seed
    assert "Only you" in seed
    assert module.GOGGLES in seed
    assert module.ONLY_YOU_NOTE in seed
    assert "YOUR_PESTO_API_KEY" in walk
    assert "mcpServers" in walk
    assert "supersede/undo" in walk
    assert "litica.org" in readme
    assert "discord.gg/JNWecpmZm" in readme
    assert "lk_" not in seed
    assert "lk_" not in walk
