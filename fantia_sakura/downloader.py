"""Selected-resource downloader: original files or per-post ZIP archives."""
from __future__ import annotations

import json
import mimetypes
import os
import re
import shutil
import threading
import time
import unicodedata
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urljoin, urlsplit

from .auth import load_session_data, make_client
from .config import Config
from .fantia import AuthError, DownloadError, FantiaClient, FantiaError
from .logbus import LogBus
from .store import Store, now_iso

MEDIA_EXTS = {
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif", ".mp4", ".webm",
    ".mov", ".mkv", ".zip", ".rar", ".7z", ".pdf", ".psd",
}


def sanitize_name(name: Any, max_len: int = 90) -> str:
    name = unicodedata.normalize("NFC", str(name or ""))
    name = name.replace("\r", " ").replace("\n", " ")
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]+', "_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    if not name:
        name = "untitled"
    if len(name) > max_len:
        stem, ext = os.path.splitext(name)
        if ext and len(ext) <= 10:
            name = stem[: max_len - len(ext)] + ext
        else:
            name = name[:max_len]
    return name


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    for i in range(2, 10000):
        candidate = path.with_name(f"{stem}_{i}{suffix}")
        if not candidate.exists():
            return candidate
    return path.with_name(f"{stem}_{uuid.uuid4().hex[:6]}{suffix}")


def _atomic_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _ext_from_url(url: str) -> str:
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    ext = os.path.splitext(name)[1].lower()
    return ext if re.fullmatch(r"\.[a-z0-9]{1,7}", ext or "") else ""


def _ext_from_ctype(ctype: str) -> str:
    ctype = (ctype or "").split(";")[0].strip().lower()
    mapping = {
        "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif",
        "image/avif": ".avif", "video/mp4": ".mp4", "video/webm": ".webm",
        "application/zip": ".zip", "application/pdf": ".pdf",
    }
    if ctype in mapping:
        return mapping[ctype]
    return mimetypes.guess_extension(ctype) or ""


def _filename_from_disposition(disp: str) -> str:
    if not disp:
        return ""
    m = re.search(r"filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)", disp)
    if m:
        try:
            return unquote(m.group(1).strip().strip('"'))
        except Exception:
            pass
    m = re.search(r'filename\s*=\s*"?(.*?)"?(?:;|$)', disp)
    return m.group(1).strip() if m else ""


def _photo_candidates(photo: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    raw = photo.get("url") or {}
    if isinstance(raw, dict):
        for key in ("original", "large", "main", "medium", "thumb", "micro"):
            v = raw.get(key)
            if isinstance(v, str) and v.strip():
                urls.append(v.strip())
    # show_original_uri is an HTML viewer endpoint and only a last resort.
    show = photo.get("show_original_uri")
    if isinstance(show, str) and show.strip():
        urls.append(show.strip())
    out, seen = [], set()
    for u in urls:
        full = urljoin("https://fantia.jp/", u)
        if full not in seen:
            seen.add(full)
            out.append(full)
    return out


def comment_to_text(comment: Any) -> str:
    if not comment:
        return ""
    if isinstance(comment, str):
        try:
            data = json.loads(comment)
            if isinstance(data, dict) and isinstance(data.get("ops"), list):
                return "".join(str(op.get("insert") or "") for op in data["ops"] if isinstance(op, dict))
        except ValueError:
            pass
        return comment
    return str(comment)


def _download_one_content(
    client: FantiaClient,
    content: dict[str, Any],
    post: dict[str, Any],
    out_dir: Path,
) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    category = str(content.get("category") or "")
    photos = content.get("post_content_photos") or []
    produced: list[Path] = []

    if category == "photo_gallery":
        if not photos:
            raise DownloadError("图集没有可下载图片（当前账户可能未订阅对应会员方案，或内容已下架）")
        for idx, photo in enumerate(photos, 1):
            candidates = _photo_candidates(photo)
            if not candidates:
                continue
            last_err: Exception | None = None
            for url in candidates:
                ext = _ext_from_url(url) or ".jpg"
                base = sanitize_name(unquote(urlsplit(url).path.rsplit("/", 1)[-1]) or f"photo_{idx:03d}", 70)
                if not os.path.splitext(base)[1]:
                    base += ext
                dest = unique_path(out_dir / f"{idx:03d}_{base}")
                try:
                    _, ctype, _ = client.download_file(url, dest)
                    if not _ext_from_url(dest.name) and ctype.startswith("image/"):
                        new_ext = _ext_from_ctype(ctype)
                        if new_ext:
                            new_dest = dest.with_suffix(new_ext)
                            os.replace(dest, new_dest)
                            dest = new_dest
                    produced.append(dest)
                    last_err = None
                    break
                except AuthError:
                    raise
                except Exception as e:  # try lower-resolution candidate
                    last_err = e
                    try:
                        dest.unlink()
                    except OSError:
                        pass
            if last_err and not produced:
                raise DownloadError(f"图片 {idx} 下载失败: {last_err}")
        if produced:
            return produced
        raise DownloadError("图集图片下载失败（没有生成任何文件）")

    download_uri = content.get("download_uri")
    if download_uri:
        url = urljoin("https://fantia.jp/", str(download_uri))
        filename = sanitize_name(content.get("filename") or "", 100)
        if not filename:
            filename = sanitize_name(unquote(urlsplit(url).path.rsplit("/", 1)[-1]) or f"file_{content.get('id')}", 100)
        if not os.path.splitext(filename)[1]:
            ext = _ext_from_ctype(str(content.get("content_type") or "")) or _ext_from_url(url)
            if ext:
                filename += ext
        dest = unique_path(out_dir / filename)
        try:
            _, ctype, disp = client.download_file(url, dest)
        except AuthError:
            raise
        except Exception as e:
            raise DownloadError(f"文件下载失败: {e}") from e
        disp_name = sanitize_name(_filename_from_disposition(disp), 100) if disp else ""
        if disp_name and disp_name != dest.name:
            if not os.path.splitext(disp_name)[1]:
                ext = os.path.splitext(dest.name)[1] or _ext_from_ctype(ctype)
                disp_name += ext
            new_dest = unique_path(out_dir / disp_name)
            os.replace(dest, new_dest)
            dest = new_dest
        elif not os.path.splitext(dest.name)[1]:
            ext = _ext_from_ctype(ctype)
            if ext:
                new_dest = unique_path(dest.with_suffix(ext))
                os.replace(dest, new_dest)
                dest = new_dest
        produced.append(dest)
        return produced

    # Blog / text-only content: save a readable Markdown file.
    if category == "blog":
        text = comment_to_text(
            content.get("comment") or post.get("blog_comment") or post.get("comment")
        )
        body = (
            f"# {content.get('title') or post.get('title') or ''}\n\n"
            f"Post: https://fantia.jp/posts/{post.get('id')}\n"
            f"Content ID: {content.get('id')}\n\n{text}\n"
        )
        dest = unique_path(out_dir / "content.md")
        dest.write_text(body, encoding="utf-8")
        produced.append(dest)
        return produced
    if category in ("file", "movie", "video", "audio"):
        raise DownloadError("该文件没有可用的下载地址（当前账户可能未订阅对应会员方案，或链接已失效）")
    raise DownloadError("该资源没有可下载的媒体或正文（当前账户可能无权访问）")


def _build_zip(staging_post_dir: Path, zip_path: Path) -> Path:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = zip_path.with_name(zip_path.name + ".part")
    files = sorted(p for p in staging_post_dir.rglob("*") if p.is_file())
    with zipfile.ZipFile(tmp, "w", allowZip64=True) as zf:
        for p in files:
            arc = p.relative_to(staging_post_dir).as_posix()
            ext = p.suffix.lower()
            comp = zipfile.ZIP_STORED if ext in MEDIA_EXTS else zipfile.ZIP_DEFLATED
            zf.write(p, arcname=arc, compress_type=comp)
    with zipfile.ZipFile(tmp, "r") as zf:
        if zf.testzip() is not None:
            raise DownloadError("ZIP 完整性校验失败")
    os.replace(tmp, zip_path)
    return zip_path


def resolve_destination(cfg: Config, destination: str | None) -> Path:
    raw = (destination or "").strip()
    if not raw:
        dest = cfg.download_root
    else:
        dest = Path(raw).expanduser()
        if not dest.is_absolute():
            dest = cfg.download_root / dest
    dest = dest.resolve()
    if not cfg.allow_absolute_paths:
        root = cfg.download_root.resolve()
        try:
            dest.relative_to(root)
        except ValueError as e:
            raise DownloadError(f"目标路径必须位于 {root} 内") from e
    dest.mkdir(parents=True, exist_ok=True)
    return dest


class JobManager:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.cfg.ensure_dirs()
        self._lock = threading.RLock()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fantia-job")
        self._pending_jobs = 0

    def has_active(self) -> bool:
        """True while any download job is queued or running (downloads have priority)."""
        with self._lock:
            return self._pending_jobs > 0

    def _path(self, job_id: str) -> Path:
        return self.cfg.jobs_dir / f"{job_id}.json"

    def create(self, kind: str, params: dict[str, Any]) -> dict[str, Any]:
        job = {
            "id": uuid.uuid4().hex[:12],
            "kind": kind,
            "status": "queued",
            "created_at": now_iso(),
            "started_at": None,
            "finished_at": None,
            "params": params,
            "progress": {"done": 0, "total": 0, "current": ""},
            "result": None,
            "error": None,
        }
        self._save(job)
        return job

    def _save(self, job: dict[str, Any]) -> None:
        with self._lock:
            _atomic_json(self._path(job["id"]), job)

    def update(self, job: dict[str, Any], **changes: Any) -> dict[str, Any]:
        job.update(changes)
        self._save(job)
        return job

    def get(self, job_id: str) -> dict[str, Any] | None:
        p = self._path(job_id)
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def list(self, limit: int = 100) -> list[dict[str, Any]]:
        items = []
        for p in sorted(self.cfg.jobs_dir.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
            if len(items) >= limit:
                break
            try:
                items.append(json.loads(p.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return items

    def delete(self, job_id: str, remove_files: bool = False) -> dict[str, Any]:
        """Remove a finished job record and optionally its output files."""
        with self._lock:
            job = self.get(job_id)
            if job is None:
                raise KeyError(job_id)
            if job.get("status") in ("queued", "running"):
                raise RuntimeError("任务正在进行中，暂时不能删除")
            removed_files: list[str] = []
            failed_files: list[dict[str, str]] = []
            if remove_files:
                result = job.get("result") if isinstance(job.get("result"), dict) else {}
                dest_raw = str(result.get("destination") or "").strip()
                dest_path: Path | None = None
                if dest_raw:
                    try:
                        dest_path = Path(dest_raw).expanduser().resolve()
                    except OSError:
                        dest_path = None
                for raw in result.get("outputs") or []:
                    if not raw:
                        continue
                    try:
                        target = Path(str(raw)).expanduser().resolve()
                    except OSError:
                        continue
                    if dest_path is not None:
                        try:
                            target.relative_to(dest_path)
                        except ValueError:
                            failed_files.append({"path": str(target), "error": "输出路径不在任务目标目录内，已跳过"})
                            continue
                        if target == dest_path:
                            failed_files.append({"path": str(target), "error": "拒绝删除任务目标目录本身"})
                            continue
                    if target == Path(target.anchor) or target == Path.home():
                        failed_files.append({"path": str(target), "error": "拒绝删除受保护路径"})
                        continue
                    try:
                        if target.is_dir():
                            shutil.rmtree(target)
                            removed_files.append(str(target))
                        elif target.exists():
                            target.unlink()
                            removed_files.append(str(target))
                    except OSError as e:
                        failed_files.append({"path": str(target), "error": str(e)})
            staging = self.cfg.jobs_dir / job_id
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            try:
                self._path(job_id).unlink()
            except FileNotFoundError:
                pass
            return {"job": job, "removed_files": removed_files, "failed_files": failed_files}

    def submit(self, job: dict[str, Any], fn: Callable[[], None]) -> None:
        with self._lock:
            self._pending_jobs += 1

        def runner() -> None:
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                self.update(job, status="error", error=str(e), finished_at=now_iso())
            finally:
                with self._lock:
                    self._pending_jobs = max(0, self._pending_jobs - 1)

        self._pool.submit(runner)

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


def run_download_job(
    cfg: Config,
    store: Store,
    jobs: JobManager,
    job_id: str,
    ids: list[str],
    mode: str,
    destination: str | None,
    logs: LogBus | None = None,
) -> None:
    cfg.ensure_dirs()
    log = logs.logger("download") if logs else (lambda *a, **k: None)
    job = jobs.get(job_id)
    if not job:
        return
    jobs.update(job, status="running", started_at=now_iso())
    mode_label = "ZIP 打包" if mode == "zip" else "原文件"
    log(f"开始下载任务 {job_id}：{len(ids)} 项 · {mode_label} → {destination or cfg.download_root}", "info")
    staging_root = cfg.jobs_dir / job_id / "staging"
    if staging_root.exists():
        shutil.rmtree(staging_root, ignore_errors=True)
    staging_root.mkdir(parents=True, exist_ok=True)

    result: dict[str, Any] = {
        "destination": None,
        "mode": mode,
        "outputs": [],
        "downloaded": 0,
        "failed": [],
    }
    try:
        dest_dir = resolve_destination(cfg, destination)
        result["destination"] = str(dest_dir)
        if mode not in ("zip", "files"):
            raise DownloadError("mode 必须是 zip 或 files")
        selected: list[dict[str, Any]] = []
        for cid in ids:
            r = store.get_resource(str(cid))
            if r:
                selected.append(r)
            else:
                result["failed"].append({"id": str(cid), "error": "资源不存在，请先同步"})
        if not selected:
            raise DownloadError("没有可下载的资源")
        cookies = load_session_data(cfg).get("cookies") or {}
        if not cookies.get("_session_id"):
            raise AuthError("尚未绑定 Fantia 账户，请先绑定账户")
        client = make_client(cfg, cookies)

        groups: dict[str, list[dict[str, Any]]] = {}
        for r in selected:
            groups.setdefault(str(r["post_id"]), []).append(r)

        total = len(selected)
        done = 0
        jobs.update(job, progress={"done": 0, "total": total, "current": ""})

        for post_id, group in groups.items():
            artist = group[0].get("artist_name") or f"fanclub_{group[0]['fanclub_id']}"
            fanclub_id = int(group[0]["fanclub_id"])
            jobs.update(job, progress={"done": done, "total": total, "current": f"读取帖子 {post_id}"})
            try:
                detail = client.api_get_csrf(f"/api/v1/posts/{post_id}", fanclub_id=fanclub_id)
                post = detail.get("post") if isinstance(detail, dict) else None
                if not isinstance(post, dict):
                    raise FantiaError(f"帖子 {post_id} 返回结构异常")
            except Exception as e:  # noqa: BLE001
                log(f"读取帖子 {post_id} 失败：{e}", "warn")
                for r in group:
                    result["failed"].append({"id": r["content_id"], "error": str(e)})
                    done += 1
                jobs.update(job, progress={"done": done, "total": total, "current": ""})
                continue

            post_title = post.get("title") or group[0].get("post_title") or f"post_{post_id}"
            post_stage = staging_root / f"post_{post_id}"
            post_stage.mkdir(parents=True, exist_ok=True)
            post_ok = 0
            for r in group:
                content_id = str(r["content_id"])
                jobs.update(job, progress={"done": done, "total": total, "current": r.get("title") or content_id})
                content = None
                for c in post.get("post_contents") or []:
                    if str(c.get("id")) == content_id:
                        content = c
                        break
                if content is None:
                    log(f"资源 {content_id} 在帖子 {post_id} 中不存在（可能已下架或无权限）", "warn")
                    result["failed"].append({"id": content_id, "error": "帖子详情中未找到该资源（可能已下架或无权限）"})
                    done += 1
                    jobs.update(job, progress={"done": done, "total": total, "current": ""})
                    continue
                content_title = str(content.get("title") or content_id)
                log(f"下载中：{content_title}", "info")
                content_dir = post_stage / f"{content_id}_{sanitize_name(content.get('title') or content_id, 60)}"
                try:
                    try:
                        files = _download_one_content(client, content, post, content_dir)
                    except DownloadError:
                        # Signed URLs can expire; refresh post detail once and retry.
                        time.sleep(0.4)
                        detail = client.api_get_csrf(f"/api/v1/posts/{post_id}", fanclub_id=fanclub_id)
                        fresh_post = detail.get("post") if isinstance(detail, dict) else None
                        fresh_content = None
                        if isinstance(fresh_post, dict):
                            for c in fresh_post.get("post_contents") or []:
                                if str(c.get("id")) == content_id:
                                    fresh_content = c
                                    break
                        if not fresh_content:
                            raise
                        files = _download_one_content(client, fresh_content, fresh_post, content_dir)
                    if files:
                        post_ok += 1
                        result["downloaded"] += 1
                        log(f"完成：{content_title}（{len(files)} 个文件）", "success")
                    else:
                        result["failed"].append({"id": content_id, "error": "没有生成文件"})
                        log(f"失败：{content_title}：没有生成文件", "warn")
                except Exception as e:  # noqa: BLE001
                    result["failed"].append({"id": content_id, "error": str(e)})
                    log(f"失败：{content_title}：{e}", "error")
                done += 1
                jobs.update(job, progress={"done": done, "total": total, "current": ""})

            if post_ok == 0:
                shutil.rmtree(post_stage, ignore_errors=True)
                continue
            try:
                if mode == "zip":
                    zip_name = sanitize_name(f"{artist}_{post_id}_{post_title}", 110) + ".zip"
                    zip_path = unique_path(dest_dir / zip_name)
                    _build_zip(post_stage, zip_path)
                    result["outputs"].append(str(zip_path))
                else:
                    artist_dir = dest_dir / sanitize_name(artist, 70)
                    post_dir = unique_path(artist_dir / sanitize_name(f"{post_id}_{post_title}", 90))
                    post_dir.mkdir(parents=True, exist_ok=True)
                    for child in post_stage.iterdir():
                        if child.is_dir():
                            shutil.move(str(child), str(post_dir / child.name))
                        else:
                            shutil.move(str(child), str(post_dir / child.name))
                    result["outputs"].append(str(post_dir))
                shutil.rmtree(post_stage, ignore_errors=True)
            except Exception as e:  # noqa: BLE001
                result["failed"].append({"id": f"post:{post_id}", "error": f"整理输出失败: {e}"})

        if result["downloaded"] and not result["failed"]:
            status = "complete"
        elif result["downloaded"]:
            status = "partial"
        else:
            status = "error"
        log(
            f"下载任务 {job_id} 结束：成功 {result['downloaded']} 项 / 失败 {len(result['failed'])} 项"
            + (f" · 输出 {len(result['outputs'])} 个" if result["outputs"] else ""),
            "success" if status == "complete" else ("warn" if status == "partial" else "error"),
        )
        jobs.update(
            job,
            status=status,
            finished_at=now_iso(),
            result=result,
            error=None if result["downloaded"] else "没有资源下载成功",
            progress={"done": total, "total": total, "current": ""},
        )
    except Exception as e:  # noqa: BLE001
        result["failed"].append({"id": "job", "error": str(e)})
        log(f"下载任务 {job_id} 失败：{e}", "error")
        jobs.update(
            job,
            status="error",
            finished_at=now_iso(),
            result=result,
            error=str(e),
            progress={"done": job.get("progress", {}).get("done", 0), "total": len(ids), "current": ""},
        )
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)
