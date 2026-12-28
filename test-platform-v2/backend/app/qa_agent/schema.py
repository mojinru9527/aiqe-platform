"""Declarative QA Agent schemas: Project Pack, Risk Policy, Scenarios, and Patrols."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, PrivateAttr, model_validator

RiskLevel = Literal["L0", "L1", "L2"]
ProdWriteMode = Literal["STRICT_READONLY", "CONTROLLED_CANARY"]
StepKind = Literal[
    "business_check",
    "resolve",
    "http",
    "browser",
    "admin_menu_patrol",
    "matrix_patrol",
    "ads_compliance",
    "cross_end_check",
    "review",
]
AssertionKind = Literal[
    "business_check",
    "status_in",
    "json_path_eq",
    "json_path_exists",
    "json_path_not_empty",
    "json_path_in",
    "body_not_truncated",
    "latency_ms_lte",
    "regex_match",
    "selector_visible",
    "text_contains",
    "no_console_errors",
    "no_http_errors",
    "url_origin_allowed",
    "rtl_direction",
    "no_element_occlusion",
    "no_popup_domains",
    "assets_reachable",
]


class RiskPolicyConfig(BaseModel):
    """L0/L1/L2 risk-tiered autonomy policy."""

    l0_auto_run: bool = True
    l1_require_template_approval: bool = True
    l1_require_teardown: bool = True
    l2_require_human_confirm: bool = True
    forbid_prod_writes: bool = True
    prod_write_mode: ProdWriteMode = "STRICT_READONLY"


class TargetBoundaryConfig(BaseModel):
    """Project-level security boundary replacing repetitive manual approvals for L0."""

    allowed_origins: list[str] = Field(default_factory=list)
    prod_origins: list[str] = Field(default_factory=list)
    denied_paths: list[str] = Field(
        default_factory=lambda: [
            "/pay",
            "/payment",
            "/recharge",
            "/withdraw",
            "/refund",
            "/transfer",
            "/delete",
            "/drop",
        ]
    )
    allowed_read_post_paths: list[str] = Field(default_factory=list)
    public_article_state: bool = False
    admin_read_menu_paths: list[str] = Field(default_factory=list)
    allow_private_cidrs: list[str] = Field(default_factory=list)
    max_response_bytes: int = Field(default=4 * 1024 * 1024, ge=65536, le=16 * 1024 * 1024)
    default_headers: dict[str, str] = Field(default_factory=dict)


class EnvironmentProfile(BaseModel):
    name: str
    is_production: bool = False
    prod_write_mode: ProdWriteMode = "STRICT_READONLY"
    web_url: str = ""
    api_url: str = ""
    api_probe_path: str = ""
    api_pin_digest: str = ""
    admin_url: str = ""
    swagger_url: str = ""
    extra_urls: dict[str, str] = Field(default_factory=dict)


class AuthProfile(BaseModel):
    _encrypted_secrets: dict[str, str] = PrivateAttr(default_factory=dict)
    name: str
    environments: list[str] = Field(default_factory=lambda: ["test"])
    kind: Literal["anonymous_http", "http_login", "browser_login", "cookie_state", "bearer"] = "anonymous_http"
    bound_origin: str = ""
    login_url: str = ""
    logout_url: str = ""
    verify_url: str = ""
    verify_method: Literal["GET", "POST"] = "GET"
    verify_params: dict[str, str] = Field(default_factory=dict)
    verify_records_path: str = ""
    verify_invalid_token_status: int | None = Field(default=None, strict=True, ge=1000)
    referer: str = ""
    method: str = "POST"
    secret_ref: str = ""
    owned_session_ref: str = ""
    headers: dict[str, str] = Field(default_factory=dict)
    payload_template: dict[str, Any] = Field(default_factory=dict)
    login_params: dict[str, str] = Field(default_factory=dict)
    user_id_path: str = ""
    token_path: str = ""
    token_header: str = "Authorization"
    token_prefix: str = ""
    cleanup_required: bool = False
    canary_owned: bool = False


class ResolverSpec(BaseModel):
    name: str
    kind: Literal["http_list_pick", "static"] = "http_list_pick"
    url: str = ""
    method: str = "GET"
    params: dict[str, Any] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    items_path: str = "data"
    nested_list_key: str = ""
    filters: dict[str, Any] = Field(default_factory=dict)
    bind_fields: dict[str, str] = Field(default_factory=dict)
    date_param: str = ""
    date_format: str = "%Y%m%d"
    timezone: str = "Asia/Shanghai"
    midnight_fallback_days: int = 1
    static_values: dict[str, Any] = Field(default_factory=dict)


class SourceConfig(BaseModel):
    openapi_files: list[str] = Field(default_factory=list)
    swagger_urls: list[str] = Field(default_factory=list)
    lanhu_project: str = ""
    knowledge_docs: list[str] = Field(default_factory=list)
    business_rules: list[dict[str, Any]] = Field(default_factory=list)
    api_catalog: list[dict[str, Any]] = Field(default_factory=list)
    documents: list[dict[str, Any]] = Field(default_factory=list)


class AssertionSpec(BaseModel):
    kind: AssertionKind
    path: str = ""
    expected: Any = None
    message: str = ""
    oracle_ref: str = ""


class AdminMenuItem(BaseModel):
    domain_id: str
    domain_name: str
    menu_name: str
    path: str = ""
    api_probe: str = ""
    api_method: str = "GET"
    api_body: dict[str, Any] | None = None
    expected_selector: str = ""


class MatrixSiteItem(BaseModel):
    node: str
    site_key: str
    test_url: str
    prod_url: str = ""
    default_locale: str = "en"
    locales: list[str] = Field(default_factory=lambda: ["en"])
    news_path: str = ""
    news_locale: str = "en"
    news_sports: list[Literal["football", "basketball"]] = Field(default_factory=list)


class NativeNewsChannel(BaseModel):
    """A native build has its own publishing node, independent of the chosen websites."""

    node: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    news_locale: str
    news_sports: list[Literal["football", "basketball"]] = Field(min_length=1, max_length=2)


class PatrolConfig(BaseModel):
    """Configuration payload for batch patrol step kinds."""

    # admin_menu_patrol
    admin_base_url: str = ""
    nav_api_url: str = ""
    menus: list[AdminMenuItem] = Field(default_factory=list)
    max_menus: int = Field(default=100, ge=1, le=200)
    # matrix_patrol
    sites: list[MatrixSiteItem] = Field(default_factory=list)
    rtl_locales: list[str] = Field(default_factory=lambda: ["ar"])
    check_undefined_iframe: bool = True
    follow_locale_redirects: bool = False
    check_browser_sample: bool = False
    # ads_compliance
    ads_api_url: str = ""
    ads_api_method: str = "POST"
    ads_api_body: dict[str, Any] = Field(default_factory=dict)
    ads_device_header: Literal["deviceId", ""] = ""
    ads_asset_origins: list[str] = Field(default_factory=list)
    page_urls: list[str] = Field(default_factory=list)
    forbidden_domains: list[str] = Field(default_factory=list)
    critical_selectors: list[str] = Field(default_factory=list)
    check_asset_urls: bool = True
    # cross_end_check
    entity_type: str = ""
    verification: Literal["news_visibility", "chat_recall", "halftime_recovery", ""] = ""
    native_news_channels: dict[Literal["android", "ios"], NativeNewsChannel] = Field(default_factory=dict)
    sources: dict[str, dict[str, str]] = Field(default_factory=dict)
    field_mappings: list[dict[str, str]] = Field(default_factory=list)


class RestoreProbe(BaseModel):
    """Independent read of a collection before mutation and after compensation."""

    mutation: str
    key: str
    created: bool = False
    url: str
    method: Literal["GET", "POST"] = "GET"
    params: dict[str, str] = Field(default_factory=dict)
    path: str = "data"
    id_path: str = ""
    total_path: str = ""


class StepSpec(BaseModel):
    id: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=200)
    kind: StepKind
    platform: Literal["api", "web", "admin", "cross_end"] = "api"
    risk_level: RiskLevel = "L0"
    auth_profile: str = ""
    resolver_name: str = ""
    url: str = ""
    method: str = "GET"
    headers: dict[str, str] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    json_body: dict[str, Any] | None = None
    extract: dict[str, str] = Field(default_factory=dict)
    assertions: list[AssertionSpec] = Field(default_factory=list)
    viewport: dict[str, int] | None = None
    wait_selector: str = ""
    actions: list[dict[str, Any]] = Field(default_factory=list)
    patrol_config: PatrolConfig | None = None
    teardown: dict[str, Any] | None = None
    restore: RestoreProbe | None = None
    expect_rejection: bool = False
    oracle_ref: str = ""
    timeout_seconds: int = Field(default=30, ge=3, le=300)
    continue_on_fail: bool = True
    depends_on: list[str] = Field(default_factory=list)
    goals: list[str] = Field(default_factory=list)


class SuiteSpec(BaseModel):
    suite_id: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    category: Literal["smoke", "patrol", "regression", "ads", "i18n", "cross_end", "generated"] = "smoke"
    risk_level: RiskLevel = "L0"
    environment: str = "test"
    tags: list[str] = Field(default_factory=list)
    variables: dict[str, Any] = Field(default_factory=dict)
    steps: list[StepSpec] = Field(min_length=1)
    teardown_steps: list[StepSpec] = Field(default_factory=list)
    business_plan: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _validate_unique_step_ids(self) -> SuiteSpec:
        has_business = any(s.kind == "business_check" for s in self.steps + self.teardown_steps)
        if (bool(self.business_plan) != has_business or (has_business and (
                len(self.steps) != 1 or self.teardown_steps or self.variables or self.steps[0].actions
                or self.steps[0].kind != "business_check" or self.risk_level != "L0"))):
            raise ValueError("业务套件必须由单个不可拆分的只读检查计划组成")
        ids = [s.id for s in self.steps]
        if len(ids) != len(set(ids)):
            raise ValueError("Suite step ids must be unique")
        if {"CLEANUP", "EXECUTION"}.intersection(ids):
            raise ValueError("CLEANUP and EXECUTION are reserved for runner diagnostics")
        seen: set[str] = set()
        for step in self.steps:
            if not seen.issuperset(step.depends_on):
                raise ValueError(f"{step.id} depends on a missing or later step")
            seen.add(step.id)
        bindings = [s.restore.mutation for s in self.teardown_steps if s.restore]
        if not seen.issuperset(bindings) or len(bindings) != len(set(bindings)):
            raise ValueError("Each recovery probe must bind to one existing mutation")
        return self


PrimitiveKind = Literal[
    "navigate",
    "interact",
    "http_call",
    "multi_actor_race",
    "fault_inject",
    "mobile_probe",
    "audit_images",
    "audit_notifications",
    "audit_accessibility",
    "audit_translation",
    "audit_isolation",
    "verify_teardown",
]
FaultModeKind = Literal["page_offline", "ws_rate_limit", "http_error", "ticket_abort"]
OracleCategory = Literal[
    "isolation",
    "translation",
    "consistency",
    "accessibility",
    "media",
    "notification",
    "contract",
]


class UiControlSpec(BaseModel):
    """Logical UI control binding so platform primitives never hardcode business selectors."""

    selector: str = Field(min_length=1, max_length=400)
    fallbacks: list[str] = Field(default_factory=list)
    role: str = ""
    label_pattern: str = ""
    frame_ref: str = ""


class UiPageSpec(BaseModel):
    """Logical page map declared inside a Project Pack (`ui_map.yaml`)."""

    page_id: str = Field(min_length=1, max_length=80)
    url_key: str = "web_url"
    route: str = "/"
    ready_selector: str = ""
    iframe_selector: str = ""
    controls: dict[str, UiControlSpec] = Field(default_factory=dict)


class ActorSpec(BaseModel):
    """Logical test actor declared in `actors.yaml` (references auth_profile/secret handles only)."""

    actor_id: str = Field(min_length=1, max_length=64)
    role: Literal["anonymous", "member", "staff", "admin", "operator"] = "anonymous"
    auth_profile: str = ""
    client_targets: list[str] = Field(default_factory=lambda: ["desktop_chromium"])
    isolated_context: bool = True
    clean_draft_required: bool = False
    clean_fallback_secret_ref: str = ""
    canary_owned: bool = False


class OracleRuleSpec(BaseModel):
    """Declarative machine-checkable business oracle in `oracles.yaml`."""

    oracle_id: str = Field(min_length=1, max_length=80)
    category: OracleCategory = "contract"
    severity: Literal["P0", "P1", "P2"] = "P1"
    fail_closed: bool = True
    checks: list[str] = Field(min_length=1)
    expected_behavior: str = Field(min_length=1, max_length=600)
    requires_human_adjudication: bool = False
    parameters: dict[str, Any] = Field(default_factory=dict)


class ScenarioActionSpec(BaseModel):
    """One primitive step in a Pack v2 multi-actor / cross-end declarative scenario."""

    id: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=200)
    primitive: PrimitiveKind
    actor: str = ""
    page_ref: str = ""
    control_ref: str = ""
    client_target: str = ""
    fault_mode: FaultModeKind | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    oracle_refs: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    timeout_seconds: int = Field(default=30, ge=3, le=300)


class ScenarioSpec(BaseModel):
    """Pack v2 multi-actor / cross-end / fault-injected scenario (`scenarios/*.yaml`)."""

    scenario_id: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    risk_level: RiskLevel = "L0"
    environment: str = "test"
    actors: list[str] = Field(default_factory=list)
    target_clients: list[str] = Field(default_factory=lambda: ["desktop_chromium"])
    oracle_refs: list[str] = Field(default_factory=list)
    fault_modes: list[FaultModeKind] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    steps: list[ScenarioActionSpec] = Field(min_length=1)
    teardown_steps: list[ScenarioActionSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_scenario_integrity(self) -> ScenarioSpec:
        ids = [s.id for s in self.steps]
        if len(ids) != len(set(ids)):
            raise ValueError("Scenario step ids must be unique")
        seen: set[str] = set()
        declared_actors = set(self.actors)
        for step in self.steps:
            if not seen.issuperset(step.depends_on):
                raise ValueError(f"Scenario step {step.id} depends on a missing or later step")
            if step.actor and declared_actors and step.actor not in declared_actors:
                raise ValueError(f"Scenario step {step.id} references undeclared actor {step.actor!r}")
            if step.primitive == "fault_inject" and not step.fault_mode:
                raise ValueError(f"Scenario step {step.id} uses fault_inject without fault_mode")
            if step.fault_mode and self.fault_modes and step.fault_mode not in self.fault_modes:
                raise ValueError(f"Scenario step {step.id} fault_mode {step.fault_mode!r} not in scenario fault_modes")
            seen.add(step.id)
        if self.fault_modes and self.risk_level == "L0":
            raise ValueError("Scenarios with fault_modes must declare risk_level L1 or L2")
        return self


class PackProbeSpec(BaseModel):
    """AST-audited custom Python probe registered inside a Project Pack (`probes/*.py`)."""

    probe_id: str = Field(min_length=1, max_length=80)
    title: str = ""
    description: str = ""
    path: str = ""
    code: str = ""
    risk_level: RiskLevel = "L0"
    timeout_seconds: int = Field(default=30, ge=3, le=120)
    tags: list[str] = Field(default_factory=list)


class CrossSystemQuerySpec(BaseModel):
    """Single system/role read-only query inside a multi-system reconciliation check."""

    system_key: str = Field(min_length=1, max_length=64)
    label: str = ""
    role: str = ""
    method: Literal["GET", "POST"] = "GET"
    path: str = "/"
    params: dict[str, Any] = Field(default_factory=dict)
    json_body: dict[str, Any] | None = None
    extract_path: str = ""
    expected_value: Any = None


class CrossSystemCheckSpec(BaseModel):
    """Declarative multi-role cross-system data reconciliation template (`cross_checks.yaml`)."""

    check_id: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    environment: str = "test"
    compare_mode: Literal["all_equal", "match_expected"] = "match_expected"
    sources: list[CrossSystemQuerySpec] = Field(min_length=2)
    tags: list[str] = Field(default_factory=list)


class ProjectPackConfig(BaseModel):
    slug: str = Field(min_length=1, max_length=80)
    display_name: str = Field(min_length=1, max_length=160)
    description: str = ""
    pack_version: Literal["v1", "v2"] = "v1"
    platforms: list[str] = Field(default_factory=lambda: ["api", "web", "admin"])
    environments: dict[str, EnvironmentProfile] = Field(default_factory=dict)
    target_boundary: TargetBoundaryConfig = Field(default_factory=TargetBoundaryConfig)
    risk_policy: RiskPolicyConfig = Field(default_factory=RiskPolicyConfig)
    auth_profiles: dict[str, AuthProfile] = Field(default_factory=dict)
    resolvers: dict[str, ResolverSpec] = Field(default_factory=dict)
    sources: SourceConfig = Field(default_factory=SourceConfig)
    suites: dict[str, SuiteSpec] = Field(default_factory=dict)
    ui_map: dict[str, UiPageSpec] = Field(default_factory=dict)
    actors: dict[str, ActorSpec] = Field(default_factory=dict)
    oracles: dict[str, OracleRuleSpec] = Field(default_factory=dict)
    scenarios: dict[str, ScenarioSpec] = Field(default_factory=dict)
    custom_probes: dict[str, PackProbeSpec] = Field(default_factory=dict)
    cross_checks: dict[str, CrossSystemCheckSpec] = Field(default_factory=dict)
    pack_dir: str = ""

    @model_validator(mode="after")
    def _validate_pack_v2_references(self) -> ProjectPackConfig:
        if self.auth_profiles:
            for actor in self.actors.values():
                if actor.auth_profile and actor.auth_profile not in self.auth_profiles:
                    raise ValueError(
                        f"Actor {actor.actor_id} references unknown auth_profile {actor.auth_profile!r}"
                    )
        for sc in self.scenarios.values():
            for aid in sc.actors:
                if aid not in self.actors:
                    raise ValueError(f"Scenario {sc.scenario_id} references unknown actor {aid!r}")
            for oid in sc.oracle_refs:
                if oid not in self.oracles:
                    raise ValueError(f"Scenario {sc.scenario_id} references unknown oracle {oid!r}")
            for step in (*sc.steps, *sc.teardown_steps):
                if step.page_ref and step.page_ref not in self.ui_map:
                    raise ValueError(
                        f"Scenario {sc.scenario_id}/{step.id} references unknown ui_map page {step.page_ref!r}"
                    )
                if step.control_ref:
                    if not step.page_ref:
                        raise ValueError(
                            f"Scenario {sc.scenario_id}/{step.id} sets control_ref without page_ref"
                        )
                    if step.control_ref not in self.ui_map[step.page_ref].controls:
                        raise ValueError(
                            f"Scenario {sc.scenario_id}/{step.id} references unknown control "
                            f"{step.page_ref}.{step.control_ref}"
                        )
                for oid in step.oracle_refs:
                    if oid not in self.oracles:
                        raise ValueError(
                            f"Scenario {sc.scenario_id}/{step.id} references unknown oracle {oid!r}"
                        )
        return self

    def resolve_ui_control(self, page_id: str, control_id: str) -> UiControlSpec:
        page = self.ui_map.get(page_id)
        if page is None:
            raise KeyError(f"Unknown ui_map page: {page_id}")
        control = page.controls.get(control_id)
        if control is None:
            raise KeyError(f"Unknown ui_map control: {page_id}.{control_id}")
        return control
