"""Role-based access control (RBAC) for Verifiable KB Hub.

Roles:
- `admin`: full governance access (approve/reject Wiki drafts, rollback revisions, approve sync candidates)
- `editor`: can interact with Wiki Maintenance Agent to propose drafts & trigger source scans (cannot publish live)
- `viewer`: read-only access to Wiki, revisions, retrieval debugger, and entity graph
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Header, HTTPException

from kb_hub.config import settings


@dataclass(frozen=True)
class Actor:
    role: str  # "admin" | "editor" | "viewer"
    tenant_id: str
    actor_name: str


def resolve_actor(authorization: str | None = None, x_tenant_id: str | None = None) -> Actor:
    tenant = (x_tenant_id or "demo_tenant").strip() or "demo_tenant"
    token = ""
    if authorization:
        raw = authorization.strip()
        token = raw[7:].strip() if raw.lower().startswith("bearer ") else raw

    if token == settings.admin_token:
        return Actor(role="admin", tenant_id=tenant, actor_name="admin")
    if token == settings.editor_token:
        return Actor(role="editor", tenant_id=tenant, actor_name="editor")
    if token == settings.viewer_token or not token:
        # Anonymous demo access defaults to strictly read-only viewer
        return Actor(role="viewer", tenant_id=tenant, actor_name="viewer")
    raise HTTPException(status_code=401, detail="Invalid bearer token")


async def get_current_actor(
    authorization: str | None = Header(default=None),
    x_tenant_id: str | None = Header(default="demo_tenant"),
) -> Actor:
    return resolve_actor(authorization=authorization, x_tenant_id=x_tenant_id)


def require_role(actor: Actor, allowed: set[str]) -> None:
    if actor.role not in allowed:
        raise HTTPException(
            status_code=403,
            detail=f"Role '{actor.role}' is not permitted for this action (requires one of {sorted(allowed)}).",
        )
