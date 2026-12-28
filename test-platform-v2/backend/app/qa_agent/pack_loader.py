"""Project Pack loader, YAML parser, secret-safe interpolation, and persistence helpers."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

import yaml

from app.qa_agent.schema import (
    ActorSpec,
    AuthProfile,
    CrossSystemCheckSpec,
    EnvironmentProfile,
    OracleRuleSpec,
    PackProbeSpec,
    ProjectPackConfig,
    ResolverSpec,
    RiskPolicyConfig,
    ScenarioSpec,
    SourceConfig,
    SuiteSpec,
    TargetBoundaryConfig,
    UiControlSpec,
    UiPageSpec,
)

_VAR_PATTERN = re.compile(r"\$\{([A-Za-z0-9_.:-]+)\}")
_RAW_SECRET_HINT_RE = re.compile(
    r"(?:ghp_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]+PRIVATE KEY-----)"
)


def repo_packs_root() -> Path:
    """Resolve the repository-level public `packs/` directory."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "packs"
        if candidate.is_dir():
            return candidate
    return here.parents[4] / "packs"


def default_packs_root() -> Path:
    """Resolve the primary `packs/` directory (honoring `QA_AGENT_PACKS_DIR` when set)."""
    env_override = os.environ.get("QA_AGENT_PACKS_DIR", "").strip()
    if env_override:
        first = env_override.split(os.pathsep)[0].strip()
        if first:
            return Path(first)
    return repo_packs_root()


def configured_packs_roots() -> list[Path]:
    """Return ordered pack search roots: public repo packs, gitignored `packs/local`, and `QA_AGENT_PACKS_DIR`."""
    roots: list[Path] = []
    public_root = repo_packs_root()
    if public_root.is_dir():
        roots.append(public_root)
    local_private = public_root / "local"
    if local_private.is_dir():
        roots.append(local_private)
    env_override = os.environ.get("QA_AGENT_PACKS_DIR", "").strip()
    if env_override:
        for raw in env_override.split(os.pathsep):
            candidate = Path(raw.strip()) if raw.strip() else None
            if candidate and candidate.is_dir() and candidate not in roots:
                roots.append(candidate)
    return roots


def stable_digest(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _load_yaml_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"YAML file must contain a mapping: {path}")
    return data


def load_pack_from_dir(pack_dir: Path) -> ProjectPackConfig:
    """Load one standardized Project Pack directory into a validated ProjectPackConfig."""
    project_raw = _load_yaml_file(pack_dir / "project.yaml")
    if not project_raw:
        raise FileNotFoundError(f"Missing project.yaml in {pack_dir}")

    auth_raw = _load_yaml_file(pack_dir / "auth.yaml")
    resolvers_raw = _load_yaml_file(pack_dir / "resolvers.yaml")
    sources_raw = _load_yaml_file(pack_dir / "sources.yaml")

    environments: dict[str, EnvironmentProfile] = {}
    for env_key, env_val in (project_raw.get("environments") or {}).items():
        if isinstance(env_val, dict):
            environments[env_key] = EnvironmentProfile(**{"name": env_key, **env_val})

    auth_profiles: dict[str, AuthProfile] = {}
    for key, val in (auth_raw.get("profiles") or auth_raw or {}).items():
        if isinstance(val, dict):
            auth_profiles[key] = AuthProfile(name=key, **val)

    resolvers: dict[str, ResolverSpec] = {}
    for key, val in (resolvers_raw.get("resolvers") or resolvers_raw or {}).items():
        if isinstance(val, dict):
            resolvers[key] = ResolverSpec(name=key, **val)

    suites: dict[str, SuiteSpec] = {}
    suites_dir = pack_dir / "suites"
    if suites_dir.is_dir():
        for suite_file in sorted(list(suites_dir.glob("*.yaml")) + list(suites_dir.glob("*.yml"))):
            suite_raw = _load_yaml_file(suite_file)
            if not suite_raw:
                continue
            suite_raw.setdefault("suite_id", suite_file.stem)
            suite = SuiteSpec.model_validate(suite_raw)
            suites[suite.suite_id] = suite

    ui_map_raw = _load_yaml_file(pack_dir / "ui_map.yaml")
    ui_map: dict[str, UiPageSpec] = {}
    for page_id, page_val in (ui_map_raw.get("pages") or ui_map_raw or {}).items():
        if not isinstance(page_val, dict):
            continue
        controls: dict[str, UiControlSpec] = {}
        for ctrl_id, ctrl_val in (page_val.get("controls") or {}).items():
            if isinstance(ctrl_val, str):
                controls[ctrl_id] = UiControlSpec(selector=ctrl_val)
            elif isinstance(ctrl_val, dict):
                controls[ctrl_id] = UiControlSpec.model_validate(ctrl_val)
        ui_map[page_id] = UiPageSpec(
            page_id=str(page_val.get("page_id") or page_id),
            url_key=str(page_val.get("url_key") or "web_url"),
            route=str(page_val.get("route") or "/"),
            ready_selector=str(page_val.get("ready_selector") or ""),
            iframe_selector=str(page_val.get("iframe_selector") or ""),
            controls=controls,
        )

    actors_raw = _load_yaml_file(pack_dir / "actors.yaml")
    actors: dict[str, ActorSpec] = {}
    for actor_id, actor_val in (actors_raw.get("actors") or actors_raw or {}).items():
        if isinstance(actor_val, dict):
            actors[actor_id] = ActorSpec.model_validate({"actor_id": actor_id, **actor_val})

    oracles_raw = _load_yaml_file(pack_dir / "oracles.yaml")
    oracles: dict[str, OracleRuleSpec] = {}
    for oracle_id, oracle_val in (oracles_raw.get("oracles") or oracles_raw or {}).items():
        if isinstance(oracle_val, dict):
            oracles[oracle_id] = OracleRuleSpec.model_validate({"oracle_id": oracle_id, **oracle_val})

    scenarios: dict[str, ScenarioSpec] = {}
    scenarios_dir = pack_dir / "scenarios"
    if scenarios_dir.is_dir():
        for sc_file in sorted(list(scenarios_dir.glob("*.yaml")) + list(scenarios_dir.glob("*.yml"))):
            sc_raw = _load_yaml_file(sc_file)
            if not sc_raw:
                continue
            sc_raw.setdefault("scenario_id", sc_file.stem)
            sc = ScenarioSpec.model_validate(sc_raw)
            scenarios[sc.scenario_id] = sc

    has_v2 = bool(ui_map or actors or oracles or scenarios or project_raw.get("pack_version") == "v2")
    custom_probes: dict[str, PackProbeSpec] = {}
    probes_dir = pack_dir / "probes"
    if probes_dir.is_dir():
        import ast as _ast

        for py_file in sorted(probes_dir.glob("*.py")):
            if py_file.name.startswith("_"):
                continue
            code_text = py_file.read_text(encoding="utf-8", errors="ignore")[:32768]
            title = py_file.stem
            try:
                doc = _ast.get_docstring(_ast.parse(code_text))
                if doc:
                    title = doc.strip().splitlines()[0][:120]
            except SyntaxError:
                continue  # Do not advertise an invalid probe as executable.
            custom_probes[py_file.stem] = PackProbeSpec(
                probe_id=py_file.stem,
                title=title,
                path=str(py_file),
                code=code_text,
            )

    cross_checks_raw = _load_yaml_file(pack_dir / "cross_checks.yaml")
    cross_checks: dict[str, CrossSystemCheckSpec] = {}
    for chk_id, chk_val in (cross_checks_raw.get("checks") or cross_checks_raw or {}).items():
        if isinstance(chk_val, dict):
            cross_checks[chk_id] = CrossSystemCheckSpec.model_validate({"check_id": chk_id, **chk_val})

    pack = ProjectPackConfig(
        slug=str(project_raw.get("slug") or pack_dir.name),
        display_name=str(project_raw.get("display_name") or pack_dir.name),
        description=str(project_raw.get("description") or ""),
        pack_version="v2" if has_v2 else "v1",
        platforms=list(project_raw.get("platforms") or ["api", "web", "admin"]),
        environments=environments,
        target_boundary=TargetBoundaryConfig.model_validate(project_raw.get("target_boundary") or {}),
        risk_policy=RiskPolicyConfig.model_validate(project_raw.get("risk_policy") or {}),
        auth_profiles=auth_profiles,
        resolvers=resolvers,
        sources=SourceConfig.model_validate(sources_raw or {}),
        suites=suites,
        ui_map=ui_map,
        actors=actors,
        oracles=oracles,
        scenarios=scenarios,
        custom_probes=custom_probes,
        cross_checks=cross_checks,
        pack_dir=str(pack_dir),
    )
    violations = validate_pack_security(pack)
    if violations:
        raise ValueError("Pack security validation failed: " + "; ".join(violations))
    return pack


def validate_pack_security(pack: ProjectPackConfig) -> list[str]:
    """Fail-closed check ensuring Pack v1/v2 manifests contain no raw credentials or prod write scenarios."""
    violations: list[str] = []
    serialized = json.dumps(pack.model_dump(mode="json"), ensure_ascii=False)
    if _RAW_SECRET_HINT_RE.search(serialized):
        violations.append("raw credential/private key detected in pack manifest")
    for actor in pack.actors.values():
        if actor.clean_fallback_secret_ref and not actor.clean_fallback_secret_ref.startswith("${SECRET:"):
            violations.append(f"actor {actor.actor_id} clean_fallback_secret_ref must use ${{SECRET:...}} handle")
    for sc in pack.scenarios.values():
        env = pack.environments.get(sc.environment)
        if env and env.is_production:
            if sc.fault_modes:
                violations.append(
                    f"scenario {sc.scenario_id} forbids mutating/fault actions on production environment"
                )
            elif sc.risk_level != "L0":
                if env.prod_write_mode != "CONTROLLED_CANARY":
                    violations.append(
                        f"scenario {sc.scenario_id} forbids mutating/fault actions on production environment"
                    )
                else:
                    actor_ids = [
                        *(sc.actors or []),
                        *(st.actor for st in [*sc.steps, *sc.teardown_steps] if st.actor),
                    ]
                    all_canary = bool(actor_ids) and all(
                        (
                            (pack.actors.get(aid) is not None and pack.actors[aid].canary_owned)
                            or (pack.auth_profiles.get(aid) is not None and pack.auth_profiles[aid].canary_owned)
                        )
                        for aid in actor_ids
                    )
                    if not all_canary:
                        violations.append(
                            f"scenario {sc.scenario_id} requires canary_owned=true on all production canary actors"
                        )
                    if not sc.teardown_steps:
                        violations.append(
                            f"scenario {sc.scenario_id} requires non-empty teardown_steps for production canary mode"
                        )
    if pack.custom_probes:
        from app.qa_agent.code_sandbox import validate_sandbox_script

        for probe in pack.custom_probes.values():
            if not probe.code.strip():
                continue
            audit = validate_sandbox_script(probe.code)
            if not audit.ok:
                violations.append(
                    f"probe {probe.probe_id} failed AST security audit: {'; '.join(audit.violations[:3])}"
                )
    return violations


def discover_packs(packs_root: Path | None = None) -> dict[str, ProjectPackConfig]:
    """Discover all valid Project Packs from explicit root or configured public + private roots."""
    roots = [packs_root] if packs_root is not None else configured_packs_roots()
    packs: dict[str, ProjectPackConfig] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if child.name == "local":
                continue
            if child.is_dir() and (child / "project.yaml").is_file():
                pack = load_pack_from_dir(child)
                packs[pack.slug] = pack
    return packs


def load_pack_business_rules(pack_slug: str) -> list[dict[str, Any]]:
    """Safely load `sources.yaml` -> `business_rules` for the active pack (returns [] when absent)."""
    if not pack_slug:
        return []
    for root in configured_packs_roots():
        sources_path = root / pack_slug / "sources.yaml"
        if sources_path.is_file():
            raw = _load_yaml_file(sources_path)
            rules = raw.get("business_rules")
            if isinstance(rules, list):
                return [r for r in rules if isinstance(r, dict)]
    return []


def parse_suite_yaml(yaml_text: str) -> SuiteSpec:
    raw = yaml.safe_load(yaml_text)
    if not isinstance(raw, dict):
        raise ValueError("Suite YAML must parse to a YAML object/mapping")
    return SuiteSpec.model_validate(raw)


def dump_suite_yaml(suite: SuiteSpec) -> str:
    return yaml.safe_dump(
        suite.model_dump(mode="json", exclude_none=True),
        allow_unicode=True,
        sort_keys=False,
    )


def json_path_get(data: Any, path: str) -> Any:
    """Lightweight dot/index JSONPath subset (`a.b[0].c` or `$.a.b`)."""
    if not path or path in {"$", "."}:
        return data
    cleaned = path[2:] if path.startswith("$.") else path.lstrip("$")
    current = data
    tokens = re.findall(r"[^.\[\]]+|\[\d+\]", cleaned)
    for token in tokens:
        if token.startswith("[") and token.endswith("]"):
            idx = int(token[1:-1])
            if isinstance(current, list) and 0 <= idx < len(current):
                current = current[idx]
            else:
                return None
        elif isinstance(current, dict) and token in current:
            current = current[token]
        else:
            return None
    return current


def bind_pack_secrets(pack: ProjectPackConfig, ciphertexts: dict[str, str] | None) -> None:
    """Keep credentials on the resolved profiles only, outside model dumps and templates."""
    for profile in pack.auth_profiles.values():
        profile._encrypted_secrets = dict(ciphertexts or {})


def resolve_secret_value(key: str, *, ciphertexts: dict[str, str] | None = None) -> str:
    clean_key = key.strip()
    if not clean_key:
        return ""
    encrypted = ciphertexts or {}
    cipher_txt = encrypted.get(clean_key) or encrypted.get(f"AIQE_SECRET_{clean_key}")
    if cipher_txt:
        from app.core.cipher import decrypt_value

        try:
            return decrypt_value(cipher_txt) or ""
        except Exception:
            # Do not fall through to a different identity when a stored key is unreadable.
            return ""
    # 2. Server process environment
    secret = os.environ.get(clean_key) or os.environ.get(f"AIQE_SECRET_{clean_key}") or ""
    if secret:
        return secret
    # 3. Local `.env` fallback
    env_file = Path(__file__).resolve().parents[2] / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                ek, ev = line.split("=", 1)
                if ek.strip() in (clean_key, f"AIQE_SECRET_{clean_key}"):
                    return ev.strip()
    return ""


def interpolate(
    value: Any,
    *,
    env_vars: dict[str, Any],
    runtime_vars: dict[str, Any],
    secrets_collector: list[str] | None = None,
    ciphertexts: dict[str, str] | None = None,
) -> Any:
    """Resolve `${env.*}`, `${vars.*}`, and `${SECRET:ENV_KEY}` recursively."""
    if isinstance(value, dict):
        return {
            k: interpolate(v, env_vars=env_vars, runtime_vars=runtime_vars, secrets_collector=secrets_collector, ciphertexts=ciphertexts)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [
            interpolate(item, env_vars=env_vars, runtime_vars=runtime_vars, secrets_collector=secrets_collector, ciphertexts=ciphertexts)
            for item in value
        ]
    if not isinstance(value, str):
        return value


    def _replace(match: re.Match[str]) -> str:
        expr = match.group(1)
        if expr.startswith("SECRET:"):
            key = expr.split(":", 1)[1].strip()
            secret = resolve_secret_value(key, ciphertexts=ciphertexts)
            if secret and secrets_collector is not None and secret not in secrets_collector:
                secrets_collector.append(secret)
            return secret
        if expr.startswith("env."):
            sub = expr[4:]
            found = json_path_get(env_vars, sub)
            return "" if found is None else str(found)
        if expr.startswith("vars."):
            sub = expr[5:]
            found = json_path_get(runtime_vars, sub)
            return "" if found is None else str(found)
        if expr in runtime_vars:
            return str(runtime_vars[expr])
        if expr in env_vars:
            return str(env_vars[expr])
        return match.group(0)

    return _VAR_PATTERN.sub(_replace, value)
