"""CLI entry point: ``python -m fantia_sakura``."""
from __future__ import annotations

import argparse

from . import __version__
from .config import Config
from .server import serve


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="sakura-fantia-downloader",
        description="Sakura Fantia Downloader — self-hostable Fantia subscription library and downloader",
    )
    parser.add_argument("--version", action="version", version=f"Sakura Fantia Downloader {__version__}")
    parser.add_argument("--host", help="listen host (default: FANTIA_HOST or 127.0.0.1)")
    parser.add_argument("--port", type=int, help="listen port (default: FANTIA_PORT or 8787)")
    parser.add_argument("--data-dir", help="data directory (default: FANTIA_DATA_DIR or ./data)")
    parser.add_argument("--no-auto-sync", action="store_true", help="do not scan subscriptions on startup")
    args = parser.parse_args()

    cfg = Config.from_env()
    if args.host:
        cfg.host = args.host
    if args.port:
        cfg.port = args.port
    if args.data_dir:
        from pathlib import Path

        cfg.data_dir = Path(args.data_dir).expanduser().resolve()
        if not cfg.download_root or cfg.download_root == Config.from_env().download_root:
            cfg.download_root = cfg.data_dir / "downloads"
    serve(cfg, auto_sync=not args.no_auto_sync)


if __name__ == "__main__":
    main()
