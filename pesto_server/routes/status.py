"""Tenant-admin service diagnostics without credentials or model generation."""

import os

import httpx
from fastapi import APIRouter, Depends, HTTPException

from pesto_core.llm.factory import resolve_llm_provider

from ..auth import get_bound_agent_id
from ..state import get_app_state
from ..version import server_version
from .memories import authenticated_tenant

router = APIRouter()


@router.get("/status")
async def service_status(auth: tuple[str, int | None] = Depends(authenticated_tenant)):
    if get_bound_agent_id() is not None:
        raise HTTPException(status_code=403, detail="Tenant-admin key required")
    tenant, _ = auth
    try:
        db = await get_app_state().store.get_service_status(tenant)
    except Exception:
        db = {"db": False, "migration_revision": None, "inbox_pending": None}
    package_version = server_version()
    provider = resolve_llm_provider()
    if provider == "local":
        model = os.environ.get("PESTO_LLM_MODEL")
    else:
        from pesto_core.llm.gemini_client import GeminiClient

        model = GeminiClient.DEFAULT_MODEL
    secrets = [
        os.environ.get(name)
        for name in (
            "PESTO_LLM_API_KEY",
            "PESTO_API_KEY",
            "GEMINI_API_KEY",
            "GOOGLE_API_KEY",
        )
    ]
    if model and (
        "://" in model
        or "lk_" in model
        or "sk-" in model
        or any(secret and secret in model for secret in secrets)
    ):
        model = None
    reachable = None
    if provider == "local" and (base := os.environ.get("PESTO_LLM_BASE_URL")):
        try:
            async with httpx.AsyncClient(timeout=2.0, follow_redirects=False) as client:
                result = await client.get(base.rstrip("/") + "/models")
                reachable = result.is_success
        except (httpx.HTTPError, ValueError):
            reachable = False
    return {
        "version": package_version,
        "ok": bool(db.get("db")),
        **db,
        "llm": {"provider": provider, "model": model, "reachable": reachable},
    }
