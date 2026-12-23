"""Bounded findings. An API match is not evidence of editorial intent."""

from __future__ import annotations


def explain(row: dict, title: str, priority: str, *, care_id: str | None = None) -> dict | None:
    device = row.get("device", {})
    phases = device.get("news", [])
    failed = [a for a in row.get("assertions", []) if a.get("status") == "FAIL"]
    reason = ""
    if care_id:
        from app.services.eval.care_blockers import diagnose

        care_finding = diagnose(care_id, row)
        if care_finding:
            return care_finding
    if row.get("business_outcome") == "BLOCKED" or row.get("outcome") == "BLOCKED":
        return {"category": "证据不足", "reason": row.get("reason") or "请补充独立观测后复测"}
    if row.get("session_outcome") == "FAIL" and row.get("business_outcome") != "FAIL":
        return {"category": "浏览器会话", "reason": "单独排查网络、资源与页面健康，不据此推断业务错误"}
    if any(p.get("title_mismatches") for p in phases):
        category, reason = "展示差异", "同稿标题与接口不一致，需排查转换、缓存与版本"
    elif any(p.get("shared_placeholders") for p in phases):
        category, reason = "上游内容", "接口已含疑似占位文案，需用同稿运营配置复核来源及意图"
    elif row.get("business_outcome") == "FAIL":
        category, reason = "业务现象", "实测与验收要求不符，原因待复核"
    else:
        return None
    finding: dict = {"category": category, "reason": reason}
    if failed and row.get("business_outcome") == "FAIL":
        ids = list(dict.fromkeys(str(i) for phase in phases for i in phase.get("ids", [])))
        steps = [f"在 Test5 使用 {row['client']} 复现 {title}"]
        if ids:
            steps.append("核对稿件 " + "、".join(ids))
        steps.extend(f"{a['check']}，预期 {a.get('expected')}，实测 {a.get('actual')}"[:500] for a in failed)
        finding["draft"] = {"title": f"[{priority}] {title}", "steps": steps}
    return finding
