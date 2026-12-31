"""Watchdog-based filesystem watcher with per-path debounce."""
from __future__ import annotations

import os
import threading
from typing import Callable

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from config import Config

WATCHED_EVENTS = {"created", "modified", "moved", "deleted", "closed"}


class Debouncer:
    """Call ``callback(path)`` once per path after ``delay`` quiet seconds."""

    def __init__(self, delay: float, callback: Callable[[str], None]):
        self.delay = max(0.05, delay)
        self.callback = callback
        self._timers: dict[str, threading.Timer] = {}
        self._lock = threading.Lock()

    def schedule(self, path: str) -> None:
        with self._lock:
            old = self._timers.pop(path, None)
            if old is not None:
                old.cancel()
            timer = threading.Timer(self.delay, self._fire, args=(path,))
            timer.daemon = True
            self._timers[path] = timer
            timer.start()

    def _fire(self, path: str) -> None:
        with self._lock:
            self._timers.pop(path, None)
        try:
            self.callback(path)
        except Exception as exc:  # noqa: BLE001 - keep watcher alive
            print(f"watcher: change handler failed for {path}: {exc}", flush=True)

    def cancel_all(self) -> None:
        with self._lock:
            for timer in self._timers.values():
                timer.cancel()
            self._timers.clear()


class _Handler(FileSystemEventHandler):
    def __init__(self, debouncer: Debouncer):
        super().__init__()
        self.debouncer = debouncer

    def on_any_event(self, event) -> None:
        if event.is_directory:
            return
        if event.event_type not in WATCHED_EVENTS:
            return
        paths = {event.src_path}
        dest = getattr(event, "dest_path", None)
        if dest:
            paths.add(dest)
        for p in paths:
            if p:
                self.debouncer.schedule(os.path.abspath(p))


class RootWatcher:
    """Watch all approved roots. Missing roots are skipped until restart."""

    def __init__(self, config: Config, on_change_path: Callable[[str], None]):
        self.config = config
        self.debouncer = Debouncer(config.debounce_seconds, on_change_path)
        self.observer = Observer()
        self.observer.daemon = True
        self._roots: list[str] = []

    def start(self) -> None:
        handler = _Handler(self.debouncer)
        for root in self.config.roots:
            if not os.path.isdir(root):
                print(f"watcher: root not present, skipping: {root}", flush=True)
                continue
            self.observer.schedule(handler, root, recursive=True)
            self._roots.append(root)
        self.observer.start()

    def stop(self) -> None:
        self.debouncer.cancel_all()
        self.observer.stop()
        self.observer.join(timeout=5)
