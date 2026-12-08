"""Authenticated, bounded OKF validation and import."""

from __future__ import annotations

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from starlette.concurrency import run_in_threadpool

from pesto_core.wiki.importer import ImportRefusedError, blocking_errors, import_bundle
from pesto_core.wiki.okf import load_bundle
from pesto_core.wiki.report import bundle_report

from ..access import require_namespace_access
from ..auth import get_current_tenant_id, require_acting_agent
from ..state import get_app_state
from ..wiki_archive import archive_limit, extract_archive, save_upload

router = APIRouter(prefix="/wiki")


async def _worker(function, *args, **kwargs):
    """Keep temporary files and the operation lock alive until a worker ends."""
    task = asyncio.create_task(run_in_threadpool(function, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            await task
        except Exception:
            pass
        raise


async def _load(upload: UploadFile, root: Path, lenient: bool):
    limit = archive_limit()
    archive = root / "upload"
    extracted = root / "bundle"
    extracted.mkdir()
    await save_upload(upload, archive, limit)
    await _worker(extract_archive, archive, extracted, limit)
    return await _worker(load_bundle, extracted, lenient=lenient)


@router.post("/validate")
async def validate_wiki(
    archive: UploadFile = File(),
    lenient: bool = Form(False),
):
    with TemporaryDirectory(prefix="pesto-wiki-") as temp:
        bundle = await _load(archive, Path(temp), lenient)
        return {**bundle_report(bundle), "blocking": bool(blocking_errors(bundle))}


@router.post("/import")
async def import_wiki(
    archive: UploadFile = File(),
    namespace_id: str = Form(),
    agent_id: str | None = Form(None),
    lenient: bool = Form(False),
    dry_run: bool = Form(False),
):
    tenant = get_current_tenant_id()
    agent = require_acting_agent(agent_id)
    store = get_app_state().store
    await require_namespace_access(store, tenant, namespace_id, agent, "write")
    with TemporaryDirectory(prefix="pesto-wiki-") as temp:
        bundle = await _load(archive, Path(temp), lenient)
        try:
            return await import_bundle(
                store,
                bundle,
                tenant_id=tenant,
                namespace_id=namespace_id,
                agent_id=agent,
                dry_run=dry_run,
            )
        except ImportRefusedError as exc:
            raise HTTPException(
                status_code=422, detail=bundle_report(exc.bundle)
            ) from exc
