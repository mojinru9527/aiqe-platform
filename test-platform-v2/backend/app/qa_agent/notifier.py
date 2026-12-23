"""Generic QA Agent Webhook / Feishu / DingTalk (Custom Webhook & Enterprise Internal App) notifier."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from collections.abc import Callable

import httpx


def _read_env_fallback(key: str) -> str:
    val = os.environ.get(key, "").strip()
    if val:
        return val
    env_file = Path(__file__).resolve().parents[2] / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                ek, ev = line.split("=", 1)
                if ek.strip() == key:
                    return ev.strip()
    return ""


def _build_markdown(pack_name: str, run: dict[str, Any]) -> tuple[str, str, str]:
    outcome = str(run.get("outcome") or "UNKNOWN")
    suite_name = str(run.get("suite_name") or run.get("suite_id") or "")
    passed = int(run.get("passed_cases") or 0)
    total = int(run.get("total_cases") or 0)
    failed = int(run.get("failed_cases") or 0)
    blocked = int(run.get("blocked_cases") or 0)
    run_id = str(run.get("id") or "")[:8]
    summary_line = f"[{outcome}] {pack_name} / {suite_name} (通过 {passed}/{total}, 失败 {failed}, 阻塞 {blocked}, Run {run_id})"
    title = f"QA Agent 巡检通知: {outcome}"
    md_text = (
        f"### 🤖 资深测试 AI Agent 巡检通知\n"
        f"- **结果**: **{outcome}**\n"
        f"- **项目/套件**: {pack_name} / {suite_name}\n"
        f"- **统计**: 通过 {passed}/{total}，失败 {failed}，阻塞 {blocked}\n"
        f"- **Run**: `{run_id}`"
    )
    return title, md_text, summary_line


def _format_payload(channel: str, *, pack_name: str, run: dict[str, Any]) -> dict[str, Any]:
    title, md_text, summary_line = _build_markdown(pack_name, run)
    outcome = str(run.get("outcome") or "UNKNOWN")
    suite_name = str(run.get("suite_name") or run.get("suite_id") or "")
    ch = (channel or "webhook").lower()
    if ch == "feishu":
        return {
            "msg_type": "text",
            "content": {"text": f"🤖 资深测试 AI Agent 巡检通知\n{summary_line}"},
        }
    if ch == "dingtalk":
        return {
            "msg_type": "markdown",
            "markdown": {"title": title, "text": md_text},
        }
    return {
        "event": "qa_agent.run_completed",
        "pack_name": pack_name,
        "run_id": run.get("id"),
        "suite_id": run.get("suite_id"),
        "suite_name": suite_name,
        "outcome": outcome,
        "passed_cases": int(run.get("passed_cases") or 0),
        "total_cases": int(run.get("total_cases") or 0),
        "failed_cases": int(run.get("failed_cases") or 0),
        "blocked_cases": int(run.get("blocked_cases") or 0),
        "summary": summary_line,
    }


def _send_dingtalk_enterprise_app(
    cfg: dict[str, Any],
    *,
    pack_name: str,
    run: dict[str, Any],
    factory: Callable[[int], httpx.Client],
) -> dict[str, Any]:
    """Send markdown via DingTalk Enterprise Internal App Robot OpenAPI v1.0."""
    client_id = str(cfg.get("client_id") or cfg.get("robot_code") or "").strip() or _read_env_fallback("DINGTALK_APP_CLIENT_ID")
    client_secret = _read_env_fallback("DINGTALK_APP_CLIENT_SECRET")
    robot_code = str(cfg.get("robot_code") or "").strip() or _read_env_fallback("DINGTALK_APP_ROBOT_CODE") or client_id
    raw_uids = cfg.get("user_ids")
    if isinstance(raw_uids, list):
        user_ids = [str(u).strip() for u in raw_uids if str(u).strip()]
    else:
        uid_str = str(raw_uids or "").strip() or _read_env_fallback("DINGTALK_APP_USER_IDS")
        user_ids = [u.strip() for u in uid_str.replace("，", ",").split(",") if u.strip()]
    open_conv_id = str(cfg.get("open_conversation_id") or "").strip() or _read_env_fallback("DINGTALK_APP_OPEN_CONVERSATION_ID")

    if not client_id or not client_secret:
        return {
            "sent": False,
            "status_code": 0,
            "channel": "dingtalk_app",
            "detail": "缺少 DINGTALK_APP_CLIENT_ID / DINGTALK_APP_CLIENT_SECRET（请在后端 .env 配置）",
        }
    if not user_ids and not open_conv_id:
        return {
            "sent": False,
            "status_code": 0,
            "channel": "dingtalk_app",
            "detail": "请填写接收人 userId（单聊）或群 openConversationId（群聊）",
        }

    title, md_text, _ = _build_markdown(pack_name, run)
    msg_param = json.dumps({"title": title, "text": md_text}, ensure_ascii=False)
    try:
        with factory(10) as client:
            tok_resp = client.post(
                "https://api.dingtalk.com/v1.0/oauth2/accessToken",
                json={"appKey": client_id, "appSecret": client_secret},
            )
            if tok_resp.status_code >= 400:
                return {
                    "sent": False,
                    "status_code": tok_resp.status_code,
                    "channel": "dingtalk_app",
                    "detail": f"获取钉钉 accessToken 失败: HTTP {tok_resp.status_code}",
                }
            access_token = str((tok_resp.json() or {}).get("accessToken") or "")
            if not access_token:
                return {
                    "sent": False,
                    "status_code": tok_resp.status_code,
                    "channel": "dingtalk_app",
                    "detail": "钉钉未返回 accessToken",
                }
            headers = {"x-acs-dingtalk-access-token": access_token}
            if user_ids:
                send_resp = client.post(
                    "https://api.dingtalk.com/v1.0/robot/oToMessages/batchSend",
                    headers=headers,
                    json={
                        "robotCode": robot_code,
                        "userIds": user_ids[:20],
                        "msgKey": "sampleMarkdown",
                        "msgParam": msg_param,
                    },
                )
            else:
                send_resp = client.post(
                    "https://api.dingtalk.com/v1.0/robot/groupMessages/send",
                    headers=headers,
                    json={
                        "robotCode": robot_code,
                        "openConversationId": open_conv_id,
                        "msgKey": "sampleMarkdown",
                        "msgParam": msg_param,
                    },
                )
            ok = send_resp.status_code < 400
            detail = f"HTTP {send_resp.status_code}"
            if not ok:
                detail = f"HTTP {send_resp.status_code}: {send_resp.text[:160]}"
            return {
                "sent": ok,
                "status_code": send_resp.status_code,
                "channel": "dingtalk_app",
                "detail": detail,
            }
    except Exception as exc:
        return {"sent": False, "status_code": 0, "channel": "dingtalk_app", "detail": str(exc)[:200]}


def notify_run_result(
    notification_cfg: dict[str, Any] | None,
    *,
    pack_name: str,
    run: dict[str, Any],
    force: bool = False,
    client_factory: Callable[[int], httpx.Client] | None = None,
) -> dict[str, Any]:
    """Send non-blocking notification when configured and condition matches."""
    cfg = notification_cfg or {}
    if not force and not cfg.get("enabled"):
        return {"sent": False, "skipped": True, "reason": "notifications disabled"}

    outcome = str(run.get("outcome") or "").upper()
    if not force and cfg.get("notify_on_fail_only", True) and outcome == "PASS":
        return {"sent": False, "skipped": True, "reason": "PASS suppressed by notify_on_fail_only"}

    channel = str(cfg.get("channel") or "webhook").lower()
    factory = client_factory or (lambda t: httpx.Client(timeout=t, trust_env=False))

    if channel == "dingtalk_app":
        return _send_dingtalk_enterprise_app(cfg, pack_name=pack_name, run=run, factory=factory)

    webhook_url = str(cfg.get("webhook_url") or "").strip()
    if not webhook_url.startswith(("http://", "https://")):
        return {"sent": False, "skipped": True, "reason": "invalid or empty webhook_url"}

    payload = _format_payload(channel, pack_name=pack_name, run=run)
    try:
        with factory(8) as client:
            resp = client.post(webhook_url, json=payload)
        return {
            "sent": resp.status_code < 400,
            "status_code": resp.status_code,
            "channel": channel,
            "detail": f"HTTP {resp.status_code}",
        }
    except Exception as exc:
        return {"sent": False, "status_code": 0, "channel": channel, "detail": str(exc)[:200]}
