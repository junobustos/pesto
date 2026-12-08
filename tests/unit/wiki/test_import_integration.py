"""Wiki import against Postgres: idempotent, dry-run, and pinned gists.

The language model is a fake. Import itself does not call one. The rebuild
check proves a later dream pass cannot replace the imported page.
"""

from __future__ import annotations

import os
import shutil
import unicodedata
import uuid
from pathlib import Path

import pytest

from pesto_core.long_term.consolidation.topic_rebuild import TopicRebuilder
from pesto_core.wiki.importer import ImportRefusedError, import_bundle
from pesto_core.wiki.okf import load_bundle

pytest.importorskip("psycopg")
pytest.importorskip("pgvector")

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "okf" / "finance"
DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("PESTO_DATABASE_URL")


@pytest.fixture(scope="module")
async def store():
    if not DATABASE_URL:
        pytest.skip("DATABASE_URL not set")
    from pesto_core.long_term.postgres_store import PostgresMemoryStore

    async with PostgresMemoryStore(connection_string=DATABASE_URL) as opened:
        yield opened


@pytest.fixture
def tenant():
    return f"wiki_{uuid.uuid4().hex[:12]}"


async def _namespace(store, tenant: str) -> str:
    created = await store.create_namespace_with_agents(
        tenant,
        f"wiki-{uuid.uuid4().hex[:8]}",
        "grant",
        "grant",
        ["wiki"],
    )
    return created["namespace_id"]


async def _action_count(store, tenant: str) -> int:
    from sqlalchemy import text

    async with store._engine.connect() as conn:
        return (
            await conn.execute(
                text("SELECT count(*) FROM actions WHERE tenant_id = :tenant"),
                {"tenant": tenant},
            )
        ).scalar_one()


def _copy(root: Path, source: Path, *, crlf: bool = False, nfd: bool = False) -> None:
    for path in source.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(source).as_posix()
        if nfd:
            relative = unicodedata.normalize("NFD", relative)
        target = root.joinpath(*relative.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        data = path.read_bytes()
        if crlf:
            data = data.replace(b"\n", b"\r\n")
        target.write_bytes(data)


class _LLM:
    def __init__(self) -> None:
        self.calls = 0

    async def generate(self, prompt: str, **kwargs) -> str:
        self.calls += 1
        return '{"gist": "dream rewrote the page"}'


class _Embedder:
    async def embed_batch(self, texts: list[str]):
        raise AssertionError("a protected gist is not embedded")


async def test_import_is_idempotent_and_pins_the_gist(store, tenant, tmp_path: Path):
    namespace_id = await _namespace(store, tenant)
    wiki = tmp_path / "wiki"
    shutil.copytree(FIXTURE, wiki)
    bundle = load_bundle(wiki)
    first = await import_bundle(
        store,
        bundle,
        tenant_id=tenant,
        namespace_id=namespace_id,
        agent_id="wiki",
    )
    assert first["dry_run"] is False
    created = [item for item in first["gists"] if item["action"] == "create"]
    assert len(created) == 5
    page = await store.get_topic(tenant, namespace_id, "metrics/income-statement")
    assert page["pinned"] is True
    assert page["allow_dream_overwrite"] is False
    assert page["gist_origin"] == "manual"
    assert page["gist"]["pinned"] is True
    assert page["gist_revision"] == 1
    assert "Each figure is produced by a sanctioned" in page["gist"]["text"]
    assert page["gist"]["provenance"]["source_type"] == "imported"
    assert page["gist"]["provenance"]["okf"]["trust_tier"] == "human-reviewed"
    assert page["gist"]["provenance"]["okf"]["type"] == "Metric"
    targets = sorted(
        edge["target"] for edge in page["gist"]["provenance"]["okf"]["links"]
    )
    assert targets == ["computations/profit", "computations/revenue"]
    linked = await store.get_linked_action_ids(
        tenant, [page["gist"]["action_id"]], namespace_id=namespace_id
    )
    assert len(linked[page["gist"]["action_id"]]) == 2
    attached = [item["text"] for item in page["evidence"]]
    assert any("income statement" in text for text in attached)
    count = await _action_count(store, tenant)

    second = await import_bundle(
        store,
        load_bundle(wiki),
        tenant_id=tenant,
        namespace_id=namespace_id,
        agent_id="wiki",
    )
    assert {item["action"] for item in second["gists"]} == {"skip"}
    assert {item["action"] for item in second["topics"]} == {"skip"}
    assert await _action_count(store, tenant) == count
    again = await store.get_topic(tenant, namespace_id, "metrics/income-statement")
    assert again["gist_revision"] == 1
    assert again["gist"]["action_id"] == page["gist"]["action_id"]


async def test_changed_page_publishes_one_new_gist(store, tenant, tmp_path: Path):
    namespace_id = await _namespace(store, tenant)
    wiki = tmp_path / "wiki"
    shutil.copytree(FIXTURE, wiki)
    await import_bundle(
        store,
        load_bundle(wiki),
        tenant_id=tenant,
        namespace_id=namespace_id,
        agent_id="wiki",
    )
    orders = wiki / "tables" / "orders.md"
    orders.write_text(
        orders.read_text(encoding="utf-8").replace(
            "Globally unique order identifier.",
            "Globally unique order identifier. Repainted.",
        ),
        encoding="utf-8",
    )
    report = await import_bundle(
        store,
        load_bundle(wiki),
        tenant_id=tenant,
        namespace_id=namespace_id,
        agent_id="wiki",
    )
    by_slug = {item["slug"]: item for item in report["gists"]}
    assert by_slug["tables/orders"]["action"] == "update"
    assert by_slug["tables/orders"]["revision"] == 2
    assert by_slug["metrics/income-statement"]["action"] == "skip"
    page = await store.get_topic(tenant, namespace_id, "tables/orders")
    assert "Repainted." in page["gist"]["text"]
    assert [version["revision"] for version in page["versions"]] == [1, 2]
    assert page["versions"][0]["superseded_at"] is not None
    assert page["versions"][1]["superseded_at"] is None


async def test_dry_run_writes_nothing(store, tenant, tmp_path: Path):
    namespace_id = await _namespace(store, tenant)
    wiki = tmp_path / "wiki"
    shutil.copytree(FIXTURE, wiki)
    bundle = load_bundle(wiki)
    before = await _action_count(store, tenant)
    preview = await import_bundle(
        store,
        bundle,
        tenant_id=tenant,
        namespace_id=namespace_id,
        agent_id="wiki",
        dry_run=True,
    )
    assert {item["action"] for item in preview["gists"]} == {"create"}
    assert await _action_count(store, tenant) == before
    assert await store.list_topics(tenant, namespace_id) == []
    await import_bundle(
        store,
        bundle,
        tenant_id=tenant,
        namespace_id=namespace_id,
        agent_id="wiki",
    )
    after = await _action_count(store, tenant)
    again = await import_bundle(
        store,
        load_bundle(wiki),
        tenant_id=tenant,
        namespace_id=namespace_id,
        agent_id="wiki",
        dry_run=True,
    )
    assert {item["action"] for item in again["gists"]} == {"skip"}
    assert await _action_count(store, tenant) == after


async def test_pinned_gist_survives_rebuild(store, tenant, tmp_path: Path):
    namespace_id = await _namespace(store, tenant)
    wiki = tmp_path / "wiki"
    shutil.copytree(FIXTURE, wiki)
    await import_bundle(
        store,
        load_bundle(wiki),
        tenant_id=tenant,
        namespace_id=namespace_id,
        agent_id="wiki",
    )
    before = await store.get_topic(tenant, namespace_id, "metrics/income-statement")
    llm = _LLM()
    rebuilder = TopicRebuilder(store, _Embedder(), llm, tenant, agent_id="wiki")
    result = await rebuilder.rebuild_slug(namespace_id, "metrics/income-statement")
    assert result["status"] == "skipped_protected"
    assert llm.calls == 0
    after = await store.get_topic(tenant, namespace_id, "metrics/income-statement")
    assert after["gist"]["action_id"] == before["gist"]["action_id"]
    assert after["gist"]["text"] == before["gist"]["text"]
    assert after["gist_revision"] == 1


async def test_crlf_nfd_import_matches_lf_nfc(store, tenant, tmp_path: Path):
    left_ns = await _namespace(store, tenant)
    right_ns = await _namespace(store, tenant)
    left = tmp_path / "lf"
    right = tmp_path / "crlf"
    _copy(left, FIXTURE)
    _copy(right, FIXTURE, crlf=True, nfd=True)
    # A non-ASCII filename makes NFD and NFC different byte strings.
    stem = "caf\u00e9"
    extra = (
        "---\ntype: Note\ntitle: Cafe\n---\n\n"
        "See the [orders table](tables/orders.md).\n"
    )
    (left / f"{stem}.md").write_text(extra, encoding="utf-8")
    nfd_name = unicodedata.normalize("NFD", f"{stem}.md")
    (right / nfd_name).write_bytes(extra.replace("\n", "\r\n").encode("utf-8"))

    await import_bundle(
        store,
        load_bundle(left),
        tenant_id=tenant,
        namespace_id=left_ns,
        agent_id="wiki",
    )
    await import_bundle(
        store,
        load_bundle(right),
        tenant_id=tenant,
        namespace_id=right_ns,
        agent_id="wiki",
    )
    left_topics = await store.list_topics(tenant, left_ns)
    right_topics = await store.list_topics(tenant, right_ns)
    assert [item["slug"] for item in left_topics] == [
        item["slug"] for item in right_topics
    ]
    for item in left_topics:
        a = await store.get_topic(tenant, left_ns, item["slug"])
        b = await store.get_topic(tenant, right_ns, item["slug"])
        assert a["gist"]["text"] == b["gist"]["text"]
        assert (
            a["gist"]["provenance"]["okf"]["links"]
            == b["gist"]["provenance"]["okf"]["links"]
        )
        assert (
            a["gist"]["provenance"]["okf"]["id"] == b["gist"]["provenance"]["okf"]["id"]
        )


async def test_bound_key_imports_only_as_its_agent(
    store, tenant, tmp_path: Path, monkeypatch
):
    from pesto_server.auth import hash_api_key
    from scripts import import_wiki

    namespace_id = await _namespace(store, tenant)
    wiki = tmp_path / "wiki"
    shutil.copytree(FIXTURE, wiki)
    raw = f"lk_{uuid.uuid4().hex}"
    await store.create_api_key(tenant, hash_api_key(raw), "import", agent_id="wiki")
    monkeypatch.setenv("PESTO_API_KEY", raw)
    monkeypatch.delenv("PESTO_IMPORT_AUTH", raising=False)
    refused = import_wiki._parser().parse_args(
        [
            "import",
            str(wiki),
            "--namespace",
            namespace_id,
            "--agent",
            "other",
            "--dry-run",
        ]
    )
    assert await import_wiki._import(refused) == 2
    assert await store.list_topics(tenant, namespace_id) == []
    allowed = import_wiki._parser().parse_args(
        ["import", str(wiki), "--namespace", namespace_id, "--dry-run"]
    )
    assert await import_wiki._import(allowed) == 0
    assert await store.list_topics(tenant, namespace_id) == []


async def test_strict_owner_log_refuses_and_lenient_imports(
    store, tenant, tmp_path: Path
):
    namespace_id = await _namespace(store, tenant)
    wiki = tmp_path / "owner"
    (wiki / "entities").mkdir(parents=True)
    (wiki / "concepts").mkdir()
    (wiki / "raw" / "transcripts").mkdir(parents=True)
    (wiki / "raw" / "transcripts" / "example-conversation.txt").write_text(
        "synthetic\n", encoding="utf-8"
    )
    (wiki / "entities" / "rain-gauge.md").write_text(
        "---\n"
        'title: "Rain Gauge"\n'
        "created: 2026-01-02\n"
        "updated: 2026-01-05\n"
        "type: entity\n"
        "tags: [infrastructure]\n"
        "sources: [raw/transcripts/example-conversation.txt]\n"
        "---\n\n"
        "# Rain Gauge\n\n"
        "See [[irrigation-plan]]. `[[wikilinks]]` is not a link.\n",
        encoding="utf-8",
    )
    (wiki / "concepts" / "irrigation-plan.md").write_text(
        "---\ntype: concept\ntitle: Irrigation Plan\n---\n\nFeeds the gauge.\n",
        encoding="utf-8",
    )
    (wiki / "log.md").write_text(
        "# Wiki Log\n\n## [2026-01-06] note | Rain Gauge\n- Still calibrating.\n",
        encoding="utf-8",
    )
    (wiki / "SCHEMA.md").write_text("Use `[[wikilinks]]`.\n", encoding="utf-8")
    strict = load_bundle(wiki)
    with pytest.raises(ImportRefusedError):
        await import_bundle(
            store,
            strict,
            tenant_id=tenant,
            namespace_id=namespace_id,
            agent_id="wiki",
        )
    assert await store.list_topics(tenant, namespace_id) == []

    report = await import_bundle(
        store,
        load_bundle(wiki, lenient=True),
        tenant_id=tenant,
        namespace_id=namespace_id,
        agent_id="wiki",
    )
    assert {item["action"] for item in report["gists"]} == {"create"}
    page = await store.get_topic(tenant, namespace_id, "entities/rain-gauge")
    assert page["title"] == "Rain Gauge"
    assert page["gist"]["provenance"]["okf"]["frontmatter"]["type"] == "entity"
    assert any(
        edge["target"] == "concepts/irrigation-plan"
        for edge in page["gist"]["provenance"]["okf"]["links"]
    )
    assert page["gist"]["provenance"]["okf"]["assets"][0]["path"].endswith(
        "example-conversation.txt"
    )
    assert any("Still calibrating." in item["text"] for item in page["evidence"])
    assert (
        "[[wikilinks]]" not in page["gist"]["text"]
        or "`[[wikilinks]]`" in page["gist"]["text"]
    )
