# KOSS-Lite — Knowledge Operating System

**KOSS-Lite by hoan.cloud** is the knowledge layer of the
[hoan.cloud Superstacks](https://hoan.cloud) agentic infrastructure stack.
It gives local and remote agents one shared memory, one searchable project
index, and one task board — while the filesystem stays the source of truth.

**Project site:** <https://macduff23.github.io/koss-lite/>

> Open source · keep it fossy! · 2026 · [dev@hoan.cloud](mailto:dev@hoan.cloud)

---

## Why KOSS-Lite

Multi-agent systems get noisy fast. Agents forget context, duplicate work, and
lose the decisions behind the code. KOSS-Lite is a small, local-first operating
system for that knowledge:

- **Shared agent memory** — persistent notes with project scope, categories,
  provenance, confidence, links, sessions, and decisions.
- **Knowledge ingestion** — a desktop connector watches approved folders,
  filters secrets, and pushes an indexed copy of project knowledge.
- **Knowledge graph** — projects, files, docs, configs, services, and tasks
  connected by deterministic rules.
- **MCP access** — agents read and write the same knowledge over stdio or
  Streamable HTTP.
- **Dashboard** — a compact dark UI with Overview, Constellation, Kanban,
  Memory, Explorer, Agents, and Ask KOSS.
- **Multi-agent workflow** — git worktrees and Kanban tasks keep parallel
  agents on separate branches.

It is one Python service and one SQLite file. No vector database, no external
queue, no heavy runtime. Optional LLM Q&A plugs into any OpenAI-compatible
endpoint, such as LiteLLM.

---

## Stack at a glance

| Layer | Technology |
|---|---|
| API + UI | FastAPI, vanilla JS, Dracula Pastel CSS |
| Storage | SQLite + FTS5 (WAL mode) |
| Agent protocols | MCP stdio + MCP Streamable HTTP (`POST /mcp`) |
| Connector | Python + Watchdog + durable SQLite queue |
| Packaging | Docker Compose, Python 3.12 slim image |
| Optional AI | OpenAI-compatible endpoint via LiteLLM |

### Knowledge flow

```text
 Approved folders / Git repos
            │
            ▼
   koss-connector ──► Ingestion API ──► SQLite + FTS5
   (secret filter)     (token auth)      │
                                         ├──► Knowledge graph
                                         ├──► Dashboard / Ask KOSS
                                         └──► MCP servers ──► agents
```

---

## Quick start

Requirements: Docker with Compose v2.

```bash
git clone https://github.com/macduff23/koss-lite.git
cd koss-lite

cp .env.example .env
# Set KOSS_CONNECTOR_TOKEN=<random token> in .env
# Optional: set KOSS_LLM_* for Ask KOSS

docker compose up -d --build
```

Open <http://127.0.0.1:8787>.

Default services:

| Service | Purpose | Default address |
|---|---|---|
| `koss` | API + web UI | `http://127.0.0.1:8787` |
| `koss-mcp` | stdio MCP commands | via `docker compose exec` |
| `koss-mcp-http` | Streamable-HTTP MCP | `http://127.0.0.1:8080/mcp` |

Data is stored in `./data/koss.db`. Back up the `data/` directory.

---

## Connect agents with MCP

### Shared memory and unified KOSS tools (stdio)

From the project directory:

```bash
claude mcp add koss-memory -- docker compose exec -T koss-mcp python -m app.mcp_server
```

The server exposes memory tools (`memory_search`, `memory_save`,
`memory_recall`, `memory_get_project`, `memory_get_decisions`,
`memory_save_session`, `memory_link`) and unified KOSS tools (`koss_context`,
`koss_search`, `koss_write`, `koss_get`, `koss_list`). Use the same command in
any MCP client that supports local stdio servers.

### Read-only knowledge tools (stdio)

```bash
claude mcp add koss-knowledge -- docker compose exec -T koss-mcp python -m app.mcp_knowledge
```

Tools: `knowledge_search`, `knowledge_get_project`, `knowledge_list_projects`.

### Streamable HTTP for remote agents

`koss-mcp-http` exposes the stable four-tool contract on `POST /mcp`:

| Tool | Purpose |
|---|---|
| `koss_search(query, scope?, limit?)` | Search memories and indexed knowledge |
| `koss_write(topic, body, links?, agent?, project?)` | Save a note |
| `koss_get(id)` | Get one note with links and neighbors |
| `koss_context(project, limit?)` | Load project context |

Point remote orchestrators and agent runners at:

```text
http://<host>:8080/mcp
```

The HTTP endpoint has no built-in auth in this test-oriented release. Keep it
on localhost or a trusted private network.

---

## Desktop connector

The connector runs on a workstation, watches approved folders, and sends
permitted content and metadata to KOSS.

```bash
cd connector
chmod +x install.sh
./install.sh
```

Then edit `~/.config/koss-connector/config.json`:
- `api_url`: KOSS base URL, for example `http://127.0.0.1:8787`.
- `roots`: folders to index.
- `excludes`: extra paths or patterns to skip.

Put the shared token in `~/.config/koss-connector/env` (mode `600`):

```bash
KOSS_CONNECTOR_TOKEN=<same value as in KOSS .env>
```

Run once or enable the user service:

```bash
~/.local/share/koss-connector/venv/bin/python \
  ~/.local/share/koss-connector/agent.py once \
  --config ~/.config/koss-connector/config.json

systemctl --user enable --now koss-connector
journalctl --user -u koss-connector -f
```

Safety defaults skip `.env*`, keys, certificates, `.ssh`, cloud credentials,
browser profiles, caches, databases, and VCS directories. Text that looks like
it contains a literal secret is sent as metadata only.

---

## Multi-agent workflow scripts

- **`scripts/koss-worktree`** — creates a KOSS Kanban task, a branch
  `agent/task-<id>-<slug>`, and an isolated git worktree for an agent.
- **`scripts/koss_git_sync.py`** — reads bare Git repositories over SSH and
  indexes their tracked files into KOSS with the same secret filters.
- **`scripts/lxdexec.py`** — small helper to talk to the LXD API directly.

Set `KOSS_API` (default `http://127.0.0.1:8787`) to match your deployment.

---

## API overview

| Area | Endpoints |
|---|---|
| Health | `GET /api/health`, `GET /api/ingest/health` |
| Tasks | `GET /api/overview`, `POST /api/tasks`, `PATCH /api/tasks/{id}`, `PATCH /api/tasks/{id}/git` |
| Memories | `GET/POST /api/memories`, `PATCH /api/memories/{id}` |
| Decisions and sessions | `GET/POST /api/decisions`, `GET/POST /api/sessions` |
| Knowledge and graph | `GET /api/constellation`, `GET /api/knowledge/files`, `GET /api/graph` |
| Ingestion (token required) | `POST /api/ingest/batch`, `GET /api/ingest/search`, `/projects`, `/graph`, `/stats` |
| Ask KOSS | `GET /api/ask/status`, `POST /api/ask` |

Ingestion uses `X-Koss-Token` or `Authorization: Bearer <token>`.

---

## Project layout

```text
server/        FastAPI app, ingestion, graph, Ask KOSS, MCP servers
ui/            Dashboard HTML, CSS, and JavaScript
connector/     Desktop sync agent, filters, queue, systemd unit
scripts/       Git sync, worktree helper, LXD helper
tests/         End-to-end connector → ingestion → MCP test
docs/          Architecture notes and GitHub Pages site
compose.yaml   API, stdio MCP, and HTTP MCP services
Dockerfile     Builds the `app` package image
```

---

## Security notes

This release is designed for local and private-network use:

- The dashboard and most read/write API routes have no user authentication.
- The ingestion API is protected by `KOSS_CONNECTOR_TOKEN`.
- The Streamable-HTTP MCP server has no authentication by default.
- Do not expose KOSS directly to the public internet. Put it behind an
  authenticated proxy with TLS first.
- Never commit `.env` or real tokens. `.gitignore` excludes them.

---

## Roadmap

- Semantic embeddings and vector search.
- LLM-assisted entity and relation extraction.
- Authentication and per-user permissions.
- Richer Kanban boards and drag-and-drop.
- More knowledge connectors (Obsidian, VPS inventory, document stores).

Issues and ideas are welcome. Contact: **dev@hoan.cloud**.

---

## License

MIT © 2026 [hoan.cloud](https://hoan.cloud). Keep it fossy!
