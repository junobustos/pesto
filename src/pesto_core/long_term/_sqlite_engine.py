"""SQLAlchemy-like engine facade so existing tests can run on SQLite.

Tests and evals open ``store._engine`` and execute ``text()`` SQL written
for Postgres. This adapter translates named parameters and a few Postgres
idioms onto the SQLite connection.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from sqlalchemy.sql.elements import TextClause

_NAMED = re.compile(r"(?<!:):([A-Za-z_][A-Za-z0-9_]*)")
_INTERVAL = re.compile(
    r"now\(\)\s*-\s*interval\s+'(\d+)\s+(hour|hours|day|days|minute|minutes)'",
    re.IGNORECASE,
)
_COL_INTERVAL = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*)\s*-\s*interval\s+'(\d+)\s+(hour|hours|day|days|minute|minutes)'",
    re.IGNORECASE,
)
_MAKE_INTERVAL = re.compile(
    r"created_at\s*-\s*make_interval\(hours\s*=>\s*:hours\)",
    re.IGNORECASE,
)


def _adapt(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (dict, list)):
        import json

        return json.dumps(value)
    return value


def _rewrite(sql: str) -> str:
    sql = sql.replace("ON CONFLICT DO NOTHING", "ON CONFLICT DO NOTHING")
    sql = _MAKE_INTERVAL.sub(
        "datetime(created_at, '-' || :hours || ' hours')",
        sql,
    )

    def _interval(match: re.Match) -> str:
        amount, unit = match.group(1), match.group(2).rstrip("s")
        return f"strftime('%Y-%m-%dT%H:%M:%f+00:00','now','-{amount} {unit}s')"

    sql = _INTERVAL.sub(_interval, sql)

    def _col_interval(match: re.Match) -> str:
        column, amount, unit = (
            match.group(1),
            match.group(2),
            match.group(3).rstrip("s"),
        )
        return f"strftime('%Y-%m-%dT%H:%M:%f+00:00', {column}, '-{amount} {unit}s')"

    sql = _COL_INTERVAL.sub(_col_interval, sql)
    sql = sql.replace(
        "SELECT now()", "SELECT strftime('%Y-%m-%dT%H:%M:%f+00:00','now')"
    )
    sql = sql.replace(
        "position(:needle in action_text)",
        "instr(action_text, :needle)",
    )
    sql = sql.replace(
        "position(:needle in coalesce(text_snapshot, ''))",
        "instr(coalesce(text_snapshot, ''), :needle)",
    )
    sql = sql.replace(
        "position(:needle in coalesce(reason, ''))",
        "instr(coalesce(reason, ''), :needle)",
    )
    sql = sql.replace("CAST(namespace_id AS uuid)", "namespace_id")
    return sql


def _bind(sql: str, params: dict[str, Any] | None) -> tuple[str, list[Any]]:
    params = params or {}
    values: list[Any] = []

    def repl(match: re.Match) -> str:
        name = match.group(1)
        values.append(_adapt(params[name]))
        return "?"

    return _NAMED.sub(repl, sql), values


def _decode_cell(value):
    if not isinstance(value, str) or not value:
        return value
    if value[0] in "{[":
        try:
            import json

            return json.loads(value)
        except json.JSONDecodeError:
            return value
    if "T" in value and (
        value.endswith("Z") or "+" in value[10:] or value.count("-") >= 2
    ):
        try:
            from pesto_core.long_term._sqlite_util import parse_dt

            parsed = parse_dt(value)
            return parsed if parsed is not None else value
        except ValueError:
            return value
    return value


_BOOL_COLUMNS = {
    "fragment",
    "can_read",
    "can_write",
    "rebuild_dirty",
    "allow_dream_overwrite",
}


def _decode_row(row):
    return tuple(_decode_cell(value) for value in row)


def _decode_map(row) -> dict:
    decoded = {}
    for key in row.keys():
        value = _decode_cell(row[key])
        if key in _BOOL_COLUMNS and value is not None:
            value = bool(value)
        decoded[key] = value
    return decoded


class _Result:
    def __init__(self, rows: list, rowcount: int) -> None:
        self._rows = [_decode_row(row) for row in rows]
        self._maps = [
            _decode_map(row) if hasattr(row, "keys") else None for row in rows
        ]
        self.rowcount = rowcount

    def fetchall(self):
        return [tuple(row) for row in self._rows]

    def fetchone(self):
        if not self._rows:
            return None
        return tuple(self._rows[0])

    def first(self):
        return self.fetchone()

    def one(self):
        if len(self._rows) != 1:
            raise LookupError(f"Expected one row, got {len(self._rows)}")
        mapped = self._maps[0] if self._maps and self._maps[0] is not None else None
        row = _MapRow(mapped) if mapped is not None else None

        class _One(tuple):
            def __getattr__(self, name):
                if row is None:
                    raise AttributeError(name)
                return getattr(row, name)

            def __getitem__(self, key):
                if isinstance(key, str):
                    return row[key]
                return tuple.__getitem__(self, key)

        if row is None:
            return self.fetchone()
        return _One(self.fetchone())

    def one_or_none(self):
        if not self._rows:
            return None
        return self.one()

    def all(self):
        return self.fetchall()

    def scalar(self):
        row = self.fetchone()
        return None if row is None else row[0]

    def scalar_one(self):
        value = self.scalar()
        if value is None and not self._rows:
            raise LookupError("No row")
        return value

    def scalar_one_or_none(self):
        return self.scalar()

    def mappings(self):
        maps = [item for item in self._maps if item is not None]
        return _Mappings(maps or self._rows)


class _MapRow(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __iter__(self):
        # SQLAlchemy Row unpacks by position. Tests also read attributes.
        return iter(self.values())


class _Mappings:
    def __init__(self, rows) -> None:
        self._rows = [
            _MapRow(row) if not isinstance(row, _MapRow) else row for row in rows
        ]

    def all(self):
        return list(self._rows)

    def first(self):
        if not self._rows:
            return None
        return self._rows[0]

    def fetchall(self):
        return self.all()

    def __iter__(self):
        return iter(self._rows)


class _Connection:
    def __init__(self, store, write: bool) -> None:
        self._store = store
        self._write = write

    async def execute(self, statement, params: dict[str, Any] | None = None):
        sql, bound = _statement_sql(statement, params)
        conn = self._store._require()

        async def _run():
            cursor = await conn.execute(sql, bound)
            rows = await cursor.fetchall()
            return _Result(rows, cursor.rowcount)

        if self._write:
            # Already inside BEGIN from the context manager.
            return await _run()
        await self._store._bind_loop()
        async with self._store._lock:
            return await _run()

    async def __aenter__(self):
        if self._write:
            await self._store._bind_loop()
            await self._store._lock.acquire()
            conn = self._store._require()
            await conn.execute("BEGIN IMMEDIATE")
        return self

    async def __aexit__(self, exc_type, exc, tb):
        if not self._write:
            return False
        conn = self._store._require()
        try:
            if exc_type is None:
                await conn.commit()
            else:
                await conn.rollback()
        finally:
            if self._store._lock is not None:
                self._store._lock.release()
        return False


class SqliteEngineShim:
    """Minimal stand-in for SQLAlchemy's async engine used by tests."""

    def __init__(self, store) -> None:
        self._store = store

    def connect(self):
        return _Connection(self._store, write=False)

    def begin(self):
        return _Connection(self._store, write=True)


def _statement_sql(statement, params: dict[str, Any] | None) -> tuple[str, list[Any]]:
    if isinstance(statement, str):
        sql = statement
        named = params
    elif isinstance(statement, TextClause):
        sql = str(statement)
        named = params
    else:
        from sqlalchemy.dialects import sqlite as sqlite_dialect

        compiled = statement.compile(
            dialect=sqlite_dialect.dialect(),
            compile_kwargs={"render_postcompile": True},
        )
        sql = str(compiled)
        named = dict(compiled.params)
        if params:
            named.update(params)
        # SQLAlchemy uses positional ? already for sqlite dialect, but
        # pyformat may still emit named binds depending on version.
        if "?" in sql and not _NAMED.search(sql):
            ordered = list(compiled.params.values())
            return _rewrite(sql), [_adapt(v) for v in ordered]
    sql = _rewrite(sql)
    return _bind(sql, named)
