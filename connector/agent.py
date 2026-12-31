#!/usr/bin/env python3
"""koss-connector: desktop sync agent for KOSS-Lite.

Commands:
    scan    initial scan only; queue changes locally
    once    scan, then push all due changes to KOSS
    watch   scan, push, then watch approved folders and sync continuously
    status  show queue counts and dead items
    retry   move dead items back to pending

Examples:
    python agent.py scan   --config ~/.config/koss-connector/config.json
    python agent.py once   --config ~/.config/koss-connector/config.json
    python agent.py watch  --config ~/.config/koss-connector/config.json
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from config import Config, load_config
from filters import is_excluded
from queue_db import ChangeQueue
from scanner import scan, sha256_file
from sync import SyncClient
from watcher import RootWatcher

log = logging.getLogger("koss-connector")


def find_root(config: Config, abs_path: str) -> str | None:
    """Return the approved root that contains abs_path (longest match)."""
    abs_path = os.path.abspath(abs_path)
    best = None
    for root in config.roots:
        prefix = root.rstrip("/") + "/"
        if abs_path.startswith(prefix) and (best is None or len(root) > len(best)):
            best = root
    return best


def make_change_handler(config: Config, q: ChangeQueue):
    def handle(abs_path: str) -> None:
        root = find_root(config, abs_path)
        if root is None:
            return
        rel = os.path.relpath(abs_path, root).replace(os.sep, "/")
        if is_excluded(rel, config.excludes) or not os.path.isfile(abs_path):
            if q.known_sha(abs_path) is not None:
                q.enqueue_delete(root, rel, abs_path)
            return
        try:
            st = os.stat(abs_path)
        except OSError:
            return
        if st.st_size > config.max_file_bytes:
            return
        try:
            sha = sha256_file(abs_path)
        except OSError:
            return
        if q.known_sha(abs_path) == sha:
            return
        q.enqueue_upsert(root, rel, abs_path, sha, st.st_size, st.st_mtime)
    return handle


def cmd_scan(cfg: Config, q: ChangeQueue) -> int:
    print(json.dumps(scan(cfg, q, log=log.info), indent=2), flush=True)
    return 0


def cmd_once(cfg: Config, q: ChangeQueue) -> int:
    stats = scan(cfg, q, log=log.info)
    sync = SyncClient(cfg, q, log=log.info)
    result = {"sent": 0}
    for _ in range(0, 100000):
        result = sync.run_once()
        if result.get("failed", 0) or not result.get("sent"):
            break
        if q.due(limit=1):
            continue
        break
    print(json.dumps({"scan": stats, "sync": result}, indent=2), flush=True)
    return 0 if not result.get("failed") else 1


def cmd_watch(cfg: Config, q: ChangeQueue) -> int:
    stats = scan(cfg, q, log=log.info)
    log.info("scan complete: %s", stats)
    sync = SyncClient(cfg, q, log=log.info)

    stop = threading.Event()

    def _stop(signum, _frame):
        log.info("signal %s received, stopping", signum)
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    handler = make_change_handler(cfg, q)
    watcher = RootWatcher(cfg, handler)
    watcher.start()
    log.info("watching %d root(s): %s", len(cfg.roots), ", ".join(cfg.roots))

    next_sync = 0.0
    try:
        while not stop.is_set():
            now = time.time()
            if now >= next_sync:
                result = sync.run_once()
                if result.get("sent"):
                    log.info("sync: %s", result)
                next_sync = time.time() + cfg.sync_interval_seconds
            stop.wait(0.25)
    finally:
        watcher.stop()
    return 0


def cmd_status(cfg: Config, q: ChangeQueue) -> int:
    print(json.dumps({"queue": q.counts(), "dead": q.dead_rows()}, indent=2), flush=True)
    return 0


def cmd_retry(cfg: Config, q: ChangeQueue) -> int:
    print(json.dumps({"requeued": q.reset_dead()}), flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="KOSS desktop connector")
    parser.add_argument("command", choices=["scan", "once", "watch", "status", "retry"])
    parser.add_argument("--config", default=None, help="path to config.json")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    cfg = load_config(args.config)
    q = ChangeQueue(cfg.queue_path)
    if not cfg.token:
        log.warning("KOSS_CONNECTOR_TOKEN is not set; sync will fail with HTTP 401/503")

    commands = {
        "scan": cmd_scan,
        "once": cmd_once,
        "watch": cmd_watch,
        "status": cmd_status,
        "retry": cmd_retry,
    }
    return commands[args.command](cfg, q)


if __name__ == "__main__":
    raise SystemExit(main())
