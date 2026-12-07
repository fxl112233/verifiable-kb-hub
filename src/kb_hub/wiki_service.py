"""Enterprise Wiki, Versioned Revisions, Chunk Ops & Entity Graph Service."""

from __future__ import annotations

import json
from typing import Any

from kb_hub.db import HubDatabase, sha256_text, utc_now
from kb_hub.retrieval_guard import extract_exact_ids


class WikiService:
    """Manages tenant-scoped Wiki pages, append-only revision history, chunks, and entity graphs."""

    def __init__(self, db: HubDatabase) -> None:
        self.db = db

    def list_pages(self, *, tenant_id: str, brand_code: str) -> list[dict[str, Any]]:
        with self.db._lock, self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT slug, title, category, current_version, updated_by, updated_at
                FROM wiki_pages
                WHERE tenant_id = ? AND brand_code = ?
                ORDER BY slug ASC
                """,
                (tenant_id, brand_code),
            ).fetchall()
            return [dict(r) for r in rows]

    def read_page(self, *, tenant_id: str, brand_code: str, slug: str) -> dict[str, Any] | None:
        with self.db._lock, self.db.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM wiki_pages
                WHERE tenant_id = ? AND brand_code = ? AND slug = ?
                """,
                (tenant_id, brand_code, slug),
            ).fetchone()
            if not row:
                return None
            page = dict(row)
            page["exact_ids"] = extract_exact_ids(page["content"])
            revs = conn.execute(
                """
                SELECT version_no, title, change_summary, author, created_at
                FROM wiki_revisions
                WHERE page_id = ?
                ORDER BY version_no DESC
                LIMIT 10
                """,
                (page["id"],),
            ).fetchall()
            page["recent_revisions"] = [dict(r) for r in revs]
            return page

    def list_revisions(self, *, tenant_id: str, brand_code: str, slug: str) -> list[dict[str, Any]]:
        with self.db._lock, self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT version_no, slug, title, content, change_summary, author, created_at
                FROM wiki_revisions
                WHERE tenant_id = ? AND brand_code = ? AND slug = ?
                ORDER BY version_no DESC
                """,
                (tenant_id, brand_code, slug),
            ).fetchall()
            return [dict(r) for r in rows]

    def publish_revision(
        self,
        *,
        tenant_id: str,
        brand_code: str,
        slug: str,
        title: str,
        content: str,
        change_summary: str,
        author: str,
        category: str = "general",
    ) -> dict[str, Any]:
        """Atomically publish a new Wiki revision and sync its searchable active chunk."""
        now = utc_now()
        exact_ids = extract_exact_ids(content)
        content_hash = sha256_text(content)

        with self.db._lock, self.db.connect() as conn:
            existing = conn.execute(
                """
                SELECT id, current_version, category FROM wiki_pages
                WHERE tenant_id = ? AND brand_code = ? AND slug = ?
                """,
                (tenant_id, brand_code, slug),
            ).fetchone()

            if existing:
                page_id = int(existing["id"])
                new_version = int(existing["current_version"]) + 1
                cat = existing["category"] or category
                conn.execute(
                    """
                    UPDATE wiki_pages
                    SET title = ?, content = ?, current_version = ?, updated_by = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (title, content, new_version, author, now, page_id),
                )
            else:
                new_version = 1
                cat = category
                cur = conn.execute(
                    """
                    INSERT INTO wiki_pages
                    (tenant_id, brand_code, slug, title, category, content, current_version, updated_by, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                    """,
                    (tenant_id, brand_code, slug, title, cat, content, author, now, now),
                )
                page_id = int(cur.lastrowid)

            conn.execute(
                """
                INSERT INTO wiki_revisions
                (page_id, tenant_id, brand_code, slug, version_no, title, content, change_summary, author, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (page_id, tenant_id, brand_code, slug, new_version, title, content, change_summary, author, now),
            )

            # Deactivate previous wiki chunks for this slug so search stays single-version clean
            conn.execute(
                """
                UPDATE chunks SET is_active = 0, updated_at = ?
                WHERE tenant_id = ? AND brand_code = ? AND source_type = 'wiki' AND doc_slug = ?
                """,
                (now, tenant_id, brand_code, slug),
            )
            chunk_id = f"{brand_code}:wiki:{slug}#v{new_version}"
            conn.execute(
                """
                INSERT OR REPLACE INTO chunks
                (chunk_id, tenant_id, brand_code, source_type, doc_slug, title, content, content_hash, exact_ids_json, is_active, created_at, updated_at)
                VALUES (?, ?, ?, 'wiki', ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    chunk_id,
                    tenant_id,
                    brand_code,
                    slug,
                    title,
                    content,
                    content_hash,
                    json.dumps(exact_ids, ensure_ascii=False),
                    now,
                    now,
                ),
            )

        self.db.log_audit(
            tenant_id=tenant_id,
            brand_code=brand_code,
            actor=author,
            action="wiki.publish",
            target_id=f"{slug}@v{new_version}",
            detail={"title": title, "change_summary": change_summary, "exact_ids": exact_ids},
        )
        page = self.read_page(tenant_id=tenant_id, brand_code=brand_code, slug=slug)
        assert page is not None
        return page

    def rollback_revision(
        self,
        *,
        tenant_id: str,
        brand_code: str,
        slug: str,
        target_version: int,
        actor: str,
        reason: str = "",
    ) -> dict[str, Any]:
        """Restore a historical revision as a new append-only version (preserving full audit trail)."""
        with self.db._lock, self.db.connect() as conn:
            rev = conn.execute(
                """
                SELECT title, content FROM wiki_revisions
                WHERE tenant_id = ? AND brand_code = ? AND slug = ? AND version_no = ?
                """,
                (tenant_id, brand_code, slug, target_version),
            ).fetchone()
        if not rev:
            raise ValueError(f"Revision v{target_version} not found for wiki page '{slug}'.")

        summary = f"Rollback to v{target_version}" + (f": {reason}" if reason else "")
        page = self.publish_revision(
            tenant_id=tenant_id,
            brand_code=brand_code,
            slug=slug,
            title=rev["title"],
            content=rev["content"],
            change_summary=summary,
            author=actor,
        )
        self.db.log_audit(
            tenant_id=tenant_id,
            brand_code=brand_code,
            actor=actor,
            action="wiki.rollback",
            target_id=f"{slug}@v{page['current_version']}",
            detail={"restored_from": target_version, "reason": reason},
        )
        return page

    def list_chunks(
        self,
        *,
        tenant_id: str,
        brand_code: str,
        include_inactive: bool = False,
    ) -> list[dict[str, Any]]:
        query = (
            "SELECT * FROM chunks WHERE tenant_id = ? AND brand_code = ?"
            + ("" if include_inactive else " AND is_active = 1")
            + " ORDER BY updated_at DESC"
        )
        with self.db._lock, self.db.connect() as conn:
            rows = conn.execute(query, (tenant_id, brand_code)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["exact_ids"] = json.loads(d.pop("exact_ids_json") or "[]")
                out.append(d)
            return out

    def upsert_chunk(
        self,
        *,
        tenant_id: str,
        brand_code: str,
        doc_slug: str,
        title: str,
        content: str,
        source_type: str = "doc",
        actor: str = "admin",
        chunk_id: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        cid = chunk_id or f"{brand_code}:{source_type}:{doc_slug}#{self.db.new_id('c')}"
        exact_ids = extract_exact_ids(content)
        content_hash = sha256_text(content)
        with self.db._lock, self.db.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO chunks
                (chunk_id, tenant_id, brand_code, source_type, doc_slug, title, content, content_hash, exact_ids_json, is_active, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    cid,
                    tenant_id,
                    brand_code,
                    source_type,
                    doc_slug,
                    title,
                    content,
                    content_hash,
                    json.dumps(exact_ids, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        self.db.log_audit(
            tenant_id=tenant_id,
            brand_code=brand_code,
            actor=actor,
            action="chunk.upsert",
            target_id=cid,
            detail={"doc_slug": doc_slug, "source_type": source_type, "exact_ids": exact_ids},
        )
        return {
            "chunk_id": cid,
            "tenant_id": tenant_id,
            "brand_code": brand_code,
            "source_type": source_type,
            "doc_slug": doc_slug,
            "title": title,
            "content": content,
            "content_hash": content_hash,
            "exact_ids": exact_ids,
            "is_active": 1,
        }

    def deactivate_chunk(self, *, tenant_id: str, brand_code: str, chunk_id: str, actor: str) -> bool:
        with self.db._lock, self.db.connect() as conn:
            cur = conn.execute(
                """
                UPDATE chunks SET is_active = 0, updated_at = ?
                WHERE tenant_id = ? AND brand_code = ? AND chunk_id = ?
                """,
                (utc_now(), tenant_id, brand_code, chunk_id),
            )
            changed = cur.rowcount > 0
        if changed:
            self.db.log_audit(
                tenant_id=tenant_id,
                brand_code=brand_code,
                actor=actor,
                action="chunk.deactivate",
                target_id=chunk_id,
            )
        return changed

    def get_entity_graph(
        self,
        *,
        tenant_id: str,
        brand_code: str,
        focus_entity: str | None = None,
    ) -> dict[str, Any]:
        with self.db._lock, self.db.connect() as conn:
            entities = [
                dict(r)
                for r in conn.execute(
                    "SELECT name, entity_type, summary FROM entities WHERE tenant_id = ? AND brand_code = ? ORDER BY name ASC",
                    (tenant_id, brand_code),
                ).fetchall()
            ]
            relations = [
                dict(r)
                for r in conn.execute(
                    "SELECT source_name AS source, relation, target_name AS target FROM relations WHERE tenant_id = ? AND brand_code = ? ORDER BY id ASC",
                    (tenant_id, brand_code),
                ).fetchall()
            ]

        if focus_entity:
            f_lower = focus_entity.strip().lower()
            matched_rels = [
                r
                for r in relations
                if r["source"].lower() == f_lower or r["target"].lower() == f_lower
            ]
            names = {focus_entity}
            for r in matched_rels:
                names.add(r["source"])
                names.add(r["target"])
            names_lower = {n.lower() for n in names}
            entities = [e for e in entities if e["name"].lower() in names_lower]
            relations = matched_rels

        return {
            "tenant_id": tenant_id,
            "brand_code": brand_code,
            "entities": entities,
            "relations": relations,
            "stats": {"entity_count": len(entities), "relation_count": len(relations)},
        }

    def list_audit_logs(self, *, tenant_id: str, brand_code: str, limit: int = 50) -> list[dict[str, Any]]:
        with self.db._lock, self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT id, actor, action, target_id, detail_json, created_at
                FROM audit_logs
                WHERE tenant_id = ? AND brand_code = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (tenant_id, brand_code, max(1, min(limit, 200))),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["detail"] = json.loads(d.pop("detail_json") or "{}")
                out.append(d)
            return out
