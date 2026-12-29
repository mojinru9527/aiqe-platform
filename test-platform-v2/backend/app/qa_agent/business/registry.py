"""Review transactions, graph publication and execution-time dependency validation."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, NoReturn

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import APIException
from app.models.business_revision import QaBusinessRevision as Revision
from app.models.knowledge import KnowledgeChunk, KnowledgeEntity, KnowledgeRelation, KnowledgeSource
from app.models.qa_governance import QaOrchestrationSessionRecord, QaReleaseVersion
from app.qa_agent.business.contracts import Definition, FrozenPlan
from app.qa_agent.engine.flywheel import load_effective_knowledge_rules
from app.qa_agent.business.transactions import write_savepoint
from app.qa_agent.engine.knowledge_scope import KnowledgeScope, assert_version
from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.schema import ProjectPackConfig
from app.services.audit_service import write_audit


def invalid(reason: str, code: int = 409) -> NoReturn:
    raise APIException(code=code, msg=reason, http_status=code)


def resolve(db: Session, scope: KnowledgeScope) -> ProjectPackConfig:
    from app.qa_agent.service import resolve_pack_for_project

    assert_version(db, scope.project_id, scope.pack_slug, scope.version_id)
    pack = resolve_pack_for_project(db, scope.project_id, scope.pack_slug)
    if not pack:
        invalid("当前项目中没有这个配置包", 404)
    from app.qa_agent.business.library import attach

    return attach(db, scope, pack)


def scoped(scope: KnowledgeScope):
    return select(Revision).filter_by(
        project_id=scope.project_id,
        pack_slug=scope.pack_slug,
        environment=scope.environment,
        version_id=scope.version_id,
    )


def current(db: Session, scope: KnowledgeScope, rule_key: str) -> Revision | None:
    return db.scalar(scoped(scope).filter_by(rule_key=rule_key, status="approved"))


def catalog(pack: ProjectPackConfig) -> dict[str, dict]:
    from app.qa_agent.react_agent import load_pack_api_catalog

    result = {}
    for endpoint in load_pack_api_catalog(pack):
        if (
            str(endpoint.get("method", "")).upper() == "GET"
            and not endpoint.get("mention_only")
            and not endpoint.get("redline")
            and endpoint.get("path")
        ):
            path = endpoint["path"]
            if path in result:
                invalid(f"接口 {path} 有多个服务定义，请先确定唯一入口", 422)
            result[path] = endpoint
    return result


def operation_binding(endpoint: dict | None) -> dict:
    """Fields used to validate and compare this operation, independent of its document hash."""
    if not endpoint:
        return {}
    return {
        "operation": endpoint.get("operation_id"),
        "auth": endpoint.get("auth_required"),
        "params": {p["name"]: p for p in endpoint.get("params", ()) if isinstance(p, dict) and p.get("name")},
        "fields": sorted(endpoint.get("fields") or [], key=lambda f: f["path"]),
    }


def dependency_digest(
    db: Session, scope: KnowledgeScope, pack: ProjectPackConfig, rule: Definition, *, pinned: bool = False
) -> str:
    from app.qa_agent.code_sandbox import build_guard_from_pack
    from app.qa_agent.engine.evidence_policy import api_target

    env = pack.environments.get(scope.environment)
    if not env or env.is_production or scope.environment != "test":
        invalid("业务检查只支持已配置的 test 环境", 422)
    apis = catalog(pack)
    guard = build_guard_from_pack(pack, scope.environment)
    contracted: list[Any] = []
    entrances = {"api": env.api_url, "web": env.web_url, "admin": env.admin_url, "h5": env.extra_urls.get("h5_url")}
    for src in rule.sources:
        base = entrances[src.channel]
        if not base or not guard.check_url(api_target(base, src.path))[0]:
            invalid(f"来源 {src.name} 缺少可用入口或被访问策略拦截", 422)
        if src.channel != "api":
            contracted.append([src.channel, src.path, base])
            continue
        ep = apis.get(src.path)
        if not ep:
            invalid(f"{src.path} 不在当前已导入的只读契约", 422)
        if ep.get("auth_required") and not src.auth_profile:
            invalid(f"请为 {src.name} 绑定只读角色", 422)
        if src.auth_profile:
            profile = pack.auth_profiles.get(src.auth_profile)
            if not profile or profile.kind != "bearer" or scope.environment not in profile.environments:
                invalid(f"只读角色 {src.auth_profile} 未配置", 422)
        binding = operation_binding(ep)
        params = binding["params"]
        if any(params.get(key, {}).get("in") != "query" for key in src.fixed_query):
            invalid(f"{src.name} 的固定值只能用于契约声明的查询参数", 422)
        supplied = set(src.bindings) | set(src.fixed_query) | ({src.cursor_param} if src.cursor_param else set())
        if not supplied <= params.keys() or any(p.get("required") and k not in supplied for k, p in params.items()):
            invalid(f"{src.name} 的参数与契约不符", 422)
        # A document reorder or a change to an unrelated operation must not retire this rule.
        if env.api_pin_digest:
            binding["api_pin_digest"] = env.api_pin_digest
        contracted.append({"base": base, "path": src.path, **binding})
    documents = {}
    if rule.document_ids:
        live = load_effective_knowledge_rules(
            db,
            project_id=scope.project_id,
            pack_slug=scope.pack_slug,
            pack=pack,
            max_rules=None,
            environment=scope.environment,
            version_id=scope.version_id,
            include_superseded_references=pinned,
        )
        for item in live:
            if item["id"] in rule.document_ids:
                documents[item["id"]] = [item["title"], item["detail"]]
        if set(documents) != set(rule.document_ids):
            invalid("依赖资料已撤销或不属于当前范围", 422)
    return stable_digest([contracted, documents])


def _active_key(scope: KnowledgeScope, key: str) -> str:
    return stable_digest([scope.project_id, scope.pack_slug, scope.environment, scope.version_id, key])


def _as_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def _publish(db: Session, scope: KnowledgeScope, row: Revision, rule: Definition) -> None:
    meta = {
        "pack_slug": scope.pack_slug,
        "environment": scope.environment,
        "version_id": scope.version_id,
        "revision": row.id,
        "review_status": "approved",
    }
    text = " · ".join([rule.title, *rule.aliases, rule.rationale, *(c.label for c in rule.checks)])
    source = KnowledgeSource(
        project_id=scope.project_id,
        source_type="reviewed_business",
        title=rule.title,
        source_ref=f"business://{row.id}",
        status="indexed",
        module_name=scope.pack_slug,
        raw_content=text,
        content_hash=stable_digest(row.definition),
        metadata_json=_as_json(meta),
    )
    db.add(source)
    db.flush()
    db.add(
        KnowledgeChunk(
            project_id=scope.project_id,
            source_id=source.id,
            chunk_type="business_rule",
            title=rule.title,
            content=text,
            content_hash=source.content_hash,
        )
    )

    def node(key: str, title: str, typ: str) -> KnowledgeEntity:
        ent = KnowledgeEntity(
            project_id=scope.project_id,
            source_id=source.id,
            entity_type=typ,
            name=title,
            entity_key=f"business:{row.id}:{key}",
            description=text[:240],
            review_status="approved",
            metadata_json=_as_json(meta),
            confidence=1.0,
        )
        db.add(ent)
        db.flush()
        return ent

    origin = node("$", rule.title, "rule")
    nodes: dict[str, KnowledgeEntity] = {}
    edge_ids = []
    for src in rule.sources:
        label = "GET " if src.channel == "api" else f"{src.channel} "
        dest = node(src.name, label + src.path, src.channel)
        parents = {ref.split(".")[0] for ref in [*src.joins.values(), *src.bindings.values()] if ref != "$subject"}
        parents = {rule.sources[0].name if p == "line" else p for p in parents}
        if nodes and not parents:
            parents.add(rule.sources[0].name)
        for parent in sorted(parents or {"$"}):
            start = origin if parent == "$" else nodes[parent]
            edge = KnowledgeRelation(
                project_id=scope.project_id,
                from_entity_id=start.id,
                to_entity_id=dest.id,
                relation_type="identifies" if start is origin else "joins",
                review_status="approved",
                confidence=1.0,
                metadata_json=_as_json({**meta, "binding": src.model_dump(mode="json")}),
            )
            db.add(edge)
            db.flush()
            edge_ids.append(edge.id)
        nodes[src.name] = dest
    links = [e for e in scope.graph(db, {source.id}) if e["revision"] == row.id]
    if not links or [e["id"] for e in links] != edge_ids:
        invalid("关系写入未通过完整性校验")
    row.graph = {
        "source_id": source.id,
        "edge_ids": edge_ids,
        "digest": stable_digest(links),
        "definition_digest": stable_digest(row.definition),
    }


def _retire(db: Session, row: Revision, status: str) -> None:
    # A different reviewer may revoke the parent after it was selected
    # and before we write. Claim the exact active row in the same savepoint
    # as the replacement, before retiring any of its graph.
    updated = db.execute(
        update(Revision)
        .where(Revision.id == row.id, Revision.status == "approved", Revision.active_key == row.active_key)
        .values(status=status, active_key=None)
    )
    if getattr(updated, "rowcount", 0) != 1:
        invalid("原规则已被撤销或替代，请刷新后重新评审")
    source_id = row.graph.get("source_id")
    if source_id:
        db.execute(
            update(KnowledgeSource)
            .filter_by(id=source_id, project_id=row.project_id)
            .values(status="deprecated", para_category="archive")
        )
        db.execute(
            update(KnowledgeChunk).filter_by(source_id=source_id, project_id=row.project_id).values(status="deprecated")
        )
        db.execute(
            update(KnowledgeEntity)
            .filter_by(source_id=source_id, project_id=row.project_id)
            .values(review_status="rejected")
        )
        db.execute(
            update(KnowledgeRelation)
            .where(KnowledgeRelation.project_id == row.project_id, KnowledgeRelation.id.in_(row.graph["edge_ids"]))
            .values(review_status="rejected")
        )
    db.flush()


def build_plan(
    db: Session,
    scope: KnowledgeScope,
    pack: ProjectPackConfig,
    row: Revision,
    subject: str,
    *,
    indexed: set[int] | None = None,
    edges: list[dict] | None = None,
) -> FrozenPlan:
    """Only the published edge bindings may supply the executable joins."""
    if (
        row.status != "approved"
        or row.active_key != _active_key(scope, row.rule_key)
        or stable_digest(row.definition) != row.graph.get("definition_digest")
    ):
        invalid("业务规则未经批准、已替代或已撤销")
    source_id = row.graph["source_id"]
    if indexed is None:
        indexed, candidates = scope.indexed(db)
        if candidates.get(source_id) != row.id:
            invalid("规则来源与审批修订不匹配")
    if source_id not in indexed:
        invalid("规则来源已失效或不在当前范围")
    if edges is None:
        edges = scope.graph(db, {source_id})
    links = [e for e in edges if e["revision"] == row.id and e["source_id"] == source_id]
    if stable_digest(links) != row.graph["digest"]:
        invalid("已审批关系缺失、撤销或发生变化，请重新核对后发布")
    bindings = {e["binding"]["name"]: e["binding"] for e in links}
    raw = dict(row.definition)
    raw["sources"] = [bindings[src["name"]] for src in row.definition["sources"]]
    rule = Definition.model_validate(raw)
    digest = dependency_digest(db, scope, pack, rule, pinned=True)
    if row.provenance["binding_digest"] != digest:
        invalid("规则依赖的环境、接口或资料已变更，需要复核")
    return FrozenPlan(
        project_id=scope.project_id,
        pack_slug=scope.pack_slug,
        version_id=scope.version_id,
        environment=scope.environment,
        revision=row.id,
        subject=subject,
        definition=rule,
        origin="reviewed",
        binding_digest=digest,
        graph=links,
    )


def verify_plan(db: Session, scope: KnowledgeScope, pack: ProjectPackConfig, plan: FrozenPlan) -> None:
    assert_version(db, scope.project_id, scope.pack_slug, scope.version_id)
    if (plan.project_id, plan.pack_slug, plan.version_id, plan.environment) != (
        scope.project_id,
        scope.pack_slug,
        scope.version_id,
        scope.environment,
    ):
        invalid("检查计划与当前项目范围不符")
    if plan.missing:
        invalid("仍有未绑定的必查项")
    from app.qa_agent.business.library import attach

    pack = attach(db, scope, pack)
    if plan.origin == "sampled":
        from app.qa_agent.business.planning import decide

        decision = decide(db, pack, scope, plan.source_text)
        if not decision or not decision.get("plan") or stable_digest(decision["plan"]) != plan.digest():
            invalid("已学习的一致性关系发生变化，请重新规划")
    elif plan.origin == "instruction":
        from app.qa_agent.business.planning import literal_plan

        rebuilt = literal_plan(db, scope, pack, plan.source_text)
        if not rebuilt or plan.digest() != rebuilt.digest():
            invalid("本次预期或原始契约已改变，请重新规划")
    else:
        row = current(db, scope, plan.definition.rule_key)
        if row is None or row.id != plan.revision:
            invalid("已冻结的规则失效或被新修订替代")
        live = build_plan(db, scope, pack, row, plan.subject)
        if live.digest() != plan.digest():
            invalid("冻结计划与当前已批准关系不一致")


def _last_revocation(db: Session, scope: KnowledgeScope, key: str) -> str | None:
    return db.scalar(
        scoped(scope)
        .with_only_columns(Revision.id)
        .filter_by(rule_key=key, status="revoked")
        .order_by(Revision.reviewed_at.desc(), Revision.id.desc())
        .limit(1)
    )


def propose(
    db: Session,
    scope: KnowledgeScope,
    definition: Definition,
    *,
    actor: str,
    parent_id: str | None = None,
    origin: str = "manual",
    context: dict | None = None,
) -> Revision:
    pack = resolve(db, scope)
    previous = current(db, scope, definition.rule_key)
    if (previous.id if previous else None) != parent_id:
        invalid("当前基线已变化，请基于最新版本提交")
    digest = dependency_digest(db, scope, pack, definition)
    data = definition.model_dump(mode="json")
    if (
        previous
        and stable_digest(previous.definition) == stable_digest(data)
        and previous.provenance.get("binding_digest") == digest
    ):
        return previous
    # A fresh, explicit submission after revocation is a new lineage. Repeated
    # observations within a lineage, including rejected ones, stay deduplicated.
    retired = _last_revocation(db, scope, definition.rule_key) if not parent_id else None
    anchor = "revoked:" + retired if retired else parent_id
    parts = [_active_key(scope, definition.rule_key), anchor, digest, data, origin]
    if origin == "inherit":
        parts.append((context or {}).get("source_revision"))
    signature = stable_digest(parts)
    existing = db.scalar(scoped(scope).filter_by(proposal_key=signature))
    if existing:
        return existing
    row = Revision(
        project_id=scope.project_id,
        pack_slug=scope.pack_slug,
        environment=scope.environment,
        version_id=scope.version_id,
        rule_key=definition.rule_key,
        title=definition.title,
        parent_id=parent_id,
        proposal_key=signature,
        definition=data,
        author=actor,
        provenance={**(context or {}), "origin": origin, "binding_digest": digest, "after_revocation": retired},
    )
    try:
        with write_savepoint(db):
            db.add(row)
            db.flush()
            write_audit(
                db,
                project_id=scope.project_id,
                username=actor,
                action="qa.business.propose",
                target=row.id,
                detail=definition.rule_key,
            )
    except IntegrityError as exc:
        existing = db.scalar(scoped(scope).filter_by(proposal_key=signature))
        if existing:
            return existing
        raise APIException(code=409, msg="保存冲突，请刷新重试", http_status=409) from exc
    return row


def revision(db: Session, scope: KnowledgeScope, revision_id: str) -> Revision:
    row = db.scalar(scoped(scope).filter_by(id=revision_id))
    if not row:
        invalid("当前范围内未找到该修订", 404)
    return row


def source_revision(db: Session, scope: KnowledgeScope, source_id: str, *, lock: bool = False) -> Revision:
    """Explicit imports validate both version scopes. Execution never follows this reference."""
    if not scope.version_id:
        invalid("请选择目标测试版本", 422)
    stmt = select(Revision).filter_by(
        id=source_id,
        project_id=scope.project_id,
        pack_slug=scope.pack_slug,
        environment=scope.environment,
        status="approved",
    )
    source = db.scalar(stmt.with_for_update() if lock else stmt)
    if not source or source.version_id == scope.version_id:
        invalid("未找到可引入的其他版本生效规则", 404)
    old = KnowledgeScope(scope.project_id, scope.pack_slug, source.version_id, scope.environment)
    pack = resolve(db, old)
    build_plan(db, old, pack, source, (source.definition.get("subject_prefix") or "") + "1")
    return source


def inherit(db: Session, scope: KnowledgeScope, source_id: str, *, actor: str) -> Revision:
    pack = resolve(db, scope)
    source = source_revision(db, scope, source_id)
    definition = Definition.model_validate(source.definition)
    if dependency_digest(db, scope, pack, definition) != source.provenance["binding_digest"]:
        invalid("两个版本依赖的资料或接口不同，请基于当前版本的资料重新建立检查")
    previous = current(db, scope, source.rule_key)
    version = db.get(QaReleaseVersion, source.version_id) if source.version_id else None
    return propose(
        db,
        scope,
        definition,
        actor=actor,
        parent_id=previous.id if previous else None,
        origin="inherit",
        context={
            "source_revision": source.id,
            "source_version_id": source.version_id,
            "source_version_code": version.version_code if version else "未绑定版本",
        },
    )


def validate_import(db: Session, scope: KnowledgeScope, row: Revision, *, lock: bool = False) -> None:
    if row.provenance.get("origin") == "inherit":
        source = source_revision(db, scope, row.provenance["source_revision"], lock=lock)
        if (
            stable_digest(source.definition) != stable_digest(row.definition)
            or source.provenance["binding_digest"] != row.provenance["binding_digest"]
        ):
            invalid("来源修订已变化，请重新引入")


def impacts(db: Session, scope: KnowledgeScope) -> dict[str, dict]:
    from app.models.qa_agent import QaAgentPack
    from collections import defaultdict

    result: defaultdict[str, dict] = defaultdict(lambda: {"run_count": 0, "run_ids": [], "suite_ids": []})
    record = QaOrchestrationSessionRecord
    runs = db.execute(
        select(
            record.session_id, record.session_json["planning_provenance"]["business_binding"]["rule_key"].as_string()
        )
        .filter_by(
            project_id=scope.project_id,
            pack_slug=scope.pack_slug,
            version_id=scope.version_id,
            environment=scope.environment,
        )
        .order_by(record.updated_at.desc())
    )
    for run_id, key in runs:
        if key:
            row = result[key]
            row["run_count"] += 1
            if len(row["run_ids"]) < 50:
                row["run_ids"].append(run_id)
    pack = db.scalar(select(QaAgentPack).filter_by(project_id=scope.project_id, slug=scope.pack_slug))
    for suite in (pack.custom_suites_json if pack else []) or []:
        plan = suite.get("business_plan") or {}
        key = plan.get("definition", {}).get("rule_key")
        if key and plan.get("version_id") == scope.version_id and plan.get("environment") == scope.environment:
            result[key]["suite_ids"].append(suite["suite_id"])
    return result


def impact(db: Session, scope: KnowledgeScope, rule_key: str) -> dict:
    return impacts(db, scope)[rule_key]


def _invalidate_signoff(db: Session, scope: KnowledgeScope, actor: str, rule_key: str) -> None:
    if scope.version_id:
        version = db.get(QaReleaseVersion, scope.version_id)
        if version and version.status in ("GO", "CONDITIONAL_GO"):
            write_audit(
                db,
                project_id=scope.project_id,
                username=actor,
                action="qa.business.reopen",
                target=version.id,
                detail=f"{rule_key} · {version.status} · {version.sign_note}"[:500],
            )
            version.status = "TESTING"
            version.signed_at = version.signed_by = None
            version.sign_note = f"业务规则 {rule_key} 已变更，需要重新验证"
            version.waiver_json = {}


def review(
    db: Session, scope: KnowledgeScope, revision_id: str, *, action: str, actor: str, note: str = ""
) -> Revision:
    pack = resolve(db, scope)
    row = revision(db, scope, revision_id)
    previous = current(db, scope, row.rule_key)
    if action == "rollback":
        if row.status != "superseded":
            invalid("仅可从已被替代的修订发起回滚")
        copy = propose(
            db,
            scope,
            Definition.model_validate(row.definition),
            actor=actor,
            parent_id=previous.id if previous else None,
            origin="rollback",
            context={"rollback_from": row.id},
        )
        if copy.status != "pending":
            invalid("没有可回滚的变更")
        return review(db, scope, copy.id, action="approve", actor=actor, note=note)
    if action not in ("approve", "reject", "revoke"):
        invalid("不支持该评审动作", 422)
    if action == "approve" and row.parent_id != (previous.id if previous else None):
        invalid("候选基于已替代的规则，请重新评审")
    required = "approved" if action == "revoke" else "pending"
    if row.status != required:
        invalid("审批状态已变化")
    try:
        with write_savepoint(db):
            claimed = db.execute(
                update(Revision)
                .where(Revision.id == row.id, Revision.status == required)
                .values(reviewer=actor, reviewed_at=datetime.now(UTC), review_note=note)
            )
            if getattr(claimed, "rowcount", 0) != 1:
                invalid("另一个评审已先完成")
            if action == "revoke":
                _retire(db, row, "revoked")
            elif action == "reject":
                row.status = "rejected"
            else:
                if not previous and row.provenance.get("after_revocation") != _last_revocation(db, scope, row.rule_key):
                    invalid("提交后该规则已被撤销，请基于当前状态重新提交")
                validate_import(db, scope, row, lock=True)
                definition = Definition.model_validate(row.definition)
                if dependency_digest(db, scope, pack, definition) != row.provenance["binding_digest"]:
                    invalid("候选依赖已变，需重新生成并审核")
                if previous:
                    _retire(db, previous, "superseded")
                row.active_key = _active_key(scope, definition.rule_key)
                row.status = "approved"
                _publish(db, scope, row, definition)
            if action != "reject":
                _invalidate_signoff(db, scope, actor, row.rule_key)
            write_audit(
                db,
                project_id=scope.project_id,
                username=actor,
                action=f"qa.business.{action}",
                target=row.id,
                detail=f"{row.rule_key} · {note}"[:500],
            )
            db.flush()
    except IntegrityError as exc:
        raise APIException(code=409, msg="同时发生其他审批，请刷新", http_status=409) from exc
    return row
