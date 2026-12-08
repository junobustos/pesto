"""Authenticated, on-demand consolidation."""

import asyncio
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from pesto_core.long_term.consolidation.gate import release, reserve

from ..access import check_namespace_access, require_namespace_access
from ..auth import get_bound_agent_id, require_acting_agent
from ..state import get_app_state
from ..tool_impls import dream_impl
from .memories import authenticated_tenant

router = APIRouter()


class DreamRequest(BaseModel):
    agent_id: str | None = None
    namespace_id: str | None = None
    session_id: str | None = None


@router.post("/dream", status_code=202)
async def dream(
    body: DreamRequest, auth: tuple[str, int | None] = Depends(authenticated_tenant)
):
    if get_bound_agent_id() is not None:
        raise HTTPException(status_code=403, detail="Tenant-admin key required")
    tenant, key_id = auth
    agent = require_acting_agent(body.agent_id)
    state = get_app_state()
    if body.namespace_id is not None:
        await require_namespace_access(
            state.store, tenant, body.namespace_id, agent, "write"
        )
    base = state.pool.get(tenant, agent)
    if base._llm_client is None:
        raise HTTPException(status_code=503, detail="Dream requires a configured model")
    reservation, active = reserve(tenant)
    if reservation is None:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "A dream is already running",
                "run_id": active.run_id if active.tenant_id == tenant else None,
            },
        )
    scope_agent = None if body.namespace_id else agent
    try:
        started = await state.store.start_dream_run(
            tenant,
            reservation.run_id,
            agent_id=scope_agent,
            namespace_id=body.namespace_id,
        )
        if not started:
            active_id = await state.store.get_active_dream_run_id(
                tenant, agent_id=scope_agent, namespace_id=body.namespace_id
            )
            raise HTTPException(
                status_code=409,
                detail={"message": "A dream is already running", "run_id": active_id},
            )
    except BaseException:
        release(reservation)
        raise

    async def run_pass():
        try:
            report = await dream_impl(
                state.store,
                state.pool,
                tenant,
                key_id,
                agent_id=agent,
                namespace_id=body.namespace_id,
                session_id=body.session_id,
                _reservation=reservation,
                _prestarted=True,
            )
            if report.get("error") or report.get("skipped"):
                await state.store.finish_dream_run(
                    tenant, reservation.run_id, status="failed"
                )
        except BaseException as exc:
            try:
                await asyncio.shield(
                    state.store.finish_dream_run(
                        tenant, reservation.run_id, status="failed"
                    )
                )
            except Exception:
                pass
            if isinstance(exc, asyncio.CancelledError):
                raise
        finally:
            release(reservation)

    task = asyncio.create_task(run_pass())
    state.dream_tasks.add(task)
    task.add_done_callback(state.dream_tasks.discard)
    return {"run_id": reservation.run_id}


@router.get("/dream/runs")
async def list_dream_runs(
    namespace_id: str | None = None,
    agent_id: str | None = None,
    limit: int = 20,
    auth: tuple[str, int | None] = Depends(authenticated_tenant),
):
    """Stored dream runs, newest first. No new dream behavior."""
    tenant, _ = auth
    store = get_app_state().store
    if namespace_id is not None:
        try:
            uuid.UUID(namespace_id)
        except ValueError:
            raise HTTPException(status_code=422, detail="Invalid namespace_id")
    limit = min(max(limit, 1), 50)
    bound = get_bound_agent_id()
    if bound is not None:
        if namespace_id is not None:
            if await check_namespace_access(store, tenant, namespace_id, bound, "read"):
                raise HTTPException(status_code=404, detail="Dream run not found")
            agent_id = None
        elif agent_id not in (None, bound):
            raise HTTPException(status_code=403, detail="Tenant-admin key required")
        else:
            agent_id = bound
    runs = await store.list_dream_runs(
        tenant,
        namespace_id=namespace_id,
        agent_id=agent_id,
        limit=limit,
    )
    return {"runs": runs}


@router.get("/dream/runs/{run_id}")
async def get_dream_run(
    run_id: str, auth: tuple[str, int | None] = Depends(authenticated_tenant)
):
    tenant, _ = auth
    store = get_app_state().store
    run = await store.get_dream_run(tenant, run_id)
    bound = get_bound_agent_id()
    if run is not None and bound is not None:
        namespace = run["namespace_id"]
        if namespace is None:
            if run["agent_id"] != bound:
                run = None
        elif await check_namespace_access(store, tenant, namespace, bound, "read"):
            run = None
    if run is None:
        raise HTTPException(status_code=404, detail="Dream run not found")
    return run
