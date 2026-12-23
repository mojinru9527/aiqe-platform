"""Slow-Track AI Exploratory Agent (Playwright + DOM/A11y + VLM Vision + Network Listener).

Autonomously explores target pages inside the Project Pack's TargetBoundary,
detects visual/functional/network/ad anomalies (5xx, 4xx, console errors, broken images,
undefined iframes, popunders, blank screens, element occlusion), and can crystallize
verified healthy journeys directly into executable declarative YAML suites!
"""
from __future__ import annotations

import base64
import json
import re
import time
from pathlib import Path
from typing import Any
from collections.abc import Callable
from urllib.parse import urljoin, urlsplit

from sqlalchemy.orm import Session

from app.qa_agent.pack_loader import dump_suite_yaml, stable_digest
from app.qa_agent.risk_policy import normalize_origin
from app.qa_agent.runner import ArtifactRecorder, RunExecutionResult
from app.qa_agent.schema import ProjectPackConfig, SuiteSpec
from app.services import ai_client

_EXPLORER_SYSTEM_PROMPT = """你是一名资深黑盒测试工程师，正在进行页面自主探索测试。
你会收到当前页面的截图、标题、URL、控制台/网络报错以及当前页面上可点击的同源安全链接列表。
请输出严格 JSON 对象：
{
  "visual_anomalies": ["<从截图中看到的视觉/白屏/错位/遮挡/广告异常；若正常返回空数组>"],
  "next_url": "<从 candidate_links 中挑出一个最有业务测试价值的未访问同源链接；没有可探索的返回空字符串>",
  "reason": "<为什么选择该页面，或总结本次观察>"
}
严禁输出任何不在 candidate_links 中的 URL；严禁建议点击支付/删除/提现等写操作。
"""

_UNSAFE_LINK_RE = re.compile(
    r"(logout|signout|delete|remove|pay|recharge|withdraw|refund|drop|javascript:|mailto:|tel:)",
    re.IGNORECASE,
)


def _default_explore_page(
    url: str,
    *,
    allowed_origins: set[str],
    denied_paths: list[str],
    forbidden_domains: list[str],
    viewport: dict[str, int],
    timeout_seconds: int,
) -> dict[str, Any]:
    """Visit one page with real Playwright Chromium and collect full DOM + Network + Screenshot facts."""
    from playwright.sync_api import Error as PlaywrightError, sync_playwright

    obs: dict[str, Any] = {
        "url": url,
        "final_url": url,
        "http_status": 0,
        "title": "",
        "dir": "",
        "text_length": 0,
        "headings": [],
        "console_errors": [],
        "failed_requests": [],
        "broken_images": [],
        "undefined_iframes": [],
        "popups": [],
        "forbidden_popups": [],
        "candidate_links": [],
        "interactions_performed": [],
        "interaction_warnings": [],
        "dismissed_overlays": 0,
        "screenshot_png": b"",
    }
    timeout_ms = timeout_seconds * 1000
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": viewport["width"], "height": viewport["height"]}, service_workers="block"
        )
        page = context.new_page()
        page.on("console", lambda m: obs["console_errors"].append(m.text[:300]) if m.type == "error" else None)
        page.on(
            "response",
            lambda r: obs["failed_requests"].append({"url": r.url[:240], "status": r.status})
            if r.status >= 400
            else None,
        )

        def _on_popup(p: Any) -> None:
            purl = p.url
            obs["popups"].append(purl)
            if any(d.lower() in purl.lower() for d in forbidden_domains):
                obs["forbidden_popups"].append(purl)
            try:
                p.close()
            except Exception:
                obs["console_errors"].append("无法关闭弹出页面")

        page.on("popup", _on_popup)
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            page.wait_for_timeout(1200)
            obs["http_status"] = resp.status if resp else 0
            obs["final_url"] = page.url
            obs["title"] = (page.title() or "")[:160]
            obs["dir"] = page.evaluate("() => document.documentElement.getAttribute('dir') || ''") or ""
            snap = page.evaluate(
                """() => {
                    const text = ((document.body && document.body.innerText) || '').trim();
                    const headings = Array.from(document.querySelectorAll('h1, h2, h3'))
                        .map(el => (el.innerText || '').trim()).filter(Boolean).slice(0, 12);
                    const brokenImages = Array.from(document.querySelectorAll('img'))
                        .filter(img => img.complete && img.naturalWidth === 0 && (img.getAttribute('src') || ''))
                        .map(img => img.getAttribute('src')).slice(0, 10);
                    const undefinedIframes = Array.from(document.querySelectorAll('iframe'))
                        .map(f => f.getAttribute('src') || '')
                        .filter(s => s.includes('://undefined/') || s.startsWith('https://undefined'));
                    const links = Array.from(document.querySelectorAll('a[href]'))
                        .map(a => ({ href: a.getAttribute('href') || '', text: (a.innerText || '').trim().slice(0, 60) }))
                        .filter(l => l.href && !l.href.startsWith('#'));
                    return { textLength: text.length, headings, brokenImages, undefinedIframes, links };
                }"""
            )
            obs["text_length"] = int(snap.get("textLength") or 0)
            obs["headings"] = snap.get("headings") or []
            obs["broken_images"] = snap.get("brokenImages") or []
            obs["undefined_iframes"] = snap.get("undefinedIframes") or []

            seen: set[str] = set()
            for item in snap.get("links") or []:
                href = urljoin(obs["final_url"], item["href"])
                parsed = urlsplit(href)
                clean = f"{parsed.scheme}://{parsed.netloc}{parsed.path}" + (f"?{parsed.query}" if parsed.query else "")
                if clean in seen or _UNSAFE_LINK_RE.search(clean):
                    continue
                orig = normalize_origin(clean)
                if allowed_origins and orig not in allowed_origins:
                    continue
                if any(dp.lower() in parsed.path.lower() for dp in denied_paths if dp):
                    continue
                seen.add(clean)
                obs["candidate_links"].append({"url": clean, "text": item.get("text", "")})
                if len(obs["candidate_links"]) >= 30:
                    break

            # 1) Safely dismiss blocking modal/ad close buttons (strictly read-only UI dismissal)
            for close_sel in ("[aria-label='Close']", "[aria-label='close']", ".modal-close", ".ad-close", "button[class*='close']"):
                try:
                    loc = page.locator(close_sel).first
                    if loc.is_visible(timeout=250):
                        loc.click(timeout=1000)
                        obs["dismissed_overlays"] = int(obs["dismissed_overlays"]) + 1
                        page.wait_for_timeout(200)
                except PlaywrightError as exc:
                    obs["interaction_warnings"].append(
                        {"action": "dismiss_overlay", "selector": close_sel, "error": type(exc).__name__}
                    )

            # 2) Perform up to 3 safe in-page interactive checks (tabs / filter pills / read-only search)
            unsafe_btn_re = re.compile(r"(logout|sign\s*out|login|register|pay|buy|recharge|withdraw|delete|remove|submit|save|audit|confirm|退出|登录|注册|支付|充值|提现|删除|保存|提交|审核)", re.I)
            try:
                tab_loc = page.locator("[role='tab'], button[data-tab], .tab-item, .filter-tab")
                tab_count = min(tab_loc.count(), 6)
                clicked = 0
                for idx in range(tab_count):
                    if clicked >= 3:
                        break
                    el = tab_loc.nth(idx)
                    try:
                        if not el.is_visible(timeout=250):
                            continue
                        label = (el.inner_text(timeout=400) or "").strip()[:40]
                        if not label or unsafe_btn_re.search(label):
                            continue
                        err_before = len(obs["console_errors"]) + len(obs["failed_requests"])
                        el.click(timeout=1500)
                        page.wait_for_timeout(350)
                        err_after = len(obs["console_errors"]) + len(obs["failed_requests"])
                        obs["interactions_performed"].append(
                            {
                                "action": "click_tab_or_filter",
                                "label": label,
                                "triggered_new_errors": max(0, err_after - err_before),
                            }
                        )
                        clicked += 1
                    except PlaywrightError as exc:
                        obs["interaction_warnings"].append(
                            {"action": "click_tab_or_filter", "index": idx, "error": type(exc).__name__}
                        )
            except PlaywrightError:
                obs["console_errors"].append("无法读取页面交互状态")

            obs["screenshot_png"] = page.screenshot(full_page=False, type="png")
        finally:
            context.close()
            browser.close()
    return obs


def _ask_vlm_next_step(
    db: Session | None,
    project_id: int,
    obs: dict[str, Any],
    unvisited_links: list[dict[str, str]],
    png_bytes: bytes,
) -> dict[str, Any]:
    """Use Gemini/VLM vision when configured; deterministically pick next route otherwise."""
    fallback_next = unvisited_links[0]["url"] if unvisited_links else ""
    if db is None:
        return {"visual_anomalies": [], "next_url": fallback_next, "reason": "离线启发式探索", "vlm_used": False}

    images = [{"mime_type": "image/png", "data_base64": base64.b64encode(png_bytes).decode("ascii")}] if png_bytes else None
    payload = {
        "url": obs.get("final_url"),
        "title": obs.get("title"),
        "http_status": obs.get("http_status"),
        "console_errors": obs.get("console_errors", [])[:5],
        "failed_requests": obs.get("failed_requests", [])[:5],
        "candidate_links": unvisited_links[:15],
    }
    try:
        resp = ai_client.chat_completions_full(
            db,
            project_id,
            system_prompt=_EXPLORER_SYSTEM_PROMPT,
            user_message=json.dumps(payload, ensure_ascii=False),
            max_tokens=2400,
            temperature=0.1,
            json_mode=True,
            images=images,
        )
        parsed = ai_client.parse_json_object(resp["content"])
        valid_urls = {link["url"] for link in unvisited_links}
        picked = str(parsed.get("next_url") or "")
        if picked not in valid_urls:
            picked = fallback_next
        return {
            "visual_anomalies": list(parsed.get("visual_anomalies") or []),
            "next_url": picked,
            "reason": str(parsed.get("reason") or ""),
            "vlm_used": True,
            "model": resp.get("model_name", ""),
        }
    except Exception:
        return {"visual_anomalies": [], "next_url": fallback_next, "reason": "启发式广度探索（模型未配置或离线）", "vlm_used": False}


def run_exploratory_session(
    db: Session | None,
    project_id: int,
    pack: ProjectPackConfig,
    *,
    run_id: str,
    start_url: str | None = None,
    environment: str = "test",
    max_pages: int = 5,
    viewport: dict[str, int] | None = None,
    page_explorer: Callable[..., dict[str, Any]] | None = None,
    artifacts_root: Path | None = None,
    on_step_progress: Callable[[dict[str, Any]], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> RunExecutionResult:
    """Autonomously explore up to `max_pages` same-origin pages and report anomalies."""
    env_profile = pack.environments.get(environment)
    target_start = (start_url or (env_profile.web_url if env_profile else "") or "").strip()
    if not target_start:
        return RunExecutionResult(
            outcome="BLOCKED", total_cases=0, passed_cases=0, failed_cases=0, blocked_cases=1,
            cases=[], artifacts=[], summary={"error": "No start_url configured for exploration"},
        )

    allowed_origins = {normalize_origin(o) for o in pack.target_boundary.allowed_origins if normalize_origin(o)}
    start_orig = normalize_origin(target_start)
    if env_profile and not env_profile.is_production and start_orig:
        allowed_origins.add(start_orig)
    if allowed_origins and start_orig not in allowed_origins:
        return RunExecutionResult(
            outcome="BLOCKED", total_cases=0, passed_cases=0, failed_cases=0, blocked_cases=1,
            cases=[], artifacts=[], summary={"error": f"Start URL origin {start_orig} is outside allowed_origins"},
        )

    explorer_fn = page_explorer or _default_explore_page
    recorder = ArtifactRecorder(run_id, artifacts_root)
    vp = viewport or {"width": 1440, "height": 900}
    forbidden_domains = [
        "bc.game", "bestfungamestoday.com", "andallthemise.org", "eflewandatnig.org",
        "ukankingwithea.com", "moonlighthathel.org",
    ]

    visited: set[str] = set()
    queue: list[str] = [target_start]
    cases: list[dict[str, Any]] = []
    discovered_healthy: list[dict[str, Any]] = []
    bounded_pages = max(1, min(int(max_pages), 15))
    vlm_used_any = False

    for step_idx in range(1, bounded_pages + 1):
        if is_cancelled and is_cancelled():
            break
        next_url = ""
        while queue:
            cand = queue.pop(0)
            if cand not in visited:
                next_url = cand
                break
        if not next_url:
            break
        visited.add(next_url)

        case_id = f"EXP-{step_idx:02d}"
        if on_step_progress:
            on_step_progress(
                {
                    "current_step": f"{case_id} 探索 {next_url}",
                    "completed_steps": step_idx - 1,
                    "total_steps": bounded_pages,
                    "percent": round(((step_idx - 1) / bounded_pages) * 100),
                }
            )
        t0 = time.perf_counter()
        try:
            obs = explorer_fn(
                next_url,
                allowed_origins=allowed_origins,
                denied_paths=pack.target_boundary.denied_paths,
                forbidden_domains=forbidden_domains,
                viewport=vp,
                timeout_seconds=25,
            )
        except Exception as exc:
            art = recorder.save_json(case_id, "explore_error.json", "explore_error", {"url": next_url, "error": str(exc)})
            cases.append(
                {
                    "case_id": case_id,
                    "title": f"探索页面 {next_url}",
                    "kind": "browser",
                    "platform": "web",
                    "outcome": "BLOCKED",
                    "error_code": "BROWSER_ERROR",
                    "reasons": [str(exc)],
                    "assertions": [],
                    "artifact_ids": [art["id"]],
                    "duration_ms": round((time.perf_counter() - t0) * 1000),
                    "detail": {"url": next_url},
                }
            )
            continue

        png = obs.pop("screenshot_png", b"")
        art_ids: list[str] = []
        if png:
            shot = recorder.save_bytes(case_id, "explore.png", "screenshot", "image/png", png)
            art_ids.append(shot["id"])

        unvisited = [link for link in obs.get("candidate_links", []) if link["url"] not in visited]
        vlm = _ask_vlm_next_step(db, project_id, obs, unvisited, png)
        if vlm.get("vlm_used"):
            vlm_used_any = True
        if vlm.get("next_url"):
            queue.insert(0, vlm["next_url"])
        for link in unvisited:
            if link["url"] not in queue:
                queue.append(link["url"])

        obs["vlm_visual_anomalies"] = vlm.get("visual_anomalies", [])
        obs["vlm_reason"] = vlm.get("reason", "")
        obs_art = recorder.save_json(case_id, "explore_obs.json", "explore_observation", obs)
        art_ids.append(obs_art["id"])

        reasons: list[str] = []
        http_status = int(obs.get("http_status") or 0)
        if http_status >= 400 or http_status == 0:
            reasons.append(f"主文档 HTTP 异常：{http_status}")
        if int(obs.get("text_length") or 0) < 20:
            reasons.append("疑似白屏/内容过少（页面可见文本 < 20 字）")
        if obs.get("console_errors"):
            reasons.append(f"Console 报错 {len(obs['console_errors'])} 条：{obs['console_errors'][0]}")
        if obs.get("failed_requests"):
            reasons.append(f"子请求失败 {len(obs['failed_requests'])} 条：{obs['failed_requests'][0]}")
        if obs.get("undefined_iframes"):
            reasons.append(f"检测到异常 https://undefined/ iframe：{obs['undefined_iframes'][0]}")
        if obs.get("forbidden_popups"):
            reasons.append(f"检测到违规弹窗跳转：{obs['forbidden_popups'][0]}")
        if obs.get("broken_images"):
            reasons.append(f"检测到破损图片 {len(obs['broken_images'])} 张")
        for anomaly in vlm.get("visual_anomalies") or []:
            reasons.append(f"视觉异常：{anomaly}")

        final_orig = normalize_origin(str(obs.get("final_url") or ""))
        if allowed_origins and final_orig and final_orig not in allowed_origins:
            reasons.append(f"异常跳转至未授权域名：{final_orig}")

        outcome = "FAIL" if reasons else "PASS"
        if outcome == "PASS":
            discovered_healthy.append(
                {
                    "url": str(obs.get("final_url") or next_url),
                    "title": str(obs.get("title") or ""),
                    "headings": list(obs.get("headings") or [])[:3],
                }
            )

        cases.append(
            {
                "case_id": case_id,
                "title": f"AI 探索：{obs.get('title') or urlsplit(next_url).path or '/'}",
                "kind": "browser",
                "platform": "web",
                "outcome": outcome,
                "error_code": "EXPLORE_ANOMALY" if reasons else "",
                "reasons": reasons,
                "assertions": [
                    {
                        "kind": "status_in",
                        "path": next_url,
                        "expected": [200],
                        "actual": http_status,
                        "status": "PASS" if 200 <= http_status < 400 else "FAIL",
                        "error": "" if 200 <= http_status < 400 else f"HTTP {http_status}",
                    },
                    {
                        "kind": "no_console_errors",
                        "path": "console",
                        "expected": 0,
                        "actual": len(obs.get("console_errors", [])),
                        "status": "PASS" if not obs.get("console_errors") else "FAIL",
                        "error": "; ".join(obs.get("console_errors", [])[:2]),
                    },
                ],
                "artifact_ids": art_ids,
                "duration_ms": round((time.perf_counter() - t0) * 1000),
                "detail": {
                    "url": next_url,
                    "final_url": obs.get("final_url"),
                    "http_status": http_status,
                    "title": obs.get("title"),
                    "discovered_links": len(obs.get("candidate_links", [])),
                    "vlm_reason": vlm.get("reason", ""),
                },
            }
        )

    passed = sum(1 for c in cases if c["outcome"] == "PASS")
    failed = sum(1 for c in cases if c["outcome"] == "FAIL")
    blocked = sum(1 for c in cases if c["outcome"] == "BLOCKED")
    overall = "FAIL" if failed > 0 else ("BLOCKED" if blocked > 0 and passed == 0 else ("PARTIAL" if blocked > 0 else "PASS"))

    return RunExecutionResult(
        outcome=overall,
        total_cases=len(cases),
        passed_cases=passed,
        failed_cases=failed,
        blocked_cases=blocked,
        cases=cases,
        artifacts=recorder.records,
        summary={
            "pack_slug": pack.slug,
            "mode": "explore",
            "start_url": target_start,
            "pages_visited": len(cases),
            "vlm_used": vlm_used_any,
            "healthy_journeys": discovered_healthy,
            "spec_digest": stable_digest({"start_url": target_start, "visited": sorted(visited)}),
        },
    )


def crystallize_exploration_to_yaml(
    pack: ProjectPackConfig,
    *,
    run_id: str,
    suite_id: str | None = None,
    suite_name: str | None = None,
    healthy_journeys: list[dict[str, Any]],
) -> tuple[SuiteSpec, str]:
    """Convert verified healthy journeys from an AI Exploration run into an executable YAML Suite."""
    if not healthy_journeys:
        raise ValueError("本次探索没有可沉淀的通过页面（请先排查失败项再固化）")
    steps: list[dict[str, Any]] = []
    for idx, item in enumerate(healthy_journeys[:15], start=1):
        url = str(item.get("url") or "")
        title = str(item.get("title") or urlsplit(url).path or f"页面 {idx}")[:80]
        assertions: list[dict[str, Any]] = [
            {"kind": "status_in", "expected": [200], "oracle_ref": f"explore:{run_id}"},
            {"kind": "url_origin_allowed", "oracle_ref": f"explore:{run_id}"},
            {"kind": "no_console_errors", "oracle_ref": f"explore:{run_id}"},
        ]
        headings = item.get("headings") or []
        if headings:
            assertions.append({"kind": "text_contains", "expected": str(headings[0])[:60], "oracle_ref": f"explore:{run_id}"})
        steps.append(
            {
                "id": f"EXP-REG-{idx:02d}",
                "title": f"回归校验：{title}",
                "kind": "browser",
                "platform": "web",
                "risk_level": "L0",
                "url": url,
                "viewport": {"width": 1440, "height": 900},
                "assertions": assertions,
                "oracle_ref": f"explore:{run_id}",
            }
        )
    sid = suite_id or f"explore-{run_id[:8]}"
    spec = SuiteSpec.model_validate(
        {
            "suite_id": sid,
            "name": suite_name or f"探索沉淀回归（{pack.display_name} · {len(steps)} 页）",
            "description": f"由 AI 自主探索运行 {run_id} 自动沉淀的确定性 L0 回归套件。",
            "category": "regression",
            "risk_level": "L0",
            "environment": "test",
            "tags": ["crystallized", "explore", "l0"],
            "steps": steps,
        }
    )
    return spec, dump_suite_yaml(spec)
