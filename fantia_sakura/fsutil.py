"""Native desktop helpers: folder picker, file-manager reveal and directory listing.

The web UI runs locally, so it can ask the operating system for a native folder
chooser (KDE's kdialog / Dolphin on Linux, Finder on macOS, Explorer on Windows).
When no graphical session or dialog helper is available, ``pick_folder`` reports
``fallback=True`` so the UI can show its built-in directory browser instead.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

PICKER_TITLE = "选择下载文件夹"
MAX_LISTED_DIRS = 500


def has_gui_session() -> bool:
    if sys.platform.startswith("linux"):
        return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return sys.platform in ("darwin", "win32")


def resolve_start_dir(start: str | None, base: str | Path | None = None) -> Path:
    """Return an existing directory near ``start``, falling back to ``base``/home."""
    base_path = Path(base).expanduser() if base else Path.home()
    raw = str(start or "").strip()
    if raw:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = base_path / path
    else:
        path = base_path
    try:
        path = path.resolve()
    except OSError:
        path = path.absolute()
    if path.is_file():
        path = path.parent
    while not path.exists() and path != path.parent:
        path = path.parent
    if not path.is_dir():
        home = Path.home()
        return home if home.is_dir() else Path("/")
    return path


def _which(*names: str) -> str | None:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


def _is_kde() -> bool:
    desktop = (os.environ.get("XDG_CURRENT_DESKTOP") or "").lower()
    return "kde" in desktop or "plasma" in desktop


def _linux_picker_candidates(start: Path) -> list[list[str]]:
    candidates: list[list[str]] = []
    kdialog = _which("kdialog")
    zenity = _which("zenity")
    yad = _which("yad")
    if kdialog:
        candidates.append([kdialog, "--getexistingdirectory", str(start), "--title", PICKER_TITLE])
    if zenity:
        candidates.append([
            zenity, "--file-selection", "--directory",
            f"--title={PICKER_TITLE}", f"--filename={start}/",
        ])
    if yad:
        candidates.append([
            yad, "--file", "--directory",
            f"--title={PICKER_TITLE}", f"--filename={start}/",
        ])
    if not _is_kde() and len(candidates) > 1 and kdialog:
        # On non-KDE desktops prefer the toolkit-native dialog (zenity/yad).
        candidates = [c for c in candidates if c[0] != kdialog] + [c for c in candidates if c[0] == kdialog]
    return candidates


def pick_folder(start: str | None = None, base: str | Path | None = None) -> dict[str, Any]:
    """Open a native folder chooser and return its result.

    Result keys: ``supported`` (bool), ``path`` (str or None), ``canceled`` (bool),
    ``fallback`` (bool) and optional ``error``.
    """
    start_dir = resolve_start_dir(start, base)
    if not has_gui_session():
        return {
            "supported": False, "fallback": True, "path": None, "canceled": False,
            "error": "当前环境没有图形界面，已切换为应用内文件夹浏览器",
        }

    if sys.platform == "darwin":
        osascript = _which("osascript")
        if not osascript:
            return {"supported": False, "fallback": True, "path": None, "canceled": False,
                    "error": "未找到 osascript，无法打开系统文件夹选择器"}
        escaped = str(start_dir).replace("\\", "\\\\").replace('"', '\\"')
        script = (
            f'set startFolder to POSIX file "{escaped}" as alias\n'
            f'POSIX path of (choose folder with prompt "{PICKER_TITLE}" default location startFolder)'
        )
        commands = [[osascript, "-e", script]]
    elif sys.platform == "win32":
        shell = _which("powershell", "pwsh")
        if not shell:
            return {"supported": False, "fallback": True, "path": None, "canceled": False,
                    "error": "未找到 PowerShell，无法打开系统文件夹选择器"}
        escaped = str(start_dir).replace("'", "''")
        script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
            f"$d.SelectedPath = '{escaped}'; "
            "$d.Description = '选择下载文件夹'; "
            "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $d.SelectedPath }"
        )
        commands = [[shell, "-NoProfile", "-STA", "-Command", script]]
    else:
        commands = _linux_picker_candidates(start_dir)

    if not commands:
        return {
            "supported": False, "fallback": True, "path": None, "canceled": False,
            "error": "未找到可用的系统文件夹选择器（kdialog / zenity / yad），已切换为应用内文件夹浏览器",
        }

    last_error = ""
    for cmd in commands:
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=600,
                check=False,
            )
        except FileNotFoundError:
            last_error = f"未找到 {cmd[0]}"
            continue
        except subprocess.TimeoutExpired:
            return {"supported": True, "fallback": False, "path": None, "canceled": True,
                    "error": "文件夹选择超时"}
        except OSError as e:
            last_error = str(e)
            continue
        if proc.returncode == 0:
            chosen = (proc.stdout or "").strip().splitlines()
            value = chosen[-1].strip() if chosen else ""
            if value:
                try:
                    chosen_path = Path(value).expanduser().resolve()
                except OSError:
                    chosen_path = Path(value).expanduser()
                if chosen_path.is_dir():
                    return {"supported": True, "fallback": False, "path": str(chosen_path), "canceled": False}
                last_error = f"所选路径不是文件夹：{value}"
                continue
            return {"supported": True, "fallback": False, "path": None, "canceled": True}
        # A user cancel normally exits 1 with no stderr. Don't open a second dialog.
        if proc.returncode in (1, 255) and not (proc.stderr or "").strip():
            return {"supported": True, "fallback": False, "path": None, "canceled": True}
        last_error = (proc.stderr or "").strip()[:200] or f"{Path(cmd[0]).name} 退出码 {proc.returncode}"
        # If a dialog actually opened and failed, don't chain popups unless it was a missing display.
        if "display" not in last_error.lower() and "wayland" not in last_error.lower() and "xcb" not in last_error.lower():
            return {"supported": True, "fallback": False, "path": None, "canceled": False, "error": last_error}

    return {
        "supported": False, "fallback": True, "path": None, "canceled": False,
        "error": last_error or "无法打开系统文件夹选择器，已切换为应用内文件夹浏览器",
    }


def open_folder(path: str | None, select: bool = False) -> dict[str, Any]:
    """Open a folder (or reveal a file) in the system file manager."""
    raw = str(path or "").strip()
    if not raw:
        return {"ok": False, "error": "没有可打开的路径"}
    target = Path(raw).expanduser()
    try:
        target = target.resolve()
    except OSError:
        target = target.absolute()
    if not target.exists():
        return {"ok": False, "error": "路径不存在，可能已被移动或删除"}
    is_file = target.is_file()
    folder = target.parent if is_file else target
    if not has_gui_session():
        return {"ok": False, "error": "当前环境没有图形界面，无法打开系统文件管理器"}

    commands: list[list[str]] = []
    if sys.platform == "darwin":
        opener = _which("open")
        if opener:
            commands.append([opener, "-R", str(target)] if is_file else [opener, str(folder)])
    elif sys.platform == "win32":
        explorer = _which("explorer") or "explorer.exe"
        commands.append([explorer, f"/select,{target}"] if is_file else [explorer, str(folder)])
    else:
        if is_file:
            dolphin = _which("dolphin")
            nautilus = _which("nautilus")
            if dolphin:
                commands.append([dolphin, "--select", str(target)])
            if nautilus:
                commands.append([nautilus, "--select", str(target)])
        xdg_open = _which("xdg-open")
        if xdg_open:
            commands.append([xdg_open, str(folder)])
        for candidate in ("dolphin", "thunar", "nautilus", "nemo", "pcmanfm", "caja"):
            exe = _which(candidate)
            if exe and not any(c[0] == exe for c in commands):
                commands.append([exe, str(folder)])

    if not commands:
        return {"ok": False, "error": "未找到可用的文件管理器"}

    last_error = ""
    for cmd in commands:
        try:
            subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return {"ok": True, "path": str(folder), "selected": str(target) if is_file else None}
        except OSError as e:
            last_error = str(e)
    return {"ok": False, "error": f"无法打开文件管理器：{last_error}"}


def list_directories(path: str | None = None, base: str | Path | None = None) -> dict[str, Any]:
    """List immediate sub-directories for the in-app folder browser fallback."""
    current = resolve_start_dir(path, base)
    dirs: list[dict[str, str]] = []
    truncated = False
    try:
        with os.scandir(current) as it:
            children = []
            for entry in it:
                try:
                    if entry.is_dir():
                        children.append(entry.name)
                except OSError:
                    continue
    except OSError as e:
        raise ValueError(f"无法读取文件夹：{e}") from e
    children.sort(key=lambda s: s.casefold())
    for name in children:
        if len(dirs) >= MAX_LISTED_DIRS:
            truncated = True
            break
        dirs.append({"name": name, "path": str(current / name)})
    parent = str(current.parent) if current.parent != current else None
    return {
        "path": str(current),
        "parent": parent,
        "dirs": dirs,
        "truncated": truncated,
        "exists": True,
    }
