"""Exact-ID Anti-Misattribution Retrieval Guard, Redline Checker & KB Readiness Linter."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from difflib import SequenceMatcher
from typing import Any

from kb_hub.db import HubDatabase

# Matches structured identifiers such as ISO-27001-NC-2026, SOC2-T2-2026-8841,
# SLA-99.95%, NC-H20-8X, NC-Edge-L40, LB-CB-01, LAB-LB-2026-041, SC10631011500921.
EXACT_ID_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?:SLA-\d{2,3}(?:\.\d+)?%?"
    r"|[A-Z][A-Za-z0-9]{1,12}(?:-[A-Za-z0-9.]{1,12}){1,4}%?"
    r"|[A-Z]{2}\d{10,18})"
    r"(?![A-Za-z0-9])"
)

TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-%]*|[\u4e00-\u9fff]+")

DEPRECATION_CUES = (
    "到期废止",
    "已废止",
    "已过期",
    "不得再引用",
    "旧版证书",
    "deprecated",
    "expired",
    "superseded",
)


def extract_exact_ids(text: str) -> list[str]:
    """Extract unique structured IDs (SKU codes, certificates, SLAs, license numbers)."""
    if not text:
        return []
    seen: list[str] = []
    seen_upper: set[str] = set()
    for match in EXACT_ID_RE.finditer(text):
        token = match.group(0).rstrip(".")
        if not any(ch.isdigit() for ch in token):
            continue
        upper = token.upper()
        if upper not in seen_upper:
            seen_upper.add(upper)
            seen.append(token)
    return seen


def tokenize(text: str) -> list[str]:
    """Mixed Latin + CJK unigram/bigram tokenizer for deterministic BM25 scoring."""
    tokens: list[str] = []
    for raw in TOKEN_RE.findall((text or "").lower()):
        if re.fullmatch(r"[\u4e00-\u9fff]+", raw):
            chars = list(raw)
            tokens.extend(chars)
            if len(chars) >= 2:
                tokens.extend(raw[i : i + 2] for i in range(len(chars) - 1))
        else:
            tokens.append(raw)
            if "-" in raw:
                tokens.extend(part for part in raw.split("-") if part)
    return tokens


def _is_near_miss(query_id: str, candidate_id: str) -> bool:
    q = query_id.upper()
    c = candidate_id.upper()
    if q == c:
        return False
    # Same prefix family (e.g., ISO-27001-NC-2023 vs ISO-27001-NC-2026)
    q_parts = q.split("-")
    c_parts = c.split("-")
    if len(q_parts) >= 2 and len(c_parts) >= 2 and q_parts[0] == c_parts[0]:
        ratio = SequenceMatcher(None, q, c).ratio()
        if ratio >= 0.70:
            return True
    if len(q) >= 8 and len(c) >= 8 and q[:4] == c[:4]:
        return SequenceMatcher(None, q, c).ratio() >= 0.80
    return False


def _has_deprecation_context(content: str, exact_id: str) -> bool:
    """Detect if an exact ID appears inside a deprecation/expiry warning window."""
    lower = content.lower()
    idx = lower.find(exact_id.lower())
    if idx < 0:
        return False
    window = lower[max(0, idx - 32) : min(len(lower), idx + len(exact_id) + 48)]
    return any(cue in window for cue in DEPRECATION_CUES)


def guarded_search(
    db: HubDatabase,
    *,
    tenant_id: str,
    brand_code: str,
    query: str,
    top_k: int = 5,
) -> dict[str, Any]:
    """BM25 + Exact-ID anti-misattribution retrieval strictly scoped to (tenant_id, brand_code)."""
    with db._lock, db.connect() as conn:
        rows = conn.execute(
            """
            SELECT chunk_id, doc_slug, source_type, title, content, exact_ids_json, updated_at
            FROM chunks
            WHERE tenant_id = ? AND brand_code = ? AND is_active = 1
            ORDER BY updated_at DESC
            """,
            (tenant_id, brand_code),
        ).fetchall()

    query_ids = extract_exact_ids(query)
    query_ids_upper = {qid.upper(): qid for qid in query_ids}
    q_tokens = tokenize(query)

    docs = [dict(r) for r in rows]
    if not docs:
        return {
            "tenant_id": tenant_id,
            "brand_code": brand_code,
            "query": query,
            "query_exact_ids": query_ids,
            "exact_id_mode": bool(query_ids),
            "warnings": ["No active chunks found for this brand."],
            "results": [],
        }

    # Build BM25 corpus statistics
    doc_tokens_list: list[list[str]] = []
    df: Counter[str] = Counter()
    for d in docs:
        combined = f"{d['title']} {d['content']}"
        toks = tokenize(combined)
        doc_tokens_list.append(toks)
        for unique_tok in set(toks):
            df[unique_tok] += 1

    n_docs = len(docs)
    avgdl = sum(len(t) for t in doc_tokens_list) / max(n_docs, 1)
    k1 = 1.5
    b = 0.75

    scored: list[dict[str, Any]] = []
    global_warnings: list[str] = []
    matched_query_ids: set[str] = set()
    all_near_misses: dict[str, set[str]] = {}

    for d, d_tokens in zip(docs, doc_tokens_list):
        tf = Counter(d_tokens)
        dl = len(d_tokens)
        bm25 = 0.0
        for qt in q_tokens:
            freq = tf.get(qt, 0)
            if freq <= 0:
                continue
            idf = math.log(1.0 + (n_docs - df[qt] + 0.5) / (df[qt] + 0.5))
            bm25 += idf * (freq * (k1 + 1.0)) / (freq + k1 * (1.0 - b + b * dl / max(avgdl, 1.0)))

        stored_ids = json.loads(d.get("exact_ids_json") or "[]")
        chunk_ids = stored_ids or extract_exact_ids(f"{d['title']} {d['content']}")
        chunk_ids_upper = {cid.upper(): cid for cid in chunk_ids}

        exact_hits: list[str] = []
        near_misses: list[str] = []
        deprecation_flags: list[str] = []

        for q_upper, q_orig in query_ids_upper.items():
            if q_upper in chunk_ids_upper:
                exact_hits.append(q_orig)
                matched_query_ids.add(q_upper)
                if _has_deprecation_context(d["content"], q_orig):
                    deprecation_flags.append(q_orig)
            else:
                for c_upper, c_orig in chunk_ids_upper.items():
                    if _is_near_miss(q_orig, c_orig):
                        near_misses.append(c_orig)
                        all_near_misses.setdefault(q_orig, set()).add(c_orig)

        # Anti-misattribution boost & penalty:
        # 1. Exact ID match receives a strong boost (+15.0 each) unless flagged deprecated (+6.0 so warning surfaces).
        # 2. If query asks for specific exact IDs and a chunk only has near-miss sibling IDs, penalize & tag warning.
        boost = 0.0
        for hit in exact_hits:
            if hit in deprecation_flags:
                boost += 6.0
            else:
                boost += 15.0
        if query_ids and not exact_hits and near_misses:
            boost -= 2.5

        total_score = round(bm25 + boost, 4)
        if total_score <= 0 and not exact_hits and not near_misses:
            continue

        snippet = d["content"][:260] + ("..." if len(d["content"]) > 260 else "")
        scored.append(
            {
                "chunk_id": d["chunk_id"],
                "doc_slug": d["doc_slug"],
                "source_type": d["source_type"],
                "title": d["title"],
                "content": d["content"],
                "snippet": snippet,
                "score": total_score,
                "bm25_score": round(bm25, 4),
                "exact_id_hits": exact_hits,
                "near_miss_ids": sorted(set(near_misses)),
                "deprecation_warning": (
                    f"Identifier(s) {', '.join(deprecation_flags)} appear in a deprecated/expired notice — verify before citing."
                    if deprecation_flags
                    else None
                ),
            }
        )

    scored.sort(key=lambda item: (-item["score"], item["chunk_id"]))
    top_results = scored[: max(1, min(top_k, 20))]

    for q_upper, q_orig in query_ids_upper.items():
        if q_upper not in matched_query_ids:
            siblings = sorted(all_near_misses.get(q_orig, set()))
            if siblings:
                global_warnings.append(
                    f"Exact ID '{q_orig}' not found; near-miss sibling ID(s) detected: {', '.join(siblings)}. Do NOT substitute without verification."
                )
            else:
                global_warnings.append(
                    f"Exact ID '{q_orig}' was not found in active verified knowledge for brand '{brand_code}'."
                )

    for item in top_results:
        if item["deprecation_warning"]:
            global_warnings.append(f"[{item['chunk_id']}] {item['deprecation_warning']}")

    return {
        "tenant_id": tenant_id,
        "brand_code": brand_code,
        "query": query,
        "query_exact_ids": query_ids,
        "exact_id_mode": bool(query_ids),
        "warnings": list(dict.fromkeys(global_warnings)),
        "results": top_results,
    }


def check_redlines(brand: dict[str, Any], text: str) -> list[dict[str, str]]:
    """Deterministic regex compliance redline check against brand boundaries."""
    violations: list[dict[str, str]] = []
    if not text or not brand:
        return violations
    for rule in brand.get("redlines", []):
        pattern = rule.get("pattern", "")
        if not pattern:
            continue
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            violations.append(
                {
                    "pattern": pattern,
                    "reason": rule.get("reason", "Compliance redline triggered"),
                    "matched_text": match.group(0),
                }
            )
    return violations


def lint_knowledge_base(
    db: HubDatabase,
    *,
    tenant_id: str,
    brand_code: str,
) -> dict[str, Any]:
    """Audit knowledge base readiness: redlines, coverage, orphan entities, pending queues."""
    brand = db.get_brand(tenant_id=tenant_id, brand_code=brand_code)
    if not brand:
        return {
            "brand_code": brand_code,
            "readiness_score": 0,
            "status": "critical",
            "issues": [{"severity": "error", "code": "BRAND_NOT_FOUND", "target": brand_code, "message": "Brand does not exist."}],
            "stats": {},
        }

    issues: list[dict[str, str]] = []
    score = 100

    with db._lock, db.connect() as conn:
        pages = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM wiki_pages WHERE tenant_id = ? AND brand_code = ?",
                (tenant_id, brand_code),
            ).fetchall()
        ]
        chunks = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM chunks WHERE tenant_id = ? AND brand_code = ? AND is_active = 1",
                (tenant_id, brand_code),
            ).fetchall()
        ]
        entities = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM entities WHERE tenant_id = ? AND brand_code = ?",
                (tenant_id, brand_code),
            ).fetchall()
        ]
        pending_drafts = conn.execute(
            "SELECT COUNT(*) FROM draft_proposals WHERE tenant_id = ? AND brand_code = ? AND status = 'pending'",
            (tenant_id, brand_code),
        ).fetchone()[0]
        pending_candidates = conn.execute(
            "SELECT COUNT(*) FROM sync_candidates WHERE tenant_id = ? AND brand_code = ? AND status = 'pending'",
            (tenant_id, brand_code),
        ).fetchone()[0]

    if not brand.get("redlines"):
        score -= 15
        issues.append(
            {
                "severity": "warning",
                "code": "MISSING_REDLINES",
                "target": brand_code,
                "message": "Brand has no compliance redline patterns configured.",
            }
        )
    if not brand.get("approved_claims"):
        score -= 10
        issues.append(
            {
                "severity": "warning",
                "code": "MISSING_APPROVED_CLAIMS",
                "target": brand_code,
                "message": "Brand has no approved claims list.",
            }
        )
    if not pages:
        score -= 25
        issues.append(
            {
                "severity": "error",
                "code": "NO_WIKI_PAGES",
                "target": brand_code,
                "message": "No Wiki pages exist for this brand.",
            }
        )

    for page in pages:
        if len(page["content"].strip()) < 40:
            score -= 8
            issues.append(
                {
                    "severity": "warning",
                    "code": "THIN_WIKI_PAGE",
                    "target": page["slug"],
                    "message": f"Wiki page '{page['slug']}' is shorter than 40 characters.",
                }
            )
        violations = check_redlines(brand, page["content"])
        for v in violations:
            score -= 18
            issues.append(
                {
                    "severity": "error",
                    "code": "WIKI_REDLINE_VIOLATION",
                    "target": page["slug"],
                    "message": f"Wiki page '{page['slug']}' violates redline '{v['matched_text']}': {v['reason']}",
                }
            )

    # Check duplicate active chunk content hashes
    hash_map: dict[str, list[str]] = {}
    corpus_text = "\n".join(c["content"] for c in chunks)
    for c in chunks:
        hash_map.setdefault(c["content_hash"], []).append(c["chunk_id"])
    for _, cids in hash_map.items():
        if len(cids) > 1:
            score -= 5
            issues.append(
                {
                    "severity": "warning",
                    "code": "DUPLICATE_CHUNK_CONTENT",
                    "target": ",".join(cids),
                    "message": f"Active chunks share identical content hash: {', '.join(cids)}",
                }
            )

    # Check orphan entities not grounded in any active chunk
    for ent in entities:
        if ent["name"] not in corpus_text:
            score -= 4
            issues.append(
                {
                    "severity": "info",
                    "code": "ORPHAN_ENTITY",
                    "target": ent["name"],
                    "message": f"Entity '{ent['name']}' is not referenced in any active searchable chunk.",
                }
            )

    if pending_drafts > 0:
        issues.append(
            {
                "severity": "info",
                "code": "PENDING_DRAFTS",
                "target": brand_code,
                "message": f"{pending_drafts} Wiki draft proposal(s) awaiting admin review.",
            }
        )
    if pending_candidates > 0:
        issues.append(
            {
                "severity": "info",
                "code": "PENDING_SYNC_CANDIDATES",
                "target": brand_code,
                "message": f"{pending_candidates} incremental sync candidate(s) awaiting admin approval.",
            }
        )

    score = max(0, min(100, score))
    has_errors = any(i["severity"] == "error" for i in issues)
    status = "critical" if (has_errors or score < 60) else ("warning" if score < 85 else "healthy")

    return {
        "tenant_id": tenant_id,
        "brand_code": brand_code,
        "readiness_score": score,
        "status": status,
        "issues": issues,
        "stats": {
            "wiki_pages": len(pages),
            "active_chunks": len(chunks),
            "entities": len(entities),
            "pending_drafts": pending_drafts,
            "pending_sync_candidates": pending_candidates,
            "exact_id_count": len(
                {
                    eid
                    for c in chunks
                    for eid in json.loads(c.get("exact_ids_json") or "[]")
                }
            ),
        },
    }
