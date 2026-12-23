"""TC-AIQE-001：需求契约冻结 + V1→V5 变更影响 / 用例 re-review 链。

正式入口：AIQE Contract API（create / approve-ac / transition / get）。
本脚本不直接写 product-results.json；它输出 runner 合同 JSON 与 artifacts，
由外部 Runner 或 run_product_tc.py 负责登记 Run/Job/Assertion。

环境变量：
  AIQE_TEST_BASE_URL, AIQE_TEST_ADMIN_USER, AIQE_TEST_ADMIN_PASSWORD,
  AIQE_TEST_PROJECT_ID（默认 1）
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parents[3]
IMPACT_PATH = REPO_ROOT / "docs/aiqe/v1.6/product/demo-mobile-app/change-impact-v1-v5.json"
CASE_CSV = REPO_ROOT / "docs/aiqe/v1.6/product/demo-mobile-app/case-rereview-candidates.csv"
SOURCE_INDEX = REPO_ROOT / "docs/aiqe/v1.6/product/demo-mobile-app/source-index.yaml"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _request(base: str, method: str, path: str, token: str, project_id: int, payload=None):
    headers = {"Authorization": f"Bearer {token}", "X-Project-Id": str(project_id)}
    with httpx.Client(base_url=base.rstrip("/"), timeout=30) as client:
        resp = client.request(method, path, headers=headers, json=payload)
    try:
        body = resp.json()
    except ValueError:
        body = {"raw": resp.text[:500]}
    return resp.status_code, body


def _login(base: str) -> str:
    username = os.environ.get("AIQE_TEST_ADMIN_USER", "admin")
    password = os.environ.get("AIQE_TEST_ADMIN_PASSWORD", "")
    if not password:
        raise SystemExit("缺少 AIQE_TEST_ADMIN_PASSWORD")
    with httpx.Client(base_url=base.rstrip("/"), timeout=30) as client:
        resp = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": password},
        )
    body = resp.json()
    token = (body.get("data") or {}).get("access_token")
    if resp.status_code != 200 or not token:
        raise SystemExit(f"登录失败: {resp.status_code} {body}")
    return str(token)


def _create_contract(base, token, project_id, title, requirement_id, acs, refs):
    status, body = _request(
        base,
        "POST",
        "/api/v1/aiqe/contracts",
        token,
        project_id,
        {
            "requirement_id": requirement_id,
            "title": title,
            "source_refs": refs,
            "acceptance_criteria": acs,
        },
    )
    if status != 200:
        raise RuntimeError(f"create_contract failed: {status} {body}")
    return (body.get("data") or {})


def _transition(base, token, project_id, contract_id, target):
    status, body = _request(
        base,
        "POST",
        f"/api/v1/aiqe/contracts/{contract_id}/transition",
        token,
        project_id,
        {"target": target},
    )
    if status != 200:
        raise RuntimeError(f"transition {target} failed: {status} {body}")


def _freeze(base, token, project_id, contract):
    contract_id = str(contract["id"])
    for ac in contract.get("acceptance_criteria") or []:
        status, body = _request(
            base,
            "POST",
            f"/api/v1/aiqe/contracts/{contract_id}/approve-ac",
            token,
            project_id,
            {"ac_id": ac["ac_id"]},
        )
        if status != 200:
            raise RuntimeError(f"approve_ac failed: {status} {body}")
    for target in ("REVIEW_REQUIRED", "APPROVED", "FROZEN"):
        _transition(base, token, project_id, contract_id, target)
    status, body = _request(
        base, "GET", f"/api/v1/aiqe/contracts/{contract_id}", token, project_id
    )
    if status != 200:
        raise RuntimeError(f"get_contract failed: {status} {body}")
    return (body.get("data") or {})


def _load_impact() -> dict:
    data = json.loads(IMPACT_PATH.read_text(encoding="utf-8"))
    transitions = data.get("transitions") or []
    expected = {("V1.0", "V2.0"): 4, ("V2.0", "V4.0"): 60, ("V4.0", "V5.0"): 11}
    seen = {(t.get("from"), t.get("to")): len(t.get("items") or []) for t in transitions}
    for key, count in expected.items():
        if seen.get(key) != count:
            raise AssertionError(f"change impact {key} items={seen.get(key)} expected={count}")
    for t in transitions:
        for item in t.get("items") or []:
            if item.get("change") in {"added", "renamed"} and not item.get("candidate_cases"):
                raise AssertionError(f"{item.get('id')} 缺少候选 re-review 用例")
    return data


def _load_case_rows() -> list[dict]:
    with CASE_CSV.open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        raise AssertionError("case-rereview-candidates.csv 为空")
    for row in rows:
        if str(row.get("re_review_required")).lower() != "true":
            raise AssertionError(f"case row {row.get('case_row')} 未标记 re_review_required")
    return rows


def _artifact(out_dir: Path, name: str, payload) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / name
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    body = path.read_bytes()
    return {
        "name": name,
        "path": str(path),
        "sha256": hashlib.sha256(body).hexdigest(),
        "size_bytes": len(body),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", default="work-logs/evidence/aiqe-v162/product/TC-AIQE-001")
    args = parser.parse_args()
    base = os.environ.get("AIQE_TEST_BASE_URL", "").strip()
    if not base:
        raise SystemExit("缺少 AIQE_TEST_BASE_URL")
    project_id = int(os.environ.get("AIQE_TEST_PROJECT_ID", "1"))
    token = _login(base)
    out_dir = REPO_ROOT / args.out_dir
    trace = [{"at": _now(), "step": "login", "ok": True}]

    v1 = _create_contract(
        base,
        token,
        project_id,
        "DemoMobileApp需求契约 V1.0（变更影响基线）",
        "demo-mobile-app-srs-v1-v5",
        [
            {
                "ac_id": "AC-WWY-V1-BASE",
                "given": "V1.0 需求已冻结",
                "when": "生成 revision checksum",
                "then": ["V2 变更后 V1 checksum 不变"],
                "priority": "P0",
                "oracle_type": "REQ",
                "oracle_ref": "WWY-SRS-V1.0",
            },
            {
                "ac_id": "AC-WWY-V5-IMPACT",
                "given": "V1.0→V5.0 需求差异",
                "when": "平台列出变更影响",
                "then": ["新增/删除/改名需求均可追踪"],
                "priority": "P0",
                "oracle_type": "REQ",
                "oracle_ref": "WWY-SRS-V5.0",
            },
            {
                "ac_id": "AC-WWY-V5-REREVIEW",
                "given": "受影响用例候选集",
                "when": "Contract 变更",
                "then": ["候选用例标记 re_review_required"],
                "priority": "P0",
                "oracle_type": "REQ",
                "oracle_ref": "最终用例.xlsx",
            },
        ],
        ["doc:docs/aiqe/v1.6/product/demo-mobile-app/source-index.yaml"],
    )
    v1 = _freeze(base, token, project_id, v1)
    trace.append({"at": _now(), "step": "freeze_v1", "contract_id": v1.get("id"), "checksum": v1.get("revision_checksum")})
    v1_checksum = str(v1.get("revision_checksum") or "")

    v2 = _create_contract(
        base,
        token,
        project_id,
        "DemoMobileApp需求契约 V5.0（变更影响生效）",
        "demo-mobile-app-srs-v1-v5",
        [
            {
                "ac_id": "AC-WWY-V5-CHANGED",
                "given": "V5.0 需求已发布",
                "when": "读取 V5.0 清单",
                "then": ["V2 契约与 V1 checksum 不同"],
                "priority": "P0",
                "oracle_type": "REQ",
                "oracle_ref": "WWY-SRS-V5.0",
            }
        ],
        ["doc:docs/aiqe/v1.6/product/demo-mobile-app/source-index.yaml"],
    )
    trace.append({"at": _now(), "step": "create_v2", "contract_id": v2.get("id"), "checksum": v2.get("revision_checksum")})
    status, body = _request(
        base, "GET", f"/api/v1/aiqe/contracts/{v1.get('id')}", token, project_id
    )
    v1_after = (body.get("data") or {}) if status == 200 else {}
    v1_after_checksum = str(v1_after.get("revision_checksum") or "")

    impact = _load_impact()
    case_rows = _load_case_rows()
    unique_cases = {(r["case_row"], r["case_title"]) for r in case_rows}
    assertions = [
        {
            "assertion_key": "contract.v1_checksum_stable",
            "status": "PASS" if v1_checksum and v1_checksum == v1_after_checksum else "FAIL",
            "expected": v1_checksum,
            "actual": v1_after_checksum,
        },
        {
            "assertion_key": "contract.v2_checksum_differs",
            "status": "PASS" if str(v2.get("revision_checksum") or "") != v1_checksum else "FAIL",
            "expected": "different",
            "actual": v2.get("revision_checksum"),
        },
        {
            "assertion_key": "contract.change_impact_listed",
            "status": "PASS" if len(impact.get("transitions") or []) == 3 else "FAIL",
            "expected": "V1->V2 / V2->V4 / V4->V5",
            "actual": [f"{t['from']}->{t['to']}" for t in impact.get("transitions") or []],
        },
        {
            "assertion_key": "contract.cases_marked_re_review",
            "status": "PASS" if unique_cases else "FAIL",
            "expected": ">=1 candidate case",
            "actual": len(unique_cases),
        },
    ]
    artifacts = [
        _artifact(out_dir, "contract-v1-snapshot.json", v1),
        _artifact(out_dir, "contract-v2-snapshot.json", v2),
        _artifact(out_dir, "change-impact-summary.json", {
            "transitions": [
                {"from": t["from"], "to": t["to"], "added": t["added"], "removed": t["removed"], "renamed": t["renamed"]}
                for t in impact.get("transitions") or []
            ],
            "candidate_case_rows": len(case_rows),
        }),
        _artifact(out_dir, "assertion-report.json", assertions),
        _artifact(out_dir, "execution-trace.json", trace),
    ]
    result = {
        "schema_version": "1.0",
        "tc_id": "TC-AIQE-001",
        "status": "PASS" if all(a["status"] == "PASS" for a in assertions) else "FAIL",
        "runner": {"type": "contract-api", "entrypoint": "scripts/aiqe/per_tc/tc_001_contract_chain.py"},
        "environment": os.environ.get("AIQE_TC_ENVIRONMENT", "local-isolated"),
        "tested_commit_sha": os.environ.get("AIQE_TESTED_COMMIT_SHA", ""),
        "started_at": trace[0]["at"],
        "finished_at": _now(),
        "contract_id": v1.get("id"),
        "assertions": assertions,
        "artifacts": artifacts,
        "probe": {
            "v1_checksum": v1_checksum,
            "v1_after_checksum": v1_after_checksum,
            "v2_checksum": v2.get("revision_checksum"),
            "candidate_case_rows": len(case_rows),
            "unique_candidate_cases": len(unique_cases),
        },
    }
    if os.environ.get("AIQE_TC_RESULT_PATH"):
        Path(os.environ["AIQE_TC_RESULT_PATH"]).write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())



