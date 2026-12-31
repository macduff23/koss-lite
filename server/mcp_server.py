"""KOSS MCP server. Run over stdio through docker compose exec.

Tools:
- Shared memory: memory_search, memory_save, memory_recall, memory_get_project,
  memory_get_decisions, memory_save_session, memory_link
- Unified KOSS glue: koss_context, koss_search, koss_write, koss_get, koss_list

Every MCP memory write is tagged with agent:, project: and timestamp: so
koss_context can filter noisy graphs down to what is relevant.
"""
import os, re, sqlite3, uuid
from datetime import datetime, timezone
from pathlib import Path
from mcp.server.fastmcp import FastMCP

DB = Path(os.getenv("KOSS_DB", "/data/koss.db"))
mcp = FastMCP("KOSS shared memory")

ALLOWED_CATEGORIES = {"working", "episodic", "semantic", "procedural", "project", "decision"}
SCOPED_PREFIXES = ("agent:", "project:", "timestamp:")


def stamp():
    return datetime.now(timezone.utc).isoformat()


def db():
    c = sqlite3.connect(DB, timeout=20)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c


def scoped_tags(tags, agent, project, ts):
    """Add agent:, project: and timestamp: tags; replace any old scoped tags."""
    kept = []
    for part in (tags or "").split(","):
        part = part.strip()
        if part and not part.startswith(SCOPED_PREFIXES):
            kept.append(part)
    kept += [f"agent:{agent}", f"project:{project}", f"timestamp:{ts}"]
    return ", ".join(kept)


def memory_out(r, full=False):
    r = dict(r)
    content = r.get("content") or ""
    title = (r.get("summary") or "").strip() or (content.splitlines()[0][:80] if content else "memory")
    out = {"kind": "memory", "id": r["id"], "title": title}
    if full:
        out.update({
            "content": content, "summary": r.get("summary") or "",
            "tags": r.get("tags") or "", "status": r.get("status") or "active",
            "created_at": r.get("created_at") or "",
        })
    else:
        out["snippet"] = content[:400]
    out.update({
        "category": r.get("category") or "", "project": r.get("project") or "",
        "author": r.get("author") or "", "updated_at": r.get("updated_at") or "",
    })
    return out


def search_memories(query="", project="", agent="", category="", limit=10):
    limit = max(1, min(int(limit), 50))
    base = "m.status='active'"
    params = []
    if project:
        base += " AND (m.project=? OR m.project='global')"
        params.append(project)
    if agent:
        base += " AND (m.author=? OR m.tags LIKE ?)"
        params += [agent, f"%agent:{agent}%"]
    if category:
        base += " AND m.category=?"
        params.append(category)
    with db() as c:
        rows = []
        if (query or "").strip():
            try:
                term = '"' + query.strip().replace('"', '""') + '"'
                rows = c.execute(
                    f"""SELECT m.* FROM memory_fts f JOIN memories m ON m.id=f.memory_id
                        WHERE memory_fts MATCH ? AND {base}
                        ORDER BY bm25(memory_fts), m.updated_at DESC LIMIT ?""",
                    [term] + params + [limit],
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
            if not rows:
                like = f"%{query.strip()}%"
                rows = c.execute(
                    f"""SELECT m.* FROM memories m WHERE {base}
                        AND (m.content LIKE ? OR m.summary LIKE ? OR m.tags LIKE ?)
                        ORDER BY m.updated_at DESC LIMIT ?""",
                    params + [like, like, like, limit],
                ).fetchall()
        else:
            rows = c.execute(
                f"SELECT m.* FROM memories m WHERE {base} ORDER BY m.updated_at DESC LIMIT ?",
                params + [limit],
            ).fetchall()
        return [dict(r) for r in rows]


def search_knowledge(query="", project="", limit=8):
    limit = max(1, min(int(limit), 50))
    tokens = re.findall(r"[A-Za-z0-9_]+", query or "")[:10]
    if not tokens:
        return []
    match = " AND ".join(f'"{t}"*' for t in tokens)
    sql = """SELECT f.root, f.path, f.project, f.node_type, f.language, f.size,
                    snippet(ing_files_fts, 1, '[', ']', '...', 12) AS snippet
             FROM ing_files_fts JOIN ing_files f ON f.id = ing_files_fts.rowid
             WHERE ing_files_fts MATCH ? AND f.status='active'"""
    params = [match]
    if project:
        sql += " AND f.project=?"
        params.append(project)
    sql += " ORDER BY bm25(ing_files_fts, 5.0, 1.0, 2.0) LIMIT ?"
    params.append(limit)
    with db() as c:
        try:
            rows = c.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return []
    return [{
        "kind": "file",
        "id": f"file:{r['root']}:{r['path']}",
        "title": r["path"].rsplit("/", 1)[-1],
        "path": r["path"],
        "root": r["root"],
        "project": r["project"] or "",
        "type": r["node_type"] or "file",
        "language": r["language"] or "",
        "size": r["size"] or 0,
        "snippet": r["snippet"] or "",
    } for r in rows]


@mcp.tool()
def memory_search(query: str, project: str = "global", category: str = "", limit: int = 10) -> list[dict]:
    """Search active shared memories. Global memories are included for every project."""
    return search_memories(query, project, "", category, limit)


@mcp.tool()
def memory_save(content: str, category: str = "semantic", project: str = "global",
                summary: str = "", tags: str = "", author: str = "agent",
                source: str = "mcp", confidence: float = 1.0) -> dict:
    """Save durable knowledge. Categories: working, episodic, semantic, procedural, project, decision.
    Adds agent:, project: and timestamp: tags automatically."""
    if category not in ALLOWED_CATEGORIES:
        return {"error": f"category must be one of {sorted(ALLOWED_CATEGORIES)}"}
    if not content.strip():
        return {"error": "content cannot be empty"}
    if len(content) > 50000:
        return {"error": "content exceeds 50000 characters"}
    mid, ts = str(uuid.uuid4()), stamp()
    agent = (author or "agent").strip()[:80] or "agent"
    tags = scoped_tags(tags, agent, project, ts)
    confidence = max(0.0, min(1.0, float(confidence)))
    with db() as c:
        c.execute("INSERT INTO memories VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (mid, content, summary, category, project, tags, source, agent, confidence, "active", ts, ts))
        c.execute("INSERT INTO memory_fts VALUES(?,?,?,?,?,?)", (mid, content, summary, tags, project, category))
        c.execute("INSERT INTO agent_registry(name,role,last_seen) VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET last_seen=excluded.last_seen",
                  (agent, "agent", ts))
    return {"id": mid, "saved": True, "category": category, "project": project, "tags": tags}


@mcp.tool()
def memory_recall(project: str, topic: str, limit: int = 10) -> list[dict]:
    """Retrieve relevant memories for a project and topic."""
    return memory_search(topic, project, "", limit)


@mcp.tool()
def memory_get_project(project: str) -> list[dict]:
    """Return active project and global memories for a project."""
    with db() as c:
        rows = c.execute("SELECT * FROM memories WHERE status='active' AND (project=? OR project='global') ORDER BY updated_at DESC LIMIT 100", (project,)).fetchall()
        return [dict(r) for r in rows]


@mcp.tool()
def memory_get_decisions(project: str) -> list[dict]:
    """Return recorded decisions for a project."""
    with db() as c:
        rows = c.execute("SELECT * FROM decisions WHERE project=? ORDER BY created_at DESC", (project,)).fetchall()
        return [dict(r) for r in rows]


@mcp.tool()
def memory_save_session(project: str, agent: str, summary: str) -> dict:
    """Save a completed agent session summary as episodic memory."""
    sid, ts = str(uuid.uuid4()), stamp()
    with db() as c:
        c.execute("INSERT INTO sessions VALUES(?,?,?,?,?,?)", (sid, project, agent, summary, ts, ts))
    saved = memory_save(summary, "episodic", project, f"Session summary: {agent}", author=agent, source="mcp_session")
    return {"session_id": sid, **saved}


@mcp.tool()
def memory_link(source_id: str, target_id: str, relation: str) -> dict:
    """Create a relationship between two existing memory records."""
    with db() as c:
        if not c.execute("SELECT 1 FROM memories WHERE id=?", (source_id,)).fetchone():
            return {"error": "source memory not found"}
        if not c.execute("SELECT 1 FROM memories WHERE id=?", (target_id,)).fetchone():
            return {"error": "target memory not found"}
        c.execute("CREATE TABLE IF NOT EXISTS memory_links(source_id TEXT,target_id TEXT,relation TEXT,created_at TEXT,PRIMARY KEY(source_id,target_id,relation))")
        c.execute("INSERT OR IGNORE INTO memory_links VALUES(?,?,?,?)", (source_id, target_id, relation, stamp()))
    return {"linked": True, "source": source_id, "target": target_id, "relation": relation}


@mcp.tool()
def koss_search(query: str, scope: str = "all", project: str = "", agent: str = "", limit: int = 8) -> dict:
    """Search shared memory and indexed files in one call.

    Args:
        query: Words to find.
        scope: "all", "memory" (shared memory only), or "knowledge" (indexed files only).
        project: Optional project filter, for example "koss-lite".
        agent: Optional agent filter for memories (matches author or agent: tag).
        limit: Maximum results per section (1-50).
    """
    scope = (scope or "all").strip().lower()
    if scope not in {"all", "memory", "knowledge"}:
        return {"error": "scope must be one of: all, memory, knowledge"}
    out = {"query": query, "scope": scope, "memories": [], "files": []}
    if scope in ("all", "memory"):
        out["memories"] = [memory_out(r) for r in search_memories(query, project, agent, "", limit)]
    if scope in ("all", "knowledge"):
        out["files"] = search_knowledge(query, project, limit)
    return out


@mcp.tool()
def koss_write(topic: str, body: str, project: str = "global", category: str = "semantic",
               agent: str = "agent", tags: str = "", source: str = "mcp",
               confidence: float = 1.0) -> dict:
    """Write a scoped memory note. Reuses the active note with the same topic in the same project and agent.

    Every write is tagged with agent:, project: and timestamp: tags. Categories:
    working, episodic, semantic, procedural, project, decision.
    """
    topic = (topic or "").strip()
    project = (project or "global").strip() or "global"
    agent = (agent or "agent").strip()[:80] or "agent"
    if not topic:
        return {"error": "topic cannot be empty"}
    if category not in ALLOWED_CATEGORIES:
        return {"error": f"category must be one of {sorted(ALLOWED_CATEGORIES)}"}
    if not body.strip():
        return {"error": "body cannot be empty"}
    if len(body) > 50000:
        return {"error": "body exceeds 50000 characters"}
    summary = topic[:1000]
    ts = stamp()
    tags = scoped_tags(tags, agent, project, ts)
    confidence = max(0.0, min(1.0, float(confidence)))
    with db() as c:
        row = c.execute(
            """SELECT id FROM memories WHERE status='active' AND project=? AND summary=? AND author=?
               ORDER BY updated_at DESC LIMIT 1""",
            (project, summary, agent),
        ).fetchone()
        if row:
            mid = row["id"]
            c.execute(
                """UPDATE memories SET content=?, category=?, tags=?, source=?, confidence=?, updated_at=?
                   WHERE id=?""",
                (body, category, tags, source, confidence, ts, mid),
            )
            c.execute("DELETE FROM memory_fts WHERE memory_id=?", (mid,))
            c.execute("INSERT INTO memory_fts VALUES(?,?,?,?,?,?)", (mid, body, summary, tags, project, category))
            updated = True
        else:
            mid = str(uuid.uuid4())
            c.execute("INSERT INTO memories VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                      (mid, body, summary, category, project, tags, source, agent, confidence, "active", ts, ts))
            c.execute("INSERT INTO memory_fts VALUES(?,?,?,?,?,?)", (mid, body, summary, tags, project, category))
            updated = False
        c.execute("INSERT INTO agent_registry(name,role,last_seen) VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET last_seen=excluded.last_seen",
                  (agent, "agent", ts))
    return {"id": mid, "saved": True, "updated": updated, "topic": summary,
            "project": project, "category": category, "agent": agent, "tags": tags}


@mcp.tool()
def koss_get(id: str) -> dict:
    """Get one record by id: a memory id (uuid or memory:<uuid>) or an indexed file id (file:<root>:<path>)."""
    rid = (id or "").strip()
    if not rid:
        return {"error": "id is required"}
    if rid.startswith("memory:"):
        rid = rid[len("memory:"):]
    if rid.startswith("file:"):
        rest = rid[len("file:"):]
        if ":" not in rest:
            return {"error": "file id must be file:<root>:<path>"}
        root, path = rest.split(":", 1)
        with db() as c:
            row = c.execute(
                """SELECT root, path, project, node_type, language, size, updated_at, content
                   FROM ing_files WHERE root=? AND path=? AND status='active'""",
                (root, path),
            ).fetchone()
        if not row:
            return {"error": "file not found in the index", "id": id}
        content = row["content"] or ""
        available = bool(content)
        total = len(content)
        truncated = total > 200000
        if truncated:
            content = content[:200000]
        return {
            "kind": "file", "id": f"file:{row['root']}:{row['path']}",
            "title": row["path"].rsplit("/", 1)[-1], "root": row["root"],
            "path": row["path"], "project": row["project"] or "",
            "type": row["node_type"] or "file", "language": row["language"] or "",
            "size": row["size"] or 0, "updated_at": row["updated_at"] or "",
            "available": available, "content": content, "total_chars": total,
            "truncated": truncated,
            "message": "" if available else "No text content is stored for this file.",
        }
    with db() as c:
        row = c.execute("SELECT * FROM memories WHERE id=?", (rid,)).fetchone()
    if not row:
        return {"error": "not found", "id": id}
    out = memory_out(row, full=True)
    out["source"] = row["source"] or ""
    out["confidence"] = row["confidence"]
    return out


@mcp.tool()
def koss_list(scope: str = "all", project: str = "", agent: str = "", limit: int = 50) -> dict:
    """List KOSS scopes: projects, files, memories, or all.

    Args:
        scope: "all", "projects", "files" (aliases: knowledge, project) or "memories" (alias: memory).
        project: Optional project filter.
        agent: Optional agent filter for memories.
        limit: Maximum items per list (1-500).
    """
    scope = (scope or "all").strip().lower()
    scope = {"knowledge": "files", "project": "projects", "memory": "memories"}.get(scope, scope)
    if scope not in {"all", "projects", "files", "memories"}:
        return {"error": "scope must be one of: all, projects, files, memories"}
    limit = max(1, min(int(limit), 500))
    out = {"scope": scope, "projects": [], "files": [], "memories": []}
    if scope in ("all", "projects"):
        with db() as c:
            try:
                rows = c.execute(
                    """SELECT project, COUNT(*) AS files, MAX(updated_at) AS updated_at
                       FROM ing_files WHERE status='active' AND project IS NOT NULL
                       GROUP BY project ORDER BY project"""
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
        out["projects"] = [dict(r) for r in rows]
    if scope in ("all", "files"):
        with db() as c:
            try:
                sql = """SELECT root, path, project, node_type, language, size, updated_at
                         FROM ing_files WHERE status='active'"""
                params = []
                if project:
                    sql += " AND project=?"
                    params.append(project)
                sql += " ORDER BY updated_at DESC, project, path LIMIT ?"
                params.append(limit)
                rows = c.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                rows = []
        out["files"] = [{
            "kind": "file", "id": f"file:{r['root']}:{r['path']}",
            "title": r["path"].rsplit("/", 1)[-1], "root": r["root"], "path": r["path"],
            "project": r["project"] or "", "type": r["node_type"] or "file",
            "language": r["language"] or "", "size": r["size"] or 0,
            "updated_at": r["updated_at"] or "",
        } for r in rows]
    if scope in ("all", "memories"):
        out["memories"] = [_memory_list_out(r) for r in search_memories("", project, agent, "", limit)]
    if scope != "all":
        keep = {"projects": "projects", "files": "files", "memories": "memories"}[scope]
        out = {"scope": scope, keep: out[keep]}
    return out


def _memory_list_out(r):
    r = dict(r)
    content = r.get("content") or ""
    return {
        "kind": "memory", "id": r["id"],
        "title": (r.get("summary") or "").strip() or (content.splitlines()[0][:80] if content else "memory"),
        "category": r.get("category") or "", "project": r.get("project") or "",
        "author": r.get("author") or "", "tags": r.get("tags") or "",
        "updated_at": r.get("updated_at") or "",
    }


@mcp.tool()
def koss_context(project: str, topic: str = "", agent: str = "", limit: int = 20) -> dict:
    """Load scoped project context: memories, decisions and indexed files.

    This is the main call for a builder agent starting a task. Global memories
    are always included. Pass topic to narrow memories and files to relevant
    items. Pass agent to focus on one agent's writes. Writes from koss_write
    carry agent:, project: and timestamp: tags.
    """
    project = (project or "").strip()
    if not project:
        return {"error": "project is required"}
    limit = max(1, min(int(limit), 100))
    filters = {"agent": agent or "", "tags": [f"project:{project}"] + ([f"agent:{agent}"] if agent else [])}
    mem = search_memories(topic, project, agent, "", limit)
    with db() as c:
        try:
            drows = c.execute(
                "SELECT * FROM decisions WHERE project=? ORDER BY created_at DESC LIMIT ?",
                (project, limit),
            ).fetchall()
        except sqlite3.OperationalError:
            drows = []
    if topic.strip():
        files = search_knowledge(topic, project, limit)
    else:
        with db() as c:
            try:
                frows = c.execute(
                    """SELECT root, path, node_type, language, size, updated_at
                       FROM ing_files WHERE status='active' AND project=?
                       ORDER BY updated_at DESC, path LIMIT ?""",
                    (project, min(limit, 50)),
                ).fetchall()
            except sqlite3.OperationalError:
                frows = []
        files = [{
            "kind": "file", "id": f"file:{r['root']}:{r['path']}",
            "title": r["path"].rsplit("/", 1)[-1], "root": r["root"], "path": r["path"],
            "project": project, "type": r["node_type"] or "file",
            "language": r["language"] or "", "size": r["size"] or 0,
            "updated_at": r["updated_at"] or "",
        } for r in frows]
    return {
        "project": project,
        "topic": topic,
        "filters": filters,
        "global_included": True,
        "memories": [memory_out(r) for r in mem],
        "decisions": [dict(r) for r in drows],
        "files": files,
    }


if __name__ == "__main__":
    mcp.run(transport="stdio")
