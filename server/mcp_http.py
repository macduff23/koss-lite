"""KOSS Streamable-HTTP MCP server for agent orchestrators (Fusion).

This is the same shared-memory database as ``app.mcp_server`` (stdio), but it
exposes the small, stable HTTP contract that Fusion expects on ``POST /mcp``:

- koss_search(query, scope?, limit?)   -> [{id, title, body, score, links[]}]
- koss_write(topic, body, links?, agent?, project?) -> {id, created_at}
- koss_get(id)                         -> {id, title, body, links[], neighbors[],
                                           created_at, agent, project}
- koss_context(project, limit?)        -> [{id, title, body, links[]}]

Transport: MCP Streamable HTTP (JSON-RPC 2.0). Auth: none for local testing;
the private network (LXD bridge / Headscale) is the trust boundary.

Environment (all optional, portable across hosts):
    KOSS_DB         SQLite database path (default /data/koss.db)
    KOSS_MCP_HOST   bind address (default 0.0.0.0 inside the container)
    KOSS_MCP_PORT   listen port (default 8080)
    KOSS_MCP_PATH   HTTP path (default /mcp)

Run inside the KOSS image:
    python -m app.mcp_http
"""
from __future__ import annotations

import os
import re
import sqlite3
import uuid
from typing import Optional

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

try:  # running as the app package inside the container
    from app.mcp_server import db, scoped_tags, stamp
except ImportError:  # running from the server/ directory for local tests
    from mcp_server import db, scoped_tags, stamp

HOST = os.getenv("KOSS_MCP_HOST", "0.0.0.0")
PORT = int(os.getenv("KOSS_MCP_PORT", "8080"))
PATH = os.getenv("KOSS_MCP_PATH", "/mcp")

MAX_BODY = 50000
MAX_CONTEXT_BODY = 4000

mcp = FastMCP(
    "koss",
    instructions=(
        "KOSS shared-memory second brain. Use koss_search to find notes and "
        "indexed files, koss_get for one node with its links and neighbors, "
        "koss_write to save a note, and koss_context to load a project."
    ),
    host=HOST,
    port=PORT,
    streamable_http_path=PATH,
    json_response=True,
    stateless_http=True,
    # Internal/private network only; container hostnames vary between setups.
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _ensure_links(c: sqlite3.Connection) -> None:
    c.execute(
        "CREATE TABLE IF NOT EXISTS memory_links("
        "source_id TEXT, target_id TEXT, relation TEXT, created_at TEXT, "
        "PRIMARY KEY(source_id, target_id, relation))"
    )


def _norm_mid(rid: str) -> str:
    rid = (rid or "").strip()
    if rid.startswith("memory:"):
        rid = rid[len("memory:"):]
    return rid


def _title(row: dict) -> str:
    summary = (row.get("summary") or "").strip()
    if summary:
        return summary
    content = row.get("content") or ""
    return content.splitlines()[0][:80] if content else "memory"


def _resolve_ref(c: sqlite3.Connection, ref: str, project: str = "") -> str:
    """Turn a link reference into a memory id when possible.

    Accepts a memory id (uuid or memory:<uuid>), an exact topic title, or any
    other string (kept as an external/graph reference).
    """
    ref = (ref or "").strip()
    if not ref:
        return ""
    mid = _norm_mid(ref)
    if c.execute("SELECT 1 FROM memories WHERE id=?", (mid,)).fetchone():
        return mid
    row = c.execute(
        "SELECT id FROM memories WHERE status='active' AND (id=? OR summary=?) "
        "AND (?='' OR project=? OR project='global') "
        "ORDER BY updated_at DESC LIMIT 1",
        (ref, ref, project, project),
    ).fetchone()
    return row["id"] if row else ref


def _memory_links(c: sqlite3.Connection, mid: str) -> list[str]:
    _ensure_links(c)
    rows = c.execute(
        "SELECT target_id FROM memory_links WHERE source_id=? ORDER BY created_at, target_id",
        (mid,),
    ).fetchall()
    return [r["target_id"] for r in rows]


def _file_links(c: sqlite3.Connection, fid: str, limit: int = 50) -> list[str]:
    try:
        rows = c.execute(
            "SELECT dst FROM ing_edges WHERE src=? ORDER BY relation, dst LIMIT ?",
            (fid, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [r["dst"] for r in rows]


def _memory_node(c: sqlite3.Connection, row: sqlite3.Row, body_limit: Optional[int] = None) -> dict:
    row = dict(row)
    body = row.get("content") or ""
    if body_limit is not None and len(body) > body_limit:
        body = body[:body_limit]
    return {
        "id": row["id"],
        "title": _title(row),
        "body": body,
        "links": _memory_links(c, row["id"]),
    }


def _file_node(c: sqlite3.Connection, row, body_limit: Optional[int] = None) -> dict:
    root, path = row["root"], row["path"]
    fid = f"file:{root}:{path}"
    content = row["content"] if "content" in row.keys() else None
    body = content or ""
    if body_limit is not None and len(body) > body_limit:
        body = body[:body_limit]
    title = path.rsplit("/", 1)[-1]
    return {"id": fid, "title": title, "body": body, "links": _file_links(c, fid)}


def _search_memory_nodes(c: sqlite3.Connection, query: str, limit: int) -> list[dict]:
    rows = []
    try:
        term = '"' + query.strip().replace('"', '""') + '"'
        rows = c.execute(
            """SELECT m.*, bm25(memory_fts) AS score
               FROM memory_fts f JOIN memories m ON m.id=f.memory_id
               WHERE memory_fts MATCH ? AND m.status='active'
               ORDER BY score, m.updated_at DESC LIMIT ?""",
            (term, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []
    if not rows:
        tokens = re.findall(r"[A-Za-z0-9_]+", query or "")[:10]
        if tokens:
            match = " AND ".join(f'"{t}"*' for t in tokens)
            try:
                rows = c.execute(
                    """SELECT m.*, bm25(memory_fts) AS score
                       FROM memory_fts f JOIN memories m ON m.id=f.memory_id
                       WHERE memory_fts MATCH ? AND m.status='active'
                       ORDER BY score, m.updated_at DESC LIMIT ?""",
                    (match, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
    if not rows:
        like = f"%{(query or '').strip()}%"
        rows = c.execute(
            """SELECT m.*, 0.0 AS score FROM memories m
               WHERE m.status='active'
                 AND (m.content LIKE ? OR m.summary LIKE ? OR m.tags LIKE ?)
               ORDER BY m.updated_at DESC LIMIT ?""",
            (like, like, like, limit),
        ).fetchall()
    out = []
    for r in rows:
        node = _memory_node(c, r)
        node["score"] = float(r["score"] if r["score"] is not None else 0.0)
        out.append(node)
    return out


def _search_file_nodes(c: sqlite3.Connection, query: str, limit: int) -> list[dict]:
    tokens = re.findall(r"[A-Za-z0-9_]+", query or "")[:10]
    if not tokens:
        return []
    match = " AND ".join(f'"{t}"*' for t in tokens)
    sql = """SELECT f.root, f.path, f.project, f.node_type, f.language, f.size,
                    snippet(ing_files_fts, 1, '[', ']', '...', 12) AS snippet,
                    bm25(ing_files_fts, 5.0, 1.0, 2.0) AS score
             FROM ing_files_fts JOIN ing_files f ON f.id = ing_files_fts.rowid
             WHERE ing_files_fts MATCH ? AND f.status='active'
             ORDER BY score LIMIT ?"""
    try:
        rows = c.execute(sql, (match, limit)).fetchall()
    except sqlite3.OperationalError:
        return []
    out = []
    for r in rows:
        fid = f"file:{r['root']}:{r['path']}"
        out.append({
            "id": fid,
            "title": r["path"].rsplit("/", 1)[-1],
            "body": r["snippet"] or "",
            "score": float(r["score"] if r["score"] is not None else 0.0),
            "links": _file_links(c, fid),
        })
    return out


# ---------------------------------------------------------------------------
# Fusion contract tools
# ---------------------------------------------------------------------------

@mcp.tool()
def koss_search(query: str, scope: str = "all", limit: int = 8) -> list[dict]:
    """Search the KOSS second brain.

    Args:
        query: Words to find.
        scope: "all" (notes and indexed files), "memory" (notes only), or
            "knowledge" (indexed desktop/git files only).
        limit: Maximum number of results (1-50).

    Returns a list sorted best-first: {id, title, body, score, links[]}.
    Lower score is better (SQLite bm25). File bodies are matched snippets;
    use koss_get with a file id to read the full stored text.
    """
    query = (query or "").strip()
    if not query:
        return []
    scope = (scope or "all").strip().lower()
    aliases = {"memories": "memory", "files": "knowledge", "file": "knowledge", "": "all"}
    scope = aliases.get(scope, scope)
    if scope not in {"all", "memory", "knowledge"}:
        raise ValueError("scope must be one of: all, memory, knowledge")
    limit = max(1, min(int(limit), 50))
    with db() as c:
        results: list[dict] = []
        if scope in ("all", "memory"):
            results += _search_memory_nodes(c, query, limit)
        if scope in ("all", "knowledge"):
            results += _search_file_nodes(c, query, limit)
    results.sort(key=lambda r: r["score"])
    return results[:limit]


@mcp.tool()
def koss_write(topic: str, body: str, links: Optional[list[str]] = None,
               agent: str = "agent", project: str = "global") -> dict:
    """Save a memory note and return {id, created_at}.

    The note is keyed by topic + project + agent: writing the same topic again
    from the same agent and project updates the active note and keeps its id.
    `links` is an optional list of node ids (or exact topic titles) to link to.
    """
    topic = (topic or "").strip()
    body = body or ""
    project = (project or "global").strip() or "global"
    agent = (agent or "agent").strip()[:80] or "agent"
    if not topic:
        raise ValueError("topic cannot be empty")
    if not body.strip():
        raise ValueError("body cannot be empty")
    if len(body) > MAX_BODY:
        raise ValueError(f"body exceeds {MAX_BODY} characters")
    summary = topic[:1000]
    ts = stamp()
    tags = scoped_tags("", agent, project, ts)
    link_refs = [str(x).strip() for x in (links or []) if str(x).strip()][:50]
    with db() as c:
        row = c.execute(
            """SELECT id, created_at FROM memories
               WHERE status='active' AND project=? AND summary=? AND author=?
               ORDER BY updated_at DESC LIMIT 1""",
            (project, summary, agent),
        ).fetchone()
        if row:
            mid, created_at = row["id"], row["created_at"] or ts
            c.execute(
                """UPDATE memories SET content=?, tags=?, source=?, updated_at=?
                   WHERE id=?""",
                (body, tags, "mcp_http", ts, mid),
            )
            c.execute("DELETE FROM memory_fts WHERE memory_id=?", (mid,))
            c.execute("INSERT INTO memory_fts VALUES(?,?,?,?,?,?)",
                      (mid, body, summary, tags, project, "semantic"))
        else:
            mid, created_at = str(uuid.uuid4()), ts
            c.execute("INSERT INTO memories VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                      (mid, body, summary, "semantic", project, tags, "mcp_http",
                       agent, 1.0, "active", ts, ts))
            c.execute("INSERT INTO memory_fts VALUES(?,?,?,?,?,?)",
                      (mid, body, summary, tags, project, "semantic"))
        _ensure_links(c)
        for ref in link_refs:
            target = _resolve_ref(c, ref, project)
            if target and target != mid:
                c.execute(
                    "INSERT OR IGNORE INTO memory_links VALUES(?,?,?,?)",
                    (mid, target, "RELATED_TO", ts),
                )
        c.execute(
            "INSERT INTO agent_registry(name,role,last_seen) VALUES(?,?,?) "
            "ON CONFLICT(name) DO UPDATE SET last_seen=excluded.last_seen",
            (agent, "agent", ts),
        )
    return {"id": mid, "created_at": created_at}


@mcp.tool()
def koss_get(id: str) -> dict:
    """Get one node by id with its links and neighbors.

    Accepts a memory id (uuid or memory:<uuid>) or an indexed file id
    (file:<root>:<path>). Returns {id, title, body, links[], neighbors[],
    created_at, agent, project}.
    """
    rid = (id or "").strip()
    if not rid:
        return {"error": "id is required"}
    if rid.startswith("file:"):
        rest = rid[len("file:"):]
        if ":" not in rest:
            return {"error": "file id must be file:<root>:<path>"}
        root, path = rest.split(":", 1)
        with db() as c:
            row = c.execute(
                """SELECT root, path, project, node_type, language, size,
                          content, first_seen, updated_at
                   FROM ing_files WHERE root=? AND path=? AND status='active'""",
                (root, path),
            ).fetchone()
            if not row:
                return {"error": "not found", "id": id}
            node = _file_node(c, row)
            fid = node["id"]
            neighbors = []
            try:
                erows = c.execute(
                    """SELECT e.key, e.name, e.type FROM ing_edges ed
                       JOIN ing_entities e ON e.key = CASE
                           WHEN ed.src=? THEN ed.dst ELSE ed.src END
                       WHERE ed.src=? OR ed.dst=?
                       ORDER BY e.name LIMIT 50""",
                    (fid, fid, fid),
                ).fetchall()
                neighbors = [
                    {"id": r["key"], "title": r["name"], "type": r["type"]}
                    for r in erows
                ]
            except sqlite3.OperationalError:
                pass
        return {
            "id": fid,
            "title": node["title"],
            "body": node["body"],
            "links": node["links"],
            "neighbors": neighbors,
            "created_at": row["first_seen"] or row["updated_at"] or "",
            "agent": "",
            "project": row["project"] or "",
        }

    mid = _norm_mid(rid)
    with db() as c:
        row = c.execute("SELECT * FROM memories WHERE id=?", (mid,)).fetchone()
        if not row:
            return {"error": "not found", "id": id}
        _ensure_links(c)
        links = _memory_links(c, mid)
        nrows = c.execute(
            """SELECT DISTINCT m.id, m.summary, m.content, m.project, m.updated_at
               FROM memory_links l
               JOIN memories m ON m.id = CASE
                   WHEN l.source_id=? THEN l.target_id ELSE l.source_id END
               WHERE (l.source_id=? OR l.target_id=?) AND m.status='active' AND m.id != ?
               ORDER BY m.updated_at DESC LIMIT 50""",
            (mid, mid, mid, mid),
        ).fetchall()
        neighbors = [
            {"id": r["id"], "title": _title(dict(r)), "project": r["project"] or ""}
            for r in nrows
        ]
        node = _memory_node(c, row)
    return {
        "id": node["id"],
        "title": node["title"],
        "body": node["body"],
        "links": links,
        "neighbors": neighbors,
        "created_at": row["created_at"] or "",
        "agent": row["author"] or "",
        "project": row["project"] or "",
    }


@mcp.tool()
def koss_context(project: str, limit: int = 20) -> list[dict]:
    """Load all relevant nodes for a project as a list.

    Returns project memories, global memories and indexed project files, newest
    first: [{id, title, body, links[]}]. File bodies are capped at 4000 chars;
    use koss_get with a file id for the full stored text.
    """
    project = (project or "").strip()
    if not project:
        raise ValueError("project is required")
    limit = max(1, min(int(limit), 200))
    nodes: list[dict] = []
    with db() as c:
        mrows = c.execute(
            """SELECT * FROM memories
               WHERE status='active' AND (project=? OR project='global')
               ORDER BY CASE WHEN project=? THEN 0 ELSE 1 END, updated_at DESC
               LIMIT ?""",
            (project, project, limit),
        ).fetchall()
        for r in mrows:
            nodes.append(_memory_node(c, r))
        remaining = limit - len(nodes)
        if remaining > 0:
            try:
                frows = c.execute(
                    """SELECT root, path, project, content FROM ing_files
                       WHERE status='active' AND project=?
                       ORDER BY updated_at DESC, path LIMIT ?""",
                    (project, remaining),
                ).fetchall()
            except sqlite3.OperationalError:
                frows = []
            for r in frows:
                nodes.append(_file_node(c, r, body_limit=MAX_CONTEXT_BODY))
    return nodes


# ---------------------------------------------------------------------------
# HTTP app
# ---------------------------------------------------------------------------

class _AcceptDefaults(BaseHTTPMiddleware):
    """Let plain curling work: MCP requires Accept; default it when missing."""

    async def dispatch(self, request, call_next):
        accept = request.headers.get("accept", "")
        if "application/json" not in accept or "text/event-stream" not in accept:
            headers = [(k, v) for k, v in request.scope["headers"] if k.lower() != b"accept"]
            headers.append((b"accept", b"application/json, text/event-stream"))
            request.scope["headers"] = headers
        return await call_next(request)


def build_app():
    app = mcp.streamable_http_app()
    app.add_middleware(_AcceptDefaults)

    async def health(_request):
        return JSONResponse({
            "ok": True,
            "server": "koss-mcp-http",
            "transport": "streamable-http",
            "endpoint": PATH,
            "tools": ["koss_search", "koss_write", "koss_get", "koss_context"],
        })

    app.add_route("/health", health, methods=["GET"])
    return app


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(build_app(), host=HOST, port=PORT,
                log_level=os.getenv("KOSS_LOG_LEVEL", "info"))
