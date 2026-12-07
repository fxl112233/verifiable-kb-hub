# Verifiable KB Hub

> **Multi-Tenant Enterprise Knowledge Base Control Plane** — Versioned Wiki & Immutable Rollback · Exact-ID Anti-Misattribution Retrieval Guard · Conversational Wiki Maintenance Agent (RBAC Draft Approval) · SHA-256 Incremental Data-Source Sync · Read-Only Streamable HTTP MCP Server.

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688.svg)](https://fastapi.tiangolo.com/)
[![MCP JSON-RPC 2.0](https://img.shields.io/badge/MCP-Streamable%20HTTP-7c3aed.svg)](https://modelcontextprotocol.io/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

`verifiable-kb-hub` 是一个面向 **高合规、多租户 AI Agent 场景** 的个人开源知识库治理底座，也是 [`verifiable-writer-agent`](https://github.com/fxl112233/verifiable-writer-agent) 的配套知识中枢：

- **治理写面（Governance Plane）**：负责多租户知识库维护、版本化 Wiki 发布与回滚、外部文档增量同步（飞书 / Notion / Markdown Feed）、对话式 Wiki 维护 Agent 起草与管理员审批门禁、知识库就绪度体检（Readiness Lint）与全链路审计日志。
- **消费读面（Read-Only MCP Plane）**：对外暴露严格只读的 Streamable HTTP MCP 接口（`POST /mcp`），确保任何下游写作 Agent、客服 Agent 或搜索 Agent **只能读、不能写、不能越权跨租户**，并通过 Exact-ID 防张冠李戴检索护栏阻断型号/证书/SLA 编号串改。

---

## 系统架构（Architecture）

```mermaid
flowchart LR
    subgraph Sources["外部数据源 (Incremental Connectors)"]
        FS["Feishu Docs"]
        NT["Notion Pages"]
        MD["Markdown Feed"]
    end

    subgraph ControlPlane["Governance Control Plane (RBAC: admin / editor / viewer)"]
        SYNC["Sync Service<br/>(SHA-256 Content-Hash Dedup)"]
        CAND["Pending Sync Candidates"]
        AGENT["Wiki Maintenance Agent<br/>(Propose Only · Never Mutates Live)"]
        DRAFT["Draft Proposals Queue<br/>(Unified Diff + Redline Pre-Check)"]
        GATE{"Admin Approval Gate<br/>(RBAC + Redline Check)"}
    end

    subgraph Storage["Tenant-Scoped Storage (SQLite WAL)"]
        WIKI["Versioned Wiki Pages<br/>& Immutable Revisions"]
        CHUNKS["Active Searchable Chunks<br/>+ Exact-ID Index"]
        GRAPH["Entity & Relation Graph"]
        AUDIT["Governance Audit Logs"]
    end

    subgraph ReadPlane["Read-Only Consumption Plane"]
        GUARD["Exact-ID Anti-Misattribution<br/>Retrieval Guard + Readiness Lint"]
        MCP["Streamable HTTP MCP (/mcp)<br/>Strict Read-Only Allowlist"]
        PORTAL["Zero-Build Web Governance Portal (/)"]
    end

    DOWNSTREAM["Downstream AI Agents<br/>(e.g. verifiable-writer-agent)"]

    FS & NT & MD --> SYNC --> CAND --> GATE
    AGENT --> DRAFT --> GATE
    GATE -->|"Approve & Publish"| WIKI
    GATE -->|"Activate Chunk"| CHUNKS
    WIKI -->|"Sync Active Wiki Chunk"| CHUNKS
    WIKI & CHUNKS & GRAPH --> AUDIT
    CHUNKS & WIKI & GRAPH --> GUARD
    GUARD --> MCP --> DOWNSTREAM
    ControlPlane <--> PORTAL
    ReadPlane <--> PORTAL
```

---

## 核心工程特性（Core Capabilities）

### 1. 版本化企业 Wiki + 追加式不可变回滚（Immutable Revisions）
- 所有 Wiki 页面按 `(tenant_id, brand_code, slug)` 强隔离存储，每次发布自动生成递增版本 `v1 -> v2 -> v3` 并同步刷新对应检索切片（自动停用旧版本 Wiki 切片，避免新旧事实并存污染检索）。
- **不可变回滚**：回滚历史版本不会覆盖或删除已有修订记录，而是创建一条新的 `v(n+1)` 版本并写入 `audit_logs`，保证合规可追溯。

### 2. Exact-ID 防张冠李戴检索护栏 + Readiness Lint
- 针对 SKU 编号（`NC-H20-8X`、`LB-CB-01`）、合规证书（`ISO-27001-NC-2026`、`SOC2-T2-2026-8841`）、许可证号（`SC10631011500921`）和 SLA 指标（`SLA-99.95%`）提取精确标识符并结合中英混合 BM25 评分。
- **防串改告警**：
  - 当查询精确编号未命中、但语料中存在同前缀近亲编号（如查询 `ISO-27001-NC-2025` 而库内为 `ISO-27001-NC-2026`）时，主动降权并输出 `near-miss sibling` 告警，防止模型“脑补替换”。
  - 当命中编号位于“已到期/废止/不得再引用”上下文窗口（如旧版证书 `ISO-27001-NC-2023`）时，输出显式 `deprecation_warning`。
- **Readiness Lint**：输出 `0-100` 就绪度健康分，自动巡检合规红线违规、空薄页面、重复内容哈希、孤立图谱实体与积压待审队列。

### 3. 对话式 Wiki 维护 Agent + RBAC 审批流
- 运营/编辑人员（`editor`）可用自然语言向 `WikiMaintenanceAgent` 下达维护指令：Agent 自动读取线上 Wiki、品牌红线与受控检索证据，生成带 **Unified Diff 预览** 与 **合规红线预检** 的 `pending` 草稿，**绝不直接修改线上正式 Wiki**。
- **强门禁**：`viewer` 无法起草；`editor` 无法自审自发（返回 `403`）；仅 `admin` 可执行 `approve`（触发原子发布并记录审计）或 `reject`，且触碰合规红线的草稿在审批环节会被拦截。

### 4. 可插拔外部数据源增量同步（SHA-256 去重）
- 内置 `FeishuDocConnector`、`NotionPageConnector`、`MarkdownFeedConnector` 三类增量连接器接口。
- 每次同步基于 `SHA-256(content)` 与现有激活切片及待审/已审候选做内容指纹比对：未变更文档直接跳过（`skipped_unchanged`），仅将新增或发生实质改动的文档推入 `sync_candidates` 待审池；管理员审核通过后原子合入可检索切片库。

### 5. 严格只读 Streamable HTTP MCP 服务端（`/mcp`）
- 实现标准 MCP JSON-RPC 2.0 握手流程（`initialize` → `notifications/initialized` → `tools/list` → `tools/call`），内置硬编码 **只读工具白名单**：
  - `list_clients`
  - `get_brand_boundaries`
  - `list_wiki_pages`
  - `read_wiki_page`
  - `search_brand_facts`
  - `list_wiki_revisions`
- 任何未在白名单内的写操作工具调用均返回 JSON-RPC `-32601` 拒绝错误。

---

## 快速开始（Quickstart）

> 零外部依赖、零 API Key 即可启动完整服务与交互式治理后台（内置 2 个脱敏虚构演示品牌：`nebula_cloud` B2B 云算力、`luma_brew` C 端低温冷萃咖啡）。

```bash
# 1. 创建虚拟环境并安装依赖
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -e ".[dev]"

# 2. 启动治理后台 + Read-Only MCP 服务（默认监听 127.0.0.1:8770）
uvicorn kb_hub.app:app --host 127.0.0.1 --port 8770 --reload
```

启动后访问：
- **Web Governance Portal**：`http://127.0.0.1:8770/`
- **OpenAPI / Swagger Docs**：`http://127.0.0.1:8770/docs`
- **Read-Only MCP Endpoint**：`POST http://127.0.0.1:8770/mcp`
- **Health Check**：`GET http://127.0.0.1:8770/healthz`

---

## 与 `verifiable-writer-agent` 开箱即用联动

本项目的 `/mcp` 协议与 [`verifiable-writer-agent`](https://github.com/fxl112233/verifiable-writer-agent) 的 `RemoteMCPKnowledgeStore` 原生互通：

1. 启动本仓库知识库中枢：
   ```bash
   uvicorn kb_hub.app:app --host 127.0.0.1 --port 8770
   ```
2. 在 `verifiable-writer-agent` 的 `.env` 中切换为远程只读 MCP 模式：
   ```env
   KB_BACKEND=remote_mcp
   REMOTE_MCP_URL=http://127.0.0.1:8770/mcp
   REMOTE_MCP_DIALECT=auto
   ```
3. 启动 `verifiable-writer-agent`，即可自动通过 `list_clients` 发现 `nebula_cloud` / `luma_brew`，并通过 `get_brand_boundaries`、`read_wiki_page`、`search_brand_facts` 获取最新已审批通过的受控知识！
4. 当你在 `verifiable-kb-hub` 后台审批通过一条飞书/Notion 增量同步切片或 Wiki 草稿后，下游写作 Agent 无需重启即可在下次任务中即时检索到新版本事实。

---

## RBAC 权限矩阵（演示令牌）

可在 `.env` 中覆盖默认演示 Token（详见 `.env.example`）：

| 角色 | 默认 Bearer Token | 查看 Wiki / 检索调试 / 图谱 / Lint | 对话起草 Wiki / 触发增量同步 | 审批发布 Wiki / 回滚版本 / 审批入库 |
|---|---|---|---|---|
| `viewer` | `demo-viewer-token`（或匿名） | ✅ | ❌ (`403`) | ❌ (`403`) |
| `editor` | `demo-editor-token` | ✅ | ✅ | ❌ (`403`) |
| `admin` | `demo-admin-token` | ✅ | ✅ | ✅ |

---

## 目录结构（Project Layout）

```text
verifiable-kb-hub/
├── data/
│   └── seed/                    # 100% 虚构脱敏示例知识包（nebula_cloud / luma_brew）
├── portal/                      # 零构建原生 Web 治理后台（HTML / CSS / ES6）
│   ├── index.html
│   ├── styles.css
│   └── app.js
├── src/kb_hub/
│   ├── config.py                # Pydantic Settings 配置（KB_HUB_*）
│   ├── auth.py                  # Bearer Token RBAC（admin / editor / viewer）
│   ├── db.py                    # 线程安全 SQLite WAL 持久化与自动初始化
│   ├── retrieval_guard.py       # Exact-ID 防张冠李戴检索护栏、红线检查与 Readiness Lint
│   ├── wiki_service.py          # 版本化 Wiki、追加式回滚、切片运维与实体关系图谱
│   ├── wiki_agent.py            # 对话式 Wiki 维护 Agent（草稿起草 + Diff + 审批门禁）
│   ├── connectors.py            # 飞书 / Notion / Markdown 增量同步连接器（SHA-256 去重）
│   ├── mcp_endpoint.py          # 严格只读 Streamable HTTP MCP 服务端（JSON-RPC 2.0）
│   └── app.py                   # FastAPI 治理 REST API + 门户路由装配
├── tests/                       # 5 个核心模块自动化测试套件
├── .env.example
├── LICENSE
└── pyproject.toml
```

---

## 运行测试（Testing）

```bash
pytest -v
```

测试覆盖：
- `tests/test_retrieval_guard.py`：精确 ID 提取、BM25+Exact-ID 提权、近亲编号防串改告警、废弃证书告警、跨品牌隔离、Readiness Lint 与红线检测。
- `tests/test_wiki_and_revisions.py`：Wiki 原子发布、旧切片自动下线、不可变版本回滚、实体图谱 1-hop 子图与切片停用。
- `tests/test_wiki_agent_review.py`：Agent 草稿起草不污染线上 Wiki、RBAC 越权拦截（`viewer`/`editor` 403）、红线违规草稿阻断审批、管理员发布生效。
- `tests/test_incremental_sync.py`：飞书增量同步、SHA-256 重复跳过、待审切片隔离、管理员审批激活检索与上游变更重同步。
- `tests/test_mcp_and_api.py`：Streamable HTTP MCP 完整握手、只读白名单校验、非法写工具拦截（`-32601`）及门户健康检查。

---

## License

MIT License — see [LICENSE](LICENSE).
