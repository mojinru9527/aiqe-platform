"""Unified AIQE Agent Engine (M1): Runtime, SSE Events, Real Executors & LLM-First Brain."""

from app.qa_agent.engine.cross_system import (
    resolve_system_base_url,
    run_cross_system_reconciliation,
)
from app.qa_agent.engine.events import (
    TERMINAL_EVENT_TYPES,
    AgentEvent,
    AgentEventType,
    RunEventBroker,
    event_broker,
)
from app.qa_agent.engine.executors import (
    build_default_executors,
    build_pack_v2_executor,
    build_react_runner,
    build_sandbox_runner,
    build_suite_runner,
)
from app.qa_agent.engine.flywheel import (
    derive_run_feedback_candidates,
    load_approved_selector_overrides,
    load_effective_knowledge_rules,
    record_run_flywheel_feedback,
)
from app.qa_agent.engine.llm_brain import (
    diagnose_root_cause_with_llm,
    generate_eval_cases_with_llm,
)
from app.qa_agent.engine.runtime import AgentRuntime, agent_runtime

__all__ = [
    "TERMINAL_EVENT_TYPES",
    "AgentEvent",
    "AgentEventType",
    "AgentRuntime",
    "RunEventBroker",
    "agent_runtime",
    "build_default_executors",
    "build_pack_v2_executor",
    "build_react_runner",
    "build_sandbox_runner",
    "build_suite_runner",
    "derive_run_feedback_candidates",
    "diagnose_root_cause_with_llm",
    "event_broker",
    "generate_eval_cases_with_llm",
    "load_approved_selector_overrides",
    "load_effective_knowledge_rules",
    "record_run_flywheel_feedback",
    "resolve_system_base_url",
    "run_cross_system_reconciliation",
]
