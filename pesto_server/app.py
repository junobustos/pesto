"""FastAPI application factory: lifespan, auth middleware, and router wiring.

Routes live in ``routes/`` (memories, namespaces, keys, visualization); shared state in
``state.py``. ``get_app_state`` is re-exported here for back-compat with
existing imports.
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .auth import (
    _api_key_id_var,
    _bound_agent_id_var,
    _tenant_id_var,
    authenticate,
    default_namespace_from_header,
    prepare_bound_mcp_body,
    prepare_default_namespace_mcp_body,
)
from .ratelimit import enforce_rate_limit
from .routes.dream import router as dream_router
from .routes.keys import router as keys_router
from .routes.memories import router as memories_router
from .routes.namespaces import router as namespaces_router
from .routes.status import router as status_router
from .routes.topics import router as topics_router
from .routes.viz import router as viz_router
from .routes.wiki import router as wiki_router
from .state import (
    AppState,
    build_production_state,
    build_test_state,
    get_app_state,
    set_app_state,
)
from .version import server_version
from .wiki_archive import WikiBodyLimitMiddleware

__all__ = ["AppState", "app", "create_app", "get_app_state"]


def create_app(*, store: "object | None" = None) -> FastAPI:
    """Build the FastAPI app. Pass store for test injection."""

    from .tools import create_mcp

    mcp_app = create_mcp().http_app(path="/", stateless_http=True)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if store is not None:
            state = build_test_state(store)
        else:
            state = await build_production_state()
        set_app_state(state)
        app.state.pesto = state

        # Run FastMCP's lifespan inside ours
        async with mcp_app.lifespan(mcp_app):
            yield

        # Cancel and join detached dream tasks before closing the store.
        tasks = tuple(state.dream_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        # Drain queued writes before the store goes away (fast-ack pipeline).
        await state.pool.aclose()
        if store is None:
            await state.store.close()
        set_app_state(None)

    # FastAPI serves /docs, /redoc and /openapi.json unauthenticated by
    # default. The schema maps every route plus each
    # request/response shape, which is a free reconnaissance surface for a
    # public deployment. Opt in with PESTO_API_DOCS for local dev; production
    # never sets it.
    api_docs = bool(os.environ.get("PESTO_API_DOCS"))
    application = FastAPI(
        title="Pesto",
        version=server_version(),
        lifespan=lifespan,
        docs_url="/docs" if api_docs else None,
        redoc_url="/redoc" if api_docs else None,
        openapi_url="/openapi.json" if api_docs else None,
    )

    application.add_middleware(WikiBodyLimitMiddleware)

    @application.middleware("http")
    async def auth_middleware(request: Request, call_next):
        if request.url.path.startswith(("/mcp", "/namespaces", "/wiki/")):
            state = get_app_state()
            try:
                record = await authenticate(request, state.store)
                await enforce_rate_limit(
                    state.store, state.config, record.api_key_id, record.rpm_limit
                )
            except HTTPException as exc:
                return JSONResponse(
                    status_code=exc.status_code,
                    content={"detail": exc.detail},
                    headers=exc.headers,
                )
            token = _tenant_id_var.set(record.tenant_id)
            key_token = _api_key_id_var.set(record.api_key_id)
            agent_token = _bound_agent_id_var.set(record.agent_id)
            try:
                if request.method == "POST" and request.url.path.startswith("/mcp"):
                    body = await request.body()
                    try:
                        default_namespace = default_namespace_from_header(
                            request.headers.get("X-Pesto-Namespace")
                        )
                    except HTTPException as exc:
                        return JSONResponse(
                            status_code=exc.status_code,
                            content={"detail": exc.detail},
                        )
                    if default_namespace is not None:
                        body = prepare_default_namespace_mcp_body(
                            body, default_namespace
                        )
                    if record.agent_id is not None:
                        screened = prepare_bound_mcp_body(body, record.agent_id)
                        if isinstance(screened, JSONResponse):
                            return screened
                        body = screened
                    request._body = body
                response = await call_next(request)
            finally:
                _tenant_id_var.reset(token)
                _api_key_id_var.reset(key_token)
                _bound_agent_id_var.reset(agent_token)
            return response
        return await call_next(request)

    @application.get("/health")
    async def health():
        return {"status": "ok"}

    application.include_router(memories_router)
    application.include_router(topics_router)
    application.include_router(namespaces_router)
    application.include_router(viz_router)
    application.include_router(keys_router)
    application.include_router(wiki_router)
    application.include_router(dream_router)
    application.include_router(status_router)
    application.mount("/mcp", mcp_app)

    # Opt-in CORS (LIT-068 follow-up): lets a playground served by one
    # instance call another (e.g. local GUI -> production API). Off unless
    # PESTO_CORS_ORIGINS is set; explicit header auth only, no cookies, so
    # allowing a listed origin grants nothing without a valid API key.
    # Added after the auth @middleware so it sits outermost and answers
    # preflight OPTIONS before auth sees them.
    cors_origins = [
        o.strip()
        for o in os.environ.get("PESTO_CORS_ORIGINS", "").split(",")
        if o.strip()
    ]
    if cors_origins:
        from fastapi.middleware.cors import CORSMiddleware

        application.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["X-API-Key", "Content-Type"],
            max_age=600,
        )

    # Playground GUI (LIT-068): static assets only, gated by env so prod
    # deployments stay UI-free by default. The /viz data endpoints above are
    # always on — the GUI can point at any deployment with a valid API key.
    if os.environ.get("PESTO_PLAYGROUND"):
        application.mount(
            "/playground",
            StaticFiles(directory=Path(__file__).parent / "playground", html=True),
            name="playground",
        )

        # The bare origin is where auth flows and humans land by default —
        # send them to the GUI instead of a JSON 404 (LIT-074 follow-up).
        @application.get("/", include_in_schema=False)
        async def root_redirect():
            return RedirectResponse("/playground/")

    return application


app = create_app()
