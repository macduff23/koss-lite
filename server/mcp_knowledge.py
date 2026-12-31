"""KOSS MCP knowledge tools (connector ingestion data).

Optional add-on for the KOSS MCP server. Exposes read-only knowledge tools
that query the ingestion API over HTTP, so agents can search indexed desktop
files and load project context without direct filesystem or database access.

Environment:
    KOSS_API_BASE           Base URL of the KOSS API (default http://127.0.0.1:8787)
    KOSS_CONNECTOR_TOKEN    Shared connector token

Run standalone (stdio MCP server):
    python mcp_knowledge.py

Or copy the three tool functions into the existing app/mcp_server.py.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

try:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _McpServer
    _LEGACY_MCP = True
except ImportError:  # mcp 2.x renamed FastMCP to MCPServer
    from mcp.server.mcpserver import MCPServer as _McpServer
    _LEGACY_MCP = False

mcp = _McpServer("koss-knowledge")  # noqa: F821


def _request(path: str, params: dict | None = None) -> dict:
    base = os.environ.get("KOSS_API_BASE", "http://127.0.0.1:8787").rstrip("/")
    token = os.environ.get("KOSS_CONNECTOR_TOKEN", "")
    if not token:
        raise RuntimeError("KOSS_CONNECTOR_TOKEN is not set")
    url = base + path
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    req = urllib.request.Request(url, headers={"X-Koss-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:500]
        raise RuntimeError(f"KOSS API error {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"KOSS API unreachable at {base}: {exc.reason}") from exc


@mcp.tool()
def knowledge_search(query: str, project: str | None = None, limit: int = 8) -> dict:
    """Search indexed desktop files and notes (full-text, FTS5).

    Args:
        query: Words to find. All words must match (prefix match supported).
        project: Optional project name filter, for example "koss-lite".
        limit: Maximum results (1-50).
    """
    limit = max(1, min(int(limit), 50))
    data = _request("/api/ingest/search", {"q": query, "project": project, "limit": limit})
    return {
        "query": query,
        "results": [
            {
                "path": r["path"],
                "root": r["root"],
                "project": r["project"],
                "type": r["node_type"],
                "language": r["language"],
                "snippet": r["snippet"],
            }
            for r in data.get("results", [])
        ],
    }


@mcp.tool()
def knowledge_get_project(project: str) -> dict:
    """Load the indexed context for one project: files, types and graph edges."""
    return _request(f"/api/ingest/project/{urllib.parse.quote(project, safe='')}")


@mcp.tool()
def knowledge_list_projects() -> dict:
    """List indexed projects with file counts and file-type breakdown."""
    return _request("/api/ingest/projects")


if __name__ == "__main__":
    mcp.run()
