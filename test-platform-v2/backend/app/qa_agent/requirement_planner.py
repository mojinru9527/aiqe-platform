"""V4.5 Requirement-Driven Two-Stage Test Planner.

Given a natural-language new requirement (plus optional RequirementDocument / Lanhu job /
Swagger diff / RAG knowledge / pack API catalog), produces a structured Senior-QA Test Plan:
  - positive (正向主流程)
  - negative (逆向异常)
  - boundary (边界值)
  - permission_and_security (权限与安全边界)
  - cross_end_and_ui (跨端一致性/页面视觉)
  - ambiguities (需人工澄清的业务歧义)

Users can review/edit/check points and confirm execution -> feeds directly into ReAct Agent!
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy.orm import Session

from app.qa_agent.change_detector import load_lanhu_and_requirement_context
from app.qa_agent.react_agent import load_pack_api_catalog, load_pack_knowledge_context
from app.qa_agent.schema import ProjectPackConfig
from app.services import ai_client

_REQ_PLANNER_PROMPT = """你是一名 10 年经验的资深测试架构师（Senior QA Engineer AI Agent）。
你的任务是针对用户提供的新需求描述（以及项目接口目录、领域知识、蓝湖/需求摘录），先拆解出一份**可执行、不空泛、带真实接口与页面落点的结构化测试点矩阵**，供测试工程师快速勾选确认后再自动执行。

严格输出一个合法 JSON 对象（不要 Markdown 代码块或多余文字）：
{
  "requirement_summary": "一句话概括本次新需求核心改动",
  "risk_level": "L0 或 L1（纯只读核验标 L0；涉及测试账号受控写+回滚标 L1）",
  "test_points": [
    {
      "id": "TP-01",
      "category": "positive | negative | boundary | permission | cross_end_ui",
      "title": "测试点简明标题",
      "method": "api | browser | hybrid",
      "target_hint": "拟验证的真实接口路径或页面路径（参考项目 api_catalog 与领域知识）",
      "expected": "明确的业务预期断言（严禁只写 HTTP 200）",
      "requires_auth": false,
      "selected": true
    }
  ],
  "ambiguities": [
    "如果需求存在未说清的业务口径/边界（如空态展示、权限规则、回滚条件），在此列出，无则为空数组"
  ],
  "recommended_instruction": "将所有已选测试点整理为一段清晰的 ReAct Agent 自动化执行指令"
}

要求：
1. 测试点控制在 4–8 条，每条文案精炼，必须同时覆盖正向（positive）、逆向（negative）和边界（boundary）至少各 1 条。
2. `target_hint` 尽量引用项目真实存在的接口路径或页面路由，不要凭空捏造路径。
3. 严禁包含支付/提现/删库等高危写操作。
"""


def _deterministic_requirement_plan(
    pack: ProjectPackConfig,
    *,
    requirement_text: str,
    catalog_sample: list[dict[str, Any]],
) -> dict[str, Any]:
    hint_api = catalog_sample[0]["path"] if catalog_sample else "/health"
    return {
        "requirement_summary": requirement_text[:120],
        "risk_level": "L0",
        "test_points": [
            {
                "id": "TP-01",
                "category": "positive",
                "title": "主流程接口数据返回与核心字段完整性核验",
                "method": "api",
                "target_hint": hint_api,
                "expected": "返回 HTTP 200 且核心业务字段完整、与需求口径一致",
                "requires_auth": False,
                "selected": True,
            },
            {
                "id": "TP-02",
                "category": "negative",
                "title": "非法参数 / 缺失必填项逆向拦截校验",
                "method": "api",
                "target_hint": hint_api,
                "expected": "业务明确拒绝并返回可读错误码，不产生 500 或脏数据",
                "requires_auth": False,
                "selected": True,
            },
            {
                "id": "TP-03",
                "category": "boundary",
                "title": "空列表 / 极值边界条件展示与接口容错校验",
                "method": "hybrid",
                "target_hint": "/",
                "expected": "边界条件下接口返回结构稳定，页面无白屏/报错/占位文案",
                "requires_auth": False,
                "selected": True,
            },
            {
                "id": "TP-04",
                "category": "cross_end_ui",
                "title": "前端页面渲染、多端交互与接口数据一致性核对",
                "method": "browser",
                "target_hint": "/",
                "expected": "页面核心元素可见、零 Console/HTTP 错误且数据与 API 一致",
                "requires_auth": False,
                "selected": True,
            },
        ],
        "ambiguities": ["请确认该需求是否涉及需要登录态的写操作（如涉及请勾选对应测试点并提供回滚口径）。"],
        "recommended_instruction": f"请针对以下新需求逐条执行正向、逆向、边界与页面一致性核验并给出逐条结论：{requirement_text[:400]}",
        "ai_used": False,
        "model": "deterministic-req-planner-v1",
    }


def plan_requirement_test_cases(
    db: Session,
    project_id: int,
    pack: ProjectPackConfig,
    *,
    requirement_text: str,
    requirement_id: int | None = None,
    lanhu_job_id: int | None = None,
) -> dict[str, Any]:
    """Generate a structured, reviewable Test Point Matrix for a new requirement."""
    clean_req = (requirement_text or "").strip()
    req_ctx = load_lanhu_and_requirement_context(db, project_id, requirement_id=requirement_id, lanhu_job_id=lanhu_job_id)
    if req_ctx["snippets"]:
        joined = "\n\n".join(f"[{s['title']}] ({s['source_ref']})\n{s['excerpt']}" for s in req_ctx["snippets"])
        clean_req = f"{clean_req}\n\n{joined}".strip()

    catalog = load_pack_api_catalog(pack)
    # Pick top relevant endpoints from catalog based on requirement keywords
    low_req = clean_req.lower()
    matched_eps = [
        {"method": e.get("method"), "path": e.get("path"), "summary": e.get("summary")}
        for e in catalog
        if any(tok in (str(e.get("path", "")) + " " + str(e.get("summary", ""))).lower() for tok in low_req.split() if len(tok) >= 2)
    ][:25]
    if len(matched_eps) < 10:
        matched_eps.extend(
            {"method": e.get("method"), "path": e.get("path"), "summary": e.get("summary")}
            for e in catalog[:25]
            if e.get("readonly_hint")
        )
    matched_eps = matched_eps[:15]

    knowledge_ctx = load_pack_knowledge_context(pack, max_chars=1800)
    payload = {
        "project": {"slug": pack.slug, "display_name": pack.display_name, "platforms": pack.platforms},
        "auth_profiles": list(pack.auth_profiles.keys()),
        "relevant_endpoints": matched_eps,
        "domain_knowledge": knowledge_ctx,
        "new_requirement": clean_req[:3000],
    }

    try:
        resp = ai_client.chat_completions_full(
            db,
            project_id,
            system_prompt=_REQ_PLANNER_PROMPT,
            user_message=json.dumps(payload, ensure_ascii=False),
            max_tokens=4096,
            temperature=0.2,
            json_mode=True,
        )
        parsed = ai_client.parse_json_object(resp["content"])
        points = parsed.get("test_points")
        raw_points = points if isinstance(points, list) else []
        norm_points = []
        for idx, pt in enumerate(raw_points[:12], start=1):
            if not isinstance(pt, dict):
                continue
            norm_points.append(
                {
                    "id": str(pt.get("id") or f"TP-{idx:02d}"),
                    "category": str(pt.get("category") or "positive"),
                    "title": str(pt.get("title") or f"测试点 {idx}")[:140],
                    "method": str(pt.get("method") or "hybrid"),
                    "target_hint": str(pt.get("target_hint") or "/")[:200],
                    "expected": str(pt.get("expected") or "核心业务字段与页面展示符合需求预期")[:300],
                    "requires_auth": bool(pt.get("requires_auth", False)),
                    "selected": bool(pt.get("selected", True)),
                }
            )
        if not norm_points:
            return _deterministic_requirement_plan(pack, requirement_text=clean_req, catalog_sample=matched_eps)
        return {
            "requirement_summary": str(parsed.get("requirement_summary") or clean_req[:120]),
            "risk_level": str(parsed.get("risk_level") or "L0").upper() if str(parsed.get("risk_level") or "L0").upper() in ("L0", "L1", "L2") else "L0",
            "test_points": norm_points,
            "ambiguities": [str(a) for a in (parsed.get("ambiguities") or [])[:6] if str(a).strip()],
            "recommended_instruction": str(parsed.get("recommended_instruction") or f"请按确认的测试点逐条核验新需求：{clean_req[:300]}"),
            "ai_used": True,
            "model": str(resp.get("model_name") or ""),
        }
    except Exception:
        return _deterministic_requirement_plan(pack, requirement_text=clean_req, catalog_sample=matched_eps)
