"""End-to-End tests for the Read-Only Streamable HTTP MCP Endpoint & Governance REST APIs."""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from kb_hub.app import create_app
from kb_hub.db import HubDatabase


def _mcp_call(client: TestClient, method: str, params: dict | None = None, req_id: int | None = 1, headers: dict | None = None):
    payload: dict = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if req_id is not None:
        payload["id"] = req_id
    return client.post("/mcp", json=payload, headers=headers or {})


def test_mcp_streamable_http_protocol_and_readonly_allowlist(tmp_path: Path):
    db = HubDatabase(db_path=tmp_path / "mcp.db")
    app = create_app(db=db)
    client = TestClient(app)

    # 1. initialize handshake returns protocolVersion + Mcp-Session-Id
    r_init = _mcp_call(
        client,
        "initialize",
        {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "1.0"}},
        req_id=1,
    )
    assert r_init.status_code == 200
    session_id = r_init.headers.get("Mcp-Session-Id")
    assert session_id
    assert r_init.json()["result"]["serverInfo"]["name"] == "verifiable-kb-hub"

    # 2. notifications/initialized returns 202
    r_notif = _mcp_call(client, "notifications/initialized", {}, req_id=None, headers={"Mcp-Session-Id": session_id})
    assert r_notif.status_code == 202

    # 3. tools/list exposes ONLY read-only tools
    r_list = _mcp_call(client, "tools/list", {}, req_id=2, headers={"Mcp-Session-Id": session_id})
    tools = [t["name"] for t in r_list.json()["result"]["tools"]]
    assert set(tools) == {
        "list_clients",
        "get_brand_boundaries",
        "list_wiki_pages",
        "read_wiki_page",
        "search_brand_facts",
        "list_wiki_revisions",
    }

    # 4. list_clients auto-discovers clean-room brands (interop with verifiable-writer-agent!)
    r_clients = _mcp_call(client, "tools/call", {"name": "list_clients", "arguments": {}}, req_id=3)
    clients_payload = json.loads(r_clients.json()["result"]["content"][0]["text"])
    codes = {c["brand_code"] for c in clients_payload["clients"]}
    assert codes == {"nebula_cloud", "luma_brew"}

    # 5. search_brand_facts returns standard diagnostics + hits for verifiable-writer-agent interop
    r_search = _mcp_call(
        client,
        "tools/call",
        {
            "name": "search_brand_facts",
            "arguments": {"customer_code": "nebula_cloud", "query": "SOC2-T2-2026-8841 审计报告", "top_k": 3},
        },
        req_id=4,
    )
    search_payload = json.loads(r_search.json()["result"]["content"][0]["text"])
    assert "SOC2-T2-2026-8841" in search_payload["diagnostics"]["matched_exact_ids"]
    assert search_payload["hits"]

    # 6. Any mutating/unlisted tool call is rejected with JSON-RPC -32601
    r_mut = _mcp_call(
        client,
        "tools/call",
        {"name": "publish_wiki_page", "arguments": {"customer_code": "nebula_cloud", "slug": "overview"}},
        req_id=5,
    )
    assert "error" in r_mut.json()
    assert r_mut.json()["error"]["code"] == -32601


def test_portal_and_healthz_routes(tmp_path: Path):
    db = HubDatabase(db_path=tmp_path / "api.db")
    app = create_app(db=db)
    client = TestClient(app)

    assert client.get("/healthz").json()["status"] == "ok"
    home = client.get("/")
    assert home.status_code == 200
    assert "Verifiable KB Hub" in home.text

    whoami = client.get("/api/whoami", headers={"Authorization": "Bearer demo-admin-token"}).json()
    assert whoami["role"] == "admin"
    assert whoami["permissions"]["can_approve_publish"] is True
