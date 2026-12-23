"""VNext.11 Task 1: Pack v2 declarative schema, loader, reference integrity & security guard tests."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from app.qa_agent.pack_loader import discover_packs, load_pack_from_dir, validate_pack_security
from app.qa_agent.schema import ProjectPackConfig


def test_demo_webapp_loads_as_pack_v2_with_ui_map_actors_oracles_and_scenarios():
    packs = discover_packs()
    assert "demo-webapp" in packs
    pack = packs["demo-webapp"]
    assert pack.pack_version == "v2"
    assert "support_widget" in pack.ui_map
    assert pack.resolve_ui_control("support_widget", "composer").selector == "textarea:not(:disabled)"
    assert {"visitor", "member_a", "member_b", "staff_a", "staff_b"}.issubset(pack.actors.keys())
    assert "ORA-ISOLATION-01" in pack.oracles
    assert "multi-actor-isolation-demo" in pack.scenarios
    assert validate_pack_security(pack) == []


def test_v1_pack_remains_backward_compatible():
    packs = discover_packs()
    assert "demo-mobile-app" in packs
    pack = packs["demo-mobile-app"]
    assert pack.pack_version == "v1"
    assert pack.ui_map == {} and pack.scenarios == {}


def test_pack_v2_rejects_dangling_actor_oracle_and_control_references(tmp_path: Path):
    base = {
        "slug": "bad-pack",
        "display_name": "Bad Pack",
        "environments": {"test": {"is_production": False, "web_url": "https://app.example.test"}},
    }
    (tmp_path / "project.yaml").write_text(yaml.safe_dump(base), encoding="utf-8")
    (tmp_path / "actors.yaml").write_text(
        yaml.safe_dump({"actors": {"member_a": {"role": "member"}}}), encoding="utf-8"
    )
    (tmp_path / "oracles.yaml").write_text(
        yaml.safe_dump(
            {
                "oracles": {
                    "ORA-1": {"checks": ["c1"], "expected_behavior": "must hold"},
                }
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "ui_map.yaml").write_text(
        yaml.safe_dump({"pages": {"home": {"route": "/", "controls": {"btn": "button.ok"}}}}),
        encoding="utf-8",
    )
    sc_dir = tmp_path / "scenarios"
    sc_dir.mkdir()

    # Dangling actor
    (sc_dir / "s1.yaml").write_text(
        yaml.safe_dump(
            {
                "scenario_id": "s1",
                "name": "S1",
                "actors": ["ghost_actor"],
                "steps": [{"id": "ST1", "title": "t", "primitive": "navigate", "actor": "ghost_actor"}],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unknown actor"):
        load_pack_from_dir(tmp_path)

    # Dangling control_ref
    (sc_dir / "s1.yaml").write_text(
        yaml.safe_dump(
            {
                "scenario_id": "s1",
                "name": "S1",
                "actors": ["member_a"],
                "steps": [
                    {
                        "id": "ST1",
                        "title": "t",
                        "primitive": "interact",
                        "actor": "member_a",
                        "page_ref": "home",
                        "control_ref": "missing_ctrl",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unknown control"):
        load_pack_from_dir(tmp_path)

    # L0 scenario declaring fault_modes must be rejected fail-closed
    (sc_dir / "s1.yaml").write_text(
        yaml.safe_dump(
            {
                "scenario_id": "s1",
                "name": "S1",
                "risk_level": "L0",
                "actors": ["member_a"],
                "fault_modes": ["page_offline"],
                "steps": [
                    {
                        "id": "ST1",
                        "title": "t",
                        "primitive": "fault_inject",
                        "actor": "member_a",
                        "fault_mode": "page_offline",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="must declare risk_level L1 or L2"):
        load_pack_from_dir(tmp_path)


def test_pack_security_blocks_raw_secret_and_prod_faults(tmp_path: Path):
    (tmp_path / "project.yaml").write_text(
        yaml.safe_dump(
            {
                "slug": "unsafe-pack",
                "display_name": "Unsafe",
                "environments": {"prod": {"name": "prod", "is_production": True, "web_url": "https://www.example.com"}},
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "actors.yaml").write_text(
        yaml.safe_dump(
            {
                "actors": {
                    "member_b": {"role": "member", "clean_fallback_secret_ref": "plaintext_password_123"},
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Pack security validation failed"):
        load_pack_from_dir(tmp_path)

    # Also validate production scenario write/fault ban directly
    pack = ProjectPackConfig.model_validate(
        {
            "slug": "prod-write",
            "display_name": "Prod Write",
            "environments": {"prod": {"name": "prod", "is_production": True, "web_url": "https://www.example.com"}},
            "scenarios": {
                "bad": {
                    "scenario_id": "bad",
                    "name": "Bad",
                    "risk_level": "L1",
                    "environment": "prod",
                    "fault_modes": ["page_offline"],
                    "steps": [{"id": "S1", "title": "f", "primitive": "fault_inject", "fault_mode": "page_offline"}],
                }
            },
        }
    )
    assert any("forbids mutating/fault actions on production" in v for v in validate_pack_security(pack))


def test_pack_v2_fail_closed_when_ui_map_or_oracles_omitted():
    with pytest.raises(ValueError, match="unknown ui_map page"):
        ProjectPackConfig.model_validate(
            {
                "slug": "missing-uimap",
                "display_name": "Missing UI Map",
                "scenarios": {
                    "s1": {
                        "scenario_id": "s1",
                        "name": "S1",
                        "steps": [{"id": "ST1", "title": "t", "primitive": "navigate", "page_ref": "home"}],
                    }
                },
            }
        )

    with pytest.raises(ValueError, match="unknown oracle"):
        ProjectPackConfig.model_validate(
            {
                "slug": "missing-oracle",
                "display_name": "Missing Oracle",
                "scenarios": {
                    "s1": {
                        "scenario_id": "s1",
                        "name": "S1",
                        "oracle_refs": ["ORA-MISSING"],
                        "steps": [{"id": "ST1", "title": "t", "primitive": "navigate"}],
                    }
                },
            }
        )
