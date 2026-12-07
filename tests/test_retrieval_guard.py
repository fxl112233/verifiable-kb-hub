"""Tests for Exact-ID Anti-Misattribution Retrieval Guard, Redlines & Readiness Linter."""

from pathlib import Path

from kb_hub.db import HubDatabase
from kb_hub.retrieval_guard import check_redlines, extract_exact_ids, guarded_search, lint_knowledge_base


def test_extract_exact_ids_filters_plain_hyphenated_words():
    text = (
        "Read-Only Multi-Tenant doc referencing ISO-27001-NC-2026, SOC2-T2-2026-8841, "
        "SLA-99.95%, NC-H20-8X, LAB-LB-2026-041, SC10631011500921."
    )
    ids = extract_exact_ids(text)
    assert "ISO-27001-NC-2026" in ids
    assert "SOC2-T2-2026-8841" in ids
    assert "SLA-99.95%" in ids
    assert "NC-H20-8X" in ids
    assert "LAB-LB-2026-041" in ids
    assert "SC10631011500921" in ids
    assert "Read-Only" not in ids
    assert "Multi-Tenant" not in ids


def test_guarded_search_exact_id_boost_and_near_miss_warning(tmp_path: Path):
    db = HubDatabase(db_path=tmp_path / "guard.db")

    # 1. Exact ID hit boosts SLA chunk to rank #1
    res = guarded_search(db, tenant_id="demo_tenant", brand_code="nebula_cloud", query="SLA-99.95% 赔付梯度")
    assert res["exact_id_mode"] is True
    assert res["results"]
    assert "SLA-99.95%" in res["results"][0]["exact_id_hits"]
    assert not res["warnings"]

    # 2. Querying a non-existent sibling certificate (ISO-27001-NC-2025) warns against substituting ISO-27001-NC-2026
    near = guarded_search(db, tenant_id="demo_tenant", brand_code="nebula_cloud", query="ISO-27001-NC-2025 证书")
    assert any("near-miss sibling" in w.lower() and "ISO-27001-NC-2026" in w for w in near["warnings"])

    # 3. Querying deprecated ISO-27001-NC-2023 surfaces explicit deprecation warning
    dep = guarded_search(db, tenant_id="demo_tenant", brand_code="nebula_cloud", query="ISO-27001-NC-2023")
    assert dep["results"]
    assert dep["results"][0]["deprecation_warning"] is not None
    assert any("deprecated" in w.lower() for w in dep["warnings"])


def test_guarded_search_enforces_brand_isolation(tmp_path: Path):
    db = HubDatabase(db_path=tmp_path / "iso.db")
    # Searching nebula_cloud for LumaBrew's license SC10631011500921 must NOT leak LumaBrew chunks
    res = guarded_search(db, tenant_id="demo_tenant", brand_code="nebula_cloud", query="SC10631011500921")
    assert all("luma_brew" not in r["chunk_id"] for r in res["results"])
    assert any("not found" in w.lower() for w in res["warnings"])


def test_lint_and_redline_checks(tmp_path: Path):
    db = HubDatabase(db_path=tmp_path / "lint.db")
    lint = lint_knowledge_base(db, tenant_id="demo_tenant", brand_code="nebula_cloud")
    assert lint["status"] == "healthy"
    assert lint["readiness_score"] >= 90
    assert lint["stats"]["wiki_pages"] == 2

    brand = db.get_brand(tenant_id="demo_tenant", brand_code="nebula_cloud")
    assert brand is not None
    violations = check_redlines(brand, "我们承诺 100% 零宕机，全行业第一！")
    assert len(violations) == 2
