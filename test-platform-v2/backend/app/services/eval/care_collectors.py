"""Bounded, isolated Test5 probes. No command, origin or credentials from model/user text."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from app.core.target_env import care_api_url, care_env_name, care_subprotocol
from app.services.eval.care import PORTAL, PROTOCOL, WEB, result
from app.services.eval.change_sources import digest
from app.services.eval.evidence import check
from app.services.eval.mobile_h5 import store_screenshots
from app.services.eval.planning import CHANNELS


def protocol(report: dict, rc: int):
    if report.get("mode") != "smoke" or report.get("environment") != care_env_name():
        raise ValueError("客服来源不匹配")
    record = report["smoke"]
    ordered = [s for group in PROTOCOL.values() for s in group]
    checks = record["checks"]
    actual = [c["step"] for c in checks]
    if actual != ordered or any(type(c.get("passed")) is not bool for c in checks):
        raise ValueError("未取得完整单会话证据")
    complete = rc == 0 and report.get("result") == "COMPLETED" and record.get("unresolved") is False
    observed = {c["step"]: c["passed"] for c in checks}
    if not complete:
        observed["logout"] = False
    return observed, digest(report)


def smoke(root: Path, user: str, password: str, snapshot: dict):
    config = root / "config.test5.json"
    tool = root / ("cs-loadtest.exe" if os.name == "nt" else "cs-loadtest")
    raw = json.loads(config.read_text(encoding="utf8"))
    care = raw["care"]
    if (
        not root.is_absolute()
        or raw["env_name"] != care_env_name()
        or care["origin"] != PORTAL.rstrip("/")
        or care["api"] != care_api_url()
        or care["guest_ws"] != "/ws/guest"
        or care["staff_ws"] != "/ws/staff"
        or care["subprotocol"] != care_subprotocol()
        or care.get("binding", {}).get("enabled")
    ):
        raise ValueError("仅允许受控测试环境直访单会话")
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "WINDIR", "HOME", "USERPROFILE")
    }
    env.update(CARE_STAFF_USER=user, CARE_STAFF_PASSWORD=password)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "receipt.json"
        proc = subprocess.run(
            [str(tool), "-config", str(config), "-mode", "smoke", "-execute", "-out", str(path)],
            cwd=root,
            env=env,
            timeout=180,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        report = json.loads(path.read_text(encoding="utf-8-sig"))
        snapshot["smoke"], snapshot["trace"] = protocol(report, proc.returncode)
        record = report["smoke"]
        if not all(snapshot["smoke"].values()):
            snapshot["reason"] = "单会话有失败，请复核会话归属及清理"
            return None
        return record["test_tag"], record["test_conversation_prefix"]


def visit(client, es, resume=False):
    from app.qa_agent.mobile_devices import visit_browser_on_client
    from app.services.eval.collectors import _desktop

    if client == WEB:
        observed = asyncio.run(_desktop(PORTAL, news=False))
    else:
        observed = visit_browser_on_client(PORTAL, client_target=client, owner=f"eval:{es.id}:care", timeout_seconds=45)
    layout = observed.get("mobile_checks", {})
    proof = observed.get("client_evidence", {})
    facts = observed.get("care") or {}
    here = observed.get("final_url") == PORTAL
    if not here or observed.get("http_status") not in (200, 304) or not observed.get("visible"):
        return result(
            client,
            [check("独立站首屏可用", None, True)],
            reason=f"地址、网络或前台状态不足，HTTP {observed.get('http_status')}，不能判断访客功能",
        )
    if facts.get("resumed") and not resume:
        return result(
            client,
            [check("全新访客", None, True)],
            {"model": proof.get("device_model")},
            "设备已激活旧会话，未保存正文或清理设备数据，请使用独立访客复测",
        )
    shots = store_screenshots(es.project_id, es.id, observed)
    checks = [
        check("访客端地址", here, True),
        check("目标端", proof.get("client_kind"), client),
        check(
            "前台与网络观测",
            True if all(observed.get(k) is True for k in ("visible", "network_observed", "http_observed")) else None,
            True,
        ),
        check("沿用空闲测试访客，未保存旧正文", True if not shots else False, True)
        if facts.get("resumed")
        else check("截图", True if shots else None, True),
        check("默认助手", facts.get("bot"), True),
        check("联系人工按钮", facts.get("handoff"), True),
        check("可编辑文本框上限", facts.get("input"), 2000),
        check("横向溢出", layout.get("horizontal_overflow"), False),
        check("缺少样式", layout.get("missing_stylesheets"), 0),
    ]
    if client != WEB:
        checks.append(check("实机", True if proof.get("real_device") is True else None, True))
    from app.services.eval.care_contract import companion_receipt_metadata

    companion = companion_receipt_metadata(
        "CARE-UI",
        {
            "default_assistant_visible": facts.get("bot"),
            "handoff_entry_visible": facts.get("handoff"),
            "input_maxlength": facts.get("input"),
            "resumed_session": bool(facts.get("resumed")),
            "ui_variant": facts.get("uiVariant"),
        },
    )
    return result(
        client,
        checks,
        {
            "resumed": bool(facts.get("resumed")),
            "model": proof.get("device_model"),
            "http_status": observed.get("http_status"),
            "ui_variant": facts.get("uiVariant"),
            "width": layout.get("viewport_width"),
            "screenshots": shots,
            "observed_at": datetime.now(UTC).isoformat(),
            "errors": observed.get("console_errors", [])[:10],
            "resources": observed.get("failed_requests", [])[:10],
            **companion,
        },
    )


def collect(es, refs):
    import hashlib
    from app.services.eval.care_desktop import desktop
    from app.services.eval.care_journey import Lab, issue
    from app.services.eval.care_scope import gap

    snapshot: dict = {"batch": getattr(es, "eval_set_hash", None), "smoke": {}, "visits": {}, "desktop": {}}
    spec = refs["care"]
    scope = spec.get("scope")
    if not scope or scope["invalid"] or scope.get("plan_only"):
        return {**snapshot, "stop": "非 Test5 或旧版范围，请重新生成"}
    if scope.get("plan_gap"):
        return snapshot
    suffix = str(es.project_id)
    root = os.getenv("QA_CARE_ROOT_" + suffix, "")
    user = os.getenv("QA_CARE_USER_" + suffix, "")
    password = os.getenv("QA_CARE_PASSWORD_" + suffix, "")
    allowed = spec["smoke"] and scope["smoke"] and not scope["denied"]
    enabled = bool(es.project_id > 0 and allowed and root and user and password)
    marker = None
    clients = [
        c
        for c in CHANNELS[1:]
        if c in scope.get("browsers", refs["requested_clients"]) and (c == WEB or scope["mobile"])
    ]
    if not enabled:
        snapshot["reason"] = "未授权有状态操作或缺少项目 Test5 工具、测试坐席"
    lease = Path(tempfile.gettempdir()) / ("care-test5-" + hashlib.sha256(user.lower().encode()).hexdigest() + ".lock")
    acquired = False
    safe = False
    try:
        if enabled:
            try:
                with lease.open("x") as handle:
                    acquired = True
                    handle.write(f"{es.project_id}/{es.id}")
                marker = True if scope.get("standalone") else smoke(Path(root), user, password, snapshot)
            except FileExistsError:
                snapshot["reason"] = "专用坐席已占用或上次清理待核验"
            except Exception as exc:
                snapshot["reason"] = f"单会话不完整，需核对清理 ({type(exc).__name__})"
        for client in clients:
            if scope.get("standalone"):
                continue
            try:
                snapshot["visits"][client] = visit(client, es, scope.get("resume", False))
            except Exception as exc:
                snapshot["visits"][client] = gap(
                    client, "BLOCKED_RESOURCE", f"请核对设备连接、解锁及前台页面 ({type(exc).__name__})"
                )
        if WEB in clients:
            keys = [k for k in spec["desktop"] if marker or k not in {"OPEN-07", "AUTH-09"}]
            if marker and "AUTH-08" in keys:
                keys.remove("AUTH-08")
                if "AUTH-09" not in keys:
                    keys.append("AUTH-09")
            if keys:
                try:
                    asyncio.run(desktop(es, snapshot["desktop"], marker, user, password, keys))
                except Exception as exc:
                    snapshot["desktop_error"] = type(exc).__name__
        lab = Lab(es, refs, snapshot)
        if spec["journey"] and (marker or scope["host"]):
            try:
                asyncio.run(lab.run(user if marker else "", password if marker else ""))
            except Exception as exc:
                snapshot["journey_error"] = issue(exc)
        if not marker and allowed:
            snapshot.setdefault("reason", "单会话没有完整回执，需核验坐席清理状态")
            for client in clients:
                lab.missing(" ".join(spec["journey"]), snapshot["reason"], "BLOCKED_RESOURCE", client)
        safe = bool(marker and not snapshot.get("unsafe"))
        if acquired and not safe:
            snapshot["unsafe"] = True
        return snapshot
    finally:
        if acquired and safe:
            lease.unlink(missing_ok=True)
