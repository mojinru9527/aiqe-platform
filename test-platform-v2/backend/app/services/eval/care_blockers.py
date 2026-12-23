"""Diagnose a single observed case without replacing its outcome or borrowing other runs."""

ENV = "环境与前置条件"
AGENT = "Agent 能力缺口"
DEFECT = "产品缺陷"
LIVE = {"HOST-01", "HOST-02", "HOST-06", "LINK-01", "LINK-02", "LINK-03", "LINK-04", "LINK-06"}


def diagnose(key: str, row: dict) -> dict | None:
    status = row.get("outcome")
    device = row.get("device") or {}
    gap = row.get("gap")
    reason = row.get("reason") or ""
    checks = {a.get("check"): a.get("status") for a in row.get("assertions", [])}
    if status == "FAIL" and key == "RBA-08" and checks.get("旧页签隔离") == "FAIL":
        return dict(category=DEFECT, reason="P0 阻断。旧页签隔离断言失败，需修复后独立复验。")
    if status != "BLOCKED":
        return None
    if gap in {"BLOCKED_PERMISSION", "BLOCKED_RESOURCE", "BLOCKED_ENV"}:
        if key in LIVE and "赛事样本" in reason:
            return dict(category=ENV, reason="需同时具备播放进度、实时帧和唯一客服入口的 Test5 赛事。")
        return dict(category=ENV, reason=reason or "缺少独立的测试资源、权限或安全清理确认。")
    if gap == "NEEDS_REVIEW" and key.startswith("TR-") and checks.get("语义复核") == "BLOCKED":
        return dict(category=ENV, reason="技术断言通过，需独立双语复核人按当前终端回执裁定。")
    if key == "RBA-08" and checks.get("草稿隔离") == "BLOCKED":
        return dict(category="产品风险待复核", reason="本批证据不完整，不能据此解除既有 P0 阻断。")
    if key == "INB-05" and checks.get("登录非VIP") == "BLOCKED":
        return dict(category=ENV, reason="需独立确认测试会员的非 VIP 资格，不能从登记按钮反推。")
    if key == "ACC-14" and "共享" in reason:
        return dict(category=ENV, reason="共享环境未授权改变当前管理员权限，需专用角色及可回收环境。")
    if key == "NTF-02" and "提醒" in reason:
        return dict(category=AGENT, reason="需捕获与本轮消息匹配的通知及真实点击，才能验证切换身份后的权限。")
    if key == "MC-15" and device.get("page_offline_supported") is False:
        return dict(category=AGENT, reason="当前驱动缺少单页离线控制，未执行断网发送。")
    if key == "NEXT-05" and "field_focused" in device:
        if device.get("tab_restored") is True and device.get("app_background_verified") is False:
            return dict(
                category=AGENT,
                reason="仅观测到浏览器页签恢复，不能等同于原生应用切后台恢复，且需系统输入法真实选词证据。",
            )
        return dict(category=AGENT, reason="需系统输入法候选词与回车事件证据。页面合成事件不能证明真实选词。")
    if key in {"MC-08", "HOST-03", "INB-07", "MEM-07"}:
        if (device.get("switch_counts") or {}).get("nonempty") == 1:
            return dict(category=ENV, reason="测试会员输入框非空，草稿归属未确认，已停止写入。")
        desk = device.get("inbox_switch") or {}
        probe = desk.get("counter_probe") or device.get("counter_probe") or {}
        sample = probe.get("before") or {}
        if sample.get("single_control") is True and sample.get("readable") is False:
            return dict(category=AGENT, reason="对照消息已出现一次，未取得可比未读数。不能将不可见的控件计为零。")
    if gap == "CAPABILITY_GAP":
        return dict(category=AGENT, reason=reason or "缺少可独立重放的终端证据。")
    return None
