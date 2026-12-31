"""Initial and periodic scan of approved roots for koss-connector."""
from __future__ import annotations

import hashlib
import os
from typing import Callable

from config import Config
from filters import is_excluded
from queue_db import ChangeQueue


def sha256_file(path: str, chunk_size: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def scan(config: Config, q: ChangeQueue, log: Callable[[str], None] = print) -> dict:
    """Walk all roots and enqueue new, changed, and deleted files.

    The filesystem is the source of truth. Unchanged files (same sha256 as the
    last accepted upload) are skipped. Files that left the disk or became
    excluded are queued as deletes when they were previously synced.
    """
    stats = {"seen": 0, "upsert": 0, "delete": 0, "unchanged": 0, "skipped": 0}
    active_roots = list(config.roots)
    seen_paths: set[str] = set()

    for root in active_roots:
        if not os.path.isdir(root):
            log(f"scan: root not present, skipping: {root}")
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            rel_dir = os.path.relpath(dirpath, root)
            rel_dir = "" if rel_dir == "." else rel_dir.replace(os.sep, "/")

            kept_dirs = []
            for d in dirnames:
                rel_d = d if not rel_dir else f"{rel_dir}/{d}"
                if is_excluded(rel_d, config.excludes):
                    continue
                kept_dirs.append(d)
            dirnames[:] = kept_dirs

            for fn in filenames:
                rel = fn if not rel_dir else f"{rel_dir}/{fn}"
                abs_path = os.path.join(dirpath, fn)
                if is_excluded(rel, config.excludes):
                    stats["skipped"] += 1
                    continue
                try:
                    st = os.stat(abs_path)
                except OSError:
                    continue
                if not os.path.isfile(abs_path):
                    continue
                if st.st_size > config.max_file_bytes:
                    stats["skipped"] += 1
                    continue
                seen_paths.add(os.path.abspath(abs_path))
                stats["seen"] += 1
                try:
                    sha = sha256_file(abs_path)
                except OSError:
                    continue
                if q.known_sha(abs_path) == sha:
                    stats["unchanged"] += 1
                    continue
                q.enqueue_upsert(root, rel, os.path.abspath(abs_path), sha, st.st_size, st.st_mtime)
                stats["upsert"] += 1

    for row in q.all_known():
        root = row["root"]
        abs_path = row["path"]
        if root not in active_roots:
            # Root removed from config or unmounted: do not mass-delete.
            continue
        if abs_path in seen_paths:
            continue
        if not os.path.isfile(abs_path) or is_excluded(row["rel_path"], config.excludes):
            q.enqueue_delete(root, row["rel_path"], abs_path)
            stats["delete"] += 1

    return stats
