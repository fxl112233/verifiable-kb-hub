const state = {
  brands: [],
  brandCode: "",
  roleToken: "demo-admin-token",
  activeSlug: "",
};

const $ = (id) => document.getElementById(id);

function showToast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(el._timer);
  el._timer = setTimeout(() => el.classList.add("hidden"), 3400);
}

async function api(path, options = {}) {
  const headers = {
    "Content-Type": "application/json",
    Authorization: `Bearer ${state.roleToken}`,
    "X-Tenant-Id": "demo_tenant",
    ...(options.headers || {}),
  };
  const resp = await fetch(path, { ...options, headers });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `HTTP ${resp.status}`);
  }
  return data;
}

function escapeHtml(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

async function loadBrands() {
  const data = await api("/api/brands");
  state.brands = data.brands || [];
  const sel = $("brandSelect");
  sel.innerHTML = state.brands
    .map((b) => `<option value="${escapeHtml(b.brand_code)}">${escapeHtml(b.brand_name)} (${escapeHtml(b.brand_code)})</option>`)
    .join("");
  if (!state.brandCode && state.brands.length) {
    state.brandCode = state.brands[0].brand_code;
  }
  sel.value = state.brandCode;
  await refreshAll();
}

async function refreshAll() {
  if (!state.brandCode) return;
  renderBoundaries();
  await Promise.all([loadWiki(), loadDrafts(), loadSources(), loadCandidates(), loadGraphAndLint()]);
}

function renderBoundaries() {
  const b = state.brands.find((x) => x.brand_code === state.brandCode);
  if (!b) return;
  const claims = (b.approved_claims || []).map((c) => `<li>${escapeHtml(c)}</li>`).join("");
  const redlines = (b.redlines || [])
    .map((r) => `<li><code>${escapeHtml(r.pattern)}</code> — ${escapeHtml(r.reason)}</li>`)
    .join("");
  $("brandBoundaries").innerHTML = `
    <div><strong>Tone:</strong> ${escapeHtml(b.tone)}</div>
    <div style="margin-top:6px"><strong>Approved Claims:</strong><ul>${claims}</ul></div>
    <div><strong>Redlines:</strong><ul>${redlines}</ul></div>
  `;
}

async function loadWiki() {
  const data = await api(`/api/wiki?brand_code=${encodeURIComponent(state.brandCode)}`);
  const pages = data.pages || [];
  $("wikiCount").textContent = `${pages.length} pages`;
  if (pages.length && !pages.some((p) => p.slug === state.activeSlug)) {
    state.activeSlug = pages[0].slug;
  }
  $("wikiList").innerHTML = pages
    .map(
      (p) => `
      <div class="item-card clickable ${p.slug === state.activeSlug ? "selected" : ""}" data-slug="${escapeHtml(p.slug)}">
        <div class="item-top">
          <strong>${escapeHtml(p.title)}</strong>
          <span class="tag">v${p.current_version}</span>
        </div>
        <div class="muted">/${escapeHtml(p.slug)} · by ${escapeHtml(p.updated_by)}</div>
      </div>`
    )
    .join("");

  $("wikiList").querySelectorAll("[data-slug]").forEach((el) => {
    el.addEventListener("click", () => {
      state.activeSlug = el.dataset.slug;
      $("draftSlug").value = state.activeSlug;
      loadWiki();
    });
  });

  if (state.activeSlug) {
    await loadWikiDetail(state.activeSlug);
  }
}

async function loadWikiDetail(slug) {
  const [page, revData] = await Promise.all([
    api(`/api/wiki/${encodeURIComponent(slug)}?brand_code=${encodeURIComponent(state.brandCode)}`),
    api(`/api/wiki/${encodeURIComponent(slug)}/revisions?brand_code=${encodeURIComponent(state.brandCode)}`),
  ]);
  $("wikiTitle").textContent = page.title;
  $("wikiMeta").textContent = `slug: ${page.slug} · current v${page.current_version} · updated by ${page.updated_by}`;
  $("wikiExactIds").innerHTML = (page.exact_ids || [])
    .map((id) => `<span class="tag tag-ok">${escapeHtml(id)}</span>`)
    .join("");
  $("wikiContent").textContent = page.content;

  const revs = revData.revisions || [];
  $("revisionList").innerHTML = revs
    .map(
      (r) => `
      <div class="item-card">
        <div class="item-top">
          <span><strong>v${r.version_no}</strong> — ${escapeHtml(r.change_summary || "Revision")}</span>
          <button class="btn-ghost" data-rollback="${r.version_no}">Rollback to v${r.version_no}</button>
        </div>
        <div class="muted">author: ${escapeHtml(r.author)} · ${escapeHtml(r.created_at)}</div>
      </div>`
    )
    .join("");

  $("revisionList").querySelectorAll("[data-rollback]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const targetVersion = Number(btn.dataset.rollback);
      try {
        await api(`/api/wiki/${encodeURIComponent(slug)}/rollback?brand_code=${encodeURIComponent(state.brandCode)}`, {
          method: "POST",
          body: JSON.stringify({ target_version: targetVersion, reason: "Restored via Governance Portal" }),
        });
        showToast(`Rolled back '${slug}' to v${targetVersion} as a new revision.`);
        await refreshAll();
      } catch (err) {
        showToast(`Blocked: ${err.message}`);
      }
    });
  });
}

async function runSearch(query) {
  $("searchInput").value = query;
  try {
    const res = await api("/api/search", {
      method: "POST",
      body: JSON.stringify({ brand_code: state.brandCode, query, top_k: 5 }),
    });
    $("searchWarnings").innerHTML = (res.warnings || [])
      .map((w) => `<div class="alert">⚠ ${escapeHtml(w)}</div>`)
      .join("");
    $("searchResults").innerHTML = (res.results || [])
      .map(
        (r) => `
        <div class="item-card">
          <div class="item-top">
            <strong>${escapeHtml(r.title)}</strong>
            <span class="tag">score ${r.score} (BM25 ${r.bm25_score})</span>
          </div>
          <div class="muted">${escapeHtml(r.chunk_id)} · source=${escapeHtml(r.source_type)}</div>
          <div class="tag-row" style="margin:6px 0">
            ${(r.exact_id_hits || []).map((id) => `<span class="tag tag-ok">Exact Hit: ${escapeHtml(id)}</span>`).join("")}
            ${(r.near_miss_ids || []).map((id) => `<span class="tag tag-warn">Near-Miss Sibling: ${escapeHtml(id)}</span>`).join("")}
            ${r.deprecation_warning ? `<span class="tag tag-err">Deprecated Notice</span>` : ""}
          </div>
          <div style="font-size:13px">${escapeHtml(r.content)}</div>
        </div>`
      )
      .join("") || `<div class="muted">No matching chunks.</div>`;
  } catch (err) {
    showToast(`Search error: ${err.message}`);
  }
}

async function loadDrafts() {
  const data = await api(`/api/drafts?brand_code=${encodeURIComponent(state.brandCode)}`);
  const drafts = data.drafts || [];
  $("draftList").innerHTML = drafts
    .map((d) => {
      const badgeClass = d.status === "approved" ? "tag-ok" : d.status === "rejected" ? "tag-err" : "tag-warn";
      const redlineHtml = (d.redline_violations || []).length
        ? `<div class="alert" style="margin-top:6px">Redline Violation: ${escapeHtml(d.redline_violations.map((v) => v.reason).join("; "))}</div>`
        : "";
      const actions =
        d.status === "pending"
          ? `<div class="btn-row">
               <button class="btn-ok" data-draft-act="approve" data-id="${escapeHtml(d.id)}">Approve &amp; Publish (Admin)</button>
               <button class="btn-err" data-draft-act="reject" data-id="${escapeHtml(d.id)}">Reject</button>
             </div>`
          : `<div class="muted">Reviewed by ${escapeHtml(d.reviewed_by || "-")} ${d.published_version ? `· Published v${d.published_version}` : ""}</div>`;
      return `
        <div class="item-card">
          <div class="item-top">
            <strong>${escapeHtml(d.slug)} — ${escapeHtml(d.proposed_title)}</strong>
            <span class="tag ${badgeClass}">${escapeHtml(d.status)}</span>
          </div>
          <div class="muted">id=${escapeHtml(d.id)} · proposed by ${escapeHtml(d.proposed_by)}</div>
          <p style="font-size:12.5px;margin:6px 0">${escapeHtml(d.rationale)}</p>
          ${redlineHtml}
          <pre class="diff-view">${escapeHtml(d.diff_preview || "(new page)")}</pre>
          ${actions}
        </div>`;
    })
    .join("") || `<div class="muted">No draft proposals yet. Use the Wiki Maintenance Agent to propose one!</div>`;

  $("draftList").querySelectorAll("[data-draft-act]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api(`/api/drafts/${encodeURIComponent(btn.dataset.id)}/review`, {
          method: "POST",
          body: JSON.stringify({ brand_code: state.brandCode, decision: btn.dataset.draftAct }),
        });
        showToast(`Draft ${btn.dataset.draftAct}d!`);
        await refreshAll();
      } catch (err) {
        showToast(`Review failed: ${err.message}`);
      }
    });
  });
}

async function loadSources() {
  const data = await api(`/api/sources?brand_code=${encodeURIComponent(state.brandCode)}`);
  const sources = data.sources || [];
  $("sourceList").innerHTML = sources
    .map(
      (s) => `
      <div class="item-card">
        <div class="item-top">
          <strong>${escapeHtml(s.name)}</strong>
          <span class="tag">${escapeHtml(s.connector_type)}</span>
        </div>
        <div class="muted">id=${escapeHtml(s.id)} · last_synced=${escapeHtml(s.last_synced_at || "never")}</div>
        <div class="btn-row">
          <button class="btn-primary" data-sync-id="${escapeHtml(s.id)}">Run Incremental Sync</button>
        </div>
      </div>`
    )
    .join("");

  $("sourceList").querySelectorAll("[data-sync-id]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const res = await api(`/api/sources/${encodeURIComponent(btn.dataset.syncId)}/sync`, {
          method: "POST",
          body: JSON.stringify({ brand_code: state.brandCode }),
        });
        const s = res.sync;
        $("syncOutput").innerHTML = `<div class="item-card">Synced <strong>${escapeHtml(s.connector_type)}</strong>: fetched=${s.fetched_count}, created_candidates=${s.created_candidates}, skipped_unchanged(SHA-256)=${s.skipped_unchanged}</div>`;
        showToast(`Sync done: ${s.created_candidates} new, ${s.skipped_unchanged} skipped unchanged.`);
        await refreshAll();
      } catch (err) {
        showToast(`Sync failed: ${err.message}`);
      }
    });
  });
}

async function loadCandidates() {
  const data = await api(`/api/candidates?brand_code=${encodeURIComponent(state.brandCode)}`);
  const items = data.candidates || [];
  $("candidateList").innerHTML = items
    .map((c) => {
      const badgeClass = c.status === "approved" ? "tag-ok" : c.status === "rejected" ? "tag-err" : "tag-warn";
      const actions =
        c.status === "pending"
          ? `<div class="btn-row">
               <button class="btn-ok" data-cand-act="approve" data-id="${escapeHtml(c.id)}">Approve into Active Chunks</button>
               <button class="btn-err" data-cand-act="reject" data-id="${escapeHtml(c.id)}">Reject</button>
             </div>`
          : `<div class="muted">Reviewed by ${escapeHtml(c.reviewed_by || "-")}</div>`;
      return `
        <div class="item-card">
          <div class="item-top">
            <strong>${escapeHtml(c.title)}</strong>
            <span class="tag ${badgeClass}">${escapeHtml(c.status)}</span>
          </div>
          <div class="muted">slug=${escapeHtml(c.doc_slug)} · sha256=${escapeHtml(c.content_hash.slice(0, 12))}...</div>
          <p style="font-size:12.5px;margin:6px 0">${escapeHtml(c.content)}</p>
          ${actions}
        </div>`;
    })
    .join("") || `<div class="muted">No sync candidates yet. Click "Run Incremental Sync" on a connector.</div>`;

  $("candidateList").querySelectorAll("[data-cand-act]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api(`/api/candidates/${encodeURIComponent(btn.dataset.id)}/review`, {
          method: "POST",
          body: JSON.stringify({ brand_code: state.brandCode, decision: btn.dataset.candAct }),
        });
        showToast(`Candidate ${btn.dataset.candAct}d!`);
        await refreshAll();
      } catch (err) {
        showToast(`Candidate review failed: ${err.message}`);
      }
    });
  });
}

async function loadGraphAndLint() {
  const [graph, lint, audit] = await Promise.all([
    api(`/api/graph?brand_code=${encodeURIComponent(state.brandCode)}`),
    api(`/api/lint?brand_code=${encodeURIComponent(state.brandCode)}`),
    api(`/api/audit?brand_code=${encodeURIComponent(state.brandCode)}&limit=15`),
  ]);

  const badge = $("lintBadge");
  badge.textContent = `Readiness: ${lint.readiness_score}/100 (${lint.status})`;
  badge.className = `pill ${lint.status === "healthy" ? "pill-ok" : lint.status === "warning" ? "pill-warn" : "pill-err"}`;

  $("entityList").innerHTML = (graph.entities || [])
    .map((e) => `<span class="tag" title="${escapeHtml(e.summary)}">${escapeHtml(e.name)} · ${escapeHtml(e.entity_type)}</span>`)
    .join("");
  $("relationList").innerHTML = (graph.relations || [])
    .map((r) => `<div class="item-card"><code>${escapeHtml(r.source)}</code> — <strong>${escapeHtml(r.relation)}</strong> → <code>${escapeHtml(r.target)}</code></div>`)
    .join("");

  $("lintDetails").innerHTML = (lint.issues || []).length
    ? lint.issues
        .map((i) => `<div class="item-card"><span class="tag ${i.severity === "error" ? "tag-err" : i.severity === "warning" ? "tag-warn" : ""}">${escapeHtml(i.code)}</span> ${escapeHtml(i.message)}</div>`)
        .join("")
    : `<div class="item-card"><span class="tag tag-ok">ALL CLEAR</span> Knowledge base passed all readiness & compliance lint checks!</div>`;

  $("auditList").innerHTML = (audit.logs || [])
    .map((l) => `<div class="item-card"><div class="item-top"><strong>${escapeHtml(l.action)}</strong><span class="muted">${escapeHtml(l.actor)}</span></div><div class="muted">${escapeHtml(l.target_id)} · ${escapeHtml(l.created_at)}</div></div>`)
    .join("") || `<div class="muted">No audit events recorded yet.</div>`;
}

// Event wiring
$("brandSelect").addEventListener("change", (e) => {
  state.brandCode = e.target.value;
  state.activeSlug = "";
  refreshAll();
});

$("roleSelect").addEventListener("change", (e) => {
  state.roleToken = e.target.value;
  showToast(`Switched active RBAC token.`);
});

$("tabBar").querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    $("tabBar").querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    $(`tab-${btn.dataset.tab}`).classList.add("active");
  });
});

$("searchForm").addEventListener("submit", (e) => {
  e.preventDefault();
  runSearch($("searchInput").value.trim());
});

document.querySelectorAll("[data-q]").forEach((btn) => {
  btn.addEventListener("click", () => runSearch(btn.dataset.q));
});

$("draftForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const res = await api("/api/wiki-agent/propose", {
      method: "POST",
      body: JSON.stringify({
        brand_code: state.brandCode,
        slug: $("draftSlug").value.trim(),
        instruction: $("draftInstruction").value.trim(),
      }),
    });
    const d = res.draft;
    $("draftResult").innerHTML = `<div class="item-card">Staged pending draft <code>${escapeHtml(d.id)}</code> for <code>${escapeHtml(d.slug)}</code>. Live Wiki unchanged until admin approves!</div>`;
    showToast(`Draft ${d.id} proposed!`);
    await loadDrafts();
  } catch (err) {
    showToast(`Propose failed: ${err.message}`);
  }
});

$("refreshDraftsBtn").addEventListener("click", loadDrafts);
$("refreshCandidatesBtn").addEventListener("click", loadCandidates);

loadBrands().catch((err) => showToast(`Init failed: ${err.message}`));
