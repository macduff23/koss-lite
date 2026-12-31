"""KOSS-Lite ingestion API.

Server-side contract for the KOSS desktop connector (koss-connector).

Mount into the existing KOSS FastAPI app:

    from ingestion import create_ingestion_router
    app.include_router(create_ingestion_router())

Environment:
    KOSS_DB                SQLite database path (default /data/koss.db)
    KOSS_CONNECTOR_TOKEN   shared token for the desktop connector (required)

Auth for connector endpoints:
    X-Koss-Token: <token>
    or Authorization: Bearer <token>

All tables are prefixed ``ing_`` so they can share the KOSS SQLite file.
"""
from __future__ import annotations

import hmac
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field

SCHEMA = """
CREATE TABLE IF NOT EXISTS ing_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    root TEXT NOT NULL,
    path TEXT NOT NULL,
    abs_path TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'file',
    sha256 TEXT,
    size INTEGER NOT NULL DEFAULT 0,
    mtime REAL,
    language TEXT,
    project TEXT,
    node_type TEXT,
    content TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    first_seen TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(root, path)
);
CREATE INDEX IF NOT EXISTS idx_ing_files_project ON ing_files(project);
CREATE INDEX IF NOT EXISTS idx_ing_files_status ON ing_files(status);

CREATE TABLE IF NOT EXISTS ing_entities (
    key TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    name TEXT NOT NULL,
    meta TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ing_edges (
    src TEXT NOT NULL,
    dst TEXT NOT NULL,
    relation TEXT NOT NULL,
    origin TEXT NOT NULL DEFAULT 'rule',
    created_at TEXT NOT NULL,
    PRIMARY KEY (src, dst, relation)
);

CREATE TABLE IF NOT EXISTS ing_connectors (
    id TEXT PRIMARY KEY,
    host TEXT,
    last_seen TEXT,
    items INTEGER NOT NULL DEFAULT 0
);

CREATE VIRTUAL TABLE IF NOT EXISTS ing_files_fts USING fts5(
    path,
    content,
    project,
    content='ing_files',
    content_rowid='id',
    tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS ing_files_ai AFTER INSERT ON ing_files BEGIN
    INSERT INTO ing_files_fts(rowid, path, content, project)
    VALUES (new.id, new.path, new.content, new.project);
END;

CREATE TRIGGER IF NOT EXISTS ing_files_ad AFTER DELETE ON ing_files BEGIN
    INSERT INTO ing_files_fts(ing_files_fts, rowid, path, content, project)
    VALUES ('delete', old.id, old.path, old.content, old.project);
END;

CREATE TRIGGER IF NOT EXISTS ing_files_au AFTER UPDATE ON ing_files BEGIN
    INSERT INTO ing_files_fts(ing_files_fts, rowid, path, content, project)
    VALUES ('delete', old.id, old.path, old.content, old.project);
    INSERT INTO ing_files_fts(rowid, path, content, project)
    VALUES (new.id, new.path, new.content, new.project);
END;
"""

DOC_EXT = {".md", ".markdown", ".txt", ".rst", ".adoc", ".pdf", ".docx"}
SCRIPT_EXT = {".sh", ".bash", ".zsh", ".fish"}
CONFIG_EXT = {".yaml", ".yml", ".json", ".toml", ".ini", ".cfg", ".conf", ".service", ".env"}
CODE_EXT = {".py", ".go", ".js", ".ts", ".tsx", ".jsx", ".rs", ".c", ".h", ".cpp", ".hpp",
            ".java", ".rb", ".php", ".html", ".css", ".scss", ".sql", ".xml", ".nix", ".tf", ".hcl"}
LANGUAGE_BY_EXT = {
    ".md": "markdown", ".markdown": "markdown", ".txt": "text", ".rst": "rst",
    ".yaml": "yaml", ".yml": "yaml", ".json": "json", ".toml": "toml",
    ".ini": "ini", ".cfg": "ini", ".conf": "ini", ".service": "ini",
    ".py": "python", ".go": "go", ".js": "javascript", ".ts": "typescript",
    ".tsx": "typescript", ".jsx": "javascript", ".rs": "rust", ".c": "c", ".h": "c",
    ".cpp": "cpp", ".hpp": "cpp", ".java": "java", ".rb": "ruby", ".php": "php",
    ".sh": "shell", ".bash": "shell", ".zsh": "shell", ".fish": "shell",
    ".sql": "sql", ".html": "html", ".css": "css", ".xml": "xml",
}
PROJECT_ROOT_NAMES = {"projects", "repos", "src", "code"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db(db_path: str) -> None:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = _connect(db_path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


# --------------------------------------------------------------------------
# Request models
# --------------------------------------------------------------------------

class ChangeItem(BaseModel):
    root: str
    path: str
    action: str = "upsert"  # upsert | delete
    kind: str = "file"
    sha256: Optional[str] = None
    size: int = 0
    mtime: Optional[float] = None
    language: Optional[str] = None
    text: Optional[str] = None


class BatchRequest(BaseModel):
    connector_id: str = "unknown"
    host: str = ""
    items: list[ChangeItem] = Field(default_factory=list)


# --------------------------------------------------------------------------
# Deterministic graph rules
# --------------------------------------------------------------------------

def _norm_root(root: str) -> str:
    r = (root or "").replace("\\", "/").strip()
    if not r.startswith("/"):
        raise ValueError("root must be an absolute path")
    parts = [s for s in r.split("/") if s]
    if any(s == ".." for s in parts):
        raise ValueError("root must not contain '..'")
    return "/" + "/".join(parts)


def _norm_rel(path: str) -> str:
    p = (path or "").replace("\\", "/").strip()
    while p.startswith("./"):
        p = p[2:]
    p = p.lstrip("/")
    parts = [s for s in p.split("/") if s not in ("", ".")]
    if not parts:
        raise ValueError("path is empty")
    if any(s == ".." for s in parts):
        raise ValueError("path must not contain '..'")
    return "/".join(parts)


def _node_type(path: str) -> str:
    name = path.rsplit("/", 1)[-1].lower()
    if name.startswith("compose.") or name.startswith("docker-compose."):
        return "configuration"
    ext = os.path.splitext(name)[1]
    if ext in DOC_EXT:
        return "document"
    if ext in SCRIPT_EXT:
        return "script"
    if ext in CONFIG_EXT:
        return "configuration"
    if ext in CODE_EXT:
        return "code"
    return "file"


def _language(path: str, given: Optional[str] = None) -> Optional[str]:
    if given:
        return given
    name = path.rsplit("/", 1)[-1].lower()
    if name in ("dockerfile", "makefile"):
        return name
    return LANGUAGE_BY_EXT.get(os.path.splitext(name)[1])


def _infer_project(root: str, path: str) -> Optional[str]:
    segs = [s for s in path.split("/") if s]
    base = os.path.basename(root.rstrip("/")).lower()
    if root.startswith("/git/"):
        # Git source roots look like /git/<server>/<repo>
        name = os.path.basename(root.rstrip("/"))
        if name.endswith(".git"):
            name = name[:-4]
        return name or "repository"
    if len(segs) > 1 and base in PROJECT_ROOT_NAMES:
        return segs[0]
    return None


def _edge(conn: sqlite3.Connection, src: str, dst: str, relation: str, now: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO ing_edges(src, dst, relation, origin, created_at) VALUES(?,?,?,?,?)",
        (src, dst, relation, "rule", now),
    )


def _ensure_project(conn: sqlite3.Connection, project: str, now: str) -> None:
    key = f"project:{project}"
    row = conn.execute("SELECT 1 FROM ing_entities WHERE key=?", (key,)).fetchone()
    if row:
        return
    conn.execute(
        "INSERT INTO ing_entities(key, type, name, meta, updated_at) VALUES(?,?,?,?,?)",
        (key, "project", project, json.dumps({}), now),
    )
    _link_existing_scripts(conn, project, now)


def _link_existing_scripts(conn: sqlite3.Connection, project: str, now: str) -> None:
    slug = project.lower()
    if len(slug) < 3:
        return
    rows = conn.execute(
        "SELECT root, path, content FROM ing_files WHERE status='active' AND node_type='script'"
    ).fetchall()
    for r in rows:
        hay = (r["path"] + "\n" + (r["content"] or "")).lower()
        if slug in hay:
            _edge(conn, f"project:{project}", f"file:{r['root']}:{r['path']}", "DEPLOYED_BY", now)


def _link_script(conn: sqlite3.Connection, root: str, path: str, content: str, now: str) -> None:
    hay = (path + "\n" + (content or "")).lower()
    projects = conn.execute("SELECT name FROM ing_entities WHERE type='project'").fetchall()
    for p in projects:
        slug = p["name"].lower()
        if len(slug) >= 3 and slug in hay:
            _edge(conn, f"project:{p['name']}", f"file:{root}:{path}", "DEPLOYED_BY", now)


def _ensure_root(conn: sqlite3.Connection, root: str, now: str) -> str:
    rkey = f"root:{root}"
    rname = os.path.basename(root.rstrip("/")) or root
    conn.execute(
        """INSERT INTO ing_entities(key, type, name, meta, updated_at) VALUES(?,?,?,?,?)
           ON CONFLICT(key) DO UPDATE SET name=excluded.name, updated_at=excluded.updated_at""",
        (rkey, "source", rname, json.dumps({"root": root}), now),
    )
    return rkey


def _folder_key(root: str, rel_dir: str) -> str:
    return f"folder:{root}:{rel_dir}"


def _folder_keys_for(root: str, path: str, project: Optional[str]) -> list[str]:
    parts = [s for s in path.split("/") if s]
    dirs = parts[:-1]
    start = 1 if (project and dirs and dirs[0] == project) else 0
    return [_folder_key(root, "/".join(dirs[:i + 1])) for i in range(start, len(dirs))]


def _ensure_file_hierarchy(conn: sqlite3.Connection, root: str, path: str,
                           project: Optional[str], file_key: str, now: str) -> None:
    parts = [s for s in path.split("/") if s]
    dirs = parts[:-1]
    start = 1 if (project and dirs and dirs[0] == project) else 0
    parent = f"project:{project}" if project else f"root:{root}"
    for i in range(start, len(dirs)):
        rel_dir = "/".join(dirs[:i + 1])
        fk = _folder_key(root, rel_dir)
        row = conn.execute("SELECT 1 FROM ing_entities WHERE key=?", (fk,)).fetchone()
        if not row:
            meta = json.dumps({"root": root, "path": rel_dir})
            conn.execute(
                "INSERT INTO ing_entities(key, type, name, meta, updated_at) VALUES(?,?,?,?,?)",
                (fk, "folder", dirs[i], meta, now),
            )
        _edge(conn, parent, fk, "CONTAINS", now)
        parent = fk
    _edge(conn, parent, file_key, "CONTAINS", now)


def _cleanup_empty_folders(conn: sqlite3.Connection, keys: list[str]) -> None:
    for fk in reversed(keys):
        children = conn.execute("SELECT COUNT(*) FROM ing_edges WHERE src=?", (fk,)).fetchone()[0]
        if children == 0:
            conn.execute("DELETE FROM ing_edges WHERE src=? OR dst=?", (fk, fk))
            conn.execute("DELETE FROM ing_entities WHERE key=?", (fk,))


def _apply_upsert(conn: sqlite3.Connection, root: str, path: str, item: ChangeItem, now: str) -> str:
    project = _infer_project(root, path)
    ntype = _node_type(path)
    language = _language(path, item.language)
    content = item.text or ""
    file_key = f"file:{root}:{path}"
    existing = conn.execute(
        "SELECT id, sha256, status FROM ing_files WHERE root=? AND path=?", (root, path)
    ).fetchone()
    if existing and existing["status"] == "active" and item.sha256 and existing["sha256"] == item.sha256:
        conn.execute(
            "UPDATE ing_files SET mtime=?, size=? WHERE id=?",
            (item.mtime, item.size, existing["id"]),
        )
        if project:
            _ensure_project(conn, project, now)
        else:
            _ensure_root(conn, root, now)
        _ensure_file_hierarchy(conn, root, path, project, file_key, now)
        return "unchanged"

    abs_path = root.rstrip("/") + "/" + path
    if existing:
        conn.execute(
            """UPDATE ing_files SET kind=?, sha256=?, size=?, mtime=?, language=?, project=?,
                   node_type=?, content=?, status='active', updated_at=? WHERE id=?""",
            (item.kind, item.sha256, item.size, item.mtime, language, project,
             ntype, content, now, existing["id"]),
        )
    else:
        conn.execute(
            """INSERT INTO ing_files(root, path, abs_path, kind, sha256, size, mtime,
                   language, project, node_type, content, status, first_seen, updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,'active',?,?)""",
            (root, path, abs_path, item.kind, item.sha256, item.size, item.mtime,
             language, project, ntype, content, now, now),
        )

    meta = json.dumps({
        "root": root, "path": path, "abs_path": abs_path, "language": language,
        "project": project, "node_type": ntype, "size": item.size, "sha256": item.sha256,
    })
    conn.execute(
        """INSERT INTO ing_entities(key, type, name, meta, updated_at) VALUES(?,?,?,?,?)
           ON CONFLICT(key) DO UPDATE SET type=excluded.type, name=excluded.name,
           meta=excluded.meta, updated_at=excluded.updated_at""",
        (file_key, ntype, path, meta, now),
    )
    conn.execute("DELETE FROM ing_edges WHERE src=? OR dst=?", (file_key, file_key))

    if project:
        pkey = f"project:{project}"
        _ensure_project(conn, project, now)
        name_l = path.rsplit("/", 1)[-1].lower()
        if name_l.startswith("compose.") or name_l.startswith("docker-compose."):
            _edge(conn, pkey, file_key, "CONFIGURED_BY", now)
        if name_l.startswith("readme"):
            _edge(conn, pkey, file_key, "DOCUMENTED_BY", now)
    else:
        _ensure_root(conn, root, now)
    _ensure_file_hierarchy(conn, root, path, project, file_key, now)

    if ntype == "script":
        _link_script(conn, root, path, content, now)
    return "applied"


def _apply_delete(conn: sqlite3.Connection, root: str, path: str, now: str) -> str:
    row = conn.execute(
        "SELECT id, project FROM ing_files WHERE root=? AND path=?", (root, path)
    ).fetchone()
    if not row:
        return "ignored"
    conn.execute(
        "UPDATE ing_files SET status='deleted', content='', updated_at=? WHERE id=?",
        (now, row["id"]),
    )
    file_key = f"file:{root}:{path}"
    conn.execute("DELETE FROM ing_edges WHERE src=? OR dst=?", (file_key, file_key))
    conn.execute("DELETE FROM ing_entities WHERE key=?", (file_key,))
    _cleanup_empty_folders(conn, _folder_keys_for(root, path, row["project"]))
    if row["project"]:
        remaining = conn.execute(
            "SELECT COUNT(*) FROM ing_files WHERE project=? AND status='active'", (row["project"],)
        ).fetchone()[0]
        if remaining == 0:
            pkey = f"project:{row['project']}"
            conn.execute("DELETE FROM ing_edges WHERE src=? OR dst=?", (pkey, pkey))
            conn.execute("DELETE FROM ing_entities WHERE key=?", (pkey,))
    return "deleted"


# --------------------------------------------------------------------------
# Router factory
# --------------------------------------------------------------------------

def create_ingestion_router(db_path: Optional[str] = None, token: Optional[str] = None) -> APIRouter:
    db = db_path or os.environ.get("KOSS_DB", "/data/koss.db")
    fixed_token = token
    init_db(db)

    def auth(
        x_koss_token: Optional[str] = Header(default=None, alias="X-Koss-Token"),
        authorization: Optional[str] = Header(default=None),
    ) -> None:
        expected = fixed_token or os.environ.get("KOSS_CONNECTOR_TOKEN", "")
        if not expected:
            raise HTTPException(status_code=503, detail="connector token not configured")
        supplied = x_koss_token
        if not supplied and authorization and authorization.lower().startswith("bearer "):
            supplied = authorization[7:].strip()
        if not supplied or not hmac.compare_digest(supplied, expected):
            raise HTTPException(status_code=401, detail="invalid connector token")

    router = APIRouter(prefix="/api/ingest", tags=["ingest"])

    @router.get("/health")
    def health() -> dict:
        return {
            "ok": True,
            "service": "koss-ingest",
            "auth_configured": bool(fixed_token or os.environ.get("KOSS_CONNECTOR_TOKEN", "")),
        }

    @router.post("/batch")
    def batch(req: BatchRequest, _: None = Depends(auth)) -> dict:
        if len(req.items) > 1000:
            raise HTTPException(status_code=413, detail="too many items in one batch (max 1000)")
        now = _now()
        conn = _connect(db)
        try:
            results = []
            ent_before = conn.execute("SELECT COUNT(*) FROM ing_entities").fetchone()[0]
            edge_before = conn.execute("SELECT COUNT(*) FROM ing_edges").fetchone()[0]
            for idx, item in enumerate(req.items):
                try:
                    if item.action not in ("upsert", "delete"):
                        raise ValueError("action must be 'upsert' or 'delete'")
                    root = _norm_root(item.root)
                    path = _norm_rel(item.path)
                    if item.action == "delete":
                        result = _apply_delete(conn, root, path, now)
                    else:
                        result = _apply_upsert(conn, root, path, item, now)
                    results.append({"index": idx, "path": path, "result": result})
                except Exception as exc:  # noqa: BLE001 - per-item isolation
                    results.append({"index": idx, "path": str(getattr(item, "path", "")),
                                    "result": "error", "error": str(exc)})
            conn.execute(
                """INSERT INTO ing_connectors(id, host, last_seen, items) VALUES(?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET host=excluded.host, last_seen=excluded.last_seen,
                   items=ing_connectors.items + excluded.items""",
                (req.connector_id, req.host, now, len(req.items)),
            )
            conn.commit()
            ent_after = conn.execute("SELECT COUNT(*) FROM ing_entities").fetchone()[0]
            edge_after = conn.execute("SELECT COUNT(*) FROM ing_edges").fetchone()[0]
        finally:
            conn.close()
        applied = sum(1 for r in results if r["result"] in ("applied", "deleted"))
        errors = sum(1 for r in results if r["result"] == "error")
        return {
            "accepted": len(req.items),
            "applied": applied,
            "errors": errors,
            "results": results,
            "graph": {
                "entities_added": ent_after - ent_before,
                "edges_added": edge_after - edge_before,
            },
        }

    @router.get("/search")
    def search(
        q: str = Query(min_length=1),
        project: Optional[str] = None,
        limit: int = Query(default=10, ge=1, le=50),
        _: None = Depends(auth),
    ) -> dict:
        tokens = re.findall(r"[A-Za-z0-9_]+", q)[:10]
        if not tokens:
            return {"query": q, "results": []}
        match = " AND ".join(f'"{t}"*' for t in tokens)
        sql = """
            SELECT f.root, f.path, f.project, f.node_type, f.language, f.size,
                   snippet(ing_files_fts, 1, '[', ']', '...', 12) AS snippet,
                   bm25(ing_files_fts, 5.0, 1.0, 2.0) AS score
            FROM ing_files_fts
            JOIN ing_files f ON f.id = ing_files_fts.rowid
            WHERE ing_files_fts MATCH ? AND f.status = 'active'
        """
        params: list = [match]
        if project:
            sql += " AND f.project = ?"
            params.append(project)
        sql += " ORDER BY score LIMIT ?"
        params.append(limit)
        conn = _connect(db)
        try:
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()
        return {"query": q, "results": rows}

    @router.get("/projects")
    def projects(_: None = Depends(auth)) -> dict:
        conn = _connect(db)
        try:
            rows = conn.execute(
                """SELECT project, COUNT(*) AS files, MAX(updated_at) AS updated_at
                   FROM ing_files WHERE status='active' AND project IS NOT NULL
                   GROUP BY project ORDER BY project"""
            ).fetchall()
            types: dict[str, dict[str, int]] = {}
            for r in conn.execute(
                """SELECT project, node_type, COUNT(*) AS n FROM ing_files
                   WHERE status='active' AND project IS NOT NULL
                   GROUP BY project, node_type"""
            ).fetchall():
                types.setdefault(r["project"], {})[r["node_type"]] = r["n"]
            out = [
                {"project": r["project"], "files": r["files"],
                 "types": types.get(r["project"], {}), "updated_at": r["updated_at"]}
                for r in rows
            ]
        finally:
            conn.close()
        return {"projects": out}

    @router.get("/project/{name}")
    def project_detail(name: str, _: None = Depends(auth)) -> dict:
        conn = _connect(db)
        try:
            pkey = f"project:{name}"
            ent = conn.execute("SELECT * FROM ing_entities WHERE key=?", (pkey,)).fetchone()
            file_rows = conn.execute(
                """SELECT root, path, node_type, language, size, sha256, updated_at
                   FROM ing_files WHERE project=? AND status='active' ORDER BY path""",
                (name,),
            ).fetchall()
            if ent is None and not file_rows:
                raise HTTPException(status_code=404, detail="project not found")
            keys = [pkey] + [f"file:{r['root']}:{r['path']}" for r in file_rows]
            marks = ",".join("?" for _ in keys)
            edges = [
                dict(r) for r in conn.execute(
                    f"SELECT src, dst, relation, origin FROM ing_edges WHERE src IN ({marks}) OR dst IN ({marks})",
                    keys + keys,
                ).fetchall()
            ]
        finally:
            conn.close()
        return {
            "project": name,
            "entity": {"key": ent["key"], "type": ent["type"], "name": ent["name"]} if ent else None,
            "files": [
                {"path": r["path"], "node_type": r["node_type"], "language": r["language"],
                 "size": r["size"], "sha256": r["sha256"], "updated_at": r["updated_at"]}
                for r in file_rows
            ],
            "edges": edges,
        }

    @router.get("/graph")
    def graph(limit: int = Query(default=5000, ge=1, le=20000), _: None = Depends(auth)) -> dict:
        conn = _connect(db)
        try:
            ent_rows = conn.execute(
                "SELECT key, type, name FROM ing_entities ORDER BY type, name LIMIT ?", (limit,)
            ).fetchall()
            keys = [r["key"] for r in ent_rows]
            nodes = [
                {"data": {"id": r["key"], "label": r["name"], "type": r["type"]}}
                for r in ent_rows
            ]
            edges = []
            if keys:
                # Only edges between entities that are in the returned node set.
                edge_rows = conn.execute(
                    "SELECT src, dst, relation FROM ing_edges ORDER BY relation"
                ).fetchall()
                keyset = set(keys)
                for r in edge_rows:
                    if r["src"] in keyset and r["dst"] in keyset:
                        edges.append({"data": {
                            "id": f"{r['src']}|{r['relation']}|{r['dst']}",
                            "source": r["src"], "target": r["dst"],
                            "label": r["relation"],
                        }})
        finally:
            conn.close()
        return {
            "elements": {"nodes": nodes, "edges": edges},
            "nodes": nodes,
            "edges": edges,
        }

    @router.get("/stats")
    def stats(_: None = Depends(auth)) -> dict:
        conn = _connect(db)
        try:
            active = conn.execute("SELECT COUNT(*) FROM ing_files WHERE status='active'").fetchone()[0]
            deleted = conn.execute("SELECT COUNT(*) FROM ing_files WHERE status='deleted'").fetchone()[0]
            entities = conn.execute("SELECT COUNT(*) FROM ing_entities").fetchone()[0]
            edges = conn.execute("SELECT COUNT(*) FROM ing_edges").fetchone()[0]
            connectors = [dict(r) for r in conn.execute(
                "SELECT id, host, last_seen, items FROM ing_connectors ORDER BY id"
            ).fetchall()]
        finally:
            conn.close()
        return {
            "files_active": active, "files_deleted": deleted,
            "entities": entities, "edges": edges, "connectors": connectors,
        }

    return router
