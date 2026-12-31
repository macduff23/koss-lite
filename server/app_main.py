import os, sqlite3, uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

DB = Path(os.getenv("KOSS_DB", "/data/koss.db"))
STATIC = Path(__file__).parent / "static"
app = FastAPI(title="KOSS-Lite API", version="0.2.0")
from app.ingestion import create_ingestion_router
app.include_router(create_ingestion_router())
from app.constellation import create_constellation_router
app.include_router(create_constellation_router())
from app.ask import create_ask_router
app.include_router(create_ask_router())
app.mount("/static", StaticFiles(directory=STATIC), name="static")

CATEGORIES = {"working", "episodic", "semantic", "procedural", "project", "decision"}
STATUSES = {"active", "archived", "superseded"}

def now():
    return datetime.now(timezone.utc).isoformat()

def connect():
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB, timeout=20)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA journal_mode=WAL")
    return c

def init():
    with connect() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS tasks (
          id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
          description TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'backlog',
          assignee TEXT NOT NULL DEFAULT 'Human', priority TEXT NOT NULL DEFAULT 'Normal',
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS nodes (
          id TEXT PRIMARY KEY, label TEXT NOT NULL, kind TEXT NOT NULL,
          description TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS edges (
          source TEXT NOT NULL, target TEXT NOT NULL, relation TEXT NOT NULL,
          PRIMARY KEY(source,target,relation)
        );
        CREATE TABLE IF NOT EXISTS memories (
          id TEXT PRIMARY KEY, content TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '',
          category TEXT NOT NULL, project TEXT NOT NULL DEFAULT 'global',
          tags TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'manual',
          author TEXT NOT NULL DEFAULT 'Human', confidence REAL NOT NULL DEFAULT 1.0,
          status TEXT NOT NULL DEFAULT 'active', created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
          memory_id UNINDEXED, content, summary, tags, project, category,
          tokenize='unicode61'
        );
        CREATE TABLE IF NOT EXISTS sessions (
          id TEXT PRIMARY KEY, project TEXT NOT NULL DEFAULT 'global',
          agent TEXT NOT NULL, summary TEXT NOT NULL, started_at TEXT NOT NULL,
          ended_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS decisions (
          id TEXT PRIMARY KEY, project TEXT NOT NULL DEFAULT 'global',
          title TEXT NOT NULL, decision TEXT NOT NULL, rationale TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL DEFAULT 'accepted', author TEXT NOT NULL DEFAULT 'Human',
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS agent_registry (
          name TEXT PRIMARY KEY, role TEXT NOT NULL DEFAULT 'agent',
          last_seen TEXT, notes TEXT NOT NULL DEFAULT ''
        );
        """)
        # Rebuild FTS entries if a prior run created records before indexing.
        for r in c.execute("SELECT id,content,summary,tags,project,category FROM memories WHERE id NOT IN (SELECT memory_id FROM memory_fts)").fetchall():
            c.execute("INSERT INTO memory_fts VALUES(?,?,?,?,?,?)", tuple(r))
        if c.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0:
            stamp = now()
            c.executemany("INSERT INTO tasks(title,description,status,assignee,priority,created_at) VALUES(?,?,?,?,?,?)", [
                ("Map approved project folders","Index repositories and documentation after source scopes are configured.","backlog","Human","High",stamp),
                ("Connect the first coding agent","Configure an MCP client to use the shared KOSS memory tools.","doing","Engineer","High",stamp),
                ("Define memory retention rules","Decide what should be curated, archived or superseded.","review","Reviewer","Normal",stamp),
            ])
        if c.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] == 0:
            nodes = [
              ("koss","KOSS-Lite","project","Knowledge Operations & Second Brain"),
              ("memory","Agent memory","memory","Shared persistent memory store"),
              ("mcp","MCP server","service","Memory tools for compatible agents"),
              ("kanban","Kanban","task","Human and agent work queue"),
              ("projects","Project repositories","source","Approved local development repositories"),
              ("litellm","LiteLLM","service","Optional model routing and inference gateway"),
            ]
            c.executemany("INSERT INTO nodes VALUES(?,?,?,?)", nodes)
            c.executemany("INSERT INTO edges VALUES(?,?,?)", [
              ("koss","memory","contains"),("koss","kanban","contains"),
              ("koss","mcp","exposes"),("koss","projects","indexes"),
              ("koss","litellm","integrates optionally"),("mcp","memory","reads and writes")
            ])

@app.on_event("startup")
def startup():
    init()

class TaskIn(BaseModel):
    title: str = Field(min_length=1, max_length=180)
    description: str = ""
    status: str = "backlog"
    assignee: str = "Human"
    priority: str = "Normal"

class StatusIn(BaseModel):
    status: str

class MemoryIn(BaseModel):
    content: str = Field(min_length=1, max_length=50000)
    summary: str = Field(default="", max_length=1000)
    category: str = "semantic"
    project: str = "global"
    tags: str = ""
    source: str = "manual"
    author: str = "Human"
    confidence: float = Field(default=1.0, ge=0, le=1)

class MemoryUpdate(BaseModel):
    content: Optional[str] = Field(default=None, min_length=1, max_length=50000)
    summary: Optional[str] = Field(default=None, max_length=1000)
    category: Optional[str] = None
    project: Optional[str] = None
    tags: Optional[str] = None
    status: Optional[str] = None

class SessionIn(BaseModel):
    project: str = "global"
    agent: str = "unknown"
    summary: str = Field(min_length=1, max_length=20000)

class DecisionIn(BaseModel):
    project: str = "global"
    title: str = Field(min_length=1, max_length=300)
    decision: str = Field(min_length=1, max_length=10000)
    rationale: str = ""
    author: str = "Human"

def memory_dict(r):
    d = dict(r)
    return d

def put_memory(data: MemoryIn):
    if data.category not in CATEGORIES:
        raise HTTPException(400, f"category must be one of {sorted(CATEGORIES)}")
    mid, stamp = str(uuid.uuid4()), now()
    with connect() as c:
        c.execute("INSERT INTO memories VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
          (mid,data.content,data.summary,data.category,data.project,data.tags,data.source,
           data.author,data.confidence,"active",stamp,stamp))
        c.execute("INSERT INTO memory_fts VALUES(?,?,?,?,?,?)",
          (mid,data.content,data.summary,data.tags,data.project,data.category))
        c.execute("INSERT INTO agent_registry(name,role,last_seen) VALUES(?,?,?) "
                  "ON CONFLICT(name) DO UPDATE SET last_seen=excluded.last_seen",
                  (data.author,"agent" if data.author != "Human" else "human",stamp))
        return memory_dict(c.execute("SELECT * FROM memories WHERE id=?",(mid,)).fetchone())

def search_memories(q="", project=None, category=None, limit=20):
    limit = max(1,min(int(limit),100))
    with connect() as c:
        if q.strip():
            # FTS query is quoted to keep punctuation from becoming query syntax.
            term = '"' + q.strip().replace('"','""') + '"'
            try:
                rows = c.execute("""SELECT m.* FROM memory_fts f JOIN memories m ON m.id=f.memory_id
                    WHERE memory_fts MATCH ? AND m.status='active'
                    AND (? IS NULL OR m.project=? OR m.project='global')
                    AND (? IS NULL OR m.category=?)
                    ORDER BY bm25(memory_fts),m.updated_at DESC LIMIT ?""",
                    (term,project,project,category,category,limit)).fetchall()
            except sqlite3.OperationalError:
                rows = []
            if not rows:
                rows = c.execute("""SELECT * FROM memories WHERE status='active'
                    AND (content LIKE ? OR summary LIKE ? OR tags LIKE ?)
                    AND (? IS NULL OR project=? OR project='global')
                    AND (? IS NULL OR category=?) ORDER BY updated_at DESC LIMIT ?""",
                    (f"%{q}%",f"%{q}%",f"%{q}%",project,project,category,category,limit)).fetchall()
        else:
            rows = c.execute("""SELECT * FROM memories WHERE status='active'
                AND (? IS NULL OR project=? OR project='global')
                AND (? IS NULL OR category=?) ORDER BY updated_at DESC LIMIT ?""",
                (project,project,category,category,limit)).fetchall()
        return [memory_dict(r) for r in rows]

@app.get("/")
def home():
    return FileResponse(STATIC / "index.html")

@app.get("/api/health")
def health():
    with connect() as c:
        count = c.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
    return {"ok":True,"service":"koss-lite","version":"0.2.0","memories":count,"mcp":"stdio"}

@app.get("/api/overview")
def overview():
    with connect() as c:
        tasks = c.execute("SELECT * FROM tasks ORDER BY id DESC").fetchall()
        counts = {s:c.execute("SELECT COUNT(*) FROM tasks WHERE status=?",(s,)).fetchone()[0]
                  for s in ("backlog","doing","review","done")}
        return {"tasks":[dict(x) for x in tasks],"counts":counts,
                "nodes":c.execute("SELECT COUNT(*) FROM nodes").fetchone()[0],
                "memories":c.execute("SELECT COUNT(*) FROM memories WHERE status='active'").fetchone()[0],
                "agents":c.execute("SELECT COUNT(*) FROM agent_registry").fetchone()[0]}

@app.post("/api/tasks")
def create_task(task: TaskIn):
    if task.status not in {"backlog","doing","review","done"}: raise HTTPException(400,"Invalid status")
    with connect() as c:
        cur=c.execute("INSERT INTO tasks(title,description,status,assignee,priority,created_at) VALUES(?,?,?,?,?,?)",
          (task.title,task.description,task.status,task.assignee,task.priority,now()))
        return dict(c.execute("SELECT * FROM tasks WHERE id=?",(cur.lastrowid,)).fetchone())

@app.patch("/api/tasks/{task_id}")
def move_task(task_id:int, update:StatusIn):
    if update.status not in {"backlog","doing","review","done"}: raise HTTPException(400,"Invalid status")
    with connect() as c:
        cur=c.execute("UPDATE tasks SET status=? WHERE id=?",(update.status,task_id))
        if not cur.rowcount: raise HTTPException(404,"Task not found")
        return dict(c.execute("SELECT * FROM tasks WHERE id=?",(task_id,)).fetchone())

@app.get("/api/memories")
def memories(q:str="", project:Optional[str]=None, category:Optional[str]=None, limit:int=Query(30,ge=1,le=100)):
    return {"items":search_memories(q,project,category,limit)}

@app.post("/api/memories")
def create_memory(data:MemoryIn):
    return put_memory(data)

@app.patch("/api/memories/{memory_id}")
def update_memory(memory_id:str, data:MemoryUpdate):
    changes=data.model_dump(exclude_unset=True)
    if "category" in changes and changes["category"] not in CATEGORIES: raise HTTPException(400,"Invalid category")
    if "status" in changes and changes["status"] not in STATUSES: raise HTTPException(400,"Invalid status")
    with connect() as c:
        old=c.execute("SELECT * FROM memories WHERE id=?",(memory_id,)).fetchone()
        if not old: raise HTTPException(404,"Memory not found")
        values={**dict(old),**changes,"updated_at":now()}
        c.execute("""UPDATE memories SET content=?,summary=?,category=?,project=?,tags=?,status=?,updated_at=? WHERE id=?""",
          (values["content"],values["summary"],values["category"],values["project"],values["tags"],values["status"],values["updated_at"],memory_id))
        c.execute("DELETE FROM memory_fts WHERE memory_id=?",(memory_id,))
        c.execute("INSERT INTO memory_fts VALUES(?,?,?,?,?,?)",
          (memory_id,values["content"],values["summary"],values["tags"],values["project"],values["category"]))
        return memory_dict(c.execute("SELECT * FROM memories WHERE id=?",(memory_id,)).fetchone())

@app.get("/api/graph")
def graph():
    with connect() as c:
        return {"nodes":[dict(x) for x in c.execute("SELECT * FROM nodes")],
                "edges":[dict(x) for x in c.execute("SELECT * FROM edges")]}

@app.get("/api/search")
def search(q:str=""):
    q=q.strip()
    with connect() as c:
        tasks=[dict(x) for x in c.execute("SELECT * FROM tasks WHERE lower(title) LIKE ? OR lower(description) LIKE ? LIMIT 30",(f"%{q.lower()}%",f"%{q.lower()}%"))] if q else []
        nodes=[dict(x) for x in c.execute("SELECT * FROM nodes WHERE lower(label) LIKE ? OR lower(description) LIKE ? LIMIT 30",(f"%{q.lower()}%",f"%{q.lower()}%"))] if q else []
    return {"tasks":tasks,"nodes":nodes,"memories":search_memories(q,limit=10) if q else []}

@app.get("/api/agents")
def agents():
    with connect() as c:
        return {"items":[dict(x) for x in c.execute("SELECT * FROM agent_registry ORDER BY last_seen DESC")]}

@app.get("/api/decisions")
def get_decisions(project:Optional[str]=None):
    with connect() as c:
        rows=c.execute("SELECT * FROM decisions WHERE (? IS NULL OR project=?) ORDER BY created_at DESC",(project,project)).fetchall()
        return {"items":[dict(x) for x in rows]}

@app.post("/api/decisions")
def save_decision(d:DecisionIn):
    did,stamp=str(uuid.uuid4()),now()
    with connect() as c:
        c.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?)",(did,d.project,d.title,d.decision,d.rationale,"accepted",d.author,stamp))
    put_memory(MemoryIn(content=f"Decision: {d.title}\n{d.decision}\nRationale: {d.rationale}",
        summary=d.title,category="decision",project=d.project,source="decision_record",author=d.author))
    with connect() as c: return dict(c.execute("SELECT * FROM decisions WHERE id=?",(did,)).fetchone())

@app.post("/api/sessions")
def save_session(s:SessionIn):
    sid,stamp=str(uuid.uuid4()),now()
    with connect() as c:
        c.execute("INSERT INTO sessions VALUES(?,?,?,?,?,?)",(sid,s.project,s.agent,s.summary,stamp,stamp))
    put_memory(MemoryIn(content=s.summary,summary=f"Session summary: {s.agent}",category="episodic",
        project=s.project,source="session",author=s.agent))
    return {"id":sid,"saved":True}

@app.get("/api/sessions")
def sessions(project:Optional[str]=None):
    with connect() as c:
        return {"items":[dict(x) for x in c.execute("SELECT * FROM sessions WHERE (? IS NULL OR project=?) ORDER BY ended_at DESC LIMIT 50",(project,project))]}
