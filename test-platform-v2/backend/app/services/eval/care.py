"""Test5 customer support plans. Never carry outcomes forward from the reference suite."""

from __future__ import annotations

import json
import re
from pathlib import Path

from app.core.target_env import care_portal_root
from app.services.eval.change_sources import digest
from app.services.eval.planning import CHANNELS
from app.services.eval import care_contract
from app.services.eval.care_routes import LIVE, PARTIAL_ONLY
from app.services.eval.care_scope import ALIASES, HISTORY, MEMBER, classify, gap, resolve

UNSUPPORTED = LIVE & PARTIAL_ONLY
WEB = CHANNELS[1]
PORTAL = care_portal_root()
CATALOG = json.loads(Path(__file__).with_name("care_reference.json").read_text("utf8"))
EXPANSION = json.loads(Path(__file__).with_name("care_v5.json").read_text("utf8"))
TRANSLATIONS = care_contract.TRANSLATION["plan"]
PROTOCOL = {
    "access": ("staff_login_ticket_ready", "guest_lazy_ready"),
    "queue": ("activate_handoff_waiting_push", "waiting_message", "waiting_restore"),
    "chat": ("accept_active_push", "guest_to_staff", "staff_to_guest", "active_restore"),
    "close": ("resolve_bot_push", "history_exactly_once_in_order", "logout"),
}
LABELS = {
    "access": "坐席票据与独立访客鉴权",
    "queue": "申请人工、等待状态推送、留言及重连",
    "chat": "接入推送、双向文本回执、实际送达和重连",
    "close": "恢复机器人、顺序与归档恰好一次、坐席退出",
    "visitor": "独立访客页面、默认助手、人工入口和输入边界",
}
BLOCKERS = {
    "FLOW-09": "缺少第二个隔离坐席和转接资格控制",
    "FLOW-10": "缺少双坐席和最后名额的隔离队列",
    "NEXT-01": "缺少第二个隔离测试坐席",
    "NEXT-02": "缺少第二个隔离测试坐席",
    "NEXT-04": "缺少可控满员队列",
    "NEXT-06": "缺少可还原的成交统计环境，不登记真实成交",
    "NEXT-07": "缺少双坐席与持久化清理环境",
    "NEXT-08": "需独立人工客服的真实答复",
    "NEXT-10": "无凭据失效演练环境",
    "NEXT-05": "浏览器观测不能证明系统软键盘与输入法行为",
    "UX-02": "无实际读屏观测",
}
DESKTOP = {"AUTH-03", "MSG-01", "AUTH-09", "MSG-02", "OPEN-07", "VIEW-04"}


def plan(pack: str, text: str, clients: list, refs: dict):
    from app.core.target_env import is_primary_pack

    if not is_primary_pack(pack) or "客服" not in text:
        return None
    from app.services.eval import care_routes

    scope = resolve(text, clients)
    smoke = scope["smoke"]
    full = scope["full"]
    selected = set(scope["selected"])
    browsers = [c for c in clients if c in CHANNELS[1:]]
    if scope["devices"]:
        browsers = [c for c in browsers if c in scope["devices"]]

    entries = []
    acs: list[dict] = []
    questions = []
    excluded = []

    def add(code, title, expected, targets, kind, priority="P0", pre="", instruction="", dimension="contract"):
        ac = f"AC-{len(acs) + 1}"
        acs.append(dict(id=ac, text=expected, case=code))
        entries.append(
            dict(
                dimension=dimension,
                priority=priority,
                is_hard_gate=priority == "P0",
                title=f"{code} · {title}"[:220],
                source_trace={"ac_ref": ac, "care_id": code},
                preconditions=pre or "Test5 专用测试账号，独立会话，仅处理本次创建的访客",
                target_clients=targets,
                execution_mode="manual_only" if kind == "manual" else "care_evidence",
                executable_spec=dict(
                    care=kind,
                    case=code,
                    instruction=instruction or expected,
                    **({"race_trials": 3 if scope["race_repeats"] else 1} if code == "MC-19" else {}),
                ),
                oracle={"expected": expected, "checks": [] if kind == "manual" else ["care_" + kind]},
            )
        )

    if scope["plan_only"]:
        add("CARE-PLAN", "仅规划，请重新明确执行范围", "未授权实际执行", clients, "policy")
    if set(scope["devices"]) - set(clients):
        add("CARE-CLIENT", "指定终端不可用", "需要核对终端范围", clients, "review")
    if scope["invalid"]:
        add("CARE-ENV", "目标环境不匹配", "仅支持 Test5，须重新指定目标", clients, "policy")
    if scope["conflict"]:
        add("CARE-RULE", "需求冲突或未支持的终端", "核对最新口径、初态和终端", clients, "review")
    if scope["request"] and not smoke:
        add("CARE-PERM", "未启用有状态动作", "只读或授权冲突，禁止创建、收发与转人工", clients, "policy")
    if not scope["mobile"] and WEB in browsers:
        browsers = [WEB]
    scope["browsers"] = browsers.copy()
    from app.services.eval.care_matrix import FORM_CASES

    if not smoke or scope.get("plan_gap"):
        scope["activity"] = "none"
    elif scope["standalone"] and selected and selected <= FORM_CASES:
        scope["activity"] = "forms"
    elif (scope["v52"] or selected & TRANSLATIONS.keys()) and WEB in browsers:
        scope["activity"] = "translation"
    else:
        scope["activity"] = "journey"
    if browsers and not scope["standalone"]:
        add(
            "CARE-UI",
            LABELS["visitor"],
            "真实页面显示助手、人工入口、2000 字输入框且布局无横向溢出",
            browsers,
            "visitor",
            dimension="client_ux",
        )
    if smoke and not scope["standalone"]:
        for key, steps in PROTOCOL.items():
            add(
                "CARE-" + key.upper(),
                LABELS[key],
                "按顺序核验 " + "、".join(steps),
                ["api"],
                key,
                dimension="state_machine",
            )
    if scope["exchange"] and browsers and not scope["draft_only"]:
        add(
            "CARE-E2E",
            "逐端转人工与双向送达",
            "同一访客申请、接手、双方收发、重开恢复及结束，逐端独立核对",
            browsers,
            "journey",
        )
    if scope["host"] and browsers:
        add("CARE-HOST", "主站直达客服入口", "主站页面可用，点击入口加载独立客服窗口", browsers, "entry")
    if scope["member"]:
        for key, label in MEMBER.items():
            if not full and (selected & MEMBER.keys() or scope["explicit"]) and key not in selected:
                continue
            add(
                key,
                label,
                label,
                browsers or ["api"] if key not in {"MEM-03", "MEM-10"} or WEB not in browsers else [WEB],
                "member",
                "P1" if key == "MEM-10" else "P0",
            )
    for row in CATALOG["cases"]:
        key = row["id"]
        if not row["scope_v3"]:
            excluded.append(dict(label=key, case=key, reason="依据 V3 人工口径本期暂缓，不计入通过"))
            if key in selected:
                add("REVIEW-" + key, "要求与当前排除项冲突", row["expected"], clients, "review")
            continue
        main = row["scope"] == "主站接入"
        if main and scope["omit"]:
            excluded.append(dict(label=key, case=key, reason="用户明确排除主站"))
            continue
        if not (full or (scope["host"] and main and not scope["member"] and not scope["explicit"]) or key in selected):
            continue
        kind = "journey"
        targets = care_routes.targets(key, browsers, key in scope["explicit"] and not full and not scope["gap_suite"])
        if main:
            kind = "host"
        elif key == "WAIT-07" and smoke:
            kind = "archive"
            targets = ["api"]
        elif key in DESKTOP and (key not in {"AUTH-09", "OPEN-07"} or smoke):
            kind = "desktop"
        if key == "AUTH-08" and smoke:
            kind = "desktop"
        if key in BLOCKERS or key in {"OPS-04", "IM-06", "QUICK-04"}:
            kind = "dependency"
        if key in {"MSG-04", "MSG-05", "HIST-02", "REST-01"}:
            targets = ["api"]
        add(
            key,
            row["name"],
            row["expected"],
            targets,
            kind,
            row["priority"],
            row["prerequisites"],
            row["steps"],
            "compatibility_blast" if main else "security_invariant" if key.startswith("AUTH") else "contract",
        )
    for key, (_, level, title, pre, action, expected) in {**EXPANSION, **TRANSLATIONS}.items():
        if key in TRANSLATIONS and not scope["v52"] and key not in selected:
            continue
        if not scope["v5"] and key not in selected:
            continue
        linked = ALIASES.get(key) if key in care_contract.CHECKS else None
        targets = care_routes.targets(key, browsers, key in scope["explicit"] and not full and not scope["gap_suite"])
        add(key, title, expected, targets, "member" if linked else "dependency", level, pre, action)
    planned = {i["source_trace"]["care_id"] for i in entries}
    for key in sorted(set(scope["explicit"]) - planned):
        if "REVIEW-" + key not in planned:
            add("REVIEW-" + key, "未识别或范围冲突", key + " 未绑定到本轮可执行检查", clients, "review")
            questions.append("请确认编号和终端 " + key)
    if (
        not full
        and not scope["member"]
        and not scope["host"]
        and not (selected or smoke or re.search("默认机器人|访客|独立站", text))
    ):
        add("CARE-SCOPE", "补充验证范围", text, clients, "review", pre="无匹配场景，需核对验收目的")
    if not full and re.search("工作台|归档|多标签|退出|受控|重连", text) and not selected:
        add("CARE-DETAIL", "未绑定业务条件", text, clients, "review")
    for clause in scope["extra"]:
        questions.append("需要单独核验原文：" + clause[:160])
        add(f"EXTRA-{len(questions)}", "补充条件", clause, clients, "review", pre="未解析的条件不得由默认模板覆盖")
    if scope["conflict"] or scope["invalid"]:
        questions.append("范围或默认状态冲突，禁止有状态操作，请修订需求")
    if not entries:
        raise ValueError("请指定客服测试范围")
    from app.services.eval.care_coverage import RISKS, TICKETS
    from app.services.eval.care_matrix import readiness

    routes = {
        k: readiness(k, care_contract.CHECKS.get(k, {}))
        for k in sorted(
            planned
            & (
                EXPANSION.keys()
                | TRANSLATIONS.keys()
                | care_routes.REPLAY
                | care_routes.RETEST
                | {"OPEN-06", "FLOW-07"}
            )
        )
    }
    refs["care"] = {
        "catalog_sha256": digest([CATALOG, EXPANSION, care_contract.VERSION]),
        "scope": scope,
        "targets": {i["source_trace"]["care_id"]: i["target_clients"] for i in entries},
        "scope_digest": digest([scope, clients]),
        "readiness": routes,
        "defect_links": {
            ticket: {k: v for k, v in cases.items() if k in planned}
            for ticket, cases in TICKETS.items()
            if cases.keys() & planned
        },
        "regression_focus": {k: v for k, v in RISKS.items() if k in planned},
        "capability_gaps": sorted({k for k, v in routes.items() if v.get("category") == "CAPABILITY_GAP"}),
        "history": HISTORY,
        "focus": scope["focus"],
        "endpoint_matrix": {i["source_trace"]["care_id"]: i["target_clients"] for i in entries},
        "unbound_conditions": scope["extra"],
        "journey": [
            i["source_trace"]["care_id"]
            for i in entries
            if i["executable_spec"]["care"] in {"journey", "host", "member", "entry", "dependency"}
        ],
        "rules": CATALOG["rules"],
        "smoke": smoke,
        "full": full,
        "excluded": excluded,
        "desktop": [i["source_trace"]["care_id"] for i in entries if i["executable_spec"]["care"] == "desktop"],
    }
    return acs, entries, questions


def signature(items):
    return digest(
        [
            [
                i["item_code"],
                i["execution_mode"],
                i["executable_spec"],
                i["target_clients"],
                i["priority"],
                i["is_hard_gate"],
            ]
            for i in items
            if i["source_trace"].get("care_id")
        ]
    )


def validate(refs, items, extras):
    info = refs.get("care")
    if (
        not info
        or not info.get("scope")
        or info.get("scope_digest") != digest([info["scope"], refs["requested_clients"]])
        or info["scope"]["smoke"] != info["smoke"]
        or info.get("targets")
        != {
            json.loads(i.executable_spec_json)["case"]: json.loads(i.target_clients_json)
            for i in items
            if json.loads(i.source_trace_json).get("care_id")
        }
        or info.get("catalog_sha256") != digest([CATALOG, EXPANSION, care_contract.VERSION])
        or not set(extras) <= set(refs["requested_clients"])
    ):
        raise ValueError("客服基线或目标端已改变，请重新生成")
    signature = [
        [
            i.item_code,
            i.execution_mode,
            json.loads(i.executable_spec_json),
            json.loads(i.target_clients_json),
            i.priority,
            i.is_hard_gate,
        ]
        for i in items
        if json.loads(i.source_trace_json).get("care_id")
    ]
    if digest(signature) != info["signature"]:
        raise ValueError("客服执行范围变化，请重新生成")


def result(client, checks, device=None, reason=None):
    from app.services.eval.evidence import aggregate

    outcome = aggregate([check["status"] for check in checks])
    return dict(
        client=client,
        probe=True,
        assertions=checks,
        outcome=outcome,
        business_outcome=outcome,
        device=device or {},
        reason=reason or "",
    )


def record(snapshot, item, client):
    spec = json.loads(item.executable_spec_json)
    key = spec["case"]
    row = _observe(snapshot, item, client)
    if (
        snapshot.get("unsafe")
        and row.get("outcome") == "PASS"
        and spec["care"] in {"journey", "entry", "dependency", "member", "host"}
    ):
        return gap(client, "BLOCKED_RESOURCE", "本轮坐席退出或会话清理尚未确认，需核对后复测")
    if key in TRANSLATIONS and row.get("outcome") == "BLOCKED":
        if snapshot.get("unsafe"):
            row.update(gap="BLOCKED_RESOURCE", reason="清理未确认，不可提交语义复核")
        elif row.get("gap") == "NEEDS_REVIEW" and any(
            a["check"] != "语义复核" and a["status"] != "PASS" for a in row["assertions"]
        ):
            row.update(gap="CAPABILITY_GAP", reason="技术证据未齐，需补测后再复核")
    if row.get("outcome") == "PASS" and not care_contract.complete(
        row, key, client, spec["care"], snapshot.get("batch"), snapshot.get("run"), race_trials=spec.get("race_trials")
    ):
        return gap(client, "CAPABILITY_GAP", "业务断言、执行批次或角色证据不完整，请复测")
    return row


def _observe(snapshot, item, client):
    from app.services.eval.evidence import check

    spec = json.loads(item.executable_spec_json)
    kind = spec["care"]
    key = spec["case"]
    if snapshot.get("stop"):
        return gap(client, "BLOCKED_PERMISSION", snapshot["stop"])
    if kind in ("review", "policy"):
        return gap(client, "NEEDS_REVIEW" if kind == "review" else "BLOCKED_PERMISSION", item.title)
    if kind == "visitor":
        return classify(snapshot["visits"].get(client) or gap(client, "BLOCKED_RESOURCE", "目标端未连接"))
    if key == "AUTH-08" and key in snapshot.get("desktop", {}):
        return classify(snapshot["desktop"][key])
    if kind in {"journey", "entry", "member", "host", "dependency"}:
        observed = snapshot.get("journey", {}).get((key, client))
        if observed:
            if observed.get("client") != client or not observed.get("assertions"):
                return gap(client, "CAPABILITY_GAP", "终端证据错配或缺失")
            if observed.get("outcome") == "PASS" and any(a.get("status") != "PASS" for a in observed["assertions"]):
                return gap(client, "CAPABILITY_GAP", "断言与结论不一致")
            return classify(observed)
        from app.services.eval.care_matrix import dependency

        resource = dependency(key)
        if resource:
            return gap(client, *resource)
        if client in CHANNELS[2:] and key not in MEMBER:
            return gap(client, "CAPABILITY_GAP", "缺少本用例在指定真机端的独立回执，桌面结果不替代")
        if key in EXPANSION or key in TRANSLATIONS:
            missing = "、".join(care_contract.CHECKS.get(key, {}))
            return gap(client, "CAPABILITY_GAP", "本轮未取得独立证据：" + (missing or spec["instruction"]))
        if snapshot.get("journey_error"):
            return gap(client, "CAPABILITY_GAP", snapshot["journey_error"])
        if key == "FLOW-09":
            return gap(client, "BLOCKED_RESOURCE", "需两个独立坐席与可控的转接资格变化")
        if key in {"FLOW-10", "NEXT-01", "NEXT-02"}:
            return gap(client, "BLOCKED_RESOURCE", "当前项目仅绑定一名隔离坐席，未测双坐席竞争")
        if key in BLOCKERS:
            return gap(client, "NEEDS_REVIEW" if key == "NEXT-08" else "CAPABILITY_GAP", BLOCKERS[key])
        if key in {"OPS-04", "IM-06", "QUICK-04"}:
            return gap(client, "NEEDS_REVIEW", "需人工确认统计、未读规则或持久化边界")
        if key.startswith(("HOST-", "LINK-")):
            return gap(client, "CAPABILITY_GAP", "客服直达页不能证明直播间挂件、来源和 Konfi 配置，缺少对应观测")
        return gap(client, "CAPABILITY_GAP", "当前执行器未取得该角色与终端的证据")
    if kind == "desktop" and spec["case"] in snapshot["desktop"]:
        return classify(snapshot["desktop"][key])
    if kind in PROTOCOL or kind == "archive":
        steps = PROTOCOL.get(kind, tuple(s for group in PROTOCOL.values() for s in group))
        observed = snapshot["smoke"]
        checks = [check(step, observed.get(step), True) for step in steps]
        if snapshot.get("unsafe") and kind in ("close", "archive"):
            checks.append(check("隔离坐席清理待核验", None, True))
            snapshot["reason"] = "清理未证实，已隔离坐席，请核对会话及退出状态"
        return classify(
            result(
                client, checks, {"model": "Test5 aiqe-care.v1", "trace": snapshot.get("trace")}, snapshot.get("reason")
            ),
            "BLOCKED_RESOURCE" if not observed else "CAPABILITY_GAP",
        )
    return gap(client, "CAPABILITY_GAP", "专项未取得完整证据")
