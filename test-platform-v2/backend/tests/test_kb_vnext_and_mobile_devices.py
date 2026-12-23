"""Unit & integration tests for KB vNext (business cards, pack sync, XMind filter) and Local Mobile Devices."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from app.qa_agent.mobile_devices import (
    DeviceLeaseError,
    DeviceLeaseManager,
    register_remote_device,
    visit_browser_on_client,
)
from app.qa_agent.nl_planner import _detect_recommended_client
from app.services.knowledge.business_kb_service import (
    discover_page_to_knowledge,
    import_xmind_directory,
    is_xmind_relevant,
    list_business_cards,
    parse_xmind_file,
    sync_lanhu_pages_to_kb,
    sync_learned_facts_to_kb,
    sync_pack_to_knowledge_base,
    upsert_business_card,
)


def test_device_lease_manager_prevents_concurrent_collision():
    mgr = DeviceLeaseManager()
    mgr.acquire("android:dev1", owner="run-a", ttl_seconds=60)
    assert mgr.holder("android:dev1") == "run-a"
    # Same owner can re-acquire/extend
    mgr.acquire("android:dev1", owner="run-a", ttl_seconds=60)
    # Different owner must be rejected
    with pytest.raises(DeviceLeaseError):
        mgr.acquire("android:dev1", owner="run-b", ttl_seconds=60)
    mgr.release("android:dev1", owner="run-a")
    assert mgr.holder("android:dev1") == ""
    mgr.acquire("android:dev1", owner="run-b", ttl_seconds=60)
    assert mgr.holder("android:dev1") == "run-b"


def test_visit_browser_on_client_honest_desktop_and_missing_real_device(monkeypatch):
    captured = {}

    def fake_desktop(url, **kwargs):
        captured["url"] = url
        return {"final_url": url, "http_status": 200, "title": "Desktop OK", "text": "ok", "screenshot_png": b""}

    obs = visit_browser_on_client("https://example.test/", client_target="desktop_chromium", desktop_visitor=fake_desktop)
    assert captured["url"] == "https://example.test/"
    assert obs["client_evidence"]["client_kind"] == "desktop_chromium"
    assert obs["client_evidence"]["real_device"] is False

    # Missing real device must raise RuntimeError rather than silently faking desktop
    monkeypatch.setattr("app.qa_agent.mobile_devices.discover_local_devices", lambda: [])
    with pytest.raises(RuntimeError, match="严禁静默降级"):
        visit_browser_on_client("https://example.test/", client_target="ios_real_safari", desktop_visitor=fake_desktop)


def test_register_remote_device_validation():
    dev = register_remote_device(
        device_id="ios:remote-mac-1",
        platform="ios",
        remote_url="http://192.168.1.50:4723/",
        model="iPhone 15 Pro",
        os_version="iOS 18.2",
    )
    assert dev.client_kind == "ios_real_safari"
    assert dev.remote_url == "http://192.168.1.50:4723"
    with pytest.raises(ValueError):
        register_remote_device(device_id="bad", platform="windows", remote_url="http://127.0.0.1:4723")


def test_xmind_relevance_filter_handles_mixed_projects():
    inc = ("体育", "足球", "篮球", "比赛", "广告")
    exc = ("公会赛", "旧业务", "捕鱼", "中心主题")
    assert is_xmind_relevant("体育平台-比赛预测.xmind", "中心主题", include_keywords=inc, exclude_keywords=exc)[0] is True
    assert is_xmind_relevant("新版首页和广告系统.xmind", "新版首页和广告系统", include_keywords=inc, exclude_keywords=exc)[0] is True
    assert is_xmind_relevant("足球直播.xmind", "足球直播", include_keywords=inc, exclude_keywords=exc)[0] is True
    assert is_xmind_relevant("2022公会赛.xmind", "公会赛", include_keywords=inc, exclude_keywords=exc)[0] is False
    assert is_xmind_relevant("旧业务运动会.xmind", "旧业务运动会", include_keywords=inc, exclude_keywords=exc)[0] is False
    assert is_xmind_relevant("捕鱼游戏用例.xmind", "捕鱼游戏用例", include_keywords=inc, exclude_keywords=exc)[0] is False
    assert is_xmind_relevant("中心主题.xmind", "中心主题", include_keywords=inc, exclude_keywords=exc)[0] is False
    # Generic default mode accepts any non-excluded file
    assert is_xmind_relevant("通用功能用例.xmind", "登录模块")[0] is True
    assert is_xmind_relevant("中心主题.xmind", "中心主题")[0] is False


def test_parse_and_import_xmind_directory(db_session, tmp_path: Path):
    # Create one relevant CamelTv XMind (Zen JSON) and one unrelated XMind
    good = tmp_path / "足球直播.xmind"
    zen_content = [
        {
            "rootTopic": {
                "title": "足球直播",
                "children": {
                    "attached": [
                        {
                            "title": "首页赛事列表",
                            "children": {
                                "attached": [
                                    {"title": "移动端 Chrome 打开无水平溢出"},
                                    {"title": "点击进行中比赛进入直播间"},
                                ]
                            },
                        }
                    ]
                },
            }
        }
    ]
    with zipfile.ZipFile(good, "w") as zf:
        zf.writestr("content.json", json.dumps(zen_content, ensure_ascii=False))

    unrelated = tmp_path / "2022公会赛.xmind"
    with zipfile.ZipFile(unrelated, "w") as zf:
        zf.writestr("content.json", json.dumps([{"rootTopic": {"title": "公会赛"}}], ensure_ascii=False))

    parsed = parse_xmind_file(good)
    assert parsed["root_title"] == "足球直播"
    assert parsed["path_count"] == 2

    res = import_xmind_directory(
        db_session,
        project_id=1,
        directory_path=str(tmp_path),
        include_keywords=["足球", "直播"],
        exclude_keywords=["公会赛"],
        dry_run=False,
    )
    assert res["matched_count"] == 1
    assert res["skipped_count"] == 1
    assert res["imported_sources"] == 1
    assert res["total_chunks"] >= 1


def test_business_cards_and_pack_sync(db_session):
    c1 = upsert_business_card(
        db_session,
        project_id=1,
        card_type="domain_glossary",
        title="热门赛事口径",
        content="热门赛事指首页 home_match 中标记热门的足球或篮球比赛。",
        module_name="sports",
        tags=["glossary"],
    )
    assert c1["source_id"] is not None
    assert c1["chunks_created"] >= 1

    c2 = upsert_business_card(
        db_session,
        project_id=1,
        card_type="page_spec",
        title="移动端首页 H5 规范",
        content="Android Chrome 与 iPhone Safari 视口下无水平溢出，底部导航不被广告遮挡。",
        module_name="mobile-h5",
    )
    assert c2["source_id"] is not None

    c3 = upsert_business_card(
        db_session,
        project_id=1,
        card_type="user_journey",
        title="首页到直播间主链路",
        content="打开首页 -> 切换篮球 -> 进入赛事详情 -> 校验无控制台报错。",
    )
    assert c3["source_id"] is not None

    sync_res = sync_pack_to_knowledge_base(db_session, project_id=1, pack_slug="demo-webapp")
    assert sync_res["pack_slug"] == "demo-webapp"
    assert sync_res["synced_sources"] >= 5
    assert sync_res["total_chunks"] >= 5
    assert sync_res["suites_synced"] >= 1
    assert sync_res["relations_created"] >= 1

    listing = list_business_cards(db_session, project_id=1)
    assert listing["readiness_score"] == 100
    assert listing["counts"]["domain_glossary"] >= 1
    assert listing["counts"]["pack_doc"] >= 1


def test_nl_planner_recommended_client_detection():
    assert _detect_recommended_client("用安卓真机 Google 浏览器测试首页和篮球页") == "android_real_chrome"
    assert _detect_recommended_client("在 iPhone Safari 上检查直播间交互和布局") == "ios_real_safari"
    assert _detect_recommended_client("冒烟测试核心接口和首页") == "desktop_chromium"


def test_learned_facts_page_discovery_lanhu_sync_and_rag_recall(db_session):
    from app.models.lanhu_evidence import LanhuEvidencePage
    from app.services.knowledge import search_service

    # 1. Dual-write learned facts
    saved_n = sync_learned_facts_to_kb(
        db_session,
        project_id=1,
        pack_slug="demo-webapp",
        instruction="核验安卓真机首页视口与广告合规",
        facts=["OPPO Find X3 Chrome 视口为 360x716 且无水平溢出", "篮球页独立走 basketball-service 微服务"],
    )
    assert saved_n == 2

    # 2. Automatic page discovery into page_spec
    def fake_visitor(url: str):
        return {
            "final_url": url,
            "http_status": 200,
            "title": "Camel Live Mobile Home",
            "dir": "ltr",
            "text": "Live football matches and basketball schedule",
            "console_errors": [],
            "failed_requests": [],
            "interactive_dom_snapshot": [
                {"tag": "button", "css_hint": "button.tab-basketball", "text": "Basketball"},
                {"tag": "a", "css_hint": "a.nav-tips", "text": "Tips"},
            ],
            "xhr_requests": [
                {"method": "GET", "url": "https://api.example.test/camel-service/ee/sports_live/home_match", "status": 200, "type": "xhr"},
            ],
            "client_evidence": {"client_kind": "android_real_chrome", "device_model": "OPPO PEDM00", "real_device": True},
            "mobile_checks": {"viewport_width": 360, "viewport_height": 716, "scroll_width": 360, "horizontal_overflow": False},
        }

    disc = discover_page_to_knowledge(
        db_session,
        project_id=1,
        url="https://app.example.test/",
        client_target="android_real_chrome",
        visitor=fake_visitor,
    )
    assert disc["http_status"] == 200
    assert disc["interactive_count"] == 2
    assert disc["xhr_count"] == 1
    assert disc["relations_created"] == 1

    # 3. Lanhu evidence page sync
    db_session.add(
        LanhuEvidencePage(
            job_id=101,
            project_id=1,
            page_id="p-silver-1",
            page_name="体育银钻任务中心",
            page_path="/tasks/silver",
            folder="体育银钻系统",
            merged_text="体育银钻系统支持每日签到领取银钻，禁止未登录用户触发兑换操作。",
        )
    )
    db_session.flush()
    lanhu_res = sync_lanhu_pages_to_kb(db_session, project_id=1)
    assert lanhu_res["synced_sources"] == 1

    # 4. Verify RAG hybrid_search recalls these newly synced items
    hits = search_service.hybrid_search(db_session, project_id=1, query="体育银钻 签到", top_k=5)
    assert len(hits) >= 1
    assert any("银钻" in h.snippet or "银钻" in h.title for h in hits)

