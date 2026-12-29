"""Execute one reversible, scoped membership change using two isolated test principals."""

from __future__ import annotations

import json
import os
import re
import time
from collections import Counter
from pathlib import Path

import httpx

from app.core.exceptions import APIException
from app.qa_agent.business.contracts import Source, SUBJECT
from app.qa_agent.business.execution import blocked
from app.qa_agent.business.inference import _records
from app.qa_agent.business.journeys import decide_journey, history, policy, resolve_flow
from app.qa_agent.business.observations import BusinessStatus, _response
from app.qa_agent.business.registry import resolve
from app.qa_agent.code_sandbox import build_guard_from_pack
from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.target_access import api_connection


class Stop(Exception):
    pass


def require(condition):
    if not condition:
        raise Stop


def credentials(grant):
    pair = json.loads(os.environ[grant.credentials_env])
    require(isinstance(pair, list) and len(pair) == 2 and pair[0] != pair[1])
    for form in pair:
        require(isinstance(form, dict) and form and all(type(v) is str and v for v in form.values()))
    return pair


class Trial:
    def __init__(self, scope, pack, grant, flow, spec, plan, seen, client, cancelled, validate):
        self.scope, self.grant, self.flow, self.spec = scope, grant, flow, spec
        self.plan, self.seen, self.client = plan, seen, client
        self.auth = grant.auth
        self.guard = build_guard_from_pack(pack, "test")
        self.limit = min(2_000_000, pack.target_boundary.max_response_bytes)
        self.sessions: list[dict] = []
        self.profile_ids: list = []
        self.checks: list[dict] = []
        self.matches: dict[str, str] = {}
        self.differences: list[str] = []
        self.cancelled = cancelled
        self.validate = validate
        self.stage = "账号登录"
        self.target = ""
        self.snapshots: dict[str, str] = {}
        self.restored = True
        self.released = True
        self.calls = 0
        self.signals: list[str] = []
        self.path: list[str] = []
        self.peers: list = []
        self.peer_state: dict = {}
        self.patterns: list[str] = []
        self.fault = None
        self.last_errors = []
        self.recheck = []
        self.drift = False
        self.status_code = None

    def check(self, label, status="PASS"):
        self.checks.append(dict(id=f"step_{len(self.checks)}", label=label, status=status, passed=status == "PASS"))

    def call(self, service, method, path, *, headers=None, params=None, form=None, denied=False):
        base = self.grant.services[service].base
        url, options = api_connection(base + path, self.guard, self.scope.project_id, base, self.spec["pins"][service])
        options["headers"] = {**self.auth.headers, **(headers or {}), **options.get("headers", {})}
        # Do not let cookies from either actor cross into any other request.
        self.client.cookies.clear()
        self.calls += 1
        with self.client.stream(method, url, params=params, data=form, follow_redirects=False, **options) as response:
            if denied:
                require(response.status_code == 200)
                data = bytearray()
                for chunk in response.iter_bytes():
                    require(len(data) + len(chunk) <= 65536)
                    data.extend(chunk)
                payload = json.loads(data)
                codes = [payload[k] for k in ("status", "code") if k in payload]
                require(
                    codes
                    and all(v == self.auth.denied_status for v in codes)
                    and payload.get("data") is None
                    and payload.get("success") is not True
                )
                return None
            try:
                payload, _, _ = _response(response, self.limit, business_envelope=True)
            except BusinessStatus as exc:
                from app.qa_agent.business.live_logs import correlation, namespace

                if self.grant.discovery and not self.plan["write"] and re.fullmatch("-?[0-9]{1,6}", str(exc.code)):
                    key = correlation(self.grant, service, method, path, exc.trace)
                    self.fault = dict(
                        route=[service, method, path],
                        code=str(exc.code),
                        stream=service,
                        at=int(time.time()),
                        correlation=key,
                        namespace=namespace(self.grant, service) if key else None,
                    )
                raise
            require(isinstance(payload, dict) and payload.get("status", payload.get("code")) in (0, 200))
            return payload

    def login(self, form):
        auth = self.auth
        self.stage = "登录测试账号"
        data = self.call(auth.service, "POST", auth.login, form=form)["data"]
        token = data[auth.token]
        require(type(token) is str and token.strip())
        session = {k: auth.token_prefix + token for k in auth.token_headers}
        self.sessions.append(session)
        self.stage = "校验账号身份"
        owner = data[auth.owner]
        require(type(owner) in (str, int) and re.fullmatch(SUBJECT, str(owner)))
        self.profile_ids.append(owner)
        if auth.owner_header:
            session[auth.owner_header] = str(owner)
        profile = self.call(auth.service, "GET", auth.profile, headers=session, params={auth.owner: owner})["data"]
        require(profile[auth.owner] == owner)
        return owner

    def listing(self, actor, denied=False, *, peer=None):
        flow, spec = peer or (self.flow, self.spec)
        data = self.call(
            flow.service,
            flow.listing_method,
            flow.listing,
            headers=self.sessions[actor],
            params={flow.page: 1, flow.size: 50},
            denied=denied,
        )
        if denied:
            return {}
        result = data["data"]
        rows = result[flow.rows]
        require(
            isinstance(rows, list)
            and len(rows) <= 50
            and type(result["total"]) is int
            and result["total"] == len(rows)
            and result.get("pages", 1) in (0, 1)
            and result.get("current", 1) == 1
            and not result.get("hasMore")
        )
        ident = spec["listing_key"]
        require(all(type(x[ident]) in (str, int) and re.fullmatch(SUBJECT, str(x[ident])) for x in rows))
        by_id = {str(x[ident]): x for x in rows}
        require(len(by_id) == len(rows))
        return by_id

    def observe_services(self):
        snapshots = {}
        for witness in self.grant.witnesses:
            if self.plan.get("observe") and witness.label not in self.plan["observe"]:
                continue
            signatures = []
            for session in self.sessions:
                reply = self.call(witness.service, "GET", witness.path, headers=session)
                value = reply[witness.field]
                if witness.identity:
                    require(isinstance(value, list) and len(value) <= 500 and not reply.get("hasMore"))
                    require(type(reply.get("total")) is int and reply["total"] == len(value))
                    ids = [x[witness.identity] for x in value]
                    require(all(type(x) in (str, int) and str(x).strip() for x in ids))
                    require(len({str(x) for x in ids}) == len(ids))
                    value = sorted(stable_digest(x) for x in ids)
                else:
                    require(type(value) is bool)
                signatures.append(stable_digest(value))
            snapshots[witness.label] = signatures
        self.snapshots[str(len(self.snapshots))] = stable_digest(snapshots)
        return snapshots

    def peer_snapshot(self):
        return {flow.label: [set(self.listing(i, peer=(flow, spec))) for i in (0, 1)] for flow, spec in self.peers}

    def compare_peers(self, phase):
        if not self.peers:
            return
        actual = self.peer_snapshot()
        for name, baseline in self.peer_state.items():
            same = baseline == actual[name]
            self.check(
                phase + " · " + name + "两账号集合隔离" + ("正常" if same else "出现变化"), "PASS" if same else "FAIL"
            )
            if not same and phase == "回滚后":
                self.restored = False

    def compare_services(self, before, phase):
        after = self.observe_services()
        for label, signature in before.items():
            if after[label] == signature:
                self.check(phase + " · 两账号" + label + "保持不变")
            else:
                self.check(phase + " · " + label + "发生非预期变化", "FAIL")
                if phase == "回滚后":
                    self.restored = False

    def pick(self, before, control):
        link = self.spec["link"]
        ident = link["identity"]
        service = self.spec["primary"]
        main, detail = [Source.model_validate(v) for v in link["definition"]["sources"][:2]]
        self.stage = "选取未加入集合的对象并核验详情归属"
        rows = _records(self.call(service, "GET", main.path), main)
        valid = [v for v in rows if type(v.get(ident)) in (str, int) and re.fullmatch(SUBJECT, str(v[ident]))]
        require(len(rows) == len(valid) == len({str(v[ident]) for v in rows}))
        choices = [v for v in rows if str(v[ident]) not in before and str(v[ident]) not in control]
        if self.plan["subject"]:
            choices = [v for v in choices if str(v[ident]) == self.plan["subject"]]
        else:
            choices = [v for v in choices if stable_digest(str(v[ident])) not in self.seen]
        require(choices)
        root = choices[0]
        self.target = str(root[ident])
        found = _records(self.call(service, "GET", detail.path, params={link["param"]: root[ident]}), detail)
        require(len(found) == 1 and found[0].get(link["owner"]) == root[ident])
        for pair in link["fields"][: link["active"]]:
            field = pair["reference"].removeprefix("main.")
            require(root[field] and root[field] == found[0][pair["field"]])
        self.check("复用项目关系核对候选对象与详情，确认两账号均无此记录")
        return root

    def mutate(self, undo=False):
        f = self.flow
        response = self.call(
            f.service,
            "POST",
            f.undo if undo else f.write,
            headers=self.sessions[0],
            params={**f.fixed, f.param: self.target},
        )
        signal = response["data"][f.state]
        require(type(signal) is str and 0 < len(signal.strip()) <= 120)
        self.signals.append(stable_digest(signal))
        if not f.discovered:
            require(signal == (f.absent if undo else f.present))

    def restore(self, before, control):
        # A timeout can mean that the mutation committed. Observe before compensating.
        # Never blindly repeat a toggle or compensate an entry present at baseline.
        now = self.listing(0)
        require(self.target in now and self.target not in before)
        self.mutate(undo=True)
        require(set(self.listing(0)) == set(before) and set(self.listing(1)) == set(control))
        self.path.append("absent")
        self.restored = True
        self.check("回滚后两个账号的完整业务键集合均恢复原状")

    def perform(self, forms):
        owners = [self.login(form) for form in forms]
        require(str(owners[0]) != str(owners[1]))
        self.check("两个独立账号登录，按登录标识回查身份一致")
        if self.plan.get("recovery"):
            self.stage = "连续失败后的身份对照"
            for i, owner in enumerate(owners):
                profile = self.call(
                    self.auth.service,
                    "GET",
                    self.auth.profile,
                    headers=self.sessions[i],
                    params={self.auth.owner: owner},
                )
                require(profile["data"][self.auth.owner] == owner)
            self.check("连续失败后独立复查两账号身份通过，仍按原业务断言判断")
        if self.last_errors:
            self.check("此前失败请求的追踪日志已匹配 · " + "、".join(self.last_errors))
        if self.plan.get("inspect"):
            from app.qa_agent.business.readback import inspect_reads

            inspect_reads(self, owners, require)
            return
        if self.plan.get("observe"):
            self.stage = "读取关联服务状态"
            snapshots = self.observe_services()
            for name in snapshots:
                self.check("已读取两个账号的" + name)
            self.compare_services(snapshots, "只读复查")
            if self.plan["reads"] >= 2:
                self.stage = "复验已学稳定性"
                for i, owner in enumerate(owners):
                    member = self.call(
                        self.auth.service,
                        "GET",
                        self.auth.profile,
                        headers=self.sessions[i],
                        params={self.auth.owner: owner},
                    )["data"]
                    require(member[self.auth.owner] == owner)
                self.check("复用已学稳定性 · 已重新核验两个账号身份")
                self.compare_services(snapshots, "身份复核后")
            return
        self.stage = "鉴权读取两个账号的完整集合"
        before = self.listing(0)
        control = self.listing(1)
        if self.plan.get("expect_success"):
            self.check("两个账号的归属查询均返回业务成功")
        self.check("跨服务鉴权成功，完整分页与唯一键已核对")
        self.stage = "读取关联服务基线"
        snapshots = self.observe_services()
        for name in snapshots:
            self.check("已读取两个账号的" + name)
        if not self.plan["write"]:
            self.compare_services(snapshots, "只读复查")
            if self.plan["subject"]:
                self.check(
                    "指定对象在当前账号集合中" if self.plan["subject"] in before else "指定对象不在当前账号集合中"
                )
            return
        self.stage = "检查回读容量"
        require(len(before) < 50)
        root = self.pick(before, control)
        self.stage = "写入前重新确认授权与原状态"
        require(not self.cancelled() and set(self.listing(0)) == set(before))
        self.peer_state = self.peer_snapshot()
        self.path.append("absent")
        self.validate(self)
        require(not self.cancelled())
        self.restored = False
        self.stage = "核对受控写入业务状态"
        try:
            self.mutate()
            require(not self.cancelled())
            self.check("写入返回状态，等待独立回读")
            self.stage = "确认写入持久化和账号隔离"
            after = self.listing(0)
            if set(after) != set(before) | {self.target} or set(self.listing(1)) != set(control):
                self.check("写入后目标集合或对照账号不符合预期", "FAIL")
                return
            self.check("仅操作账号新增一个目标，另一账号无变化")
            self.path.append("present")
            self.compare_peers("写入后")
            target = after[self.target]
            identity = self.spec["link"]["identity"]
            require(target[self.spec["listing_key"]] == root[identity])
            if self.plan["ownership"]:
                self.stage = "切换账号后的归属复查"
                # The preceding read used the control principal. Resolve the actor again
                # and compare a second membership response after that context switch.
                member = self.call(
                    self.auth.service,
                    "GET",
                    self.auth.profile,
                    headers=self.sessions[0],
                    params={self.auth.owner: owners[0]},
                )["data"]
                again = self.listing(0)
                if (
                    member.get(self.auth.owner) != owners[0]
                    or set(again) != set(after)
                    or again[self.target][self.spec["listing_key"]] != root[identity]
                ):
                    self.check("切换账号后归属发生变化", "FAIL")
                    return
                self.check("复用已学归属 · 切换账号后重新确认身份与目标集合")
            self.stage = "验证关联服务状态"
            self.compare_services(snapshots, "写入后")
            self.stage = "跨服务回读字段核对"
            for pair in self.spec["pairs"]:
                field = pair["reference"][5:]
                active = field in self.plan["active"]
                left, right = root.get(field), target.get(field)
                if not (type(left) is str and left.strip() and type(right) is str and right.strip()):
                    if active:
                        self.check("已学习字段缺证 · " + field, "BLOCKED")
                    continue
                if left != right:
                    self.differences.append(field)
                    self.check("回读字段不一致 · " + field, "FAIL")
                else:
                    self.matches[field] = stable_digest(left)
                    self.check(("复用已学关系 · " if active else "新对象交叉验证 · ") + field)
        finally:
            try:
                self.restore(before, control)
            except Exception:
                self.check("未确认恢复原状，已锁定账号，需人工核实", "FAIL")
            if self.restored:
                try:
                    self.compare_services(snapshots, "回滚后")
                    self.compare_peers("回滚后")
                    if len(set(self.signals)) != 2:
                        self.check("写入与撤销状态不可区分", "FAIL")
                    elif self.plan["signals"]:
                        if self.signals != self.plan["signals"]:
                            self.drift = True
                            self.check("实测状态转换发生漂移", "FAIL")
                        self.restored = False
                        require(set(self.listing(0)) == set(before) and set(self.listing(1)) == set(control))
                        self.restored = True
                        self.check("复用已学状态机 · 再次验证恢复结果持久化")
                    elif self.path == ["absent", "present", "absent"]:
                        self.check("已观测未加入 → 已加入 → 已恢复")
                except Exception:
                    self.restored = False
                    self.check("回滚后关联服务缺证", "BLOCKED")

    def execute(self, forms):
        try:
            self.perform(forms)
        except BusinessStatus as exc:
            self.status_code = str(exc.code) if re.fullmatch("-?[0-9]{1,6}", str(exc.code)) else None
            message = self.stage + " · HTTP 200，业务状态 " + (self.status_code or "异常")
            from app.qa_agent.business.live_logs import match

            exact = match(self.grant, self.fault) if self.fault else []
            if exact:
                message += " · 本次请求日志 " + "、".join(exact)
            elif self.stage == "鉴权读取两个账号的完整集合" and (
                error := self.plan.get("faults", {}).get(self.status_code)
            ):
                message += " · 同接口同状态历史日志 " + error + "，本次原因待查"
            if self.plan.get("expect_success") and self.stage == "鉴权读取两个账号的完整集合":
                self.check(message + "，不符合预期业务成功", "FAIL")
            else:
                self.check(message + "，未取得充分证据", "BLOCKED")
        except Exception:
            self.check(self.stage + "未通过，未取得充分证据", "BLOCKED")
        finally:
            for i in reversed(range(len(self.sessions))):
                try:
                    auth = self.auth
                    reply = self.call(auth.service, "POST", auth.logout, headers=self.sessions[i])
                    require(reply.get("data") is True)
                    if self.flow is None:
                        self.call(
                            auth.service,
                            "GET",
                            auth.profile,
                            headers=self.sessions[i],
                            params={auth.owner: self.profile_ids[i]},
                            denied=True,
                        )
                    else:
                        self.listing(i, denied=True)
                    self.check(f"账号 {i + 1} 已退出，原会话访问被拒绝")
                except Exception:
                    self.released = False
                    self.check(f"账号 {i + 1} 退出或会话失效未证实", "FAIL")
        counts = Counter(c["status"] for c in self.checks)
        outcome = "FAIL" if counts["FAIL"] else "BLOCKED" if counts["BLOCKED"] else "PASS"
        from app.qa_agent.business.corrections import scope_key

        fact = dict(
            fault=self.fault if self.status_code else None,
            feedback_scope=scope_key(self.grant) if self.grant.discovery else None,
            envelope_drift=bool(self.drift and self.plan.get("inspect")),
            recheck=self.recheck if outcome == "BLOCKED" and self.released else [],
            label=self.plan["label"],
            observed=bool(self.plan.get("observe") or self.plan.get("inspect")),
            patterns=self.patterns if outcome == "PASS" else [],
            read_scope=self.plan.get("read_scope"),
            relation=self.plan["key"],
            path=self.path,
            drift=self.drift,
            signals=self.signals,
            neighbors=self.plan["neighbors"],
            business_code=self.status_code,
            status=outcome,
            subject=stable_digest(self.target) if self.target else "",
            matches=self.matches if outcome == "PASS" else {},
            differences=self.differences,
            active=self.plan["active"],
        )
        result = dict(
            outcome=outcome,
            witness_digests=self.snapshots,
            plan_digest=stable_digest(self.plan),
            journey=fact,
            checks=self.checks,
            counts={k: counts[k] for k in ("PASS", "FAIL", "BLOCKED")},
            requests=self.calls,
            evidence_digest=stable_digest([self.plan, self.checks, fact, self.snapshots]),
        )
        return dict(
            outcome=outcome,
            assertions=self.checks,
            business_result=result,
            reason=f"通过 {counts['PASS']}，失败 {counts['FAIL']}，缺证 {counts['BLOCKED']}",
            teardown_verified=self.restored and self.released,
            summary={"check_count": len(self.checks), "verified_checks": counts["PASS"]},
        )


def run_journey(db, scope, session, plan, cancelled, *, factory=None):

    def validate():
        db.expire_all()
        pack = resolve(db, scope)
        context = session.request_context
        grant = policy(scope, db)
        require(
            grant and context.get("user_id") in grant.executors and not session.attachments and not session.revision_id
        )
        decision = decide_journey(db, scope, pack, session.instruction, context, session.client_targets)
        require(decision and decision.get("plan") == plan and session.risk_level == "L1")
        if plan["write"]:
            require(
                any(
                    q.question_id == "confirm_stateful_scope" and q.resolved and q.answer == "confirm_execute"
                    for q in session.clarifications
                )
            )
        return pack, grant

    try:
        pack, grant = validate()
        require(not cancelled())
        if plan.get("sandbox"):
            from app.qa_agent.business.transaction_book import run_book

            return run_book(plan, cancelled)
        if plan.get("replay"):
            from app.qa_agent.business.process_graph import replay_result

            return replay_result(plan)
        forms = credentials(grant)
        entries = {f.label: f for f in grant.flows}
        directory = Path(os.environ["QA_AGENT_JOURNEY_LOCKS"])
        require(directory.is_absolute())
        directory.mkdir(parents=True, exist_ok=True)
        lock = directory / (stable_digest([grant.services[grant.auth.service].base, grant.credentials_env]) + ".lock")
        require(not cancelled())
        with lock.open("x", encoding="utf8") as file:
            file.write(session.session_id)
    except FileExistsError:
        return blocked("测试账号被占用或上次未确认清理，请检查恢复记录")
    except (Stop, APIException, ValueError, KeyError, TypeError, OSError, StopIteration):
        return blocked("流程已变化，或缺少执行权限、测试账号或清理条件")
    results = []
    reason = ""
    clean = True
    for node in plan["nodes"]:
        try:
            validate()
            require(not cancelled() and forms == credentials(grant))
            name = node.get("probe", node["label"])
            flow = entries[name] if name is not None else None
            spec = resolve_flow(db, scope, pack, grant, flow)
            require(spec["key"] == node.get("probe_key", node["key"]))
            seen = history(db, scope, spec["key"])["subjects"]
            with factory() if factory else httpx.Client(timeout=8, trust_env=False) as client:

                def before_write(trial):
                    validate()
                    require(forms == credentials(grant) and not cancelled())
                    with lock.open("a", encoding="utf8") as journal:
                        journal.write("\n" + json.dumps({"relation": trial.spec["key"], "object": trial.target}))
                        journal.flush()
                        os.fsync(journal.fileno())

                trial = Trial(scope, pack, grant, flow, spec, {**plan, **node}, seen, client, cancelled, before_write)
                if grant.discovery and not plan["write"]:
                    from app.qa_agent.business.live_logs import match

                    prior = history(db, scope, node["key"])["latest"]
                    if prior:
                        trial.last_errors = match(grant, prior)
                    if node.get("log_errors"):
                        require(
                            prior
                            and prior.get("correlation") == node["log_key"]
                            and trial.last_errors == node["log_errors"]
                        )
                for name, key in node["neighbors"].items():
                    peer = entries[name]
                    related = resolve_flow(db, scope, pack, grant, peer)
                    require(related["key"] == key)
                    trial.peers.append((peer, related))
                clean = False
                result = trial.execute(forms)
                results.append(result)
                clean = result["teardown_verified"]
                if not clean or result["outcome"] != "PASS":
                    break
        except Exception:
            reason = "执行条件已变化或中途停止，未继续后续流程"
            break
    if clean:
        lock.unlink()
    if not results:
        return blocked(reason or "未执行流程")
    checks = []
    facts = []
    receipts = []
    for result in results:
        evidence = result["business_result"]
        fact = evidence["journey"]
        facts.append(fact)
        receipts.append(evidence["evidence_digest"])
        for check in evidence["checks"]:
            checks.append({**check, "id": "step_" + str(len(checks)), "label": fact["label"] + " · " + check["label"]})
    if reason or len(results) != len(plan["nodes"]) or not clean:
        checks.append(
            dict(
                id="halt",
                label=reason or "清理未确认或前序未通过，计划中止",
                status="BLOCKED" if clean else "FAIL",
                passed=False,
            )
        )
    counts = Counter(c["status"] for c in checks)
    outcome = "FAIL" if counts["FAIL"] else "BLOCKED" if counts["BLOCKED"] else "PASS"
    if outcome != "PASS":
        for fact in facts:
            fact.update(status=outcome, matches={})
    business = dict(
        outcome=outcome,
        plan_digest=stable_digest(plan),
        journey=facts[0],
        journeys=facts,
        checks=checks,
        witness_digests=[r["business_result"]["witness_digests"] for r in results],
        counts={k: counts[k] for k in ("PASS", "FAIL", "BLOCKED")},
        requests=sum(r["business_result"]["requests"] for r in results),
        evidence_digest=stable_digest([plan, checks, facts, receipts]),
    )
    return dict(
        outcome=outcome,
        assertions=checks,
        business_result=business,
        reason=f"通过 {counts['PASS']}，失败 {counts['FAIL']}，缺证 {counts['BLOCKED']}",
        teardown_verified=clean,
        summary={"check_count": len(checks), "verified_checks": counts["PASS"]},
    )
