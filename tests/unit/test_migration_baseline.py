"""The frozen first-release schema must preserve all runtime schema semantics.

These are offline checks, not a substitute for disposable-database integration.
When a future migration changes the runtime schema, extend the head-schema
comparison to apply that revision too; do not rewrite the released baseline.
"""

import ast
import re
import runpy
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import AddConstraint, CreateColumn, CreateIndex

from pesto_core.long_term.schema import metadata as runtime_metadata

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / "migrations/versions/001_initial_schema.py"
AGENT_BINDING = ROOT / "migrations/versions/002_api_key_agent.py"
TOPICS = ROOT / "migrations/versions/003_topics.py"
TOPIC_REBUILDS = ROOT / "migrations/versions/004_topic_rebuilds.py"
RECEIPTS = ROOT / "migrations/versions/005_memory_receipts.py"
REVISIONS = (BASELINE, AGENT_BINDING, TOPICS, TOPIC_REBUILDS, RECEIPTS)
DIALECT = postgresql.dialect()


def normalize(sql):
    # Equivalent SQLAlchemy expression / literal SQL spelling of the lease key.
    return " ".join(str(sql).split()).replace(
        "CAST(namespace_id AS TEXT)", "namespace_id::text"
    )


def schema_signature(metadata):
    """Compare named schema objects, ignoring column/table declaration order."""
    return {
        table.name: {
            "columns": {
                column.name: normalize(CreateColumn(column).compile(dialect=DIALECT))
                for column in table.columns
            },
            "constraints": sorted(
                normalize(
                    AddConstraint(constraint, isolate_from_table=False).compile(
                        dialect=DIALECT
                    )
                )
                for constraint in table.constraints
            ),
            "indexes": {
                index.name: normalize(CreateIndex(index).compile(dialect=DIALECT))
                for index in table.indexes
            },
        }
        for table in metadata.tables.values()
    }


class SchemaRecorder:
    """Record explicit migration operations without a database or live models."""

    def __init__(self):
        self.metadata = sa.MetaData()
        self.statements = []
        self.dropped = []

    def create_table(self, name, *columns, **kwargs):
        table = sa.Table(name, self.metadata, *columns, **kwargs)
        # Fail if creation order references a table that doesn't exist yet.
        for foreign_key in table.foreign_keys:
            assert foreign_key.column.table.name in self.metadata.tables
        return table

    def create_index(self, name, table_name, columns, **kwargs):
        table = self.metadata.tables[table_name]
        expressions = [table.c[c] if isinstance(c, str) else c for c in columns]
        sa.Index(name, *expressions, _table=table, **kwargs)

    def execute(self, sql):
        assert sql == "CREATE EXTENSION IF NOT EXISTS vector"
        self.statements.append(sql)

    def add_column(self, table_name, column, **kwargs):
        self.metadata.tables[table_name].append_column(column)

    def drop_column(self, table_name, column_name, **kwargs):
        table = self.metadata.tables[table_name]
        table._columns.remove(table.c[column_name])

    def drop_index(self, name, table_name=None, **kwargs):
        tables = (
            [self.metadata.tables[table_name]]
            if table_name is not None
            else list(self.metadata.tables.values())
        )
        for table in tables:
            match = next(
                (index for index in list(table.indexes) if index.name == name),
                None,
            )
            if match is not None:
                table.indexes.remove(match)
                return
        raise AssertionError(f"no index {name}")

    def drop_table(self, name):
        for table in self.metadata.tables.values():
            if table.name == name:
                continue
            for foreign_key in table.foreign_keys:
                assert foreign_key.column.table.name != name
        self.metadata.remove(self.metadata.tables[name])
        self.dropped.append(name)


def load_revision(path, recorder=None):
    namespace = runpy.run_path(str(path))
    if recorder is not None:
        namespace["upgrade"].__globals__["op"] = recorder
        namespace["downgrade"].__globals__["op"] = recorder
    return SimpleNamespace(**namespace)


def load_baseline(recorder=None):
    return load_revision(BASELINE, recorder)


def apply_head(recorder):
    for path in REVISIONS:
        load_revision(path, recorder).upgrade()


def test_baseline_is_the_unchanged_initial_schema():
    recorder = SchemaRecorder()
    load_baseline(recorder).upgrade()
    assert len(recorder.metadata.tables) == 18
    assert sum(len(t.indexes) for t in recorder.metadata.tables.values()) == 26
    assert "agent_id" not in recorder.metadata.tables["api_keys"].columns
    assert recorder.statements == ["CREATE EXTENSION IF NOT EXISTS vector"]


def test_head_matches_complete_runtime_schema():
    recorder = SchemaRecorder()
    apply_head(recorder)
    assert "agent_id" in recorder.metadata.tables["api_keys"].columns
    assert schema_signature(recorder.metadata) == schema_signature(runtime_metadata)
    assert recorder.statements == ["CREATE EXTENSION IF NOT EXISTS vector"]


def test_downgrade_respects_foreign_keys_and_keeps_shared_extension():
    recorder = SchemaRecorder()
    baseline = load_baseline(recorder)
    baseline.upgrade()
    baseline.downgrade()
    assert len(recorder.dropped) == 18
    assert not recorder.metadata.tables
    assert recorder.statements == ["CREATE EXTENSION IF NOT EXISTS vector"]


def _assert_no_runtime_imports(path):
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("pesto_core")
        elif isinstance(node, ast.Import):
            assert not any(alias.name.startswith("pesto_core") for alias in node.names)


def test_revisions_chain_and_do_not_import_runtime_models():
    config = Config(str(ROOT / "alembic.ini"))
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_heads() == ["pesto_005"]
    assert scripts.get_bases() == ["pesto_001"]
    assert len(list(scripts.walk_revisions())) == 5
    for path in REVISIONS:
        _assert_no_runtime_imports(path)


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_alembic_compiles_complete_postgresql_ddl_offline(direction, monkeypatch):
    def no_connection(*args, **kwargs):
        pytest.fail("Offline SQL generation attempted to connect to a database")

    monkeypatch.setattr("sqlalchemy.ext.asyncio.create_async_engine", no_connection)
    output = StringIO()
    config = Config(str(ROOT / "alembic.ini"), output_buffer=output)
    config.set_main_option("sqlalchemy.url", "postgresql://localhost/ddl_review")
    if direction == "upgrade":
        command.upgrade(config, "head", sql=True)
        sql = output.getvalue()
        tables = set(re.findall(r"CREATE TABLE (\w+)", sql))
        assert tables == set(runtime_metadata.tables) | {"alembic_version"}
        assert len(re.findall(r"CREATE (?:UNIQUE )?INDEX", sql)) == 36
        assert sql.count("USING hnsw") == 6
        assert "INSERT INTO alembic_version" in sql
        assert "pesto_001" in sql
        assert "pesto_002" in sql
        assert "pesto_003" in sql
        assert "pesto_004" in sql
        assert "pesto_005" in sql
        assert "memory_events" in sql
        assert "agent_id" in sql
        assert "topics" in sql
    else:
        command.downgrade(config, "pesto_005:base", sql=True)
        sql = output.getvalue()
        assert set(re.findall(r"DROP TABLE (\w+)", sql)) == (
            set(runtime_metadata.tables) | {"alembic_version"}
        )
        assert "DROP EXTENSION" not in sql
