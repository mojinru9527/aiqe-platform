"""Bind risk signals to executable scope and explicit uncovered regression items."""

from __future__ import annotations

import re
from collections import defaultdict

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.defect import Defect
from app.services.eval.change_sources import contracts, digest, git_changes
from app.services.eval.planning import CHANNELS

DOMAINS = {
    "news": r"资讯|新闻|稿件|新闻稿|\bnews\b|文章|article",
    "auth": r"权限|口令|登录|鉴权|账号|注册|会员|oauth|auth|login|session|permission|token|password|account",
    "payment": r"支付|充值|退款|交易|钱包|订单|payment|wallet|refund|checkout|order|billing",
    "search": r"搜索|检索|search|querysearch",
    "match": r"比赛|赛事|比分|match|scoreboard",
    "video": r"直播|回放|视频|video|stream|replay|player",
    "favorite": r"收藏|关注|favorite|follow",
    "comment": r"评论|聊天|comment|chat",
    "evaluation": r"评测|评估|eval|collector|evidence",
}
CRITICAL = re.compile(
    r"删除|泄露|隐私|迁移|隔离|越权|delete|remove|migration|alembic|\.sql\b|admin|security|privacy|secret|tenant", re.I
)
IGNORE = re.compile(r"(^|/)(tests?|__tests__|specs?)/|(\.test|\.spec)\.[jt]sx?$|\.(md|rst)$", re.I)


def terms(text: str) -> set[str]:
    plain = re.sub(r"([a-z])([A-Z])", r"\1 \2", text).lower().replace("_", " ")
    words = set(re.findall("[a-z]{4,}", plain)) - {
        "test",
        "tests",
        "controller",
        "service",
        "model",
        "index",
        "testcase",
        "testdata",
        "list",
        "page",
        "api",
        "view",
        "http",
        "https",
        "testplatform",
    }
    return words | {k for k, v in DOMAINS.items() if re.search(v, plain)}


def _level(text: str, related: bool) -> str:
    if terms(text) & {"auth", "payment"} or CRITICAL.search(text):
        return "P0"
    return "P1" if related else "P2"


def _targets(text: str, clients: list[str]) -> list[str]:
    if re.search(r"android|\.kt$", text, re.I):
        return [CHANNELS[2]]
    if re.search(r"\bios\b|iphone|\.swift$", text, re.I):
        return [CHANNELS[3]]
    if re.search(r"frontend|\.([jt]sx|vue|css|html)$", text, re.I):
        return [c for c in clients if c != "api"] or [CHANNELS[1]]
    return list(clients)


def collect(
    db: Session,
    project: int,
    text: str,
    modules: list[str],
    clients: list[str],
    *,
    git_base=None,
    git_head=None,
    openapi_before=None,
    openapi_after=None,
) -> dict:
    git = git_changes(project, git_base, git_head)
    api = contracts(openapi_before, openapi_after)
    direct = terms(text)
    linked = terms(" ".join(modules))
    changed: set[str] = set()
    groups: dict[tuple, list] = defaultdict(list)
    skipped = []

    def add(source, ref, label, level, targets, expectation):
        groups[source, label, level, tuple(targets), expectation].append(ref)

    for file in git.get("files", []):
        path = file["path"]
        if IGNORE.search(path) and not CRITICAL.search(path):
            skipped.append({"ref": path, "reason": "文档或测试文件，不单独派发业务回归"})
            continue
        tags = terms(path) | set(file["signals"])
        changed |= tags
        domain = ", ".join(sorted(tags & DOMAINS.keys())) or path.split("/")[-1]
        related = bool(tags & (direct | linked))
        level = _level(" ".join([path, *file["signals"]]), related)
        if file["change"] == "D" or not tags & DOMAINS.keys():
            level = min(level, "P1")
        label = ("直接影响" if tags & direct else "关联模块" if tags & linked else "变更外延") + " · " + domain
        add(
            "git",
            file["change"] + " " + path + (" · " + ", ".join(file["signals"]) if file["signals"] else ""),
            label,
            level,
            _targets(path, clients),
            "逐文件复测受影响入口和上游调用方，记录变更前后状态、边界输入与回滚结果",
        )
    for op in api.get("changes", []):
        key, kind = op["endpoint"], op["change"]
        tags = terms(key)
        changed |= tags
        level = (
            "P0"
            if kind == "removed"
            else min(_level(key, bool(tags & (direct | linked))), "P1" if kind == "modified" else "P2")
        )
        if op.get("impact") == "additive" and not CRITICAL.search(key):
            level = "P1" if tags & (direct | linked) else "P2"
        elif op.get("impact") in ("authorization", "breaking_risk") or (kind == "modified" and tags & direct):
            level = "P0"
        targets = list(dict.fromkeys(["api", *clients])) if tags & (direct | linked) else ["api"]
        check = {
            "removed": "确认旧调用方已迁移，旧路由返回约定下线状态且无残留写入",
            "added": "核验合法请求、缺参、未授权响应状态及返回字段类型",
            "modified": "用新旧请求样本对照响应字段、必填约束、鉴权及消费者兼容性",
        }[kind]
        if op.get("fields"):
            check += "。" + op["impact"] + " · " + "、".join(op["fields"][:8])
        add("api", key, kind + " · " + key, level, targets, check)

    for module in sorted(set(modules)):
        if terms(module) & changed:
            add(
                "dependency",
                module,
                "知识库关联 · " + module,
                "P1",
                clients,
                "复测关联服务调用链，确认上游状态及下游展示一致",
            )
    records = db.execute(
        select(Defect.id, Defect.title, func.substr(Defect.description, 1, 1500), Defect.severity, Defect.status)
        .where(Defect.project_id == project, Defect.is_draft.is_(False), Defect.status != "rejected")
        .order_by(Defect.status == "closed", Defect.severity, Defect.updated_at.desc(), Defect.id.desc())
        .limit(501)
    ).all()
    history = []
    for number, title, desc, severity, status in records[:500]:
        tags = terms(f"{title} {desc}")
        if not tags & (direct | linked | changed) and not (severity == "P0" and status != "closed"):
            continue
        level = (
            "P0"
            if severity in ("P0", "P1") and status != "closed"
            else "P1"
            if severity in ("P0", "P1") or status != "closed"
            else "P2"
        )
        history.append(
            dict(
                id=number,
                status=status,
                severity=severity,
                sha256=digest([title, desc]),
                topics=sorted(tags & DOMAINS.keys()),
            )
        )
        add(
            "defect",
            str(number),
            f"缺陷 #{number} · {severity} / {status}",
            level,
            _targets(title, clients),
            "按原工单逐条复现并验证相邻状态，附修复前后证据，区分配置与程序行为",
        )
    if len(records) > 500:
        add(
            "defect_limit",
            "500+",
            "缺陷扫描未覆盖全部记录",
            "P0",
            clients,
            "补查范围外历史缺陷，确认相关状态和复现结果并附证据",
        )
    risks = [
        dict(source=s, refs=refs, reason=label, priority=level, clients=list(targets), expected=check)
        for (s, label, level, targets, check), refs in groups.items()
    ]
    risks.sort(key=lambda x: (x["priority"], x["source"], x["reason"]))
    return dict(
        version=3,
        git=git,
        api=api,
        history=history,
        scanned=min(len(records), 500),
        skipped=skipped,
        risks=risks,
        topics=sorted((direct | linked) & DOMAINS.keys()),
    )


def extend_news(strategy: dict) -> bool:
    return (
        any("news" in record["topics"] for record in strategy["history"])
        or any("news" in f["signals"] and not IGNORE.search(f["path"]) for f in strategy["git"].get("files", []))
        or any(
            r["source"] == "api" and any(v.endswith("/news/list_visible") for v in r["refs"]) for r in strategy["risks"]
        )
    )


def apply(strategy: dict, items: list[dict], text: str) -> None:
    """Never claim a matching keyword proves the complete change or closed ticket."""
    defect_terms = {str(record["id"]): set(record["topics"]) for record in strategy["history"]}
    original = [(it, terms(it["title"])) for it in items]
    for risk in strategy["risks"]:
        risk["supports"] = []
        words = terms(" ".join(risk["refs"])) if risk["source"] != "defect" else defect_terms[risk["refs"][0]]
        for it, item_terms in original:
            if not words & item_terms and not (it["execution_mode"] == "news_evidence" and "news" in words):
                continue
            risk["supports"].append(it["item_code"])
            it["priority"] = min(it["priority"], risk["priority"])
            if it["priority"] == "P0":
                it["is_hard_gate"] = True
        code = f"EV-{len(items) + 1:03d}"
        risk["item_code"] = code
        trace = {"strategy_ref": code}
        if risk["source"] == "defect":
            trace["defect_ref"] = risk["refs"][0]
        level = risk["priority"]
        items.append(
            dict(
                item_code=code,
                dimension="compatibility_blast",
                priority=level,
                is_hard_gate=level == "P0",
                title=("回归 · " + risk["reason"])[:220],
                source_trace=trace,
                preconditions="在隔离测试环境复现，逐端附实际证据；写操作需获授权并验证清理",
                target_clients=risk["clients"],
                execution_mode="manual_only",
                executable_spec={"instruction": risk["expected"], "references": risk["refs"]},
                oracle={"expected": risk["expected"], "checks": []},
            )
        )
    strategy["requirement_sha256"] = digest(text)
    strategy["order"] = [i["item_code"] for i in sorted(items, key=lambda i: i["priority"])]
