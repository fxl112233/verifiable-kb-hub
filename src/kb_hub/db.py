"""Thread-safe SQLite WAL persistence for Enterprise Wiki, Revisions, Chunks, Graph & Sync."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from kb_hub.config import settings


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS brands (
    tenant_id TEXT NOT NULL,
    brand_code TEXT NOT NULL,
    brand_name TEXT NOT NULL,
    industry TEXT NOT NULL DEFAULT '',
    target_audience TEXT NOT NULL DEFAULT '',
    tone TEXT NOT NULL DEFAULT '',
    approved_claims_json TEXT NOT NULL DEFAULT '[]',
    redlines_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, brand_code)
);

CREATE TABLE IF NOT EXISTS wiki_pages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    brand_code TEXT NOT NULL,
    slug TEXT NOT NULL,
    title TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'general',
    content TEXT NOT NULL,
    current_version INTEGER NOT NULL DEFAULT 1,
    updated_by TEXT NOT NULL DEFAULT 'system',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(tenant_id, brand_code, slug)
);

CREATE TABLE IF NOT EXISTS wiki_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    page_id INTEGER NOT NULL REFERENCES wiki_pages(id) ON DELETE CASCADE,
    tenant_id TEXT NOT NULL,
    brand_code TEXT NOT NULL,
    slug TEXT NOT NULL,
    version_no INTEGER NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    change_summary TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT 'system',
    created_at TEXT NOT NULL,
    UNIQUE(page_id, version_no)
);

CREATE TABLE IF NOT EXISTS chunks (
    chunk_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    brand_code TEXT NOT NULL,
    source_type TEXT NOT NULL DEFAULT 'doc',
    doc_slug TEXT NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    exact_ids_json TEXT NOT NULL DEFAULT '[]',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    brand_code TEXT NOT NULL,
    name TEXT NOT NULL,
    entity_type TEXT NOT NULL DEFAULT 'concept',
    summary TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE(tenant_id, brand_code, name)
);

CREATE TABLE IF NOT EXISTS relations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    brand_code TEXT NOT NULL,
    source_name TEXT NOT NULL,
    relation TEXT NOT NULL,
    target_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(tenant_id, brand_code, source_name, relation, target_name)
);

CREATE TABLE IF NOT EXISTS draft_proposals (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    brand_code TEXT NOT NULL,
    slug TEXT NOT NULL,
    proposed_title TEXT NOT NULL,
    proposed_content TEXT NOT NULL,
    rationale TEXT NOT NULL DEFAULT '',
    instruction TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    proposed_by TEXT NOT NULL,
    reviewed_by TEXT,
    review_note TEXT,
    published_version INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_sources (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    brand_code TEXT NOT NULL,
    connector_type TEXT NOT NULL,
    name TEXT NOT NULL,
    config_json TEXT NOT NULL DEFAULT '{}',
    last_synced_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_candidates (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES sync_sources(id) ON DELETE CASCADE,
    tenant_id TEXT NOT NULL,
    brand_code TEXT NOT NULL,
    external_id TEXT NOT NULL,
    doc_slug TEXT NOT NULL,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    reviewed_by TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL,
    brand_code TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target_id TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_chunks_scope ON chunks(tenant_id, brand_code, is_active);
CREATE INDEX IF NOT EXISTS ix_wiki_scope ON wiki_pages(tenant_id, brand_code, slug);
CREATE INDEX IF NOT EXISTS ix_drafts_scope ON draft_proposals(tenant_id, brand_code, status);
CREATE INDEX IF NOT EXISTS ix_candidates_scope ON sync_candidates(tenant_id, brand_code, status);
"""


class HubDatabase:
    """Thread-safe SQLite WAL repository with auto-seeding from clean-room JSON fixtures."""

    def __init__(self, db_path: Path | None = None, *, seed_dir: Path | None = None) -> None:
        self.db_path = db_path or settings.db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.seed_dir = seed_dir if seed_dir is not None else settings.seed_path
        self._lock = threading.RLock()
        self._init_schema()
        self._seed_if_empty()

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self.connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def _seed_if_empty(self) -> None:
        with self._lock, self.connect() as conn:
            count = conn.execute("SELECT COUNT(*) FROM brands").fetchone()[0]
        if count > 0 or not self.seed_dir.exists():
            return
        from kb_hub.retrieval_guard import extract_exact_ids

        now = utc_now()
        for seed_file in sorted(self.seed_dir.glob("*.json")):
            data = json.loads(seed_file.read_text(encoding="utf-8"))
            tenant_id = data.get("tenant_id", "demo_tenant")
            brand_code = data["brand_code"]
            with self._lock, self.connect() as conn:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO brands
                    (tenant_id, brand_code, brand_name, industry, target_audience, tone,
                     approved_claims_json, redlines_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tenant_id,
                        brand_code,
                        data["brand_name"],
                        data.get("industry", ""),
                        data.get("target_audience", ""),
                        data.get("tone", ""),
                        json.dumps(data.get("approved_claims", []), ensure_ascii=False),
                        json.dumps(data.get("redlines", []), ensure_ascii=False),
                        now,
                        now,
                    ),
                )
                for idx, page in enumerate(data.get("wiki_pages", []), start=1):
                    cur = conn.execute(
                        """
                        INSERT INTO wiki_pages
                        (tenant_id, brand_code, slug, title, category, content, current_version, updated_by, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, 1, 'seed', ?, ?)
                        """,
                        (
                            tenant_id,
                            brand_code,
                            page["slug"],
                            page["title"],
                            page.get("category", "general"),
                            page["content"],
                            now,
                            now,
                        ),
                    )
                    page_id = int(cur.lastrowid)
                    conn.execute(
                        """
                        INSERT INTO wiki_revisions
                        (page_id, tenant_id, brand_code, slug, version_no, title, content, change_summary, author, created_at)
                        VALUES (?, ?, ?, ?, 1, ?, ?, 'Initial seed revision', 'seed', ?)
                        """,
                        (page_id, tenant_id, brand_code, page["slug"], page["title"], page["content"], now),
                    )
                    chunk_id = f"{brand_code}:wiki:{page['slug']}#v1"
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
                            page["slug"],
                            page["title"],
                            page["content"],
                            sha256_text(page["content"]),
                            json.dumps(extract_exact_ids(page["content"]), ensure_ascii=False),
                            now,
                            now,
                        ),
                    )
                for idx, ch in enumerate(data.get("chunks", []), start=1):
                    chunk_id = f"{brand_code}:{ch.get('source_type', 'doc')}:{ch['doc_slug']}#c{idx}"
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO chunks
                        (chunk_id, tenant_id, brand_code, source_type, doc_slug, title, content, content_hash, exact_ids_json, is_active, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                        """,
                        (
                            chunk_id,
                            tenant_id,
                            brand_code,
                            ch.get("source_type", "doc"),
                            ch["doc_slug"],
                            ch["title"],
                            ch["content"],
                            sha256_text(ch["content"]),
                            json.dumps(extract_exact_ids(ch["content"]), ensure_ascii=False),
                            now,
                            now,
                        ),
                    )
                for ent in data.get("entities", []):
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO entities (tenant_id, brand_code, name, entity_type, summary, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (tenant_id, brand_code, ent["name"], ent.get("entity_type", "concept"), ent.get("summary", ""), now),
                    )
                for rel in data.get("relations", []):
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO relations (tenant_id, brand_code, source_name, relation, target_name, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (tenant_id, brand_code, rel["source"], rel["relation"], rel["target"], now),
                    )

    def log_audit(
        self,
        *,
        tenant_id: str,
        brand_code: str,
        actor: str,
        action: str,
        target_id: str,
        detail: dict[str, Any] | None = None,
    ) -> None:
        with self._lock, self.connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_logs (tenant_id, brand_code, actor, action, target_id, detail_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (tenant_id, brand_code, actor, action, target_id, json.dumps(detail or {}, ensure_ascii=False), utc_now()),
            )

    def list_brands(self, *, tenant_id: str) -> list[dict[str, Any]]:
        with self._lock, self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM brands WHERE tenant_id = ? ORDER BY brand_code ASC",
                (tenant_id,),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["approved_claims"] = json.loads(d.pop("approved_claims_json") or "[]")
                d["redlines"] = json.loads(d.pop("redlines_json") or "[]")
                d["wiki_count"] = conn.execute(
                    "SELECT COUNT(*) FROM wiki_pages WHERE tenant_id = ? AND brand_code = ?",
                    (tenant_id, d["brand_code"]),
                ).fetchone()[0]
                d["chunk_count"] = conn.execute(
                    "SELECT COUNT(*) FROM chunks WHERE tenant_id = ? AND brand_code = ? AND is_active = 1",
                    (tenant_id, d["brand_code"]),
                ).fetchone()[0]
                out.append(d)
            return out

    def get_brand(self, *, tenant_id: str, brand_code: str) -> dict[str, Any] | None:
        with self._lock, self.connect() as conn:
            r = conn.execute(
                "SELECT * FROM brands WHERE tenant_id = ? AND brand_code = ?",
                (tenant_id, brand_code),
            ).fetchone()
            if not r:
                return None
            d = dict(r)
            d["approved_claims"] = json.loads(d.pop("approved_claims_json") or "[]")
            d["redlines"] = json.loads(d.pop("redlines_json") or "[]")
            return d

    def new_id(self, prefix: str) -> str:
        return f"{prefix}_{uuid.uuid4().hex[:10]}"


default_db = HubDatabase()
