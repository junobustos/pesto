"""Unit tests for the interactive CLI."""

from unittest.mock import AsyncMock, patch

import pytest

from pesto_core.cli.app import _startup_and_repl


@pytest.fixture
def mock_base():
    base = AsyncMock()
    base.add = AsyncMock()
    base.retrieve = AsyncMock(return_value=[])
    # Real str, not an auto MagicMock: the /config-set handler compares
    # agent_id and would otherwise always see a mismatch and rebuild a real
    # MemoryBase over the mock store (whose flush() would then never drain).
    base.long_term_memory.agent_id = "default"
    return base


@pytest.fixture
def mock_store():
    store = AsyncMock()
    store.close = AsyncMock()
    # Behave like an empty inbox so any real MemoryBase built over this mock
    # drains instantly on flush()/aclose() instead of looping forever.
    store.count_pending_inbox = AsyncMock(return_value=0)
    store.claim_inbox_batch = AsyncMock(return_value=[])
    return store


def _patch_startup(mock_base, mock_store, inputs):
    """Return a combined context manager that patches build_memory_base and input."""
    from contextlib import contextmanager

    @contextmanager
    def ctx():
        with (
            patch(
                "pesto_core.cli.app.build_memory_base",
                return_value=(mock_base, mock_store, "default", "default"),
            ),
            patch("rich.console.Console.input", side_effect=inputs),
            patch("pesto_core.cli.app.load_credentials"),
        ):
            yield

    return ctx()


class TestRepl:
    """Test the REPL by mocking build_memory_base and console.input."""

    async def test_add_calls_base(self, mock_base, mock_store):
        inputs = iter(["/add I went to the store", "/quit"])
        with _patch_startup(mock_base, mock_store, inputs):
            await _startup_and_repl()
        mock_base.add.assert_awaited_once_with("I went to the store")

    async def test_search_calls_retrieve(self, mock_base, mock_store):
        mock_base.retrieve.return_value = ["went to the store"]
        inputs = iter(["grocery", "/quit"])
        with _patch_startup(mock_base, mock_store, inputs):
            await _startup_and_repl()
        mock_base.retrieve.assert_awaited_once_with("grocery", top_k=5)

    async def test_quit_exits(self, mock_base, mock_store):
        inputs = iter(["/quit"])
        with _patch_startup(mock_base, mock_store, inputs):
            await _startup_and_repl()
        mock_store.close.assert_awaited_once()

    async def test_eof_exits(self, mock_base, mock_store):
        with _patch_startup(mock_base, mock_store, EOFError):
            await _startup_and_repl()
        mock_store.close.assert_awaited_once()

    async def test_empty_input_skipped(self, mock_base, mock_store):
        inputs = iter(["", "   ", "/quit"])
        with _patch_startup(mock_base, mock_store, inputs):
            await _startup_and_repl()
        mock_base.add.assert_not_awaited()
        mock_base.retrieve.assert_not_awaited()

    async def test_help_does_not_crash(self, mock_base, mock_store):
        inputs = iter(["/help", "/quit"])
        with _patch_startup(mock_base, mock_store, inputs):
            await _startup_and_repl()
        mock_base.add.assert_not_awaited()
        mock_base.retrieve.assert_not_awaited()

    async def test_config_does_not_crash(self, mock_base, mock_store):
        inputs = iter(["/config", "/quit"])
        with _patch_startup(mock_base, mock_store, inputs):
            await _startup_and_repl()

    async def test_unknown_command_does_not_crash(self, mock_base, mock_store):
        inputs = iter(["/foobar", "/quit"])
        with _patch_startup(mock_base, mock_store, inputs):
            await _startup_and_repl()

    async def test_clear_confirmed_deletes(self, mock_base, mock_store):
        mock_store.delete_all_memories = AsyncMock(return_value=3)
        inputs = iter(["/clear", "yes", "/quit"])
        with _patch_startup(mock_base, mock_store, inputs):
            await _startup_and_repl()
        mock_store.delete_all_memories.assert_awaited_once_with(tenant_id="default")

    async def test_clear_declined_does_not_delete(self, mock_base, mock_store):
        mock_store.delete_all_memories = AsyncMock(return_value=0)
        inputs = iter(["/clear", "no", "/quit"])
        with _patch_startup(mock_base, mock_store, inputs):
            await _startup_and_repl()
        mock_store.delete_all_memories.assert_not_awaited()

    async def test_clear_eof_cancels(self, mock_base, mock_store):
        """Ctrl+C / EOF during confirmation cancels without deleting."""
        mock_store.delete_all_memories = AsyncMock(return_value=0)
        call_count = 0

        def input_side_effect(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return "/clear"
            if call_count == 2:
                raise KeyboardInterrupt
            return "/quit"

        with _patch_startup(mock_base, mock_store, input_side_effect):
            await _startup_and_repl()
        mock_store.delete_all_memories.assert_not_awaited()

    async def test_add_error_caught(self, mock_base, mock_store):
        """Errors during /add are caught and printed, not raised."""
        mock_base.add.side_effect = ValueError("GEMINI_API_KEY is required")
        inputs = iter(["/add something", "/quit"])
        with _patch_startup(mock_base, mock_store, inputs):
            await _startup_and_repl()
        # Should not raise — loop continues to /quit

    async def test_memories_lists_actions(self, mock_base, mock_store):
        """``/memories`` calls list_action_ids + get_action_subgraphs."""
        mock_store.list_action_ids = AsyncMock(return_value=[1, 2])
        mock_store.get_action_subgraphs = AsyncMock(
            return_value=[
                {
                    "action_text": "went to the store",
                    "field": "routine",
                    "goals": ["buy groceries"],
                    "entities": ["store", "milk"],
                    "emotional_valence": ["neutral"],
                    "temporal_scope": ["today"],
                },
                {
                    "action_text": "got promoted",
                    "field": "career",
                    "goals": ["advance career"],
                    "entities": ["work"],
                    "emotional_valence": ["positive"],
                    "temporal_scope": ["recent"],
                },
            ]
        )
        inputs = iter(["/memories", "/quit"])
        with _patch_startup(mock_base, mock_store, inputs):
            await _startup_and_repl()
        mock_store.list_action_ids.assert_awaited_once_with("default")
        mock_store.get_action_subgraphs.assert_awaited_once_with("default", [1, 2])

    async def test_memories_rf_shows_detail(self, mock_base, mock_store):
        """``/memories rf`` calls the same store methods with show_rf=True."""
        mock_store.list_action_ids = AsyncMock(return_value=[1])
        mock_store.get_action_subgraphs = AsyncMock(
            return_value=[
                {
                    "action_text": "went to the store",
                    "field": "routine",
                    "goals": ["buy groceries"],
                    "entities": ["store", "milk"],
                    "emotional_valence": ["neutral"],
                    "temporal_scope": ["today"],
                },
            ]
        )
        inputs = iter(["/memories rf", "/quit"])
        with _patch_startup(mock_base, mock_store, inputs):
            await _startup_and_repl()
        mock_store.list_action_ids.assert_awaited_once_with("default")
        mock_store.get_action_subgraphs.assert_awaited_once_with("default", [1])

    async def test_memories_empty(self, mock_base, mock_store):
        """``/memories`` with no stored memories prints a message."""
        mock_store.list_action_ids = AsyncMock(return_value=[])
        mock_store.get_action_subgraphs = AsyncMock()
        inputs = iter(["/memories", "/quit"])
        with _patch_startup(mock_base, mock_store, inputs):
            await _startup_and_repl()
        mock_store.list_action_ids.assert_awaited_once_with("default")
        mock_store.get_action_subgraphs.assert_not_awaited()

    async def test_clear_uses_configured_tenant_id(self, mock_base, mock_store):
        """``/clear`` passes through the tenant_id from build_memory_base."""
        mock_store.delete_all_memories = AsyncMock(return_value=1)
        inputs = iter(["/clear", "yes", "/quit"])
        with (
            patch(
                "pesto_core.cli.app.build_memory_base",
                return_value=(mock_base, mock_store, "myapp", "default"),
            ),
            patch("rich.console.Console.input", side_effect=inputs),
            patch("pesto_core.cli.app.load_credentials"),
        ):
            await _startup_and_repl()
        mock_store.delete_all_memories.assert_awaited_once_with(tenant_id="myapp")

    async def test_config_set_tenant_id(self, mock_base, mock_store):
        """``/config set PESTO_TENANT_ID`` is accepted as a valid key."""
        inputs = iter(["/config set PESTO_TENANT_ID myapp", "/quit"])
        with (
            _patch_startup(mock_base, mock_store, inputs),
            patch("pesto_core.cli.app.set_credential") as mock_set,
        ):
            await _startup_and_repl()
        mock_set.assert_called_once_with("PESTO_TENANT_ID", "myapp")


class TestMainErrors:
    def test_missing_database_url(self):
        from pesto_core.cli.app import main

        with (
            patch(
                "pesto_core.cli.app.build_memory_base",
                side_effect=ValueError(
                    "PostgresMemoryStore requires connection_string or DATABASE_URL"
                ),
            ),
            patch("pesto_core.cli.app.load_credentials"),
        ):
            # Should not raise — prints error instead
            main()


class TestConfig:
    def test_set_credential(self, tmp_path):
        from pesto_core.cli import _config

        creds_file = tmp_path / "credentials"
        with (
            patch.object(_config, "_CREDENTIALS_FILE", creds_file),
            patch.object(_config, "_CONFIG_DIR", tmp_path),
        ):
            _config.set_credential("GEMINI_API_KEY", "test-key-123")
            assert creds_file.exists()
            contents = creds_file.read_text()
            assert "GEMINI_API_KEY=test-key-123" in contents

    def test_load_credentials_sets_env(self, tmp_path, monkeypatch):
        from pesto_core.cli import _config

        creds_file = tmp_path / "credentials"
        creds_file.write_text("GEMINI_API_KEY=my-secret\n")
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        with (
            patch.object(_config, "_CREDENTIALS_FILE", creds_file),
            patch.object(_config, "_CONFIG_DIR", tmp_path),
        ):
            _config.load_credentials()
            import os

            assert os.environ.get("GEMINI_API_KEY") == "my-secret"

    def test_get_credential_status(self, tmp_path, monkeypatch):
        from pesto_core.cli import _config

        creds_file = tmp_path / "credentials"
        creds_file.write_text("DATABASE_URL=postgresql://localhost/test\n")
        monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/test")
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("PESTO_TENANT_ID", raising=False)
        monkeypatch.delenv("PESTO_AGENT_ID", raising=False)
        with (
            patch.object(_config, "_CREDENTIALS_FILE", creds_file),
            patch.object(_config, "_CONFIG_DIR", tmp_path),
        ):
            status = _config.get_credential_status()
            db_entry = next(s for s in status if s[0] == "DATABASE_URL")
            assert db_entry[1] == "credentials"
            assert "***" in db_entry[2]
