# KOSS-Lite Architecture

KOSS-Lite is the knowledge operating system layer of the hoan.cloud Superstacks
agentic infrastructure stack. It keeps project knowledge and agent memory in
one local SQLite database and exposes it to humans and agents through a web UI,
REST API, and MCP.

## Components

### API and dashboard (`server/`, `ui/`)

- FastAPI app (`server/app_main.py`) with:
  - Tasks and Kanban (`tasks`)
  - Memories, decisions, sessions, agent registry
  - Ingestion and knowledge graph router (`server/ingestion.py`)
  - Constellation graph router (`server/constellation.py`)
  - Ask KOSS router (`server/ask.py`)
- Single-page UI (`ui/index.html` plus JS/CSS) in Dracula Pastel colors.
- Container command: `uvicorn app.main:app` inside `/srv/koss`.

### Storage

One SQLite database (`KOSS_DB`, default `/data/koss.db`) in WAL mode:

- `tasks`, `nodes`, `edges`
- `memories`, `memory_fts` (FTS5)
- `sessions`, `decisions`, `agent_registry`, `memory_links`
- `ing_*` tables for files, entities, edges, connectors, and file FTS

The filesystem stays authoritative. KOSS stores indexes, permitted text copies,
and curated knowledge.

### MCP servers (`server/mcp_*.py`)

- `mcp_server.py` — stdio shared memory and unified KOSS tools.
- `mcp_knowledge.py` — stdio read-only knowledge tools backed by the ingestion API.
- `mcp_http.py` — Streamable-HTTP server for remote agent orchestrators on
  `POST /mcp` with `koss_search`, `koss_write`, `koss_get`, `koss_context`.

All MCP servers read and write the same SQLite database. Writes record the
agent, project, and timestamp tags.

### Desktop connector (`connector/`)

- Scans approved roots and watches for changes.
- Queues changes in a local SQLite database with retry and dead-letter state.
- Filters excluded paths and secret-like content before sending.
- Pushes batches to `POST /api/ingest/batch` with the shared connector token.

### Knowledge graph

Deterministic rules connect projects, files, docs, configs, scripts, and
services. Example relations: `CONTAINS`, `CONFIGURED_BY`, `DOCUMENTED_BY`,
`DEPLOYED_BY`. The Constellation view merges ingested entities with system
nodes and memories.

### Multi-agent helpers (`scripts/`)

- `install-agent-config` writes `koss-memory` and `koss-knowledge` MCP server
  entries into Claude Code, Codex, OpenCode, Hermes, and OpenHands configs over
  local `docker compose` or SSH.
- `koss-worktree` creates a task, a branch, and an isolated worktree per agent.
- `koss_git_sync.py` indexes bare Git repositories from a remote Git host.
- `lxdexec.py` runs commands in LXD containers through the local LXD socket.

## Deployment

Docker Compose runs three services from one image:

1. `koss` — API, UI, ingestion, Ask KOSS, healthcheck.
2. `koss-mcp` — idle container for `docker compose exec -T` stdio MCP clients.
3. `koss-mcp-http` — Streamable-HTTP MCP endpoint.

Dockerfile packages `server/` as the `app` package, `ui/` as `app/static/`, and
`connector/` as `app/desktop_connector/` so the UI can offer the connector as a
download bundle.

## Security model

- Designed for localhost or a trusted private network.
- Connector and ingestion endpoints use a shared token.
- Dashboard, task/memory APIs, and the HTTP MCP endpoint have no user auth in
  this release. Use an authenticated TLS proxy before any public exposure.
- Never commit `.env` files or tokens.

## Extension points

- Add embeddings and vector search behind the existing search API.
- Add LLM extraction after deterministic graph rules.
- Add connectors that push through the same ingestion batch contract.
- Add auth middleware and per-user scopes before multi-tenant use.
