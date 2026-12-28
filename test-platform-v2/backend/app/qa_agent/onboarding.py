"""A retryable, single-transaction import scoped to an existing platform project."""

from __future__ import annotations

from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import APIException
from app.models.environment import Environment
from app.models.qa_governance import QaReleaseVersion
from app.qa_agent import governance_store, service
from app.qa_agent.business.transactions import write_savepoint
from app.qa_agent.code_sandbox import PERMANENT_DENIED_PATHS
from app.qa_agent.intake import MAX_ITEMS, stable_id
from app.qa_agent.risk_policy import normalize_origin
from app.qa_agent.schema import ProjectPackConfig, TargetBoundaryConfig
from app.qa_agent.target_access import api_pin_digest, check_target, explicit_hosts, onboarding_guard, probe_url


class IntakeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,79}$")
    display_name: str = Field(min_length=1, max_length=160)
    mode: Literal["create", "supplement"] = "create"
    version_code: str = Field(default="", max_length=64)
    version_id: str = Field(default="", max_length=36)
    urls: dict[Literal["api_url", "web_url", "h5_url", "admin_url"], str] = Field(min_length=1)
    prod_url: str = Field(default="", max_length=500)
    allow_private: bool = False
    api_probe_path: str = Field(default="", max_length=400)
    denied_paths: list[str] = Field(default_factory=list)
    bearer_token: SecretStr | None = None
    documents: list[dict] = Field(default_factory=list, max_length=MAX_ITEMS)
    endpoints: list[dict] = Field(default_factory=list, max_length=MAX_ITEMS)
    rules: list[dict] = Field(default_factory=list, max_length=MAX_ITEMS)
    routes: list[dict] = Field(default_factory=list, max_length=100)
    controls: list[dict] = Field(default_factory=list, max_length=100)
    xhr_hints: list[str] = Field(default_factory=list, max_length=30)


def _reject(msg: str, status: int = 422) -> None:
    raise APIException(code=status, msg=msg, http_status=status)


def _pages(data: IntakeRequest) -> dict:
    if not (data.routes or data.controls):
        return {}
    if not data.urls.get("web_url"):
        _reject("页面映射需要 Web 地址")
    route = urlsplit(data.urls["web_url"]).path or "/"
    pages = {}
    for path in [route, *(r.get("path") or "" for r in data.routes)]:
        if not path.startswith("/") or path.startswith("//") or "\\" in path:
            _reject("页面路由必须为当前站点内的路径")
        key = stable_id("page", path)
        controls = {}
        if route == path:
            for item in data.controls:
                selector = str(item.get("selector") or "").strip()
                if selector:
                    controls[stable_id("control", selector)] = {"selector": selector, "role": item.get("role") or ""}
        pages[key] = {"page_id": key, "route": path, "controls": controls}
    return pages


def _version(db: Session, project_id: int, data: IntakeRequest) -> dict:
    stmt = select(QaReleaseVersion).filter_by(project_id=project_id, pack_slug=data.slug)
    if data.version_code:
        stmt = stmt.filter_by(version_code=data.version_code)
    elif data.version_id:
        stmt = stmt.filter_by(id=data.version_id)
    existing = db.scalar(stmt.order_by(QaReleaseVersion.created_at.desc()))
    if existing:
        return governance_store._serialize_version(existing)
    if data.version_id and not data.version_code:
        _reject("版本不属于当前配置包", 409)
    return governance_store.create_release_version(
        db,
        project_id=project_id,
        pack_slug=data.slug,
        version_code=data.version_code or "v1.0.0",
        title=data.display_name,
    )


def _environment(db: Session, project_id: int, slug: str, url: str, prod: bool) -> None:
    kind = "prod" if prod else "test"
    name = f"AIQE {slug} · {kind}"
    row = db.scalar(select(Environment).filter_by(project_id=project_id, name=name))
    if row is None:
        db.add(
            Environment(
                project_id=project_id,
                name=name,
                env_type=kind,
                base_url=url,
                is_production=prod,
                description=f"AIQE/{slug}",
                prod_write_mode="STRICT_READONLY",
            )
        )
    elif row.description != f"AIQE/{slug}" or row.is_production != prod:
        _reject(f"环境名 {name} 已被占用", 409)
    else:
        row.base_url = url


def _params(data: IntakeRequest, old: ProjectPackConfig | None, project_id: int) -> dict[str, Any]:
    urls = {key: url for key, url in data.urls.items() if url}
    if not urls:
        _reject("至少填写一个测试地址")
    envs = {k: v.model_dump() for k, v in old.environments.items()} if old else {}
    test_env = envs.setdefault("test", {"name": "test"})
    policy = (old.target_boundary if old else TargetBoundaryConfig()).model_dump()
    if data.prod_url:
        explicit_hosts([data.prod_url], False)
        envs["prod"] = {
            **envs.get("prod", {}),
            "name": "prod",
            "is_production": True,
            "prod_write_mode": "STRICT_READONLY",
            "web_url": data.prod_url,
        }
        policy["prod_origins"] = sorted({*policy["prod_origins"], normalize_origin(data.prod_url)})
    denied = sorted(set([*policy["denied_paths"], *PERMANENT_DENIED_PATHS, *data.denied_paths]))
    guard = onboarding_guard(urls.values(), data.allow_private, denied)
    for key, url in urls.items():
        check_target(url, guard, resolve=False)
        if urlsplit(url).query or urlsplit(url).fragment or len(url) > 500 or len(urlsplit(url).netloc) > 253:
            _reject("测试入口请填写不含查询参数和片段的地址")
        if normalize_origin(url) in policy["prod_origins"] or test_env.get("is_production"):
            _reject("测试入口与生产域重合，请分离环境")
        if key == "api_url":
            test_env["api_pin_digest"] = api_pin_digest(project_id, url) if data.allow_private else ""
            previous = test_env.get("api_probe_path", "") if test_env.get("api_url") == url else ""
            probe = data.api_probe_path if "api_probe_path" in data.model_fields_set else previous
            if probe:
                if probe != previous and not any(
                    e.get("path") == probe
                    and e.get("method") == "GET"
                    and not e.get("redline")
                    and not e.get("mention_only")
                    for e in data.endpoints
                ):
                    _reject("请选择已导入的只读预检接口")
                check_target(probe_url(url, probe), guard, resolve=False)
            test_env["api_probe_path"] = probe
        if key == "h5_url":
            test_env.setdefault("extra_urls", {})["h5_url"] = url
        else:
            test_env[key] = url
    policy.update(
        denied_paths=denied,
        allowed_origins=sorted({*policy["allowed_origins"], *(normalize_origin(u) for u in urls.values())}),
        allow_private_cidrs=sorted({*policy["allow_private_cidrs"], *guard.allow_private_cidrs}),
    )
    rules = []
    for item in data.rules:
        title = str(item.get("title") or "").strip()
        if not title:
            _reject("请补全空白规则，或移除该条后重新提交")
        rules.append(
            {
                **item,
                "id": item.get("id") or stable_id("DOC", title),
                "title": title[:220],
                "detail": item.get("detail") or title,
            }
        )
    auth = {}
    secrets = {}
    if data.bearer_token:
        token = data.bearer_token.get_secret_value().strip()
        if not urls.get("api_url") or len(token) < 6 or "\n" in token or "\r" in token or token == "__DELETE__":
            _reject("请填写有效的只读令牌和对应的测试 API 地址")
        auth = {k: v.model_dump() for k, v in old.auth_profiles.items()} if old else {}
        auth["readonly_api"] = {
            "name": "readonly_api",
            "kind": "bearer",
            "environments": ["test"],
            "bound_origin": normalize_origin(urls["api_url"]),
            "secret_ref": "${SECRET:QA_READ_TOKEN}",
        }
        secrets["QA_READ_TOKEN"] = token
    return dict(
        slug=data.slug,
        display_name=data.display_name,
        environments=envs,
        target_boundary=policy,
        platforms=sorted({*(old.platforms if old else []), *(key.removesuffix("_url") for key in urls)}),
        sources={
            "documents": data.documents,
            "business_rules": rules,
            "api_catalog": data.endpoints,
            "swagger_urls": [
                d["filename"]
                for d in data.documents
                if d.get("source_type") == "openapi" and str(d.get("filename")).startswith(("http://", "https://"))
            ],
        },
        auth_profiles=auth or None,
        secret_values=secrets or None,
        ui_map=_pages(data),
    )


def complete(db: Session, project_id: int, user_id: int, data: IntakeRequest) -> dict:
    old = service.resolve_pack_for_project(db, project_id, data.slug)
    if old and data.mode == "create":
        _reject("配置包标识已存在，请使用补充导入或更换标识", 409)
    if old is None and data.mode == "supplement":
        _reject("当前项目下未找到待补充的配置包", 404)
    try:
        params = _params(data, old, project_id)
        with write_savepoint(db):
            version = _version(db, project_id, data)
            pack = service.upsert_pack(db, project_id, user_id, **params)
            test_url = next(data.urls[k] for k in ("web_url", "api_url", "h5_url", "admin_url") if data.urls.get(k))
            _environment(db, project_id, data.slug, test_url, False)
            if data.prod_url:
                _environment(db, project_id, data.slug, data.prod_url, True)
            db.flush()
            from app.qa_agent.business.learning import learn_from_documents
            from app.qa_agent.engine.knowledge_scope import KnowledgeScope

            learned = (
                learn_from_documents(
                    db,
                    KnowledgeScope(project_id, data.slug, version["id"]),
                    params["sources"]["business_rules"],
                    actor=f"user:{user_id}",
                )
                if data.rules
                else []
            )
            if data.xhr_hints:
                from app.qa_agent.business.learning import learn_page_links

                learned.extend(
                    learn_page_links(db, KnowledgeScope(project_id, data.slug, version["id"]), data.xhr_hints)
                )
            if old and data.endpoints:
                from app.qa_agent.business.drift import learn_contract

                learned.extend(
                    learn_contract(
                        db, KnowledgeScope(project_id, data.slug, version["id"]), old, actor=f"user:{user_id}"
                    )
                )
    except IntegrityError as exc:
        raise APIException(code=409, msg="配置已被其他人修改，请刷新。此次导入已回滚", http_status=409) from exc
    except (ValidationError, TypeError, AttributeError, ValueError) as exc:
        raise APIException(
            code=422, msg="配置格式错误，请核对地址、页面映射和导入资料。此次导入已回滚", http_status=422
        ) from exc
    return {
        "pack": pack,
        "version": version,
        "learning": learned,
        "counts": {
            "rules": len(pack["sources"]["business_rules"]),
            "endpoints": len(pack["sources"]["api_catalog"]),
            "pages": len(pack["ui_map"]),
        },
    }
