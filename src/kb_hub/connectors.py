"""Pluggable Incremental Data-Source Connectors with SHA-256 Content-Hash Deduplication."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from kb_hub.db import HubDatabase, sha256_text, utc_now
from kb_hub.wiki_service import WikiService


@dataclass(frozen=True)
class ConnectorItem:
    external_id: str
    doc_slug: str
    title: str
    content: str
    source_type: str


class BaseConnector(ABC):
    connector_type: str

    @abstractmethod
    def fetch_items(self, brand_code: str, config: dict[str, Any]) -> list[ConnectorItem]:
        """Fetch latest documents from the upstream source."""


class FeishuDocConnector(BaseConnector):
    """Feishu / Lark Wiki & Docs incremental sync adapter (with deterministic offline demo feed)."""

    connector_type = "feishu"

    def fetch_items(self, brand_code: str, config: dict[str, Any]) -> list[ConnectorItem]:
        if config.get("items"):
            return [
                ConnectorItem(
                    external_id=str(it["external_id"]),
                    doc_slug=str(it.get("doc_slug") or it["external_id"]),
                    title=str(it["title"]),
                    content=str(it["content"]),
                    source_type="feishu",
                )
                for it in config["items"]
            ]
        if brand_code == "nebula_cloud":
            return [
                ConnectorItem(
                    external_id="fs_doc_2026q4_net",
                    doc_slug="network_upgrade_2026q4",
                    title="飞书文档：2026 Q4 RoCEv2 无损网络固件升级公告",
                    content=(
                        "运维变更单 `CHG-NC-2026-412`：所有 `NC-H20-8X` 与 `NC-A800-8X` 集群已完成 "
                        "400Gbps RoCEv2 拥塞控制固件升级，跨机通信抖动降低 18%，月度可用性继续遵循 `SLA-99.95%` 协议。"
                    ),
                    source_type="feishu",
                )
            ]
        return [
            ConnectorItem(
                external_id="fs_doc_lb_autumn",
                doc_slug="seasonal_coldbrew_2026",
                title="飞书文档：2026 秋季限定耶加雪菲冷萃说明",
                content=(
                    "新品编号 `LB-YG-03` 耶加雪菲水洗冷萃黑咖：250ml 单瓶 20 元，0 糖 0 脂，"
                    "遵循食品生产许可证 `SC10631011500921`，覆盖 28 个核心城市顺丰冷链次日达。"
                ),
                source_type="feishu",
            )
        ]


class NotionPageConnector(BaseConnector):
    """Notion workspace database/page incremental sync adapter."""

    connector_type = "notion"

    def fetch_items(self, brand_code: str, config: dict[str, Any]) -> list[ConnectorItem]:
        if config.get("items"):
            return [
                ConnectorItem(
                    external_id=str(it["external_id"]),
                    doc_slug=str(it.get("doc_slug") or it["external_id"]),
                    title=str(it["title"]),
                    content=str(it["content"]),
                    source_type="notion",
                )
                for it in config["items"]
            ]
        if brand_code == "nebula_cloud":
            return [
                ConnectorItem(
                    external_id="nt_page_audit_2026",
                    doc_slug="security_audit_faq",
                    title="Notion 知识库：政企客户安全审计高频问答",
                    content=(
                        "审计答复模板：对外仅允许引用现行有效证书 `ISO-27001-NC-2026`、`SOC2-T2-2026-8841` "
                        "与等保三级备案 `MLPS-3-BJ-202509`；旧版 `ISO-27001-NC-2023` 已过期废止，严禁出现在投标材料中。"
                    ),
                    source_type="notion",
                )
            ]
        return [
            ConnectorItem(
                external_id="nt_page_lb_storage",
                doc_slug="coldchain_sop",
                title="Notion 知识库：冷链配送与签收温度核验 SOP",
                content=(
                    "鹿鸣咖啡所有在售冷萃 SKU（`LB-CB-01`、`LB-OL-02`）出库冰袋配比确保 24 小时箱内 0-4°C，"
                    "参考质检批次 `LAB-LB-2026-041`，收货后建议 48 小时内冷藏饮用。"
                ),
                source_type="notion",
            )
        ]


class MarkdownFeedConnector(BaseConnector):
    """Generic Markdown / webhook payload feed adapter."""

    connector_type = "markdown_feed"

    def fetch_items(self, brand_code: str, config: dict[str, Any]) -> list[ConnectorItem]:
        return [
            ConnectorItem(
                external_id=str(it["external_id"]),
                doc_slug=str(it.get("doc_slug") or it["external_id"]),
                title=str(it["title"]),
                content=str(it["content"]),
                source_type="markdown_feed",
            )
            for it in config.get("items", [])
        ]


CONNECTOR_REGISTRY: dict[str, BaseConnector] = {
    "feishu": FeishuDocConnector(),
    "notion": NotionPageConnector(),
    "markdown_feed": MarkdownFeedConnector(),
}


class SyncService:
    """Orchestrates incremental source polling, SHA-256 dedup, and admin candidate approval."""

    def __init__(self, db: HubDatabase, wiki_service: WikiService) -> None:
        self.db = db
        self.wiki_service = wiki_service

    def ensure_default_sources(self, *, tenant_id: str, brand_code: str) -> list[dict[str, Any]]:
        existing = self.list_sources(tenant_id=tenant_id, brand_code=brand_code)
        if existing:
            return existing
        now = utc_now()
        defaults = [
            (f"src_{brand_code}_feishu", "feishu", "飞书文档空间（增量同步）"),
            (f"src_{brand_code}_notion", "notion", "Notion 合规知识库（增量同步）"),
        ]
        with self.db._lock, self.db.connect() as conn:
            for sid, ctype, name in defaults:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO sync_sources
                    (id, tenant_id, brand_code, connector_type, name, config_json, created_at)
                    VALUES (?, ?, ?, ?, ?, '{}', ?)
                    """,
                    (sid, tenant_id, brand_code, ctype, name, now),
                )
        return self.list_sources(tenant_id=tenant_id, brand_code=brand_code)

    def register_source(
        self,
        *,
        tenant_id: str,
        brand_code: str,
        connector_type: str,
        name: str,
        config: dict[str, Any] | None,
        actor: str,
    ) -> dict[str, Any]:
        if connector_type not in CONNECTOR_REGISTRY:
            raise ValueError(f"Unsupported connector_type '{connector_type}'. Supported: {sorted(CONNECTOR_REGISTRY)}")
        sid = self.db.new_id("src")
        now = utc_now()
        with self.db._lock, self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO sync_sources (id, tenant_id, brand_code, connector_type, name, config_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (sid, tenant_id, brand_code, connector_type, name, json.dumps(config or {}, ensure_ascii=False), now),
            )
        self.db.log_audit(
            tenant_id=tenant_id,
            brand_code=brand_code,
            actor=actor,
            action="sync.register_source",
            target_id=sid,
            detail={"connector_type": connector_type, "name": name},
        )
        return {
            "id": sid,
            "tenant_id": tenant_id,
            "brand_code": brand_code,
            "connector_type": connector_type,
            "name": name,
            "config": config or {},
            "last_synced_at": None,
            "created_at": now,
        }

    def list_sources(self, *, tenant_id: str, brand_code: str) -> list[dict[str, Any]]:
        with self.db._lock, self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM sync_sources WHERE tenant_id = ? AND brand_code = ? ORDER BY created_at ASC",
                (tenant_id, brand_code),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["config"] = json.loads(d.pop("config_json") or "{}")
                out.append(d)
            return out

    def run_incremental_sync(
        self,
        *,
        tenant_id: str,
        brand_code: str,
        source_id: str,
        actor: str,
        custom_items: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Pull items from a source, skip SHA-256 unchanged content, and stage changes as pending candidates."""
        with self.db._lock, self.db.connect() as conn:
            src = conn.execute(
                "SELECT * FROM sync_sources WHERE id = ? AND tenant_id = ? AND brand_code = ?",
                (source_id, tenant_id, brand_code),
            ).fetchone()
        if not src:
            raise ValueError(f"Sync source '{source_id}' not found.")

        connector_type = src["connector_type"]
        connector = CONNECTOR_REGISTRY[connector_type]
        config = json.loads(src["config_json"] or "{}")
        if custom_items is not None:
            config = {**config, "items": custom_items}

        items = connector.fetch_items(brand_code=brand_code, config=config)
        now = utc_now()
        created_ids: list[str] = []
        skipped_unchanged = 0

        with self.db._lock, self.db.connect() as conn:
            for item in items:
                c_hash = sha256_text(item.content)
                # Deduplicate against already active chunks AND pending/approved candidates
                existing_chunk = conn.execute(
                    """
                    SELECT 1 FROM chunks
                    WHERE tenant_id = ? AND brand_code = ? AND content_hash = ? AND is_active = 1
                    LIMIT 1
                    """,
                    (tenant_id, brand_code, c_hash),
                ).fetchone()
                existing_cand = conn.execute(
                    """
                    SELECT 1 FROM sync_candidates
                    WHERE tenant_id = ? AND brand_code = ? AND external_id = ? AND content_hash = ?
                      AND status IN ('pending', 'approved')
                    LIMIT 1
                    """,
                    (tenant_id, brand_code, item.external_id, c_hash),
                ).fetchone()
                if existing_chunk or existing_cand:
                    skipped_unchanged += 1
                    continue

                cand_id = self.db.new_id("cand")
                conn.execute(
                    """
                    INSERT INTO sync_candidates
                    (id, source_id, tenant_id, brand_code, external_id, doc_slug, title, content, content_hash, status, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                    """,
                    (
                        cand_id,
                        source_id,
                        tenant_id,
                        brand_code,
                        item.external_id,
                        item.doc_slug,
                        item.title,
                        item.content,
                        c_hash,
                        now,
                        now,
                    ),
                )
                created_ids.append(cand_id)

            conn.execute("UPDATE sync_sources SET last_synced_at = ? WHERE id = ?", (now, source_id))

        self.db.log_audit(
            tenant_id=tenant_id,
            brand_code=brand_code,
            actor=actor,
            action="sync.run",
            target_id=source_id,
            detail={
                "connector_type": connector_type,
                "fetched": len(items),
                "created_candidates": len(created_ids),
                "skipped_unchanged": skipped_unchanged,
            },
        )
        return {
            "source_id": source_id,
            "connector_type": connector_type,
            "fetched_count": len(items),
            "created_candidates": len(created_ids),
            "skipped_unchanged": skipped_unchanged,
            "candidate_ids": created_ids,
            "synced_at": now,
        }

    def list_candidates(
        self,
        *,
        tenant_id: str,
        brand_code: str,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM sync_candidates WHERE tenant_id = ? AND brand_code = ?"
        params: list[Any] = [tenant_id, brand_code]
        if status:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY created_at DESC"
        with self.db._lock, self.db.connect() as conn:
            return [dict(r) for r in conn.execute(query, params).fetchall()]

    def review_candidate(
        self,
        *,
        tenant_id: str,
        brand_code: str,
        candidate_id: str,
        decision: str,
        reviewer: str,
    ) -> dict[str, Any]:
        """Admin-only gate: approving a sync candidate activates it into searchable chunks."""
        if decision not in {"approve", "reject"}:
            raise ValueError("Decision must be 'approve' or 'reject'.")

        with self.db._lock, self.db.connect() as conn:
            row = conn.execute(
                """
                SELECT c.*, s.connector_type
                FROM sync_candidates c
                JOIN sync_sources s ON s.id = c.source_id
                WHERE c.id = ? AND c.tenant_id = ? AND c.brand_code = ?
                """,
                (candidate_id, tenant_id, brand_code),
            ).fetchone()
        if not row:
            raise ValueError(f"Sync candidate '{candidate_id}' not found.")
        cand = dict(row)
        if cand["status"] != "pending":
            raise ValueError(f"Sync candidate '{candidate_id}' already reviewed (status={cand['status']}).")

        now = utc_now()
        merged_chunk_id: str | None = None
        if decision == "approve":
            chunk_id = f"{brand_code}:{cand['connector_type']}:{cand['doc_slug']}#{cand['external_id']}"
            chunk = self.wiki_service.upsert_chunk(
                tenant_id=tenant_id,
                brand_code=brand_code,
                doc_slug=cand["doc_slug"],
                title=cand["title"],
                content=cand["content"],
                source_type=cand["connector_type"],
                actor=reviewer,
                chunk_id=chunk_id,
            )
            merged_chunk_id = chunk["chunk_id"]
            new_status = "approved"
        else:
            new_status = "rejected"

        with self.db._lock, self.db.connect() as conn:
            conn.execute(
                """
                UPDATE sync_candidates SET status = ?, reviewed_by = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_status, reviewer, now, candidate_id),
            )

        self.db.log_audit(
            tenant_id=tenant_id,
            brand_code=brand_code,
            actor=reviewer,
            action=f"sync.{decision}",
            target_id=candidate_id,
            detail={"doc_slug": cand["doc_slug"], "merged_chunk_id": merged_chunk_id},
        )
        cand.update(
            {
                "status": new_status,
                "reviewed_by": reviewer,
                "merged_chunk_id": merged_chunk_id,
                "updated_at": now,
            }
        )
        return cand
