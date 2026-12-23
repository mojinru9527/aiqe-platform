"""Generic, project-agnostic AIQE QA Agent execution & evidence primitives."""

from app.qa_agent.primitives.evidence_auditors import (
    audit_accessibility_phases,
    audit_notification_channel,
    audit_review_bundle_separation,
    audit_translation_correspondence,
    audit_visible_media,
    verify_batch_scope,
)
from app.qa_agent.primitives.executor import PackV2ScenarioExecutor
from app.qa_agent.primitives.fault_injection import validate_fault_receipt
from app.qa_agent.primitives.mobile_native import evaluate_mobile_keyboard_and_lifecycle
from app.qa_agent.primitives.multi_actor import (
    run_concurrent_race,
    verify_account_isolation,
    verify_race_digest,
)

__all__ = [
    "PackV2ScenarioExecutor",
    "audit_accessibility_phases",
    "audit_notification_channel",
    "audit_review_bundle_separation",
    "audit_translation_correspondence",
    "audit_visible_media",
    "evaluate_mobile_keyboard_and_lifecycle",
    "run_concurrent_race",
    "validate_fault_receipt",
    "verify_account_isolation",
    "verify_batch_scope",
    "verify_race_digest",
]
