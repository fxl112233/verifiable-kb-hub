"""FastAPI application for Verifiable KB Hub: Governance REST API + Read-Only MCP + Portal UI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from kb_hub.auth import Actor, get_current_actor, require_role
from kb_hub.config import PROJECT_ROOT, settings
from kb_hub.connectors import SyncService
from kb_hub.db import HubDatabase, default_db
from kb_hub.mcp_endpoint import READONLY_TOOL_SCHEMAS, build_mcp_router
from kb_hub.retrieval_guard import guarded_search, lint_knowledge_base
from kb_hub.wiki_agent import WikiMaintenanceAgent
from kb_hub.wiki_service import WikiService


class WikiRollbackRequest(BaseModel):
    target_version: int = Field(..., ge=1)
    reason: str = ""


class ChunkUpsertRequest(BaseModel):
    doc_slug: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    content: str = Field(..., min_length=1)
    source_type: str = "doc"


class SearchRequest(BaseModel):
    brand_code: str = Field(..., min_length=1)
    query: str = Field(..., min_length=1)
    top_k: int = Field(default=5, ge=1, le=20)


class ProposeDraftRequest(BaseModel):
    brand_code: str = Field(..., min_length=1)
    slug: str = Field(..., min_length=1)
    instruction: str = Field(..., min_length=2)
    proposed_title_override: str | None = None
    proposed_content_override: str | None = None


class ReviewDraftRequest(BaseModel):
    brand_code: str = Field(..., min_length=1)
    decision: str = Field(..., pattern="^(approve|reject)$")
    note: str = ""
    force: bool = False


class RegisterSourceRequest(BaseModel):
    brand_code: str = Field(..., min_length=1)
    connector_type: str = Field(..., pattern="^(feishu|notion|markdown_feed)$")
    name: str = Field(..., min_length=1)
    config: dict[str, Any] = Field(default_factory=dict)


class RunSyncRequest(BaseModel):
    brand_code: str = Field(..., min_length=1)
    custom_items: list[dict[str, Any]] | None = None


class ReviewCandidateRequest(BaseModel):
    brand_code: str = Field(..., min_length=1)
    decision: str = Field(..., pattern="^(approve|reject)$")


def create_app(db: HubDatabase | None = None) -> FastAPI:
    active_db = db or default_db
    wiki_service = WikiService(active_db)
    wiki_agent = WikiMaintenanceAgent(active_db, wiki_service)
    sync_service = SyncService(active_db, wiki_service)

    app = FastAPI(
        title="Verifiable KB Hub",
        version="0.1.0",
        description="Multi-tenant Enterprise Knowledge Base Hub with Versioned Wiki, Exact-ID Retrieval Guard, Wiki Maintenance Agent, Incremental Sync & Read-Only MCP.",
    )

    # Mount read-only MCP endpoint (/mcp)
    app.include_router(build_mcp_router(active_db, wiki_service))

    # Mount zero-build portal assets if present
    portal_dir = PROJECT_ROOT / "portal"
    if portal_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(portal_dir)), name="portal_assets")

    @app.get("/")
    async def portal_home() -> Any:
        index_html = portal_dir / "index.html"
        if index_html.exists():
            return FileResponse(str(index_html))
        return {"service": "verifiable-kb-hub", "mcp_endpoint": "/mcp", "docs": "/docs"}

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {
            "status": "ok",
            "service": "verifiable-kb-hub",
            "readonly_mcp_tools": [t["name"] for t in READONLY_TOOL_SCHEMAS],
            "llm_provider": settings.llm_provider,
        }

    @app.get("/api/whoami")
    async def whoami(actor: Actor = Depends(get_current_actor)) -> dict[str, Any]:
        return {
            "role": actor.role,
            "tenant_id": actor.tenant_id,
            "actor_name": actor.actor_name,
            "permissions": {
                "can_propose_draft": actor.role in {"admin", "editor"},
                "can_approve_publish": actor.role == "admin",
                "can_rollback": actor.role == "admin",
                "can_run_sync": actor.role in {"admin", "editor"},
                "can_approve_candidate": actor.role == "admin",
            },
        }

    @app.get("/api/brands")
    async def list_brands(actor: Actor = Depends(get_current_actor)) -> dict[str, Any]:
        brands = active_db.list_brands(tenant_id=actor.tenant_id)
        for b in brands:
            sync_service.ensure_default_sources(tenant_id=actor.tenant_id, brand_code=b["brand_code"])
        return {"tenant_id": actor.tenant_id, "brands": brands}

    @app.get("/api/wiki")
    async def list_wiki(
        brand_code: str = Query(...),
        actor: Actor = Depends(get_current_actor),
    ) -> dict[str, Any]:
        pages = wiki_service.list_pages(tenant_id=actor.tenant_id, brand_code=brand_code)
        return {"brand_code": brand_code, "pages": pages}

    @app.get("/api/wiki/{slug}")
    async def read_wiki(
        slug: str,
        brand_code: str = Query(...),
        actor: Actor = Depends(get_current_actor),
    ) -> dict[str, Any]:
        page = wiki_service.read_page(tenant_id=actor.tenant_id, brand_code=brand_code, slug=slug)
        if not page:
            raise HTTPException(status_code=404, detail=f"Wiki page '{slug}' not found.")
        return page

    @app.get("/api/wiki/{slug}/revisions")
    async def list_wiki_revisions(
        slug: str,
        brand_code: str = Query(...),
        actor: Actor = Depends(get_current_actor),
    ) -> dict[str, Any]:
        revs = wiki_service.list_revisions(tenant_id=actor.tenant_id, brand_code=brand_code, slug=slug)
        return {"brand_code": brand_code, "slug": slug, "revisions": revs}

    @app.post("/api/wiki/{slug}/rollback")
    async def rollback_wiki(
        slug: str,
        req: WikiRollbackRequest,
        brand_code: str = Query(...),
        actor: Actor = Depends(get_current_actor),
    ) -> dict[str, Any]:
        require_role(actor, {"admin"})
        try:
            page = wiki_service.rollback_revision(
                tenant_id=actor.tenant_id,
                brand_code=brand_code,
                slug=slug,
                target_version=req.target_version,
                actor=actor.actor_name,
                reason=req.reason,
            )
            return {"status": "rolled_back", "page": page}
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/chunks")
    async def list_chunks(
        brand_code: str = Query(...),
        include_inactive: bool = Query(default=False),
        actor: Actor = Depends(get_current_actor),
    ) -> dict[str, Any]:
        chunks = wiki_service.list_chunks(
            tenant_id=actor.tenant_id,
            brand_code=brand_code,
            include_inactive=include_inactive,
        )
        return {"brand_code": brand_code, "chunks": chunks}

    @app.post("/api/chunks")
    async def upsert_chunk(
        req: ChunkUpsertRequest,
        brand_code: str = Query(...),
        actor: Actor = Depends(get_current_actor),
    ) -> dict[str, Any]:
        require_role(actor, {"admin"})
        chunk = wiki_service.upsert_chunk(
            tenant_id=actor.tenant_id,
            brand_code=brand_code,
            doc_slug=req.doc_slug,
            title=req.title,
            content=req.content,
            source_type=req.source_type,
            actor=actor.actor_name,
        )
        return {"chunk": chunk}

    @app.post("/api/search")
    async def search_kb(
        req: SearchRequest,
        actor: Actor = Depends(get_current_actor),
    ) -> dict[str, Any]:
        return guarded_search(
            active_db,
            tenant_id=actor.tenant_id,
            brand_code=req.brand_code,
            query=req.query,
            top_k=req.top_k,
        )

    @app.get("/api/graph")
    async def get_graph(
        brand_code: str = Query(...),
        focus_entity: str | None = Query(default=None),
        actor: Actor = Depends(get_current_actor),
    ) -> dict[str, Any]:
        return wiki_service.get_entity_graph(
            tenant_id=actor.tenant_id,
            brand_code=brand_code,
            focus_entity=focus_entity,
        )

    @app.get("/api/lint")
    async def lint_kb(
        brand_code: str = Query(...),
        actor: Actor = Depends(get_current_actor),
    ) -> dict[str, Any]:
        return lint_knowledge_base(active_db, tenant_id=actor.tenant_id, brand_code=brand_code)

    @app.post("/api/wiki-agent/propose")
    async def propose_wiki_draft(
        req: ProposeDraftRequest,
        actor: Actor = Depends(get_current_actor),
    ) -> dict[str, Any]:
        require_role(actor, {"admin", "editor"})
        try:
            draft = wiki_agent.propose_draft(
                tenant_id=actor.tenant_id,
                brand_code=req.brand_code,
                slug=req.slug,
                instruction=req.instruction,
                actor=actor.actor_name,
                proposed_title_override=req.proposed_title_override,
                proposed_content_override=req.proposed_content_override,
            )
            return {"draft": draft}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/drafts")
    async def list_drafts(
        brand_code: str = Query(...),
        status: str | None = Query(default=None),
        actor: Actor = Depends(get_current_actor),
    ) -> dict[str, Any]:
        drafts = wiki_agent.list_drafts(tenant_id=actor.tenant_id, brand_code=brand_code, status=status)
        return {"brand_code": brand_code, "drafts": drafts}

    @app.post("/api/drafts/{draft_id}/review")
    async def review_draft(
        draft_id: str,
        req: ReviewDraftRequest,
        actor: Actor = Depends(get_current_actor),
    ) -> dict[str, Any]:
        require_role(actor, {"admin"})
        try:
            draft = wiki_agent.review_draft(
                tenant_id=actor.tenant_id,
                brand_code=req.brand_code,
                draft_id=draft_id,
                decision=req.decision,
                reviewer=actor.actor_name,
                note=req.note,
                force=req.force,
            )
            return {"draft": draft}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/sources")
    async def list_sources(
        brand_code: str = Query(...),
        actor: Actor = Depends(get_current_actor),
    ) -> dict[str, Any]:
        sources = sync_service.ensure_default_sources(tenant_id=actor.tenant_id, brand_code=brand_code)
        return {"brand_code": brand_code, "sources": sources}

    @app.post("/api/sources")
    async def register_source(
        req: RegisterSourceRequest,
        actor: Actor = Depends(get_current_actor),
    ) -> dict[str, Any]:
        require_role(actor, {"admin"})
        try:
            source = sync_service.register_source(
                tenant_id=actor.tenant_id,
                brand_code=req.brand_code,
                connector_type=req.connector_type,
                name=req.name,
                config=req.config,
                actor=actor.actor_name,
            )
            return {"source": source}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/sources/{source_id}/sync")
    async def trigger_sync(
        source_id: str,
        req: RunSyncRequest,
        actor: Actor = Depends(get_current_actor),
    ) -> dict[str, Any]:
        require_role(actor, {"admin", "editor"})
        try:
            summary = sync_service.run_incremental_sync(
                tenant_id=actor.tenant_id,
                brand_code=req.brand_code,
                source_id=source_id,
                actor=actor.actor_name,
                custom_items=req.custom_items,
            )
            return {"sync": summary}
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/candidates")
    async def list_candidates(
        brand_code: str = Query(...),
        status: str | None = Query(default=None),
        actor: Actor = Depends(get_current_actor),
    ) -> dict[str, Any]:
        candidates = sync_service.list_candidates(
            tenant_id=actor.tenant_id,
            brand_code=brand_code,
            status=status,
        )
        return {"brand_code": brand_code, "candidates": candidates}

    @app.post("/api/candidates/{candidate_id}/review")
    async def review_candidate(
        candidate_id: str,
        req: ReviewCandidateRequest,
        actor: Actor = Depends(get_current_actor),
    ) -> dict[str, Any]:
        require_role(actor, {"admin"})
        try:
            cand = sync_service.review_candidate(
                tenant_id=actor.tenant_id,
                brand_code=req.brand_code,
                candidate_id=candidate_id,
                decision=req.decision,
                reviewer=actor.actor_name,
            )
            return {"candidate": cand}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/audit")
    async def list_audit(
        brand_code: str = Query(...),
        limit: int = Query(default=50, ge=1, le=200),
        actor: Actor = Depends(get_current_actor),
    ) -> dict[str, Any]:
        logs = wiki_service.list_audit_logs(tenant_id=actor.tenant_id, brand_code=brand_code, limit=limit)
        return {"brand_code": brand_code, "logs": logs}

    return app


app = create_app()
