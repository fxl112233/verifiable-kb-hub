"""Tests for Conversational Wiki Maintenance Agent, Redline Gate & RBAC Draft Review."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kb_hub.app import create_app
from kb_hub.db import HubDatabase
from kb_hub.wiki_agent import WikiMaintenanceAgent
from kb_hub.wiki_service import WikiService


def test_agent_proposes_draft_without_mutating_live_wiki_until_admin_approves(tmp_path: Path):
    db = HubDatabase(db_path=tmp_path / "agent.db")
    app = create_app(db=db)
    client = TestClient(app)

    editor_headers = {"Authorization": "Bearer demo-editor-token"}
    admin_headers = {"Authorization": "Bearer demo-admin-token"}
    viewer_headers = {"Authorization": "Bearer demo-viewer-token"}

    # 1. Viewer cannot propose drafts (403)
    r_viewer = client.post(
        "/api/wiki-agent/propose",
        headers=viewer_headers,
        json={"brand_code": "nebula_cloud", "slug": "overview", "instruction": "补充 SLA-99.95% 说明"},
    )
    assert r_viewer.status_code == 403

    # 2. Editor proposes a draft via Wiki Maintenance Agent
    r_prop = client.post(
        "/api/wiki-agent/propose",
        headers=editor_headers,
        json={
            "brand_code": "nebula_cloud",
            "slug": "overview",
            "instruction": "补充运维承诺：月度可用性遵循 SLA-99.95% 协议，支持工单响应。",
        },
    )
    assert r_prop.status_code == 200
    draft = r_prop.json()["draft"]
    assert draft["status"] == "pending"
    assert draft["diff_preview"]
    assert not draft["redline_violations"]

    # 3. Live Wiki is STILL v1 (untouched before approval!)
    live_before = client.get("/api/wiki/overview?brand_code=nebula_cloud", headers=viewer_headers).json()
    assert live_before["current_version"] == 1
    assert "维护补充更新" not in live_before["content"]

    # 4. Editor CANNOT approve their own draft (403 RBAC boundary!)
    r_editor_approve = client.post(
        f"/api/drafts/{draft['id']}/review",
        headers=editor_headers,
        json={"brand_code": "nebula_cloud", "decision": "approve"},
    )
    assert r_editor_approve.status_code == 403

    # 5. Admin approves draft -> live Wiki atomically publishes v2!
    r_admin_approve = client.post(
        f"/api/drafts/{draft['id']}/review",
        headers=admin_headers,
        json={"brand_code": "nebula_cloud", "decision": "approve", "note": "Verified against SLA doc"},
    )
    assert r_admin_approve.status_code == 200
    reviewed = r_admin_approve.json()["draft"]
    assert reviewed["status"] == "approved"
    assert reviewed["published_version"] == 2

    live_after = client.get("/api/wiki/overview?brand_code=nebula_cloud", headers=viewer_headers).json()
    assert live_after["current_version"] == 2
    assert "SLA-99.95%" in live_after["content"]


def test_draft_with_redline_violation_is_blocked_on_approve(tmp_path: Path):
    db = HubDatabase(db_path=tmp_path / "redline.db")
    wiki_svc = WikiService(db)
    agent = WikiMaintenanceAgent(db, wiki_svc)

    draft = agent.propose_draft(
        tenant_id="demo_tenant",
        brand_code="nebula_cloud",
        slug="overview",
        instruction="对外宣称 100% 零宕机，全行业第一！",
        actor="editor",
    )
    assert len(draft["redline_violations"]) == 2

    with pytest.raises(ValueError, match="compliance redline"):
        agent.review_draft(
            tenant_id="demo_tenant",
            brand_code="nebula_cloud",
            draft_id=draft["id"],
            decision="approve",
            reviewer="admin",
        )
