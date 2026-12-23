"""Runtime configuration. Everything user-specific comes from the environment."""
from __future__ import annotations

import os
import shlex
from dataclasses import dataclass, field
from pathlib import Path


def _bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Config:
    root: Path
    data_dir: Path
    host: str = "127.0.0.1"
    port: int = 8787
    proxy: str | None = None
    api_interval: float = 0.9
    download_interval: float = 0.25
    cache_ttl_hours: float = 24.0
    sync_interval_minutes: float = 30.0
    scan_unjoined_plans: bool = False
    browser_cdp_url: str = "http://127.0.0.1:9222"
    browser_cmd: list[str] = field(default_factory=list)
    download_root: Path = field(default_factory=Path)
    allow_absolute_paths: bool = True
    login_url: str = "https://fantia.jp/sessions/signin"
    auto_sync_on_start: bool = True
    force_scan_on_start: bool = False

    @classmethod
    def from_env(cls) -> "Config":
        default_root = Path(__file__).resolve().parent.parent
        root = Path(os.environ.get("FANTIA_ROOT", str(default_root))).expanduser().resolve()
        data_dir = Path(os.environ.get("FANTIA_DATA_DIR", str(root / "data"))).expanduser().resolve()
        download_root = Path(
            os.environ.get("FANTIA_DOWNLOAD_ROOT", str(data_dir / "downloads"))
        ).expanduser().resolve()
        browser_cmd_raw = os.environ.get("FANTIA_BROWSER_CMD", "").strip()
        return cls(
            root=root,
            data_dir=data_dir,
            host=os.environ.get("FANTIA_HOST", "127.0.0.1"),
            port=int(os.environ.get("FANTIA_PORT", "8787")),
            proxy=(os.environ.get("FANTIA_PROXY") or "").strip() or None,
            api_interval=float(os.environ.get("FANTIA_API_INTERVAL", "0.9")),
            download_interval=float(os.environ.get("FANTIA_DOWNLOAD_INTERVAL", "0.25")),
            cache_ttl_hours=float(os.environ.get("FANTIA_CACHE_TTL_HOURS", "24")),
            sync_interval_minutes=float(os.environ.get("FANTIA_SYNC_INTERVAL_MINUTES", "30")),
            scan_unjoined_plans=_bool(os.environ.get("FANTIA_SCAN_UNJOINED_PLANS"), False),
            browser_cdp_url=os.environ.get("FANTIA_CDP_URL", "http://127.0.0.1:9222").rstrip("/"),
            browser_cmd=shlex.split(browser_cmd_raw) if browser_cmd_raw else [],
            download_root=download_root,
            allow_absolute_paths=_bool(os.environ.get("FANTIA_ALLOW_ABSOLUTE_PATHS"), True),
            login_url=os.environ.get("FANTIA_LOGIN_URL", "https://fantia.jp/sessions/signin"),
            auto_sync_on_start=_bool(os.environ.get("FANTIA_AUTO_SYNC_ON_START"), True),
            force_scan_on_start=_bool(os.environ.get("FANTIA_FORCE_SCAN_ON_START"), False),
        )

    def ensure_dirs(self) -> None:
        for p in (
            self.data_dir,
            self.data_dir / "raw",
            self.data_dir / "logs",
            self.data_dir / "cache" / "thumbnails",
            self.data_dir / "jobs",
            self.download_root,
        ):
            p.mkdir(parents=True, exist_ok=True)

    @property
    def session_file(self) -> Path:
        return self.data_dir / "session.json"

    @property
    def db_file(self) -> Path:
        return self.data_dir / "sakura.db"

    @property
    def sync_state_file(self) -> Path:
        return self.data_dir / "sync_state.json"

    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def thumb_dir(self) -> Path:
        return self.data_dir / "cache" / "thumbnails"

    @property
    def jobs_dir(self) -> Path:
        return self.data_dir / "jobs"

    @property
    def static_dir(self) -> Path:
        return Path(__file__).resolve().parent / "static"
