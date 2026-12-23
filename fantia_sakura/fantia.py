"""Thin Fantia HTTP client. No creator IDs or credentials are hard-coded."""
from __future__ import annotations

import json
import os
import random
import re
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin

import requests

BASE = "https://fantia.jp"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36"
)


class FantiaError(RuntimeError):
    pass


class AuthError(FantiaError):
    pass


class DownloadError(FantiaError):
    pass


class RateLimitError(FantiaError):
    """Fantia kept returning HTTP 429 even after backing off; stop the task."""


def load_session_file(path: Path) -> dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    cookies = data.get("cookies") or {}
    if not isinstance(cookies, dict):
        return {}
    return {str(k): str(v) for k, v in cookies.items() if v is not None}


class FantiaClient:
    def __init__(
        self,
        cookies: dict[str, str] | None = None,
        proxy: str | None = None,
        api_interval: float = 0.9,
        download_interval: float = 0.25,
        listener: Callable[..., Any] | None = None,
    ):
        self.s = requests.Session()
        self.s.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept-Language": "ja,zh-CN;q=0.8,en-US;q=0.7,en;q=0.5",
                "Accept": "application/json, text/plain, */*",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": BASE + "/",
            }
        )
        for k, v in (cookies or {}).items():
            self.s.cookies.set(k, v, domain=".fantia.jp", path="/")
        self.proxy = proxy or None
        self.proxies = {"http": self.proxy, "https": self.proxy} if self.proxy else None
        self.api_interval = max(0.0, float(api_interval))
        self.download_interval = max(0.0, float(download_interval))
        self.listener = listener
        self._last_api = 0.0
        self._last_dl = 0.0
        self._csrf: dict[int | None, str] = {}

    def _notify(self, message: str, level: str = "warn") -> None:
        if not self.listener:
            return
        try:
            self.listener(message, level)
        except Exception:
            pass

    def cookies(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for c in self.s.cookies:
            if "fantia.jp" in (c.domain or "") and c.name and c.value:
                out[c.name] = c.value
        return out

    def _throttle(self, kind: str) -> None:
        interval = self.api_interval if kind == "api" else self.download_interval
        if interval > 0:
            # Small jitter avoids a perfectly regular request cadence.
            interval *= random.uniform(0.9, 1.18)
        last = self._last_api if kind == "api" else self._last_dl
        wait = interval - (time.monotonic() - last)
        if wait > 0:
            time.sleep(wait)
        if kind == "api":
            self._last_api = time.monotonic()
        else:
            self._last_dl = time.monotonic()

    def _request(self, method: str, url: str, kind: str = "api", **kw):
        retry_statuses = {429, 500, 502, 503, 504}
        attempts = 4 if kind == "api" else 3
        last_err = None
        timeout = kw.pop("timeout", 60)
        for attempt in range(1, attempts + 1):
            self._throttle(kind)
            try:
                r = self.s.request(
                    method, url, proxies=self.proxies, timeout=timeout, **kw
                )
            except requests.RequestException as e:
                last_err = e
                if attempt >= attempts:
                    break
                time.sleep(min(20, 3 * attempt))
                continue
            if r.status_code in retry_statuses:
                if attempt >= attempts:
                    if r.status_code == 429:
                        raise RateLimitError("Fantia 请求过于频繁 (HTTP 429)，已停止本次同步，请稍后再试")
                    raise DownloadError(f"HTTP {r.status_code}: {url}")
                try:
                    wait = float(r.headers.get("Retry-After") or 0)
                except ValueError:
                    wait = 0
                if r.status_code == 429:
                    # Back off strongly and slow down all subsequent API calls.
                    self.api_interval = min(3.0, max(self.api_interval, 0.9) * 1.4)
                    base_wait = min(120, 20 * attempt)
                    self._notify(f"遇到 Fantia 限流 (429)，等待 {base_wait:g} 秒后重试（第 {attempt}/{attempts - 1} 次）", "warn")
                else:
                    base_wait = min(30, 4 * attempt)
                wait = max(wait, base_wait)
                r.close()
                time.sleep(wait)
                continue
            if r.status_code in (401, 403):
                if kind == "dl" or r.status_code == 403:
                    raise DownloadError(f"HTTP {r.status_code}: {url}")
                raise AuthError(f"HTTP {r.status_code}: {url}")
            if r.status_code >= 400:
                body = ""
                try:
                    body = r.text[:200]
                except Exception:
                    pass
                r.close()
                raise DownloadError(f"HTTP {r.status_code} {url} {body}")
            return r
        raise FantiaError(f"网络请求失败: {url}: {last_err}")

    def html_get(self, path_or_url: str, **kw):
        url = path_or_url if path_or_url.startswith("http") else BASE + path_or_url
        old_accept = self.s.headers.get("Accept")
        old_xhr = self.s.headers.get("X-Requested-With")
        self.s.headers["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
        self.s.headers.pop("X-Requested-With", None)
        try:
            return self._request("GET", url, kind="api", **kw)
        finally:
            if old_accept is not None:
                self.s.headers["Accept"] = old_accept
            if old_xhr is not None:
                self.s.headers["X-Requested-With"] = old_xhr

    def get_csrf(self, fanclub_id: int | None = None, refresh: bool = False) -> str:
        key = int(fanclub_id) if fanclub_id is not None else None
        if not refresh and self._csrf.get(key):
            return self._csrf[key]
        path = f"/fanclubs/{key}" if key is not None else "/"
        r = self.html_get(path)
        m = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', r.text)
        if not m:
            raise AuthError("无法获取 Fantia CSRF token（会话可能已失效）")
        self._csrf[key] = m.group(1)
        return m.group(1)

    def api_get(self, path_or_url: str, **kw) -> Any:
        url = path_or_url if path_or_url.startswith("http") else BASE + path_or_url
        try:
            r = self._request("GET", url, kind="api", **kw)
        except DownloadError as e:
            # A 403 JSON request usually means an expired session/CSRF.
            if "HTTP 403" in str(e):
                raise AuthError(str(e)) from e
            raise
        ctype = r.headers.get("content-type", "")
        if "json" not in ctype:
            txt = r.text[:200].replace("\n", " ")
            raise AuthError(f"API 未返回 JSON（可能未登录或已过期）: {txt}")
        data = r.json()
        if isinstance(data, dict) and data.get("redirect_to"):
            raise AuthError(f"需要登录: {data.get('redirect_to')}")
        return data

    def api_get_csrf(self, path_or_url: str, fanclub_id: int | None = None, **kw) -> Any:
        token = self.get_csrf(fanclub_id)
        headers = dict(kw.pop("headers", {}) or {})
        headers.setdefault("X-CSRF-Token", token)
        headers.setdefault("X-Requested-With", "XMLHttpRequest")
        headers.setdefault("Accept", "application/json, text/plain, */*")
        if fanclub_id is not None:
            headers.setdefault("Referer", f"{BASE}/fanclubs/{fanclub_id}")
        return self.api_get(path_or_url, headers=headers, **kw)

    def me(self) -> dict[str, Any]:
        data = self.api_get("/api/v1/me")
        if not isinstance(data, dict):
            raise AuthError("无效的账号响应")
        user = data.get("current_user") or data.get("user") or data
        if not isinstance(user, dict) or not user.get("id"):
            raise AuthError("Fantia 登录已失效")
        return user

    def followed_fanclub_ids(self) -> list[int]:
        data = self.api_get("/api/v1/me/fanclubs")
        if not isinstance(data, dict) or not data.get("result", True):
            raise AuthError("无法读取关注的订阅列表，请重新登录")
        ids = data.get("fanclub_ids") or []
        return [int(x) for x in ids]

    def download_file(self, url: str, dest: Path) -> tuple[int, str, str]:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        headers = {
            "Accept": "*/*",
            "Referer": BASE + "/",
            "X-Requested-With": "",
        }
        r = self._request("GET", url, kind="dl", stream=True, headers=headers, timeout=120)
        try:
            ctype = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
            if ctype in ("text/html", "application/json"):
                snippet = r.raw.read(200, decode_content=True) if hasattr(r, "raw") else b""
                raise DownloadError(f"下载返回非文件内容 {ctype}: {snippet[:100]!r}")
            total = 0
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(chunk_size=256 * 1024):
                    if chunk:
                        f.write(chunk)
                        total += len(chunk)
                f.flush()
                os.fsync(f.fileno())
            if total == 0:
                raise DownloadError("下载文件为空")
            os.replace(tmp, dest)
            return total, ctype, r.headers.get("content-disposition", "")
        except Exception:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        finally:
            r.close()

    def fetch_image(self, url: str) -> tuple[bytes, str]:
        r = self._request(
            "GET",
            url,
            kind="dl",
            stream=True,
            headers={"Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8", "X-Requested-With": ""},
            timeout=30,
        )
        try:
            ctype = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
            if not ctype.startswith("image/"):
                raise DownloadError(f"缩略图不是图片: {ctype}")
            data = r.content
            if not data:
                raise DownloadError("缩略图为空")
            return data, ctype
        finally:
            r.close()
