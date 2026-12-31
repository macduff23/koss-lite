"""HTTP sync client for koss-connector.

Sends queued changes to the KOSS ingestion API in batches, with retries and
exponential backoff handled by the local queue.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Callable

from config import Config
from filters import contains_secret, guess_language, is_excluded, is_text_file
from queue_db import ChangeQueue
from scanner import sha256_file


class SyncClient:
    def __init__(self, config: Config, q: ChangeQueue, log: Callable[[str], None] = print):
        self.config = config
        self.q = q
        self.log = log

    def _item(self, row: dict) -> dict:
        base = {"root": row["root"], "path": row["rel_path"], "kind": "file"}
        if row["action"] == "delete":
            base["action"] = "delete"
            return base

        abs_path = row["path"]
        if not os.path.isfile(abs_path) or is_excluded(row["rel_path"], self.config.excludes):
            base["action"] = "delete"
            return base

        st = os.stat(abs_path)
        base.update({
            "action": "upsert",
            "size": st.st_size,
            "mtime": st.st_mtime,
            "sha256": row.get("sha256") or sha256_file(abs_path),
            "language": guess_language(row["rel_path"]),
        })
        if is_text_file(row["rel_path"]) and st.st_size <= self.config.max_file_bytes:
            try:
                with open(abs_path, "rb") as fh:
                    raw = fh.read()
                if b"\x00" not in raw[:8192]:
                    text = raw.decode("utf-8", errors="replace")
                    if contains_secret(text):
                        self.log(f"sync: secret-like content in {row['rel_path']}, sending metadata only")
                    else:
                        base["text"] = text
            except OSError:
                base["action"] = "delete"
        return base

    def push(self, rows: list[dict]) -> dict:
        items = [self._item(r) for r in rows]
        payload = {
            "connector_id": self.config.connector_id,
            "host": self.config.host,
            "items": items,
        }
        req = urllib.request.Request(
            self.config.api_url + "/api/ingest/batch",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Koss-Token": self.config.token,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.config.request_timeout_seconds) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")

    def run_once(self) -> dict:
        rows = self.q.due(limit=self.config.batch_size)
        if not rows:
            return {"sent": 0, "applied": 0, "failed": 0}
        try:
            body = self.push(rows)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            err = f"HTTP {exc.code}: {detail}"
            for row in rows:
                self.q.mark_failed(row, err, self.config.max_attempts)
            self.log(f"sync: batch failed ({len(rows)} items): {err}")
            return {"sent": len(rows), "applied": 0, "failed": len(rows), "error": err}
        except Exception as exc:  # noqa: BLE001 - network or auth errors
            err = str(exc)
            for row in rows:
                self.q.mark_failed(row, err, self.config.max_attempts)
            self.log(f"sync: batch failed ({len(rows)} items): {err}")
            return {"sent": len(rows), "applied": 0, "failed": len(rows), "error": err}

        by_index = {r.get("index"): r for r in body.get("results", []) if isinstance(r, dict)}
        applied = failed = 0
        for idx, row in enumerate(rows):
            result = by_index.get(idx)
            if result is None or result.get("result") != "error":
                self.q.mark_done(row)
                applied += 1
            else:
                self.q.mark_failed(row, result.get("error", "server error"), self.config.max_attempts)
                failed += 1
        if failed:
            self.log(f"sync: {applied} accepted, {failed} failed")
        return {"sent": len(rows), "applied": applied, "failed": failed,
                "graph": body.get("graph", {})}
