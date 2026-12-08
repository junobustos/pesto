"""HTTP routes for topics, gist versions, pins, and typed relations.

These read and write Postgres directly. ``get_topic`` does not call an LLM
or an embedder. Gist updates are compare-and-swap on ``gist_revision``.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from pesto_core.long_term.topics import TopicError

from ..auth import require_acting_agent
from ..state import get_app_state
from ..tool_impls import (
    add_relation_impl,
    create_topic_impl,
    get_topic_impl,
    list_topics_impl,
    rebuild_topic_gist_impl,
    set_memory_pinned_impl,
    set_topic_gist_impl,
    set_topic_pinned_impl,
    update_topic_impl,
)
from .memories import authenticated_tenant

router = APIRouter()


class CreateTopicRequest(BaseModel):
    namespace_id: str
    slug: str
    title: str | None = None
    agent_id: str | None = None
    pinned: bool = False
    allow_dream_overwrite: bool = False


class UpdateTopicRequest(BaseModel):
    namespace_id: str
    slug: str
    new_slug: str | None = None
    title: str | None = None
    agent_id: str | None = None
    allow_dream_overwrite: bool | None = None


class SetGistRequest(BaseModel):
    namespace_id: str
    slug: str
    gist: str
    expected_revision: int
    agent_id: str | None = None


class RebuildGistRequest(BaseModel):
    namespace_id: str
    slug: str
    agent_id: str | None = None


class RelationRequest(BaseModel):
    from_action_id: int
    to_action_id: int
    relation_type: str
    agent_id: str | None = None


def _http_topic_error(exc: TopicError) -> HTTPException:
    if exc.gist_revision is None:
        detail: str | dict = exc.detail
    else:
        detail = {"message": exc.detail, "gist_revision": exc.gist_revision}
    return HTTPException(status_code=exc.status_code, detail=detail)


@router.post("/topics", status_code=201)
async def create_topic_endpoint(
    body: CreateTopicRequest,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    tenant_id, _api_key_id = auth
    agent_id = require_acting_agent(body.agent_id)
    try:
        return await create_topic_impl(
            get_app_state().store,
            tenant_id,
            agent_id,
            body.namespace_id,
            body.slug,
            title=body.title,
            pinned=body.pinned,
            allow_dream_overwrite=body.allow_dream_overwrite,
        )
    except TopicError as exc:
        raise _http_topic_error(exc) from exc


@router.get("/topics")
async def list_topics_endpoint(
    namespace_id: str,
    agent_id: str | None = None,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    tenant_id, _api_key_id = auth
    agent_id = require_acting_agent(agent_id)
    try:
        return await list_topics_impl(
            get_app_state().store, tenant_id, agent_id, namespace_id
        )
    except TopicError as exc:
        raise _http_topic_error(exc) from exc


@router.get("/topics/lookup")
async def get_topic_endpoint(
    namespace_id: str,
    slug: str,
    agent_id: str | None = None,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    tenant_id, _api_key_id = auth
    agent_id = require_acting_agent(agent_id)
    try:
        return await get_topic_impl(
            get_app_state().store, tenant_id, agent_id, namespace_id, slug
        )
    except TopicError as exc:
        raise _http_topic_error(exc) from exc


@router.patch("/topics/lookup")
async def update_topic_endpoint(
    body: UpdateTopicRequest,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    tenant_id, _api_key_id = auth
    agent_id = require_acting_agent(body.agent_id)
    try:
        return await update_topic_impl(
            get_app_state().store,
            tenant_id,
            agent_id,
            body.namespace_id,
            body.slug,
            new_slug=body.new_slug,
            title=body.title,
            update_title="title" in body.model_fields_set,
            allow_dream_overwrite=body.allow_dream_overwrite,
            update_allow_dream_overwrite=(
                "allow_dream_overwrite" in body.model_fields_set
            ),
        )
    except TopicError as exc:
        raise _http_topic_error(exc) from exc


@router.put("/topics/lookup/gist")
async def set_topic_gist_endpoint(
    body: SetGistRequest,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    tenant_id, _api_key_id = auth
    agent_id = require_acting_agent(body.agent_id)
    try:
        state = get_app_state()
        return await set_topic_gist_impl(
            state.store,
            tenant_id,
            agent_id,
            body.namespace_id,
            body.slug,
            body.gist,
            body.expected_revision,
            embedder=state.pool.get(tenant_id, agent_id).embedder,
        )
    except TopicError as exc:
        raise _http_topic_error(exc) from exc


@router.post("/topics/lookup/rebuild")
async def rebuild_topic_gist_endpoint(
    body: RebuildGistRequest,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    """Rebuild one topic's gist. Write access. Does not wait on a busy lease."""
    tenant_id, _api_key_id = auth
    agent_id = require_acting_agent(body.agent_id)
    state = get_app_state()
    try:
        return await rebuild_topic_gist_impl(
            state.store,
            state.pool,
            tenant_id,
            agent_id,
            body.namespace_id,
            body.slug,
        )
    except TopicError as exc:
        raise _http_topic_error(exc) from exc


@router.post("/topics/pin")
async def pin_topic_endpoint(
    namespace_id: str,
    slug: str,
    agent_id: str | None = None,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    tenant_id, _api_key_id = auth
    agent_id = require_acting_agent(agent_id)
    try:
        return await set_topic_pinned_impl(
            get_app_state().store, tenant_id, agent_id, namespace_id, slug, True
        )
    except TopicError as exc:
        raise _http_topic_error(exc) from exc


@router.delete("/topics/pin")
async def unpin_topic_endpoint(
    namespace_id: str,
    slug: str,
    agent_id: str | None = None,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    tenant_id, _api_key_id = auth
    agent_id = require_acting_agent(agent_id)
    try:
        return await set_topic_pinned_impl(
            get_app_state().store, tenant_id, agent_id, namespace_id, slug, False
        )
    except TopicError as exc:
        raise _http_topic_error(exc) from exc


@router.post("/memories/{memory_id}/pin")
async def pin_memory_endpoint(
    memory_id: int,
    agent_id: str | None = None,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    tenant_id, _api_key_id = auth
    agent_id = require_acting_agent(agent_id)
    try:
        return await set_memory_pinned_impl(
            get_app_state().store, tenant_id, agent_id, memory_id, True
        )
    except TopicError as exc:
        raise _http_topic_error(exc) from exc


@router.delete("/memories/{memory_id}/pin")
async def unpin_memory_endpoint(
    memory_id: int,
    agent_id: str | None = None,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    tenant_id, _api_key_id = auth
    agent_id = require_acting_agent(agent_id)
    try:
        return await set_memory_pinned_impl(
            get_app_state().store, tenant_id, agent_id, memory_id, False
        )
    except TopicError as exc:
        raise _http_topic_error(exc) from exc


@router.post("/relations", status_code=201)
async def add_relation_endpoint(
    body: RelationRequest,
    auth: tuple[str, int] = Depends(authenticated_tenant),
):
    tenant_id, _api_key_id = auth
    agent_id = require_acting_agent(body.agent_id)
    try:
        return await add_relation_impl(
            get_app_state().store,
            tenant_id,
            agent_id,
            body.from_action_id,
            body.to_action_id,
            body.relation_type,
        )
    except TopicError as exc:
        raise _http_topic_error(exc) from exc
