#!/usr/bin/env python3
"""Tiny LXD API helper that works when the snap `lxc` binary is blocked.

Talks to the local LXD unix socket directly (stdlib only).

Usage:
    lxdexec.py <container> "<shell command>"      run a bash command
    lxdexec.py <container> --upload <local> <remote>
    lxdexec.py <container> --download <remote> <local>
"""
from __future__ import annotations

import base64
import http.client
import json
import os
import socket
import sys
import time
import urllib.parse

SOCKET = os.environ.get("LXD_SOCKET", "/var/snap/lxd/common/lxd/unix.socket")
ENV = {
    "HOME": "/root",
    "TERM": "dumb",
    "LANG": "C.UTF-8",
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
}


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, socket_path: str):
        super().__init__("localhost", timeout=120)
        self.socket_path = socket_path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(120)
        self.sock.connect(self.socket_path)


def api(method: str, path: str, body: dict | None = None) -> dict:
    conn = UnixConnection(SOCKET)
    try:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", "replace")
        if resp.status >= 400:
            raise RuntimeError(f"LXD API {method} {path} -> {resp.status}: {raw[:500]}")
        return json.loads(raw) if raw else {}
    finally:
        conn.close()


def api_raw(method: str, path: str) -> str:
    conn = UnixConnection(SOCKET)
    try:
        conn.request(method, path)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", "replace")
        if resp.status >= 400:
            raise RuntimeError(f"LXD API {method} {path} -> {resp.status}: {raw[:500]}")
        return raw
    finally:
        conn.close()


def wait_op(op_path: str, timeout: float = 120.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        op = api("GET", op_path)
        meta = op.get("metadata", {})
        status = meta.get("status")
        if status == "Success":
            return meta
        if status in ("Failure", "Cancelled"):
            raise RuntimeError(f"operation failed: {meta.get('err') or meta}")
        time.sleep(0.1)
    raise TimeoutError(f"operation did not finish: {op_path}")


def exec_cmd(container: str, command: str, timeout: float = 240.0) -> tuple[int, str]:
    """Run `bash -lc <command>` in the container. Returns (exit_code, output)."""
    payload = {
        "command": ["bash", "-lc", command],
        "environment": ENV,
        "interactive": False,
        "wait-for-websocket": False,
        "record-output": True,
        "width": 120,
        "height": 40,
    }
    resp = api("POST", f"/1.0/instances/{container}/exec", payload)
    op_path = resp["operation"]
    meta = wait_op(op_path, timeout=timeout)
    inner = meta.get("metadata") if isinstance(meta.get("metadata"), dict) else meta
    code = int(inner.get("return", 0) or 0)
    parts = []
    for key in ("1", "2"):
        url_path = (inner.get("output") or {}).get(key)
        if not url_path:
            continue
        raw = api_raw("GET", url_path)
        if raw:
            parts.append(raw)
    return code, "".join(parts)


def upload(container: str, local: str, remote: str) -> None:
    with open(local, "rb") as fh:
        b64 = base64.b64encode(fh.read()).decode("ascii")
    tmp = "/tmp/.lxdexec-upload.b64"
    code, out = exec_cmd(container, f"rm -f {tmp} && mkdir -p \"$(dirname '{remote}')\"")
    if code:
        raise RuntimeError(out)
    step = 12000
    for i in range(0, len(b64), step):
        chunk = b64[i:i + step]
        code, out = exec_cmd(container, f"printf '%s' '{chunk}' >> {tmp}")
        if code:
            raise RuntimeError(out)
    code, out = exec_cmd(container, f"base64 -d {tmp} > '{remote}' && rm -f {tmp} && ls -l '{remote}'")
    if code:
        raise RuntimeError(out)
    print(out.strip())


def download(container: str, remote: str, local: str) -> None:
    code, out = exec_cmd(container, f"base64 -w0 '{remote}'")
    if code:
        raise RuntimeError(out)
    os.makedirs(os.path.dirname(os.path.abspath(local)), exist_ok=True)
    with open(local, "wb") as fh:
        fh.write(base64.b64decode(out.strip()))


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__.strip())
        return 2
    container = argv[1]
    if argv[2] == "--upload" and len(argv) == 5:
        upload(container, argv[3], argv[4])
        return 0
    if argv[2] == "--download" and len(argv) == 5:
        download(container, argv[3], argv[4])
        return 0
    code, out = exec_cmd(container, " ".join(argv[2:]))
    sys.stdout.write(out)
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
