"""Single entry point for pack-bound verifications, shared by suite and NL dispatch."""

from __future__ import annotations

from typing import Any
from collections.abc import Callable

from app.qa_agent.schema import ProjectPackConfig, StepSpec
from app.qa_agent.verification.checks import Checks, Unavailable
from app.qa_agent.verification.events import check_event
from app.qa_agent.verification.news_browser import visit_news
from app.qa_agent.verification.news_check import HttpFactory, check_news
from app.qa_agent.verification.planning import stored_targets
from app.qa_agent.verification.sources import Evidence, Reader, configured_reader


def verify(
    pack: ProjectPackConfig,
    step: StepSpec,
    *,
    run_id: str,
    project_id: int,
    environment: str,
    params: dict[str, Any],
    auth: dict[str, str],
    factory: HttpFactory,
    visitor: Callable[..., dict[str, Any]] | None = None,
    reader: Reader | None = None,
    after_admin: Callable[[], None] | None = None,
) -> dict[str, Any]:
    flow = step.patrol_config.verification if step.patrol_config else ""
    checks = Checks(flow, step.oracle_ref, run_id)
    try:
        from app.core.target_env import is_primary_pack

        env = pack.environments.get(environment)
        if not is_primary_pack(pack.slug) or environment != "test" or not env or env.is_production:
            raise Unavailable("当前项目或环境未开放该只读核验")
        if params != stored_targets(params):
            raise Unavailable("仅可指定业务目标，请移除额外字段、原始凭据或自带证据")
        evidence = Evidence(
            run_id,
            project_id,
            pack.slug,
            environment,
            checks.started_ms,
            reader or configured_reader(project_id, pack.slug, environment),
        )
        if flow == "news_visibility" and step.auth_profile == "admin_test":
            check_news(
                checks,
                pack,
                env,
                params,
                auth,
                factory,
                visitor or visit_news,
                evidence,
                step.timeout_seconds,
                after_admin=after_admin,
                native_channels={
                    name: channel for name, channel in step.patrol_config.native_news_channels.items()
                } if step.patrol_config else {},
            )
        elif flow in {"chat_recall", "halftime_recovery"}:
            key = "chat_event_id" if flow == "chat_recall" else "ad_event_id"
            check_event(checks, evidence, {**params, "event_id": params.get(key, params.get("event_id"))})
        else:
            raise Unavailable("业务核验模板与角色不匹配")
    except Unavailable as exc:
        checks.add("前置证据", step.title, str(exc), None)
    except Exception as exc:
        checks.add("前置证据", step.title, f"取证失败（{type(exc).__name__}）", None)
    return checks.result()
