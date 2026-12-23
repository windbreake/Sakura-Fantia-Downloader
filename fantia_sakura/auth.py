"""Authentication helpers: Fantia session storage, browser CDP import, cookie import."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from .config import Config
from .fantia import AuthError, FantiaClient
from .store import now_iso


def _write_session(cfg: Config, cookies: dict[str, str], user: dict[str, Any], method: str) -> None:
    cfg.ensure_dirs()
    safe_user = {
        k: user.get(k)
        for k in ("id", "name", "nickname", "email")
        if k in (user or {})
    }
    payload = {
        "saved_at": now_iso(),
        "login_method": method,
        "cookies": cookies,
        "user": safe_user,
    }
    tmp = cfg.session_file.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, cfg.session_file)


def load_session_data(cfg: Config) -> dict[str, Any]:
    try:
        data = json.loads(cfg.session_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def make_client(
    cfg: Config,
    cookies: dict[str, str] | None = None,
    listener: Callable[..., Any] | None = None,
) -> FantiaClient:
    if cookies is None:
        cookies = load_session_data(cfg).get("cookies") or {}
    return FantiaClient(
        cookies,
        proxy=cfg.proxy,
        api_interval=cfg.api_interval,
        download_interval=cfg.download_interval,
        listener=listener,
    )


def validate_and_save(cfg: Config, cookies: dict[str, str], method: str) -> dict[str, Any]:
    if not cookies.get("_session_id"):
        raise AuthError("没有找到 Fantia 登录会话（_session_id）")
    client = make_client(cfg, cookies)
    user = client.me()
    fresh = client.cookies()
    _write_session(cfg, fresh or cookies, user, method)
    return user


def parse_cookie_input(text: str) -> dict[str, str]:
    text = (text or "").strip()
    if not text:
        return {}
    if "\n" in text and "=" not in text.splitlines()[0]:
        text = "".join(text.split())
    cookies: dict[str, str] = {}
    if "=" not in text:
        if text.startswith("_"):
            return {}
        return {"_session_id": text.strip().strip('"')}
    for part in text.split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"')
        if k:
            cookies[k] = v
    return cookies


def _local_no_proxy() -> list[str]:
    host = urlparse(os.environ.get("FANTIA_CDP_URL", "http://127.0.0.1:9222")).hostname or "127.0.0.1"
    return [host, "127.0.0.1", "localhost", "::1"]


def _cdp_json(url: str, timeout: float = 3.0) -> Any:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def cdp_available(cdp_url: str) -> bool:
    try:
        _cdp_json(cdp_url.rstrip("/") + "/json/version", timeout=1.5)
        return True
    except Exception:
        return False


def cookies_from_cdp(cdp_url: str) -> dict[str, str]:
    try:
        import websocket  # type: ignore
    except Exception as e:  # pragma: no cover - optional dependency
        raise AuthError("读取浏览器会话需要安装 websocket-client") from e

    base = cdp_url.rstrip("/")
    try:
        version = _cdp_json(base + "/json/version")
    except Exception as e:
        raise AuthError(
            "无法连接浏览器调试端口。请在默认浏览器打开 Fantia 登录后按 README 启动调试端口，"
            "或直接粘贴 Cookie。"
        ) from e

    ws_urls: list[str] = []
    if version.get("webSocketDebuggerUrl"):
        ws_urls.append(version["webSocketDebuggerUrl"])
    try:
        for target in _cdp_json(base + "/json/list"):
            if target.get("webSocketDebuggerUrl"):
                ws_urls.append(target["webSocketDebuggerUrl"])
    except Exception:
        pass
    last_err: Exception | None = None
    for ws_url in ws_urls:
        ws = None
        try:
            ws = websocket.create_connection(
                ws_url,
                timeout=8,
                suppress_origin=True,
                http_no_proxy=_local_no_proxy(),
            )
            ws.send(json.dumps({"id": 1, "method": "Network.getAllCookies"}))
            for _ in range(60):
                msg = json.loads(ws.recv())
                if msg.get("id") != 1:
                    continue
                if "error" in msg:
                    raise AuthError(str(msg["error"]))
                cookies = (msg.get("result") or {}).get("cookies") or []
                out: dict[str, str] = {}
                for c in cookies:
                    domain = (c.get("domain") or "").lstrip(".")
                    if domain == "fantia.jp" or domain.endswith(".fantia.jp"):
                        name, value = c.get("name"), c.get("value")
                        if name and value is not None:
                            out[name] = value
                if out.get("_session_id"):
                    return out
                raise AuthError("浏览器里没有已登录的 Fantia 会话，请先在浏览器完成登录")
            raise AuthError("读取浏览器 Cookie 超时")
        except AuthError:
            raise
        except Exception as e:
            last_err = e
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass
    raise AuthError(f"读取浏览器会话失败: {last_err}")


def import_from_browser(cfg: Config) -> dict[str, Any]:
    cookies = cookies_from_cdp(cfg.browser_cdp_url)
    user = validate_and_save(cfg, cookies, "browser-cdp")
    return user


def import_from_cookie_text(cfg: Config, text: str) -> dict[str, Any]:
    cookies = parse_cookie_input(text)
    user = validate_and_save(cfg, cookies, "cookie-paste")
    return user


def open_login_browser(cfg: Config) -> tuple[bool, str]:
    url = cfg.login_url
    try:
        if cfg.browser_cmd:
            subprocess.Popen(cfg.browser_cmd + [url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, "已在配置的浏览器中打开登录页"
        if shutil.which("xdg-open") and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, "已在默认浏览器中打开 Fantia 登录页"
        if webbrowser.open(url):
            return True, "已打开 Fantia 登录页"
        return False, "当前环境无法打开图形浏览器，请手动访问 https://fantia.jp/sessions/signin"
    except Exception as e:
        return False, f"打开浏览器失败: {e}"


def auth_status(cfg: Config, check_live: bool = True) -> dict[str, Any]:
    data = load_session_data(cfg)
    cookies = data.get("cookies") or {}
    result: dict[str, Any] = {
        "logged_in": False,
        "saved": bool(cookies.get("_session_id")),
        "user": data.get("user") or {},
        "saved_at": data.get("saved_at"),
        "login_method": data.get("login_method"),
        "cdp_available": cdp_available(cfg.browser_cdp_url),
        "cdp_url": cfg.browser_cdp_url,
    }
    if not cookies.get("_session_id"):
        return result
    if not check_live:
        result["logged_in"] = True
        return result
    try:
        client = make_client(cfg, cookies)
        user = client.me()
        result["logged_in"] = True
        result["user"] = {
            k: user.get(k) for k in ("id", "name", "nickname", "email") if k in user
        }
        result["followed_fanclub_ids"] = client.followed_fanclub_ids()
        # If Fantia refreshed session cookies, persist them.
        fresh = client.cookies()
        if fresh and fresh.get("_session_id") and fresh.get("_session_id") != cookies.get("_session_id"):
            _write_session(cfg, fresh, user, data.get("login_method") or "refresh")
    except AuthError as e:
        result["error"] = str(e)
    except Exception as e:
        result["error"] = f"无法验证会话: {e}"
    return result
