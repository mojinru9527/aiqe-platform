"""Natural-Language Task Planner for the Senior QA AI Agent (/tasks one-sentence dispatch)."""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy.orm import Session

from app.qa_agent.risk_policy import compute_effective_risk
from app.qa_agent.schema import ProjectPackConfig
from app.qa_agent.verification.locale_matrix import MATRIX_SUITE, matrix_name, matrix_selection
from app.qa_agent.verification.planning import browser_clients, business_plan, dependency_steps, outside_product
from app.services import ai_client

_NL_PLANNER_PROMPT = """你是一名资深测试工程师 AI Agent 的任务调度大脑。
用户会用一句话描述测试需求（例如“冒烟测试首页和核心接口”、“巡检9个镜像站和广告合规”、“探索一下篮球页面有没有报错”、“测试收藏写后回滚”）。
你会收到当前项目配置包（Project Pack）中所有可用声明式套件（suites）和环境地址。

请严格只输出一个 JSON 对象：
{
  "intent": "run_suites | explore | hybrid",
  "summary": "<一句话中文执行计划摘要>",
  "plan_steps": ["步骤1：...", "步骤2：..."],
  "selected_suite_ids": ["<必须来自可用套件列表中的 suite_id>"],
  "explore_url": "<仅当需要 AI 探索页面时填写，否则为空字符串>",
  "explore_max_pages": 5,
  "risk_level": "L0 | L1 | L2",
  "requires_confirm": false
}

规则：
1. 只能选择给定 suites 中真实存在的 suite_id，不得编造不存在的 suite_id。
2. 若用户要求“探索/逛页面/找未知问题/视觉检查新页面”，设置 intent="explore" 或 "hybrid"，并填入合法起始 URL。
3. 若选中了任意 L1 或 L2 套件，必须设置 risk_level="L1" 或 "L2"，且 requires_confirm=true。
"""


def _patrol_gaps(text: str, selected: list[str]) -> list[str]:
    """Keep business conditions that the selected read-only patrols do not observe."""
    review: list[str] = []
    if "multi-site-i18n" in selected:
        if re.search(r"切换|切到|换成", text):
            review.append("已按语言入口分别检查，切换过程仍需在同一浏览器中验证")
        if re.search(r"日期|时区|跨天|跨日|昨天|明天|本地时间|开赛时间|timezone", text):
            review.append("语言入口巡检只核实页面可达性和布局，仍需对照比赛时间、时区及当地日期")
        if re.search(r"配置|下发|konfi|专题|图标|跳转目标", text):
            review.append("仍需核对指定渠道的配置版本与实际页面内容、跳转目标")
    if "ads-compliance" in selected:
        if re.search(r"频次|频率|次数|限次|频控|间隔|重复|弹了|又出|再次|frequency", text):
            review.append("广告素材和遮挡检查不能证明频次，需按设备核对曝光记录和时间窗口")
        elif re.search(r"多端|两端|双端|跨端|设备|移动端|手机|安卓|android|iphone|\bh5\b|\bios\b", text):
            review.append("广告巡检仅使用桌面视口，需补齐其余目标端的独立观察")
    if "sports-extended-27" in selected and "热门球队" in text:
        if re.search(r"联赛|比赛|场次|几场|配置|网页|页面|交叉|排序|去重|主队|客队", text):
            review.append("热门球队列表不能证明比赛命中情况，需按同场球队、联赛配置与页面逐项对照")
    return review


def _replay_goals(text: str, review: list[str]) -> set[str]:
    """The Web channel steps cover page health, not playback or user state."""
    if not re.search(r"回放|录像|回看", text) or re.search(r"会议|监控|门禁|课程|网课|培训|电影", text):
        return set()
    if not re.search(r"足球|篮球|比赛|赛事|看球|回放频道|回放页|回放的?入口|录像回放|续播|播放进度", text):
        return set()
    if re.search(r"原生|安卓|android|iphone|(?<![a-z])(?:app|ios)(?![a-z])", browser_clients(text)):
        review.append("原生端的录像回放需要独立客户端证据")
        if not re.search(r"网页|(?<![a-z])(?:web|pc|h5)(?![a-z])", browser_clients(text)):
            return set()
    if not re.search(r"入口|频道|页面|可达|加载|巡检", text) or re.search(
        r"进度|续播|中途|重新|回到|开关|消失|位置|登录|账户|账号|权限|画面|黑屏|时长|播放|手机|移动|h5",
        browser_clients(text),
    ):
        review.append("桌面回放页只能验证入口可用性，仍需核对具体设备上的播放、进度或配置")
    football, basketball = "足球" in text, "篮球" in text
    if football != basketball:
        return {"WEB-REPLAY-01" if football else "WEB-REPLAY-BASK-01"}
    return {"WEB-REPLAY-01", "WEB-REPLAY-BASK-01"}


def _deterministic_nl_plan(pack: ProjectPackConfig, instruction: str) -> dict[str, Any]:
    text = (instruction or "").strip().lower()
    scoped = business_plan(pack, instruction)
    if scoped:
        return scoped
    available = {s.suite_id: s for s in pack.suites.values() if "local-mock-only" not in s.tags}
    from app.core.target_env import is_primary_pack

    is_primary = is_primary_pack(pack.slug)
    if is_primary and outside_product(text):
        available = {}
        text = ""
    selected: list[str] = []
    requested_steps: dict[str, list[str]] = {}
    review: list[str] = []
    if (
        is_primary
        and re.search(r"原生|安卓|android|iphone|(?<![a-z])(?:app|ios)(?![a-z])", browser_clients(text))
        and re.search(r"账号|用户|登录|注册|收藏|反馈|房管|禁言|聊天|发言|弹幕|user|login|chat|barrage|favorite", text)
    ):
        review.append("原生 App 用户与弹幕需独立账号、权限和事件，Web 用户套件不能替代")
        if not re.search(r"网页|(?<![a-z])(?:web|pc|h5)(?![a-z])", browser_clients(text)):
            available = {}
            text = ""
    explore_url = ""
    intent = "run_suites"

    keyword_map = [
        (("后台巡检", "巡检后台", "后台菜单", "菜单巡检", "admin-66-menus"), "admin-66-menus"),
        (("镜像", "多语言", "多站", "i18n", "rtl", "阿语"), MATRIX_SUITE),
        (("广告", "弹窗", "遮挡", "合规", "ads", "popunder"), "ads-compliance"),
        (("27个场景", "全场景", "全量回归"), "sports-extended-27"),
        (("冒烟", "smoke", "核心回归", "主链路"), "smoke-core"),
    ]
    for kws, sid in keyword_map:
        if sid in available and any(k in text for k in kws):
            if sid not in selected:
                selected.append(sid)
    for sid, suite in available.items():
        if sid.lower() in text and sid not in selected:
            selected.append(sid)
        if sid in selected or compute_effective_risk(pack, suite) != "L0":
            continue
        matched = {s.id for s in suite.steps if any(word.lower() in text for word in s.goals)}
        if is_primary and sid == "sports-channels-and-basketball":
            matched.update(_replay_goals(text, review))
        if matched:
            selected.append(sid)
            requested_steps[sid] = [s.id for s in dependency_steps(suite, matched)]
            if any(k in text for k in ("前东家", "转会", "排名", "积分榜", "技术统计")):
                review.append("资料查询仅提供相邻证据，仍需核实转会时点、排名或统计口径")

    if any(k in text for k in ("探索", "逛", "自由", "explore", "视觉", "白屏")):
        env_test = pack.environments.get("test")
        explore_url = (env_test.web_url if env_test else "") or ""
        if "篮球" in text and explore_url:
            explore_url = f"{explore_url.rstrip('/')}/basketball"
        elif "新闻" in text or "资讯" in text:
            if explore_url:
                explore_url = f"{explore_url.rstrip('/')}/q/news"
        intent = "hybrid" if selected else "explore"

    matrix = None
    if is_primary:
        if MATRIX_SUITE in available and MATRIX_SUITE not in selected and re.search(
            r"语言入口|语种入口|(?:英语|英文|印尼语|西语|西班牙语|阿拉伯语)(?:地址|入口|落地页)", text
        ):
            selected.append(MATRIX_SUITE)
        if MATRIX_SUITE in selected:
            matrix = matrix_selection(pack, text, review)
            if matrix == {}:
                selected.remove(MATRIX_SUITE)
            elif matrix:
                requested_steps[MATRIX_SUITE] = [s.id for s in available[MATRIX_SUITE].steps]
        review.extend(_patrol_gaps(text, selected))
    risks = [compute_effective_risk(pack, pack.suites[s]) for s in selected]
    risk = "L2" if "L2" in risks else ("L1" if "L1" in risks else "L0")
    steps = [
        f"执行{matrix_name(matrix)}（L0）" if s == MATRIX_SUITE and matrix
        else f"执行{pack.suites[s].name}（{pack.suites[s].risk_level}）"
        for s in selected
    ]
    if explore_url:
        steps.append(f"启动 AI 自主探索巡航：{explore_url}（最多 5 页）")
    for sid, ids in requested_steps.items():
        if sid == MATRIX_SUITE and matrix:
            for site, target in matrix.items():
                steps.append(f"核对 {site}（{target['node']}）的 {', '.join(target['locales'])} 入口")
        else:
            steps.append(f"只运行目标及依赖 {', '.join(ids)}，共 {len(ids)}/{len(available[sid].steps)} 步")
    executable = bool(selected or explore_url)
    steps.extend(review)
    return {
        "intent": intent,
        "summary": (
            f"已为指令「{instruction[:40]}」规划目标和依赖" + ("，另有待复核条件" if review else "")
            if executable else "没有匹配的可执行目标，请补充业务对象与预期"
        ),
        "coverage": "review" if not executable else ("partial" if review else "planned"),
        "review": review,
        **({"matrix_scope": matrix} if matrix else {}),
        "suite_steps": requested_steps,
        "plan_steps": steps,
        "selected_suite_ids": selected,
        "explore_url": explore_url,
        "explore_max_pages": 5,
        "risk_level": risk,
        "requires_confirm": risk != "L0",
        "ai_used": False,
    }


def _detect_recommended_client(instruction: str) -> str:
    low = (instruction or "").lower()
    if any(k in low for k in ("iphone", "safari", "ios", "苹果手机", "苹果浏览器")):
        return "ios_real_safari"
    if any(k in low for k in ("android", "安卓", "手机chrome", "google浏览器", "谷歌浏览器")):
        return "android_real_chrome"
    return "desktop_chromium"


def _collect_knowledge_hints(db: Session | None, project_id: int, query: str, limit: int = 4) -> list[dict[str, Any]]:
    if db is None or not query.strip():
        return []
    try:
        from app.services.knowledge import search_service

        hits = search_service.hybrid_search(db, project_id=project_id, query=query, top_k=limit)
        return [
            {
                "title": h.title,
                "source": h.source_name,
                "chunk_type": h.chunk_type,
                "score": round(h.score, 4),
                "snippet": h.snippet[:260],
            }
            for h in hits[:limit]
        ]
    except Exception:
        return []


def plan_natural_language_task(
    db: Session | None,
    project_id: int,
    pack: ProjectPackConfig,
    *,
    instruction: str,
) -> dict[str, Any]:
    """Translate a one-sentence user prompt into a safe, executable QA Agent plan."""
    clean = (instruction or "").strip()
    if not clean:
        raise ValueError("请输入测试任务描述")

    fallback = _deterministic_nl_plan(pack, clean)
    recommended_client = _detect_recommended_client(clean)
    kb_hints = _collect_knowledge_hints(db, project_id, clean, limit=4)
    fallback["recommended_client_target"] = recommended_client
    if kb_hints:
        fallback["knowledge_hints"] = kb_hints
    from app.core.target_env import is_primary_pack

    if db is None or is_primary_pack(pack.slug) or fallback.get("suite_steps"):
        return fallback

    catalog = [
        {
            "suite_id": s.suite_id,
            "name": s.name,
            "category": s.category,
            "risk_level": s.risk_level,
            "tags": s.tags,
            "description": s.description[:140],
        }
        for s in pack.suites.values()
        if s.suite_id in fallback["selected_suite_ids"]
    ]
    env_test = pack.environments.get("test")
    payload = {
        "pack_slug": pack.slug,
        "pack_name": pack.display_name,
        "test_web_url": env_test.web_url if env_test else "",
        "available_suites": catalog,
        "knowledge_hints": kb_hints,
        "recommended_client_target": recommended_client,
        "user_instruction": clean,
    }
    try:
        resp = ai_client.chat_completions_full(
            db,
            project_id,
            system_prompt=_NL_PLANNER_PROMPT,
            user_message=json.dumps(payload, ensure_ascii=False)[:14000],
            max_tokens=2048,
            temperature=0.1,
            json_mode=True,
        )
        parsed = ai_client.parse_json_object(resp["content"])
        valid_ids = list(dict.fromkeys(sid for sid in (parsed.get("selected_suite_ids") or []) if sid in fallback["selected_suite_ids"]))
        intent = str(parsed.get("intent") or "run_suites")
        explore_url = str(parsed.get("explore_url") or "").strip()
        if set(valid_ids) != set(fallback["selected_suite_ids"]) or explore_url != fallback["explore_url"]:
            return fallback
        risks = [pack.suites[s].risk_level for s in valid_ids]
        risk = "L2" if "L2" in risks else ("L1" if "L1" in risks else "L0")
        return {
            "intent": intent if intent in {"run_suites", "explore", "hybrid"} else ("hybrid" if (valid_ids and explore_url) else ("explore" if explore_url else "run_suites")),
            "summary": str(parsed.get("summary") or fallback["summary"]),
            "plan_steps": [str(x) for x in (parsed.get("plan_steps") or fallback["plan_steps"])][:8],
            "selected_suite_ids": valid_ids,
            "explore_url": explore_url,
            "explore_max_pages": max(1, min(15, int(parsed.get("explore_max_pages") or 5))),
            "risk_level": risk,
            "requires_confirm": risk != "L0",
            "ai_used": True,
            "model": resp.get("model_name", ""),
            "recommended_client_target": recommended_client,
            **({"knowledge_hints": kb_hints} if kb_hints else {}),
        }
    except Exception:
        return fallback
