"""M3 Verification: Multi-Role Cross-System Reconciliation, Mobile Frame Persistence & Private Pack v2.1."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
import yaml
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.db import Base
from app.models import qa_agent as _qa_models  # noqa: F401
from app.models import qa_governance as _gov_models  # noqa: F401
from app.models.qa_governance import QaDefectLedger
from app.qa_agent.engine import (
    AgentRuntime,
    RunEventBroker,
    build_pack_v2_executor,
    run_cross_system_reconciliation,
)
from app.qa_agent.pack_loader import load_pack_from_dir
from app.qa_agent.schema import CrossSystemCheckSpec, CrossSystemQuerySpec


def _make_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)()


def _write_sample_pack(root: Path, *, probe_code: str, include_bad_probe: bool = False) -> Path:
    pdir = root / "sample-v21"
    (pdir / "probes").mkdir(parents=True)
    (pdir / "project.yaml").write_text(
        yaml.safe_dump(
            {
                "slug": "sample-v21",
                "display_name": "Sample Multi-System Pack",
                "pack_version": "v2",
                "environments": {
                    "test": {
                        "web_url": "https://web.example.test",
                        "api_url": "https://api.example.test",
                        "admin_url": "https://admin.example.test",
                        "extra_urls": {"config_center": "https://config.example.test"},
                    }
                },
                "target_boundary": {
                    "allowed_origins": [
                        "https://web.example.test",
                        "https://api.example.test",
                        "https://admin.example.test",
                        "https://config.example.test",
                    ],
                    "denied_paths": ["/pay", "/recharge"],
                },
            }
        ),
        encoding="utf-8",
    )
    (pdir / "probes" / "check_ttl.py").write_text(probe_code, encoding="utf-8")
    if include_bad_probe:
        (pdir / "probes" / "evil_probe.py").write_text("import os\nprint(os.listdir('.'))\n", encoding="utf-8")
    (pdir / "cross_checks.yaml").write_text(
        yaml.safe_dump(
            {
                "checks": {
                    "entitlement_sync": {
                        "title": "Admin x Config x API Entitlement Sync",
                        "compare_mode": "match_expected",
                        "sources": [
                            {
                                "system_key": "admin",
                                "label": "Admin Console",
                                "path": "/api/status",
                                "extract_path": "data.exempt",
                                "expected_value": False,
                            },
                            {
                                "system_key": "config_center",
                                "label": "Config Center",
                                "path": "/api/rules",
                                "extract_path": "data.exempt",
                                "expected_value": False,
                            },
                            {
                                "system_key": "api",
                                "label": "User API",
                                "path": "/api/bootstrap",
                                "extract_path": "data.exempt",
                                "expected_value": False,
                            },
                        ],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return pdir


def test_private_pack_v21_discovery_and_ast_rejection(tmp_path: Path):
    safe_probe = '"""Verify cache header probe"""\nprint("ttl-probe-ok")\n'
    pdir = _write_sample_pack(tmp_path, probe_code=safe_probe, include_bad_probe=False)
    pack = load_pack_from_dir(pdir)
    assert "check_ttl" in pack.custom_probes
    assert pack.custom_probes["check_ttl"].title == "Verify cache header probe"
    assert "entitlement_sync" in pack.cross_checks
    assert pack.environments["test"].extra_urls["config_center"] == "https://config.example.test"

    # Malicious probe importing `os` MUST be rejected fail-closed at load time
    bad_root = tmp_path / "bad"
    bad_dir = _write_sample_pack(bad_root, probe_code=safe_probe, include_bad_probe=True)
    with pytest.raises(ValueError, match="AST security audit"):
        load_pack_from_dir(bad_dir)


def test_cross_system_reconciliation_pass_conflict_and_redline_block(tmp_path: Path):
    safe_probe = '"""TTL probe"""\nprint("ok")\n'
    pack = load_pack_from_dir(_write_sample_pack(tmp_path, probe_code=safe_probe))
    db = _make_db()
    broker = RunEventBroker()
    rt = AgentRuntime(broker=broker)
    try:
        # 1. Conflict case -> FAIL + Defect Ledger entry + frame_updated diff event
        def _conflict_handler(request: httpx.Request) -> httpx.Response:
            host = request.url.host
            if host == "api.example.test":
                return httpx.Response(200, json={"data": {"exempt": True}}, headers={"x-cache": "HIT", "age": "612"})
            return httpx.Response(200, json={"data": {"exempt": False}}, headers={"cache-control": "no-store"})

        conflict_factory = lambda timeout: httpx.Client(transport=httpx.MockTransport(_conflict_handler), timeout=timeout, trust_env=False)
        with patch.object(rt, "_resolve_pack", return_value=pack):
            res = rt.run_cross_system_check(
                db,
                project_id=5,
                user_id=1,
                pack_slug=pack.slug,
                check_id="entitlement_sync",
                http_client_factory=conflict_factory,
            )
        assert res["status"] == "COMPLETED"
        assert res["report"]["release_verdict"] == "NO_GO"
        assert len(res["findings"]) == 1
        events = broker.list_events(res["run_id"])
        assert any(e["event_type"] == "frame_updated" and e["payload"].get("kind") == "cross_system_reconciliation" for e in events)
        assert any(e["event_type"] == "defect_created" for e in events)
        assert db.query(QaDefectLedger).filter(QaDefectLedger.project_id == 5).count() == 1

        # 2. All aligned -> PASS
        ok_factory = lambda timeout: httpx.Client(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"data": {"exempt": False}})),
            timeout=timeout,
            trust_env=False,
        )
        pass_res = run_cross_system_reconciliation(
            db, 5, pack, run_id="run-ok", spec=pack.cross_checks["entitlement_sync"], http_client_factory=ok_factory
        )
        assert pass_res["outcome"] == "PASS" and pass_res["conflicts"] == []

        # 3. Denied redline path -> BLOCKED fail-closed
        evil_spec = CrossSystemCheckSpec(
            check_id="redline-check",
            title="Should Block Pay",
            sources=[
                CrossSystemQuerySpec(system_key="api", path="/pay/subscribe"),
                CrossSystemQuerySpec(system_key="admin", path="/api/status"),
            ],
        )
        blocked_res = run_cross_system_reconciliation(
            db, 5, pack, run_id="run-blk", spec=evil_spec, http_client_factory=ok_factory
        )
        assert blocked_res["outcome"] == "BLOCKED"
        assert any(r["status"] == "BLOCKED" for r in blocked_res["rows"])
    finally:
        db.close()


def test_mobile_frame_artifact_persistence_and_offline_block(tmp_path: Path):
    safe_probe = '"""TTL probe"""\nprint("ok")\n'
    pack = load_pack_from_dir(_write_sample_pack(tmp_path, probe_code=safe_probe))
    fake_png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    captured_events: list[tuple[str, dict]] = []

    executor = build_pack_v2_executor(
        run_id="run-mob-1",
        pack=pack,
        environment="test",
        artifacts_root=tmp_path / "artifacts",
        on_event=lambda et, ep: captured_events.append((et, ep)),
    )
    handler = executor._handlers["mobile_probe"]

    # 1. Real mobile screenshot saved & emitted with is_mobile=True
    with patch(
        "app.qa_agent.mobile_devices.visit_browser_on_client",
        return_value={"http_status": 200, "screenshot_png": fake_png, "console_errors": []},
    ):
        res_ok = asyncio.run(
            handler(
                {
                    "environment": {"web_url": "https://web.example.test"},
                    "step": {"id": "M1", "params": {"path": "/vip"}},
                    "client_target": "android_real_chrome",
                }
            )
        )
    assert res_ok["outcome"] == "PASS"
    assert res_ok["evidence"]["is_mobile"] is True
    assert res_ok["evidence"]["screenshot_path"]
    assert any(et == "frame_updated" and ep.get("is_mobile") is True for et, ep in captured_events)

    # 2. Offline mobile device returns honest BLOCKED with setup hints (never fake PASS)
    with patch(
        "app.qa_agent.mobile_devices.visit_browser_on_client",
        return_value={"blocked": True, "blocked_reason": "DEVICE_OFFLINE", "setup_hints": ["Connect USB and enable debugging"]},
    ):
        res_blk = asyncio.run(
            handler(
                {
                    "environment": {"web_url": "https://web.example.test"},
                    "step": {"id": "M2", "params": {"path": "/vip"}},
                    "client_target": "ios_real_safari",
                }
            )
        )
    assert res_blk["outcome"] == "BLOCKED"
    assert "DEVICE_OFFLINE" in res_blk["reason"]


def test_pack_probe_runtime_execution_and_openapi_routes(tmp_path: Path):
    safe_probe = '"""Verify cache header probe"""\nemit_trace("ttl", observation={"ttl": 60}, assertions=[{"passed": 60 > 0}])\nprint("private-probe-verified")\n'
    pack = load_pack_from_dir(_write_sample_pack(tmp_path, probe_code=safe_probe))
    db = _make_db()
    broker = RunEventBroker()
    rt = AgentRuntime(broker=broker)
    try:
        with patch.object(rt, "_resolve_pack", return_value=pack):
            exts = rt.get_pack_extensions(db, project_id=1, pack_slug=pack.slug)
            assert exts["custom_probes"][0]["probe_id"] == "check_ttl"
            assert exts["cross_checks"][0]["check_id"] == "entitlement_sync"

            run_res = rt.run_pack_probe(
                db, project_id=1, user_id=2, pack_slug=pack.slug, probe_id="check_ttl", sync_mode=True
            )
        assert run_res["status"] == "COMPLETED"
        assert run_res["report"]["release_verdict"] == "GO"
        assert any(e["event_type"] == "sandbox_output" and "private-probe-verified" in str(e["payload"].get("stdout", "")) for e in broker.list_events(run_res["run_id"]))

        from app.main import app as fastapi_app

        paths = set(fastapi_app.openapi()["paths"].keys())
        assert "/api/v1/qa-agent/packs/{slug}/extensions" in paths
        assert "/api/v1/qa-agent/packs/{slug}/probes/{probe_id}/run" in paths
        assert "/api/v1/qa-agent/v2/cross-system-check" in paths
    finally:
        db.close()
