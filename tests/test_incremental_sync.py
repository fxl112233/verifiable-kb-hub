"""Tests for Incremental Data-Source Connectors (Feishu / Notion / SHA-256 Dedup & Approval)."""

from pathlib import Path

from kb_hub.connectors import SyncService
from kb_hub.db import HubDatabase
from kb_hub.retrieval_guard import guarded_search
from kb_hub.wiki_service import WikiService


def test_incremental_sync_sha256_dedup_and_admin_activation(tmp_path: Path):
    db = HubDatabase(db_path=tmp_path / "sync.db")
    wiki_svc = WikiService(db)
    sync_svc = SyncService(db, wiki_svc)

    sources = sync_svc.ensure_default_sources(tenant_id="demo_tenant", brand_code="nebula_cloud")
    feishu_src = next(s for s in sources if s["connector_type"] == "feishu")

    # 1. First sync creates 1 pending candidate (CHG-NC-2026-412)
    run1 = sync_svc.run_incremental_sync(
        tenant_id="demo_tenant",
        brand_code="nebula_cloud",
        source_id=feishu_src["id"],
        actor="editor",
    )
    assert run1["fetched_count"] == 1
    assert run1["created_candidates"] == 1
    assert run1["skipped_unchanged"] == 0

    # Pending candidate is NOT searchable before admin approval!
    pre_search = guarded_search(db, tenant_id="demo_tenant", brand_code="nebula_cloud", query="CHG-NC-2026-412")
    assert all("CHG-NC-2026-412" not in r["exact_id_hits"] for r in pre_search["results"])

    # 2. Second identical sync skips unchanged content via SHA-256 hash
    run2 = sync_svc.run_incremental_sync(
        tenant_id="demo_tenant",
        brand_code="nebula_cloud",
        source_id=feishu_src["id"],
        actor="editor",
    )
    assert run2["created_candidates"] == 0
    assert run2["skipped_unchanged"] == 1

    # 3. Admin approves the candidate -> immediately searchable via Exact-ID Retrieval Guard!
    cand_id = run1["candidate_ids"][0]
    approved = sync_svc.review_candidate(
        tenant_id="demo_tenant",
        brand_code="nebula_cloud",
        candidate_id=cand_id,
        decision="approve",
        reviewer="admin",
    )
    assert approved["status"] == "approved"
    assert approved["merged_chunk_id"] is not None

    post_search = guarded_search(db, tenant_id="demo_tenant", brand_code="nebula_cloud", query="CHG-NC-2026-412")
    assert post_search["results"]
    assert "CHG-NC-2026-412" in post_search["results"][0]["exact_id_hits"]

    # 4. Upstream doc changes -> incremental sync detects new SHA-256 hash and stages new candidate
    run3 = sync_svc.run_incremental_sync(
        tenant_id="demo_tenant",
        brand_code="nebula_cloud",
        source_id=feishu_src["id"],
        actor="editor",
        custom_items=[
            {
                "external_id": "fs_doc_2026q4_net",
                "doc_slug": "network_upgrade_2026q4",
                "title": "飞书文档：2026 Q4 RoCEv2 固件升级修订版",
                "content": "变更单 `CHG-NC-2026-413` 补充：跨机通信抖动进一步降至 22%。",
            }
        ],
    )
    assert run3["created_candidates"] == 1
    assert run3["skipped_unchanged"] == 0
