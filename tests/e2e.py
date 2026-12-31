#!/usr/bin/env python3
"""End-to-end check: desktop connector -> ingestion API -> search/graph/MCP.

Usage: python tests/e2e.py
Runs the standalone API on a temp port and a temp SQLite database.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
PORT = 8799
TOKEN = "test-token-123"
BASE = f"http://127.0.0.1:{PORT}"


def http(method: str, url: str, data: dict | None = None, token: str | None = TOKEN) -> tuple[int, dict]:
    headers = {}
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["X-Koss-Token"] = token
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8") or "{}")
        except Exception:
            payload = {}
        return exc.code, payload


def api_get(path: str, token: str | None = TOKEN) -> dict:
    status, body = http("GET", BASE + path, token=token)
    assert status == 200, f"GET {path} -> {status}: {body}"
    return body


def run_agent(cfg_path: str, command: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["KOSS_CONNECTOR_TOKEN"] = TOKEN
    return subprocess.run(
        [PY, os.path.join(ROOT, "connector", "agent.py"), command, "--config", cfg_path],
        env=env, capture_output=True, text=True, timeout=120,
    )


def wait_health(proc: subprocess.Popen, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    last_err = None
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"server exited early: {proc.returncode}")
        try:
            status, body = http("GET", BASE + "/api/ingest/health", token=None)
            if status == 200 and body.get("ok"):
                return
            last_err = (status, body)
        except Exception as exc:  # noqa: BLE001
            last_err = exc
        time.sleep(0.2)
    raise RuntimeError(f"server not healthy: {last_err}")


def search(q: str) -> list[dict]:
    return api_get("/api/ingest/search?q=" + urllib.request.quote(q))["results"]


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="koss-e2e-")
    desktop = os.path.join(tmp, "desktop")
    projects = os.path.join(desktop, "projects")
    scripts = os.path.join(desktop, "scripts")
    notes = os.path.join(desktop, "notes")
    project_dir = os.path.join(projects, "koss-lite")
    os.makedirs(os.path.join(project_dir, "app"))
    os.makedirs(scripts)
    os.makedirs(notes)

    files = {
        os.path.join(project_dir, "README.md"): "# KOSS-Lite\n\nThe gateway routes inference lanes.\n",
        os.path.join(project_dir, "compose.yaml"): "services:\n  api:\n    image: koss-api\n",
        os.path.join(project_dir, "app", "main.py"): "def main():\n    return 'koss gateway entrypoint'\n",
        os.path.join(project_dir, ".env"): "API_KEY=super-secret-value\n",
        os.path.join(project_dir, "leaky.sh"): "#!/bin/bash\nAPI_TOKEN=sk-literal1234567890abcdef\n",
        os.path.join(scripts, "deploy-koss-lite.sh"): "#!/bin/bash\n# deploy koss-lite stack\ndocker compose up -d\n",
        os.path.join(notes, "plan.md"): "Notes about the constellation layout.\n",
    }
    for path, content in files.items():
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)

    cfg_path = os.path.join(tmp, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump({
            "api_url": BASE,
            "connector_id": "e2e",
            "host": "e2e-host",
            "roots": [projects, scripts, notes],
            "debounce_seconds": 0.3,
            "sync_interval_seconds": 0.5,
            "batch_size": 50,
            "state_dir": os.path.join(tmp, "state"),
        }, fh)

    env = os.environ.copy()
    env["KOSS_DB"] = os.path.join(tmp, "koss.db")
    env["KOSS_CONNECTOR_TOKEN"] = TOKEN
    server = subprocess.Popen(
        [PY, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"],
        cwd=os.path.join(ROOT, "server"), env=env,
    )
    watch_proc = None
    try:
        wait_health(server)
        print("[ok] health")
        assert api_get("/api/ingest/health", token=None)["auth_configured"] is True

        # Auth checks
        status, _ = http("GET", BASE + "/api/ingest/stats", token=None)
        assert status == 401, status
        status, _ = http("POST", BASE + "/api/ingest/batch", data={"items": []}, token="wrong")
        assert status == 401, status
        print("[ok] auth 401 on missing/wrong token")

        # First sync
        res = run_agent(cfg_path, "once")
        assert res.returncode == 0, res.stderr
        print("[ok] connector once")

        projects_body = api_get("/api/ingest/projects")
        names = {p["project"]: p for p in projects_body["projects"]}
        assert "koss-lite" in names, names
        assert names["koss-lite"]["files"] == 4, names["koss-lite"]
        print("[ok] project koss-lite has 4 files (no .env)")

        detail = api_get("/api/ingest/project/koss-lite")
        paths = sorted(f["path"] for f in detail["files"])
        assert paths == ["koss-lite/README.md", "koss-lite/app/main.py", "koss-lite/compose.yaml", "koss-lite/leaky.sh"], paths
        relations = {(e["relation"], e["dst"].split(":", 1)[1] if e["relation"] != "DEPLOYED_BY" else e["dst"])
                     for e in detail["edges"]}
        rel_set = {e["relation"] for e in detail["edges"]}
        assert {"CONTAINS", "CONFIGURED_BY", "DOCUMENTED_BY", "DEPLOYED_BY"} <= rel_set, rel_set
        print("[ok] graph edges:", sorted(rel_set))

        hits = search("gateway")
        assert any(h["path"].endswith("koss-lite/README.md") and "gateway" in h["snippet"] for h in hits), hits
        assert search("super secret value") == [], "excluded .env leaked into index"
        assert search("sk-literal1234567890abcdef") == [], "literal secret content was indexed"
        print("[ok] search + excluded .env and secret content not indexed")

        # Modify and delete
        with open(os.path.join(project_dir, "README.md"), "a", encoding="utf-8") as fh:
            fh.write("\nNew marker token-zebra appears here.\n")
        os.remove(os.path.join(project_dir, "app", "main.py"))
        res = run_agent(cfg_path, "once")
        assert res.returncode == 0, res.stderr
        assert search("token-zebra"), "modified file not re-indexed"
        assert search("entrypoint") == [], "deleted file still searchable"
        detail = api_get("/api/ingest/project/koss-lite")
        assert sorted(f["path"] for f in detail["files"]) == ["koss-lite/README.md", "koss-lite/compose.yaml", "koss-lite/leaky.sh"], detail["files"]
        assert not any(e["dst"].endswith("app/main.py") for e in detail["edges"]), detail["edges"]
        stats = api_get("/api/ingest/stats")
        assert stats["files_deleted"] >= 1 and stats["connectors"][0]["id"] == "e2e", stats
        print("[ok] modify + delete propagated")

        # Watch mode
        watch_proc = subprocess.Popen(
            [PY, os.path.join(ROOT, "connector", "agent.py"), "watch", "--config", cfg_path],
            env={**os.environ, "KOSS_CONNECTOR_TOKEN": TOKEN},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        time.sleep(2.0)
        with open(os.path.join(notes, "plan.md"), "a", encoding="utf-8") as fh:
            fh.write("\nWatcher marker token-quartz.\n")
        deadline = time.time() + 12
        found = False
        while time.time() < deadline:
            if search("token-quartz"):
                found = True
                break
            time.sleep(0.4)
        assert found, "watch mode did not sync the new change"
        watch_proc.terminate()
        watch_proc.wait(timeout=10)
        watch_proc = None
        print("[ok] watch mode synced change")

        # Queue status after clean sync
        res = run_agent(cfg_path, "status")
        st = json.loads(res.stdout)
        assert st["queue"]["pending"] == 0 and st["queue"]["dead"] == 0, st
        assert st["queue"]["known"] >= 3, st
        print("[ok] queue clean:", st["queue"])

        # MCP tool functions (optional; needs mcp package)
        try:
            os.environ["KOSS_API_BASE"] = BASE
            os.environ["KOSS_CONNECTOR_TOKEN"] = TOKEN
            sys.path.insert(0, os.path.join(ROOT, "server"))
            import mcp_knowledge  # noqa: PLC0415
            r = mcp_knowledge.knowledge_search("token-zebra")
            assert r["results"] and r["results"][0]["path"].endswith("koss-lite/README.md"), r
            p = mcp_knowledge.knowledge_get_project("koss-lite")
            assert p["project"] == "koss-lite" and len(p["files"]) == 3, p
            lp = mcp_knowledge.knowledge_list_projects()
            assert any(x["project"] == "koss-lite" for x in lp["projects"]), lp
            print("[ok] MCP knowledge tools")
        except ImportError:
            print("[skip] mcp package not installed; MCP tools not tested")

        print("ALL E2E CHECKS PASSED")
        return 0
    finally:
        if watch_proc is not None:
            watch_proc.terminate()
            try:
                watch_proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                watch_proc.kill()
        server.terminate()
        try:
            server.wait(timeout=10)
        except Exception:  # noqa: BLE001
            server.kill()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
