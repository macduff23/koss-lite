"""Configuration loader for koss-connector."""
from __future__ import annotations

import json
import os
import socket
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG_PATH = "~/.config/koss-connector/config.json"

DEFAULTS: dict = {
    "api_url": "http://127.0.0.1:8787",
    "connector_id": "desktop",
    "host": "",
    "roots": ["/opt/projects", "/opt/scripts", "~/Documents", "~/Notes"],
    "excludes": [],
    "max_file_bytes": 1048576,
    "debounce_seconds": 1.5,
    "sync_interval_seconds": 5.0,
    "batch_size": 50,
    "max_attempts": 10,
    "request_timeout_seconds": 30,
    "state_dir": "~/.local/share/koss-connector",
    "token": "",
}


@dataclass
class Config:
    api_url: str
    connector_id: str
    host: str
    roots: list[str] = field(default_factory=list)
    excludes: list[str] = field(default_factory=list)
    max_file_bytes: int = 1048576
    debounce_seconds: float = 1.5
    sync_interval_seconds: float = 5.0
    batch_size: int = 50
    max_attempts: int = 10
    request_timeout_seconds: float = 30.0
    state_dir: str = "~/.local/share/koss-connector"
    token: str = ""

    @property
    def queue_path(self) -> str:
        return os.path.join(os.path.expanduser(self.state_dir), "queue.db")


def config_path(path: str | None = None) -> str:
    return os.path.expanduser(
        path or os.environ.get("KOSS_CONNECTOR_CONFIG") or DEFAULT_CONFIG_PATH
    )


def load_config(path: str | None = None) -> Config:
    """Load JSON config, fill defaults, expand paths, and read token from env.

    The token is read from the KOSS_CONNECTOR_TOKEN environment variable first,
    then from the config file. Prefer the environment variable (systemd
    EnvironmentFile with mode 600) so the token is not stored in config.json.
    """
    data = dict(DEFAULTS)
    cfg_file = config_path(path)
    if os.path.isfile(cfg_file):
        with open(cfg_file, "r", encoding="utf-8") as fh:
            loaded = json.load(fh)
        if not isinstance(loaded, dict):
            raise ValueError(f"{cfg_file} must contain a JSON object")
        data.update(loaded)

    roots = []
    for r in data.get("roots") or []:
        expanded = os.path.abspath(os.path.expanduser(str(r)))
        if expanded not in roots:
            roots.append(expanded)

    state_dir = os.path.expanduser(str(data["state_dir"]))
    os.makedirs(state_dir, exist_ok=True)

    token = os.environ.get("KOSS_CONNECTOR_TOKEN") or str(data.get("token") or "")

    return Config(
        api_url=str(data["api_url"]).rstrip("/"),
        connector_id=str(data.get("connector_id") or "desktop"),
        host=str(data.get("host") or socket.gethostname()),
        roots=roots,
        excludes=[str(x) for x in (data.get("excludes") or [])],
        max_file_bytes=int(data["max_file_bytes"]),
        debounce_seconds=float(data["debounce_seconds"]),
        sync_interval_seconds=float(data["sync_interval_seconds"]),
        batch_size=int(data["batch_size"]),
        max_attempts=int(data["max_attempts"]),
        request_timeout_seconds=float(data["request_timeout_seconds"]),
        state_dir=state_dir,
        token=token,
    )
