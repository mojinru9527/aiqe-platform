"""Runtime target environment configuration for AIQE evaluation agents.

All real target domains belong to private Project Packs or environment variables
(`AIQE_*`), never hardcoded in platform source code. Default values intentionally
use RFC 2606 reserved `.example.test` placeholders so the platform stays safe for
public distribution and deterministic unit testing.
"""
from __future__ import annotations

import os
from urllib.parse import urlsplit

DEFAULT_WEB_URL = "https://app.example.test"
DEFAULT_API_URL = "https://api.example.test"
DEFAULT_ADMIN_URL = "https://admin.example.test"
DEFAULT_CARE_PORTAL_URL = "https://care.example.test"
DEFAULT_CARE_API_URL = "https://care-api.example.test/api"
DEFAULT_CARE_WS_URL = "wss://care-api.example.test/api/ws/guest"
DEFAULT_REALTIME_HOST = "realtime.example.test"
DEFAULT_PACK_SLUG = "demo-webapp"
DEFAULT_CARE_ENV_NAME = "demo-care-test"
DEFAULT_CARE_SUBPROTOCOL = "aiqe-care.v1"


def _clean_url(env_key: str, default: str) -> str:
    raw = os.environ.get(env_key, "").strip()
    return (raw or default).rstrip("/")


def default_pack_slug() -> str:
    return os.environ.get("AIQE_DEFAULT_PACK_SLUG", "").strip() or DEFAULT_PACK_SLUG


def is_primary_pack(pack_slug: str) -> bool:
    """Return True when `pack_slug` matches the configured primary/demo pack or `AIQE_ENABLED_PACK_SLUGS`."""
    allowed = {default_pack_slug(), DEFAULT_PACK_SLUG}
    for item in os.environ.get("AIQE_ENABLED_PACK_SLUGS", "").split(","):
        if item.strip():
            allowed.add(item.strip())
    return pack_slug in allowed


def target_web_url() -> str:
    return _clean_url("AIQE_TARGET_WEB_URL", DEFAULT_WEB_URL)


def target_api_url() -> str:
    return _clean_url("AIQE_TARGET_API_URL", DEFAULT_API_URL)


def target_admin_url() -> str:
    return _clean_url("AIQE_TARGET_ADMIN_URL", DEFAULT_ADMIN_URL)


def care_portal_url() -> str:
    return _clean_url("AIQE_CARE_PORTAL_URL", DEFAULT_CARE_PORTAL_URL)


def care_portal_root() -> str:
    return care_portal_url() + "/"


def care_support_prefix() -> str:
    return care_portal_url() + "/support/"


def care_entry_url() -> str:
    return _clean_url("AIQE_CARE_ENTRY_URL", target_web_url() + "/customer-service")


def care_ticket_url() -> str:
    return _clean_url("AIQE_CARE_TICKET_URL", target_web_url() + "/api/care/ticket")


def care_api_url() -> str:
    return _clean_url("AIQE_CARE_API_URL", DEFAULT_CARE_API_URL)


def care_ws_url() -> str:
    return _clean_url("AIQE_CARE_WS_URL", DEFAULT_CARE_WS_URL)


def care_env_name() -> str:
    return os.environ.get("AIQE_CARE_ENV_NAME", "").strip() or DEFAULT_CARE_ENV_NAME


def care_subprotocol() -> str:
    return os.environ.get("AIQE_CARE_SUBPROTOCOL", "").strip() or DEFAULT_CARE_SUBPROTOCOL


def realtime_host() -> str:
    return os.environ.get("AIQE_REALTIME_HOST", "").strip() or DEFAULT_REALTIME_HOST


def config_api_url() -> str:
    return _clean_url("AIQE_CONFIG_API_URL", target_api_url() + "/config-service/web/getDataById")


def target_allowed_netlocs() -> set[str]:
    extra = [
        item.strip()
        for item in os.environ.get("AIQE_ALLOWED_NETLOCS", "").split(",")
        if item.strip()
    ]
    netlocs = {
        urlsplit(target_web_url()).netloc,
        urlsplit(target_api_url()).netloc,
        *extra,
    }
    return {n for n in netlocs if n}


def primary_site_aliases() -> tuple[str, ...]:
    extra = [
        item.strip().lower()
        for item in os.environ.get("AIQE_PRIMARY_SITE_ALIASES", "").split(",")
        if item.strip()
    ]
    return ("主站", "primary", *extra)
