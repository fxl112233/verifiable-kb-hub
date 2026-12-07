"""Read-Only Streamable HTTP MCP Endpoint (JSON-RPC 2.0) for downstream AI Agents.

Design boundary:
- Exposes STRICTLY read-only tools (no mutation/publish/delete tools are ever registered).
- Natively interoperable with `verifiable-writer-agent` (`KB_BACKEND=remote_mcp`, `REMOTE_MCP_URL=http://127.0.0.1:8770/mcp`).
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request, Response

from kb_hub.config import settings
from kb_hub.db import HubDatabase
from kb_hub.retrieval_guard import guarded_search
from kb_hub.wiki_service import WikiService

READONLY_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "list_clients",
        "description": "List available brands/tenants in the read-only Knowledge Base Hub.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tenant_id": {"type": "string", "default": "demo_tenant"},
            },
        },
    },
    {
        "name": "get_brand_boundaries",
        "description": "Read verified brand profile, approved claims, and compliance redlines (read-only).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "customer_code": {"type": "string"},
                "brand_code": {"type": "string"},
                "tenant_id": {"type": "string", "default": "demo_tenant"},
            },
        },
    },
    {
        "name": "list_wiki_pages",
        "description": "List verified Wiki page slugs and titles for a brand (read-only).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "customer_code": {"type": "string"},
                "brand_code": {"type": "string"},
                "tenant_id": {"type": "string", "default": "demo_tenant"},
            },
        },
    },
    {
        "name": "read_wiki_page",
        "description": "Read a specific verified Wiki page with its current version and exact IDs (read-only).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "customer_code": {"type": "string"},
                "brand_code": {"type": "string"},
                "slug": {"type": "string"},
                "tenant_id": {"type": "string", "default": "demo_tenant"},
            },
            "required": ["slug"],
        },
    },
    {
        "name": "search_brand_facts",
        "description": "Run Exact-ID Anti-Misattribution guarded search across active chunks for a brand (read-only).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "customer_code": {"type": "string"},
                "brand_code": {"type": "string"},
                "query": {"type": "string"},
                "top_k": {"type": "integer", "default": 5},
                "tenant_id": {"type": "string", "default": "demo_tenant"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "list_wiki_revisions",
        "description": "Inspect immutable revision history for a Wiki page (read-only).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "customer_code": {"type": "string"},
                "brand_code": {"type": "string"},
                "slug": {"type": "string"},
                "tenant_id": {"type": "string", "default": "demo_tenant"},
            },
            "required": ["slug"],
        },
    },
]

READONLY_TOOL_NAMES = frozenset(tool["name"] for tool in READONLY_TOOL_SCHEMAS)


def _jsonrpc_ok(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_err(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _resolve_brand_code(args: dict[str, Any]) -> str:
    code = str(args.get("customer_code") or args.get("brand_code") or "").strip()
    if not code:
        raise ValueError("Missing required 'customer_code' (or 'brand_code') argument.")
    return code


def build_mcp_router(db: HubDatabase, wiki_service: WikiService) -> APIRouter:
    router = APIRouter()

    def _check_mcp_auth(authorization: str | None, x_internal_key: str | None) -> None:
        required = (settings.mcp_key or "").strip()
        if not required:
            return
        token = ""
        if authorization:
            raw = authorization.strip()
            token = raw[7:].strip() if raw.lower().startswith("bearer ") else raw
        if token == required or (x_internal_key and x_internal_key.strip() == required):
            return
        raise HTTPException(status_code=401, detail="Invalid MCP key")

    def _execute_tool(name: str, arguments: dict[str, Any], default_tenant: str) -> Any:
        if name not in READONLY_TOOL_NAMES:
            raise PermissionError(f"Tool '{name}' is not in the read-only MCP allowlist.")

        tenant_id = str(arguments.get("tenant_id") or default_tenant or "demo_tenant").strip() or "demo_tenant"

        if name == "list_clients":
            brands = db.list_brands(tenant_id=tenant_id)
            return {"clients": brands}

        brand_code = _resolve_brand_code(arguments)

        if name == "get_brand_boundaries":
            brand = db.get_brand(tenant_id=tenant_id, brand_code=brand_code)
            if not brand:
                raise ValueError(f"Brand '{brand_code}' not found.")
            return brand

        if name == "list_wiki_pages":
            pages = wiki_service.list_pages(tenant_id=tenant_id, brand_code=brand_code)
            return {"brand_code": brand_code, "pages": pages}

        if name == "read_wiki_page":
            slug = str(arguments.get("slug") or "").strip()
            page = wiki_service.read_page(tenant_id=tenant_id, brand_code=brand_code, slug=slug)
            if not page:
                raise ValueError(f"Wiki page '{slug}' not found for brand '{brand_code}'.")
            return page

        if name == "search_brand_facts":
            query = str(arguments.get("query") or "").strip()
            top_k = int(arguments.get("top_k", 5) or 5)
            res = guarded_search(
                db,
                tenant_id=tenant_id,
                brand_code=brand_code,
                query=query,
                top_k=top_k,
            )
            matched_ids = sorted(
                {eid for item in res["results"] for eid in item.get("exact_id_hits", [])}
            )
            missing_ids = [qid for qid in res["query_exact_ids"] if qid not in matched_ids]
            diagnostics = {
                "query_exact_ids": res["query_exact_ids"],
                "matched_exact_ids": matched_ids,
                "missing_exact_ids": missing_ids,
                "near_miss_warnings": res["warnings"],
                "candidate_chunks": len(res["results"]),
            }
            return {
                "brand_code": brand_code,
                "query": query,
                "query_exact_ids": res["query_exact_ids"],
                "warnings": res["warnings"],
                "diagnostics": diagnostics,
                "hits": res["results"],
                "results": res["results"],
            }

        if name == "list_wiki_revisions":
            slug = str(arguments.get("slug") or "").strip()
            revs = wiki_service.list_revisions(tenant_id=tenant_id, brand_code=brand_code, slug=slug)
            return {"brand_code": brand_code, "slug": slug, "revisions": revs}

        raise PermissionError(f"Unsupported tool: {name}")

    @router.post("/mcp")
    async def mcp_endpoint(
        request: Request,
        response: Response,
        authorization: str | None = Header(default=None),
        x_internal_key: str | None = Header(default=None),
        x_tenant_id: str | None = Header(default="demo_tenant"),
        mcp_session_id: str | None = Header(default=None),
    ) -> Any:
        _check_mcp_auth(authorization, x_internal_key)

        try:
            body = await request.json()
        except Exception:
            return _jsonrpc_err(None, -32700, "Parse error: invalid JSON body.")

        if not isinstance(body, dict):
            return _jsonrpc_err(None, -32600, "Invalid Request: expected JSON-RPC object.")

        req_id = body.get("id")
        method = str(body.get("method") or "")
        params = body.get("params") or {}

        session_id = mcp_session_id or f"kbhub-{uuid.uuid4().hex[:12]}"
        response.headers["Mcp-Session-Id"] = session_id

        if method == "initialize":
            return _jsonrpc_ok(
                req_id,
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "verifiable-kb-hub", "version": "0.1.0"},
                },
            )

        if method in {"notifications/initialized", "notifications/cancelled"}:
            return Response(status_code=202, headers={"Mcp-Session-Id": session_id})

        if method == "ping":
            return _jsonrpc_ok(req_id, {})

        if method == "tools/list":
            return _jsonrpc_ok(req_id, {"tools": READONLY_TOOL_SCHEMAS})

        if method == "tools/call":
            if not isinstance(params, dict):
                return _jsonrpc_err(req_id, -32602, "Invalid params for tools/call.")
            tool_name = str(params.get("name") or "")
            arguments = params.get("arguments") or {}
            if not isinstance(arguments, dict):
                return _jsonrpc_err(req_id, -32602, "Tool arguments must be a JSON object.")
            try:
                payload = _execute_tool(tool_name, arguments, x_tenant_id or "demo_tenant")
                return _jsonrpc_ok(
                    req_id,
                    {
                        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                        "structuredContent": payload,
                        "isError": False,
                    },
                )
            except PermissionError as exc:
                return _jsonrpc_err(req_id, -32601, str(exc))
            except ValueError as exc:
                return _jsonrpc_err(req_id, -32602, str(exc))
            except Exception as exc:  # noqa: BLE001
                return _jsonrpc_err(req_id, -32603, f"Internal tool error: {exc}")

        return _jsonrpc_err(req_id, -32601, f"Method not found: {method}")

    return router
