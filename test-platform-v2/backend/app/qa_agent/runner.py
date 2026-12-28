"""Generic Declarative Scenario & Batch Patrol Runner.

Executes project-agnostic YAML/JSON suites across 7 step kinds:
  - resolve: dynamic entity discovery (e.g. live match, visible news)
  - http: guarded HTTP request + extraction + structured assertions
  - browser: Playwright Chromium navigation + screenshot + DOM/console/network checks
  - admin_menu_patrol: batch patrol across admin domains & menus with guaranteed logout
  - matrix_patrol: multi-site × multi-locale patrol (SSR, RTL, broken iframe, redirects)
  - ads_compliance: ad asset reachability, popunder/gambling domain & UI occlusion checks
  - cross_end_check: cross-platform entity field consistency comparison

No business-specific URLs, selectors, or field names are hardcoded in this module;
everything is driven by the Project Pack and SuiteSpec.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from collections.abc import Callable
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import httpx

from app.aiqe.services.evidence_redactor import redact
from app.qa_agent.ad_catalog import read_catalog
from app.qa_agent.pack_loader import interpolate, json_path_get, stable_digest
from app.qa_agent.restoration import Recovery, is_mutation
from app.qa_agent.risk_policy import _is_read_post_allowed, _matches_denied_path, evaluate_autonomy, normalize_origin
from app.qa_agent.verification.execute import verify
from app.qa_agent.verification.news import ADMIN_QUERY
from app.qa_agent.verification.planning import FLOW_RULES, step_inputs, stored_targets
from app.qa_agent.verification.sources import Reader
from app.qa_agent.schema import (
    AdminMenuItem,
    AssertionSpec,
    AuthProfile,
    ProjectPackConfig,
    ResolverSpec,
    StepSpec,
    SuiteSpec,
    TargetBoundaryConfig,
)

_UNDEFINED_IFRAME_RE = re.compile(r"""<iframe[^>]+src=["']https?://undefined/""", re.IGNORECASE)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_HTML_DIR_RE = re.compile(r"""<html[^>]*\bdir=["']([^"']+)["']""", re.IGNORECASE)


def default_artifacts_root() -> Path:
    env_dir = os.environ.get("QA_AGENT_ARTIFACTS_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    here = Path(__file__).resolve()
    return here.parents[4] / "artifacts" / "qa-agent"


@dataclass
class RunExecutionResult:
    outcome: str  # PASS / FAIL / BLOCKED / PARTIAL
    total_cases: int
    passed_cases: int
    failed_cases: int
    blocked_cases: int
    cases: list[dict[str, Any]] = field(default_factory=list)
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)


class ArtifactRecorder:
    """Writes redacted evidence artifacts with SHA256 integrity hashes."""

    def __init__(self, run_id: str, artifacts_root: Path | None = None, secrets: list[str] | None = None) -> None:
        self.run_id = run_id
        self.root = (artifacts_root or default_artifacts_root()) / run_id
        self.root.mkdir(parents=True, exist_ok=True)
        self.secrets = secrets if secrets is not None else []
        self.records: list[dict[str, Any]] = []

    def redact_json(self, payload: Any) -> Any:
        return redact(
            payload,
            known_secrets=self.secrets,
            extra_sensitive_fields=("accessToken", "password", "token", "cookie", "Authorization", "userSig"),
        )

    def save_json(self, step_id: str, name: str, kind: str, payload: Any) -> dict[str, Any]:
        cleaned = self.redact_json(payload)
        raw = json.dumps(cleaned, ensure_ascii=False, indent=2, default=str).encode("utf-8")
        return self._write_bytes(step_id, name, kind, "application/json", raw)

    def save_bytes(self, step_id: str, name: str, kind: str, mime_type: str, raw: bytes) -> dict[str, Any]:
        return self._write_bytes(step_id, name, kind, mime_type, raw)

    def _write_bytes(self, step_id: str, name: str, kind: str, mime_type: str, raw: bytes) -> dict[str, Any]:
        safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", f"{step_id}_{name}")[:140]
        artifact_id = f"art-{uuid.uuid4().hex}"
        target = self.root / safe_name
        try:
            stream = target.open("xb")
        except FileExistsError:
            target = self.root / f"{artifact_id}-{safe_name}"
            stream = target.open("xb")
        with stream:
            stream.write(raw)
        sha = hashlib.sha256(raw).hexdigest()
        record = {
            "id": artifact_id,
            "step_id": step_id,
            "name": safe_name,
            "kind": kind,
            "mime_type": mime_type,
            "sha256": sha,
            "size_bytes": len(raw),
            "path": str(target),
        }
        self.records.append(record)
        return record


def _evaluate_assertion(
    spec: AssertionSpec,
    *,
    status_code: int | None = None,
    body_json: Any = None,
    body_text: str = "",
    body_truncated: bool = False,
    latency_ms: int = 0,
    browser_obs: dict[str, Any] | None = None,
    allowed_origins: set[str] | None = None,
) -> dict[str, Any]:
    kind = spec.kind
    passed = False
    actual: Any = None
    error = ""

    if kind == "status_in":
        expected_list = spec.expected if isinstance(spec.expected, list) else [spec.expected]
        actual = status_code
        passed = status_code in expected_list
    elif kind == "json_path_eq":
        actual = json_path_get(body_json, spec.path)
        passed = actual == spec.expected
    elif kind == "json_path_in":
        actual = json_path_get(body_json, spec.path)
        expected_list = spec.expected if isinstance(spec.expected, list) else [spec.expected]
        passed = actual in expected_list
    elif kind == "json_path_exists":
        actual = json_path_get(body_json, spec.path)
        passed = actual is not None
    elif kind == "json_path_not_empty":
        actual = json_path_get(body_json, spec.path)
        passed = bool(actual)
    elif kind == "body_not_truncated":
        actual = not body_truncated
        passed = not body_truncated
    elif kind == "latency_ms_lte":
        actual = latency_ms
        passed = latency_ms <= int(spec.expected or 10000)
    elif kind == "regex_match":
        actual = bool(re.search(str(spec.expected or ""), body_text))
        passed = actual
    elif kind == "text_contains":
        haystack = (browser_obs or {}).get("text", body_text)
        needle = str(spec.expected or "")
        actual = needle in haystack
        passed = actual
    elif kind == "selector_visible":
        vis_map = (browser_obs or {}).get("visible_selectors", {})
        actual = bool(vis_map.get(spec.path, False))
        passed = actual
    elif kind == "no_console_errors":
        errs = (browser_obs or {}).get("console_errors", [])
        actual = len(errs)
        passed = len(errs) == 0
    elif kind == "no_http_errors":
        http_errs = (browser_obs or {}).get("failed_requests", [])
        actual = len(http_errs)
        passed = len(http_errs) == 0
    elif kind == "url_origin_allowed":
        final_url = str((browser_obs or {}).get("final_url", ""))
        orig = normalize_origin(final_url)
        actual = orig
        passed = (not allowed_origins) or (orig in allowed_origins)
    elif kind == "rtl_direction":
        actual = (browser_obs or {}).get("dir", "")
        passed = str(actual).lower() == str(spec.expected or "rtl").lower()
    elif kind == "no_element_occlusion":
        occluded = (browser_obs or {}).get("occluded_selectors", [])
        actual = occluded
        passed = len(occluded) == 0
    elif kind == "no_popup_domains":
        popups = (browser_obs or {}).get("forbidden_popups", [])
        actual = popups
        passed = len(popups) == 0
    elif kind == "assets_reachable":
        broken = (browser_obs or {}).get("broken_assets", [])
        actual = broken
        passed = len(broken) == 0
    else:
        error = f"Unsupported assertion kind: {kind}"

    if not passed and not error:
        error = spec.message or f"Assertion {kind} ({spec.path}) failed: expected={spec.expected!r}, actual={actual!r}"

    return {
        "kind": kind,
        "path": spec.path,
        "expected": spec.expected,
        "actual": actual,
        "status": "PASS" if passed else "FAIL",
        "error": error,
        "oracle_ref": spec.oracle_ref,
    }


def _collect_nested_items(root: Any, nested_key: str) -> list[dict[str, Any]]:
    if isinstance(root, list):
        out: list[dict[str, Any]] = []
        for item in root:
            if nested_key and isinstance(item, dict) and isinstance(item.get(nested_key), list):
                out.extend([sub for sub in item[nested_key] if isinstance(sub, dict)])
            elif isinstance(item, dict):
                out.append(item)
        return out
    if isinstance(root, dict) and nested_key and isinstance(root.get(nested_key), list):
        return [sub for sub in root[nested_key] if isinstance(sub, dict)]
    return []


def _matches_filters(item: dict[str, Any], filters: dict[str, Any]) -> bool:
    for key, rule in filters.items():
        val = json_path_get(item, key)
        if isinstance(rule, dict):
            if "in" in rule and val not in rule["in"]:
                return False
            if "not_in" in rule and val in rule["not_in"]:
                return False
            if "exists" in rule and bool(val is not None) != bool(rule["exists"]):
                return False
            if "eq" in rule and val != rule["eq"]:
                return False
            if "within_past_hours" in rule:
                try:
                    ts = float(val)
                    if ts > 1e12:
                        ts /= 1000.0
                    age_hours = (time.time() - ts) / 3600.0
                    if age_hours < -0.5 or age_hours > float(rule["within_past_hours"]):
                        return False
                except (TypeError, ValueError):
                    return False
        else:
            if val != rule:
                return False
    return True


def _locale_page(
    client: httpx.Client, url: str, headers: dict[str, str], follow: bool, row: dict[str, Any],
) -> httpx.Response:
    """Allow only a bounded, same-origin chain between locale paths and the root."""
    seen = set()
    hops: list[int] = []
    row["redirect_statuses"] = hops
    while True:
        seen.add(url)
        response = client.get(url, follow_redirects=False, headers=headers)
        if not follow or not response.has_redirect_location:
            return response
        hops.append(response.status_code)
        target = urljoin(url, response.headers["location"])
        parsed = urlsplit(target)
        if (normalize_origin(target) != normalize_origin(url)
                or parsed.query or parsed.fragment or parsed.username is not None
                or not re.fullmatch(r"/(?:[a-z]{2}(?:-[A-Z]{2})?(?:/[a-z]{2}(?:-[A-Z]{2})?)?/?)?", parsed.path)):
            row["redirect_error"] = "超出同站语种路径范围"
            return response
        if target in seen or len(hops) > 2:
            row["redirect_error"] = "重定向循环或超过两次跳转"
            return response
        url = target


def _article_state_read(
    request: Any, boundary: TargetBoundaryConfig, api: str, page_url: str, headers: dict[str, str],
) -> bool:
    """Test5 article-controller.refundActivityState returns state and articleId for the public Tips page."""
    return (
        boundary.public_article_state
        and not headers
        and not {"authorization", "accesstoken", "uid", "cookie"}.intersection(k.lower() for k in request.headers)
        and api in boundary.allowed_origins and api not in boundary.prod_origins
        and normalize_origin(page_url) in boundary.allowed_origins
        and normalize_origin(page_url) not in boundary.prod_origins
        and urlsplit(page_url).path == "/tips"
        and request.method in {"GET", "OPTIONS"}
        and request.url == api + "/camel-service/ee/article/refund_activity_state"
        and _matches_denied_path(request.url, [d for d in boundary.denied_paths if d != "/refund"]) is None
    )


def _record_console_error(obs: dict[str, Any], message: Any, policy_denials: set[str]) -> None:
    """Distinguish Chromium's own abort diagnostic from errors thrown by the page."""
    if message.type != "error":
        return
    if (message.location.get("url") in policy_denials
            and message.text == "Failed to load resource: net::ERR_FAILED"):
        obs["policy_abort_errors"] += 1
        return
    obs["console_errors"].append(message.text[:300])


def _default_browser_visit(
    url: str,
    *,
    viewport: dict[str, int] | None = None,
    wait_selector: str = "",
    actions: list[dict[str, Any]] | None = None,
    critical_selectors: list[str] | None = None,
    forbidden_domains: list[str] | None = None,
    check_selectors: list[str] | None = None,
    headers: dict[str, str] | None = None,
    read_boundary: TargetBoundaryConfig | None = None,
    read_api: str = "",
    timeout_seconds: int = 30,
) -> dict[str, Any]:
    """Real Playwright Chromium page inspection & screenshot capture."""
    from playwright.sync_api import sync_playwright

    actions = actions or []
    critical_selectors = critical_selectors or []
    forbidden_domains = forbidden_domains or []
    check_selectors = check_selectors or []
    headers = headers or {}

    obs: dict[str, Any] = {
        "final_url": url,
        "http_status": 0,
        "title": "",
        "dir": "",
        "text": "",
        "console_errors": [],
        "policy_abort_errors": 0,
        "blocked_resources": {},
        "failed_requests": [],
        "xhr_requests": [],
        "popups": [],
        "forbidden_popups": [],
        "undefined_iframes": [],
        "visible_selectors": {},
        "occluded_selectors": [],
        "interactive_dom_snapshot": [],
        "screenshot_png": b"",
    }
    timeout_ms = timeout_seconds * 1000
    policy_denials: set[str] = set()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        # Anonymous first-party images can outlive a screenshot. Keep their
        # requests cancellable without touching the page's API or auth session.
        images = pw.request.new_context() if read_boundary and not headers else None
        pending_images: set[int] = set()
        context = browser.new_context(
            viewport={"width": (viewport or {}).get("width", 1440), "height": (viewport or {}).get("height", 900)},
            extra_http_headers={} if read_boundary else headers,
            service_workers="block",
        )
        if read_boundary:
            origin = normalize_origin(url)
            blocked = []

            def deny(route: Any, reason: str) -> None:
                request = route.request
                policy_denials.add(request.url)
                key = f"{reason}:{request.resource_type}"
                counts = obs["blocked_resources"]
                counts[key] = counts.get(key, 0) + 1
                route.abort()

            def allow_read(route: Any) -> None:
                request = route.request
                host = normalize_origin(request.url)
                if host not in {origin, read_api} or not host:
                    deny(route, "origin")
                    return
                readonly = request.method in {"GET", "HEAD", "OPTIONS"} or (
                    request.method == "POST" and host == read_api
                    and _is_read_post_allowed(request.url, read_boundary.allowed_read_post_paths)
                )
                denied = _matches_denied_path(request.url, read_boundary.denied_paths)
                if not readonly or (denied and not _article_state_read(request, read_boundary, read_api, url, headers)):
                    blocked.append(request.method)
                    deny(route, "read_only")
                    return
                try:
                    # Re-check each redirected request. Never forward session headers to another origin.
                    if (images and host == origin and request.method == "GET" and request.resource_type == "image"
                            and not {"authorization", "accesstoken", "uid"}.intersection(request.headers)):
                        pending_images.add(id(route))
                        # Anonymous pages set locale cookies too. Replay only the
                        # request's own headers to the exact URL, never a redirect.
                        response = images.get(
                            request.url, headers={**request.headers, "cookie": request.headers.get("cookie", "")},
                            max_redirects=0, timeout=timeout_ms,
                        )
                    else:
                        response = route.fetch(
                            max_redirects=0, timeout=timeout_ms,
                            headers={**request.headers, **(headers if host == origin else {})},
                        )
                    route.fulfill(response=response)
                except Exception:
                    route.abort()
                finally:
                    pending_images.discard(id(route))

            context.route("**/*", allow_read)
            # An unconnected route suppresses outbound traffic. Immediate close triggers reconnect loops.
            context.route_web_socket("**/*", lambda _ws: None)
            obs["blocked_methods"] = blocked
        page = context.new_page()
        page.on("console", lambda msg: _record_console_error(obs, msg, policy_denials))
        page.on("pageerror", lambda err: obs["console_errors"].append(f"PageError: {str(err)[:280]}"))
        def _on_response(resp: Any) -> None:
            if resp.status >= 400:
                obs["failed_requests"].append({"url": resp.url, "status": resp.status})
            try:
                rtype = getattr(resp.request, "resource_type", "")
                if rtype in {"xhr", "fetch"} and len(obs["xhr_requests"]) < 40:
                    obs["xhr_requests"].append(
                        {"url": resp.url[:240], "status": resp.status, "method": getattr(resp.request, "method", "GET"), "type": rtype}
                    )
            except Exception as exc:
                logging.getLogger(__name__).debug("Could not capture XHR response metadata: %s", type(exc).__name__)

        page.on("response", _on_response)

        def _on_popup(popup_page: Any) -> None:
            purl = popup_page.url
            obs["popups"].append(purl)
            if any(dom.lower() in purl.lower() for dom in forbidden_domains):
                obs["forbidden_popups"].append(purl)
            try:
                popup_page.close()
            except Exception:
                obs["console_errors"].append("无法关闭弹出页面")

        page.on("popup", _on_popup)
        try:
            response = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            obs["http_status"] = response.status if response else 0
            if wait_selector:
                page.wait_for_selector(wait_selector, timeout=min(10000, timeout_ms))
            for action in actions:
                act_type = action.get("type", "")
                sel = str(action.get("selector") or "")
                if act_type == "goto" and action.get("url"):
                    page.goto(str(action["url"]), wait_until="domcontentloaded", timeout=timeout_ms)
                elif act_type == "click" and sel:
                    page.locator(sel).first.click(timeout=min(10000, timeout_ms))
                elif act_type == "fill" and sel:
                    page.locator(sel).first.fill(str(action.get("value") or ""), timeout=min(10000, timeout_ms))
                elif act_type == "press" and sel:
                    page.locator(sel).first.press(str(action.get("key") or "Enter"), timeout=min(10000, timeout_ms))
                elif act_type == "select_option" and sel:
                    page.locator(sel).first.select_option(str(action.get("value") or ""), timeout=min(10000, timeout_ms))
                elif act_type == "wait_selector" and sel:
                    page.wait_for_selector(sel, timeout=min(10000, timeout_ms))
                elif act_type == "wait_ms":
                    page.wait_for_timeout(int(action.get("ms") or 500))

            obs["final_url"] = page.url
            obs["title"] = page.title()
            obs["dir"] = page.evaluate("() => document.documentElement.getAttribute('dir') || ''") or ""
            obs["text"] = (page.evaluate("() => (document.body && document.body.innerText) || ''") or "")[:20000]
            obs["undefined_iframes"] = page.evaluate(
                """() => Array.from(document.querySelectorAll('iframe'))
                    .map(f => f.getAttribute('src') || '')
                    .filter(s => s.includes('://undefined/') || s.startsWith('https://undefined'))"""
            ) or []

            obs["mobile_checks"] = page.evaluate(
                """() => ({
                    horizontal_overflow: document.documentElement.scrollWidth > window.innerWidth + 2,
                    broken_image_count: Array.from(document.images).filter(i => i.complete && !i.naturalWidth).length,
                    video_error_count: Array.from(document.querySelectorAll('video')).filter(v => v.error).length
                })"""
            ) or {}
            for sel in check_selectors:
                try:
                    obs["visible_selectors"][sel] = page.locator(sel).first.is_visible(timeout=2000)
                except Exception:
                    obs["visible_selectors"][sel] = False

            for sel in critical_selectors:
                try:
                    occluded = page.evaluate(
                        """(selector) => {
                            const el = document.querySelector(selector);
                            if (!el) return false;
                            const rect = el.getBoundingClientRect();
                            if (rect.width === 0 || rect.height === 0) return false;
                            const topEl = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
                            return Boolean(topEl && topEl !== el && !el.contains(topEl) && !topEl.contains(el));
                        }""",
                        sel,
                    )
                    if occluded:
                        obs["occluded_selectors"].append(sel)
                except Exception as exc:
                    raise ValueError("无法确认关键操作区是否被遮挡") from exc

            try:
                obs["interactive_dom_snapshot"] = page.evaluate(
                    """() => {
                        const els = Array.from(document.querySelectorAll('a,button,input,select,textarea,[role="button"],[role="tab"],[data-testid]'));
                        const out = [];
                        for (const el of els) {
                            const rect = el.getBoundingClientRect();
                            if (rect.width <= 0 || rect.height <= 0) continue;
                            const tag = el.tagName.toLowerCase();
                            const id = el.id || '';
                            const testid = el.getAttribute('data-testid') || '';
                            const aria = el.getAttribute('aria-label') || '';
                            const role = el.getAttribute('role') || '';
                            const name = el.getAttribute('name') || '';
                            const placeholder = el.getAttribute('placeholder') || '';
                            const text = (el.innerText || el.value || '').trim().replace(/\\s+/g, ' ').slice(0, 60);
                            let cssHint = tag;
                            if (testid) cssHint = `[data-testid="${testid}"]`;
                            else if (id) cssHint = `#${id}`;
                            else if (aria) cssHint = `${tag}[aria-label="${aria}"]`;
                            else if (name) cssHint = `${tag}[name="${name}"]`;
                            else if (el.className && typeof el.className === 'string') {
                                const cls = el.className.trim().split(/\\s+/).filter(Boolean).slice(0, 2).join('.');
                                if (cls) cssHint = `${tag}.${cls}`;
                            }
                            out.push({ tag, id, data_testid: testid, role, aria_label: aria, name, placeholder, text, css_hint: cssHint });
                            if (out.length >= 40) break;
                        }
                        return out;
                    }"""
                ) or []
            except Exception:
                obs["interactive_dom_snapshot"] = []

            obs["screenshot_png"] = page.screenshot(full_page=False, type="png")
        finally:
            try:
                # Close every page before removing the read guard. Drain in-flight
                # route.fetch callbacks before Playwright stops its event loop.
                if read_boundary:
                    obs["pending_images_at_capture"] = len(pending_images)
                    for opened in context.pages:
                        if not opened.is_closed():
                            opened.close()
                    if images:
                        images.dispose()
                    context.unroute_all(behavior="wait")
            finally:
                context.close()
                browser.close()
    return obs


def capture_live_page_dom(url: str, *, headers: dict[str, str] | None = None, timeout_seconds: int = 20) -> dict[str, Any]:
    """Capture a lightweight live DOM/A11y interactive snapshot for AI Case Compilation & Self-Heal."""
    obs = _default_browser_visit(
        url,
        viewport={"width": 1440, "height": 900},
        wait_selector="",
        actions=[],
        critical_selectors=[],
        forbidden_domains=[],
        check_selectors=[],
        headers=headers or {},
        timeout_seconds=timeout_seconds,
    )
    obs.pop("screenshot_png", None)
    return {
        "url": obs.get("final_url") or url,
        "http_status": obs.get("http_status", 0),
        "title": obs.get("title", ""),
        "interactive_elements": obs.get("interactive_dom_snapshot") or [],
    }


def _admin_profile_path() -> Path:
    return Path(os.environ.get("SPORTS_QA_ADMIN_PROFILE") or (
        Path(__file__).resolve().parents[4] / "artifacts" / "sports-qa" / "admin-login-profile.private.json"
    ))


def session_account_ref(profile: AuthProfile) -> str | None:
    """An externally supplied cookie and an owned test account have different leases."""
    if (profile.kind == "cookie_state" and profile.owned_session_ref and _admin_profile_path().is_file()
            and not interpolate(profile.secret_ref, env_vars={}, runtime_vars={}, ciphertexts=profile._encrypted_secrets)):
        return profile.owned_session_ref
    return profile.secret_ref or None


def _business_code(response: httpx.Response) -> int | None:
    try:
        body = response.json()
    except ValueError:
        return None
    code = body.get("status", body.get("code")) if isinstance(body, dict) else None
    return code if type(code) is int else None


def _verified_read(response: httpx.Response, records_path: str) -> bool:
    """An empty collection is a valid authenticated response, a missing collection is not."""
    if response.status_code != 200 or _business_code(response) not in (0, 200):
        return False
    body = response.json()
    return (body.get("success", True) is True and type(body.get("status", 200)) is int
            and body.get("status", 200) == 200 and type(body.get("code", 0)) is int
            and body.get("code", 0) in (0, 200) and isinstance(json_path_get(body, records_path), list))


def _logout_verified(
    response: httpx.Response,
    probe: httpx.Response,
    *,
    api_probe: bool = False,
    invalid_token_status: int | None = None,
) -> bool:
    """A logout receipt alone cannot prove that the original credentials stopped working."""
    if not 200 <= response.status_code < 400 or (api_probe and not response.is_success):
        return False
    try:
        body = response.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict) or (
        body.get("success", True) is not True or type(body.get("status", 200)) is not int
        or body.get("status", 200) != 200 or type(body.get("code", 0)) is not int
        or body.get("code", 0) not in (0, 200)
    ):
        return False
    if api_probe and body.get("data") is False:
        return False
    if api_probe and response.status_code != 204 and not {"success", "status", "code"}.intersection(body):
        return False
    if probe.is_redirect:
        if api_probe:
            return False
        location = urlsplit(probe.headers.get("location", ""))
        return (not location.scheme or location.scheme == probe.url.scheme) and (
            not location.netloc or location.netloc == probe.url.netloc.decode()
        ) and location.path == "/login"
    denied = probe.status_code in {401, 403}
    try:
        result = probe.json()
    except ValueError:
        return denied
    if not isinstance(result, dict) or result.get("success", False) is not False:
        return False
    if api_probe and isinstance(result.get("data"), dict) and "records" in result["data"]:
        return False
    codes = [result[field] for field in ("status", "code") if field in result]
    if (api_probe and probe.status_code == 200 and invalid_token_status is not None
            and result.get("code") == invalid_token_status):
        # A project-specific status alone may also represent unrelated business failures.
        messages = [result[key] for key in ("msg", "message") if key in result]
        return (
            result.get("success") is False and result.get("data") is None and "records" not in result
            and all(type(code) is int and code == invalid_token_status for code in codes)
            and bool(messages) and all(msg == "Invalid AccessToken" for msg in messages)
        )
    return (denied or (probe.status_code == 200 and bool(codes))) and all(
        type(code) is int and code in (401, 403) for code in codes
    )


class DeclarativeScenarioRunner:
    """Executes declarative SuiteSpecs against any ProjectPackConfig."""

    def __init__(
        self,
        *,
        http_client_factory: Callable[[int], httpx.Client] | None = None,
        browser_visitor: Callable[..., dict[str, Any]] | None = None,
        evidence_reader: Reader | None = None,
        news_visitor: Callable[..., dict[str, Any]] | None = None,
        artifacts_root: Path | None = None,
    ) -> None:
        self.has_test_transport = http_client_factory is not None

        def make_client(timeout: int) -> httpx.Client:
            if http_client_factory is None:
                return httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False)
            client = http_client_factory(timeout)
            if (not isinstance(client._transport, httpx.MockTransport)
                    or any(t is not None and not isinstance(t, httpx.MockTransport) for t in client._mounts.values())):
                client.close()
                raise PermissionError("回放必须使用隔离的 HTTP 模拟传输")
            return client

        self._http_client_factory = make_client
        self._browser_visitor = browser_visitor or _default_browser_visit
        self._news_visitor = news_visitor
        self._evidence_reader = evidence_reader
        self._artifacts_root = artifacts_root

    @property
    def evidence_mode(self) -> str:
        if self.has_test_transport or self._evidence_reader is not None or self._news_visitor is not None:
            return "replay"
        return "live" if self._browser_visitor is _default_browser_visit else "replay"

    def run_suite(
        self,
        pack: ProjectPackConfig,
        suite: SuiteSpec,
        *,
        run_id: str,
        project_id: int = 0,
        lease_guard: Callable[[str], bool] | None = None,
        business_db: Any = None,
        approved_hash: str = "",
        environment: str | None = None,
        extra_vars: dict[str, Any] | None = None,
        on_step_progress: Callable[[dict[str, Any]], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
    ) -> RunExecutionResult:
        env_name = environment or suite.environment or "test"
        policy = evaluate_autonomy(pack, suite, environment=env_name, extra_vars=extra_vars)
        if "local-mock-only" in suite.tags and not self.has_test_transport:
            return RunExecutionResult("BLOCKED", 0, 0, 0, 0, summary={
                "blocked_reasons": ["模拟模板不允许网络访问"], "teardown_verified": False,
            })
        if policy.blocked_reasons or (not policy.auto_approved and approved_hash != policy.template_hash):
            return RunExecutionResult(
                "BLOCKED", 0, 0, 0, 0, summary={"blocked_reasons": [policy.reason], "teardown_verified": False},
            )
        if suite.business_plan:
            from app.qa_agent.business.regression import run_suite

            return run_suite(business_db, project_id, pack, suite, env_name, run_id, cancelled=is_cancelled,
                             factory=self._http_client_factory if self.has_test_transport else None,
                             artifacts_root=self._artifacts_root)
        env_profile = pack.environments.get(env_name)
        env_vars = env_profile.model_dump() if env_profile else {}
        runtime_vars: dict[str, Any] = {**suite.variables, **(extra_vars or {})}
        secrets: list[str] = []
        recorder = ArtifactRecorder(run_id, self._artifacts_root, secrets=secrets)
        allowed_origins = {normalize_origin(o) for o in pack.target_boundary.allowed_origins if normalize_origin(o)}
        if env_profile:
            for u in (env_profile.web_url, env_profile.api_url, env_profile.admin_url, *env_profile.extra_urls.values()):
                if normalize_origin(u):
                    allowed_origins.add(normalize_origin(u))

        cases: list[dict[str, Any]] = []
        from app.qa_agent.engine.dataset_replay import dataset_keys

        observed: dict[str, str] = {}
        datasets = dataset_keys(suite.steps)
        producers: dict[str, str] = {}
        completed: set[str] = set()
        auth_sessions: dict[str, dict[str, Any]] = {}
        recoveries = {
            step.restore.mutation: Recovery(step.restore, step.auth_profile)
            for step in suite.teardown_steps if step.restore
        }
        cancelled = False
        total_steps = len(suite.steps)

        try:
            for idx, step in enumerate(suite.steps, start=1):
                if is_cancelled and is_cancelled():
                    cancelled = True
                    break
                if on_step_progress:
                    on_step_progress(
                        {
                            "current_step": f"{step.id} · {step.title}",
                            "completed_steps": idx - 1,
                            "total_steps": total_steps,
                            "percent": round(((idx - 1) / max(1, total_steps)) * 100),
                        }
                    )
                missing = sorted(key for key in step_inputs(step) if key in producers and (
                    observed.get(key) != producers[key] or runtime_vars.get(key) in (None, "")
                ))
                # A declared producer invalidates older values even when skipped, empty or failed.
                outputs = set(step.extract)
                if step.kind == "resolve" and step.resolver_name in pack.resolvers:
                    outputs.update(pack.resolvers[step.resolver_name].bind_fields)
                producers.update(dict.fromkeys(outputs, step.id))
                if not completed.issuperset(step.depends_on) or missing:
                    reason = ("本轮未取得所需字段 " + "、".join(missing)) if missing else "前置步骤未通过"
                    cases.append({
                        "case_id": step.id, "title": step.title, "kind": step.kind, "platform": step.platform,
                        "outcome": "BLOCKED", "error_code": "MISSING_DEPENDENCY",
                        "reasons": [reason + "，不能使用预设值代替本次证据"],
                        "assertions": [], "artifact_ids": [], "duration_ms": 0,
                    })
                    if not step.continue_on_fail:
                        break
                    continue
                result = self._execute_step(
                    pack,
                    step,
                    project_id=project_id,
                    lease_guard=lease_guard,
                    observed=observed,
                    datasets=datasets,
                    recovery=recoveries.get(step.id),
                    release_after_read=bool(step.auth_profile) and all(
                        later.auth_profile != step.auth_profile
                        for later in [*suite.steps[idx:], *suite.teardown_steps]
                    ),
                    env_vars=env_vars,
                    runtime_vars=runtime_vars,
                    secrets=secrets,
                    recorder=recorder,
                    allowed_origins=allowed_origins,
                    auth_sessions=auth_sessions,
                    is_prod=bool(env_profile and env_profile.is_production),
                )
                cases.append(result)
                if result["outcome"] == "PASS":
                    completed.add(step.id)
                if on_step_progress:
                    shot_art = next(
                        (a for a in reversed(recorder.records) if a.get("step_id") == step.id and str(a.get("mime_type", "")).startswith("image/")),
                        None,
                    )
                    prog_payload: dict[str, Any] = {
                        "current_step": f"{step.id} ({result['outcome']})",
                        "completed_steps": idx,
                        "total_steps": total_steps,
                        "percent": round((idx / max(1, total_steps)) * 100),
                    }
                    if shot_art:
                        prog_payload["latest_screenshot_artifact_id"] = shot_art["id"]
                    on_step_progress(prog_payload)
                if result["outcome"] in {"FAIL", "BLOCKED"} and not step.continue_on_fail:
                    break
        finally:
            # Guaranteed teardown steps & auth session logout cleanup
            teardown_results: list[dict[str, Any]] = []
            for tstep in suite.teardown_steps:
                recovery = recoveries.get(tstep.restore.mutation) if tstep.restore else None
                if not recovery or not recovery.attempted:
                    continue
                try:
                    teardown_results.append(
                        self._execute_step(
                            pack,
                            tstep,
                            project_id=project_id,
                            lease_guard=lease_guard,
                            observed=observed,
                            recovery=recovery,
                            env_vars=env_vars,
                            runtime_vars=runtime_vars,
                            secrets=secrets,
                            recorder=recorder,
                            allowed_origins=allowed_origins,
                            auth_sessions=auth_sessions,
                            is_prod=bool(env_profile and env_profile.is_production),
                        )
                    )
                except Exception as exc:
                    teardown_results.append({"case_id": tstep.id, "outcome": "FAIL", "error": type(exc).__name__})
            cleanup_summary = self._cleanup_auth_sessions(
                pack, auth_sessions, env_vars, runtime_vars, secrets, recorder, lease_guard=lease_guard
            )

        rejected_writes = {s.id for s in suite.steps if s.expect_rejection}
        rejection_verified = all(
            c.get("error_code") not in {"RESTORATION_UNVERIFIED", "NETWORK_ERROR"}
            for c in cases if c["case_id"] in rejected_writes
        )
        teardown_verified = rejection_verified and all(tr.get("outcome") == "PASS" for tr in teardown_results) and all(
            rec.verified for rec in recoveries.values() if rec.attempted
        )
        cleanup_failed = any(c.get("logout_verified") is False for c in cleanup_summary)
        if not teardown_verified or cleanup_failed:
            reasons = []
            if not teardown_verified:
                reasons.append("回滚后未能确认原始状态")
            if cleanup_failed:
                reasons.append("临时会话退出未验证")
            cases.append({
                "case_id": "CLEANUP", "title": "回滚与会话回收", "kind": "cleanup", "platform": "api",
                "outcome": "BLOCKED", "error_code": "CLEANUP_UNVERIFIED", "reasons": reasons,
                "assertions": [], "artifact_ids": [], "duration_ms": 0,
            })
        passed = sum(1 for c in cases if c["outcome"] == "PASS")
        failed = sum(1 for c in cases if c["outcome"] == "FAIL")
        blocked = sum(1 for c in cases if c["outcome"] == "BLOCKED")
        total = len(cases)
        if cancelled:
            overall = "CANCELED"
        elif total == 0:
            overall = "BLOCKED"
        elif failed > 0:
            overall = "FAIL"
        elif any(c.get("error_code") == "ENTITY_JOIN_BLOCKED" for c in cases):
            # Fetches are prerequisites. A failed prerequisite cannot substitute for the join.
            overall = "BLOCKED"
        elif not teardown_verified or cleanup_failed:
            overall = "BLOCKED"
        elif blocked > 0:
            overall = "PARTIAL" if passed > 0 else "BLOCKED"
        else:
            overall = "PASS"

        flows = {s.patrol_config.verification for s in suite.steps if s.patrol_config and s.patrol_config.verification}
        plan_summary: dict[str, Any] = {}
        if flows:
            targets = stored_targets(extra_vars or {})
            for case in cases:
                target = (case.get("detail") or {}).get("target") or {}
                if target.get("news_id"):
                    targets["news_id"] = target["news_id"]
                    targets["news_record_id"] = target["record_id"]
                    if "news_variant_refs" in target:
                        targets["news_variant_refs"] = target["news_variant_refs"]
                    targets["sites"] = target["sites"]
                    targets["clients"] = target["clients"]
                    targets.pop("site", None)
                    targets.pop("node", None)
            plan_summary = {
                "goal_suites": [sid for sid, (_, flow) in FLOW_RULES.items() if flow in flows],
                "targets": targets,
                "review": [s.title for s in suite.steps if s.kind == "review"],
            }
        return RunExecutionResult(
            outcome=overall,
            total_cases=total,
            passed_cases=passed,
            failed_cases=failed,
            blocked_cases=blocked,
            cases=cases,
            artifacts=recorder.records,
            summary={
                **plan_summary,
                "evidence_mode": self.evidence_mode,
                "verification_version": stable_digest([
                    env_vars, [s.model_dump(mode="json") for s in suite.steps],
                    pack.suites["multi-site-i18n"].model_dump(mode="json")
                    if "news_visibility" in flows and "multi-site-i18n" in pack.suites else None,
                ]),
                "pack_slug": pack.slug,
                "suite_id": suite.suite_id,
                "environment": env_name,
                "vars_bound": sorted(runtime_vars.keys()),
                "auth_cleanup": cleanup_summary,
                "teardown_count": len(teardown_results),
                "teardown_verified": teardown_verified,
                "teardown_results": teardown_results,
                "recovery": [rec.summary() for rec in recoveries.values() if rec.attempted],
                "canceled": cancelled,
                "goals": [
                    {"id": s.id, "title": s.title, "outcome": next(
                        (c["outcome"] for c in cases if c["case_id"] == s.id), "NOT_RUN"
                    )}
                    for s in suite.steps
                ],
                "spec_digest": stable_digest(suite.model_dump(mode="json")),
            },
        )

    def _ensure_auth(
        self,
        pack: ProjectPackConfig,
        profile_name: str,
        *,
        project_id: int,
        env_vars: dict[str, Any],
        runtime_vars: dict[str, Any],
        secrets: list[str],
        recorder: ArtifactRecorder,
        auth_sessions: dict[str, dict[str, Any]],
    ) -> dict[str, str]:
        if not profile_name:
            return {}
        if profile_name in auth_sessions:
            return dict(auth_sessions[profile_name].get("headers") or {})
        profile: AuthProfile | None = pack.auth_profiles.get(profile_name)
        if profile is None:
            raise PermissionError("未配置该认证角色")
        if env_vars.get("is_production") or env_vars.get("name") not in profile.environments:
            raise PermissionError("当前环境不能使用该认证模板")
        if profile.kind == "bearer":
            # Dedicated credentials are sent only by the origin-pinned read adapter.
            raise PermissionError("该只读令牌仅允许访问已绑定的业务检查接口")
        if profile.secret_ref:
            secret_val = interpolate(profile.secret_ref, ciphertexts=profile._encrypted_secrets, env_vars=env_vars, runtime_vars=runtime_vars, secrets_collector=secrets)
            from app.core.target_env import is_primary_pack

            if (not secret_val and profile.kind == "cookie_state" and profile.owned_session_ref and profile_name == "admin_test"
                    and is_primary_pack(pack.slug) and env_vars.get("name") == "test" and project_id):
                # Auto-acquire ephemeral admin session cookie from local private profile (and always logout in finally)
                admin_url = str(env_vars.get("admin_url") or "").rstrip("/")
                private_profile = _admin_profile_path()
                if admin_url and private_profile.is_file():
                    try:
                        pinfo = json.loads(private_profile.read_text(encoding="utf-8-sig"))
                        if (not isinstance(pinfo, dict) or pinfo.get("origin") != admin_url
                                or pinfo.get("project_id") != project_id or admin_url != normalize_origin(admin_url)
                                or admin_url not in pack.target_boundary.allowed_origins
                                or admin_url in pack.target_boundary.prod_origins):
                            raise PermissionError("临时登录配置不属于当前项目及测试环境")
                        ucode = str(pinfo.get("user_code") or "").strip()
                        scode = str(pinfo.get("sms_code") or "").strip()
                        if ucode:
                            secrets.extend([v for v in (ucode, scode) if len(v) >= 4])
                            login_hdrs = {"Referer": f"{admin_url}/main", "User-Agent": "Mozilla/5.0"}
                            with self._http_client_factory(20) as client:
                                client.get(f"{admin_url}/login", headers=login_hdrs, follow_redirects=False)
                                resp = client.post(f"{admin_url}/login", data={"userCode": ucode, "smsCode": scode},
                                                   headers=login_hdrs, follow_redirects=False)
                                try:
                                    ljson = resp.json()
                                except ValueError:
                                    ljson = {}
                                if resp.status_code == 200 and ljson.get("success") is True and client.cookies:
                                    cookie_pairs = []
                                    for ck, cv in client.cookies.items():
                                        if len(str(cv)) >= 8:
                                            secrets.append(str(cv))
                                        cookie_pairs.append(f"{ck}={cv}")
                                    ephemeral_cookie = "; ".join(cookie_pairs)
                                    headers = interpolate(profile.headers, ciphertexts=profile._encrypted_secrets, env_vars=env_vars, runtime_vars=runtime_vars, secrets_collector=secrets)
                                    headers["Cookie"] = ephemeral_cookie
                                    if profile.referer:
                                        headers["Referer"] = interpolate(profile.referer, ciphertexts=profile._encrypted_secrets, env_vars=env_vars, runtime_vars=runtime_vars)
                                    auth_sessions[profile_name] = {"profile": profile, "headers": headers, "logged_in": True}
                                    recorder.save_json(f"auth_{profile_name}", "ephemeral_login.json", "auth", {"url": f"{admin_url}/login", "status": resp.status_code, "success": True})
                                    return headers
                    except (ValueError, OSError, httpx.HTTPError) as exc:
                        raise PermissionError("后台临时会话不可用") from exc
            if not secret_val:
                raise PermissionError(f"AUTH_SECRET_MISSING: {profile.secret_ref} is not configured in environment")

        headers = interpolate(profile.headers, ciphertexts=profile._encrypted_secrets, env_vars=env_vars, runtime_vars=runtime_vars, secrets_collector=secrets)
        if profile.referer:
            headers["Referer"] = interpolate(profile.referer, ciphertexts=profile._encrypted_secrets, env_vars=env_vars, runtime_vars=runtime_vars)

        if not profile.login_url:
            auth_sessions[profile_name] = {"profile": profile, "headers": headers, "logged_in": False}
            return headers

        if "${SECRET:" in profile.login_url:
            raise PermissionError("登录地址不能包含凭证")
        login_url = interpolate(profile.login_url, env_vars=env_vars, runtime_vars=runtime_vars)
        origin = normalize_origin(login_url)
        trusted = {normalize_origin(env_vars.get(k) or "") for k in ("api_url", "admin_url", "web_url")}
        if (not origin or origin not in trusted or urlsplit(login_url).scheme not in {"http", "https"}
                or origin in {normalize_origin(v) for v in pack.target_boundary.prod_origins}
                or _matches_denied_path(login_url, pack.target_boundary.denied_paths)):
            raise PermissionError("登录地址不在当前环境的允许范围内")
        payload = interpolate(profile.payload_template, ciphertexts=profile._encrypted_secrets, env_vars=env_vars, runtime_vars=runtime_vars, secrets_collector=secrets)
        login_params = interpolate(profile.login_params, ciphertexts=profile._encrypted_secrets, env_vars=env_vars, runtime_vars={}, secrets_collector=secrets)
        if login_params and not all(login_params.values()):
            raise PermissionError("登录所需的账号凭据不完整")
        with self._http_client_factory(20) as client:
            try:
                resp = client.request(profile.method.upper(), login_url, headers=headers, params=login_params or None,
                                      json=payload if payload else None, follow_redirects=False)
            except httpx.HTTPError as exc:
                raise PermissionError("登录请求失败") from exc
            recorder.save_json(f"auth_{profile_name}", "login.json", "auth", {"url": login_url, "status": resp.status_code})
            if not 200 <= resp.status_code < 300:
                raise PermissionError(f"AUTH_LOGIN_FAILED: HTTP {resp.status_code} at {login_url}")
            token = ""
            try:
                body = resp.json()
                token = str(json_path_get(body, profile.token_path) or "") if profile.token_path else ""
            except ValueError:
                body = {}
            if (not isinstance(body, dict) or body.get("success") is False
                    or body.get("status", 200) != 200 or body.get("code", 0) not in (0, 200)
                    or (profile.token_path and not token)):
                raise PermissionError("登录业务状态或会话标识无效")
            if token:
                secrets.append(token)
                headers[profile.token_header] = f"{profile.token_prefix}{token}"
                auth_sessions[profile_name] = {"profile": profile, "headers": headers, "logged_in": True}
            if profile.user_id_path:
                uid = json_path_get(body, profile.user_id_path)
                if not uid:
                    raise PermissionError("登录响应缺少用户标识")
                headers.update({"uid": str(uid), "accessToken": token})
            cookies = dict(resp.cookies)
            if cookies:
                for v in cookies.values():
                    if len(str(v)) >= 8:
                        secrets.append(str(v))
                headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())

        auth_sessions[profile_name] = {"profile": profile, "headers": headers, "logged_in": True}
        return headers

    def _check_session_access(
        self, profile: AuthProfile, verify_url: str, session_headers: dict[str, str],
    ) -> httpx.Response:
        # Always send the original credentials without a logout response's cookies.
        with self._http_client_factory(15) as client:
            return client.request(
                profile.verify_method, verify_url, headers=session_headers,
                params=profile.verify_params or None, follow_redirects=False,
            )

    def _cleanup_auth_sessions(
        self,
        pack: ProjectPackConfig,
        auth_sessions: dict[str, dict[str, Any]],
        env_vars: dict[str, Any],
        runtime_vars: dict[str, Any],
        secrets: list[str],
        recorder: ArtifactRecorder,
        *,
        lease_guard: Callable[[str], bool] | None = None,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for name, state in auth_sessions.items():
            if "early_cleanup" in state:
                results.extend(state["early_cleanup"])
                continue
            profile: AuthProfile = state["profile"]
            if not state.get("logged_in"):
                results.append({"profile": name, "ownership": "external", "logout_verified": None})
                continue
            if not profile.cleanup_required and profile.kind == "anonymous_http":
                continue
            if not profile.logout_url or not profile.verify_url or (lease_guard and not lease_guard(name)):
                results.append({"profile": name, "ownership": "platform", "logout_verified": False,
                                "reason": "缺少登出/验证入口或租约已失效"})
                continue
            logout_url = interpolate(profile.logout_url, ciphertexts=profile._encrypted_secrets, env_vars=env_vars, runtime_vars=runtime_vars)
            verify_url = interpolate(profile.verify_url, ciphertexts=profile._encrypted_secrets, env_vars=env_vars, runtime_vars={})
            record: dict[str, Any] = {"profile": name, "ownership": "platform", "logout_verified": False}
            session_headers = dict(state.get("headers") or {})
            if profile.verify_records_path:
                session_headers = {**pack.target_boundary.default_headers, **session_headers}

            if profile.verify_records_path:
                record["baseline_verified"] = False
                try:
                    before = self._check_session_access(profile, verify_url, session_headers)
                    record.update(baseline_status=before.status_code, baseline_business=_business_code(before),
                                  baseline_verified=_verified_read(before, profile.verify_records_path))
                except Exception as exc:
                    # Even an unavailable baseline must not suppress logout.
                    record["baseline_error"] = type(exc).__name__
            try:
                if profile.verify_records_path and lease_guard and not lease_guard(name):
                    raise PermissionError("会话租约已失效")
                with self._http_client_factory(15) as client:
                    method = "GET" if profile.kind == "cookie_state" else "POST"
                    resp = client.request(method, logout_url, headers=session_headers, follow_redirects=False)
                record.update(status_code=resp.status_code, logout_business=_business_code(resp))
                probe = self._check_session_access(profile, verify_url, session_headers)
                record.update(probe_status=probe.status_code, probe_business=_business_code(probe))
                record["logout_verified"] = record.get("baseline_verified", True) and _logout_verified(
                    resp, probe, api_probe=bool(profile.verify_records_path),
                    invalid_token_status=profile.verify_invalid_token_status,
                )
                if not record["logout_verified"]:
                    record["reason"] = ("退出前未确认受保护数据可读" if not record.get("baseline_verified", True)
                                        else "未确认退出成功且旧会话被拒绝")
            except Exception as exc:
                record["error"] = type(exc).__name__
            recorder.save_json(f"cleanup_{name}", "logout.json", "auth_cleanup", record)
            results.append(record)
        return results

    def _execute_step(
        self,
        pack: ProjectPackConfig,
        step: StepSpec,
        *,
        project_id: int,
        lease_guard: Callable[[str], bool] | None,
        observed: dict[str, str],
        recovery: Recovery | None,
        env_vars: dict[str, Any],
        runtime_vars: dict[str, Any],
        secrets: list[str],
        recorder: ArtifactRecorder,
        allowed_origins: set[str],
        auth_sessions: dict[str, dict[str, Any]],
        is_prod: bool,
        datasets: dict | None = None,
        release_after_read: bool = False,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            if step.auth_profile and step.auth_profile != "anonymous_web" and (
                (lease_guard is None and not self.has_test_transport)
                or (lease_guard is not None and not lease_guard(step.auth_profile))
            ):
                raise PermissionError("账号未注册或租约已失效，未发送请求")
            auth_headers = self._ensure_auth(
                pack,
                step.auth_profile,
                project_id=project_id,
                env_vars=env_vars,
                runtime_vars=runtime_vars,
                secrets=secrets,
                recorder=recorder,
                auth_sessions=auth_sessions,
            )
        except PermissionError as exc:
            return {
                "case_id": step.id,
                "title": step.title,
                "kind": step.kind,
                "platform": step.platform,
                "outcome": "BLOCKED",
                "error_code": "AUTH_UNAVAILABLE",
                "reasons": [str(exc)],
                "assertions": [],
                "artifact_ids": [],
                "duration_ms": round((time.perf_counter() - started) * 1000),
            }

        if step.kind == "resolve":
            out = self._run_resolve(pack, step, env_vars, runtime_vars, secrets, auth_headers, recorder)
        elif step.kind == "http":
            try:
                if is_mutation(pack, step) and not recovery and not step.expect_rejection:
                    raise ValueError("写入缺少回读模板")
                if recovery:
                    if not step.auth_profile or step.auth_profile != recovery.profile:
                        raise ValueError("回读和执行角色不一致")
                    snapshot = recovery.snapshot(pack, env_vars, auth_headers, self._http_client_factory)
                    if step.restore:
                        if not recovery.should_compensate(snapshot, runtime_vars):
                            return {"case_id": step.id, "outcome": "PASS", "compensation": "unchanged"}
                    else:
                        recovery.prepare(snapshot, runtime_vars)
                if step.auth_profile and lease_guard and not lease_guard(step.auth_profile):
                    raise ValueError("请求前租约失效")
                out = self._run_http(pack, step, env_vars, runtime_vars, secrets, auth_headers, recorder, allowed_origins, datasets)
                if recovery and step.restore:
                    restored = recovery.snapshot(pack, env_vars, auth_headers, self._http_client_factory)
                    recovery.verified = restored == recovery.initial and out["outcome"] == "PASS"
                    if not recovery.verified:
                        raise ValueError("回滚后原状态未恢复")
                elif recovery:
                    recovery.bind((out.get("detail") or {}).get("extracted") or {})
                elif step.expect_rejection and not out.pop("rejected", False):
                    raise ValueError("未证实写入被拒绝")
            except (ValueError, httpx.HTTPError, KeyError) as exc:
                out = {"outcome": "BLOCKED", "error_code": "RESTORATION_UNVERIFIED",
                       "reasons": [f"无法核销变更，需复核初态、变更键与回读（{type(exc).__name__}）"],
                       "assertions": [], "artifact_ids": []}
        elif step.kind == "browser":
            out = self._run_browser(pack, step, env_vars, runtime_vars, secrets, auth_headers, recorder, allowed_origins)
        elif step.kind == "admin_menu_patrol":
            out = self._run_admin_menu_patrol(pack, step, env_vars, runtime_vars, auth_headers, recorder)
        elif step.kind == "matrix_patrol":
            out = self._run_matrix_patrol(pack, step, env_vars, runtime_vars, auth_headers, recorder, is_prod)
        elif step.kind == "ads_compliance":
            out = self._run_ads_compliance(pack, step, env_vars, runtime_vars, auth_headers, recorder, allowed_origins)
        elif step.kind == "review":
            out = {"outcome": "BLOCKED", "error_code": "REVIEW_REQUIRED",
                   "reasons": [step.title], "assertions": [], "artifact_ids": []}
        elif step.kind == "cross_end_check" and step.patrol_config and step.patrol_config.verification:
            def finish_admin_read() -> None:
                # No need to keep the temporary admin session open while waiting for public browsers.
                name = step.auth_profile
                if release_after_read and name in auth_sessions:
                    cleanup = self._cleanup_auth_sessions(
                        pack, {name: auth_sessions[name]}, env_vars, runtime_vars, secrets, recorder,
                        lease_guard=lease_guard,
                    )
                    auth_sessions[name] = {"early_cleanup": cleanup}
                    auth_headers.clear()

            out = verify(
                pack, step, run_id=recorder.run_id, project_id=project_id, environment=env_vars.get("name", ""),
                params=runtime_vars, auth=auth_headers, factory=self._http_client_factory,
                visitor=self._news_visitor, reader=self._evidence_reader, after_admin=finish_admin_read,
            )
            artifact = recorder.save_json(step.id, "verification.json", "business_observations", out)
            out["artifact_ids"] = [artifact["id"]]
        elif step.kind == "cross_end_check":
            from app.qa_agent.engine.dataset_replay import ENTITY_PAIR, replay_pair

            if step.patrol_config and step.patrol_config.entity_type == ENTITY_PAIR:
                out = replay_pair(step, datasets or {}, recorder)
            else:
                out = self._run_cross_end_check(step, runtime_vars, recorder, observed)
        else:
            out = {"outcome": "BLOCKED", "error_code": "UNSUPPORTED_KIND", "reasons": [f"Unknown kind {step.kind}"], "assertions": [], "artifact_ids": []}

        if step.kind in {"http", "browser", "resolve"}:
            detail = out.get("detail") or {}
            bound = detail.get("bound") if detail.get("candidate_count") else detail.get("extracted")
            for key in set(step.extract) | set(bound or {}):
                observed.pop(key, None)
                if out["outcome"] == "PASS" and key in (bound or {}):
                    observed[key] = step.id
        out.update(
            {
                "case_id": step.id,
                "title": step.title,
                "kind": step.kind,
                "platform": step.platform,
                "oracle_ref": step.oracle_ref,
                "duration_ms": round((time.perf_counter() - started) * 1000),
            }
        )
        return out

    def _run_resolve(
        self,
        pack: ProjectPackConfig,
        step: StepSpec,
        env_vars: dict[str, Any],
        runtime_vars: dict[str, Any],
        secrets: list[str],
        auth_headers: dict[str, str],
        recorder: ArtifactRecorder,
    ) -> dict[str, Any]:
        spec: ResolverSpec | None = pack.resolvers.get(step.resolver_name)
        if spec is None:
            return {"outcome": "BLOCKED", "error_code": "RESOLVER_NOT_FOUND", "reasons": [f"Missing resolver {step.resolver_name}"], "assertions": [], "artifact_ids": []}
        if spec.kind == "static":
            runtime_vars.update(spec.static_values)
            art = recorder.save_json(step.id, "resolved.json", "resolver", {"bound": spec.static_values})
            return {"outcome": "PASS", "reasons": [], "assertions": [], "artifact_ids": [art["id"]], "detail": {"bound": spec.static_values}}

        url = interpolate(spec.url, env_vars=env_vars, runtime_vars=runtime_vars, secrets_collector=secrets)
        headers = {**pack.target_boundary.default_headers, **spec.headers, **auth_headers}
        headers = interpolate(headers, env_vars=env_vars, runtime_vars=runtime_vars, secrets_collector=secrets)
        tz = ZoneInfo(spec.timezone or "Asia/Shanghai")
        now_local = datetime.now(tz)

        offsets = [0] + [d for d in range(-spec.midnight_fallback_days, spec.midnight_fallback_days + 1) if d != 0] if spec.date_param else [0]
        last_error = ""
        for offset in offsets:
            params = interpolate(spec.params, env_vars=env_vars, runtime_vars=runtime_vars)
            if spec.date_param:
                params[spec.date_param] = (now_local + timedelta(days=offset)).strftime(spec.date_format)
            try:
                with self._http_client_factory(step.timeout_seconds) as client:
                    resp = client.request(spec.method.upper(), url, params=params, headers=headers)
                if resp.status_code >= 400:
                    last_error = f"HTTP {resp.status_code} from {url}"
                    continue
                if len(resp.content) > pack.target_boundary.max_response_bytes:
                    return {"outcome": "BLOCKED", "error_code": "RESPONSE_TRUNCATED", "reasons": ["Resolver response exceeded budget"], "assertions": [], "artifact_ids": []}
                payload = resp.json()
                raw_items = json_path_get(payload, spec.items_path)
                candidates = _collect_nested_items(raw_items, spec.nested_list_key)
                matched = [c for c in candidates if _matches_filters(c, spec.filters)]
                if matched:
                    picked = matched[0]
                    bound = {var_name: json_path_get(picked, field_path) for var_name, field_path in spec.bind_fields.items()}
                    if any(v in (None, "") for v in bound.values()):
                        last_error = "样本缺少本轮依赖的字段"
                        continue
                    runtime_vars.update(bound)
                    art = recorder.save_json(step.id, "resolved.json", "resolver", {"url": url, "params": params, "candidate_count": len(matched), "bound": bound})
                    return {"outcome": "PASS", "reasons": [], "assertions": [], "artifact_ids": [art["id"]], "detail": {"bound": bound, "candidate_count": len(matched)}}
                last_error = f"No matching item found among {len(candidates)} rows (date offset={offset})"
            except Exception as exc:
                last_error = str(exc)

        art = recorder.save_json(step.id, "resolver_empty.json", "resolver", {"url": url, "error": last_error})
        return {"outcome": "BLOCKED", "error_code": "DYNAMIC_DATA_UNAVAILABLE", "reasons": [last_error], "assertions": [], "artifact_ids": [art["id"]]}

    def _run_http(
        self,
        pack: ProjectPackConfig,
        step: StepSpec,
        env_vars: dict[str, Any],
        runtime_vars: dict[str, Any],
        secrets: list[str],
        auth_headers: dict[str, str],
        recorder: ArtifactRecorder,
        allowed_origins: set[str],
        datasets: dict | None = None,
    ) -> dict[str, Any]:
        from app.qa_agent.engine.evidence_policy import response_rejected

        url = interpolate(step.url, env_vars=env_vars, runtime_vars=runtime_vars, secrets_collector=secrets)
        params = interpolate(step.params, env_vars=env_vars, runtime_vars=runtime_vars, secrets_collector=secrets)
        body = interpolate(step.json_body, env_vars=env_vars, runtime_vars=runtime_vars, secrets_collector=secrets) if step.json_body is not None else None
        headers = {**pack.target_boundary.default_headers, **step.headers, **auth_headers}
        headers = interpolate(headers, env_vars=env_vars, runtime_vars=runtime_vars, secrets_collector=secrets)
        art_ids: list[str] = []

        t0 = time.perf_counter()
        origin = normalize_origin(url)
        if (not origin or origin not in allowed_origins or (step.auth_profile and
                origin != normalize_origin(env_vars.get("admin_url" if
                    pack.auth_profiles[step.auth_profile].kind == "cookie_state" else "api_url", "")))):
            return {"outcome": "BLOCKED", "error_code": "ORIGIN_MISMATCH", "reasons": ["请求地址与授权环境不符"],
                    "assertions": [], "artifact_ids": []}
        try:
            with self._http_client_factory(step.timeout_seconds) as client:
                resp = client.request(step.method.upper(), url, params=params or None, json=body, headers=headers,
                                      follow_redirects=False)
        except Exception as exc:
            art = recorder.save_json(step.id, "http_error.json", "http_error", {"url": url, "method": step.method, "error": type(exc).__name__})
            return {"outcome": "BLOCKED", "error_code": "NETWORK_ERROR", "reasons": [type(exc).__name__], "assertions": [], "artifact_ids": [art["id"]]}

        latency_ms = round((time.perf_counter() - t0) * 1000)
        truncated = len(resp.content) > pack.target_boundary.max_response_bytes
        raw_text = resp.text[: min(len(resp.text), 200000)]
        try:
            body_json = resp.json() if not truncated else None
        except ValueError:
            body_json = None

        req_art = recorder.save_json(step.id, "request.json", "http_request", {"method": step.method, "url": url, "params": params, "headers": headers, "json": body})
        resp_art = recorder.save_json(step.id, "response.json", "http_response", {"status_code": resp.status_code, "latency_ms": latency_ms, "truncated": truncated, "body": body_json if body_json is not None else raw_text[:4000]})
        art_ids.extend([req_art["id"], resp_art["id"]])

        extracted: dict[str, Any] = {}
        if body_json is not None:
            for var_key, jpath in step.extract.items():
                val = json_path_get(body_json, jpath)
                if val is not None:
                    runtime_vars[var_key] = val
                    extracted[var_key] = val

        assertions = [
            _evaluate_assertion(
                a.model_copy(
                    update={
                        "expected": interpolate(a.expected, env_vars=env_vars, runtime_vars=runtime_vars),
                        "path": interpolate(a.path, env_vars=env_vars, runtime_vars=runtime_vars) if a.path else a.path,
                    }
                ),
                status_code=resp.status_code,
                body_json=body_json,
                body_text=raw_text,
                body_truncated=truncated,
                latency_ms=latency_ms,
                allowed_origins=allowed_origins,
            )
            for a in step.assertions
        ]
        if not assertions:
            return {"outcome": "BLOCKED", "error_code": "MISSING_ASSERTIONS",
                    "reasons": ["未配置可验证断言"], "assertions": [], "artifact_ids": art_ids}
        failed_asserts = [a for a in assertions if a["status"] != "PASS"]
        if (datasets is not None and step.id in datasets and resp.is_success and not failed_asserts
                and body_json is not None and not response_rejected(body_json)):
            key = stable_digest([step.auth_profile, step.method, url, params, body])
            datasets[step.id] = (key, redact(body_json, known_secrets=secrets))
        return {
            "rejected": resp.status_code in (400, 422) or (isinstance(body_json, dict) and
                         (body_json.get("status") in (400, 422) or body_json.get("code") in (400, 422))),
            "outcome": "FAIL" if failed_asserts else "PASS",
            "error_code": "ASSERTION_FAILED" if failed_asserts else "",
            "reasons": [a["error"] for a in failed_asserts],
            "assertions": assertions,
            "artifact_ids": art_ids,
            "detail": {"url": url, "status_code": resp.status_code, "latency_ms": latency_ms, "extracted": extracted},
        }

    def _run_browser(
        self,
        pack: ProjectPackConfig,
        step: StepSpec,
        env_vars: dict[str, Any],
        runtime_vars: dict[str, Any],
        secrets: list[str],
        auth_headers: dict[str, str],
        recorder: ArtifactRecorder,
        allowed_origins: set[str],
    ) -> dict[str, Any]:
        url = interpolate(step.url, env_vars=env_vars, runtime_vars=runtime_vars, secrets_collector=secrets)
        headers = {**step.headers, **auth_headers}
        headers = interpolate(headers, env_vars=env_vars, runtime_vars=runtime_vars, secrets_collector=secrets)
        check_selectors = [a.path for a in step.assertions if a.kind == "selector_visible" and a.path]
        critical_selectors = [a.path for a in step.assertions if a.kind == "no_element_occlusion" and a.path]
        forbidden_domains: list[str] = []
        for a in step.assertions:
            if a.kind == "no_popup_domains" and isinstance(a.expected, list):
                forbidden_domains.extend([str(d) for d in a.expected])

        client_target = str(runtime_vars.get("client_target") or env_vars.get("client_target") or "desktop_chromium").strip()
        try:
            if client_target not in {"", "desktop", "desktop_chromium", "web"}:
                from app.qa_agent.mobile_devices import visit_browser_on_client

                obs = visit_browser_on_client(
                    url,
                    client_target=client_target,
                    desktop_visitor=self._browser_visitor,
                    owner=f"suite:{recorder.run_id}",
                    viewport=step.viewport,
                    wait_selector=step.wait_selector,
                    actions=interpolate(step.actions, env_vars=env_vars, runtime_vars=runtime_vars, secrets_collector=secrets),
                    critical_selectors=critical_selectors,
                    forbidden_domains=forbidden_domains,
                    check_selectors=check_selectors,
                    headers=headers,
                    read_boundary=pack.target_boundary,
                    read_api=normalize_origin(env_vars.get("api_url", "")),
                    timeout_seconds=step.timeout_seconds,
                )
            else:
                obs = self._browser_visitor(
                    url,
                    read_boundary=pack.target_boundary,
                    read_api=normalize_origin(env_vars.get("api_url", "")),
                    viewport=step.viewport,
                    wait_selector=step.wait_selector,
                    actions=interpolate(step.actions, env_vars=env_vars, runtime_vars=runtime_vars, secrets_collector=secrets),
                    critical_selectors=critical_selectors,
                    forbidden_domains=forbidden_domains,
                    check_selectors=check_selectors,
                    headers=headers,
                    timeout_seconds=step.timeout_seconds,
                )
        except Exception as exc:
            art = recorder.save_json(
                step.id,
                "browser_error.json",
                "browser_error",
                {"url": url, "client_target": client_target, "error": type(exc).__name__, "detail": str(exc)[:300]},
            )
            return {
                "outcome": "BLOCKED",
                "error_code": "BROWSER_ERROR",
                "reasons": [str(exc)[:200] or type(exc).__name__],
                "assertions": [],
                "artifact_ids": [art["id"]],
            }

        art_ids: list[str] = []
        png = obs.pop("screenshot_png", b"")
        if png:
            shot = recorder.save_bytes(step.id, "screenshot.png", "screenshot", "image/png", png)
            art_ids.append(shot["id"])
        obs_art = recorder.save_json(step.id, "browser_obs.json", "browser_observation", obs)
        art_ids.append(obs_art["id"])
        if obs.get("blocked_methods"):
            return {"outcome": "BLOCKED", "error_code": "BROWSER_READ_ONLY", "reasons": ["页面请求超出只读范围"],
                    "assertions": [], "artifact_ids": art_ids}

        assertions = [
            _evaluate_assertion(
                a.model_copy(
                    update={
                        "expected": interpolate(a.expected, env_vars=env_vars, runtime_vars=runtime_vars),
                        "path": interpolate(a.path, env_vars=env_vars, runtime_vars=runtime_vars) if a.path else a.path,
                    }
                ),
                status_code=obs.get("http_status"),
                body_text=obs.get("text", ""),
                browser_obs=obs,
                allowed_origins=allowed_origins,
            )
            for a in step.assertions
        ]
        if not assertions:
            return {"outcome": "BLOCKED", "error_code": "MISSING_ASSERTIONS",
                    "reasons": ["未配置可验证断言"], "assertions": [], "artifact_ids": art_ids}
        failed_asserts = [a for a in assertions if a["status"] != "PASS"]
        return {
            "outcome": "FAIL" if failed_asserts else "PASS",
            "error_code": "BROWSER_ASSERTION_FAILED" if failed_asserts else "",
            "reasons": [a["error"] for a in failed_asserts],
            "assertions": assertions,
            "artifact_ids": art_ids,
            "detail": {
                "url": url, "final_url": obs.get("final_url"), "http_status": obs.get("http_status"),
                "title": obs.get("title"), "blocked_resources": obs.get("blocked_resources", {}),
                "policy_abort_errors": obs.get("policy_abort_errors", 0),
                "pending_images_at_capture": obs.get("pending_images_at_capture", 0),
                "client_target": client_target,
                "http_observed": obs.get("http_observed", True),
                "console_observed": obs.get("console_observed", "console_errors" in obs),
                "network_observed": obs.get("network_observed", "failed_requests" in obs),
                "console_error_count": len(obs.get("console_errors") or []),
                "failed_request_count": len(obs.get("failed_requests") or []),
                "undefined_iframe_count": len(obs["undefined_iframes"]) if "undefined_iframes" in obs else None,
                "client_evidence": obs.get("client_evidence"),
                "mobile_checks": obs.get("mobile_checks"),
            },
        }

    def _run_admin_menu_patrol(
        self,
        pack: ProjectPackConfig,
        step: StepSpec,
        env_vars: dict[str, Any],
        runtime_vars: dict[str, Any],
        auth_headers: dict[str, str],
        recorder: ArtifactRecorder,
    ) -> dict[str, Any]:
        cfg = step.patrol_config
        if not cfg or (not cfg.menus and not cfg.nav_api_url):
            return {"outcome": "BLOCKED", "error_code": "EMPTY_PATROL_CONFIG", "reasons": ["No admin menus configured"], "assertions": [], "artifact_ids": []}
        base_url = interpolate(cfg.admin_base_url or env_vars.get("admin_url", ""), env_vars=env_vars, runtime_vars=runtime_vars).rstrip("/")
        menus = list(cfg.menus[: cfg.max_menus])
        menu_results: list[dict[str, Any]] = []
        failed_items: list[str] = []
        admin_origin = normalize_origin(env_vars.get("admin_url", ""))
        discovery = "configured"

        def trusted_admin(url: str) -> bool:
            return bool(admin_origin and normalize_origin(url) == admin_origin
                        and admin_origin in pack.target_boundary.allowed_origins
                        and admin_origin not in pack.target_boundary.prod_origins)

        with self._http_client_factory(step.timeout_seconds) as client:
            if cfg.nav_api_url:
                nav_url = interpolate(cfg.nav_api_url, env_vars=env_vars, runtime_vars=runtime_vars)
                if not trusted_admin(nav_url) or _matches_denied_path(nav_url, pack.target_boundary.denied_paths):
                    return {"outcome": "BLOCKED", "error_code": "ADMIN_ORIGIN_MISMATCH",
                            "reasons": ["菜单查询超出后台授权范围"], "assertions": [], "artifact_ids": []}
                try:
                    nav_resp = client.get(nav_url, headers={**pack.target_boundary.default_headers, **auth_headers},
                                          follow_redirects=False)
                    if nav_resp.status_code in (401, 403) or nav_resp.is_redirect:
                        return {"outcome": "BLOCKED", "error_code": "ADMIN_SESSION_UNVERIFIED",
                                "reasons": ["菜单入口未确认登录态"], "assertions": [], "artifact_ids": []}
                    if nav_resp.status_code == 200:
                        nav_json = nav_resp.json()
                        if isinstance(nav_json, dict) and (
                            nav_json.get("success") is False or nav_json.get("status") in (401, 403, "401", "403")
                            or nav_json.get("code") in (401, 403, "401", "403")
                        ):
                            return {"outcome": "BLOCKED", "error_code": "ADMIN_SESSION_UNVERIFIED",
                                    "reasons": ["后台导航未确认登录态"], "assertions": [], "artifact_ids": []}
                        discovered: list[Any] = []

                        def _walk(node: Any, parent: str = "") -> None:
                            if isinstance(node, list):
                                for it in node:
                                    _walk(it, parent)
                            elif isinstance(node, dict):
                                if "items" in node and isinstance(node["items"], list) and "title" not in node:
                                    _walk(node["items"], parent)
                                    return
                                if "data" in node and isinstance(node["data"], (list, dict)) and "title" not in node:
                                    _walk(node["data"], parent)
                                    return
                                title = str(node.get("title") or node.get("name") or "").strip()
                                href = str(node.get("href") or node.get("url") or node.get("path") or "").strip()
                                children = node.get("children") or node.get("child") or []
                                if href and href not in {"#", "javascript:;", "javascript:void(0)"}:
                                    discovered.append(
                                        AdminMenuItem(
                                            domain_id=parent[:12] or "NAV",
                                            domain_name=parent or "Root",
                                            menu_name=title or href,
                                            path=href,
                                        )
                                    )
                                if isinstance(children, list) and children:
                                    _walk(children, title or parent)

                        _walk(nav_json)
                        valid_discovered = [d for d in discovered if d is not None]
                        if valid_discovered:
                            menus = valid_discovered[: cfg.max_menus]
                            discovery = "nav"
                except (ValueError, httpx.HTTPError) as exc:
                    discovery = f"configured_fallback/{type(exc).__name__}"
            if not menus:
                return {"outcome": "BLOCKED", "error_code": "EMPTY_PATROL_CONFIG", "reasons": ["未取得可验证的菜单"],
                        "assertions": [], "artifact_ids": []}
            for item in menus:
                probe_path = item.api_probe or item.path
                target_url = probe_path if probe_path.startswith(("http://", "https://")) else f"{base_url}/{probe_path.lstrip('/')}"
                entry: dict[str, Any] = {
                    "domain_id": item.domain_id,
                    "domain_name": item.domain_name,
                    "menu_name": item.menu_name,
                    "target_url": target_url,
                    "status": "PASS",
                    "http_status": 0,
                    "business_code": None,
                    "error": "",
                }
                try:
                    method = (item.api_method or "GET").upper()
                    read_post = method == "POST" and _is_read_post_allowed(
                        target_url, pack.target_boundary.allowed_read_post_paths
                    )
                    menu_page = method == "GET" and target_url in {
                        admin_origin + path for path in pack.target_boundary.admin_read_menu_paths
                    }
                    if not trusted_admin(target_url) or (method != "GET" and not read_post) or (
                        not menu_page and _matches_denied_path(target_url, pack.target_boundary.denied_paths)
                    ):
                        entry["status"] = "BLOCKED"
                        entry["error"] = "后台菜单超出只读范围"
                        failed_items.append(f"[{item.domain_id}] {entry['error']}")
                        menu_results.append(entry)
                        continue
                    use_form = read_post and urlsplit(target_url).path == ADMIN_QUERY
                    resp = client.request(
                        method,
                        target_url,
                        headers={**pack.target_boundary.default_headers, **auth_headers},
                        json=item.api_body if read_post and not use_form else None,
                        data=item.api_body if use_form else None,
                        follow_redirects=False,
                    )
                    entry["http_status"] = resp.status_code
                    if not resp.is_success:
                        entry["status"] = "FAIL"
                        entry["error"] = f"HTTP {resp.status_code}"
                    else:
                        try:
                            j = resp.json()
                            bcode = j.get("code", j.get("status")) if isinstance(j, dict) else None
                            entry["business_code"] = bcode
                            if isinstance(j, dict) and (j.get("success") is False or (
                                bcode is not None and str(bcode) not in {"0", "200", "20000", "ok", "OK"}
                            )):
                                entry["status"] = "FAIL"
                                entry["error"] = "后台接口业务状态异常"
                        except ValueError:
                            if read_post or not resp.text.strip():
                                entry["status"] = "FAIL"
                                entry["error"] = "查询未返回 JSON" if read_post else "页面内容为空"
                except Exception as exc:
                    entry["status"] = "FAIL"
                    entry["error"] = type(exc).__name__

                if entry["status"] != "PASS":
                    failed_items.append(f"[{item.domain_id} {item.menu_name}] {entry['error']}")
                menu_results.append(entry)

        art = recorder.save_json(
            step.id,
            "admin_menu_patrol.json",
            "patrol_report",
            {
                "total_menus": len(menu_results),
                "passed_menus": sum(1 for m in menu_results if m["status"] == "PASS"),
                "failed_menus": len(failed_items),
                "items": menu_results,
            },
        )
        return {
            "outcome": "FAIL" if failed_items else "PASS",
            "error_code": "ADMIN_PATROL_FAILED" if failed_items else "",
            "reasons": failed_items[:20],
            "assertions": [
                {
                    "kind": "no_http_errors",
                    "path": "admin_menus",
                    "expected": f"{len(menu_results)}/{len(menu_results)} PASS",
                    "actual": f"{len(menu_results) - len(failed_items)}/{len(menu_results)} PASS",
                    "status": "FAIL" if failed_items else "PASS",
                    "error": "; ".join(failed_items[:5]),
                    "oracle_ref": step.oracle_ref,
                }
            ],
            "artifact_ids": [art["id"]],
            "detail": {"total_menus": len(menu_results), "failed_menus": len(failed_items),
                       "discovery": discovery, "items": menu_results},
        }

    def _run_matrix_patrol(
        self,
        pack: ProjectPackConfig,
        step: StepSpec,
        env_vars: dict[str, Any],
        runtime_vars: dict[str, Any],
        auth_headers: dict[str, str],
        recorder: ArtifactRecorder,
        is_prod: bool,
    ) -> dict[str, Any]:
        cfg = step.patrol_config
        if not cfg or not cfg.sites:
            return {"outcome": "BLOCKED", "error_code": "EMPTY_MATRIX_CONFIG", "reasons": ["No matrix sites configured"], "assertions": [], "artifact_ids": []}
        rtl_set = {loc.lower() for loc in cfg.rtl_locales}
        matrix_rows: list[dict[str, Any]] = []
        failures: list[str] = []

        with self._http_client_factory(step.timeout_seconds) as client:
            for site in cfg.sites:
                base = (site.prod_url if is_prod and site.prod_url else site.test_url).rstrip("/")
                base = interpolate(base, env_vars=env_vars, runtime_vars=runtime_vars)
                for locale in site.locales:
                    target_url = base if locale == site.default_locale and base.endswith(f"/{locale}") else (
                        f"{base}/{locale}" if locale and not base.endswith(f"/{locale}") else base
                    )
                    row: dict[str, Any] = {
                        "node": site.node,
                        "site_key": site.site_key,
                        "locale": locale,
                        "url": target_url,
                        "http_status": 0,
                        "title": "",
                        "rtl_ok": True,
                        "undefined_iframe": False,
                        "status": "PASS",
                        "error": "",
                    }
                    try:
                        resp = _locale_page(
                            client, target_url,
                            {**pack.target_boundary.default_headers, **auth_headers,
                             "node": site.node, "Accept-Language": locale},
                            cfg.follow_locale_redirects, row,
                        )
                        row["http_status"] = resp.status_code
                        row["final_path"] = resp.url.path
                        html = resp.text[:300000]
                        language = re.search(r"""<html\b[^>]*\slang=["']([\w-]+)["']""", html, re.I)
                        row["html_lang"] = language[1] if language else ""
                        title_m = _TITLE_RE.search(html)
                        row["title"] = title_m.group(1).strip()[:120] if title_m else ""
                        if not resp.is_success:
                            row["status"] = "FAIL"
                            row["error"] = f"HTTP {resp.status_code} {row.get('redirect_error', '')}".strip()
                        elif not html.strip():
                            row["status"] = "FAIL"
                            row["error"] = "Empty HTML response"
                        elif (cfg.follow_locale_redirects and (row["redirect_statuses"] or language)
                              and row["html_lang"].lower() != locale.lower()):
                            row["status"] = "FAIL"
                            row["error"] = "落地页语种缺失或与目标不符"
                        if cfg.check_undefined_iframe and _UNDEFINED_IFRAME_RE.search(html):
                            row["undefined_iframe"] = True
                            row["status"] = "FAIL"
                            row["error"] = (row["error"] + "; " if row["error"] else "") + "Detected broken https://undefined/ iframe"
                        if locale.lower() in rtl_set:
                            dir_m = _HTML_DIR_RE.search(html)
                            dir_val = (dir_m.group(1).strip().lower() if dir_m else "")
                            if dir_val != "rtl":
                                row["rtl_ok"] = False
                                row["status"] = "FAIL"
                                row["error"] = (row["error"] + "; " if row["error"] else "") + f"Expected dir='rtl' for {locale}, got '{dir_val or 'missing'}'"
                    except Exception as exc:
                        row["status"] = "FAIL"
                        row["error"] = type(exc).__name__

                    if row["status"] != "PASS":
                        failures.append(f"[{site.site_key}/{locale}] {row['error']}")
                    matrix_rows.append(row)

        art = recorder.save_json(
            step.id,
            "matrix_patrol.json",
            "patrol_report",
            {
                "total_checks": len(matrix_rows),
                "passed_checks": sum(1 for r in matrix_rows if r["status"] == "PASS"),
                "failed_checks": len(failures),
                "rows": matrix_rows,
            },
        )
        return {
            "outcome": "FAIL" if failures else "PASS",
            "error_code": "MATRIX_PATROL_FAILED" if failures else "",
            "reasons": failures[:20],
            "assertions": [
                {
                    "kind": "no_http_errors",
                    "path": "sites_x_locales",
                    "expected": f"{len(matrix_rows)}/{len(matrix_rows)} PASS",
                    "actual": f"{len(matrix_rows) - len(failures)}/{len(matrix_rows)} PASS",
                    "status": "FAIL" if failures else "PASS",
                    "error": "; ".join(failures[:5]),
                    "oracle_ref": step.oracle_ref,
                }
            ],
            "artifact_ids": [art["id"]],
            "detail": {"total_checks": len(matrix_rows), "failed_checks": len(failures), "rows": matrix_rows},
        }

    def _run_ads_compliance(
        self,
        pack: ProjectPackConfig,
        step: StepSpec,
        env_vars: dict[str, Any],
        runtime_vars: dict[str, Any],
        auth_headers: dict[str, str],
        recorder: ArtifactRecorder,
        allowed_origins: set[str],
    ) -> dict[str, Any]:
        cfg = step.patrol_config
        if not cfg:
            return {"outcome": "BLOCKED", "error_code": "EMPTY_ADS_CONFIG", "reasons": ["No ads compliance config"], "assertions": [], "artifact_ids": []}
        findings: list[dict[str, Any]] = []
        broken_assets: list[str] = []
        forbidden_hits: list[str] = []
        occluded_hits: list[str] = []
        art_ids: list[str] = []

        missing: list[str] = []
        catalog_summary: dict[str, Any] = {}
        if cfg.ads_api_url:
            catalog = read_catalog(
                cfg, interpolate(cfg.ads_api_url, env_vars=env_vars, runtime_vars=runtime_vars),
                normalize_origin(env_vars.get("api_url", "")), pack.target_boundary,
                auth_headers, self._http_client_factory, step.timeout_seconds,
            )
            catalog_summary = {
                "http": catalog.http_status, "business": catalog.business_status,
                "positions": catalog.positions, "assets_checked": catalog.checked,
            }
            broken_assets.extend(catalog.broken)
            forbidden_hits.extend(catalog.forbidden)
            missing.extend(catalog.unavailable)
        elif cfg.check_asset_urls:
            missing.append("缺少广告目录接口")
        catalog_missing = list(dict.fromkeys(missing))
        page_missing: list[str] = []
        if not cfg.page_urls:
            page_missing.append("缺少广告巡检页面")

        # 2. Browser check for popunders, undefined iframes, and UI occlusion on target pages
        for raw_page in cfg.page_urls:
            purl = interpolate(raw_page, env_vars=env_vars, runtime_vars=runtime_vars)
            if (normalize_origin(purl) not in allowed_origins
                    or _matches_denied_path(purl, pack.target_boundary.denied_paths)):
                page_missing.append("广告巡检页面超出允许范围")
                continue
            try:
                obs = self._browser_visitor(
                    purl,
                    read_boundary=pack.target_boundary,
                    read_api=normalize_origin(env_vars.get("api_url", "")),
                    viewport=step.viewport or {"width": 1440, "height": 900},
                    wait_selector=step.wait_selector,
                    actions=[],
                    critical_selectors=cfg.critical_selectors,
                    forbidden_domains=cfg.forbidden_domains,
                    check_selectors=cfg.critical_selectors,
                    headers=auth_headers,
                    timeout_seconds=step.timeout_seconds,
                )
                png = obs.pop("screenshot_png", b"")
                if png:
                    shot = recorder.save_bytes(step.id, "ads_page.png", "screenshot", "image/png", png)
                    art_ids.append(shot["id"])
                if (obs.get("http_status") != 200 or not png or obs.get("blocked_methods")
                        or normalize_origin(obs.get("final_url") or "") != normalize_origin(purl)
                        or urlsplit(obs.get("final_url") or "").path.rstrip("/") != urlsplit(purl).path.rstrip("/")):
                    page_missing.append("广告巡检页面加载、只读范围或截图未确认")
                if not any(obs.get("visible_selectors", {}).get(s) for s in cfg.critical_selectors):
                    page_missing.append("未定位到可见的广告遮挡检查目标")
                if obs.get("forbidden_popups"):
                    forbidden_hits.extend(obs["forbidden_popups"])
                if obs.get("undefined_iframes"):
                    findings.append({"type": "UNDEFINED_IFRAME", "page": purl, "iframes": obs["undefined_iframes"]})
                if obs.get("occluded_selectors"):
                    occluded_hits.extend([f"{purl}:{s}" for s in obs["occluded_selectors"]])
            except Exception as exc:
                page_missing.append(f"广告页面读取失败 {type(exc).__name__}")

        missing = list(dict.fromkeys([*catalog_missing, *page_missing]))
        report_art = recorder.save_json(
            step.id,
            "ads_compliance.json",
            "ads_compliance",
            {
                "catalog": catalog_summary,
                "missing": missing,
                "broken_assets": broken_assets,
                "forbidden_hits": forbidden_hits,
                "occluded_hits": occluded_hits,
                "findings": findings,
            },
        )
        art_ids.append(report_art["id"])

        assertions = [
            {
                "kind": "assets_reachable",
                "path": "ads.assets",
                "expected": [],
                "actual": broken_assets,
                "status": "FAIL" if broken_assets else "BLOCKED" if catalog_missing else "PASS",
                "error": f"Broken ad assets: {broken_assets[:5]}" if broken_assets else "，".join(catalog_missing),
                "oracle_ref": step.oracle_ref,
            },
            {
                "kind": "no_popup_domains",
                "path": "ads.forbidden_domains",
                "expected": [],
                "actual": forbidden_hits,
                "status": "FAIL" if forbidden_hits else "BLOCKED" if missing else "PASS",
                "error": (f"Forbidden ad/popunder domains detected: {forbidden_hits[:5]}"
                          if forbidden_hits else "，".join(missing)),
                "oracle_ref": step.oracle_ref,
            },
            {
                "kind": "no_element_occlusion",
                "path": "ads.occlusion",
                "expected": [],
                "actual": occluded_hits,
                "status": "FAIL" if occluded_hits else "BLOCKED" if missing else "PASS",
                "error": (f"Critical UI elements occluded by overlays: {occluded_hits[:5]}"
                          if occluded_hits else "，".join(missing)),
                "oracle_ref": step.oracle_ref,
            },
        ]
        violations = [a["error"] for a in assertions if a["status"] == "FAIL"] + [str(f) for f in findings]
        reasons = list(dict.fromkeys([*violations, *missing]))
        return {
            "outcome": "FAIL" if violations else "BLOCKED" if missing else "PASS",
            "error_code": "ADS_COMPLIANCE_VIOLATION" if violations else "ADS_EVIDENCE_MISSING" if missing else "",
            "reasons": reasons,
            "assertions": assertions,
            "artifact_ids": art_ids,
            "detail": {"catalog": catalog_summary, "missing": missing, "broken_assets": broken_assets,
                       "forbidden_hits": forbidden_hits, "occluded_hits": occluded_hits, "findings": findings},
        }

    def _run_cross_end_check(
        self,
        step: StepSpec,
        runtime_vars: dict[str, Any],
        recorder: ArtifactRecorder,
        observed: dict[str, str],
    ) -> dict[str, Any]:
        cfg = step.patrol_config
        if not cfg or not cfg.field_mappings:
            return {"outcome": "BLOCKED", "error_code": "EMPTY_CROSS_END_CONFIG", "reasons": ["No field_mappings defined"], "assertions": [], "artifact_ids": []}
        comparisons: list[dict[str, Any]] = []
        inconsistent = False
        unverifiable = False

        for mapping in cfg.field_mappings:
            label = mapping.get("field") or mapping.get("left", "field")
            left_key = mapping.get("left", "")
            right_key = mapping.get("right", "")
            left_val = runtime_vars.get(left_key)
            right_val = runtime_vars.get(right_key)
            norm = mapping.get("normalize", "strip_lower")
            if (not observed.get(left_key) or not observed.get(right_key)
                    or observed[left_key] == observed[right_key]
                    or left_val is None or right_val is None or not str(left_val).strip() or not str(right_val).strip()):
                unverifiable = True
                status = "UNVERIFIABLE"
            else:
                l_str, r_str = str(left_val), str(right_val)
                if norm == "strip_lower":
                    match = l_str.strip().lower() == r_str.strip().lower()
                elif norm == "contains":
                    match = l_str.strip().lower() in r_str.strip().lower() or r_str.strip().lower() in l_str.strip().lower()
                else:
                    match = l_str == r_str
                status = "CONSISTENT" if match else "INCONSISTENT"
                if not match:
                    inconsistent = True
            comparisons.append({"field": label, "left_key": left_key, "left": left_val, "right_key": right_key, "right": right_val, "status": status})

        art = recorder.save_json(step.id, "cross_end.json", "cross_end_consistency", {"entity_type": cfg.entity_type, "comparisons": comparisons})
        if inconsistent:
            outcome, code = "FAIL", "CROSS_END_INCONSISTENT"
        elif unverifiable:
            outcome, code = "BLOCKED", "CROSS_END_UNVERIFIABLE"
        else:
            outcome, code = "PASS", ""
        return {
            "outcome": outcome,
            "error_code": code,
            "reasons": [f"{c['field']}: {c['left']} != {c['right']}" for c in comparisons if c["status"] != "CONSISTENT"],
            "assertions": [
                {
                    "kind": "json_path_eq",
                    "path": c["field"],
                    "expected": c["left"],
                    "actual": c["right"],
                    "status": "PASS" if c["status"] == "CONSISTENT" else "FAIL",
                    "error": "" if c["status"] == "CONSISTENT" else f"Cross-end mismatch ({c['status']})",
                    "oracle_ref": step.oracle_ref,
                }
                for c in comparisons
            ],
            "artifact_ids": [art["id"]],
            "detail": {"entity_type": cfg.entity_type, "comparisons": comparisons},
        }


def load_artifact_base64(path: str, max_bytes: int = 2 * 1024 * 1024) -> str | None:
    """Safely read an artifact file (e.g., PNG screenshot) as base64 for multimodal diagnosis."""
    p = Path(path)
    if not p.is_file() or p.stat().st_size > max_bytes:
        return None
    return base64.b64encode(p.read_bytes()).decode("ascii")
