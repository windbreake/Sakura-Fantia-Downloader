"""HTTP server and JSON API for Sakura Fantia Downloader."""
from __future__ import annotations

import json
import mimetypes
import os
import re
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__
from .auth import (
    AuthError,
    auth_status,
    import_from_browser,
    import_from_cookie_text,
    load_session_data,
    make_client,
    open_login_browser,
)
from .config import Config
from .downloader import JobManager, resolve_destination, run_download_job
from .fantia import FantiaError
from .fsutil import list_directories, open_folder, pick_folder
from .logbus import LogBus
from .store import Store, now_iso
from .sync import SyncController, SyncScheduler

PLACEHOLDER_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="240" viewBox="0 0 320 240">
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#ffe4ef"/><stop offset="1" stop-color="#f8c7dc"/></linearGradient></defs>
<rect width="320" height="240" rx="18" fill="url(#g)"/>
<g transform="translate(160 120)" fill="#e56a98" opacity=".75">
<circle cx="0" cy="-24" r="17"/><circle cx="23" cy="-7" r="17"/><circle cx="14" cy="20" r="17"/>
<circle cx="-14" cy="20" r="17"/><circle cx="-23" cy="-7" r="17"/><circle cx="0" cy="0" r="9" fill="#fff5fa"/>
</g></svg>"""

EXT_BY_CTYPE = {
    "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif",
    "image/svg+xml": ".svg", "image/avif": ".avif",
}


def sniff_image_type(data: bytes, fallback: str = "") -> str:
    """Fantia's CDN occasionally serves JPEG bytes under an image/png content-type."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:12] in (b"ftypavif", b"ftypavis"):
        return "image/avif"
    return fallback or "application/octet-stream"


def decorate_job(job: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of a job annotated with output existence/size for the UI."""
    out = dict(job)
    result = job.get("result")
    if not isinstance(result, dict):
        return out
    result = dict(result)
    infos: list[dict[str, Any]] = []
    for raw in result.get("outputs") or []:
        p = Path(str(raw)).expanduser()
        info: dict[str, Any] = {
            "path": str(p), "name": p.name, "exists": False, "is_dir": False, "size": None,
        }
        try:
            if p.exists():
                info["exists"] = True
                info["is_dir"] = p.is_dir()
                if not info["is_dir"]:
                    info["size"] = p.stat().st_size
        except OSError:
            info["exists"] = False
        infos.append(info)
    result["output_info"] = infos
    out["result"] = result
    return out


class ThumbnailService:
    """On-demand, politely serialized thumbnail cache.

    - Cached files on disk are served immediately.
    - Misses are serialized through one shared FantiaClient so parallel browser
      image requests can never burst past the configured download interval.
    - If a signed thumbnail URL has expired, the post detail is fetched at most
      once per hour per post (on disk) to obtain a fresh URL, then the thumbnail
      is cached on disk permanently.
    """

    def __init__(self, cfg: Config, store: Store, logs: LogBus):
        self.cfg = cfg
        self.store = store
        self.logs = logs
        self.cache_dir = cfg.thumb_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.post_cache_dir = cfg.data_dir / "cache" / "posts"
        self.post_cache_dir.mkdir(parents=True, exist_ok=True)
        self._fetch_lock = threading.Lock()
        self._cache_lock = threading.Lock()
        self._client = None
        self._client_sig = ""
        self._negative: dict[str, float] = {}
        self._failed_logged: set[str] = set()

    def _read_cache(self, content_id: str) -> tuple[bytes, str] | None:
        for ext in (".jpg", ".png", ".webp", ".gif", ".avif", ".svg"):
            cached = self.cache_dir / f"{content_id}{ext}"
            try:
                if cached.is_file() and cached.stat().st_size > 0:
                    data = cached.read_bytes()
                    ctype = sniff_image_type(
                        data, mimetypes.guess_type(cached.name)[0] or "application/octet-stream"
                    )
                    return data, ctype
            except OSError:
                continue
        return None

    def _write_cache(self, content_id: str, data: bytes, ctype: str) -> None:
        ext = EXT_BY_CTYPE.get(sniff_image_type(data, ctype), ".jpg")
        path = self.cache_dir / f"{content_id}{ext}"
        tmp = path.with_name(path.name + ".tmp")
        with self._cache_lock:
            try:
                tmp.write_bytes(data)
                os.replace(tmp, path)
            except OSError:
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def _get_client(self):
        cookies = load_session_data(self.cfg).get("cookies") or {}
        if not cookies.get("_session_id"):
            return None
        sig = (cookies.get("_session_id") or "") + "|" + (cookies.get("PHPSESSID") or "")
        if self._client is None or sig != self._client_sig:
            self._client = make_client(self.cfg, cookies)
            self._client_sig = sig
        return self._client

    def _post_detail(self, client, post_id: str, fanclub_id: int) -> dict[str, Any] | None:
        cache = self.post_cache_dir / f"{post_id}.json"
        try:
            raw = json.loads(cache.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and time.time() - float(raw.get("fetched_at") or 0) < 3600:
                data = raw.get("data")
                if isinstance(data, dict):
                    return data
        except (OSError, ValueError, TypeError):
            pass
        data = client.api_get_csrf(f"/api/v1/posts/{post_id}", fanclub_id=fanclub_id)
        if isinstance(data, dict) and isinstance(data.get("post"), dict):
            tmp = cache.with_name(cache.name + ".tmp")
            try:
                tmp.write_text(
                    json.dumps({"fetched_at": time.time(), "data": data}, ensure_ascii=False),
                    encoding="utf-8",
                )
                os.replace(tmp, cache)
            except OSError:
                pass
            return data
        return None

    def _try_fetch(self, client, content_id: str, urls: list[str], tried: set[str]) -> tuple[bytes, str] | None:
        for url in urls:
            if not isinstance(url, str) or not url or url in tried:
                continue
            tried.add(url)
            try:
                data, ctype = client.fetch_image(url)
            except Exception:
                continue
            ctype = sniff_image_type(data, ctype.split(";")[0].strip().lower())
            if not ctype.startswith("image/"):
                continue
            self._write_cache(content_id, data, ctype)
            self._negative.pop(content_id, None)
            return data, ctype
        return None

    def get(self, content_id: str) -> tuple[bytes, str] | None:
        hit = self._read_cache(content_id)
        if hit:
            return hit
        neg = self._negative.get(content_id)
        if neg and time.time() - neg < 300:
            return None
        with self._fetch_lock:
            hit = self._read_cache(content_id)
            if hit:
                return hit
            neg = self._negative.get(content_id)
            if neg and time.time() - neg < 300:
                return None
            r = self.store.get_resource(content_id)
            if not r:
                return None
            client = self._get_client()
            if client is None:
                return None
            tried: set[str] = set()
            hit = self._try_fetch(
                client, content_id, [u for u in (r.get("micro_url"), r.get("thumb_url")) if u], tried
            )
            if hit:
                return hit

            # Signed micro URLs (and occasionally post thumbs) expire. Refresh the
            # post detail once per hour and retry with its fresh URLs.
            if r.get("post_id"):
                try:
                    detail = self._post_detail(client, str(r["post_id"]), int(r["fanclub_id"] or 0))
                    post = (detail or {}).get("post") if isinstance(detail, dict) else None
                    urls: list[str] = []
                    if isinstance(post, dict):
                        for c in post.get("post_contents") or []:
                            if str(c.get("id")) != str(content_id):
                                continue
                            photos = c.get("post_content_photos") or []
                            if photos:
                                p0 = photos[0]
                                raw = p0.get("url") if isinstance(p0, dict) else {}
                                if isinstance(raw, dict):
                                    for key in ("thumb", "main", "medium", "large", "original"):
                                        if isinstance(raw.get(key), str):
                                            urls.append(raw[key])
                            micros = c.get("post_content_photos_micro") or []
                            if micros and isinstance(micros[0], str):
                                urls.append(micros[0])
                            break
                        t = post.get("thumb")
                        if isinstance(t, dict):
                            for key in ("medium", "main", "large", "thumb", "thumb_webp"):
                                if isinstance(t.get(key), str):
                                    urls.append(t[key])
                        elif isinstance(t, str):
                            urls.append(t)
                        if isinstance(post.get("thumb_micro"), str):
                            urls.append(post["thumb_micro"])
                    hit = self._try_fetch(client, content_id, urls[:6], tried)
                    if hit:
                        return hit
                except Exception:
                    pass

            self._negative[content_id] = time.time()
            if content_id not in self._failed_logged:
                self._failed_logged.add(content_id)
                self.logs.add("system", "warn", f"缩略图暂不可用：资源 {content_id}")
            return None


class App:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.cfg.ensure_dirs()
        self.store = Store(cfg.db_file)
        self.logs = LogBus(cfg.data_dir / "logs")
        self.jobs = JobManager(cfg)
        self.sync = SyncController(cfg, self.store, logs=self.logs, pause_check=self.jobs.has_active)
        self.scheduler = SyncScheduler(
            cfg, self.sync, busy_check=self.jobs.has_active,
            session_check=self._has_session, logs=self.logs,
        )
        self.thumbs = ThumbnailService(cfg, self.store, self.logs)

    def _has_session(self) -> bool:
        cookies = load_session_data(self.cfg).get("cookies") or {}
        return bool(cookies.get("_session_id"))

    def maybe_auto_sync(self) -> None:
        if not self.cfg.auto_sync_on_start:
            return
        if self._has_session() and not self.sync.is_running():
            # Every application start checks subscriptions (historical months reuse cache).
            self.logs.add("sync", "info", "应用启动：检查已绑定账号的订阅更新")
            self.sync.start(force=self.cfg.force_scan_on_start, trigger="startup")

    def after_bind(self, user: dict[str, Any]) -> dict[str, Any]:
        """Called after a successful account bind: reset stale library on account switch and scan."""
        previous_user_id = self.store.get_meta("last_sync_user_id")
        new_user_id = user.get("id")
        if previous_user_id is not None and str(previous_user_id) != str(new_user_id):
            self.store.clear_library()
            self.logs.add("auth", "info", "检测到绑定了其他账号，已清空旧账号的本地资源库")
        name = user.get("name") or user.get("nickname") or f"用户 {new_user_id}"
        self.logs.add("auth", "success", f"绑定成功：{name}")
        # Every bind triggers an incremental full check of the account's subscriptions.
        return self.sync.start(force=True, trigger="bind")

    def retry_download(self, job_id: str) -> dict[str, Any]:
        """Create and enqueue a new download job from a finished job's parameters."""
        old = self.jobs.get(job_id)
        if old is None:
            raise KeyError(job_id)
        if old.get("kind") != "download":
            raise ValueError("只有下载任务可以重新下载")
        if old.get("status") in ("queued", "running"):
            raise RuntimeError("任务正在进行中，无需重新下载")
        params = old.get("params") if isinstance(old.get("params"), dict) else {}
        ids = [str(x) for x in (params.get("ids") or [])]
        if not ids:
            raise ValueError("原任务没有可重新下载的资源")
        existing = [cid for cid in ids if self.store.get_resource(cid)]
        if not existing:
            raise ValueError("原任务涉及的资源已不在资源库中，请先同步订阅")
        mode = str(params.get("mode") or "zip")
        if mode not in ("zip", "files"):
            mode = "zip"
        destination = str(params.get("destination") or "").strip()
        try:
            resolved = resolve_destination(self.cfg, destination)
        except Exception as e:  # noqa: BLE001
            raise ValueError(str(e)) from e
        job = self.jobs.create(
            "download",
            {
                "ids": existing, "mode": mode, "destination": str(resolved),
                "count": len(existing), "retry_of": job_id,
            },
        )
        new_id = job["id"]
        skipped = len(ids) - len(existing)
        mode_label = "ZIP 打包" if mode == "zip" else "原文件"
        self.logs.add(
            "download", "info",
            f"重新下载任务 {new_id}（来自 {job_id}）：{len(existing)} 项 · {mode_label} → {resolved}"
            + (f"（跳过 {skipped} 项已不在资源库的资源）" if skipped else ""),
        )
        self.jobs.submit(
            job,
            lambda nid=new_id, req=existing, m=mode, dest=str(resolved): run_download_job(
                self.cfg, self.store, self.jobs, nid, req, m, dest, logs=self.logs
            ),
        )
        return job


class Handler(BaseHTTPRequestHandler):
    server_version = "SakuraFantiaDownloader/" + __version__

    @property
    def app(self) -> App:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:  # quiet by default
        if os.environ.get("FANTIA_HTTP_LOG"):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, code: int, body: bytes, ctype: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, data: Any, code: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8", {"Cache-Control": "no-store"})

    def send_error_json(self, message: str, code: int = 400) -> None:
        self.send_json({"ok": False, "error": message}, code)

    def read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length > 2 * 1024 * 1024:
            raise ValueError("请求体过大")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception as e:
            raise ValueError("无效的 JSON 请求") from e
        if not isinstance(data, dict):
            raise ValueError("请求体必须为 JSON 对象")
        return data

    def _serve_static(self, path: str) -> bool:
        static_root = self.app.cfg.static_dir.resolve()
        rel = path.lstrip("/")
        if not rel:
            return False
        candidate = (static_root / rel).resolve()
        try:
            candidate.relative_to(static_root)
        except ValueError:
            return False
        if not candidate.is_file():
            return False
        ctype = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self._send(200, candidate.read_bytes(), ctype, {"Cache-Control": "no-cache"})
        return True

    def do_GET(self) -> None:  # noqa: N802
        try:
            u = urlparse(self.path)
            path = u.path
            qs = parse_qs(u.query)
            app = self.app

            if path == "/" or path == "/index.html":
                index = app.cfg.static_dir / "index.html"
                body = index.read_bytes()
                csp = (
                    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                    "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"
                )
                self._send(200, body, "text/html; charset=utf-8",
                           {"Cache-Control": "no-cache", "Content-Security-Policy": csp})
                return
            if path.startswith("/static/"):
                if self._serve_static(path[len("/static/"):]):
                    return
                self.send_error_json("not found", 404)
                return
            if path == "/api/health":
                self.send_json({"ok": True, "version": __version__, "time": now_iso()})
                return
            if path == "/api/auth/status":
                # Use the saved session here; live validation happens during sync/bind.
                self.send_json({"ok": True, **auth_status(app.cfg, check_live=False)})
                return
            if path == "/api/artists":
                artists = app.store.list_artists()
                total = sum(int(a.get("resource_count") or 0) for a in artists)
                self.send_json({
                    "ok": True,
                    "artists": artists,
                    "total_resources": total,
                    "last_sync_at": app.store.get_meta("last_sync_at"),
                })
                return
            if path == "/api/meta":
                artist = (qs.get("artist") or [""])[0].strip()
                meta = app.store.meta(artist=artist)
                meta.update({
                    "default_destination": str(app.cfg.download_root),
                    "last_sync_at": app.store.get_meta("last_sync_at"),
                })
                self.send_json({"ok": True, **meta})
                return
            if path == "/api/resources":
                def q(name: str) -> str:
                    return (qs.get(name) or [""])[0].strip()
                try:
                    limit = int((qs.get("limit") or ["24"])[0])
                    page = int((qs.get("page") or ["1"])[0])
                    page = max(1, page)
                    limit = max(1, min(limit, 200))
                    offset_raw = (qs.get("offset") or [""])[0]
                    offset = int(offset_raw) if offset_raw else (page - 1) * limit
                except ValueError:
                    limit, page, offset = 24, 1, 0
                data = app.store.query_resources(
                    artist=q("artist"), plan=q("plan"), kind=q("kind"), month=q("month"),
                    tag=q("tag"), q=q("q"), limit=limit, offset=offset,
                )
                data.update({
                    "page": offset // limit + 1,
                    "page_size": limit,
                    "total_pages": max(1, (int(data["total"]) + limit - 1) // limit),
                })
                self.send_json({"ok": True, **data})
                return
            if path == "/api/resource-ids":
                def qid(name: str) -> str:
                    return (qs.get(name) or [""])[0].strip()
                ids = app.store.query_resource_ids(
                    artist=qid("artist"), plan=qid("plan"), kind=qid("kind"),
                    month=qid("month"), tag=qid("tag"), q=qid("q"),
                )
                self.send_json({"ok": True, "ids": ids, "total": len(ids)})
                return
            if path == "/api/sync/status":
                data = app.sync.status()
                data.update({
                    "next_auto_sync_at": app.scheduler.next_run_iso(),
                    "auto_sync_interval_minutes": app.cfg.sync_interval_minutes,
                })
                self.send_json({"ok": True, **data})
                return
            if path == "/api/logs":
                def q(name: str) -> str:
                    return (qs.get(name) or [""])[0].strip()
                try:
                    limit = int(q("limit") or "200")
                except ValueError:
                    limit = 200
                after_raw = q("after")
                try:
                    after = int(after_raw) if after_raw != "" else None
                except ValueError:
                    after = None
                data = app.logs.since(after=after, limit=limit, source=q("source"), level=q("level"))
                self.send_json({"ok": True, **data})
                return
            if path == "/api/jobs":
                try:
                    limit = int((qs.get("limit") or ["100"])[0])
                except ValueError:
                    limit = 100
                limit = max(1, min(limit, 500))
                jobs = [decorate_job(j) for j in app.jobs.list(limit=limit)]
                self.send_json({"ok": True, "jobs": jobs})
                return
            if path.startswith("/api/jobs/"):
                job_id = path[len("/api/jobs/"):].strip("/")
                if "/" in job_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job_id):
                    self.send_error_json("无效任务 ID", 400)
                    return
                job = app.jobs.get(job_id)
                if not job:
                    self.send_error_json("任务不存在", 404)
                    return
                self.send_json({"ok": True, "job": decorate_job(job)})
                return
            if path == "/api/fs/list-dirs":
                current = (qs.get("path") or [""])[0].strip()
                data = list_directories(current or None, base=app.cfg.download_root)
                self.send_json({"ok": True, **data})
                return
            if path.startswith("/api/thumbnail/"):
                cid = unquote(path[len("/api/thumbnail/"):]).strip("/")
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", cid):
                    self.send_error_json("无效资源 ID", 400)
                    return
                result = app.thumbs.get(cid)
                if result is None:
                    self._send(404, PLACEHOLDER_SVG.encode(), "image/svg+xml", {"Cache-Control": "no-store"})
                    return
                body, ctype = result
                self._send(200, body, ctype, {"Cache-Control": "public, max-age=3600"})
                return
            self.send_error_json("not found", 404)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self.send_error_json(f"服务器错误: {e}", 500)

    def do_POST(self) -> None:  # noqa: N802
        try:
            u = urlparse(self.path)
            path = u.path
            app = self.app
            if path == "/api/auth/browser/open":
                ok, message = open_login_browser(app.cfg)
                app.logs.add("auth", "info" if ok else "warn", message)
                self.send_json({"ok": ok, "message": message})
                return
            if path == "/api/auth/import/browser":
                try:
                    user = import_from_browser(app.cfg)
                except AuthError as e:
                    app.logs.add("auth", "warn", f"读取浏览器会话失败：{e}")
                    self.send_error_json(str(e), 400)
                    return
                started = app.after_bind(user)
                self.send_json({"ok": True, "user": user, "sync": started})
                return
            if path == "/api/auth/import/cookie":
                body = self.read_json()
                text = str(body.get("cookie") or body.get("_session_id") or "")
                try:
                    user = import_from_cookie_text(app.cfg, text)
                except AuthError as e:
                    app.logs.add("auth", "warn", f"Cookie 绑定失败：{e}")
                    self.send_error_json(str(e), 400)
                    return
                started = app.after_bind(user)
                self.send_json({"ok": True, "user": user, "sync": started})
                return
            if path == "/api/sync":
                body = self.read_json() if int(self.headers.get("Content-Length") or 0) else {}
                fid = body.get("fanclub_id")
                try:
                    fid = int(fid) if fid not in (None, "") else None
                except (TypeError, ValueError):
                    self.send_error_json("fanclub_id 无效")
                    return
                result = app.sync.start(fanclub_id=fid, force=bool(body.get("force")), trigger="manual")
                self.send_json({"ok": True, **result})
                return
            if path == "/api/download":
                body = self.read_json()
                ids = body.get("ids") or []
                if not isinstance(ids, list) or not ids:
                    self.send_error_json("请先选择至少一个资源")
                    return
                ids = [str(x) for x in ids][:5000]
                mode = str(body.get("mode") or "zip")
                if mode not in ("zip", "files"):
                    self.send_error_json("mode 必须是 zip 或 files")
                    return
                destination = str(body.get("destination") or "").strip()
                try:
                    resolved = resolve_destination(app.cfg, destination)
                except Exception as e:
                    self.send_error_json(str(e))
                    return
                job = app.jobs.create(
                    "download",
                    {"ids": ids, "mode": mode, "destination": str(resolved), "count": len(ids)},
                )
                job_id = job["id"]
                app.logs.add(
                    "download", "info",
                    f"创建下载任务 {job_id}：{len(ids)} 项 · {'ZIP 打包' if mode == 'zip' else '原文件'} → {resolved}",
                )
                app.jobs.submit(
                    job,
                    lambda: run_download_job(
                        app.cfg, app.store, app.jobs, job_id, ids, mode, str(resolved), logs=app.logs
                    ),
                )
                self.send_json({"ok": True, "job": decorate_job(job)})
                return
            if path.startswith("/api/jobs/") and path.endswith("/retry"):
                job_id = path[len("/api/jobs/"):-len("/retry")].strip("/")
                if "/" in job_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job_id):
                    self.send_error_json("无效任务 ID", 400)
                    return
                try:
                    job = app.retry_download(job_id)
                except KeyError:
                    self.send_error_json("任务不存在", 404)
                    return
                except RuntimeError as e:
                    self.send_error_json(str(e), 409)
                    return
                except ValueError as e:
                    self.send_error_json(str(e), 400)
                    return
                self.send_json({"ok": True, "job": decorate_job(job)})
                return
            if path == "/api/fs/pick-folder":
                body = self.read_json()
                start = str(body.get("start") or "").strip()
                result = pick_folder(start or None, base=app.cfg.download_root)
                self.send_json({"ok": True, **result})
                return
            if path == "/api/fs/open-folder":
                body = self.read_json()
                path_value = str(body.get("path") or "").strip()
                result = open_folder(path_value, select=bool(body.get("select")))
                if result.get("ok"):
                    self.send_json({"ok": True, **result})
                else:
                    self.send_error_json(str(result.get("error") or "无法打开文件管理器"), 400)
                return
            self.send_error_json("not found", 404)
        except ValueError as e:
            self.send_error_json(str(e), 400)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self.send_error_json(f"服务器错误: {e}", 500)

    def do_DELETE(self) -> None:  # noqa: N802
        try:
            u = urlparse(self.path)
            path = u.path
            qs = parse_qs(u.query)
            app = self.app
            if path.startswith("/api/jobs/"):
                job_id = path[len("/api/jobs/"):].strip("/")
                if "/" in job_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job_id):
                    self.send_error_json("无效任务 ID", 400)
                    return
                remove_files = (qs.get("files") or ["0"])[0].strip().lower() in ("1", "true", "yes", "on")
                try:
                    result = app.jobs.delete(job_id, remove_files=remove_files)
                except KeyError:
                    self.send_error_json("任务不存在", 404)
                    return
                except RuntimeError as e:
                    self.send_error_json(str(e), 409)
                    return
                removed = result.get("removed_files") or []
                failed = result.get("failed_files") or []
                message = f"已删除下载任务 {job_id}"
                if removed:
                    message += f" 及 {len(removed)} 个本地输出"
                if failed:
                    message += f"（{len(failed)} 个文件未能删除）"
                app.logs.add("download", "warn" if failed else "info", message)
                self.send_json({
                    "ok": True,
                    "deleted": job_id,
                    "removed_files": removed,
                    "failed_files": failed,
                })
                return
            self.send_error_json("not found", 404)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self.send_error_json(f"服务器错误: {e}", 500)


class SakuraServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr: tuple[str, int], app: App):
        self.app = app
        super().__init__(addr, Handler)


def create_app(cfg: Config | None = None) -> App:
    return App(cfg or Config.from_env())


def serve(cfg: Config | None = None, auto_sync: bool = True) -> None:
    cfg = cfg or Config.from_env()
    app = create_app(cfg)
    if auto_sync:
        app.maybe_auto_sync()
    server = SakuraServer((cfg.host, cfg.port), app)
    app.scheduler.start()
    app.logs.add(
        "system", "info",
        f"Sakura Fantia Downloader 已启动：http://{cfg.host}:{cfg.port} · 每 {cfg.sync_interval_minutes:g} 分钟自动同步"
        f"（下载优先，同步会自动让行）",
    )
    print(f"Sakura Fantia Downloader: http://{cfg.host}:{cfg.port}", flush=True)
    print(f"Data directory: {cfg.data_dir}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.scheduler.stop()
        server.server_close()
        app.jobs.shutdown()
