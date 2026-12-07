"""Conversational Wiki Maintenance Agent & Draft Proposal Review Workflow.

Design invariant:
- The Maintenance Agent can read Wiki pages, brand boundaries, and guarded search evidence,
  then propose a structured Markdown update (`draft_proposals`, status='pending').
- It NEVER mutates live `wiki_pages` directly. Only an `admin` calling `review_draft(..., decision='approve')`
  can promote a draft into a live versioned revision.
"""

from __future__ import annotations

import difflib
import json
from typing import Any

import httpx

from kb_hub.config import settings
from kb_hub.db import HubDatabase, utc_now
from kb_hub.retrieval_guard import check_redlines, guarded_search
from kb_hub.wiki_service import WikiService


def compute_unified_diff(old_text: str, new_text: str, slug: str) -> str:
    diff = difflib.unified_diff(
        (old_text or "").splitlines(),
        (new_text or "").splitlines(),
        fromfile=f"live/{slug}.md",
        tofile=f"draft/{slug}.md",
        lineterm="",
    )
    return "\n".join(diff)


class WikiMaintenanceAgent:
    """Conversational assistant that drafts Wiki updates and enforces human-in-the-loop approval."""

    def __init__(self, db: HubDatabase, wiki_service: WikiService) -> None:
        self.db = db
        self.wiki_service = wiki_service

    def _draft_with_llm(
        self,
        *,
        brand: dict[str, Any],
        current_title: str,
        current_content: str,
        instruction: str,
        evidence_snippets: list[str],
    ) -> tuple[str, str, str]:
        """Optional OpenAI-compatible drafting backend."""
        system_prompt = (
            "You are a cautious Enterprise Wiki Maintenance Agent. "
            "Revise the Wiki page strictly according to the user instruction and verified evidence. "
            "Never violate brand compliance redlines. Return JSON with keys: "
            "proposed_title, proposed_content, rationale."
        )
        user_prompt = json.dumps(
            {
                "brand_name": brand["brand_name"],
                "redlines": brand.get("redlines", []),
                "current_title": current_title,
                "current_content": current_content,
                "instruction": instruction,
                "verified_evidence": evidence_snippets,
            },
            ensure_ascii=False,
        )
        url = settings.llm_base_url.rstrip("/") + "/chat/completions"
        headers = {"Authorization": f"Bearer {settings.llm_api_key}", "Content-Type": "application/json"}
        payload = {
            "model": settings.llm_model,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
        }
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            raw = resp.json()["choices"][0]["message"]["content"]
            parsed = json.loads(raw)
            return (
                str(parsed.get("proposed_title") or current_title),
                str(parsed.get("proposed_content") or current_content),
                str(parsed.get("rationale") or "Drafted by LLM Wiki Maintenance Agent."),
            )

    def _draft_mock(
        self,
        *,
        slug: str,
        current_title: str,
        current_content: str,
        instruction: str,
        evidence_items: list[dict[str, Any]],
    ) -> tuple[str, str, str]:
        """Deterministic offline drafting mode so the full review pipeline works with zero API keys."""
        proposed_title = current_title or f"{slug.replace('_', ' ').title()} 说明"
        citations = [item["chunk_id"] for item in evidence_items[:3]]
        citation_line = (
            "参考依据：" + "、".join(f"`{cid}`" for cid in citations)
            if citations
            else "参考依据：运营维护指令（待管理员复核原始凭证）"
        )
        update_block = (
            f"\n\n## 维护补充更新\n"
            f"- {instruction.strip()}\n"
            f"- {citation_line}\n"
        )
        if current_content.strip():
            proposed_content = current_content.rstrip() + update_block
        else:
            proposed_content = f"# {proposed_title}\n" + update_block.lstrip()

        rationale = (
            f"根据维护指令起草 `{slug}` 页面草稿，已检索 {len(evidence_items)} 条有效证据并执行合规红线预检；"
            f"线上正式 Wiki 未被修改，等待 admin 审批后发布新版本。"
        )
        return proposed_title, proposed_content, rationale

    def propose_draft(
        self,
        *,
        tenant_id: str,
        brand_code: str,
        slug: str,
        instruction: str,
        actor: str,
        proposed_title_override: str | None = None,
        proposed_content_override: str | None = None,
    ) -> dict[str, Any]:
        """Generate a pending Wiki draft proposal without touching live pages."""
        brand = self.db.get_brand(tenant_id=tenant_id, brand_code=brand_code)
        if not brand:
            raise ValueError(f"Brand '{brand_code}' not found for tenant '{tenant_id}'.")

        existing_page = self.wiki_service.read_page(tenant_id=tenant_id, brand_code=brand_code, slug=slug)
        current_title = existing_page["title"] if existing_page else f"{slug.replace('_', ' ').title()}"
        current_content = existing_page["content"] if existing_page else ""

        search_res = guarded_search(
            self.db,
            tenant_id=tenant_id,
            brand_code=brand_code,
            query=instruction,
            top_k=4,
        )
        evidence_items = search_res["results"]

        if proposed_content_override is not None:
            proposed_title = proposed_title_override or current_title
            proposed_content = proposed_content_override
            rationale = f"手动编辑并提交 `{slug}` 草稿，等待 admin 审批。"
        elif settings.llm_provider == "openai_compatible" and settings.llm_base_url and settings.llm_api_key:
            try:
                proposed_title, proposed_content, rationale = self._draft_with_llm(
                    brand=brand,
                    current_title=current_title,
                    current_content=current_content,
                    instruction=instruction,
                    evidence_snippets=[f"[{e['chunk_id']}] {e['content']}" for e in evidence_items],
                )
            except Exception:
                proposed_title, proposed_content, rationale = self._draft_mock(
                    slug=slug,
                    current_title=current_title,
                    current_content=current_content,
                    instruction=instruction,
                    evidence_items=evidence_items,
                )
        else:
            proposed_title, proposed_content, rationale = self._draft_mock(
                slug=slug,
                current_title=current_title,
                current_content=current_content,
                instruction=instruction,
                evidence_items=evidence_items,
            )

        if proposed_title_override:
            proposed_title = proposed_title_override

        draft_id = self.db.new_id("draft")
        now = utc_now()
        with self.db._lock, self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO draft_proposals
                (id, tenant_id, brand_code, slug, proposed_title, proposed_content, rationale, instruction, status, proposed_by, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
                """,
                (
                    draft_id,
                    tenant_id,
                    brand_code,
                    slug,
                    proposed_title,
                    proposed_content,
                    rationale,
                    instruction,
                    actor,
                    now,
                    now,
                ),
            )

        violations = check_redlines(brand, proposed_content)
        diff_preview = compute_unified_diff(current_content, proposed_content, slug)

        self.db.log_audit(
            tenant_id=tenant_id,
            brand_code=brand_code,
            actor=actor,
            action="draft.propose",
            target_id=draft_id,
            detail={"slug": slug, "redline_violations": len(violations)},
        )

        return {
            "id": draft_id,
            "tenant_id": tenant_id,
            "brand_code": brand_code,
            "slug": slug,
            "proposed_title": proposed_title,
            "proposed_content": proposed_content,
            "rationale": rationale,
            "instruction": instruction,
            "status": "pending",
            "proposed_by": actor,
            "diff_preview": diff_preview,
            "redline_violations": violations,
            "evidence_used": [
                {"chunk_id": e["chunk_id"], "title": e["title"], "score": e["score"]}
                for e in evidence_items
            ],
            "retrieval_warnings": search_res["warnings"],
            "created_at": now,
        }

    def list_drafts(
        self,
        *,
        tenant_id: str,
        brand_code: str,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM draft_proposals WHERE tenant_id = ? AND brand_code = ?"
        params: list[Any] = [tenant_id, brand_code]
        if status:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY created_at DESC"
        brand = self.db.get_brand(tenant_id=tenant_id, brand_code=brand_code)
        with self.db._lock, self.db.connect() as conn:
            rows = conn.execute(query, params).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            live = self.wiki_service.read_page(tenant_id=tenant_id, brand_code=brand_code, slug=d["slug"])
            d["diff_preview"] = compute_unified_diff(live["content"] if live else "", d["proposed_content"], d["slug"])
            d["redline_violations"] = check_redlines(brand or {}, d["proposed_content"])
            out.append(d)
        return out

    def review_draft(
        self,
        *,
        tenant_id: str,
        brand_code: str,
        draft_id: str,
        decision: str,
        reviewer: str,
        note: str = "",
        force: bool = False,
    ) -> dict[str, Any]:
        """Admin-only decision gate: approve publishes a new Wiki revision; reject leaves live Wiki untouched."""
        if decision not in {"approve", "reject"}:
            raise ValueError("Decision must be 'approve' or 'reject'.")

        with self.db._lock, self.db.connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM draft_proposals
                WHERE id = ? AND tenant_id = ? AND brand_code = ?
                """,
                (draft_id, tenant_id, brand_code),
            ).fetchone()
        if not row:
            raise ValueError(f"Draft '{draft_id}' not found.")
        draft = dict(row)
        if draft["status"] != "pending":
            raise ValueError(f"Draft '{draft_id}' was already reviewed (status={draft['status']}).")

        now = utc_now()
        published_version: int | None = None

        if decision == "approve":
            brand = self.db.get_brand(tenant_id=tenant_id, brand_code=brand_code)
            violations = check_redlines(brand or {}, draft["proposed_content"])
            if violations and not force:
                reasons = "; ".join(f"{v['matched_text']} ({v['reason']})" for v in violations)
                raise ValueError(f"Cannot approve draft due to compliance redline violation(s): {reasons}")

            page = self.wiki_service.publish_revision(
                tenant_id=tenant_id,
                brand_code=brand_code,
                slug=draft["slug"],
                title=draft["proposed_title"],
                content=draft["proposed_content"],
                change_summary=note or f"Approved draft {draft_id}: {draft['instruction'][:80]}",
                author=reviewer,
            )
            published_version = int(page["current_version"])
            new_status = "approved"
        else:
            new_status = "rejected"

        with self.db._lock, self.db.connect() as conn:
            conn.execute(
                """
                UPDATE draft_proposals
                SET status = ?, reviewed_by = ?, review_note = ?, published_version = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_status, reviewer, note, published_version, now, draft_id),
            )

        self.db.log_audit(
            tenant_id=tenant_id,
            brand_code=brand_code,
            actor=reviewer,
            action=f"draft.{decision}",
            target_id=draft_id,
            detail={"slug": draft["slug"], "published_version": published_version, "note": note},
        )
        draft.update(
            {
                "status": new_status,
                "reviewed_by": reviewer,
                "review_note": note,
                "published_version": published_version,
                "updated_at": now,
            }
        )
        return draft
