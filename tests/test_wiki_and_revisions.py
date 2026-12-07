"""Tests for Enterprise Wiki, Append-Only Revisions, Rollback, Chunks & Entity Graph."""

from pathlib import Path

from kb_hub.db import HubDatabase
from kb_hub.retrieval_guard import guarded_search
from kb_hub.wiki_service import WikiService


def test_wiki_publish_revision_and_immutable_rollback(tmp_path: Path):
    db = HubDatabase(db_path=tmp_path / "wiki.db")
    svc = WikiService(db)

    v1 = svc.read_page(tenant_id="demo_tenant", brand_code="nebula_cloud", slug="products")
    assert v1 is not None
    assert v1["current_version"] == 1
    assert "NC-H20-8X" in v1["exact_ids"]

    # Publish v2 with updated pricing & new SKU code
    v2 = svc.publish_revision(
        tenant_id="demo_tenant",
        brand_code="nebula_cloud",
        slug="products",
        title="算力机型矩阵（v2 更新）",
        content="# 机型更新\n\n新增 `NC-H20-16X` 旗舰集群节点，支持 800Gbps 互联。",
        change_summary="Add NC-H20-16X SKU",
        author="admin",
    )
    assert v2["current_version"] == 2
    assert "NC-H20-16X" in v2["exact_ids"]

    # Search immediately sees v2 chunk and deactivates v1 wiki chunk
    search_v2 = guarded_search(db, tenant_id="demo_tenant", brand_code="nebula_cloud", query="NC-H20-16X")
    assert search_v2["results"]
    assert search_v2["results"][0]["chunk_id"] == "nebula_cloud:wiki:products#v2"

    # Rollback to v1 creates append-only v3 (never deletes v2 from revision history!)
    v3 = svc.rollback_revision(
        tenant_id="demo_tenant",
        brand_code="nebula_cloud",
        slug="products",
        target_version=1,
        actor="admin",
        reason="Revert unreleased SKU",
    )
    assert v3["current_version"] == 3
    assert "NC-H20-16X" not in v3["content"]
    assert "NC-H20-8X" in v3["content"]

    revs = svc.list_revisions(tenant_id="demo_tenant", brand_code="nebula_cloud", slug="products")
    assert [r["version_no"] for r in revs] == [3, 2, 1]
    assert "Rollback to v1" in revs[0]["change_summary"]

    # Audit log records publish + rollback
    logs = svc.list_audit_logs(tenant_id="demo_tenant", brand_code="nebula_cloud")
    actions = [l["action"] for l in logs]
    assert "wiki.publish" in actions
    assert "wiki.rollback" in actions


def test_entity_graph_and_chunk_deactivation(tmp_path: Path):
    db = HubDatabase(db_path=tmp_path / "graph.db")
    svc = WikiService(db)

    full = svc.get_entity_graph(tenant_id="demo_tenant", brand_code="nebula_cloud")
    assert full["stats"]["entity_count"] == 5
    assert full["stats"]["relation_count"] == 3

    focused = svc.get_entity_graph(tenant_id="demo_tenant", brand_code="nebula_cloud", focus_entity="NC-H20-8X")
    assert focused["stats"]["relation_count"] == 1
    assert focused["relations"][0]["target"] == "SLA-99.95%"

    chunk = svc.upsert_chunk(
        tenant_id="demo_tenant",
        brand_code="nebula_cloud",
        doc_slug="temp_notice",
        title="临时运维公告",
        content="临时工单编号 `OPS-2026-991` 维护窗口。",
        actor="admin",
    )
    assert svc.deactivate_chunk(
        tenant_id="demo_tenant",
        brand_code="nebula_cloud",
        chunk_id=chunk["chunk_id"],
        actor="admin",
    )
    res = guarded_search(db, tenant_id="demo_tenant", brand_code="nebula_cloud", query="OPS-2026-991")
    assert all(r["chunk_id"] != chunk["chunk_id"] for r in res["results"])
