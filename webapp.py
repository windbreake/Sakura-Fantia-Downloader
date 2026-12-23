#!/usr/bin/env python3
"""Compatibility launcher for Sakura Fantia Downloader.

Prefer ``./web.sh`` or ``python3 -m fantia_sakura``.  This file exists so older
instructions that run ``python3 webapp.py`` keep working; it simply loads
``.env`` (without overriding real environment variables) and starts the server.
"""
from __future__ import annotations

import os
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


if __name__ == "__main__":
    _load_dotenv(Path(__file__).resolve().parent / ".env")
    from fantia_sakura.__main__ import main

    main()
