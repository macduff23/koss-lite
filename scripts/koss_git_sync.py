#!/usr/bin/env python3
"""koss-git-sync: index bare Git repositories from a Git server into KOSS-Lite.

Runs on the KOSS host. Uses an SSH alias (default `git-server-admin`, override
with --server) to read bare repositories, then pushes file changes to the KOSS
ingestion API under roots like `/git/<label>/<repo>` so each repo becomes a
project in the knowledge graph.

State (last indexed paths and hashes) is kept in
~/.local/share/koss-git-sync/state.json so deleted files are removed from KOSS.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import socket
import subprocess
import sys
import tarfile
import urllib.error
import urllib.request
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
try:
    from filters import contains_secret, guess_language, is_excluded, is_text_file
except Exception:  # fallback: workspace layout
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), "connector"))
    from filters import contains_secret, guess_language, is_excluded, is_text_file

DEFAULT_API = os.environ.get("KOSS_API", "http://127.0.0.1:8787")
DEFAULT_SERVER = "git-server-admin"
DEFAULT_LABEL = os.environ.get("KOSS_GIT_LABEL", "git")
DEFAULT_STATE = os.path.expanduser("~/.local/share/koss-git-sync/state.json")


def load_token() -> str:
    tok = os.environ.get("KOSS_CONNECTOR_TOKEN", "").strip()
    if tok:
        return tok
    envp = Path.home() / ".config" / "koss-connector" / "env"
    if envp.is_file():
        for line in envp.read_text().splitlines():
            if line.startswith("KOSS_CONNECTOR_TOKEN="):
                return line.split("=", 1)[1].strip()
    raise SystemExit("KOSS_CONNECTOR_TOKEN not found (env or ~/.config/koss-connector/env)")


def load_state(path: str) -> dict:
    try:
        return json.loads(Path(path).read_text())
    except Exception:
        return {}


def save_state(path: str, state: dict) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, indent=1, sort_keys=True))


def ssh_run(server: str, command: str, binary: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["ssh", "-T", "-o", "BatchMode=yes", server, command],
        capture_output=True, text=not binary, timeout=180,
    )


def discover_repos(server: str) -> list[str]:
    res = ssh_run(server, "find /home/git /srv/git /opt/git -maxdepth 3 -type d -name '*.git' 2>/dev/null | sort")
    if res.returncode != 0:
        raise RuntimeError(f"repo discovery failed: {res.stderr.strip()[:200]}")
    return [line.strip() for line in res.stdout.splitlines() if line.strip()]


def repo_name(path: str) -> str:
    name = os.path.basename(path.rstrip("/"))
    return name[:-4] if name.endswith(".git") else name


def archive_repo(server: str, repo_path: str) -> tuple[bytes | None, str]:
    """Return (tar bytes or None, head sha or '')."""
    head = ssh_run(server, f"git --git-dir='{repo_path}' rev-parse HEAD 2>/dev/null")
    sha = head.stdout.strip()
    if head.returncode != 0 or not sha:
        return None, ""
    res = ssh_run(server, f"git --git-dir='{repo_path}' archive --format=tar HEAD", binary=True)
    if res.returncode != 0:
        raise RuntimeError(f"git archive failed: {res.stderr.decode('utf-8', 'replace')[:200]}")
    return res.stdout, sha


def post_batch(api: str, token: str, items: list[dict], label: str) -> dict:
    payload = {"connector_id": f"git-sync-{label}", "host": socket.gethostname(), "items": items}
    req = urllib.request.Request(
        api.rstrip("/") + "/api/ingest/batch",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Koss-Token": token},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8") or "{}")


def sync_repo(api: str, token: str, server: str, label: str, repo_path: str,
              prev: dict, max_bytes: int, batch_size: int, del_filter) -> tuple[dict, dict, dict]:
    name = repo_name(repo_path)
    key = f"{label}/{repo_path}"
    root = f"/git/{label}/{name}"
    archived, head = archive_repo(server, repo_path)
    stats = {"repo": name, "root": root, "commit": head, "sent": 0, "unchanged": 0, "skipped": 0, "deleted": 0}
    prev_files: dict = (prev.get(key) or {}).get("files", {})
    if archived is None:
        stats["note"] = "empty repository"
        return stats, prev_files, {"root": root, "files": {}}

    items: list[dict] = []
    current: dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(archived), mode="r:") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            rel = member.name.lstrip("./")
            if not rel or is_excluded(rel, del_filter):
                stats["skipped"] += 1
                continue
            if member.size > max_bytes:
                stats["skipped"] += 1
                continue
            fh = tf.extractfile(member)
            if fh is None:
                continue
            data = fh.read()
            sha = hashlib.sha256(data).hexdigest()
            current[rel] = sha
            if prev_files.get(rel) == sha:
                stats["unchanged"] += 1
                continue
            item = {
                "root": root, "path": rel, "action": "upsert", "kind": "file",
                "sha256": sha, "size": len(data),
                "language": guess_language(rel),
            }
            if is_text_file(rel) and b"\x00" not in data[:8192]:
                text = data.decode("utf-8", errors="replace")
                if contains_secret(text):
                    stats["skipped"] += 1  # metadata only, no content
                else:
                    item["text"] = text
            items.append(item)

    for rel in sorted(set(prev_files) - set(current)):
        items.append({"root": root, "path": rel, "action": "delete", "kind": "file"})

    errors = 0
    for i in range(0, len(items), batch_size):
        chunk = items[i:i + batch_size]
        try:
            body = post_batch(api, token, chunk, label)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"KOSS batch failed for {name}: {exc}")
        errors += int(body.get("errors") or 0)
        stats["sent"] += len(chunk)
        stats["deleted"] += sum(1 for it in chunk if it["action"] == "delete")
    if errors:
        stats["errors"] = errors
    return stats, current, {"root": root, "commit": head, "files": current}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Sync bare Git repos into KOSS-Lite")
    ap.add_argument("--api", default=DEFAULT_API)
    ap.add_argument("--server", default=DEFAULT_SERVER, help="SSH alias for the git server")
    ap.add_argument("--label", default=DEFAULT_LABEL, help="source label used in root paths")
    ap.add_argument("--state", default=DEFAULT_STATE)
    ap.add_argument("--max-bytes", type=int, default=1048576)
    ap.add_argument("--batch-size", type=int, default=50)
    ap.add_argument("--excludes", default="", help="comma-separated extra exclude patterns")
    args = ap.parse_args(argv)

    token = load_token()
    state = load_state(args.state)
    repos = discover_repos(args.server)
    extra = [x.strip() for x in args.excludes.split(",") if x.strip()]
    summary = {"server": args.server, "repos": [], "sent": 0, "errors": 0}
    for repo_path in repos:
        key = f"{args.label}/{repo_path}"
        prev = state.get(key, {})
        try:
            stats, files, new_entry = sync_repo(args.api, token, args.server, args.label,
                                                repo_path, {key: prev}, args.max_bytes,
                                                args.batch_size, extra)
        except Exception as exc:  # noqa: BLE001
            print(f"git-sync: {repo_path} failed: {exc}", file=sys.stderr)
            summary["repos"].append({"repo": repo_name(repo_path), "error": str(exc)})
            summary["errors"] += 1
            continue
        stats["unchanged"] = stats.get("unchanged", 0)
        state[key] = new_entry
        summary["repos"].append(stats)
        summary["sent"] += stats.get("sent", 0)
        summary["errors"] += stats.get("errors", 0)
    save_state(args.state, state)
    print(json.dumps(summary, indent=2))
    return 0 if summary["errors"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
