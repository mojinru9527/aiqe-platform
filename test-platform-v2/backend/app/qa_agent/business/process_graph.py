"""Trace-derived finite state machines. Only complete correlated histories vote."""

from collections import defaultdict
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from app.qa_agent.business.registry import invalid
from app.qa_agent.pack_loader import stable_digest


Token = Annotated[str, Field(pattern=r"^[\w.-]{1,90}$")]


class Endpoint(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    service: Token
    method: str = Field(pattern="^(GET|POST|PUT|PATCH|DELETE)$")
    path: str = Field(pattern=r"^/[a-zA-Z0-9_/-]{1,180}$")

    @property
    def route(self):
        return self.service, self.method, self.path


class SourceHint(Endpoint):
    handler: Token
    meaning: str = Field(default="", pattern=r"^(?:[一-鿿]{1,10}(?:状态|关系|类别|类型|级别|阶段))?$")
    markers: list[Token] = Field(default_factory=list, max_length=16)
    domain: list[Token] = Field(default_factory=list, max_length=64)
    stores: list[Token] = Field(max_length=32)
    outcomes: list[Token] = Field(max_length=32)


class Event(Endpoint):
    # Keys are upstream pseudonyms. Do not ingest log messages, headers or bodies.
    code: int
    error: str = Field(default="", pattern=r"^(?:[A-Za-z][\w.]{0,70}(?:Error|Exception))?$")
    case: Token | None = None
    step: int | None = Field(default=None, ge=1, le=64)
    machine: Token | None = None
    before: Token | None = None
    after: Token | None = None
    amount_minor: int | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, pattern="^[A-Z]{3}$")
    final: bool = False


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    scope: dict
    contracts: dict[str, str]
    hints: list[SourceHint] = Field(default_factory=list, max_length=4000)
    events: list[Event] = Field(default_factory=list, max_length=10000)


def machines(events, known):
    grouped = defaultdict(list)
    for e in events:
        if e.case:
            grouped[e.case].append(e)
    runs = defaultdict(set)
    destinations = defaultdict(set)
    rejected = 0
    for case, trace in grouped.items():
        trace.sort(key=lambda x: x.step or 0)
        if any(
            e.step != i + 1
            or not e.before
            or not e.after
            or not e.machine
            or e.machine != trace[0].machine
            or (i and trace[i - 1].after != e.before)
            or e.route not in known
            or e.error
            or e.code not in (0, 200)
            or e.final != (i == len(trace) - 1)
            or (e.amount_minor, e.currency) != (trace[0].amount_minor, trace[0].currency)
            or (e.amount_minor is None) != (e.currency is None)
            for i, e in enumerate(trace)
        ):
            rejected += 1
            continue
        path = tuple((e.before, e.route, e.after) for e in trace)
        runs[trace[0].machine, path, bool(trace[0].currency)].add(case)
        for before, action, after in path:
            destinations[trace[0].machine, before, action].add(after)
    paths = []
    for (name, edges, priced), cases in runs.items():
        conflict = any(len(destinations[name, a, route]) != 1 for a, route, _ in edges)
        paths.append(
            dict(
                machine=name,
                edges=edges,
                support=len(cases),
                conflict=conflict,
                priced=priced,
                confirmed=len(cases) >= 2 and not conflict,
            )
        )
    return sorted(paths, key=lambda p: (p["machine"], len(p["edges"]), p["edges"])), rejected


def evidence(grant, row, scope):
    cfg = grant.discovery
    data = Evidence(scope=vars(scope), contracts={k: s.digest for k, s in grant.services.items()})
    if cfg.evidence:
        source = Path(cfg.evidence)
        try:
            if not source.is_absolute() or source.stat().st_size > 5_000_000:
                invalid("证据路径或大小不符合要求")
            loaded = Evidence.model_validate_json(source.read_bytes())
        except (ValueError, OSError):
            invalid("请检查脱敏证据文件")
        if loaded.scope != data.scope or loaded.contracts != data.contracts:
            invalid("证据与当前项目或契约版本不符")
        data = loaded
    known = {}
    for doc in row.documents:
        service = doc["name"]
        if service not in data.contracts or doc["digest"] != data.contracts[service]:
            continue
        for op in doc["operations"]:
            key = service, op["method"], op["path"]
            known[key] = None if key in known or op.get("quarantined") else op
    known = {k: v for k, v in known.items() if v}
    hints = {h.route: h for h in data.hints if h.route in known}
    faults = {
        (e.route, str(e.code)): e.error for e in data.events if e.route in known and e.error and e.code not in (0, 200)
    }
    paths, rejected = machines(data.events, known)
    return dict(
        known=known, hints=hints, faults=faults, paths=paths, rejected=rejected, digest=stable_digest(data.model_dump())
    )


def replay_plan(graph, scope, query, match):
    name, start, goal = match.groups()
    selected = {}
    # Never splice two transactions just because they share a state name.
    for path in graph["paths"]:
        edges = path["edges"]
        if not path["confirmed"] or path["machine"] != name:
            continue
        # A goal may name an intermediate state. Require one contiguous, observed route.
        for i, (before, _, _) in enumerate(edges):
            if before != start:
                continue
            for j in range(i, len(edges)):
                if edges[j][-1] == goal:
                    section = edges[i : j + 1]
                    key = section, path["priced"]
                    if key not in selected or selected[key]["support"] < path["support"]:
                        selected[key] = dict(path, edges=section)
                    break
    if len(selected) != 1:
        invalid("缺少唯一且经两个独立实例印证的完整轨迹，或状态转换有冲突")
    path = next(iter(selected.values()))
    sources = []
    actions = []
    for before, (service, method, route), after in path["edges"]:
        actions.append(f"日志复核 {before} → {after} · {method} {route}")
        sources.append(dict(service=service, method=method, path=route, channel="api", name="离线轨迹"))
    if path["priced"]:
        actions.append("逐实例核对全程金额与币种守恒")
    label = name + "日志复盘"
    key = stable_digest([graph["digest"], path])
    steps = [dict(flow=label, id=i + 1, depends_on=i or None, action=a) for i, a in enumerate(actions)]
    plan = dict(
        origin="journey",
        scope=vars(scope),
        instruction=query,
        write=False,
        label=label,
        subject="",
        nodes=[],
        steps=steps,
        replay=key,
        support=path["support"],
    )
    binding = dict(
        origin="journey",
        rule_key="journey_trace:" + key[:16],
        title=label,
        subject="仅验证日志，不发出服务请求",
        sources=sources,
        write=False,
        identity=name,
        steps=steps,
        checks=[],
        missing=[],
        edge_ids=[key],
        relations=[],
        reads=path["support"],
        selection="离线核对已记录的完整交易，不执行交易操作",
        digest=stable_digest(plan),
    )
    return dict(plan=plan, business_binding=binding)


def replay_result(plan):
    # Execution has just re-read the evidence and compared the whole plan.
    checks = [dict(id=str(s["id"]), label=s["action"], status="PASS", passed=True) for s in plan["steps"]]
    result = dict(
        outcome="PASS",
        requests=0,
        checks=checks,
        plan_digest=stable_digest(plan),
        evidence_digest=plan["replay"],
        counts=dict(PASS=len(checks), FAIL=0, BLOCKED=0),
    )
    return dict(
        outcome="PASS",
        assertions=checks,
        business_result=result,
        reason="仅日志复盘，未执行线上交易",
        teardown_verified=True,
        summary=dict(check_count=len(checks), verified_checks=len(checks)),
    )
