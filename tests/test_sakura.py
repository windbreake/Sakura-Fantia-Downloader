"""Offline tests for Sakura Fantia Downloader. No network access or real credentials required."""
from __future__ import annotations

import json
import re
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fantia_sakura.auth import parse_cookie_input
from fantia_sakura.config import Config
from fantia_sakura.downloader import (
    JobManager,
    resolve_destination,
    run_download_job,
    sanitize_name,
    unique_path,
)
from fantia_sakura import fsutil
from fantia_sakura.logbus import LogBus
from fantia_sakura.server import ThumbnailService, decorate_job, sniff_image_type
from fantia_sakura.store import Store, classify_kind
from fantia_sakura.sync import _plans_to_scan, _resource_row, _rows_from_page, _timeline_months, parse_available_months, run_sync


def make_config(tmp: Path) -> Config:
    return Config(
        root=tmp,
        data_dir=tmp / "data",
        download_root=tmp / "downloads",
        cache_ttl_hours=0,
        api_interval=0.0,
        download_interval=0.0,
        force_scan_on_start=False,
        auto_sync_on_start=False,
    )


class FakeSyncClient:
    def __init__(self) -> None:
        self._csrf = {}
        self.calls = []
        self.posts = {
            "9001": {
                "id": 9001,
                "title": "Sakura Post",
                "posted_at": "2026-11-02 10:00:00",
                "post_contents": [
                    {
                        "id": 501,
                        "post_id": 9001,
                        "title": "Gallery",
                        "category": "photo_gallery",
                        "content_type": "",
                        "plan": {"id": 2, "price": 500, "name": "付费方案"},
                        "post_content_photos": [
                            {"url": {"original": "https://img.example/1.jpg"}},
                            {"url": {"original": "https://img.example/2.jpg"}},
                        ],
                        "post_content_photos_micro": ["https://cc.example/1", "https://cc.example/2"],
                    }
                ],
            }
        }

    def me(self):
        return {"id": 42, "name": "Tester"}

    def followed_fanclub_ids(self):
        return [100, 200]

    def api_get(self, path):
        if path == "/api/v1/fanclubs/100":
            return {
                "fanclub": {
                    "id": 100,
                    "fanclub_name": "测试社团",
                    "creator_name": "测试画师",
                    "title": "テスト",
                    "comment": "profile",
                    "icon": {"thumb": "https://img.example/icon.jpg"},
                    "cover": {"medium": "https://img.example/cover.jpg"},
                    "posts_count": 2,
                    "plans": [
                        {"id": 1, "price": 0, "name": "免费方案"},
                        {"id": 2, "price": 500, "name": "付费方案", "order": {"status": "joined"}},
                    ],
                }
            }
        if path == "/api/v1/fanclubs/200":
            return {
                "fanclub": {
                    "id": 200,
                    "fanclub_name": "Empty Club",
                    "creator_name": "Nobody",
                    "plans": [{"id": 3, "price": 100, "name": "入口方案"}],
                }
            }
        raise AssertionError(f"unexpected api_get {path}")

    def html_get(self, path):
        timeline = re.fullmatch(r"/fanclubs/(\d+)/posts\?q%5Bs%5D=newer&page=(\d+)", path)
        if timeline:
            fc_id, page = map(int, timeline.groups())
            if fc_id == 100 and page == 1:
                return SimpleNamespace(text=(
                    '<form id="post_search"></form>'
                    '<div class="module post"><div class="post-meta"><span class="post-date">'
                    '<span>2026-11-02 10:00</span><span>更新</span></span></div>'
                    '<a class="link-block" href="/posts/9001"></a></div>'
                ))
            return SimpleNamespace(text='<form id="post_search"></form>')
        if path == "/fanclubs/100/backnumbers?plan=1":
            return SimpleNamespace(
                text='<meta name="csrf-token" content="tok100">'
            )
        if path == "/fanclubs/100/backnumbers?plan=2":
            return SimpleNamespace(
                text=(
                    '<meta name="csrf-token" content="tok100">'
                    '<a href="/fanclubs/100/backnumbers?month=202611&amp;plan=2" rel="nofollow">'
                    "<span>2026年11月(1)</span></a>"
                )
            )
        if path == "/fanclubs/200/backnumbers?plan=3":
            return SimpleNamespace(
                text='<meta name="csrf-token" content="tok200">'
            )
        raise AssertionError(f"unexpected html_get {path}")

    def api_get_csrf(self, path, fanclub_id=None, **kw):
        self.calls.append((path, fanclub_id))
        if path == "/api/v1/posts/9001":
            return {"post": self.posts["9001"]}
        if "/plan/1/month/202611" in path:
            return {"backnumber": None}
        if "/plan/2/month/202611" in path:
            return {
                "backnumber": {
                    "id": "9001",
                    "title": "Sakura Post",
                    "posted_at": "2026-11-02 10:00:00",
                    "thumb": {"medium": "https://img.example/post-thumb.jpg"},
                    "fanclub": {"id": 100},
                    "exist_next": False,
                    "backnumber_contents": [
                        {
                            "id": 501,
                            "post_id": 9001,
                            "title": "Gallery",
                            "category": "photo_gallery",
                            "content_type": "",
                            "plan": {"id": 2, "price": 500, "name": "付费方案"},
                            "post_content_photos": [
                                {"url": {"original": "https://img.example/1.jpg"}},
                                {"url": {"original": "https://img.example/2.jpg"}},
                            ],
                            "post_content_photos_micro": ["https://cc.example/1", "https://cc.example/2"],
                            "parent_post": {"title": "Sakura Post", "url": "/posts/9001", "date": "2026-11-02"},
                        },
                        {
                            "id": 502,
                            "post_id": 9002,
                            "title": "Archive",
                            "category": "file",
                            "content_type": "application/zip",
                            "filename": "pack.zip",
                            "file_size": 1234,
                            "download_uri": "/download/502",
                            "plan": {"id": 2, "price": 500, "name": "付费方案"},
                            "parent_post": {"title": "Archive Post", "url": "/posts/9002", "date": "2026-11-03"},
                        },
                    ],
                }
            }
        raise AssertionError(f"unexpected api_get_csrf {path}")


class FakeDownloadClient:
    def __init__(self) -> None:
        self.urls = []

    def api_get_csrf(self, path, fanclub_id=None, **kw):
        assert path == "/api/v1/posts/9001", path
        return {
            "post": {
                "id": 9001,
                "title": "Sakura Post",
                "post_contents": [
                    {
                        "id": 501,
                        "post_id": 9001,
                        "title": "Gallery",
                        "category": "photo_gallery",
                        "post_content_photos": [
                            {"url": {"original": "https://img.example/1.jpg"}},
                            {"url": {"original": "https://img.example/2.jpg"}},
                        ],
                    }
                ],
            }
        }

    def download_file(self, url, dest: Path):
        self.urls.append(url)
        data = f"image-bytes:{url}".encode()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return len(data), "image/jpeg", ""


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "sakura.db")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_classify_kind(self) -> None:
        self.assertEqual(classify_kind("photo_gallery", "", ""), "image")
        self.assertEqual(classify_kind("", "image/gif", "a.gif"), "gif")
        self.assertEqual(classify_kind("file", "video/mp4", "clip.mp4"), "video")
        self.assertEqual(classify_kind("file", "application/zip", "pack.zip"), "archive")
        self.assertEqual(classify_kind("blog", "", ""), "blog")
        self.assertEqual(classify_kind("file", "application/pdf", "doc.pdf"), "file")

    def test_upsert_query_and_meta(self) -> None:
        self.store.upsert_artist(
            {
                "fanclub_id": 100,
                "name": "社团 A",
                "creator_name": "画师 A",
                "is_joined": True,
                "followed": True,
            },
            [{"id": 2, "price": 500, "name": "付费方案"}],
        )
        rows = [
            {
                "content_id": "c1", "fanclub_id": 100, "post_id": "p1", "title": "Sakura Gallery",
                "post_title": "Post 1", "category": "photo_gallery", "kind": "image",
                "plan_id": 2, "plan_price": 500, "plan_name": "付费方案", "month": "202611",
                "micro_url": "https://cc/1", "micro_count": 3, "parent_url": "/posts/p1",
            },
            {
                "content_id": "c2", "fanclub_id": 100, "post_id": "p2", "title": "Pack",
                "post_title": "Post 2", "category": "file", "kind": "archive",
                "plan_id": 1, "plan_price": 0, "plan_name": "免费方案", "month": "202610",
                "filename": "a.zip", "file_size": 2048, "parent_url": "/posts/p2",
            },
        ]
        self.assertEqual(self.store.upsert_resources(rows), 2)

        all_rows = self.store.query_resources()["items"]
        self.assertEqual(len(all_rows), 2)
        self.assertEqual(all_rows[0]["content_id"], "c1")  # newest month first
        self.assertIn("付费方案", all_rows[0]["tags"])
        self.assertTrue(all_rows[0]["has_thumbnail"])
        self.assertEqual(all_rows[0]["kind_label"], "图片 / 图集")

        self.assertEqual(self.store.query_resources(kind="archive")["total"], 1)
        self.assertEqual(self.store.query_resources(plan="2")["total"], 1)
        self.assertEqual(self.store.query_resources(month="202610")["total"], 1)
        self.assertEqual(self.store.query_resources(q="sakura")["total"], 1)
        self.assertEqual(self.store.query_resources(tag="免费")["total"], 1)

        meta = self.store.meta(artist="100")
        self.assertEqual(meta["total"], 2)
        self.assertEqual([p["price"] for p in meta["plans"]], [0, 500])

        artists = self.store.list_artists()
        self.assertEqual(artists[0]["resource_count"], 2)
        self.assertEqual(artists[0]["plans"][0]["resource_count"], 1)

        self.store.clear_library()
        self.assertEqual(self.store.query_resources()["total"], 0)
        self.assertEqual(self.store.list_artists(), [])

    def test_meta_includes_zero_resource_and_unjoined_plans(self) -> None:
        self.store.upsert_artist(
            {"fanclub_id": 100, "name": "社团 A"},
            [{"id": 1, "price": 0, "name": "免费"},
             {"id": 2, "price": 500, "name": "已加入", "is_joined": True},
             {"id": 3, "price": 1000, "name": "未加入", "is_joined": False}],
        )
        self.store.upsert_artist(
            {"fanclub_id": 200, "name": "社团 B"},
            [{"id": 4, "price": 2000, "name": "其他社团"}],
        )
        self.store.upsert_resources([{
            "content_id": "tier-resource", "fanclub_id": 100, "post_id": "p1",
            "plan_id": 2, "plan_price": 100, "plan_name": "旧名称",
            "kind": "image", "month": "202605",
        }])
        meta = self.store.meta(artist="100")
        self.assertEqual([p["plan_id"] for p in meta["plans"]], [1, 2, 3])
        self.assertEqual([p["count"] for p in meta["plans"]], [0, 1, 0])
        self.assertEqual([p["is_joined"] for p in meta["plans"]], [True, True, False])
        self.assertEqual(meta["plans"][1]["name"], "已加入")
        self.assertEqual(meta["plans"][1]["price"], 500)
        self.assertEqual(meta["total"], 1)
        self.assertEqual(len(self.store.meta()["plans"]), 4)
        self.assertEqual(self.store.query_resources(artist="100", plan="3")["total"], 0)
        self.assertEqual(self.store.query_resource_ids(artist="100", plan="3"), [])
        self.assertEqual(self.store.meta(artist="999")["plans"], [])
        self.assertEqual(self.store.meta(artist="200")["plans"][0]["count"], 0)

    def test_pagination_ordering_and_ids(self) -> None:
        self.store.upsert_artist({"fanclub_id": 100, "name": "社团", "creator_name": "画师"}, [])
        rows = [
            {
                "content_id": str(cid), "fanclub_id": 100, "post_id": pid, "title": f"T{cid}",
                "category": "photo_gallery", "kind": "image", "plan_id": 1,
                "plan_price": 0, "plan_name": "免费方案", "month": "202611",
            }
            for cid, pid in (("1", "2"), ("2", "10"), ("3", "100"), ("4", "20"), ("5", "3"))
        ]
        self.store.upsert_resources(rows)
        page1 = self.store.query_resources(limit=2, offset=0)
        page2 = self.store.query_resources(limit=2, offset=2)
        page3 = self.store.query_resources(limit=2, offset=4)
        self.assertEqual(page1["total"], 5)
        self.assertEqual([r["post_id"] for r in page1["items"]], ["100", "20"])
        self.assertEqual([r["post_id"] for r in page2["items"]], ["10", "3"])
        self.assertEqual([r["post_id"] for r in page3["items"]], ["2"])
        self.assertEqual(page1["limit"], 2)
        self.assertEqual(page1["offset"], 0)
        ids = self.store.query_resource_ids(tag="免费")
        self.assertEqual(ids, ["3", "4", "2", "5", "1"])

    def test_sync_month_markers_and_clear(self) -> None:
        self.assertEqual(self.store.get_sync_month(9, "202611"), None)
        self.store.mark_sync_month(9, "202611", 100, 2, 12, complete=True, source="network")
        marker = self.store.get_sync_month(9, "202611")
        self.assertEqual(marker["pages"], 2)
        self.assertEqual(marker["resource_count"], 12)
        self.assertEqual(marker["complete"], 1)
        self.store.clear_library()
        self.assertIsNone(self.store.get_sync_month(9, "202611"))

    def test_rows_from_page_filters_locked(self) -> None:
        page = {
            "backnumber": {
                "id": "1",
                "backnumber_contents": [
                    {"id": 1, "post_id": 10, "title": "Visible", "visible_status": "visible"},
                    {"id": 2, "post_id": 10, "title": "Locked", "join_status": "need_purchase"},
                    {"id": 3, "post_id": 10, "title": "Uncatchable", "visible_status": "uncatchable"},
                    {"id": 4, "post_id": 10, "title": "Expired", "visible_status": "expired"},
                ],
            }
        }
        rows = _rows_from_page(100, page, "202611")
        self.assertEqual([r["content_id"] for r in rows], ["1"])


class LogBusTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "logs"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_append_filter_and_persist(self) -> None:
        bus = LogBus(self.dir)
        bus.add("sync", "info", "sync started")
        bus.add("download", "success", "downloaded one", job="abc")
        bus.add("system", "warn", "thumbnail missing")
        data = bus.since(after=None, limit=10)
        self.assertEqual(data["count"], 3)
        self.assertEqual(data["items"][0]["message"], "sync started")
        self.assertEqual(data["items"][1]["job"], "abc")
        self.assertEqual(data["last_id"], 3)

        sync_only = bus.since(after=0, source="sync")
        self.assertEqual([x["message"] for x in sync_only["items"]], ["sync started"])
        tail = bus.since(after=2)
        self.assertEqual([x["message"] for x in tail["items"]], ["thumbnail missing"])
        self.assertEqual(tail["last_id"], 3)

        # A fresh instance replays the persisted jsonl tail.
        bus2 = LogBus(self.dir)
        replayed = bus2.since(after=None, limit=10)
        self.assertEqual(replayed["count"], 3)
        created = bus2.add("auth", "info", "bound")
        self.assertEqual(created["id"], 4)
        self.assertTrue((self.dir / "activity.jsonl").is_file())


class ThumbnailTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root)
        self.cfg.ensure_dirs()
        self.store = Store(self.cfg.db_file)
        self.logs = LogBus(self.cfg.data_dir / "logs")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_sniff_image_type(self) -> None:
        self.assertEqual(sniff_image_type(b"\xff\xd8\xff\xe0rest"), "image/jpeg")
        self.assertEqual(sniff_image_type(b"\x89PNG\r\n\x1a\nrest"), "image/png")
        self.assertEqual(sniff_image_type(b"GIF89a"), "image/gif")
        self.assertEqual(sniff_image_type(b"RIFFxxxxWEBP"), "image/webp")
        self.assertEqual(sniff_image_type(b"unknown", "image/png"), "image/png")

    def test_disk_cache_and_missing_resource(self) -> None:
        svc = ThumbnailService(self.cfg, self.store, self.logs)
        jpeg = b"\xff\xd8\xff\xe0" + b"0" * 64
        svc._write_cache("501", jpeg, "image/png")  # bytes win over wrong header
        cached_files = list(svc.cache_dir.glob("501.*"))
        self.assertEqual([p.suffix for p in cached_files], [".jpg"])
        hit = svc.get("501")
        self.assertIsNotNone(hit)
        data, ctype = hit
        self.assertEqual(ctype, "image/jpeg")
        self.assertEqual(data, jpeg)
        self.assertIsNone(svc.get("does-not-exist"))


class SyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root)
        self.cfg.ensure_dirs()
        self.store = Store(self.cfg.db_file)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_parse_available_months(self) -> None:
        html = (
            '<a href="/fanclubs/1/backnumbers?month=202611&amp;plan=2"><span>2026年11月(3)</span></a>'
            '<a href="/fanclubs/1/backnumbers?month=202610&amp;plan=2"><span>2026年10月(1)</span></a>'
            '<a href="/fanclubs/1/backnumbers?month=202611&amp;plan=3"><span>2026年11月(9)</span></a>'
        )
        self.assertEqual(parse_available_months(html, 2), {"202611": 3, "202610": 1})
        self.assertEqual(parse_available_months(html, 3), {"202611": 9})

    def test_higher_subscription_keeps_visible_lower_tier_contents(self) -> None:
        plans = [{"id": 1, "price": 0}, {"id": 2, "price": 300, "is_joined": False},
                 {"id": 3, "price": 700, "is_joined": True}]
        self.assertEqual([p["id"] for p in _plans_to_scan(plans)], [1, 2, 3])
        visible = _rows_from_page(100, {"backnumber": {
            "id": "99", "title": "Post", "posted_at": "2027-01-03",
            "backnumber_contents": [
                {"id": 101, "post_id": 99, "plan": plans[1], "visible_status": "visible"},
                {"id": 102, "post_id": 99, "plan": plans[1], "visible_status": "uncatchable"},
                {"id": 103, "post_id": 99, "plan": plans[1], "visible_status": "visible", "join_status": "need_purchase"},
            ]}}, "202701")
        self.assertEqual([r["content_id"] for r in visible], ["101"])
        self.assertTrue(all(r["month"] == "202701" for r in visible))
        self.assertEqual([p["id"] for p in _plans_to_scan(plans, scan_unjoined=True)], [1, 2, 3])
        self.assertEqual(_plans_to_scan([{"id": 8, "price": 100, "is_joined": False}]), [])

    def test_timeline_months_use_newest_sort_and_actual_card_dates(self) -> None:
        class TimelineClient:
            def __init__(self):
                self.paths = []

            def html_get(self, path):
                self.paths.append(path)
                if path.endswith("page=1"):
                    return SimpleNamespace(text=(
                        '<form id="post_search"></form>'
                        '<div class="module post"><div class="post-meta"><span class="post-date">'
                        '<span>2027-01-03 01:00</span><span>更新</span></span></div>'
                        '<a class="link-block" href="/posts/200"></a></div>'
                        '<div class="module post"><div class="post-meta"><span class="post-date">'
                        '<span>2026-12-20 03:11</span><span>更新</span></span></div>'
                        '<a class="link-block" href="/posts/199"></a></div>'
                        '<a rel="next" href="/fanclubs/100/posts?page=2">2</a>'
                    ))
                return SimpleNamespace(text=(
                    '<form id="post_search"></form>'
                    '<div class="module post"><div class="post-meta"><span class="post-date">'
                    '<span>2026-09-20 03:11</span><span>更新</span></span></div>'
                    '<a class="link-block" href="/posts/100"></a></div>'
                ))

        client = TimelineClient()
        with mock.patch("fantia_sakura.sync._recent_cutoff", return_value="202610"):
            months = _timeline_months(client, 100, lambda _context: None)
        self.assertIn("202612", months)
        self.assertIn("202701", months)
        self.assertNotIn("202609", months)
        self.assertEqual(len(client.paths), 2)
        self.assertIn("q%5Bs%5D=newer", client.paths[0])

    def test_month_sidebar_ignores_generic_plan_link(self) -> None:
        html = (
            '<a href="/fanclubs/1/backnumbers?month=202611&amp;plan=2">'
            '<small>查看过往合集</small></a>'
        )
        self.assertEqual(parse_available_months(html, 2), {})

    def test_resource_row(self) -> None:
        row = _resource_row(
            100,
            {
                "id": 7,
                "post_id": 8,
                "title": "Clip",
                "category": "file",
                "content_type": "video/mp4",
                "filename": "clip.mp4",
                "file_size": 99,
                "plan": {"id": 2, "price": 500, "name": "付费方案"},
                "post_content_photos_micro": [],
                "download_uri": "/download/7",
                "parent_post": {"title": "Post 8", "url": "/posts/8", "date": "2026-11-01"},
            },
            {"thumb": {"medium": "https://img/thumb.jpg"}},
            "202611",
        )
        self.assertEqual(row["kind"], "video")
        self.assertEqual(row["thumb_url"], "https://img/thumb.jpg")
        self.assertEqual(row["content_id"], "7")

    def test_run_sync_with_fake_client(self) -> None:
        client = FakeSyncClient()
        events = []
        with mock.patch("fantia_sakura.sync.load_session_data", return_value={"cookies": {"_session_id": "x"}}), \
             mock.patch("fantia_sakura.sync.make_client", return_value=client):
            state = run_sync(self.cfg, self.store, progress=events.append, force=True)
        self.assertEqual(state["status"], "complete")
        self.assertEqual(state["fanclubs_total"], 2)
        self.assertEqual(state["resources_seen"], 2)
        items = self.store.query_resources()["items"]
        self.assertEqual({r["content_id"] for r in items}, {"501", "502"})
        gallery = next(r for r in items if r["content_id"] == "501")
        self.assertEqual(gallery["kind"], "image")
        self.assertEqual(gallery["micro_count"], 2)
        self.assertEqual(gallery["plan_name"], "付费方案")
        archive = next(r for r in items if r["content_id"] == "502")
        self.assertEqual(archive["kind"], "archive")
        self.assertEqual(archive["file_size"], 1234)
        artists = {a["fanclub_id"]: a for a in self.store.list_artists()}
        self.assertEqual(artists[100]["creator_name"], "测试画师")
        self.assertEqual(len(artists[100]["plans"]), 2)
        self.assertEqual(artists[100]["sync_status"], "done")
        self.assertTrue(events)
        self.assertEqual(events[-1]["status"], "complete")
        self.assertEqual(self.store.get_meta("last_sync_user_id"), "42")

    def test_run_sync_without_session_raises(self) -> None:
        from fantia_sakura.fantia import AuthError

        with mock.patch("fantia_sakura.sync.load_session_data", return_value={}):
            with self.assertRaises(AuthError):
                run_sync(self.cfg, self.store)

    def test_incremental_sync_reuses_fresh_month_cache(self) -> None:
        cfg = make_config(self.root)
        cfg.cache_ttl_hours = 24
        client = FakeSyncClient()
        with mock.patch("fantia_sakura.sync.load_session_data", return_value={"cookies": {"_session_id": "x"}}), \
             mock.patch("fantia_sakura.sync.make_client", return_value=client):
            first = run_sync(cfg, self.store, force=False)
            self.assertEqual(first["status"], "complete")
            self.assertEqual(first["months_network"], 2)
            first_calls = len(client.calls)
            second = run_sync(cfg, self.store, force=False)
            self.assertEqual(second["status"], "complete")
            self.assertEqual(second["months_network"], 0)
            self.assertEqual(second["months_cached"], 2)
            self.assertEqual(len(client.calls), first_calls)
            # Forced refresh (manual / bind / 30-min schedule) re-checks recent months.
            third = run_sync(cfg, self.store, force=True)
            self.assertEqual(third["months_network"], 2)
            self.assertGreater(len(client.calls), first_calls)
        self.assertEqual(self.store.get_sync_month(2, "202611")["complete"], 1)

    def test_sync_pauses_while_download_active(self) -> None:
        client = FakeSyncClient()
        pauses = iter([True, False])
        seen = []

        def should_pause() -> bool:
            value = next(pauses, False)
            seen.append(value)
            return value

        with mock.patch("fantia_sakura.sync.load_session_data", return_value={"cookies": {"_session_id": "x"}}), \
             mock.patch("fantia_sakura.sync.make_client", return_value=client), \
             mock.patch("fantia_sakura.sync.time.sleep", return_value=None):
            state = run_sync(self.cfg, self.store, force=True, should_pause=should_pause)
        self.assertEqual(state["status"], "complete")
        self.assertTrue(seen)
        self.assertFalse(state["paused_for_download"])


class AuthHelperTests(unittest.TestCase):
    def test_parse_cookie_input(self) -> None:
        self.assertEqual(parse_cookie_input("abc123"), {"_session_id": "abc123"})
        self.assertEqual(
            parse_cookie_input("_session_id=abc; PHPSESSID=def; other=\"x\""),
            {"_session_id": "abc", "PHPSESSID": "def", "other": "x"},
        )
        self.assertEqual(parse_cookie_input("   "), {})


class DownloaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root)
        self.cfg.ensure_dirs()
        self.store = Store(self.cfg.db_file)
        self.store.upsert_artist(
            {"fanclub_id": 100, "name": "测试社团", "creator_name": "画师"},
            [{"id": 2, "price": 500, "name": "付费方案"}],
        )
        self.store.upsert_resources(
            [
                {
                    "content_id": "501", "fanclub_id": 100, "post_id": "9001",
                    "title": "Gallery", "post_title": "Sakura Post",
                    "category": "photo_gallery", "kind": "image",
                    "plan_id": 2, "plan_price": 500, "plan_name": "付费方案",
                    "month": "202611", "parent_url": "/posts/9001",
                }
            ]
        )
        self.jobs = JobManager(self.cfg)

    def tearDown(self) -> None:
        self.jobs.shutdown()
        self.tmp.cleanup()

    def test_path_helpers(self) -> None:
        self.assertEqual(sanitize_name('a/b:*?"<>|'), "a_b_")
        self.assertEqual(sanitize_name(""), "untitled")
        existing = self.root / "file.txt"
        existing.write_text("x")
        self.assertEqual(unique_path(existing).name, "file_2.txt")

    def test_resolve_destination(self) -> None:
        rel = resolve_destination(self.cfg, "sub/dir")
        self.assertEqual(rel, (self.cfg.download_root / "sub" / "dir").resolve())
        self.assertTrue(rel.is_dir())
        self.cfg.allow_absolute_paths = False
        with self.assertRaises(Exception):
            resolve_destination(self.cfg, str(self.root / "outside"))

    def _run(self, mode: str, destination: str):
        client = FakeDownloadClient()
        job = self.jobs.create("download", {"ids": ["501"], "mode": mode, "destination": destination})
        with mock.patch("fantia_sakura.downloader.load_session_data", return_value={"cookies": {"_session_id": "x"}}), \
             mock.patch("fantia_sakura.downloader.make_client", return_value=client):
            run_download_job(self.cfg, self.store, self.jobs, job["id"], ["501"], mode, destination)
        result = self.jobs.get(job["id"])
        return result, client

    def test_download_zip_mode(self) -> None:
        dest = self.root / "zip-out"
        job, client = self._run("zip", str(dest))
        self.assertEqual(job["status"], "complete", job.get("error"))
        self.assertEqual(job["result"]["downloaded"], 1)
        self.assertEqual(len(job["result"]["outputs"]), 1)
        zp = Path(job["result"]["outputs"][0])
        self.assertTrue(zp.is_file() and zp.suffix == ".zip")
        with zipfile.ZipFile(zp) as zf:
            names = zf.namelist()
            self.assertEqual(len(names), 2)
            self.assertTrue(all(name.endswith(".jpg") for name in names))
            self.assertIsNone(zf.testzip())
            self.assertIn(b"image-bytes:https://img.example/1.jpg", zf.read(names[0]))
        self.assertEqual(sorted(client.urls), ["https://img.example/1.jpg", "https://img.example/2.jpg"])

    def test_download_files_mode(self) -> None:
        job, _ = self._run("files", str(self.root / "files-out"))
        self.assertEqual(job["status"], "complete", job.get("error"))
        out_dir = Path(job["result"]["outputs"][0])
        self.assertTrue(out_dir.is_dir())
        files = sorted(p.name for p in out_dir.rglob("*.jpg"))
        self.assertEqual(len(files), 2)
        self.assertIn("9001_Sakura Post", out_dir.name)
        self.assertTrue(any("测试社团" in str(p) for p in out_dir.rglob("*.jpg")))

    def test_job_delete_record_and_files(self) -> None:
        job, _ = self._run("files", str(self.root / "del-out"))
        out_dir = Path(job["result"]["outputs"][0])
        self.assertTrue(out_dir.is_dir())

        self.jobs.delete(job["id"], remove_files=False)
        self.assertIsNone(self.jobs.get(job["id"]))
        self.assertTrue(out_dir.is_dir(), "record-only delete must keep files")

        job2, _ = self._run("files", str(self.root / "del-out2"))
        out2 = Path(job2["result"]["outputs"][0])
        result = self.jobs.delete(job2["id"], remove_files=True)
        self.assertIsNone(self.jobs.get(job2["id"]))
        self.assertIn(str(out2), result["removed_files"])
        self.assertFalse(out2.exists())
        self.assertEqual(result["failed_files"], [])

    def test_job_delete_rejects_active_job(self) -> None:
        job = self.jobs.create(
            "download",
            {"ids": ["501"], "mode": "zip", "destination": str(self.root / "active")},
        )
        with self.assertRaises(RuntimeError):
            self.jobs.delete(job["id"])
        self.assertIsNotNone(self.jobs.get(job["id"]))

    def test_job_delete_skips_outputs_outside_destination(self) -> None:
        dest = self.root / "safe-dest"
        dest.mkdir()
        outside = self.root / "outside.txt"
        outside.write_text("keep", encoding="utf-8")
        job = self.jobs.create(
            "download",
            {"ids": ["501"], "mode": "files", "destination": str(dest)},
        )
        self.jobs.update(job, status="complete", result={
            "destination": str(dest), "outputs": [str(outside)], "failed": [], "downloaded": 1,
        })
        result = self.jobs.delete(job["id"], remove_files=True)
        self.assertTrue(outside.exists())
        self.assertEqual(result["removed_files"], [])
        self.assertEqual(len(result["failed_files"]), 1)

    def test_decorate_job_reports_output_info(self) -> None:
        out = self.root / "decor.txt"
        out.write_text("hello", encoding="utf-8")
        job = self.jobs.create("download", {"ids": ["501"], "mode": "files", "destination": str(self.root)})
        self.jobs.update(job, status="complete", result={
            "destination": str(self.root), "outputs": [str(out), str(self.root / "gone.bin")],
            "failed": [], "downloaded": 1,
        })
        decorated = decorate_job(self.jobs.get(job["id"]))
        infos = decorated["result"]["output_info"]
        self.assertEqual(infos[0]["name"], "decor.txt")
        self.assertTrue(infos[0]["exists"])
        self.assertEqual(infos[0]["size"], 5)
        self.assertFalse(infos[1]["exists"])


class FsUtilTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "zeta").mkdir()
        (self.root / "Alpha").mkdir()
        (self.root / "file.txt").write_text("x", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_resolve_start_dir_falls_back_to_existing_parent(self) -> None:
        start = self.root / "zeta" / "missing" / "deep"
        self.assertEqual(fsutil.resolve_start_dir(str(start), self.root), (self.root / "zeta").resolve())
        self.assertEqual(fsutil.resolve_start_dir("", self.root), self.root.resolve())
        self.assertEqual(fsutil.resolve_start_dir(str(self.root / "file.txt"), self.root), self.root.resolve())

    def test_list_directories_filters_and_sorts(self) -> None:
        data = fsutil.list_directories(str(self.root))
        self.assertEqual([d["name"] for d in data["dirs"]], ["Alpha", "zeta"])
        self.assertEqual(data["parent"], str(self.root.parent.resolve()))
        self.assertFalse(data["truncated"])

    def test_list_directories_rejects_unreadable_base(self) -> None:
        with mock.patch.object(fsutil.os, "scandir", side_effect=PermissionError("denied")):
            with self.assertRaises(ValueError):
                fsutil.list_directories(str(self.root))

    def test_pick_folder_without_gui_returns_fallback(self) -> None:
        with mock.patch.object(fsutil, "has_gui_session", return_value=False):
            result = fsutil.pick_folder(str(self.root))
        self.assertFalse(result["supported"])
        self.assertTrue(result["fallback"])
        self.assertIsNone(result["path"])

    def test_pick_folder_linux_dialog_success_and_cancel(self) -> None:
        chosen = self.root / "zeta"
        candidates = [["kdialog", "--getexistingdirectory"]]
        with mock.patch.object(fsutil.sys, "platform", "linux"), \
             mock.patch.object(fsutil, "has_gui_session", return_value=True), \
             mock.patch.object(fsutil, "_linux_picker_candidates", return_value=candidates), \
             mock.patch.object(fsutil.subprocess, "run", return_value=SimpleNamespace(
                 returncode=0, stdout=str(chosen) + "\n", stderr="",
             )) as run:
            result = fsutil.pick_folder(str(self.root))
        self.assertTrue(result["supported"])
        self.assertFalse(result["fallback"])
        self.assertEqual(result["path"], str(chosen.resolve()))
        run.assert_called_once()

        with mock.patch.object(fsutil.sys, "platform", "linux"), \
             mock.patch.object(fsutil, "has_gui_session", return_value=True), \
             mock.patch.object(fsutil, "_linux_picker_candidates", return_value=candidates), \
             mock.patch.object(fsutil.subprocess, "run", return_value=SimpleNamespace(
                 returncode=1, stdout="", stderr="",
             )):
            result = fsutil.pick_folder(str(self.root))
        self.assertTrue(result["canceled"])
        self.assertIsNone(result["path"])

    def test_pick_folder_no_dialog_available_returns_fallback(self) -> None:
        with mock.patch.object(fsutil.sys, "platform", "linux"), \
             mock.patch.object(fsutil, "has_gui_session", return_value=True), \
             mock.patch.object(fsutil, "_linux_picker_candidates", return_value=[]):
            result = fsutil.pick_folder(str(self.root))
        self.assertTrue(result["fallback"])
        self.assertFalse(result["supported"])

    def test_open_folder_uses_file_manager(self) -> None:
        target = self.root / "zeta"
        with mock.patch.object(fsutil.sys, "platform", "linux"), \
             mock.patch.object(fsutil, "has_gui_session", return_value=True), \
             mock.patch.object(fsutil, "_which", side_effect=lambda name: "/usr/bin/dolphin" if name == "dolphin" else None), \
             mock.patch.object(fsutil.subprocess, "Popen") as popen:
            result = fsutil.open_folder(str(target))
        self.assertTrue(result["ok"])
        self.assertEqual(result["path"], str(target.resolve()))
        popen.assert_called_once()
        self.assertEqual(popen.call_args.args[0][:2], ["/usr/bin/dolphin", str(target.resolve())])

    def test_open_folder_errors_for_missing_path_or_headless(self) -> None:
        missing = fsutil.open_folder(str(self.root / "nope"))
        self.assertFalse(missing["ok"])
        with mock.patch.object(fsutil, "has_gui_session", return_value=False):
            headless = fsutil.open_folder(str(self.root))
        self.assertFalse(headless["ok"])
        self.assertIn("图形界面", headless["error"])


if __name__ == "__main__":
    unittest.main()
