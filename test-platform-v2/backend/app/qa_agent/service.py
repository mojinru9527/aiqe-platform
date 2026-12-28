"""Unified QA Agent Service facade connecting DB, Project Packs, Runner, Compiler, and Diagnosis."""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.aiqe.models.noise_rule import NoiseRule
from app.core.db import SessionLocal
from app.core.exceptions import APIException
from app.models.lanhu_evidence import LanhuEvidenceJob
from app.models.qa_agent import QaAgentGeneratedCase, QaAgentPack, QaAgentRun
from app.models.requirement import RequirementDocument
from app.qa_agent import account_pool, scheduler
from app.qa_agent.case_compiler import compile_executable_suite
from app.qa_agent.change_detector import (
    diff_openapi_specs,
    load_lanhu_and_requirement_context,
    load_pack_openapi_operations,
    load_project_endpoints_context,
    parse_openapi_text,
)
from app.qa_agent.explorer import crystallize_exploration_to_yaml, run_exploratory_session
from app.qa_agent.multimodal_diagnosis import diagnose_run_failures, submit_defect_from_diagnosis
from app.qa_agent.nl_planner import _deterministic_nl_plan, plan_natural_language_task
from app.qa_agent.notifier import notify_run_result
from app.qa_agent.react_agent import (
    crystallize_react_trace_to_yaml,
    load_pack_api_catalog,
    run_react_qa_session,
)
from app.qa_agent.requirement_planner import plan_requirement_test_cases
from app.qa_agent.pack_loader import (
    discover_packs,
    dump_suite_yaml,
    parse_suite_yaml,
    stable_digest,
)
from app.qa_agent.preflight import run_pack_preflight
from app.qa_agent.risk_policy import evaluate_autonomy, normalize_origin
from app.qa_agent.runner import DeclarativeScenarioRunner, RunExecutionResult, capture_live_page_dom, session_account_ref
from app.qa_agent.schema import ProjectPackConfig, RiskPolicyConfig, StepSpec, SuiteSpec, TargetBoundaryConfig
from app.qa_agent.verification.news import site_map
from app.qa_agent.verification.history import record_history, report_lines
from app.qa_agent.verification.locale_matrix import MATRIX_SUITE, matrix_name, scoped_matrix_step
from app.qa_agent.verification.planning import dependency_steps, goal_suite, outside_product, stored_targets
from app.qa_agent.self_heal import patch_suite_locator, propose_self_heal_selector
from app.services import audit_service


logger = logging.getLogger(__name__)


def _err(code: str, msg: str, status: int = 400) -> NoReturn:
    raise APIException(code=status, msg=f"{code}: {msg}", http_status=status)


def _normalize_auth_profiles_map(raw: Any) -> dict[str, dict[str, Any]]:
    if isinstance(raw, dict):
        out: dict[str, dict[str, Any]] = {}
        for k, v in raw.items():
            if isinstance(v, dict):
                item = dict(v)
                item.setdefault("name", str(k))
                out[str(item["name"])] = item
        return out
    if isinstance(raw, list):
        out = {}
        for idx, v in enumerate(raw, start=1):
            if isinstance(v, dict):
                item = dict(v)
                name = str(item.get("name") or f"role_{idx}").strip()
                item["name"] = name
                out[name] = item
        return out
    return {}


def _merge_auth_config(previous: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    # Changing credentials must not carry forward a previous login endpoint or headers.
    if ("kind" in incoming and incoming["kind"] != previous.get("kind")) or (
        "secret_ref" in incoming and (
            incoming["secret_ref"] != previous.get("secret_ref")
            or incoming.get("login_url", "") != previous.get("login_url", "")
        )
    ):
        from app.qa_agent.schema import AuthProfile

        return AuthProfile.model_validate(incoming).model_dump()
    return {**previous, **incoming}


def _merge_pack_with_db(pack: ProjectPackConfig, row: QaAgentPack | None) -> ProjectPackConfig:
    if row is None:
        return pack
    data = pack.model_dump(mode="python")
    if row.risk_policy_json:
        data["risk_policy"] = RiskPolicyConfig.model_validate({**data["risk_policy"], **row.risk_policy_json}).model_dump()
    override = row.config_override_json or {}
    if override.get("target_boundary"):
        data["target_boundary"] = TargetBoundaryConfig.model_validate(
            {**data["target_boundary"], **override["target_boundary"]}
        ).model_dump()
    if override.get("environments"):
        data["environments"] = {**data["environments"], **override["environments"]}
    if override.get("auth_profiles") is not None:
        existing_map = {k: v.model_dump() for k, v in pack.auth_profiles.items()}
        incoming_map = _normalize_auth_profiles_map(override["auth_profiles"])
        merged_auth: dict[str, dict[str, Any]] = dict(existing_map)
        for k, inc in incoming_map.items():
            merged_auth[k] = {**existing_map.get(k, {}), **inc}
        data["auth_profiles"] = merged_auth
    if override.get("sources"):
        from app.qa_agent.intake import merge_sources

        data["sources"] = merge_sources(data["sources"], override["sources"])
    if override.get("ui_map") and isinstance(override["ui_map"], dict):
        data["ui_map"] = {**data.get("ui_map", {}), **override["ui_map"]}
    if override.get("display_name"):
        data["display_name"] = override["display_name"]
    if override.get("description"):
        data["description"] = override["description"]
    from app.qa_agent.pack_loader import bind_pack_secrets

    merged = ProjectPackConfig.model_validate(data)
    bind_pack_secrets(merged, override.get("encrypted_secrets"))
    for raw_suite in row.custom_suites_json or []:
        try:
            suite = SuiteSpec.model_validate(raw_suite)
            merged.suites[suite.suite_id] = suite
        except Exception:
            continue
    return merged


def _news_sites(pack: ProjectPackConfig) -> list[dict[str, Any]]:
    from app.core.target_env import is_primary_pack

    env = pack.environments.get("test")
    news_sites = site_map(pack, env) if env and is_primary_pack(pack.slug) else {}
    return [
        {"site": key, "label": site.site_key, "node": site.node, "sports": site.news_sports, "locale": site.news_locale}
        for key, site in news_sites.items()
    ]


def _suite_summary(pack: ProjectPackConfig, suite: SuiteSpec) -> dict[str, Any]:
    decision = evaluate_autonomy(pack, suite)
    return {
        "suite_id": suite.suite_id, "name": suite.name, "description": suite.description,
        "category": suite.category, "risk_level": decision.risk_level, "template_hash": decision.template_hash,
        "environment": suite.environment, "step_count": len(suite.steps), "tags": suite.tags,
    }


def _pack_summary(pack: ProjectPackConfig, *, db_bound: bool = False) -> dict[str, Any]:
    news = pack.suites.get("cross-end-sync")
    config = news.steps[0].patrol_config if news and len(news.steps) == 1 else None
    return {
        "slug": pack.slug,
        "news_sites": _news_sites(pack),
        "native_news_nodes": (
            {platform: channel.node for platform, channel in config.native_news_channels.items()}
            if config and config.verification == "news_visibility" else {}
        ),
        "display_name": pack.display_name,
        "description": pack.description,
        "platforms": pack.platforms,
        "environments": {k: v.model_dump() for k, v in pack.environments.items()},
        "risk_policy": pack.risk_policy.model_dump(),
        "target_boundary": pack.target_boundary.model_dump(),
        "suite_count": len(pack.suites),
        "suites": [_suite_summary(pack, suite) for suite in pack.suites.values()],
        "db_bound": db_bound,
    }


def _pack_detail(pack: ProjectPackConfig, *, db_bound: bool = False) -> dict[str, Any]:
    base = _pack_summary(pack, db_bound=db_bound)
    base.update(
        {
            "auth_profiles": [
                {
                    "name": p.name,
                    "kind": p.kind,
                    "login_url": p.login_url,
                    "logout_url": p.logout_url,
                    "verify_url": p.verify_url,
                    "method": p.method,
                    "headers": p.headers,
                    "payload_template": p.payload_template,
                    "token_path": p.token_path,
                    "token_header": p.token_header,
                    "token_prefix": p.token_prefix,
                    "cleanup_required": p.cleanup_required,
                    "secret_ref": p.secret_ref,
                }
                for p in pack.auth_profiles.values()
            ],
            "resolvers": [r.model_dump() for r in pack.resolvers.values()],
            "sources": pack.sources.model_dump(),
            "ui_map": {key: page.model_dump() for key, page in pack.ui_map.items()},
            "suite_details": {
                sid: {
                    **s.model_dump(mode="json"),
                    "yaml": dump_suite_yaml(s),
                }
                for sid, s in pack.suites.items()
            },
        }
    )
    return base


def _load_effective_pack(
    db: Session,
    project_id: int,
    slug: str,
    *,
    packs_root: Path | None = None,
) -> tuple[ProjectPackConfig, QaAgentPack | None]:
    disk_packs = discover_packs(packs_root)
    row = db.scalar(
        select(QaAgentPack).where(QaAgentPack.project_id == int(project_id), QaAgentPack.slug == slug)
    )
    if slug in disk_packs:
        return _merge_pack_with_db(disk_packs[slug], row), row
    if row is not None:
        override = row.config_override_json or {}
        from app.qa_agent.pack_loader import bind_pack_secrets

        pack = ProjectPackConfig.model_validate(
            {
                "slug": row.slug,
                "display_name": row.display_name,
                "description": override.get("description", ""),
                "platforms": override.get("platforms") or ["api", "web", "admin"],
                "environments": override.get("environments") or {},
                "auth_profiles": _normalize_auth_profiles_map(override.get("auth_profiles")),
                "target_boundary": override.get("target_boundary") or {},
                "risk_policy": row.risk_policy_json or {},
                "sources": override.get("sources") or {},
                "ui_map": override.get("ui_map") or {},
            }
        )
        bind_pack_secrets(pack, override.get("encrypted_secrets"))
        for raw_suite in row.custom_suites_json or []:
            try:
                s = SuiteSpec.model_validate(raw_suite)
                pack.suites[s.suite_id] = s
            except Exception:
                continue
        return pack, row
    _err("PACK_NOT_FOUND", f"未找到项目配置包：{slug}", 404)


def resolve_pack_for_project(
    db: Session | None,
    project_id: int,
    slug: str,
    *,
    packs_root: Path | None = None,
) -> ProjectPackConfig | None:
    """Resolve disk OR DB-only dynamic project pack for a given project."""
    if not slug:
        return None
    if db is not None:
        try:
            pack, _ = _load_effective_pack(db, project_id, slug, packs_root=packs_root)
            return pack
        except APIException:
            return None
    return discover_packs(packs_root).get(slug)


def list_packs(db: Session, project_id: int, *, packs_root: Path | None = None) -> list[dict[str, Any]]:
    disk_packs = discover_packs(packs_root)
    db_rows = {
        r.slug: r
        for r in db.scalars(select(QaAgentPack).where(QaAgentPack.project_id == int(project_id)))
    }
    # Project's own DB-bound packs always take priority ahead of generic sample disk packs
    slugs = list(dict.fromkeys([*db_rows.keys(), *disk_packs.keys()]))
    results: list[dict[str, Any]] = []
    for slug in slugs:
        pack, row = _load_effective_pack(db, project_id, slug, packs_root=packs_root)
        results.append(_pack_summary(pack, db_bound=row is not None))
    return results


def get_pack(db: Session, project_id: int, slug: str, *, packs_root: Path | None = None) -> dict[str, Any]:
    pack, row = _load_effective_pack(db, project_id, slug, packs_root=packs_root)
    detail = _pack_detail(pack, db_bound=row is not None)
    enc_map = ((row.config_override_json or {}).get("encrypted_secrets") if row else None) or {}
    detail["configured_secret_keys"] = sorted(enc_map.keys()) if isinstance(enc_map, dict) else []
    detail["account_leases"] = account_pool.list_accounts(db, project_id, pack_slug=pack.slug)
    detail["notifications"] = ((row.config_override_json or {}).get("notifications") if row else None) or {
        "enabled": False,
        "channel": "feishu",
        "webhook_url": "",
        "notify_on_fail_only": True,
    }
    return detail


def _apply_encrypted_secrets_and_pool(
    db: Session,
    *,
    project_id: int,
    pack_slug: str,
    override: dict[str, Any],
    secret_values: dict[str, str] | None,
) -> None:
    enc_store = dict(override.get("encrypted_secrets") or {})
    if secret_values:
        from app.core.cipher import encrypt_value

        for raw_k, raw_v in secret_values.items():
            k = str(raw_k or "").strip()
            if not k:
                continue
            if raw_v == "__DELETE__":
                enc_store.pop(k, None)
            elif str(raw_v or "").strip():
                enc_store[k] = encrypt_value(str(raw_v).strip())
    override["encrypted_secrets"] = enc_store
    from app.qa_agent.pack_loader import resolve_secret_value

    auth_map = override.get("auth_profiles")
    if isinstance(auth_map, dict):
        for pname, pdict in auth_map.items():
            if not isinstance(pdict, dict) or pdict.get("kind") == "anonymous_http":
                continue
            sref = str(pdict.get("secret_ref") or "").strip()
            skey = sref.replace("${SECRET:", "").rstrip("}").strip() if sref.startswith("${SECRET:") else ""
            if skey and skey in (secret_values or {}) and skey in enc_store and resolve_secret_value(skey, ciphertexts=enc_store):
                account_pool.register_account(
                    db,
                    project_id=project_id,
                    pack_slug=pack_slug,
                    role=str(pname),
                    account_label=f"{pname}_default",
                    secret_ref=sref,
                )


def upsert_pack(
    db: Session,
    project_id: int,
    user_id: int,
    *,
    slug: str,
    display_name: str,
    description: str = "",
    platforms: list[str] | None = None,
    environments: dict[str, Any] | None = None,
    target_boundary: dict[str, Any] | None = None,
    risk_policy: dict[str, Any] | None = None,
    sources: dict[str, Any] | None = None,
    auth_profiles: dict[str, Any] | list[dict[str, Any]] | None = None,
    ui_map: dict[str, Any] | None = None,
    secret_values: dict[str, str] | None = None,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    row = db.scalar(
        select(QaAgentPack).where(QaAgentPack.project_id == int(project_id), QaAgentPack.slug == slug)
    )
    override = dict(row.config_override_json or {}) if row else {}
    override["display_name"] = display_name or (row.display_name if row else slug)
    if description:
        override["description"] = description
    if platforms is not None:
        override["platforms"] = platforms
    if environments is not None:
        override["environments"] = environments
    if target_boundary is not None:
        override["target_boundary"] = TargetBoundaryConfig.model_validate(target_boundary).model_dump()
    if sources is not None:
        from app.qa_agent.intake import merge_sources

        override["sources"] = merge_sources(override.get("sources"), sources)
    if auth_profiles is not None:
        prev_auth = override["auth_profiles"] if isinstance(override.get("auth_profiles"), dict) else {}
        inc_auth = _normalize_auth_profiles_map(auth_profiles)
        override["auth_profiles"] = {k: _merge_auth_config(prev_auth.get(k, {}), v) for k, v in inc_auth.items()}
    if ui_map is not None:
        override["ui_map"] = {**(override.get("ui_map") or {}), **ui_map}
    _apply_encrypted_secrets_and_pool(db, project_id=project_id, pack_slug=slug, override=override, secret_values=secret_values)

    rp = RiskPolicyConfig.model_validate(risk_policy or (row.risk_policy_json if row else {})).model_dump()
    if row is None:
        row = QaAgentPack(
            project_id=int(project_id),
            slug=slug,
            display_name=display_name or slug,
            risk_policy_json=rp,
            config_override_json=override,
            custom_suites_json=[],
            is_active=True,
        )
        db.add(row)
    else:
        row.display_name = display_name or row.display_name
        row.risk_policy_json = rp
        row.config_override_json = override
    db.flush()
    audit_service.write_audit(db, user_id=user_id, username="", project_id=project_id, action="qa_agent.pack_saved", target=slug, detail=display_name)
    pack, row = _load_effective_pack(db, project_id, slug, packs_root=packs_root)
    return _pack_detail(pack, db_bound=True)


def update_pack_safety(
    db: Session,
    project_id: int,
    user_id: int,
    slug: str,
    *,
    denied_paths: list[str] | None = None,
    allowed_origins: list[str] | None = None,
    auth_profiles: list[dict[str, Any]] | dict[str, Any] | None = None,
    secret_values: dict[str, str] | None = None,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    """Persist editable safety guardrails (denied_paths, allowed_origins, auth_profiles, encrypted secrets) for a pack."""
    pack, row = _load_effective_pack(db, project_id, slug, packs_root=packs_root)
    override = dict(row.config_override_json or {}) if row is not None else {}
    boundary = pack.target_boundary.model_dump()
    if denied_paths is not None:
        boundary["denied_paths"] = [p.strip() for p in denied_paths if isinstance(p, str) and p.strip()]
    if allowed_origins is not None:
        boundary["allowed_origins"] = [o.strip() for o in allowed_origins if isinstance(o, str) and o.strip()]
    override["target_boundary"] = TargetBoundaryConfig.model_validate(boundary).model_dump()
    if auth_profiles is not None:
        existing_map = {k: v.model_dump() for k, v in pack.auth_profiles.items()}
        inc_map = _normalize_auth_profiles_map(auth_profiles)
        override["auth_profiles"] = {k: _merge_auth_config(existing_map.get(k, {}), v) for k, v in inc_map.items()}
    _apply_encrypted_secrets_and_pool(db, project_id=project_id, pack_slug=pack.slug, override=override, secret_values=secret_values)
    if row is None:
        row = QaAgentPack(
            project_id=int(project_id),
            slug=pack.slug,
            display_name=pack.display_name,
            pack_dir=pack.pack_dir,
            risk_policy_json=pack.risk_policy.model_dump(),
            config_override_json=override,
            custom_suites_json=[],
            is_active=True,
        )
        db.add(row)
    else:
        row.config_override_json = override
    db.flush()
    audit_service.write_audit(
        db,
        user_id=user_id,
        username="",
        project_id=project_id,
        action="qa_agent.pack_safety_updated",
        target=slug,
        detail=f"denied={len(boundary['denied_paths'])}",
    )
    return get_pack(db, project_id, slug, packs_root=packs_root)


def save_suite_to_pack(
    db: Session,
    project_id: int,
    user_id: int,
    slug: str,
    yaml_spec: str,
    *,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    pack, row = _load_effective_pack(db, project_id, slug, packs_root=packs_root)
    try:
        suite = parse_suite_yaml(yaml_spec)
    except Exception as exc:
        _err("SUITE_YAML_INVALID", f"套件 YAML 校验失败：{exc}", 422)
    if suite.business_plan:
        from app.qa_agent.business.regression import validate_suite

        validate_suite(db, project_id, pack, suite, suite.environment)
    decision = evaluate_autonomy(pack, suite, environment=suite.environment)
    if decision.blocked_reasons:
        _err("SUITE_POLICY_DENIED", "; ".join(decision.blocked_reasons), 422)

    if row is None:
        row = QaAgentPack(
            project_id=int(project_id),
            slug=pack.slug,
            display_name=pack.display_name,
            pack_dir=pack.pack_dir,
            risk_policy_json=pack.risk_policy.model_dump(),
            config_override_json={},
            custom_suites_json=[],
            is_active=True,
        )
        db.add(row)
        db.flush()

    existing_suites = [s for s in (row.custom_suites_json or []) if s.get("suite_id") != suite.suite_id]
    existing_suites.append(suite.model_dump(mode="json"))
    row.custom_suites_json = existing_suites
    db.flush()
    audit_service.write_audit(db, user_id=user_id, username="", project_id=project_id, action="qa_agent.suite_saved", target=f"{slug}:{suite.suite_id}", detail=suite.name)
    return {"pack_slug": slug, "suite_id": suite.suite_id, "name": suite.name, "yaml": dump_suite_yaml(suite)}


def _run_to_dict(row: QaAgentRun) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": row.id,
        "project_id": row.project_id,
        "pack_slug": row.pack_slug,
        "suite_id": row.suite_id,
        "suite_name": row.suite_name,
        "mode": row.mode,
        "environment": row.environment,
        "risk_level": row.risk_level,
        "approval_status": row.approval_status,
        "status": row.status,
        "outcome": row.outcome,
        "total_cases": row.total_cases,
        "passed_cases": row.passed_cases,
        "failed_cases": row.failed_cases,
        "blocked_cases": row.blocked_cases,
        "summary": {k: v for k, v in (row.summary_json or {}).items() if not k.startswith("_")},
        "cases": row.cases_json or [],
        "artifacts": row.artifacts_json or [],
        "progress": row.progress_json or {},
        "diagnosis": row.diagnosis_json,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
    if result["summary"].get("goal_suites"):
        _verify_business_artifacts(result)
    return result


def _profile_to_role(profile_name: str) -> str:
    low = (profile_name or "").strip().lower()
    if "admin" in low:
        return "admin"
    if "user" in low:
        return "user"
    return low


def _acquire_suite_account_leases(
    db: Session,
    *,
    project_id: int,
    pack_slug: str,
    suite: SuiteSpec,
    run_id: str,
    pack: ProjectPackConfig,
) -> list[dict[str, Any]]:
    """Automatically lease registered account pool slots for roles used by this suite."""
    profiles = {
        s.auth_profile
        for s in list(suite.steps) + list(suite.teardown_steps)
        if s.auth_profile and s.auth_profile != "anonymous_web"
    }
    if not profiles:
        return []
    registered = account_pool.list_accounts(db, project_id, pack_slug=pack_slug)
    registered_roles = {r["role"] for r in registered}
    needed_roles: list[tuple[str, str]] = []
    for pname in sorted(profiles):
        role = pname if pname in registered_roles else _profile_to_role(pname)
        if role in registered_roles:
            needed_roles.append((pname, role))

    acquired: list[dict[str, Any]] = []
    try:
        for pname, role in needed_roles:
            lease = account_pool.acquire_lease(
                db,
                project_id=project_id,
                pack_slug=pack_slug,
                role=role,
                run_id=run_id,
                ttl_seconds=600,
                secret_ref=session_account_ref(pack.auth_profiles[pname]),
            )
            acquired.append({**lease, "profile_name": pname})
            if not account_pool.verify_fencing_token(
                db,
                lease_id=lease["id"],
                run_id=run_id,
                fencing_token=lease["fencing_token"],
            ):
                raise APIException(code=409, msg="STALE_FENCING_TOKEN: 账号租约校验失败", http_status=409)
    except Exception:
        # Roll back any partially acquired leases cleanly
        for lease in acquired:
            try:
                account_pool.release_lease(
                    db,
                    lease_id=lease["id"],
                    run_id=run_id,
                    fencing_token=lease["fencing_token"],
                    logout_verified=True,
                )
            except Exception as exc:
                logger.warning("Cannot release partially acquired QA lease %s (%s)", lease["id"], type(exc).__name__)
        raise
    return acquired


def _lease_guard(
    db: Session, leases: list[dict[str, Any]], run_id: str, *, require_registered: bool = True,
) -> Callable[[str], bool]:
    def verify(profile: str) -> bool:
        if profile == "anonymous_web":
            return True
        lease = next((slot for slot in leases if slot["profile_name"] == profile), None)
        if lease is None:
            return not require_registered
        return account_pool.verify_fencing_token(
            db, lease_id=lease["id"], run_id=run_id, fencing_token=lease["fencing_token"],
        )
    return verify


def _release_suite_account_leases(
    db: Session,
    *,
    leases: list[dict[str, Any]],
    run_id: str,
    auth_cleanup: list[dict[str, Any]] | None,
    crashed: bool = False,
    restored: bool = True,
) -> list[dict[str, Any]]:
    cleanup_map = {str(c.get("profile") or ""): c for c in (auth_cleanup or [])}
    released: list[dict[str, Any]] = []
    for lease in leases:
        pname = str(lease.get("profile_name") or "")
        cleanup = cleanup_map.get(pname, {})
        logout_ok = not crashed and restored and cleanup.get("logout_verified") is True
        external = not crashed and restored and cleanup.get("ownership") == "external" and cleanup.get("logout_verified") is None
        try:
            rel = account_pool.release_lease(
                db,
                lease_id=lease["id"],
                run_id=run_id,
                fencing_token=lease["fencing_token"],
                logout_verified=logout_ok,
                external_session=external,
                error_note="运行异常或登出校验未通过，自动隔离账号" if not logout_ok else "",
            )
            released.append({k: v for k, v in rel.items() if k != "secret_ref"})
        except Exception as exc:
            released.append({"id": lease["id"], "release_error": type(exc).__name__})
    return released


def _apply_lease_result(result: RunExecutionResult, released: list[dict[str, Any]]) -> None:
    """A successful logout alone does not prove the account slot was returned safely."""
    result.summary["account_leases_released"] = released
    if all(slot.get("status") == "FREE" for slot in released):
        return
    reason = "账号租约未能正常释放，请核对账号池中的隔离或占用状态"
    cleanup = next((c for c in result.cases if c["case_id"] == "CLEANUP"), None)
    if cleanup is None:
        result.cases.append({
            "case_id": "CLEANUP", "title": "回滚与会话回收", "kind": "cleanup", "platform": "api",
            "outcome": "BLOCKED", "error_code": "CLEANUP_UNVERIFIED", "reasons": [reason],
            "assertions": [], "artifact_ids": [], "duration_ms": 0,
        })
        result.total_cases += 1
        result.blocked_cases += 1
    else:
        cleanup["reasons"].append(reason)
    if result.outcome in {"PASS", "PARTIAL"}:
        result.outcome = "BLOCKED"


def launch_suite_run(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    pack_slug: str,
    suite_id: str,
    environment: str | None = None,
    human_confirmed: bool = False,
    expected_template_hash: str | None = None,
    mode: str = "suite",
    async_mode: bool = False,
    inline_suite: SuiteSpec | None = None,
    selected_plan: dict[str, Any] | None = None,
    extra_vars: dict[str, Any] | None = None,
    runner: DeclarativeScenarioRunner | None = None,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    pack, _ = _load_effective_pack(db, project_id, pack_slug, packs_root=packs_root)
    suite = inline_suite or pack.suites.get(suite_id)
    if suite is None:
        _err("SUITE_NOT_FOUND", f"配置包 {pack_slug} 中不存在套件 {suite_id}", 404)

    env_name = environment or suite.environment or "test"
    plan_meta = {}
    if selected_plan and inline_suite:
        plan_meta["planned_scope"] = {
            k: selected_plan[k] for k in (
                "intent", "selected_suite_ids", "risk_level", "suite_steps", "review", "knowledge_refs", "matrix_scope",
            ) if k in selected_plan
        }
    decision = evaluate_autonomy(
        pack,
        suite,
        environment=env_name,
        human_confirmed=human_confirmed,
        extra_vars=extra_vars,
    )
    if expected_template_hash is not None and decision.template_hash != expected_template_hash:
        _err("TEMPLATE_CHANGED", "请刷新并核对当前套件、环境、参数和恢复步骤后重新确认", 409)
    if decision.risk_level == "L1" and decision.approval_status == "PENDING":
        # Read only the last matching confirmation. Never authorize a new run from a failed recovery.
        previous = db.scalar(
            select(QaAgentRun).where(
                QaAgentRun.project_id == int(project_id), QaAgentRun.pack_slug == pack_slug,
                QaAgentRun.environment == env_name, QaAgentRun.suite_id == suite.suite_id,
                QaAgentRun.approval_status == "APPROVED",
                QaAgentRun.summary_json["template_hash"].as_string() == decision.template_hash,
            ).order_by(QaAgentRun.created_at.desc(), QaAgentRun.id.desc()).limit(1)
        )
        if (previous is not None and previous.status == "COMPLETED" and previous.outcome == "PASS"
                and (previous.summary_json or {}).get("evidence_mode") == (runner.evidence_mode if runner else "live")
                and (previous.summary_json or {}).get("teardown_verified") is True):
            decision = evaluate_autonomy(
                pack, suite, environment=env_name, extra_vars=extra_vars,
                approved_template_hashes={decision.template_hash},
            )

    run_id = str(uuid.uuid4())
    now = datetime.now(UTC)

    if not decision.allowed:
        row = QaAgentRun(
            id=run_id,
            project_id=int(project_id),
            pack_slug=pack.slug,
            suite_id=suite.suite_id,
            suite_name=suite.name,
            mode=mode,
            environment=env_name,
            risk_level=decision.risk_level,
            approval_status=decision.approval_status,
            status="BLOCKED" if decision.approval_status == "BLOCKED" else "PENDING_CONFIRM",
            outcome="BLOCKED" if decision.approval_status == "BLOCKED" else "NOT_RUN",
            summary_json={
                "autonomy_reason": decision.reason,
                "blocked_reasons": decision.blocked_reasons,
                "requires_human_confirm": decision.requires_human_confirm,
                "template_hash": decision.template_hash,
            },
            cases_json=[],
            artifacts_json=[],
            progress_json={"percent": 0, "current_step": "等待确认/受阻"},
            created_by=user_id,
        )
        db.add(row)
        db.flush()
        return _run_to_dict(row)

    # Mock templates are never sent to the application's real network transport.
    mock_template = "local-mock-only" in suite.tags
    if mock_template and (not runner or not runner.has_test_transport):
        _err("MOCK_ONLY", "模拟模板只能通过本地模拟传输运行", 422)
    acquired_leases = _acquire_suite_account_leases(
        db, project_id=project_id, pack_slug=pack.slug, suite=suite, run_id=run_id, pack=pack
    )

    row = QaAgentRun(
        id=run_id,
        project_id=int(project_id),
        pack_slug=pack.slug,
        suite_id=suite.suite_id,
        suite_name=suite.name,
        mode=mode,
        environment=env_name,
        risk_level=decision.risk_level,
        approval_status=decision.approval_status,
        approved_by=user_id if decision.approval_status == "APPROVED" else None,
        approved_at=now if decision.approval_status == "APPROVED" else None,
        status="RUNNING",
        outcome="NOT_RUN",
        total_cases=len(suite.steps),
        summary_json={
            **plan_meta,
            "client_target": (extra_vars or {}).get("client_target") or "desktop_chromium",
            "autonomy_reason": decision.reason,
            "template_hash": decision.template_hash,
            "account_leases": [
                {"lease_id": lease["id"], "role": lease["role"], "account_label": lease["account_label"], "fencing_token": lease["fencing_token"]}
                for lease in acquired_leases
            ],
        },
        cases_json=[],
        artifacts_json=[],
        progress_json={
            "current_step": "正在启动执行…",
            "completed_steps": 0,
            "total_steps": len(suite.steps),
            "percent": 0,
            "cancel_requested": False,
        },
        created_by=user_id,
        started_at=now,
    )
    db.add(row)
    # Persist ownership before opening a session. A terminated worker must leave an
    # expiring lease, not an uncommitted lock that silently rolls back to FREE.
    durable = async_mode or bool(acquired_leases) or bool(suite.business_plan)
    if durable:
        db.commit()
    else:
        db.flush()

    def _execute(active_db: Session) -> QaAgentRun:
        current = active_db.get(QaAgentRun, run_id)
        if current is None:
            _err("RUN_NOT_FOUND", "执行记录不存在", 404)

        def _on_progress(progress: dict[str, Any]) -> None:
            active_db.refresh(current, ["progress_json"])
            current.progress_json = {**(current.progress_json or {}), **progress}
            active_db.commit()

        def _is_canceled() -> bool:
            active_db.refresh(current, ["progress_json"])
            return bool((current.progress_json or {}).get("cancel_requested"))

        try:
            exec_runner = runner or DeclarativeScenarioRunner()
            result = exec_runner.run_suite(
                pack, suite, run_id=run_id, environment=env_name, extra_vars=extra_vars, project_id=project_id,
                lease_guard=_lease_guard(active_db, acquired_leases, run_id, require_registered=not mock_template),
                approved_hash=decision.template_hash,
                **({"business_db": active_db} if suite.business_plan else {}),
                on_step_progress=_on_progress if async_mode else None,
                is_cancelled=_is_canceled if async_mode else None,
            )
            current.status = "CANCELED" if result.outcome == "CANCELED" else "COMPLETED"
        except Exception as exc:
            if not durable:
                raise
            active_db.rollback()
            current.status = "FAILED"
            result = RunExecutionResult(
                "BLOCKED", 1, 0, 0, 1,
                cases=[{
                    "case_id": "EXECUTION", "title": "执行中断", "kind": "execution", "platform": "api",
                    "outcome": "BLOCKED", "error_code": "EXECUTION_ABORTED",
                    "reasons": ["执行异常，无法确认本轮结果"], "assertions": [], "artifact_ids": [], "duration_ms": 0,
                }],
                summary={"worker_error": type(exc).__name__, "targets": stored_targets(extra_vars or {}),
                         "teardown_verified": False},
            )
        released = _release_suite_account_leases(
            active_db, leases=acquired_leases, run_id=run_id, auth_cleanup=result.summary.get("auth_cleanup"),
            restored=result.summary.get("teardown_verified") is True, crashed=current.status == "FAILED",
        )
        _apply_lease_result(result, released)
        current.outcome = result.outcome
        current.total_cases = result.total_cases
        current.passed_cases = result.passed_cases
        current.failed_cases = result.failed_cases
        current.blocked_cases = result.blocked_cases
        current.cases_json = result.cases
        current.artifacts_json = result.artifacts
        current.summary_json = {**(current.summary_json or {}), **result.summary}
        current.progress_json = {
            **(current.progress_json or {}), "percent": 100, "completed_steps": result.total_cases,
            "total_steps": result.total_cases, "current_step": f"已完成 ({result.outcome})",
        }
        current.finished_at = datetime.now(UTC)
        record_history(active_db, current)
        audit_service.write_audit(
            active_db, user_id=user_id, username="", project_id=project_id, action="qa_agent.run_completed",
            target=run_id, detail=f"{pack.slug}/{suite.suite_id}={result.outcome}",
        )
        if durable:
            active_db.commit()
        else:
            active_db.flush()
        return current

    if not async_mode:
        return _run_to_dict(_execute(db))

    def _bg_worker() -> None:
        with SessionLocal() as bg_db:
            try:
                _execute(bg_db)
            except Exception as exc:
                # Persistence failed after execution. Keep the ownership record fail-closed.
                bg_db.rollback()
                saved = bg_db.get(QaAgentRun, run_id)
                if saved is not None and saved.status == "RUNNING":
                    released = _release_suite_account_leases(
                        bg_db, leases=acquired_leases, run_id=run_id, auth_cleanup=[], crashed=True,
                    )
                    saved.status = "FAILED"
                    saved.outcome = "BLOCKED"
                    saved.summary_json = {**(saved.summary_json or {}), "worker_error": type(exc).__name__,
                                          "account_leases_released": released}
                    saved.finished_at = datetime.now(UTC)
                    saved.progress_json = {"percent": 100, "current_step": "结果保存失败"}
                    bg_db.commit()

    initial = _run_to_dict(row)
    threading.Thread(target=_bg_worker, name=f"qa-agent-run-{run_id[:8]}", daemon=True).start()
    return initial


def list_runs(
    db: Session,
    project_id: int,
    *,
    pack_slug: str | None = None,
    suite_id: str | None = None,
    run_ids: list[str] | None = None,
    limit: int = 40,
) -> list[dict[str, Any]]:
    stmt = select(QaAgentRun).where(QaAgentRun.project_id == int(project_id))
    if pack_slug:
        stmt = stmt.where(QaAgentRun.pack_slug == pack_slug)
    if suite_id:
        stmt = stmt.where(QaAgentRun.suite_id == suite_id)
    if run_ids is not None:
        stmt = stmt.where(QaAgentRun.id.in_(run_ids))
    stmt = stmt.order_by(QaAgentRun.created_at.desc()).limit(max(1, min(limit, 100)))
    return [_run_to_dict(r) for r in db.scalars(stmt)]


def get_run(db: Session, project_id: int, run_id: str) -> dict[str, Any]:
    row = db.get(QaAgentRun, run_id)
    if row is None or row.project_id != int(project_id):
        _err("RUN_NOT_FOUND", "执行记录不存在", 404)
    return _run_to_dict(row)


def _verify_business_artifacts(result: dict[str, Any]) -> None:
    """Use the same evidence decision in lists, reports and retests without rewriting stored runs."""
    artifacts = {artifact["id"]: artifact for artifact in result["artifacts"]}
    checked = []
    missing = set()
    for case in result["cases"]:
        if not (case.get("detail") or {}).get("flow"):
            checked.append(case)
            continue
        proofs = [artifacts.get(key, {}) for key in case.get("artifact_ids") or []]
        if any(a.get("kind") == "business_observations" and _intact(a) for a in proofs):
            checked.append(case)
            continue
        missing.add(case["case_id"])
        checked.append({
            **case, "outcome": "BLOCKED", "assertions": [], "error_code": "UNVERIFIED_ARTIFACT",
            "reasons": ["原始核验工件缺失或摘要不符，不能确认本轮证据"],
        })
    if not missing:
        return
    result["cases"] = checked
    result["outcome"] = "FAIL" if any(c["outcome"] == "FAIL" for c in checked) else "BLOCKED"
    for status, key in (("PASS", "passed_cases"), ("FAIL", "failed_cases"), ("BLOCKED", "blocked_cases")):
        result[key] = sum(c["outcome"] == status for c in checked)
    summary = result["summary"]
    summary["goals"] = [
        {**goal, "outcome": "BLOCKED"} if goal["id"] in missing else goal
        for goal in summary.get("goals", [])
    ]
    summary["issue_history"] = []
    summary.pop("round_diff", None)
    summary["evidence_warning"] = "证据缺失或已变化"


def _intact(artifact: dict[str, Any]) -> bool:
    try:
        with Path(str(artifact.get("path") or "")).open("rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest() == artifact.get("sha256")
    except OSError:
        return False


def get_run_artifact(db: Session, project_id: int, run_id: str, artifact_id: str) -> tuple[Path, str]:
    row = db.get(QaAgentRun, run_id)
    if row is None or row.project_id != int(project_id):
        _err("RUN_NOT_FOUND", "执行记录不存在", 404)
    for art in row.artifacts_json or []:
        if art.get("id") == artifact_id:
            from app.qa_agent.runner import default_artifacts_root

            raw_p = str(art.get("path") or "").strip()
            if not raw_p:
                _err("ARTIFACT_FILE_MISSING", "证据文件不存在", 404)
            p = Path(raw_p).resolve()
            try:
                p.relative_to(default_artifacts_root().resolve())
            except ValueError:
                _err("ARTIFACT_PATH_FORBIDDEN", "证据路径越界", 403)
            if not p.is_file():
                _err("ARTIFACT_FILE_MISSING", "证据文件不存在", 404)
            if art.get("sha256") and not _intact(art):
                _err("ARTIFACT_INTEGRITY_FAILED", "证据已变化，无法作为本轮核验依据", 409)
            return p, str(art.get("mime_type") or "application/octet-stream")
    _err("ARTIFACT_NOT_FOUND", "证据项不存在", 404)


def diagnose_run(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    run_id: str,
    case_id: str | None = None,
) -> dict[str, Any]:
    row = db.get(QaAgentRun, run_id)
    if row is None or row.project_id != int(project_id):
        _err("RUN_NOT_FOUND", "执行记录不存在", 404)
    diagnosis = diagnose_run_failures(
        db,
        project_id,
        run_id=row.id,
        pack_slug=row.pack_slug,
        suite_name=row.suite_name,
        cases=row.cases_json or [],
        artifacts=row.artifacts_json or [],
        case_id=case_id,
        suite_id=row.suite_id,
    )
    row.diagnosis_json = diagnosis
    db.flush()
    audit_service.write_audit(db, user_id=user_id, username="", project_id=project_id, action="qa_agent.run_diagnosed", target=run_id, detail=diagnosis.get("root_cause_category", ""))
    return diagnosis


def create_defect_for_run(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    run_id: str,
    title: str,
    description: str,
    severity: str = "P1",
    reproduction_steps: list[str] | None = None,
    evidence_refs: list[str] | None = None,
    human_confirmed: bool = False,
) -> dict[str, Any]:
    if not human_confirmed:
        _err("L2_CONFIRM_REQUIRED", "正式提交缺陷属于 L2 动作，请人工确认后提交", 422)
    row = db.get(QaAgentRun, run_id)
    if row is None or row.project_id != int(project_id):
        _err("RUN_NOT_FOUND", "执行记录不存在", 404)
    diag = row.diagnosis_json or {}
    refs = evidence_refs if evidence_refs is not None else list(diag.get("evidence_refs") or [])
    steps = reproduction_steps if reproduction_steps is not None else list(diag.get("reproduction_steps") or [])
    created = submit_defect_from_diagnosis(
        db,
        project_id=project_id,
        user_id=user_id,
        run_id=run_id,
        title=title,
        description=description,
        severity=severity,
        reproduction_steps=steps,
        evidence_refs=refs,
    )
    audit_service.write_audit(db, user_id=user_id, username="", project_id=project_id, action="qa_agent.defect_submitted", target=str(created.get("id", "")), detail=run_id)
    return created


def compute_swagger_diff(baseline_text: str, candidate_text: str) -> dict[str, Any]:
    try:
        base = parse_openapi_text(baseline_text) if baseline_text.strip() else {}
        cand = parse_openapi_text(candidate_text)
    except Exception as exc:
        _err("OPENAPI_PARSE_ERROR", f"OpenAPI/Swagger 解析失败：{exc}", 422)
    return diff_openapi_specs(base, cand)


def _compiled_to_dict(row: QaAgentGeneratedCase) -> dict[str, Any]:
    return {
        "id": row.id,
        "project_id": row.project_id,
        "pack_slug": row.pack_slug,
        "source_type": row.source_type,
        "source_ref": row.source_ref,
        "goal": row.goal,
        "yaml_spec": row.yaml_spec,
        "parsed_spec": row.parsed_spec_json or {},
        "model_meta": row.model_meta_json or {},
        "sandbox_run_id": row.sandbox_run_id,
        "sandbox_status": row.sandbox_status,
        "sandbox_summary": row.sandbox_summary_json or {},
        "status": row.status,
        "promoted_suite_id": row.promoted_suite_id,
        "review_note": row.review_note,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def compile_case_from_changes(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    pack_slug: str,
    goal: str,
    source_type: str = "swagger_diff",
    source_ref: str = "",
    endpoint_ids: list[int] | None = None,
    inline_endpoints: list[dict[str, Any]] | None = None,
    requirement_text: str = "",
    requirement_id: int | None = None,
    lanhu_job_id: int | None = None,
    target_page_url: str | None = None,
    allow_deterministic_fallback: bool = False,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    pack, _ = _load_effective_pack(db, project_id, pack_slug, packs_root=packs_root)
    endpoints = list(inline_endpoints or [])
    if not endpoints:
        endpoints = load_project_endpoints_context(db, project_id, endpoint_ids=endpoint_ids, limit=30)
    if not endpoints and pack.sources.openapi_files:
        endpoints = load_pack_openapi_operations(pack.pack_dir, pack.sources.openapi_files, limit=30)

    req_ctx = load_lanhu_and_requirement_context(db, project_id, requirement_id=requirement_id, lanhu_job_id=lanhu_job_id)
    combined_req = requirement_text.strip()
    if req_ctx["snippets"]:
        joined = "\n\n".join(f"[{s['title']}] ({s['source_ref']})\n{s['excerpt']}" for s in req_ctx["snippets"])
        combined_req = f"{combined_req}\n\n{joined}".strip()

    # Optional live page DOM capture (only within pack allowed_origins) so AI generates real selectors
    if target_page_url and target_page_url.strip():
        turl = target_page_url.strip()
        allowed = {normalize_origin(o) for o in pack.target_boundary.allowed_origins if normalize_origin(o)}
        if not allowed or normalize_origin(turl) in allowed:
            try:
                dom_info = capture_live_page_dom(turl)
                dom_block = (
                    f"[LIVE PAGE DOM SNAPSHOT] url={dom_info['url']} title={dom_info['title']}\n"
                    f"{json.dumps(dom_info['interactive_elements'][:25], ensure_ascii=False)}"
                )
                combined_req = f"{combined_req}\n\n{dom_block}".strip()
            except Exception as exc:
                logger.info("Cannot read optional QA page context (%s)", type(exc).__name__)

    try:
        compiled = compile_executable_suite(
            db,
            project_id,
            pack,
            goal=goal,
            source_type=source_type,
            source_ref=source_ref or f"{source_type}:{pack_slug}",
            endpoints=endpoints,
            requirement_text=combined_req,
            allow_deterministic_fallback=allow_deterministic_fallback,
        )
    except ValueError as exc:
        _err("COMPILE_FAILED", str(exc), 422)

    row = QaAgentGeneratedCase(
        project_id=int(project_id),
        pack_slug=pack.slug,
        source_type=source_type,
        source_ref=source_ref or f"{source_type}:{pack.slug}",
        goal=goal,
        yaml_spec=compiled["yaml_spec"],
        parsed_spec_json=compiled["suite"],
        model_meta_json={**compiled["model_meta"], "warnings": compiled["warnings"]},
        status="DRAFT",
        created_by=user_id,
    )
    db.add(row)
    db.flush()
    audit_service.write_audit(db, user_id=user_id, username="", project_id=project_id, action="qa_agent.case_compiled", target=row.id, detail=goal[:80])
    return _compiled_to_dict(row)


def list_compiled_cases(db: Session, project_id: int, pack_slug: str | None = None) -> list[dict[str, Any]]:
    stmt = select(QaAgentGeneratedCase).where(QaAgentGeneratedCase.project_id == int(project_id))
    if pack_slug:
        stmt = stmt.where(QaAgentGeneratedCase.pack_slug == pack_slug)
    stmt = stmt.order_by(QaAgentGeneratedCase.created_at.desc()).limit(50)
    return [_compiled_to_dict(r) for r in db.scalars(stmt)]


def sandbox_run_compiled_case(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    case_id: str,
    yaml_override: str | None = None,
    runner: DeclarativeScenarioRunner | None = None,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    row = db.get(QaAgentGeneratedCase, case_id)
    if row is None or row.project_id != int(project_id):
        _err("COMPILED_CASE_NOT_FOUND", "编译用例不存在", 404)
    yaml_text = yaml_override.strip() if yaml_override and yaml_override.strip() else row.yaml_spec
    try:
        suite = parse_suite_yaml(yaml_text)
    except Exception as exc:
        _err("SUITE_YAML_INVALID", f"YAML 校验失败：{exc}", 422)
    if (row.parsed_spec_json or {}).get("business_plan") and not suite.business_plan:
        _err("BUSINESS_PROOF_REQUIRED", "不得移除固化任务的业务断言", 422)
    row.yaml_spec = yaml_text
    row.parsed_spec_json = suite.model_dump(mode="json")

    run_dict = launch_suite_run(
        db,
        project_id=project_id,
        user_id=user_id,
        pack_slug=row.pack_slug,
        suite_id=suite.suite_id,
        environment=suite.environment,
        mode="sandbox",
        inline_suite=suite,
        runner=runner,
        packs_root=packs_root,
    )
    row.sandbox_run_id = run_dict["id"]
    row.sandbox_status = run_dict["outcome"]
    row.sandbox_summary_json = {
        "total": run_dict["total_cases"],
        "passed": run_dict["passed_cases"],
        "failed": run_dict["failed_cases"],
        "blocked": run_dict["blocked_cases"],
        "outcome": run_dict["outcome"],
    }
    row.status = "SANDBOX_PASSED" if run_dict["outcome"] == "PASS" else "SANDBOX_FAILED"
    db.flush()
    return {"compiled": _compiled_to_dict(row), "run": run_dict}


def promote_compiled_case(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    case_id: str,
    review_note: str = "",
    yaml_override: str | None = None,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    row = db.get(QaAgentGeneratedCase, case_id)
    if row is None or row.project_id != int(project_id):
        _err("COMPILED_CASE_NOT_FOUND", "编译用例不存在", 404)
    yaml_text = yaml_override.strip() if yaml_override and yaml_override.strip() else row.yaml_spec
    saved = save_suite_to_pack(db, project_id, user_id, row.pack_slug, yaml_text, packs_root=packs_root)
    row.yaml_spec = saved["yaml"]
    row.status = "PROMOTED"
    row.promoted_suite_id = saved["suite_id"]
    row.review_note = review_note
    row.reviewed_by = user_id
    db.flush()
    return _compiled_to_dict(row)


def preflight_pack(
    db: Session,
    project_id: int,
    slug: str,
    *,
    environment: str = "test",
    client_factory: Any = None,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    pack, _ = _load_effective_pack(db, project_id, slug, packs_root=packs_root)
    return run_pack_preflight(db, project_id, pack, environment=environment, client_factory=client_factory)


def cancel_run(db: Session, project_id: int, user_id: int, run_id: str) -> dict[str, Any]:
    row = db.get(QaAgentRun, run_id)
    if row is None or row.project_id != int(project_id):
        _err("RUN_NOT_FOUND", "执行记录不存在", 404)
    prog = dict(row.progress_json or {})
    prog["cancel_requested"] = True
    row.progress_json = prog
    if row.status in {"QUEUED", "RUNNING", "PENDING_CONFIRM"}:
        row.status = "CANCELED"
        row.outcome = "CANCELED"
        row.finished_at = datetime.now(UTC)
    db.flush()
    audit_service.write_audit(db, user_id=user_id, username="", project_id=project_id, action="qa_agent.run_canceled", target=run_id, detail="user cancel")
    return _run_to_dict(row)


def launch_exploration(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    pack_slug: str,
    start_url: str | None = None,
    environment: str = "test",
    max_pages: int = 5,
    page_explorer: Any = None,
    artifacts_root: Path | None = None,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    pack, _ = _load_effective_pack(db, project_id, pack_slug, packs_root=packs_root)
    run_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    result = run_exploratory_session(
        db,
        project_id,
        pack,
        run_id=run_id,
        start_url=start_url,
        environment=environment,
        max_pages=max_pages,
        page_explorer=page_explorer,
        artifacts_root=artifacts_root,
    )
    finished = datetime.now(UTC)
    row = QaAgentRun(
        id=run_id,
        project_id=int(project_id),
        pack_slug=pack.slug,
        suite_id=f"explore-{run_id[:8]}",
        suite_name=f"AI 自主探索（{pack.display_name} · {result.total_cases} 页）",
        mode="explore",
        environment=environment,
        risk_level="L0",
        approval_status="AUTO_APPROVED",
        status="COMPLETED",
        outcome=result.outcome,
        total_cases=result.total_cases,
        passed_cases=result.passed_cases,
        failed_cases=result.failed_cases,
        blocked_cases=result.blocked_cases,
        summary_json=result.summary,
        cases_json=result.cases,
        artifacts_json=result.artifacts,
        progress_json={"percent": 100, "completed_steps": result.total_cases, "total_steps": result.total_cases, "current_step": f"探索结束 ({result.outcome})"},
        created_by=user_id,
        started_at=now,
        finished_at=finished,
    )
    db.add(row)
    db.flush()
    audit_service.write_audit(db, user_id=user_id, username="", project_id=project_id, action="qa_agent.explore_completed", target=run_id, detail=f"{pack.slug}={result.outcome}")
    return _run_to_dict(row)


def crystallize_exploration(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    run_id: str,
    suite_id: str | None = None,
    suite_name: str | None = None,
    save_to_pack: bool = True,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    row = db.get(QaAgentRun, run_id)
    if row is None or row.project_id != int(project_id):
        _err("RUN_NOT_FOUND", "探索运行记录不存在", 404)
    pack, _ = _load_effective_pack(db, project_id, row.pack_slug, packs_root=packs_root)
    journeys = list((row.summary_json or {}).get("healthy_journeys") or [])
    try:
        spec, yaml_text = crystallize_exploration_to_yaml(
            pack, run_id=row.id, suite_id=suite_id, suite_name=suite_name, healthy_journeys=journeys
        )
    except ValueError as exc:
        _err("CRYSTALLIZE_FAILED", str(exc), 422)
    saved = save_suite_to_pack(db, project_id, user_id, row.pack_slug, yaml_text, packs_root=packs_root) if save_to_pack else None
    return {"suite_id": spec.suite_id, "name": spec.name, "yaml": yaml_text, "saved": bool(saved)}


def propose_self_heal(
    db: Session,
    *,
    project_id: int,
    run_id: str,
    case_id: str,
    old_selector: str = "",
    packs_root: Path | None = None,
) -> dict[str, Any]:
    row = db.get(QaAgentRun, run_id)
    if row is None or row.project_id != int(project_id):
        _err("RUN_NOT_FOUND", "运行记录不存在", 404)
    pack, _ = _load_effective_pack(db, project_id, row.pack_slug, packs_root=packs_root)
    suite = pack.suites.get(row.suite_id)
    if suite is None:
        _err("SUITE_NOT_FOUND", f"未找到原套件 {row.suite_id}", 404)
    try:
        return propose_self_heal_selector(
            db,
            project_id,
            suite=suite,
            run_cases=row.cases_json or [],
            run_artifacts=row.artifacts_json or [],
            case_id=case_id,
            old_selector=old_selector,
        )
    except ValueError as exc:
        _err("SELF_HEAL_PROPOSE_FAILED", str(exc), 422)


def apply_self_heal(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    run_id: str,
    case_id: str,
    old_selector: str,
    new_selector: str = "",
    verify_run: bool = True,
    adopt: bool = False,
    runner: DeclarativeScenarioRunner | None = None,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    row = db.get(QaAgentRun, run_id)
    if row is None or row.project_id != int(project_id):
        _err("RUN_NOT_FOUND", "运行记录不存在", 404)
    pack, _ = _load_effective_pack(db, project_id, row.pack_slug, packs_root=packs_root)
    suite = pack.suites.get(row.suite_id)
    if suite is None:
        _err("SUITE_NOT_FOUND", f"未找到原套件 {row.suite_id}", 404)

    proposal: dict[str, Any] | None = None
    effective_old = old_selector
    effective_new = (new_selector or "").strip()
    if not effective_new:
        try:
            proposal = propose_self_heal_selector(
                db,
                project_id,
                suite=suite,
                run_cases=row.cases_json or [],
                run_artifacts=row.artifacts_json or [],
                case_id=case_id,
                old_selector=old_selector,
            )
            effective_old = proposal["old_selector"]
            effective_new = proposal["new_selector"]
        except ValueError as exc:
            _err("SELF_HEAL_PROPOSE_FAILED", str(exc), 422)

    try:
        patched_suite, patched_yaml, diff = patch_suite_locator(
            suite, case_id=case_id, old_selector=effective_old, new_selector=effective_new
        )
    except ValueError as exc:
        _err("SELF_HEAL_PATCH_FAILED", str(exc), 422)

    verification: dict[str, Any] | None = None
    if verify_run:
        verification = launch_suite_run(
            db,
            project_id=project_id,
            user_id=user_id,
            pack_slug=row.pack_slug,
            suite_id=patched_suite.suite_id,
            environment=row.environment,
            mode="self_heal_verify",
            inline_suite=patched_suite,
            runner=runner,
            packs_root=packs_root,
        )

    adopted = False
    if adopt:
        save_suite_to_pack(db, project_id, user_id, row.pack_slug, patched_yaml, packs_root=packs_root)
        adopted = True
    return {
        "proposal": proposal,
        "diff": diff,
        "patched_yaml": patched_yaml,
        "verification_run": verification,
        "adopted": adopted,
    }


def list_project_sources(
    db: Session,
    project_id: int,
    pack_slug: str | None = None,
    *,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    """Return real project ApiEndpoints, RequirementDocuments, and LanhuEvidenceJobs for UI checkboxes."""
    endpoints = load_project_endpoints_context(db, project_id, limit=50)
    if not endpoints and pack_slug:
        try:
            pack, _ = _load_effective_pack(db, project_id, pack_slug, packs_root=packs_root)
            endpoints = load_pack_openapi_operations(pack.pack_dir, pack.sources.openapi_files, limit=40)
        except Exception as exc:
            logger.info("Cannot load optional QA endpoint catalog (%s)", type(exc).__name__)
    reqs = [
        {
            "id": doc.id,
            "title": str(getattr(doc, "title", "") or getattr(doc, "filename", "") or f"需求 #{doc.id}"),
            "created_at": doc.created_at.isoformat() if getattr(doc, "created_at", None) else None,
        }
        for doc in db.scalars(
            select(RequirementDocument)
            .where(RequirementDocument.project_id == int(project_id))
            .order_by(RequirementDocument.id.desc())
            .limit(20)
        )
    ]
    lanhu_jobs = [
        {
            "id": job.id,
            "name": str(getattr(job, "name", "") or getattr(job, "source_url", "") or f"蓝湖任务 #{job.id}")[:120],
            "status": str(getattr(job, "status", "")),
        }
        for job in db.scalars(
            select(LanhuEvidenceJob)
            .where(LanhuEvidenceJob.project_id == int(project_id))
            .order_by(LanhuEvidenceJob.id.desc())
            .limit(20)
        )
    ]
    return {"endpoints": endpoints, "requirements": reqs, "lanhu_jobs": lanhu_jobs}


def export_run_markdown(db: Session, project_id: int, run_id: str) -> dict[str, Any]:
    """Generate a clean Markdown acceptance/release summary report (replaces legacy /release-bundles)."""
    run = get_run(db, project_id, run_id)
    lines = [
        f"# 验收与测试报告：{run['suite_name'] or run['suite_id']}",
        "",
        f"- **运行 ID**: `{run['id']}`",
        f"- **项目配置包**: `{run['pack_slug']}`（环境：`{run['environment']}`）",
        f"- **风险级别与自治状态**: `{run['risk_level']}` / `{run['approval_status']}`",
        f"- **最终结论**: **{run['outcome']}**（通过 {run['passed_cases']}/{run['total_cases']}，失败 {run['failed_cases']}，阻塞 {run['blocked_cases']}）",
        f"- **固化证据数**: {len(run['artifacts'])} 份（均含 SHA256 校验）",
        "",
        "## 用例执行明细",
        "",
        "| 用例 ID | 标题 | 类型 | 结果 | 耗时(ms) | 失败/阻塞原因 |",
        "|---|---|---|---|---:|---|",
    ]
    for c in run["cases"]:
        reason = "; ".join(c.get("reasons") or [])[:160].replace("|", "/")
        lines.append(f"| {c['case_id']} | {c['title']} | {c['kind']} | **{c['outcome']}** | {c.get('duration_ms', 0)} | {reason} |")
    lines.extend(report_lines(run))
    diag = run.get("diagnosis")
    if diag:
        lines.extend(
            [
                "",
                "## AI 多模态故障诊断",
                f"- **根因分类**: `{diag.get('root_cause_category')}`（严重度 `{diag.get('severity')}`）",
                f"- **摘要**: {diag.get('summary')}",
                f"- **视觉观察**: {', '.join(diag.get('visual_findings') or [])}",
            ]
        )
    return {"run_id": run_id, "filename": f"qa-report-{run['pack_slug']}-{run_id[:8]}.md", "markdown": "\n".join(lines)}


def _planned_suite(pack: ProjectPackConfig, plan: dict[str, Any]) -> SuiteSpec | None:
    ids = plan["selected_suite_ids"]
    review = plan.get("review") or []
    if plan["intent"] == "verify":
        return goal_suite(pack, ids, review)
    if not ids or plan["risk_level"] != "L0" or plan.get("explore_url"):
        return None
    if len(ids) == 1 and not plan.get("suite_steps") and not review and "matrix_scope" not in plan:
        return pack.suites[ids[0]]
    suites = [pack.suites[sid] for sid in ids]
    if len({suite.environment for suite in suites}) > 1 or any(suite.teardown_steps for suite in suites):
        return None
    steps: list[StepSpec] = []
    variables: dict[str, Any] = {}
    for suite in suites:
        if any(k in variables and variables[k] != v for k, v in suite.variables.items()):
            return None
        targets = (plan.get("suite_steps") or {}).get(suite.suite_id)
        selected = dependency_steps(suite, set(targets)) if targets else suite.steps
        if suite.suite_id == MATRIX_SUITE and "matrix_scope" in plan:
            selected = [scoped_matrix_step(pack, step, plan["matrix_scope"]) for step in selected]
        steps.extend(selected)
        variables.update(suite.variables)
    if len({s.id for s in steps}) != len(steps):
        return None
    steps.extend(StepSpec(id=f"REVIEW-{idx}", title=reason, kind="review") for idx, reason in enumerate(review, 1))
    return SuiteSpec(
        suite_id=ids[0] if len(ids) == 1 else "business-plan",
        name=" + ".join(
            matrix_name(plan["matrix_scope"]) if s.suite_id == MATRIX_SUITE and plan.get("matrix_scope") else s.name
            for s in suites
        )[:200], environment=suites[0].environment,
        category="generated", steps=steps, variables=variables,
    )


def nl_dispatch(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    pack_slug: str,
    instruction: str,
    execute: bool = False,
    plan_digest: str | None = None,
    human_confirmed: bool = False,
    async_mode: bool = False,
    client_target: str | None = None,
    runner: DeclarativeScenarioRunner | None = None,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    """Plan and optionally execute a one-sentence natural language QA Agent task."""
    pack, _ = _load_effective_pack(db, project_id, pack_slug, packs_root=packs_root)
    try:
        plan = plan_natural_language_task(db, project_id, pack, instruction=instruction)
    except ValueError as exc:
        _err("NL_PLAN_FAILED", str(exc), 422)

    plan["plan_digest"] = stable_digest({
        "project_id": project_id, "user_id": user_id, "pack": pack.slug, "instruction": instruction.strip(),
        "targets": plan.get("targets"), "review": plan.get("review"), "steps": plan.get("suite_steps"),
        "matrix_scope": plan.get("matrix_scope"),
        "explore_url": plan.get("explore_url"), "explore_max_pages": plan.get("explore_max_pages"),
        "templates": [
            evaluate_autonomy(pack, pack.suites[sid], extra_vars=plan.get("targets")).template_hash
            for sid in plan["selected_suite_ids"]
        ],
        "news_sites": _news_sites(pack) if "cross-end-sync" in plan["selected_suite_ids"] else [],
    })
    runs: list[dict[str, Any]] = []
    if execute:
        if plan_digest and plan_digest != plan["plan_digest"]:
            _err("PLAN_CHANGED", "目标或执行模板已改变，请重新查看计划", 409)
        if plan["requires_confirm"] and human_confirmed and not plan_digest:
            _err("PLAN_REQUIRED", "请先预览并确认同一份执行计划", 409)
        if plan["requires_confirm"] and not human_confirmed:
            return {"plan": plan, "executed": False, "requires_confirm": True, "runs": []}
        inline = _planned_suite(pack, plan)
        if inline is None and plan.get("review") and (plan["selected_suite_ids"] or plan.get("explore_url")):
            _err("PLAN_REVIEW_REQUIRED", "执行方式无法保留待核验条件，请将探索或写入任务独立执行", 422)
        for sid in ([inline.suite_id] if inline else plan["selected_suite_ids"]):
            merged_targets = dict(plan.get("targets") or {})
            if client_target:
                merged_targets["client_target"] = client_target
            runs.append(
                launch_suite_run(
                    db,
                    project_id=project_id,
                    user_id=user_id,
                    pack_slug=pack.slug,
                    suite_id=sid,
                    inline_suite=inline,
                    selected_plan=plan,
                    extra_vars=merged_targets or None,
                    human_confirmed=human_confirmed,
                    mode="nl_dispatch",
                    async_mode=async_mode,
                    runner=runner,
                    packs_root=packs_root,
                )
            )
        if plan.get("explore_url"):
            runs.append(
                launch_exploration(
                    db,
                    project_id=project_id,
                    user_id=user_id,
                    pack_slug=pack.slug,
                    start_url=plan["explore_url"],
                    max_pages=int(plan.get("explore_max_pages") or 5),
                    packs_root=packs_root,
                )
            )
    return {"plan": plan, "executed": execute and bool(runs), "requires_confirm": bool(plan["requires_confirm"] and not human_confirmed), "runs": runs}


def retest_failed_cases(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    run_id: str,
    runner: DeclarativeScenarioRunner | None = None,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    """Repeat failed read steps with dependencies, or the entire original business/cleanup scope."""
    orig = db.get(QaAgentRun, run_id)
    if orig is None or orig.project_id != int(project_id):
        _err("RUN_NOT_FOUND", "原执行记录不存在", 404)
    original = get_run(db, project_id, run_id)
    original_cases = original["cases"]
    failed_ids = [c["case_id"] for c in original_cases if c.get("outcome") in {"FAIL", "BLOCKED"}]
    if not failed_ids:
        _err("NO_FAILED_CASES", "原执行记录没有失败或阻塞项，无需复测", 422)

    pack, _ = _load_effective_pack(db, project_id, orig.pack_slug, packs_root=packs_root)
    orig_suite = pack.suites.get(orig.suite_id)
    goal_ids = (orig.summary_json or {}).get("goal_suites")
    planned = (orig.summary_json or {}).get("planned_scope")
    try:
        if goal_ids:
            orig_suite = goal_suite(pack, goal_ids, (orig.summary_json or {}).get("review") or [])
        elif planned:
            orig_suite = _planned_suite(pack, planned)
    except (KeyError, ValueError):
        _err("PLAN_CHANGED", "原核验目标或依赖已变化，请重新规划", 409)
    if orig_suite is None:
        _err("SUITE_NOT_FOUND", f"未找到套件 {orig.suite_id}", 404)

    # A multi-client conclusion needs fresh observations of every required goal.
    try:
        full_scope = bool(goal_ids or planned or orig.risk_level != "L0" or {"CLEANUP", "EXECUTION"}.intersection(failed_ids))
        subset_steps = orig_suite.steps if full_scope else dependency_steps(orig_suite, set(failed_ids))
    except ValueError:
        _err("PLAN_CHANGED", "原执行步骤或依赖已变化，请重新规划", 409)
    retest_suite = orig_suite.model_copy(
        update={
            "name": f"复测：{orig_suite.name}（{len(failed_ids)} 失败项）",
            "steps": subset_steps,
        }
    )
    new_run = launch_suite_run(
        db,
        project_id=project_id,
        user_id=user_id,
        pack_slug=orig.pack_slug,
        suite_id=orig.suite_id,
        environment=orig.environment,
        human_confirmed=False,
        mode="retest",
        inline_suite=retest_suite,
        selected_plan=planned,
        extra_vars=(orig.summary_json or {}).get("targets") if goal_ids or "EXECUTION" in failed_ids else None,
        runner=runner,
        packs_root=packs_root,
    )
    new_outcomes = {c["case_id"]: c["outcome"] for c in new_run["cases"]}
    if new_run["status"] == "COMPLETED" and new_run["outcome"] == "PASS":
        # Synthetic failure cases are absent on successful runs. Require fresh, matching cleanup evidence.
        if "EXECUTION" in failed_ids:
            new_outcomes["EXECUTION"] = "PASS"
        if "CLEANUP" in failed_ids and new_run["summary"].get("teardown_verified") is True:
            required = {s["lease_id"] for s in original["summary"].get("account_leases", [])}
            returned = {s["id"] for s in new_run["summary"].get("account_leases_released", []) if s.get("status") == "FREE"}
            if required == returned:
                new_outcomes["CLEANUP"] = "PASS"
    fixed = [cid for cid in failed_ids if new_outcomes.get(cid) == "PASS"]
    still_failing = [cid for cid in failed_ids if new_outcomes.get(cid) != "PASS"]
    newly_failed = [cid for cid, out in new_outcomes.items() if cid not in failed_ids and out != "PASS"]

    round_diff = {
        "retest_of": orig.id,
        "original_outcome": original["outcome"],
        "retest_outcome": new_run["outcome"],
        "targeted_failed_count": len(failed_ids),
        "fixed_cases": fixed,
        "still_failing": still_failing,
        "newly_failed": newly_failed,
    }
    row = db.get(QaAgentRun, new_run["id"])
    if row is not None:
        row.summary_json = {**(row.summary_json or {}), "retest_of": orig.id, "round_diff": round_diff}
        db.flush()
        new_run = _run_to_dict(row)
    return {"run": new_run, "round_diff": round_diff}


def mark_case_as_known_issue(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    run_id: str,
    case_id: str,
    reason: str,
    ttl_days: int = 14,
) -> dict[str, Any]:
    """Turn a known/expected failure directly into an active NoiseRule visible in /knowledge."""
    row = db.get(QaAgentRun, run_id)
    if row is None or row.project_id != int(project_id):
        _err("RUN_NOT_FOUND", "运行记录不存在", 404)
    case = next((c for c in (row.cases_json or []) if c.get("case_id") == case_id), None)
    if case is None:
        _err("CASE_NOT_FOUND", f"运行记录中未找到步骤 {case_id}", 404)
    clean_reason = (reason or "").strip()
    if len(clean_reason) < 3:
        _err("REASON_REQUIRED", "请填写已知问题原因说明（至少 3 字）", 422)

    now = datetime.now(UTC)
    pattern = f"{row.pack_slug}:{row.suite_id}:{case_id}"
    rule = NoiseRule(
        project_id=int(project_id),
        pattern=pattern[:250],
        action="suppress",
        scope="suite",
        detector_key=str(case.get("error_code") or case.get("kind") or "qa_agent"),
        error_class=str(case.get("error_code") or "KNOWN_ISSUE")[:75],
        evidence_refs_json=[f"qa_run:{run_id}:{case_id}"],
        valid_from=now,
        expires_at=now + timedelta(days=max(1, min(int(ttl_days), 90))),
        reason=clean_reason[:500],
        status="active",
        approved_by=user_id,
        approved_at=now,
        created_by=user_id,
    )
    db.add(rule)
    db.flush()
    audit_service.write_audit(db, user_id=user_id, username="", project_id=project_id, action="qa_agent.known_issue_marked", target=str(rule.id), detail=pattern)
    return {
        "id": rule.id,
        "pattern": rule.pattern,
        "reason": rule.reason,
        "status": rule.status,
        "expires_at": rule.expires_at.isoformat(),
    }


def trial_single_step(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    pack_slug: str,
    suite_id: str,
    step_id: str,
    runner: DeclarativeScenarioRunner | None = None,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    """Execute one single step from a suite (plus any resolve prerequisite) for fast debugging in /assets."""
    pack, _ = _load_effective_pack(db, project_id, pack_slug, packs_root=packs_root)
    suite = pack.suites.get(suite_id)
    if suite is None:
        _err("SUITE_NOT_FOUND", f"套件 {suite_id} 不存在", 404)
    target = next((s for s in suite.steps if s.id == step_id), None)
    if target is None:
        _err("STEP_NOT_FOUND", f"步骤 {step_id} 不存在", 404)

    steps = dependency_steps(suite, {target.id})
    mini_suite = suite.model_copy(
        update={
            "name": f"单步试跑：{suite.name} / {target.id}",
            "steps": steps,
            "teardown_steps": suite.teardown_steps if target.risk_level == "L1" else [],
        }
    )
    return launch_suite_run(
        db,
        project_id=project_id,
        user_id=user_id,
        pack_slug=pack.slug,
        suite_id=suite.suite_id,
        environment=suite.environment,
        human_confirmed=False,
        mode="step_trial",
        inline_suite=mini_suite,
        runner=runner,
        packs_root=packs_root,
    )


def _ensure_pack_row(db: Session, project_id: int, pack: ProjectPackConfig, row: QaAgentPack | None) -> QaAgentPack:
    if row is not None:
        return row
    row = QaAgentPack(
        project_id=int(project_id),
        slug=pack.slug,
        display_name=pack.display_name,
        pack_dir=pack.pack_dir,
        risk_policy_json=pack.risk_policy.model_dump(),
        config_override_json={},
        custom_suites_json=[],
        is_active=True,
    )
    db.add(row)
    db.flush()
    return row


def upsert_business_rule(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    pack_slug: str,
    rule_id: str,
    title: str,
    detail: str,
    packs_root: Path | None = None,
) -> list[dict[str, Any]]:
    pack, row = _load_effective_pack(db, project_id, pack_slug, packs_root=packs_root)
    row = _ensure_pack_row(db, project_id, pack, row)
    rules = [dict(r) for r in pack.sources.business_rules]
    rid = (rule_id or f"BR-{uuid.uuid4().hex[:6].upper()}").strip()
    rules = [r for r in rules if r.get("id") != rid]
    rules.append({"id": rid, "title": title.strip()[:120], "detail": detail.strip()[:800]})
    override = dict(row.config_override_json or {})
    sources_dict = pack.sources.model_dump()
    sources_dict["business_rules"] = rules
    override["sources"] = sources_dict
    row.config_override_json = override
    db.flush()
    audit_service.write_audit(db, user_id=user_id, username="", project_id=project_id, action="qa_agent.oracle_rule_saved", target=f"{pack_slug}:{rid}", detail=title[:80])
    return rules


def delete_business_rule(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    pack_slug: str,
    rule_id: str,
    packs_root: Path | None = None,
) -> list[dict[str, Any]]:
    pack, row = _load_effective_pack(db, project_id, pack_slug, packs_root=packs_root)
    row = _ensure_pack_row(db, project_id, pack, row)
    rules = [dict(r) for r in pack.sources.business_rules if r.get("id") != rule_id]
    override = dict(row.config_override_json or {})
    sources_dict = pack.sources.model_dump()
    sources_dict["business_rules"] = rules
    override["sources"] = sources_dict
    row.config_override_json = override
    db.flush()
    audit_service.write_audit(db, user_id=user_id, username="", project_id=project_id, action="qa_agent.oracle_rule_deleted", target=f"{pack_slug}:{rule_id}", detail="deleted")
    return rules


def update_pack_integrations(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    pack_slug: str,
    lanhu_project: str | None = None,
    notifications: dict[str, Any] | None = None,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    pack, row = _load_effective_pack(db, project_id, pack_slug, packs_root=packs_root)
    row = _ensure_pack_row(db, project_id, pack, row)
    override = dict(row.config_override_json or {})
    if lanhu_project is not None:
        sources_dict = pack.sources.model_dump()
        sources_dict["lanhu_project"] = lanhu_project.strip()[:200]
        override["sources"] = sources_dict
    if notifications is not None:
        override["notifications"] = {
            "enabled": bool(notifications.get("enabled", False)),
            "channel": str(notifications.get("channel") or "feishu")[:32],
            "webhook_url": str(notifications.get("webhook_url") or "").strip()[:400],
            "robot_code": str(notifications.get("robot_code") or "").strip()[:120],
            "user_ids": str(notifications.get("user_ids") or "").strip()[:400],
            "open_conversation_id": str(notifications.get("open_conversation_id") or "").strip()[:200],
            "notify_on_fail_only": bool(notifications.get("notify_on_fail_only", True)),
        }
    row.config_override_json = override
    db.flush()
    audit_service.write_audit(db, user_id=user_id, username="", project_id=project_id, action="qa_agent.integrations_updated", target=pack_slug, detail="lanhu/notifications")
    return get_pack(db, project_id, pack_slug, packs_root=packs_root)


def test_pack_notification(
    db: Session,
    *,
    project_id: int,
    pack_slug: str,
    client_factory: Any = None,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    pack, row = _load_effective_pack(db, project_id, pack_slug, packs_root=packs_root)
    notif_cfg = (row.config_override_json or {}).get("notifications") if row else None
    dummy_run = {
        "id": "notify-test",
        "suite_id": "connection-test",
        "suite_name": "通知通道连通性测试",
        "outcome": "PASS",
        "passed_cases": 1,
        "total_cases": 1,
        "failed_cases": 0,
        "blocked_cases": 0,
    }
    return notify_run_result(notif_cfg, pack_name=pack.display_name, run=dummy_run, force=True, client_factory=client_factory)


def sync_pack_lanhu_sources(
    db: Session,
    *,
    project_id: int,
    pack_slug: str,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    """Summarize linked Lanhu project & synced LanhuEvidenceJobs for /project-setup connector."""
    pack, _ = _load_effective_pack(db, project_id, pack_slug, packs_root=packs_root)
    jobs = [
        {
            "id": j.id,
            "name": str(getattr(j, "name", "") or getattr(j, "source_url", "") or f"蓝湖任务 #{j.id}")[:120],
            "status": str(getattr(j, "status", "")),
        }
        for j in db.scalars(
            select(LanhuEvidenceJob)
            .where(LanhuEvidenceJob.project_id == int(project_id))
            .order_by(LanhuEvidenceJob.id.desc())
            .limit(20)
        )
    ]
    return {
        "pack_slug": pack.slug,
        "lanhu_project": pack.sources.lanhu_project,
        "synced_job_count": len(jobs),
        "jobs": jobs,
    }


def launch_agent_task(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    pack_slug: str,
    instruction: str,
    environment: str = "test",
    async_mode: bool = True,
    client_target: str = "desktop_chromium",
    artifacts_root: Path | None = None,
    packs_root: Path | None = None,
    http_client_factory: Any = None,
    browser_visitor: Any = None,
) -> dict[str, Any]:
    """Launch a real ReAct Tool-Use QA Agent task answering free-form business verification requests."""
    clean_instr = (instruction or "").strip()
    if not clean_instr:
        _err("INSTRUCTION_REQUIRED", "请输入具体的业务核验或测试指令", 422)
    pack, pack_row = _load_effective_pack(db, project_id, pack_slug, packs_root=packs_root)
    if environment != "test" or environment not in pack.environments or pack.environments[environment].is_production:
        _err("ENVIRONMENT_NOT_ALLOWED", "自主核验仅支持已登记的测试环境", 422)
    from app.core.target_env import is_primary_pack

    if is_primary_pack(pack.slug) and outside_product(clean_instr):
        _err("UNRELATED_GOAL", "该请求未指向体育平台的核验目标，请明确业务对象", 422)
    try:
        scoped = _deterministic_nl_plan(pack, clean_instr)
        if scoped["intent"] == "verify" or scoped.get("suite_steps") or scoped.get("review"):
            inline = _planned_suite(pack, scoped)
            if inline is None and scoped.get("review"):
                _err("PLAN_REVIEW_REQUIRED", "。".join(scoped["review"]), 422)
            if inline:
                merged_targets = dict(scoped.get("targets") or {})
                if client_target and client_target != "desktop_chromium":
                    merged_targets["client_target"] = client_target
                return launch_suite_run(
                    db, project_id=project_id, user_id=user_id, pack_slug=pack_slug,
                    suite_id=inline.suite_id, inline_suite=inline, environment=environment,
                    selected_plan=scoped,
                    extra_vars=merged_targets or None, mode="nl_dispatch", async_mode=async_mode,
                    runner=DeclarativeScenarioRunner(artifacts_root=artifacts_root,
                                                     http_client_factory=http_client_factory, news_visitor=browser_visitor),
                    packs_root=packs_root,
                )
    except ValueError as exc:
        _err("NL_PLAN_FAILED", str(exc), 422)
    notif_cfg = (pack_row.config_override_json or {}).get("notifications") if pack_row else None
    run_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    suite_title = f"AI 自主核验：{clean_instr[:44]}"

    row = QaAgentRun(
        id=run_id,
        project_id=int(project_id),
        pack_slug=pack.slug,
        suite_id="react-agent",
        suite_name=suite_title,
        environment=environment,
        mode="react_agent",
        risk_level="L0",
        approval_status="AUTO_APPROVED",
        status="RUNNING",
        outcome="RUNNING",
        total_cases=0,
        passed_cases=0,
        failed_cases=0,
        blocked_cases=0,
        summary_json={"mode": "react_agent", "instruction": clean_instr, "client_target": client_target, "react_trace": []},
        cases_json=[],
        artifacts_json=[],
        progress_json={
            "percent": 5,
            "completed_steps": 0,
            "total_steps": 8,
            "current_step": "AI 正在理解业务指令并检索项目接口目录...",
            "react_trace": [],
        },
        created_by=user_id,
        started_at=now,
    )
    db.add(row)
    db.flush()

    def _notify_agent_run(current: QaAgentRun) -> None:
        try:
            receipt = notify_run_result(notif_cfg, pack_name=pack.display_name, run=_run_to_dict(current))
        except Exception as exc:
            receipt = {"sent": False, "skipped": False, "error": type(exc).__name__}
        current.summary_json = {**(current.summary_json or {}), "notification": receipt}

    def _run_in_bg() -> None:
        bg_db = SessionLocal()
        try:
            def _on_prog(prog: dict[str, Any]) -> None:
                cur = bg_db.get(QaAgentRun, run_id)
                if cur is not None:
                    cur.progress_json = prog
                    bg_db.commit()

            result = run_react_qa_session(
                bg_db,
                project_id,
                pack,
                run_id=run_id,
                instruction=clean_instr,
                user_id=user_id,
                packs_root=packs_root,
                environment=environment,
                client_target=client_target,
                artifacts_root=artifacts_root,
                http_client_factory=http_client_factory,
                browser_visitor=browser_visitor,
                on_progress=_on_prog,
            )
            cur = bg_db.get(QaAgentRun, run_id)
            if cur is not None:
                cur.status = "COMPLETED"
                cur.outcome = result.outcome
                cur.total_cases = result.total_cases
                cur.passed_cases = result.passed_cases
                cur.failed_cases = result.failed_cases
                cur.blocked_cases = result.blocked_cases
                cur.summary_json = result.summary
                cur.cases_json = result.cases
                cur.artifacts_json = result.artifacts
                cur.progress_json = {
                    "percent": 100,
                    "completed_steps": result.total_cases,
                    "total_steps": result.total_cases,
                    "current_step": f"已完成 ({result.outcome})",
                    "latest_screenshot_artifact_id": result.summary.get("latest_screenshot_artifact_id"),
                    "react_trace": result.summary.get("react_trace") or [],
                }
                cur.finished_at = datetime.now(UTC)
                _notify_agent_run(cur)
                bg_db.commit()
        except Exception as exc:
            if not bg_db.is_active:
                bg_db.rollback()
            cur = bg_db.get(QaAgentRun, run_id)
            if cur is not None:
                cur.status = "FAILED"
                cur.outcome = "BLOCKED"
                cur.summary_json = {
                    "mode": "react_agent",
                    "instruction": clean_instr,
                    "worker_error": type(exc).__name__,
                    "agent_summary": "执行中断，缺少本轮完整证据",
                    "agent_answer_markdown": "执行中断，请检查取证与账号回收状态。",
                }
                cur.progress_json = {"percent": 100, "current_step": "执行中断"}
                cur.finished_at = datetime.now(UTC)
                _notify_agent_run(cur)
                bg_db.commit()
        finally:
            bg_db.close()

    if async_mode:
        db.commit()
        t = threading.Thread(target=_run_in_bg, name=f"qa-react-{run_id[:8]}", daemon=True)
        t.start()
        return _run_to_dict(row)

    def _on_prog_sync(prog: dict[str, Any]) -> None:
        row.progress_json = prog
        db.flush()

    result = run_react_qa_session(
        db,
        project_id,
        pack,
        run_id=run_id,
        instruction=clean_instr,
        user_id=user_id,
        packs_root=packs_root,
        environment=environment,
        client_target=client_target,
        artifacts_root=artifacts_root,
        http_client_factory=http_client_factory,
        browser_visitor=browser_visitor,
        on_progress=_on_prog_sync,
    )
    row.status = "COMPLETED"
    row.outcome = result.outcome
    row.total_cases = result.total_cases
    row.passed_cases = result.passed_cases
    row.failed_cases = result.failed_cases
    row.blocked_cases = result.blocked_cases
    row.summary_json = result.summary
    row.cases_json = result.cases
    row.artifacts_json = result.artifacts
    row.progress_json = {
        "percent": 100,
        "completed_steps": result.total_cases,
        "total_steps": result.total_cases,
        "current_step": f"已完成 ({result.outcome})",
        "latest_screenshot_artifact_id": result.summary.get("latest_screenshot_artifact_id"),
        "react_trace": result.summary.get("react_trace") or [],
    }
    row.finished_at = datetime.now(UTC)
    db.flush()
    _notify_agent_run(row)
    db.flush()
    audit_service.write_audit(db, user_id=user_id, username="", project_id=project_id, action="qa_agent.react_task_completed", target=run_id, detail=clean_instr[:80])
    return _run_to_dict(row)


def plan_requirement_tests(
    db: Session,
    *,
    project_id: int,
    pack_slug: str,
    requirement_text: str,
    requirement_id: int | None = None,
    lanhu_job_id: int | None = None,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    """Stage 1 of V4.5 Two-Stage New Requirement Testing: generate reviewable Test Point Matrix."""
    clean_req = (requirement_text or "").strip()
    if not clean_req and requirement_id is None and lanhu_job_id is None:
        _err("REQUIREMENT_REQUIRED", "请输入新需求描述，或选择关联的需求文档 / 蓝湖任务", 422)
    pack, _ = _load_effective_pack(db, project_id, pack_slug, packs_root=packs_root)
    plan = plan_requirement_test_cases(
        db,
        project_id,
        pack,
        requirement_text=clean_req,
        requirement_id=requirement_id,
        lanhu_job_id=lanhu_job_id,
    )
    return {"pack_slug": pack.slug, "display_name": pack.display_name, **plan}


def crystallize_agent_run(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    run_id: str,
    suite_id: str = "",
    name: str = "",
    description: str = "",
    promote_to_pack: bool = True,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    """Compile a completed ReAct Agent run trace into a reusable YAML SuiteSpec & optionally promote to pack."""
    row = db.get(QaAgentRun, run_id)
    if row is None or row.project_id != int(project_id):
        _err("RUN_NOT_FOUND", "运行记录不存在", 404)
    pack, _ = _load_effective_pack(db, project_id, row.pack_slug, packs_root=packs_root)
    summary = row.summary_json or {}
    trace = list(summary.get("react_trace") or [])
    pre_yaml = str(summary.get("crystallized_yaml") or "").strip()

    eff_sid = (suite_id or f"agent-{row.id[:8]}").strip()
    eff_name = (name or row.suite_name or f"AI 固化回归：{row.id[:8]}").strip()
    eff_desc = (description or str(summary.get("instruction") or "由 ReAct Agent 实测链路固化沉淀")).strip()

    if pre_yaml and not suite_id and not name:
        try:
            spec = parse_suite_yaml(pre_yaml)
            yaml_text = pre_yaml
        except Exception:
            spec = None
            yaml_text = ""
    else:
        spec = None
        yaml_text = ""

    if spec is None:
        try:
            spec, yaml_text = crystallize_react_trace_to_yaml(
                pack,
                react_trace=trace,
                suite_id=eff_sid,
                name=eff_name,
                description=eff_desc,
                environment=row.environment or "test",
            )
        except ValueError as exc:
            _err("CRYSTALLIZE_FAILED", str(exc), 422)

    gen_row = QaAgentGeneratedCase(
        project_id=int(project_id),
        pack_slug=pack.slug,
        source_type="react_agent",
        source_ref=f"run:{row.id}",
        goal=eff_desc[:240],
        yaml_spec=yaml_text,
        parsed_spec_json=spec.model_dump(mode="json"),
        model_meta_json={"source": "react_agent_crystallize", "run_id": row.id, "steps": len(spec.steps)},
        status="PROMOTED" if promote_to_pack else "DRAFT",
        created_by=user_id,
    )
    saved_pack_suite: dict[str, Any] | None = None
    if promote_to_pack:
        saved_pack_suite = save_suite_to_pack(db, project_id, user_id, pack.slug, yaml_text, packs_root=packs_root)
        gen_row.promoted_suite_id = saved_pack_suite["suite_id"]
    db.add(gen_row)
    db.flush()
    audit_service.write_audit(
        db,
        user_id=user_id,
        username="",
        project_id=project_id,
        action="qa_agent.react_crystallized",
        target=spec.suite_id,
        detail=f"run={row.id} steps={len(spec.steps)}",
    )
    return {
        "compiled_case_id": gen_row.id,
        "suite_id": spec.suite_id,
        "name": spec.name,
        "step_count": len(spec.steps),
        "teardown_count": len(spec.teardown_steps),
        "risk_level": spec.risk_level,
        "yaml": yaml_text,
        "promoted": bool(saved_pack_suite),
    }


def get_pack_knowledge_overview(
    db: Session,
    *,
    project_id: int,
    pack_slug: str,
    packs_root: Path | None = None,
) -> dict[str, Any]:
    """Return structured API catalog counts, domain ontology docs, and learned memory for UI inspection."""
    pack, _ = _load_effective_pack(db, project_id, pack_slug, packs_root=packs_root)
    catalog = load_pack_api_catalog(pack)
    svc_counts: dict[str, int] = {}
    for ep in catalog:
        svc = str(ep.get("service") or "default")
        svc_counts[svc] = svc_counts.get(svc, 0) + 1

    knowledge_files: list[dict[str, Any]] = []
    if pack.pack_dir:
        kdir = Path(pack.pack_dir) / "knowledge"
        if kdir.is_dir():
            for md in sorted(kdir.glob("*.md")):
                txt = md.read_text(encoding="utf-8", errors="ignore")
                knowledge_files.append({"name": md.name, "size_chars": len(txt), "preview": txt[:1200]})

    return {
        "pack_slug": pack.slug,
        "display_name": pack.display_name,
        "api_catalog_total": len(catalog),
        "api_services": svc_counts,
        "business_rule_count": len(pack.sources.business_rules),
        "knowledge_files": knowledge_files,
    }


__all__ = [
    "account_pool",
    "scheduler",
]
