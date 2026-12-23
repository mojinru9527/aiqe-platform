"""Prerequisites of the shared Test5 runner. No inherited verdicts."""

from app.services.eval.care_scope import WEB
from app.services.eval import care_routes

REQUIREMENTS = (
    ("BLOCKED_PERMISSION", "共享 Test5 禁止管理员本人降权、停用和重置，需可恢复的备用管理员", "ACC-14"),
    ("BLOCKED_RESOURCE", "需要专用短效登录和受控失效条件", "NEXT-10"),
    (
        "NEEDS_REVIEW",
        "先确认冲突配置、统计、权限或草稿的产品口径",
        "SET-08 SET-15 KPI-06 TPL-04 SEAT-18 IM-06 QUICK-04 MC-28 MC-30",
    ),
    ("BLOCKED_RESOURCE", "需要独立人工客服参与盲测", "NEXT-08"),
    (
        "BLOCKED_PERMISSION",
        "共享环境禁止更改全局运营设置",
        "SET-01 SET-02 SET-03 SET-04 SET-05 SET-06 SET-09 SET-10 SET-11 SET-12 SET-13 SET-16",
    ),
    (
        "BLOCKED_PERMISSION",
        "禁止在共享租户增删、提降权或更改其他账号及凭据",
        "ACC-01 ACC-02 ACC-04 ACC-06 ACC-07 ACC-08 ACC-09 ACC-10 ACC-13 ACC-15 ACC-17 "
        "PWD-04 PWD-05 RBA-03 SEAT-11 SEAT-12",
    ),
    ("BLOCKED_RESOURCE", "缺隔离队列，不能制造全员离线、满员或占用最后名额", "FLOW-07 FLOW-10 NEXT-04 SEAT-08"),
    (
        "BLOCKED_RESOURCE",
        "无可撤销的成交及隔离统计样本，禁止真实登记",
        "NEXT-06 ARC-04 ARC-05 KPI-01 KPI-02 KPI-03 KPI-04 KPI-07",
    ),
    ("NEEDS_REVIEW", "需独立确认产品口径或人工测评", "OPS-04 ACC-11"),
)


def dependency(key):
    for category, reason, cases in REQUIREMENTS:
        if key in cases.split():
            return category, reason
    return None


def assess(lab, key, facts, details=None, reason="", category="CAPABILITY_GAP"):
    """Partial evidence can reveal a defect, but never certify a case."""
    from app.services.eval.care_contract import CHECKS

    expected = CHECKS[key]
    if not facts or facts.keys() - expected.keys():
        raise ValueError("unbound observations")
    lab.record(key, details=details, reason=reason, **{name: facts.get(name) for name in expected})
    row = lab.rows.get((key, WEB))
    if row and row["outcome"] == "BLOCKED":
        row["gap"] = category


# Explicit routes prevent a catalog-only request from borrowing another test's browser session.
FORM_CASES = set("ACC-03 ACC-05 INB-02 SET-07 VIS-04 RBA-06 RBA-09 SET-14".split())
MEMBER_CASES = set(
    "MC-01 MC-02 MC-03 MC-04 MC-05 MC-06 MC-07 MC-08 MC-09 MC-12 MC-17 "
    "MC-20 MC-21 MC-22 MC-24 MC-26 MC-27 MC-29 INB-03 INB-04 INB-07".split()
)
SEAT_CASES = set("NEXT-01 NEXT-02 SEAT-04 RBA-02 RBA-04 ARC-03 SEAT-14 TR-23 MC-14 MC-16 MC-23".split())
TRANSLATION_CASES = {f"TR-{i:02}" for i in range(1, 33) if i != 23}
FORM_CASES.update(care_routes.FORMS)
MEMBER_CASES.update(care_routes.MEMBER)
SEAT_CASES.update(care_routes.SEATS)
ROUTED = (
    {"NEXT-05"} | FORM_CASES | MEMBER_CASES | SEAT_CASES | TRANSLATION_CASES | care_routes.DESK | {"RBA-01", "OPEN-06"}
)


def readiness(key, checks):
    resource = dependency(key)
    if resource:
        return {"category": resource[0], "requires": resource[1]}
    if key in {"NEXT-05", "UX-02", "RBA-08"}:
        return {
            "category": "CAPABILITY_GAP",
            "requires": {
                "NEXT-05": "系统键盘和输入法候选词事件，需手机原生自动化",
                "UX-02": "读屏播报及输入焦点的独立观测",
                "RBA-08": "操作系统通知中心与旧身份登出后的隔离证据",
            }[key],
        }
    if key in {"LINK-01", "LINK-06"}:
        return {
            "category": "CAPABILITY_GAP",
            "requires": "仅支持能明确绑定客服地址与开关的 Konfi 响应，未验证的配置结构不替换",
        }
    if key in care_routes.LIVE:
        return {
            "requires": "Test5 可播放赛事、客服入口与直播帧，隔离页观测",
        }
    if key == "OPEN-06":
        return {"requires": "独立访客，草稿和快捷提问可同时操作"}
    if key in {"TPL-01", "TPL-02", "TPL-03", "INB-09", "NEXT-07", "RBA-05"}:
        return {"requires": "两名临时坐席和可恢复的私人模板，跨权限切换需独立身份"}
    if key in SEAT_CASES:
        return {"requires": "两名独立普通坐席和专用会话"}
    if key in MEMBER_CASES:
        return {"requires": "主站测试身份及独立浏览器上下文"}
    if key in TRANSLATION_CASES:
        return {"requires": "双端原文、预览、实收及双语语义复核"}
    if key in care_routes.DESK:
        return {"requires": "专用会话与可回收测试数据，独立观测动作和结果"}
    if key in ROUTED:
        return {"requires": "独立工作台，表单仅检查不提交"}
    return {"category": "CAPABILITY_GAP", "requires": "需专用执行与观测：" + "、".join(checks)}
