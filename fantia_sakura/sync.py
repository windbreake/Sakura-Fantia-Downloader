"""Polite, resumable sync of followed Fantia creators, joined plans and resources.

Design goals:
- Never crawl every historical month again on each start / 30-minute refresh.
  Historical months are treated as immutable once complete; only the most recent
  three months and missing/incomplete months are fetched live.
- Only plans the account has actually joined are scanned. Unjoined paid plans
  stay visible as tiers but their locked history is not crawled.
- A single sync thread, conservative request pacing and a hard stop on repeated
  HTTP 429 keep the account safe.
- Downloads always win: the sync yields between requests while a download job is
  active, so syncing never competes with downloads for requests or bandwidth.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable

from .auth import load_session_data, make_client
from .config import Config
from .fantia import AuthError, FantiaClient, FantiaError, RateLimitError
from .logbus import LogBus
from .store import Store, classify_kind, now_iso

RECENT_MONTHS = 3


def _atomic_json(path: Path, obj: Any) -> None:
    tmp = path.with_name(path.name + ".tmp")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def parse_available_months(html: str, plan_id: int) -> dict[str, int]:
    """Return {YYYYMM: count} for one plan from the backnumbers sidebar."""
    pat = re.compile(
        r'href="/fanclubs/\d+/backnumbers\?month=(\d{6})&(?:amp;)?plan=(\d+)"[^>]*>'
        r'(?:(?!</a>).)*?<span>\s*\d{4}年\d{2}月\((\d+)\)\s*</span>',
        re.S,
    )
    out: dict[str, int] = {}
    for m in pat.finditer(html or ""):
        if int(m.group(2)) == int(plan_id):
            out[m.group(1)] = int(m.group(3))
    if out:
        return out
    # Markup fallback still requires a month/count label inside the link. Some
    # pages also have a generic "view backnumbers" link whose URL carries the
    # current month even when the selected tier has no posts for that month.
    anchor_pat = re.compile(
        r'<a\b[^>]*href="[^"]*month=(\d{6})&(?:amp;)?plan=(\d+)[^"]*"'
        r'[^>]*>(.*?)</a>',
        re.S | re.I,
    )
    for m in anchor_pat.finditer(html or ""):
        if int(m.group(2)) != int(plan_id):
            continue
        label = re.sub(r"<[^>]+>", " ", m.group(3))
        count = re.search(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\((\d+)\)", label)
        if count:
            out[m.group(1)] = int(count.group(1))
    return out


def _first_url(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("medium", "main", "large", "thumb", "thumb_webp", "ogp", "original"):
            v = value.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
    return ""


def _resource_row(
    fanclub_id: int,
    content: dict[str, Any],
    post: dict[str, Any],
    month: str,
) -> dict[str, Any]:
    plan = content.get("plan") or {}
    parent = content.get("parent_post") or {}
    micros = content.get("post_content_photos_micro") or []
    micro_url = ""
    if isinstance(micros, list) and micros:
        first = micros[0]
        if isinstance(first, str):
            micro_url = first
        elif isinstance(first, dict):
            micro_url = _first_url(first)
        elif isinstance(first, list) and first:
            micro_url = str(first[0])
    thumb_url = _first_url(post.get("thumb")) or str(post.get("thumb_micro") or "")
    filename = str(content.get("filename") or "")
    content_type = str(content.get("content_type") or "")
    category = str(content.get("category") or "")
    kind = classify_kind(category, content_type, filename)
    return {
        "content_id": str(content.get("id")),
        "fanclub_id": int(fanclub_id),
        "post_id": str(content.get("post_id") or post.get("id")),
        "title": content.get("title") or post.get("title") or "",
        "post_title": post.get("title") or parent.get("title") or "",
        "category": category,
        "content_type": content_type,
        "kind": kind,
        "filename": filename,
        "file_size": int(content.get("file_size") or 0),
        "plan_id": int(plan.get("id") or 0),
        "plan_price": int(plan.get("price") or 0),
        "plan_name": plan.get("name") or "",
        "month": month,
        "posted_at": post.get("posted_at") or parent.get("date") or "",
        "parent_url": parent.get("url") or f"/posts/{content.get('post_id') or post.get('id')}",
        "thumb_url": thumb_url,
        "micro_url": micro_url,
        "micro_count": len(micros) if isinstance(micros, list) else 0,
        "download_uri": content.get("download_uri") or "",
    }


def _recent_cutoff(months: int = RECENT_MONTHS) -> str:
    now = datetime.now()
    total = now.year * 12 + (now.month - 1) - (months - 1)
    return f"{total // 12:04d}{total % 12 + 1:02d}"


def _cache_fresh(path: Path, ttl_hours: float) -> bool:
    if ttl_hours <= 0:
        return False
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        return False
    return age <= ttl_hours * 3600


def _marker_fresh(fetched_at: str, ttl_hours: float) -> bool:
    if ttl_hours <= 0 or not fetched_at:
        return False
    try:
        dt = datetime.fromisoformat(fetched_at)
    except ValueError:
        return False
    if dt.tzinfo is None:
        age = time.time() - dt.timestamp()
    else:
        age = datetime.now(dt.tzinfo).timestamp() - dt.timestamp()
    return 0 <= age <= ttl_hours * 3600


def _iso_from_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def _read_local_month(cfg: Config, plan_id: int, month: str) -> tuple[list[tuple[int, dict[str, Any]]], bool, float]:
    """Load cached monthly pages from disk without touching the network.

    Returns (pages, complete, newest_mtime). A month is complete only when the
    final cached page explicitly reports ``exist_next == False``.
    """
    pages: list[tuple[int, dict[str, Any]]] = []
    newest = 0.0
    page = 1
    complete = False
    while page <= 200:
        path = cfg.raw_dir / f"backnumbers_{plan_id}_{month}_p{page}.json"
        if not path.is_file():
            break
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            break
        if not isinstance(data, dict) or not isinstance(data.get("backnumber"), dict):
            break
        try:
            newest = max(newest, path.stat().st_mtime)
        except OSError:
            pass
        pages.append((page, data))
        if not data["backnumber"].get("exist_next"):
            complete = True
            break
        page += 1
    if pages and not complete:
        # No further page file exists and the last page expected another page.
        complete = False
    return pages, complete, newest


def _is_plan_joined(plan: dict[str, Any]) -> bool:
    status = str(((plan.get("order") or {}).get("status")) or "")
    price = int(plan.get("price") or 0)
    return status == "joined" or price == 0


class _PostTimeline(HTMLParser):
    """Read each post card's displayed publication date and pagination links."""

    def __init__(self, fanclub_id: int):
        super().__init__()
        self.fanclub_id = fanclub_id
        self.post_ids: list[int] = []
        self.dates: list[str] = []
        self.has_next = False
        self._date_tag = ""
        self._date_depth = 0
        self._date_parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a":
            href = attrs.get("href") or ""
            match = re.fullmatch(r"/posts/(\d+)", href)
            if match and "link-block" in set((attrs.get("class") or "").split()) and int(match.group(1)) not in self.post_ids:
                self.post_ids.append(int(match.group(1)))
            if href.startswith(f"/fanclubs/{self.fanclub_id}/posts?") and "next" in (attrs.get("rel") or "").split():
                self.has_next = True
        classes = set((attrs.get("class") or "").split())
        if "post-date" in classes and not self._date_depth:
            self._date_tag = tag
            self._date_depth = 1
            self._date_parts = []
        elif self._date_depth and tag == self._date_tag:
            self._date_depth += 1

    def handle_data(self, data):
        if self._date_depth:
            self._date_parts.append(data)

    def handle_endtag(self, tag):
        if self._date_depth and tag == self._date_tag:
            self._date_depth -= 1
            if self._date_depth == 0:
                date = re.search(r"20\d{2}[-/]\d{1,2}[-/]\d{1,2}", " ".join("".join(self._date_parts).split()))
                if date:
                    self.dates.append(date.group(0).replace("/", "-"))


def _timeline_months(client, fanclub_id: int, wait: Callable[[str], None]) -> set[str]:
    """Discover recent months from explicitly newest-first, paginated posts."""
    cutoff = _recent_cutoff()
    months: set[str] = set()
    for page in range(1, 201):
        wait(f"读取订阅 {fanclub_id} 的按时间排序投稿列表")
        response = client.html_get(
            f"/fanclubs/{fanclub_id}/posts?q%5Bs%5D=newer&page={page}"
        )
        if not re.search(r'id="post_search"', response.text):
            raise FantiaError(f"订阅 {fanclub_id} 投稿时间线结构异常")
        parser = _PostTimeline(fanclub_id)
        parser.feed(response.text)
        if not parser.post_ids:
            if not parser.has_next:
                return months
            raise FantiaError(f"订阅 {fanclub_id} 投稿时间线未解析到投稿链接")
        # Fantia renders post cards and their post links in the same order.
        # Pairing the two ordered lists avoids relying on a page's default sort.
        if len(parser.post_ids) != len(parser.dates):
            raise FantiaError(f"订阅 {fanclub_id} 投稿时间线日期解析不完整")
        page_months = {date[:4] + date[5:7] for date in parser.dates}
        months.update(month for month in page_months if month >= cutoff)
        # The request explicitly selected Fantia's newest-first ordering. Read
        # every card on the boundary page, then older pages are outside refresh.
        if parser.dates and min(date[:4] + date[5:7] for date in parser.dates) < cutoff:
            break
        if not parser.has_next:
            break
    else:
        raise FantiaError(f"订阅 {fanclub_id} 投稿时间线超过分页上限")
    return months


def _plans_to_scan(plans: list[dict[str, Any]], scan_unjoined: bool = False) -> list[dict[str, Any]]:
    """Select joined tiers and lower-tier candidates; API visibility is final.

    A higher joined tier can include lower tiers, but tier prices alone cannot
    grant access. Lower tiers are candidates only: their API responses are
    filtered by visible_status/join_status before anything enters the library.
    Unjoined tiers above the highest joined tier remain unscanned.
    """
    if scan_unjoined:
        return list(plans)
    joined = [p for p in plans if p.get("is_joined")]
    if not joined:
        return []
    highest_joined_price = max(int(p.get("price") or 0) for p in joined)
    return [p for p in plans if p.get("is_joined") or int(p.get("price") or 0) < highest_joined_price]


def _rows_from_page(fanclub_id: int, data: dict[str, Any], month: str) -> list[dict[str, Any]]:
    backnumber = data.get("backnumber") if isinstance(data, dict) else None
    if not isinstance(backnumber, dict):
        return []
    rows: list[dict[str, Any]] = []
    for c in backnumber.get("backnumber_contents") or []:
        if not isinstance(c, dict) or not c.get("id"):
            continue
        # Locked / expired backnumbers contain only placeholder metadata and no
        # downloadable media; don't pollute the library with them.
        if c.get("join_status") == "need_purchase":
            continue
        if c.get("visible_status") in ("uncatchable", "expired"):
            continue
        row = _resource_row(fanclub_id, c, backnumber, month)
        if row["content_id"] and row["post_id"]:
            rows.append(row)
    return rows


def run_sync(
    cfg: Config,
    store: Store,
    progress: Callable[[dict[str, Any]], None] | None = None,
    fanclub_id: int | None = None,
    force: bool = False,
    logs: LogBus | None = None,
    should_pause: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    cfg.ensure_dirs()
    log = logs.logger("sync") if logs else (lambda *a, **k: None)
    started_monotonic = time.monotonic()
    state: dict[str, Any] = {
        "status": "running",
        "started_at": now_iso(),
        "finished_at": None,
        "fanclubs_total": 0,
        "fanclubs_done": 0,
        "current_artist": "",
        "current_plan": "",
        "current_month": "",
        "resources_seen": 0,
        "months_network": 0,
        "months_cached": 0,
        "paused_for_download": False,
        "errors": [],
        "message": "准备同步…",
    }

    def emit(**updates: Any) -> None:
        state.update(updates)
        if progress:
            progress(dict(state))

    def wait_for_downloads(context: str) -> None:
        if not should_pause or not should_pause():
            return
        emit(paused_for_download=True, message=f"{context}：等待下载任务完成后再继续…")
        log(f"检测到下载任务进行中，同步暂时让行（暂停于 {context}）", "info")
        while should_pause():
            time.sleep(1.5)
        emit(paused_for_download=False)
        log("下载任务已结束，继续同步", "info")

    emit()
    log("开始检查订阅更新：" + ("实时刷新最近月份（历史月份使用本地缓存）" if force else "复用有效缓存"), "info")
    session = load_session_data(cfg).get("cookies") or {}
    if not session.get("_session_id"):
        state.update(status="error", message="尚未绑定 Fantia 账户")
        if progress:
            progress(dict(state))
        raise AuthError("尚未绑定 Fantia 账户，请先绑定账户")

    def client_log(message: str, level: str = "warn") -> None:
        log(message, level)

    client = make_client(cfg, session)
    try:
        client.listener = client_log  # type: ignore[attr-defined]
    except Exception:
        pass
    try:
        user = client.me()
        followed = client.followed_fanclub_ids()
        if fanclub_id is not None:
            followed = [x for x in followed if int(x) == int(fanclub_id)]
        if not followed:
            emit(status="complete", finished_at=now_iso(), message="账号当前没有关注的订阅", fanclubs_total=0)
            log("账号当前没有关注的订阅", "info")
            return dict(state)
        emit(fanclubs_total=len(followed), message=f"发现 {len(followed)} 个已关注订阅")
        log(f"发现 {len(followed)} 个已关注订阅", "info")

        for idx, fc_id in enumerate(followed, 1):
            fc_id = int(fc_id)
            try:
                wait_for_downloads(f"订阅 {fc_id}")
                emit(current_artist=f"订阅 {fc_id}", current_plan="", current_month="",
                     message=f"读取订阅 {fc_id} 的信息")
                detail = client.api_get(f"/api/v1/fanclubs/{fc_id}")
                fc = detail.get("fanclub") if isinstance(detail, dict) else None
                if not isinstance(fc, dict):
                    raise FantiaError(f"fanclub {fc_id} 返回结构异常")
                raw_plans = fc.get("plans") or []
                plans: list[dict[str, Any]] = []
                for p in raw_plans:
                    if not isinstance(p, dict) or not p.get("id"):
                        continue
                    enriched = dict(p)
                    enriched["is_joined"] = _is_plan_joined(p)
                    plans.append(enriched)
                icon = fc.get("icon") or {}
                cover = fc.get("cover") or {}
                name = fc.get("fanclub_name") or fc.get("name") or f"订阅 {fc_id}"
                creator = fc.get("creator_name") or name
                artist = {
                    "fanclub_id": fc_id,
                    "name": name,
                    "creator_name": creator,
                    "title": fc.get("title") or "",
                    "profile_text": fc.get("comment") or fc.get("profile_text") or "",
                    "icon_url": icon.get("thumb") if isinstance(icon, dict) else "",
                    "cover_url": cover.get("medium") if isinstance(cover, dict) else "",
                    "is_joined": bool(fc.get("is_join") or any(p.get("is_joined") for p in plans)),
                    "followed": True,
                    "posts_count": int(fc.get("posts_count") or 0),
                }
                store.upsert_artist(artist, plans)
                store.update_artist_sync(fc_id, "syncing")
                emit(current_artist=name, message=f"{name}：读取会员档次")

                # Direct subscriptions don't enumerate all tier contents. Scan
                # joined tiers plus lower-tier candidates, then trust Fantia's
                # visible/locked fields before storing each returned resource.
                plans_to_scan = _plans_to_scan(plans, cfg.scan_unjoined_plans)
                # Discover rolling months from actual post dates in explicitly
                # newest-first timeline, not just backnumber sidebar entries.
                timeline_months = _timeline_months(
                    client, fc_id, lambda context: wait_for_downloads(f"{name} · {context}"),
                ) if plans_to_scan else set()
                joined_desc = "、".join(
                    f"{p.get('name') or p.get('id')}{'（未加入）' if not p.get('is_joined') else ''}"
                    for p in plans_to_scan
                ) or "无"
                log(f"{name}：共 {len(plans)} 个会员档次，本次扫描 {len(plans_to_scan)} 个（{joined_desc}）", "info")

                plan_errors: list[str] = []
                recent_cutoff = _recent_cutoff()
                for plan in plans_to_scan:
                    plan_id = int(plan["id"])
                    plan_name = str(plan.get("name") or plan_id).strip()
                    wait_for_downloads(f"{name} · {plan_name}")
                    emit(current_plan=plan_name, current_month="", message=f"{name} · {plan_name}：读取月份列表")
                    try:
                        page_url = f"/fanclubs/{fc_id}/backnumbers?plan={plan_id}"
                        r = client.html_get(page_url)
                        token_m = re.search(r'<meta\s+name="csrf-token"\s+content="([^"]+)"', r.text)
                        if token_m:
                            client._csrf[int(fc_id)] = token_m.group(1)
                        available = parse_available_months(r.text, plan_id)
                        months = sorted(set(available) | timeline_months, reverse=True)
                        if not months:
                            log(f"{name} · {plan_name}：没有可扫描的月份", "info")
                            continue

                        plan_net = plan_cached = plan_rows = plan_new = 0
                        for month in months:
                            emit(current_month=month, message=f"{name} · {plan_name} · {month}")
                            marker = store.get_sync_month(plan_id, month)
                            recent = month >= recent_cutoff
                            local_pages, local_complete, local_mtime = _read_local_month(cfg, plan_id, month)

                            if marker and marker.get("complete"):
                                if recent and (force or not _marker_fresh(marker.get("fetched_at") or "", cfg.cache_ttl_hours)):
                                    mode = "network"
                                else:
                                    mode = "cached"
                            elif local_complete and (
                                not recent or (not force and _cache_fresh(
                                    cfg.raw_dir / f"backnumbers_{plan_id}_{month}_p1.json", cfg.cache_ttl_hours
                                ))
                            ):
                                mode = "local"
                            else:
                                mode = "network"

                            if mode == "cached":
                                if store.plan_month_resource_count(plan_id, month) == 0 and local_complete:
                                    # Account switch cleared the library: rebuild from local cache, no network.
                                    mode = "local"
                                else:
                                    plan_cached += 1
                                    state["months_cached"] += 1
                                    continue

                            if mode == "local":
                                rows_total = 0
                                month_new = 0
                                for _, page_data in local_pages:
                                    rows = _rows_from_page(fc_id, page_data, month)
                                    rows_total += len(rows)
                                    if rows:
                                        existing = store.existing_content_ids([r["content_id"] for r in rows])
                                        store.upsert_resources(rows)
                                        new_count = sum(1 for r in rows if r["content_id"] not in existing)
                                        state["resources_seen"] += len(rows)
                                        month_new += new_count
                                        plan_new += new_count
                                        plan_rows += len(rows)
                                if rows_total or local_complete:
                                    store.mark_sync_month(
                                        plan_id, month, fc_id, len(local_pages), rows_total,
                                        complete=True, source="cache",
                                    )
                                if rows_total:
                                    log(f"{name} · {plan_name} · {month}：从本地缓存导入 {rows_total} 条（新增 {month_new}）", "info")
                                plan_cached += 1
                                state["months_cached"] += 1
                                emit(resources_seen=state["resources_seen"], months_cached=state["months_cached"])
                                continue

                            # mode == "network": fetch pages live, persist raw cache and rows per page.
                            wait_for_downloads(f"{name} · {plan_name} · {month}")
                            page = 1
                            fetched_pages: list[tuple[int, dict[str, Any]]] = []
                            month_rows = 0
                            month_new = 0
                            complete = False
                            try:
                                while page <= 200:
                                    wait_for_downloads(f"{name} · {plan_name} · {month} 第 {page} 页")
                                    api_url = (
                                        f"/api/v1/fanclub/backnumbers/monthly_contents/plan/{plan_id}"
                                        f"/month/{month}?page={page}"
                                    )
                                    data = client.api_get_csrf(api_url, fanclub_id=fc_id)
                                    if not isinstance(data, dict) or not isinstance(data.get("backnumber"), dict):
                                        if page == 1:
                                            store.mark_sync_month(
                                                plan_id, month, fc_id, 1, 0,
                                                complete=True, source="network",
                                            )
                                            plan_net += 1
                                            state["months_network"] += 1
                                            log(f"{name} · {plan_name} · {month}：时间线有投稿，但该档次无可见合集内容", "info")
                                        break
                                    cache_path = cfg.raw_dir / f"backnumbers_{plan_id}_{month}_p{page}.json"
                                    _atomic_json(cache_path, data)
                                    fetched_pages.append((page, data))
                                    rows = _rows_from_page(fc_id, data, month)
                                    if rows:
                                        existing = store.existing_content_ids([r["content_id"] for r in rows])
                                        store.upsert_resources(rows)
                                        new_count = sum(1 for r in rows if r["content_id"] not in existing)
                                        state["resources_seen"] += len(rows)
                                        plan_rows += len(rows)
                                        month_new += new_count
                                        plan_new += new_count
                                        month_rows += len(rows)
                                        emit()
                                    if not data["backnumber"].get("exist_next"):
                                        complete = True
                                        break
                                    page += 1
                            except (AuthError, RateLimitError):
                                raise
                            except Exception as e:  # noqa: BLE001 - record and continue with other months
                                if not fetched_pages:
                                    msg = f"{name} / {plan_name} / {month}: {e}"
                                    plan_errors.append(msg)
                                    state["errors"].append(msg)
                                    log(f"{name} · {plan_name} · {month} 获取失败：{e}", "warn")
                                    emit()
                                    continue
                                # Some pages succeeded; keep them and mark incomplete for retry.
                            if fetched_pages:
                                store.mark_sync_month(
                                    plan_id, month, fc_id, len(fetched_pages), month_rows,
                                    complete=complete, source="network",
                                )
                                plan_net += 1
                                state["months_network"] += 1
                                suffix = "" if complete else "（未完成，下次继续）"
                                log(
                                    f"{name} · {plan_name} · {month}：{len(fetched_pages)} 页 / {month_rows} 条"
                                    f"（新增 {month_new}）{suffix}",
                                    "info",
                                )
                            emit(months_network=state["months_network"])

                        summary_level = "warn" if plan_errors else "info"
                        log(
                            f"{name} · {plan_name}：{len(months)} 个月份，实时刷新 {plan_net} 个 / 复用缓存 {plan_cached} 个"
                            f" · 本次读取 {plan_rows} 条（新增 {plan_new}）",
                            summary_level,
                        )
                    except (AuthError, RateLimitError):
                        raise
                    except Exception as e:  # noqa: BLE001 - continue other plans and report
                        msg = f"{name} / {plan_name}: {e}"
                        plan_errors.append(msg)
                        state["errors"].append(msg)
                        log(f"{name} · {plan_name} 读取失败：{e}", "warn")
                        emit()
                final_status = "partial" if plan_errors else "done"
                store.update_artist_sync(fc_id, final_status, "; ".join(plan_errors))
                if plan_errors:
                    log(f"{name}：同步部分完成，有 {len(plan_errors)} 个方案出现警告", "warn")
                else:
                    log(f"{name}：同步完成", "success")
            except (AuthError, RateLimitError):
                raise
            except Exception as e:  # noqa: BLE001
                store.update_artist_sync(fc_id, "error", str(e))
                state["errors"].append(f"fanclub {fc_id}: {e}")
                log(f"订阅 {fc_id} 同步失败：{e}", "warn")
            emit(fanclubs_done=idx)

        store.set_meta("last_sync_at", now_iso())
        store.set_meta("last_sync_user_id", user.get("id"))
        elapsed = time.monotonic() - started_monotonic
        message = (
            f"同步完成：{len(followed)} 个订阅 · 实时刷新 {state['months_network']} 个月份"
            f" / 复用缓存 {state['months_cached']} 个 · 本次读取 {state['resources_seen']} 条资源"
            + (f"（{len(state['errors'])} 个警告）" if state["errors"] else "")
        )
        emit(
            status="complete", finished_at=now_iso(), current_artist="", current_plan="",
            current_month="", paused_for_download=False, message=message,
        )
        log(f"{message} · 用时 {elapsed:.0f}s", "success" if not state["errors"] else "warn")
        return dict(state)
    except RateLimitError as e:
        store.set_meta("last_sync_error", str(e))
        elapsed = time.monotonic() - started_monotonic
        msg = f"被 Fantia 限流，已停止同步（用时 {elapsed:.0f}s）：{e}"
        emit(status="error", finished_at=now_iso(), current_artist="", current_plan="",
             current_month="", paused_for_download=False, message=msg)
        log(msg, "error")
        raise
    except AuthError as e:
        store.set_meta("last_sync_error", str(e))
        msg = f"登录会话失效，请重新绑定 Fantia 账户：{e}"
        emit(status="error", finished_at=now_iso(), current_artist="", current_plan="",
             current_month="", paused_for_download=False, message=msg)
        log(msg, "error")
        raise
    except Exception as e:
        store.set_meta("last_sync_error", str(e))
        emit(status="error", finished_at=now_iso(), current_artist="", current_plan="",
             current_month="", paused_for_download=False, message=str(e))
        log(f"同步失败：{e}", "error")
        raise


class SyncController:
    """Runs one sync at a time in a background thread and exposes persisted progress.

    Requests received while a scan is running are coalesced into a single pending
    full scan so that a fresh login (possibly with another account) always ends
    with an up-to-date scan.
    """

    def __init__(
        self,
        cfg: Config,
        store: Store,
        logs: LogBus | None = None,
        pause_check: Callable[[], bool] | None = None,
    ):
        self.cfg = cfg
        self.store = store
        self.logs = logs
        self.pause_check = pause_check
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._pending: dict[str, Any] | None = None
        self._state = self._load_state()

    def _load_state(self) -> dict[str, Any]:
        try:
            data = json.loads(self.cfg.sync_state_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if data.get("status") == "running" and not self.is_running():
                    data["status"] = "interrupted"
                    data["message"] = "同步已中断，可重新开始"
                data.setdefault("paused_for_download", False)
                return data
        except (OSError, ValueError):
            pass
        return {"status": "idle", "message": "尚未同步", "resources_seen": 0, "errors": []}

    def _save(self, state: dict[str, Any]) -> None:
        self._state = dict(state)
        try:
            _atomic_json(self.cfg.sync_state_file, self._state)
        except OSError:
            pass

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def has_pending(self) -> bool:
        return self._pending is not None

    def status(self) -> dict[str, Any]:
        if not self.is_running() and self._state.get("status") == "running":
            self._state = self._load_state()
        out = dict(self._state)
        out["queued"] = self._pending is not None
        out["paused_for_download"] = bool(out.get("paused_for_download"))
        return out

    def _spawn_locked(self, fanclub_id: int | None, force: bool, trigger: str) -> None:
        initial = {
            "status": "running",
            "message": "同步任务已开始",
            "trigger": trigger,
            "started_at": now_iso(),
            "finished_at": None,
            "resources_seen": 0,
            "months_network": 0,
            "months_cached": 0,
            "paused_for_download": False,
            "errors": [],
            "fanclubs_total": 0,
            "fanclubs_done": 0,
        }
        self._save(initial)
        task: dict[str, Any] | None = {"fanclub_id": fanclub_id, "force": force, "trigger": trigger}

        def target() -> None:
            nonlocal task
            while task is not None:
                current = task
                try:
                    run_sync(
                        self.cfg,
                        self.store,
                        progress=self._save,
                        fanclub_id=current.get("fanclub_id"),
                        force=bool(current.get("force")),
                        logs=self.logs,
                        should_pause=self.pause_check,
                    )
                except Exception as e:  # noqa: BLE001
                    if self._state.get("status") != "error":
                        s = dict(self._state)
                        s.update(status="error", finished_at=now_iso(), message=str(e))
                        self._save(s)
                with self._lock:
                    task = self._pending
                    self._pending = None
                if task is not None:
                    self._save({
                        "status": "running",
                        "message": "正在执行新的扫描任务…",
                        "trigger": task.get("trigger") or "manual",
                        "started_at": now_iso(),
                        "finished_at": None,
                        "resources_seen": 0,
                        "months_network": 0,
                        "months_cached": 0,
                        "paused_for_download": False,
                        "errors": [],
                        "fanclubs_total": 0,
                        "fanclubs_done": 0,
                    })
            with self._lock:
                self._thread = None

        self._thread = threading.Thread(target=target, name="fantia-sync", daemon=True)
        self._thread.start()

    def start(self, fanclub_id: int | None = None, force: bool = False, trigger: str = "manual") -> dict[str, Any]:
        log = self.logs.logger("sync") if self.logs else (lambda *a, **k: None)
        with self._lock:
            if self.is_running():
                prev = self._pending or {}
                merged_fanclub = fanclub_id if fanclub_id is not None else None
                if prev.get("force") and fanclub_id is None:
                    merged_fanclub = prev.get("fanclub_id")
                self._pending = {
                    "fanclub_id": merged_fanclub,
                    "force": bool(force or prev.get("force")),
                    "trigger": trigger,
                }
                log("已有同步任务正在运行，新请求已排队等待执行", "info")
                return {"started": False, "queued": True, "status": self.status()}
            self._spawn_locked(fanclub_id, force, trigger)
            return {"started": True, "queued": False, "status": self.status()}


class SyncScheduler:
    """Periodic incremental sync (default every 30 minutes), never during downloads."""

    def __init__(
        self,
        cfg: Config,
        sync: SyncController,
        busy_check: Callable[[], bool],
        session_check: Callable[[], bool],
        logs: LogBus | None = None,
    ):
        self.cfg = cfg
        self.sync = sync
        self.busy_check = busy_check
        self.session_check = session_check
        self.logs = logs
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._next_run_ts: float | None = None

    def interval_seconds(self) -> float:
        return max(10.0, float(self.cfg.sync_interval_minutes) * 60.0)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        with self._lock:
            self._next_run_ts = time.time() + self.interval_seconds()
        self._thread = threading.Thread(target=self._run, name="fantia-scheduler", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        log = self.logs.logger("sync") if self.logs else (lambda *a, **k: None)
        while not self._stop.is_set():
            interval = self.interval_seconds()
            next_ts = self._next_run_ts or (time.time() + interval)
            wait = max(1.0, min(30.0, next_ts - time.time()))
            if self._stop.wait(wait):
                break
            if time.time() < (self._next_run_ts or 0):
                continue
            if not self.session_check():
                with self._lock:
                    self._next_run_ts = time.time() + interval
                continue
            if self.busy_check():
                # Downloads have priority; check again shortly after they finish.
                with self._lock:
                    self._next_run_ts = time.time() + 10
                continue
            if self.sync.is_running() or self.sync.has_pending():
                with self._lock:
                    self._next_run_ts = time.time() + 15
                continue
            with self._lock:
                self._next_run_ts = time.time() + interval
            log(f"每 {self.cfg.sync_interval_minutes:g} 分钟自动同步：开始检查订阅更新", "info")
            self.sync.start(force=True, trigger="schedule")

    def next_run_iso(self) -> str | None:
        with self._lock:
            if self._next_run_ts is None:
                return None
            return _iso_from_ts(self._next_run_ts)

    def stop(self) -> None:
        self._stop.set()
