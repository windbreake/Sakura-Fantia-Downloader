"""Thread-safe activity log shared by sync, download, auth and server events.

Entries are kept in a bounded in-memory ring buffer for live polling and appended
to ``<data>/logs/activity.jsonl`` so recent history survives a restart.
"""
from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

from .store import now_iso

SOURCES = ("sync", "download", "auth", "system")
LEVELS = ("info", "success", "warn", "error")


class LogBus:
    def __init__(self, logs_dir: Path, max_items: int = 2000, max_bytes: int = 4 * 1024 * 1024):
        self.dir = Path(logs_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "activity.jsonl"
        self._lock = threading.RLock()
        self._items: deque[dict[str, Any]] = deque(maxlen=max_items)
        self._next_id = 1
        self._max_bytes = max_bytes
        self._load_tail()

    def _load_tail(self) -> None:
        if not self.path.is_file():
            return
        try:
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()[-500:]
        except OSError:
            return
        for line in lines:
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if not isinstance(entry, dict):
                continue
            self._items.append(entry)
            try:
                self._next_id = max(self._next_id, int(entry.get("id") or 0) + 1)
            except (TypeError, ValueError):
                pass

    def _rotate_if_needed(self) -> None:
        try:
            if self.path.stat().st_size > self._max_bytes:
                old = self.path.with_suffix(".jsonl.1")
                os.replace(self.path, old)
        except OSError:
            pass

    def add(self, source: str, level: str, message: str, **extra: Any) -> dict[str, Any]:
        if source not in SOURCES:
            source = "system"
        if level not in LEVELS:
            level = "info"
        with self._lock:
            entry: dict[str, Any] = {
                "id": self._next_id,
                "ts": now_iso(),
                "time": time.strftime("%H:%M:%S"),
                "source": source,
                "level": level,
                "message": str(message),
            }
            for key, value in extra.items():
                if value is not None:
                    entry[key] = value
            self._next_id += 1
            self._items.append(entry)
            try:
                self._rotate_if_needed()
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            except OSError:
                pass
            return entry

    def logger(self, source: str) -> Callable[..., dict[str, Any]]:
        def log(message: str, level: str = "info", **extra: Any) -> dict[str, Any]:
            return self.add(source, level, message, **extra)

        return log

    def since(
        self,
        after: int | None = None,
        limit: int = 200,
        source: str = "",
        level: str = "",
    ) -> dict[str, Any]:
        limit = max(1, min(int(limit or 200), 500))
        with self._lock:
            items = list(self._items)
        if source:
            items = [x for x in items if x.get("source") == source]
        if level:
            items = [x for x in items if x.get("level") == level]
        last_seen = max((int(x.get("id") or 0) for x in items), default=0)
        if after is None:
            selected = items[-limit:]
        else:
            after_id = int(after or 0)
            selected = [x for x in items if int(x.get("id") or 0) > after_id][:limit]
            if source or level:
                last_seen = max((int(x.get("id") or 0) for x in selected), default=after_id)
            else:
                # Report global cursor even when the filtered batch is empty.
                with self._lock:
                    last_seen = max(last_seen, self._next_id - 1)
        return {
            "items": selected,
            "last_id": last_seen,
            "max_id": self._next_id - 1,
            "count": len(selected),
        }
