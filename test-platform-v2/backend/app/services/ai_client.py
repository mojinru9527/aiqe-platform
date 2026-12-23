"""Shared LLM client (Batch 208, C5/C6).

Single sync + async OpenAI-compatible chat-completions transport with one
config gate, one retry policy and one error taxonomy. The four legacy call
sites (ai_service, knowledge/llm_json_client, intelligence/llm_sync,
legacy_cutover) are converged onto this module; callers keep their own
sanitization, prompt and result-shaping logic.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse

import httpx

from app.core.config import settings
from app.services.ai_config_service import (
    AIProviderUnconfiguredError,
    ai_config_service,
)


logger = logging.getLogger("ai_client")


class AiClientUnavailableError(RuntimeError):
    """The configured model could not be reached (disabled/transient/HTTP)."""


class AiClientResponseError(ValueError):
    """The model returned an unusable envelope/content (contract break)."""


def resolve_config(db, project_id: int) -> Any | None:
    """Return the project's effective AI config or None.

    ``settings.ai_enabled`` is the global kill-switch; the per-project provider
    row is the source of truth when a DB session is available (C6 unification).
    Optional environment fallback (`GEMINI_API_KEY` / `QA_AGENT_GEMINI_BASE_URL`)
    enables zero-friction Gemini local gateway or official API usage.
    """
    if not settings.ai_enabled:
        return None
    try:
        return ai_config_service.resolve(db, project_id)
    except AIProviderUnconfiguredError:
        env_key = os.environ.get("GEMINI_API_KEY", "").strip()
        env_base = os.environ.get("QA_AGENT_GEMINI_BASE_URL", "").strip()
        if not env_key and not env_base:
            return None
        provider_type = "openai_compatible" if env_base else "gemini_native"
        base_url = (env_base or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        model = os.environ.get("QA_AGENT_GEMINI_MODEL", "").strip() or "gemini-2.5-pro"
        return SimpleNamespace(
            provider_id=0,
            provider_name="Gemini Env Fallback",
            provider_type=provider_type,
            api_base_url=base_url,
            api_key=env_key or "local-proxy",
            model=model,
        )


def is_configured(db, project_id: int) -> bool:
    """True when the project has a usable AI provider config."""
    return resolve_config(db, project_id) is not None


def parse_json_object(raw: str) -> dict[str, Any]:
    """Parse a model reply into one JSON object, tolerating fenced output."""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AiClientResponseError("AI response is not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise AiClientResponseError("AI response must be a JSON object")
    return parsed


def _is_gemini_native(cfg: Any) -> bool:
    """True when the provider should speak Google Gemini native REST API."""
    ptype = str(getattr(cfg, "provider_type", "") or "").lower()
    base = str(getattr(cfg, "api_base_url", "") or "").lower()
    if ptype == "gemini_native":
        return True
    return "generativelanguage.googleapis.com" in base and "/openai" not in base


def _build_gemini_native_request(
    cfg: Any,
    *,
    system_prompt: str,
    user_message: str,
    max_tokens: int,
    temperature: float | None,
    json_mode: bool,
    images: list[dict[str, str]] | None = None,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    base = cfg.api_base_url.rstrip("/")
    if not base.endswith(("/v1", "/v1beta")):
        base = f"{base}/v1beta"
    model_id = str(cfg.model).removeprefix("models/")
    url = f"{base}/models/{model_id}:generateContent"
    parts: list[dict[str, Any]] = [{"text": user_message}]
    for img in images or []:
        b64 = str(img.get("data_base64") or "").strip()
        if b64:
            parts.append({"inline_data": {"mime_type": str(img.get("mime_type") or "image/png"), "data": b64}})
    gen_cfg: dict[str, Any] = {
        "maxOutputTokens": max_tokens,
        "temperature": settings.ai_temperature if temperature is None else temperature,
    }
    if json_mode:
        gen_cfg["responseMimeType"] = "application/json"
    body: dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": gen_cfg,
    }
    headers = {"x-goog-api-key": cfg.api_key, "Content-Type": "application/json"}
    return url, headers, body


def _summary_from_gemini_response(response: httpx.Response) -> dict[str, Any]:
    data = response.json()
    try:
        cand = data["candidates"][0]
        parts = cand["content"]["parts"]
        content = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict))
        finish_raw = str(cand.get("finishReason") or "STOP")
        finish_reason = "length" if finish_raw == "MAX_TOKENS" else finish_raw.lower()
        usage_raw = data.get("usageMetadata") or {}
        usage = normalize_token_usage(
            {
                "prompt_tokens": usage_raw.get("promptTokenCount"),
                "completion_tokens": usage_raw.get("candidatesTokenCount"),
                "total_tokens": usage_raw.get("totalTokenCount"),
            }
        )
        return {
            "content": content,
            "finish_reason": finish_reason,
            "truncated": finish_reason == "length",
            "usage": usage,
        }
    except (KeyError, TypeError, IndexError) as exc:
        raise AiClientResponseError("Gemini AI response envelope is invalid") from exc


def _build_request(
    cfg: Any,
    *,
    project_id: int,
    system_prompt: str,
    user_message: str,
    max_tokens: int,
    temperature: float | None,
    json_mode: bool,
    cache_namespace: str | None,
    images: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    user_content: Any = user_message
    if images:
        parts: list[dict[str, Any]] = [{"type": "text", "text": user_message}]
        for img in images:
            b64 = str(img.get("data_base64") or "").strip()
            if b64:
                mime = str(img.get("mime_type") or "image/png")
                parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
        user_content = parts
    model_low = str(cfg.model or "").lower()
    effective_max_tokens = max_tokens
    if any(tag in model_low for tag in ("deepseek-v4", "deepseek-flash", "deepseek-reasoner")):
        # DeepSeek V4 / reasoning models share max_tokens with internal reasoning_tokens;
        # keep a safe floor so reasoning never starves the final content/JSON output.
        effective_max_tokens = max(int(max_tokens), 2048)

    body: dict[str, Any] = {
        "model": cfg.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        "max_tokens": effective_max_tokens,
        "temperature": settings.ai_temperature if temperature is None else temperature,
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    if _is_openai_official(cfg.api_base_url):
        namespace = cache_namespace or hashlib.sha256(
            system_prompt.encode("utf-8")
        ).hexdigest()[:16]
        identity = "|".join(
            (
                str(project_id),
                str(getattr(cfg, "provider_id", "")),
                str(cfg.model),
                namespace,
            )
        )
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]
        prefix = "aitde" if (cache_namespace or "").startswith("aitde") else "prompt"
        body["prompt_cache_key"] = f"{prefix}-{digest}"
    return body


def _is_openai_official(api_base_url: str) -> bool:
    """Only send OpenAI-specific request fields to the official API host."""
    try:
        return (urlparse(api_base_url).hostname or "").lower() == "api.openai.com"
    except ValueError:
        return False


def _token_count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return max(0, int(value))


def normalize_token_usage(raw: Any) -> dict[str, Any]:
    """Normalize OpenAI and DeepSeek usage envelopes for durable telemetry."""
    if not isinstance(raw, dict):
        return {}
    known_fields = {
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "prompt_tokens_details",
        "prompt_cache_hit_tokens",
        "prompt_cache_miss_tokens",
    }
    if not any(key in raw for key in known_fields):
        return {}

    input_tokens = _token_count(raw.get("prompt_tokens"))
    output_tokens = _token_count(raw.get("completion_tokens"))
    total_tokens = _token_count(raw.get("total_tokens"))
    cached_tokens: int | None = None
    uncached_tokens: int | None = None
    details = raw.get("prompt_tokens_details")
    if isinstance(details, dict) and "cached_tokens" in details:
        cached_tokens = _token_count(details.get("cached_tokens"))
    elif "prompt_cache_hit_tokens" in raw:
        cached_tokens = _token_count(raw.get("prompt_cache_hit_tokens"))
    if "prompt_cache_miss_tokens" in raw:
        uncached_tokens = _token_count(raw.get("prompt_cache_miss_tokens"))

    if all(
        value is None
        for value in (input_tokens, output_tokens, total_tokens, cached_tokens, uncached_tokens)
    ):
        return {}

    cache_details_available = cached_tokens is not None
    if input_tokens is None and cached_tokens is not None and uncached_tokens is not None:
        input_tokens = cached_tokens + uncached_tokens
    input_tokens = input_tokens or 0
    output_tokens = output_tokens or 0
    total_tokens = total_tokens if total_tokens is not None else input_tokens + output_tokens
    if cache_details_available and uncached_tokens is None:
        uncached_tokens = max(0, input_tokens - (cached_tokens or 0))

    normalized: dict[str, Any] = {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "cache_details_available": cache_details_available,
    }
    if cache_details_available:
        normalized.update(
            {
                "cached_input_tokens": cached_tokens or 0,
                "uncached_input_tokens": uncached_tokens or 0,
                "cache_hit_rate": round((cached_tokens or 0) / input_tokens, 4)
                if input_tokens
                else 0.0,
            }
        )
    return normalized


def _summary_from_response(response: httpx.Response) -> dict[str, Any]:
    data = response.json()
    try:
        choice = data["choices"][0]
        content = str(choice["message"]["content"])
        finish_reason = str(choice.get("finish_reason") or "unknown")
        return {
            "content": content,
            "finish_reason": finish_reason,
            "truncated": finish_reason == "length",
            "usage": normalize_token_usage(data.get("usage")),
        }
    except (KeyError, TypeError, IndexError) as exc:
        raise AiClientResponseError("AI response envelope is invalid") from exc


def _retry_attempts() -> range:
    return range(max(1, settings.ai_retry_attempts))


def _parse_result(content: str, json_mode: bool) -> Any:
    return parse_json_object(content) if json_mode else content












def _call_configured_full(
    cfg: Any,
    *,
    project_id: int,
    system_prompt: str,
    user_message: str,
    max_tokens: int,
    temperature: float | None,
    json_mode: bool,
    cache_namespace: str | None = None,
    timeout_seconds: float | None = None,
    images: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Call one OpenAI-compatible or Gemini-native config without resolving a project provider."""
    native_gemini = _is_gemini_native(cfg)
    if native_gemini:
        url, headers, body = _build_gemini_native_request(
            cfg,
            system_prompt=system_prompt,
            user_message=user_message,
            max_tokens=max_tokens,
            temperature=temperature,
            json_mode=json_mode,
            images=images,
        )
    else:
        url = f"{cfg.api_base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {cfg.api_key}",
            "Content-Type": "application/json",
        }
        body = _build_request(
            cfg,
            project_id=project_id,
            system_prompt=system_prompt,
            user_message=user_message,
            max_tokens=max_tokens,
            temperature=temperature,
            json_mode=json_mode,
            cache_namespace=cache_namespace,
            images=images,
        )
    started = time.perf_counter()
    last_error: Exception | None = None
    for _ in _retry_attempts():
        try:
            response = httpx.post(
                url,
                headers=headers,
                json=body,
                timeout=timeout_seconds or settings.ai_timeout_seconds,
            )
            response.raise_for_status()
            summary = _summary_from_gemini_response(response) if native_gemini else _summary_from_response(response)
            summary.update(
                {
                    "model_provider": str(getattr(cfg, "provider_type", "")),
                    "model_name": str(cfg.model),
                    "prompt_cache_key": str(body.get("prompt_cache_key") or ""),
                    "duration_ms": round((time.perf_counter() - started) * 1000),
                }
            )
            return summary
        except httpx.TimeoutException as exc:  # subclass first
            last_error = exc
        except httpx.RequestError as exc:
            last_error = exc
        except httpx.HTTPStatusError as exc:
            last_error = exc
            if exc.response.status_code not in {429, 500, 502, 503, 504}:
                raise AiClientUnavailableError(
                    f"AI API returned HTTP {exc.response.status_code}"
                ) from exc
        except (KeyError, TypeError, json.JSONDecodeError) as exc:
            raise AiClientResponseError("AI response envelope is invalid") from exc
    raise AiClientUnavailableError(f"AI request failed: {last_error}") from last_error


async def _acall_configured_full(
    cfg: Any,
    *,
    project_id: int,
    system_prompt: str,
    user_message: str,
    max_tokens: int,
    temperature: float | None,
    json_mode: bool,
    cache_namespace: str | None = None,
    timeout_seconds: float | None = None,
    images: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    native_gemini = _is_gemini_native(cfg)
    if native_gemini:
        url, headers, body = _build_gemini_native_request(
            cfg,
            system_prompt=system_prompt,
            user_message=user_message,
            max_tokens=max_tokens,
            temperature=temperature,
            json_mode=json_mode,
            images=images,
        )
    else:
        url = f"{cfg.api_base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {cfg.api_key}",
            "Content-Type": "application/json",
        }
        body = _build_request(
            cfg,
            project_id=project_id,
            system_prompt=system_prompt,
            user_message=user_message,
            max_tokens=max_tokens,
            temperature=temperature,
            json_mode=json_mode,
            cache_namespace=cache_namespace,
            images=images,
        )
    started = time.perf_counter()
    last_error: Exception | None = None
    for _ in _retry_attempts():
        try:
            async with httpx.AsyncClient(timeout=timeout_seconds or settings.ai_timeout_seconds) as client:
                response = await client.post(url, headers=headers, json=body)
            response.raise_for_status()
            summary = _summary_from_gemini_response(response) if native_gemini else _summary_from_response(response)
            summary.update(
                {
                    "model_provider": str(getattr(cfg, "provider_type", "")),
                    "model_name": str(cfg.model),
                    "prompt_cache_key": str(body.get("prompt_cache_key") or ""),
                    "duration_ms": round((time.perf_counter() - started) * 1000),
                }
            )
            return summary
        except httpx.TimeoutException as exc:
            last_error = exc
        except httpx.RequestError as exc:
            last_error = exc
        except httpx.HTTPStatusError as exc:
            last_error = exc
            if exc.response.status_code not in {429, 500, 502, 503, 504}:
                raise AiClientUnavailableError(
                    f"AI API returned HTTP {exc.response.status_code}"
                ) from exc
        except (KeyError, TypeError, json.JSONDecodeError) as exc:
            raise AiClientResponseError("AI response envelope is invalid") from exc
    raise AiClientUnavailableError(f"AI request failed: {last_error}") from last_error


def call_configured_full(
    cfg: Any,
    *,
    project_id: int,
    system_prompt: str,
    user_message: str,
    max_tokens: int,
    temperature: float | None = None,
    json_mode: bool = True,
    cache_namespace: str | None = None,
    timeout_seconds: float | None = None,
    images: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Public configured-config transport used by tests and one-off callers."""
    return _call_configured_full(
        cfg,
        project_id=project_id,
        system_prompt=system_prompt,
        user_message=user_message,
        max_tokens=max_tokens,
        temperature=temperature,
        json_mode=json_mode,
        cache_namespace=cache_namespace,
        timeout_seconds=timeout_seconds,
        images=images,
    )


def chat_completions_full(
    db,
    project_id: int,
    *,
    system_prompt: str,
    user_message: str,
    max_tokens: int | None = None,
    temperature: float | None = None,
    json_mode: bool = True,
    cache_namespace: str | None = None,
    images: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Sync call returning content, finish state and normalized usage.

    batch-277 P0-5：ai-gateway 已删除，控制面直连项目级 provider
    （无本地路由 / exact cache / shadow 副本，失败不再降级到本地）。
    """
    cfg = resolve_config(db, project_id)
    if cfg is None:
        raise AiClientUnavailableError("AI service is not configured")
    summary = _call_configured_full(
        cfg,
        project_id=project_id,
        system_prompt=system_prompt,
        user_message=user_message,
        max_tokens=max_tokens or settings.ai_max_tokens,
        temperature=temperature,
        json_mode=json_mode,
        cache_namespace=cache_namespace,
        images=images,
    )
    summary["route_status"] = "primary"
    summary["route_origin"] = "project"
    return summary


async def achat_completions_full(
    db,
    project_id: int,
    *,
    system_prompt: str,
    user_message: str,
    max_tokens: int | None = None,
    temperature: float | None = None,
    json_mode: bool = True,
    cache_namespace: str | None = None,
    images: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Async call returning content, finish state and normalized usage.

    batch-277 P0-5：同 sync 版本，直连项目级 provider。
    """
    cfg = resolve_config(db, project_id)
    if cfg is None:
        raise AiClientUnavailableError("AI service is not configured")
    summary = await _acall_configured_full(
        cfg,
        project_id=project_id,
        system_prompt=system_prompt,
        user_message=user_message,
        max_tokens=max_tokens or settings.ai_max_tokens,
        temperature=temperature,
        json_mode=json_mode,
        cache_namespace=cache_namespace,
        images=images,
    )
    summary["route_status"] = "primary"
    summary["route_origin"] = "project"
    return summary


def chat_completions(
    db,
    project_id: int,
    *,
    system_prompt: str,
    user_message: str,
    max_tokens: int | None = None,
    temperature: float | None = None,
    json_mode: bool = True,
    cache_namespace: str | None = None,
) -> Any:
    """Synchronous call returning parsed JSON (json_mode) or raw text."""
    full = chat_completions_full(
        db,
        project_id,
        system_prompt=system_prompt,
        user_message=user_message,
        max_tokens=max_tokens,
        temperature=temperature,
        json_mode=json_mode,
        cache_namespace=cache_namespace,
    )
    return _parse_result(full["content"], json_mode)


async def achat_completions(
    db,
    project_id: int,
    *,
    system_prompt: str,
    user_message: str,
    max_tokens: int | None = None,
    temperature: float | None = None,
    json_mode: bool = True,
    cache_namespace: str | None = None,
) -> Any:
    """Async call returning parsed JSON (json_mode) or raw text."""
    full = await achat_completions_full(
        db,
        project_id,
        system_prompt=system_prompt,
        user_message=user_message,
        max_tokens=max_tokens,
        temperature=temperature,
        json_mode=json_mode,
        cache_namespace=cache_namespace,
    )
    return _parse_result(full["content"], json_mode)
