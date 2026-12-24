"""Small, dependency-free SQLite store for creators, plans and resources."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

KIND_LABELS = {
    "image": "图片 / 图集",
    "gif": "GIF 动图",
    "video": "视频",
    "archive": "压缩包",
    "file": "文件",
    "blog": "专栏 / 博客",
    "audio": "音频",
    "other": "其他",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def classify_kind(category: str | None, content_type: str | None, filename: str | None) -> str:
    cat = (category or "").lower()
    ctype = (content_type or "").lower()
    ext = ""
    if filename and "." in filename:
        ext = "." + filename.rsplit(".", 1)[-1].lower()
    if ctype.startswith("video/") or cat in ("video", "movie"):
        return "video"
    if ctype == "image/gif" or ext == ".gif":
        return "gif"
    if ctype.startswith("audio/"):
        return "audio"
    if ctype in ("application/zip", "application/x-zip-compressed", "application/x-rar-compressed", "application/x-7z-compressed") or ext in (".zip", ".rar", ".7z"):
        return "archive"
    if ctype.startswith("image/") or cat in ("photo_gallery", "image", "illustration"):
        return "image"
    if cat == "blog":
        return "blog"
    if cat == "file" or ctype:
        return "file"
    return "other"


SCHEMA = """
CREATE TABLE IF NOT EXISTS artists (
    fanclub_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    creator_name TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    profile_text TEXT NOT NULL DEFAULT '',
    icon_url TEXT NOT NULL DEFAULT '',
    cover_url TEXT NOT NULL DEFAULT '',
    is_joined INTEGER NOT NULL DEFAULT 0,
    followed INTEGER NOT NULL DEFAULT 1,
    posts_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT '',
    last_synced_at TEXT NOT NULL DEFAULT '',
    sync_status TEXT NOT NULL DEFAULT '',
    sync_error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS plans (
    fanclub_id INTEGER NOT NULL,
    plan_id INTEGER NOT NULL,
    price INTEGER NOT NULL DEFAULT 0,
    name TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    limit_count INTEGER NOT NULL DEFAULT 0,
    order_status TEXT NOT NULL DEFAULT '',
    is_joined INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (fanclub_id, plan_id)
);
CREATE TABLE IF NOT EXISTS sync_months (
    plan_id INTEGER NOT NULL,
    month TEXT NOT NULL,
    fanclub_id INTEGER NOT NULL DEFAULT 0,
    pages INTEGER NOT NULL DEFAULT 1,
    resource_count INTEGER NOT NULL DEFAULT 0,
    complete INTEGER NOT NULL DEFAULT 0,
    fetched_at TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (plan_id, month)
);
CREATE TABLE IF NOT EXISTS resources (
    content_id TEXT PRIMARY KEY,
    fanclub_id INTEGER NOT NULL,
    post_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    post_title TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    content_type TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'other',
    filename TEXT NOT NULL DEFAULT '',
    file_size INTEGER NOT NULL DEFAULT 0,
    plan_id INTEGER NOT NULL DEFAULT 0,
    plan_price INTEGER NOT NULL DEFAULT 0,
    plan_name TEXT NOT NULL DEFAULT '',
    month TEXT NOT NULL DEFAULT '',
    posted_at TEXT NOT NULL DEFAULT '',
    parent_url TEXT NOT NULL DEFAULT '',
    thumb_url TEXT NOT NULL DEFAULT '',
    micro_url TEXT NOT NULL DEFAULT '',
    micro_count INTEGER NOT NULL DEFAULT 0,
    download_uri TEXT NOT NULL DEFAULT '',
    synced_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_resources_fanclub ON resources(fanclub_id);
CREATE INDEX IF NOT EXISTS idx_resources_post ON resources(post_id);
CREATE INDEX IF NOT EXISTS idx_resources_plan ON resources(plan_id);
CREATE INDEX IF NOT EXISTS idx_resources_month ON resources(month);
CREATE INDEX IF NOT EXISTS idx_resources_kind ON resources(kind);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class Store:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init()

    @contextmanager
    def connect(self):
        con = sqlite3.connect(str(self.db_path), timeout=30)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        finally:
            con.close()

    def _init(self) -> None:
        with self._lock, self.connect() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(SCHEMA)
            # Lightweight migration for databases created before plans.is_joined existed.
            cols = {row[1] for row in con.execute("PRAGMA table_info(plans)").fetchall()}
            if "is_joined" not in cols:
                con.execute("ALTER TABLE plans ADD COLUMN is_joined INTEGER NOT NULL DEFAULT 0")

    def set_meta(self, key: str, value: Any) -> None:
        if not isinstance(value, str):
            value = json.dumps(value, ensure_ascii=False)
        with self._lock, self.connect() as con:
            con.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    def get_meta(self, key: str, default: Any = None) -> Any:
        with self.connect() as con:
            row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    # ---- artists / plans -------------------------------------------------
    def upsert_artist(self, artist: dict[str, Any], plans: Iterable[dict[str, Any]] | None = None) -> None:
        now = now_iso()
        with self._lock, self.connect() as con:
            con.execute(
                """INSERT INTO artists(fanclub_id,name,creator_name,title,profile_text,icon_url,cover_url,
                       is_joined,followed,posts_count,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(fanclub_id) DO UPDATE SET
                       name=excluded.name, creator_name=excluded.creator_name, title=excluded.title,
                       profile_text=excluded.profile_text, icon_url=excluded.icon_url, cover_url=excluded.cover_url,
                       is_joined=excluded.is_joined, followed=excluded.followed, posts_count=excluded.posts_count,
                       updated_at=excluded.updated_at""",
                (
                    int(artist["fanclub_id"]),
                    artist.get("name") or "",
                    artist.get("creator_name") or "",
                    artist.get("title") or "",
                    artist.get("profile_text") or "",
                    artist.get("icon_url") or "",
                    artist.get("cover_url") or "",
                    1 if artist.get("is_joined") else 0,
                    1 if artist.get("followed", True) else 0,
                    int(artist.get("posts_count") or 0),
                    now,
                ),
            )
            if plans is not None:
                for p in plans:
                    self._upsert_plan(con, int(artist["fanclub_id"]), p, now)

    @staticmethod
    def _upsert_plan(con, fanclub_id: int, p: dict[str, Any], now: str) -> None:
        price = int(p.get("price") or 0)
        joined = p.get("is_joined")
        if joined is None:
            joined = ((p.get("order") or {}).get("status") == "joined") or price == 0
        con.execute(
            """INSERT INTO plans(fanclub_id,plan_id,price,name,description,limit_count,order_status,is_joined,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(fanclub_id,plan_id) DO UPDATE SET
                   price=excluded.price, name=excluded.name, description=excluded.description,
                   limit_count=excluded.limit_count, order_status=excluded.order_status,
                   is_joined=excluded.is_joined, updated_at=excluded.updated_at""",
            (
                fanclub_id,
                int(p.get("id") or p.get("plan_id") or 0),
                price,
                p.get("name") or "",
                p.get("description") or "",
                int(p.get("limit") or p.get("limit_count") or 0),
                str((p.get("order") or {}).get("status") or p.get("order_status") or ""),
                1 if joined else 0,
                now,
            ),
        )

    def update_artist_sync(self, fanclub_id: int, status: str, error: str = "") -> None:
        with self._lock, self.connect() as con:
            con.execute(
                "UPDATE artists SET sync_status=?, sync_error=?, last_synced_at=? WHERE fanclub_id=?",
                (status, error[-1000:], now_iso(), int(fanclub_id)),
            )

    # ---- sync month cache metadata --------------------------------------
    def get_sync_month(self, plan_id: int, month: str) -> dict[str, Any] | None:
        with self.connect() as con:
            row = con.execute(
                "SELECT * FROM sync_months WHERE plan_id=? AND month=?",
                (int(plan_id), str(month)),
            ).fetchone()
        return dict(row) if row else None

    def mark_sync_month(
        self,
        plan_id: int,
        month: str,
        fanclub_id: int,
        pages: int,
        resource_count: int,
        complete: bool = True,
        source: str = "network",
    ) -> None:
        with self._lock, self.connect() as con:
            con.execute(
                """INSERT INTO sync_months(plan_id,month,fanclub_id,pages,resource_count,complete,fetched_at,source)
                   VALUES(?,?,?,?,?,?,?,?)
                   ON CONFLICT(plan_id,month) DO UPDATE SET
                       fanclub_id=excluded.fanclub_id, pages=excluded.pages,
                       resource_count=excluded.resource_count, complete=excluded.complete,
                       fetched_at=excluded.fetched_at, source=excluded.source""",
                (
                    int(plan_id), str(month), int(fanclub_id), int(pages),
                    int(resource_count), 1 if complete else 0, now_iso(), source,
                ),
            )

    def plan_month_resource_count(self, plan_id: int, month: str) -> int:
        with self.connect() as con:
            row = con.execute(
                "SELECT COUNT(*) AS c FROM resources WHERE plan_id=? AND month=?",
                (int(plan_id), str(month)),
            ).fetchone()
        return int(row["c"] or 0) if row else 0

    def existing_content_ids(self, ids: Iterable[str]) -> set[str]:
        wanted = [str(x) for x in ids]
        if not wanted:
            return set()
        found: set[str] = set()
        with self.connect() as con:
            for i in range(0, len(wanted), 400):
                chunk = wanted[i : i + 400]
                ph = ",".join("?" for _ in chunk)
                for row in con.execute(f"SELECT content_id FROM resources WHERE content_id IN ({ph})", chunk):
                    found.add(str(row[0]))
        return found

    def delete_resources_for_plans(self, fanclub_id: int, plan_ids: Iterable[int]) -> int:
        ids = [int(x) for x in plan_ids]
        if not ids:
            return 0
        ph = ",".join("?" for _ in ids)
        with self._lock, self.connect() as con:
            cur = con.execute(
                f"DELETE FROM resources WHERE fanclub_id=? AND plan_id IN ({ph})",
                [int(fanclub_id), *ids],
            )
            return int(cur.rowcount or 0)

    def upsert_resources(self, rows: Iterable[dict[str, Any]]) -> int:
        now = now_iso()
        count = 0
        with self._lock, self.connect() as con:
            for r in rows:
                con.execute(
                    """INSERT INTO resources(content_id,fanclub_id,post_id,title,post_title,category,content_type,
                           kind,filename,file_size,plan_id,plan_price,plan_name,month,posted_at,parent_url,
                           thumb_url,micro_url,micro_count,download_uri,synced_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(content_id) DO UPDATE SET
                           fanclub_id=excluded.fanclub_id, post_id=excluded.post_id, title=excluded.title,
                           post_title=excluded.post_title, category=excluded.category, content_type=excluded.content_type,
                           kind=excluded.kind, filename=excluded.filename, file_size=excluded.file_size,
                           plan_id=excluded.plan_id, plan_price=excluded.plan_price, plan_name=excluded.plan_name,
                           month=excluded.month, posted_at=excluded.posted_at, parent_url=excluded.parent_url,
                           thumb_url=excluded.thumb_url, micro_url=excluded.micro_url, micro_count=excluded.micro_count,
                           download_uri=excluded.download_uri, synced_at=excluded.synced_at""",
                    (
                        str(r["content_id"]),
                        int(r["fanclub_id"]),
                        str(r["post_id"]),
                        r.get("title") or "",
                        r.get("post_title") or "",
                        r.get("category") or "",
                        r.get("content_type") or "",
                        r.get("kind") or "other",
                        r.get("filename") or "",
                        int(r.get("file_size") or 0),
                        int(r.get("plan_id") or 0),
                        int(r.get("plan_price") or 0),
                        r.get("plan_name") or "",
                        r.get("month") or "",
                        r.get("posted_at") or "",
                        r.get("parent_url") or "",
                        r.get("thumb_url") or "",
                        r.get("micro_url") or "",
                        int(r.get("micro_count") or 0),
                        r.get("download_uri") or "",
                        now,
                    ),
                )
                count += 1
        return count

    def get_resource(self, content_id: str) -> dict[str, Any] | None:
        with self.connect() as con:
            row = con.execute(
                """SELECT r.*, a.name AS artist_name, a.creator_name AS artist_creator
                   FROM resources r LEFT JOIN artists a ON a.fanclub_id=r.fanclub_id
                   WHERE r.content_id=?""",
                (str(content_id),),
            ).fetchone()
        return dict(row) if row else None

    def list_artists(self) -> list[dict[str, Any]]:
        with self.connect() as con:
            rows = con.execute(
                """SELECT a.*, COALESCE(c.cnt, 0) AS resource_count
                   FROM artists a
                   LEFT JOIN (SELECT fanclub_id, COUNT(*) AS cnt FROM resources GROUP BY fanclub_id) c
                     ON c.fanclub_id=a.fanclub_id
                   ORDER BY a.followed DESC, a.name COLLATE NOCASE"""
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                plans = con.execute(
                    """SELECT p.*, COALESCE(c.cnt, 0) AS resource_count
                       FROM plans p
                       LEFT JOIN (SELECT fanclub_id, plan_id, COUNT(*) AS cnt FROM resources
                                  GROUP BY fanclub_id, plan_id) c
                         ON c.fanclub_id=p.fanclub_id AND c.plan_id=p.plan_id
                       WHERE p.fanclub_id=? ORDER BY p.price, p.name""",
                    (r["fanclub_id"],),
                ).fetchall()
                d["plans"] = [dict(x) for x in plans]
                out.append(d)
        return out

    def all_resources(self) -> list[dict[str, Any]]:
        with self.connect() as con:
            rows = con.execute(
                """SELECT r.*, a.name AS artist_name, a.creator_name AS artist_creator
                   FROM resources r LEFT JOIN artists a ON a.fanclub_id=r.fanclub_id"""
            ).fetchall()
        return [dict(r) for r in rows]

    def clear_library(self) -> None:
        """Drop synced artists/plans/resources (used when a different account logs in)."""
        with self._lock, self.connect() as con:
            con.execute("DELETE FROM resources")
            con.execute("DELETE FROM plans")
            con.execute("DELETE FROM artists")
            con.execute("DELETE FROM sync_months")
            con.execute("DELETE FROM meta WHERE key IN ('last_sync_at', 'last_sync_user_id', 'last_sync_error')")

    @staticmethod
    def _filter_clause(
        artist: str = "",
        plan: str = "",
        kind: str = "",
        month: str = "",
        tag: str = "",
        q: str = "",
    ) -> tuple[str, list[Any]]:
        where: list[str] = []
        args: list[Any] = []
        if artist:
            where.append("r.fanclub_id=?")
            args.append(int(artist))
        if plan:
            where.append("r.plan_id=?")
            args.append(int(plan))
        if kind:
            where.append("r.kind=?")
            args.append(kind)
        if month:
            where.append("r.month=?")
            args.append(month)
        if q:
            where.append("(r.title LIKE ? OR r.post_title LIKE ? OR a.name LIKE ? OR r.plan_name LIKE ?)")
            like = f"%{q}%"
            args += [like, like, like, like]
        if tag:
            # Tags are derived from resource columns; evaluate them directly in SQL
            # so pagination/counts never need to load the whole library in Python.
            kind_matches = [k for k, v in KIND_LABELS.items() if v == tag] or [tag]
            ph = ",".join("?" for _ in kind_matches)
            where.append(
                f"(r.plan_name=? OR r.month=? OR r.category=? OR (r.plan_price=0 AND ?='免费') OR r.kind IN ({ph}))"
            )
            args += [tag, tag, tag, tag, *kind_matches]
        return (" WHERE " + " AND ".join(where)) if where else "", args

    _FROM_RESOURCES = (
        " FROM resources r LEFT JOIN artists a ON a.fanclub_id=r.fanclub_id"
    )
    _ORDER_RESOURCES = (
        " ORDER BY COALESCE(NULLIF(r.month,''), substr(r.posted_at,1,7)) DESC,"
        " CAST(r.post_id AS INTEGER) DESC, r.post_id DESC,"
        " CAST(r.content_id AS INTEGER) DESC, r.content_id DESC"
    )

    def query_resources(
        self,
        artist: str = "",
        plan: str = "",
        kind: str = "",
        month: str = "",
        tag: str = "",
        q: str = "",
        limit: int = 200,
        offset: int = 0,
    ) -> dict[str, Any]:
        where, args = self._filter_clause(artist, plan, kind, month, tag, q)
        with self.connect() as con:
            total = int(con.execute("SELECT COUNT(*) AS c" + self._FROM_RESOURCES + where, args).fetchone()["c"])
            sql = "SELECT r.*, a.name AS artist_name, a.creator_name AS artist_creator" + self._FROM_RESOURCES + where + self._ORDER_RESOURCES
            if limit and int(limit) > 0:
                sql += " LIMIT ? OFFSET ?"
                rows = [dict(x) for x in con.execute(sql, [*args, int(limit), max(0, int(offset or 0))]).fetchall()]
            else:
                rows = [dict(x) for x in con.execute(sql, args).fetchall()]
        for r in rows:
            r["tags"] = self._tags_for(r)
        self._decorate(rows)
        return {"items": rows, "total": total, "limit": int(limit or 0), "offset": max(0, int(offset or 0))}

    def query_resource_ids(
        self,
        artist: str = "",
        plan: str = "",
        kind: str = "",
        month: str = "",
        tag: str = "",
        q: str = "",
    ) -> list[str]:
        where, args = self._filter_clause(artist, plan, kind, month, tag, q)
        sql = "SELECT r.content_id" + self._FROM_RESOURCES + where + self._ORDER_RESOURCES
        with self.connect() as con:
            return [str(row["content_id"]) for row in con.execute(sql, args).fetchall()]

    @staticmethod
    def _tags_for(r: dict[str, Any]) -> list[str]:
        tags: list[str] = []
        if r.get("plan_name"):
            tags.append(r["plan_name"])
        tags.append(KIND_LABELS.get(r.get("kind") or "other", r.get("kind") or "other"))
        if r.get("month"):
            tags.append(r["month"])
        if r.get("plan_price") == 0:
            tags.append("免费")
        if r.get("category"):
            tags.append(r["category"])
        # preserve order, unique
        return list(dict.fromkeys(t for t in tags if t))

    @staticmethod
    def _decorate(items: list[dict[str, Any]]) -> None:
        for r in items:
            r["kind_label"] = KIND_LABELS.get(r.get("kind") or "other", r.get("kind") or "其他")
            r["post_url"] = "https://fantia.jp" + (r.get("parent_url") or f"/posts/{r.get('post_id')}")
            r["has_thumbnail"] = bool(r.get("micro_url") or r.get("thumb_url"))

    def meta(self, artist: str = "") -> dict[str, Any]:
        items = self.all_resources()
        if artist:
            items = [x for x in items if str(x.get("fanclub_id")) == str(artist)]
        plans_map: dict[tuple[int, int], dict[str, Any]] = {}
        # Tier visibility must not depend on whether its contents were scanned.
        # Read saved metadata only; unjoined tiers never trigger extra requests.
        with self.connect() as con:
            saved_plans = con.execute(
                "SELECT fanclub_id,plan_id,price,name,is_joined FROM plans"
                + (" WHERE fanclub_id=?" if artist else ""),
                (artist,) if artist else (),
            ).fetchall()
        for plan in saved_plans:
            key = (int(plan["fanclub_id"]), int(plan["plan_id"]))
            plans_map[key] = {
                "fanclub_id": key[0], "plan_id": key[1],
                "price": plan["price"], "name": plan["name"] or "未命名档次",
                "is_joined": bool(plan["is_joined"]), "count": 0,
            }
        kinds: dict[str, int] = {}
        months: dict[str, int] = {}
        tags: dict[str, int] = {}
        for r in items:
            key = (int(r.get("fanclub_id") or 0), int(r.get("plan_id") or 0))
            p = plans_map.setdefault(
                key,
                {"fanclub_id": key[0], "plan_id": key[1], "price": int(r.get("plan_price") or 0),
                 "name": r.get("plan_name") or "未命名档次", "is_joined": None, "count": 0},
            )
            p["count"] += 1
            kinds[r.get("kind") or "other"] = kinds.get(r.get("kind") or "other", 0) + 1
            if r.get("month"):
                months[r["month"]] = months.get(r["month"], 0) + 1
            for t in self._tags_for(r):
                tags[t] = tags.get(t, 0) + 1
        plans = sorted(plans_map.values(), key=lambda x: (x["price"], x["name"]))
        return {
            "plans": plans,
            "kinds": [
                {"value": k, "label": KIND_LABELS.get(k, k), "count": v}
                for k, v in sorted(kinds.items(), key=lambda x: (-x[1], x[0]))
            ],
            "months": [{"value": m, "count": c} for m, c in sorted(months.items(), reverse=True)],
            "tags": [{"value": t, "count": c} for t, c in sorted(tags.items(), key=lambda x: (-x[1], x[0]))],
            "total": len(items),
        }
