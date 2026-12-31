"""UI-facing constellation graph and indexed-file listing for KOSS-Lite.

Merges three sources from the shared SQLite database:
- ingested desktop knowledge (ing_entities / ing_edges)
- the original demo graph (nodes / edges)
- active agent memories (memories), linked to their project nodes

No auth: these are read-only endpoints for the local web UI, at the same
trust level as /api/graph and /api/memories.
"""
from __future__ import annotations

import io
import json
import os
import sqlite3
import tarfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel


class AgentIn(BaseModel):
    name: str
    role: str = "agent"
    notes: str = ""


class TaskGitIn(BaseModel):
    repo: str = ""
    branch: str = ""
    worktree: str = ""
    status: Optional[str] = None


def _ensure_task_columns(conn: sqlite3.Connection) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
    if not cols:
        return
    for col in ("repo", "branch", "worktree"):
        if col not in cols:
            conn.execute(f"ALTER TABLE tasks ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
    conn.commit()


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=20000")
    return conn


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def create_constellation_router(db_path: Optional[str] = None) -> APIRouter:
    db = db_path or os.environ.get("KOSS_DB", "/data/koss.db")
    router = APIRouter(prefix="/api", tags=["constellation"])

    @router.get("/constellation")
    def constellation(limit: int = Query(default=800, ge=1, le=5000)) -> dict:
        conn = _connect(db)
        try:
            nodes: dict[str, dict] = {}
            edges: dict[tuple[str, str, str], dict] = {}

            def add_node(nid: str, label: str, type_: str, group: str,
                         description: str = "", meta: dict | None = None) -> None:
                if nid in nodes:
                    return
                nodes[nid] = {
                    "id": nid,
                    "label": label or nid,
                    "type": type_ or "file",
                    "group": group,
                    "description": description or "",
                    "meta": meta or {},
                    "degree": 0,
                }

            def add_edge(source: str, target: str, relation: str) -> None:
                if source == target or source not in nodes or target not in nodes:
                    return
                edges[(source, target, relation)] = {
                    "source": source, "target": target, "relation": relation,
                }

            # 1. Ingested desktop knowledge
            if _has_table(conn, "ing_entities"):
                for r in conn.execute(
                    "SELECT key, type, name, meta FROM ing_entities LIMIT ?", (limit,)
                ).fetchall():
                    try:
                        meta = json.loads(r["meta"] or "{}")
                    except Exception:  # noqa: BLE001
                        meta = {}
                    ntype = r["type"] or "file"
                    if ntype in ("project", "source"):
                        label = r["name"]
                        if ntype == "project":
                            desc = "Project in the knowledge index"
                            if meta.get("root"):
                                desc += f" · {meta['root']}"
                        else:
                            desc = "Knowledge source folder"
                    else:
                        label = r["name"].rsplit("/", 1)[-1]
                        desc = meta.get("abs_path") or meta.get("path") or r["name"]
                    add_node(r["key"], label, ntype, "knowledge", desc, meta)
            if _has_table(conn, "ing_edges"):
                for r in conn.execute("SELECT src, dst, relation FROM ing_edges").fetchall():
                    add_edge(r["src"], r["dst"], r["relation"])

            # 2. Original demo/system graph
            if _has_table(conn, "nodes"):
                for r in conn.execute("SELECT id, label, kind, description FROM nodes").fetchall():
                    add_node(r["id"], r["label"], r["kind"] or "concept", "system",
                             r["description"] or "", {"source": "system"})
            if _has_table(conn, "edges"):
                for r in conn.execute("SELECT source, target, relation FROM edges").fetchall():
                    add_edge(r["source"], r["target"], r["relation"])

            # 3. Active agent memories, attached to their project
            memory_count = 0
            if _has_table(conn, "memories"):
                rows = conn.execute(
                    """SELECT id, summary, content, project, category, author, created_at
                       FROM memories WHERE status='active'
                       ORDER BY updated_at DESC LIMIT 120"""
                ).fetchall()
                memory_count = len(rows)
                for r in rows:
                    nid = f"memory:{r['id']}"
                    text = (r["summary"] or r["content"] or "memory").strip()
                    label = text.splitlines()[0][:42]
                    add_node(nid, label, "memory", "memory", (r["content"] or "")[:320], {
                        "category": r["category"], "project": r["project"],
                        "author": r["author"], "created_at": r["created_at"],
                    })
                    pkey = f"project:{r['project']}"
                    if pkey in nodes:
                        add_edge(nid, pkey, "ABOUT")
                    elif "koss" in nodes:
                        add_edge(nid, "koss", "ABOUT")

            # 4. Indexed projects hang off the KOSS hub node
            if "koss" in nodes:
                for key, n in list(nodes.items()):
                    if n["type"] == "project" and n["group"] == "knowledge":
                        add_edge("koss", key, "INDEXES")

            for e in edges.values():
                nodes[e["source"]]["degree"] += 1
                nodes[e["target"]]["degree"] += 1

            node_list = sorted(nodes.values(), key=lambda n: (-n["degree"], n["label"]))
            edge_list = list(edges.values())

            def count(sql: str) -> int:
                return conn.execute(sql).fetchone()[0]

            stats = {
                "entities": len(node_list),
                "connections": len(edge_list),
                "files": count("SELECT COUNT(*) FROM ing_files WHERE status='active'") if _has_table(conn, "ing_files") else 0,
                "projects": sum(1 for n in node_list if n["type"] == "project" and n["group"] == "knowledge"),
                "memories": count("SELECT COUNT(*) FROM memories WHERE status='active'") if _has_table(conn, "memories") else memory_count,
                "agents": count("SELECT COUNT(*) FROM agent_registry") if _has_table(conn, "agent_registry") else 0,
            }
            type_counts: dict[str, int] = {}
            for n in node_list:
                type_counts[n["type"]] = type_counts.get(n["type"], 0) + 1
            types = [{"type": k, "count": v} for k, v in sorted(type_counts.items(), key=lambda kv: (-kv[1], kv[0]))]
            return {"nodes": node_list, "edges": edge_list, "stats": stats, "types": types}
        finally:
            conn.close()

    @router.get("/knowledge/files")
    def knowledge_files(
        q: str = "",
        project: Optional[str] = None,
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict:
        conn = _connect(db)
        try:
            if not _has_table(conn, "ing_files"):
                return {"files": []}
            sql = """SELECT root, path, project, node_type, language, size, updated_at
                     FROM ing_files WHERE status='active'"""
            params: list = []
            if project:
                sql += " AND project=?"
                params.append(project)
            if q.strip():
                like = f"%{q.strip().lower()}%"
                sql += " AND (lower(path) LIKE ? OR lower(coalesce(project,'')) LIKE ? OR lower(content) LIKE ?)"
                params += [like, like, like]
            sql += " ORDER BY updated_at DESC, project, path LIMIT ?"
            params.append(limit)
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
            return {"files": rows}
        finally:
            conn.close()

    @router.post("/agents")
    def add_agent(agent: AgentIn) -> dict:
        name = (agent.name or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="name is required")
        if len(name) > 80:
            raise HTTPException(status_code=400, detail="name too long")
        role = (agent.role or "agent").strip()[:40] or "agent"
        notes = (agent.notes or "")[:500]
        conn = _connect(db)
        try:
            if not _has_table(conn, "agent_registry"):
                raise HTTPException(status_code=503, detail="agent_registry table missing")
            stamp = datetime.now(timezone.utc).isoformat()
            conn.execute(
                """INSERT INTO agent_registry(name, role, last_seen, notes) VALUES(?,?,?,?)
                   ON CONFLICT(name) DO UPDATE SET role=excluded.role, notes=excluded.notes,
                   last_seen=excluded.last_seen""",
                (name, role, stamp, notes),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM agent_registry WHERE name=?", (name,)).fetchone()
            return dict(row)
        finally:
            conn.close()

    @router.patch("/tasks/{task_id}/git")
    def set_task_git(task_id: int, data: TaskGitIn) -> dict:
        conn = _connect(db)
        try:
            _ensure_task_columns(conn)
            row = conn.execute("SELECT id FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Task not found")
            conn.execute(
                "UPDATE tasks SET repo=?, branch=?, worktree=? WHERE id=?",
                ((data.repo or "")[:500], (data.branch or "")[:200], (data.worktree or "")[:500], task_id),
            )
            if data.status in ("backlog", "doing", "review", "done"):
                conn.execute("UPDATE tasks SET status=? WHERE id=?", (data.status, task_id))
            conn.commit()
            return dict(conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())
        finally:
            conn.close()

    @router.get("/desktop/connector.tar.gz")
    def desktop_connector():
        folder = Path(__file__).resolve().parent / "desktop_connector"
        if not folder.is_dir():
            raise HTTPException(status_code=404, detail="desktop connector package not found")
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for path in sorted(folder.iterdir()):
                if path.is_file():
                    info = tf.gettarinfo(str(path), arcname=f"koss-connector/{path.name}")
                    with open(path, "rb") as fh:
                        tf.addfile(info, fh)
        buf.seek(0)
        return StreamingResponse(
            buf,
            media_type="application/gzip",
            headers={"Content-Disposition": 'attachment; filename="koss-connector.tar.gz"'},
        )

    return router
