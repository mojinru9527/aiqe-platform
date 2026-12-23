"""Passive, exact account binding for first-party Test5 membership responses."""

from urllib.parse import urlsplit

from app.core.target_env import target_allowed_netlocs


def vip_flag(payload, account):
    if not isinstance(payload, dict):
        return None
    data = payload.get("data", payload)
    if not isinstance(data, dict):
        return None
    flags = []
    for row in [data, data.get("profile"), data.get("user"), data.get("userInfo")]:
        if not isinstance(row, dict):
            continue
        phone = str(account.get("phone", ""))
        country = str(account.get("country_code", "")).lstrip("+")
        numbers = {str(row[k]) for k in ("phone", "mobile", "phoneNumber") if row.get(k)}
        if not phone or not country or not numbers or not numbers.issubset({phone, "+" + country + phone}):
            continue
        codes = {str(row[k]).lstrip("+") for k in ("countryCode", "country_code", "phoneCode") if row.get(k)}
        if (codes and codes != {country}) or (not codes and phone in numbers):
            continue
        for key in ("isVip", "is_vip", "vipActive", "vip_active"):
            if key in row:
                if type(row[key]) is not bool:
                    return None
                flags.append(row[key])
    return flags[0] if len(set(flags)) == 1 else None


async def with_profile(page, account, login):
    responses = []

    def observe(response):
        parts = urlsplit(response.url)
        if (
            parts.scheme == "https"
            and parts.netloc in target_allowed_netlocs()
            and response.ok
            and response.request.resource_type in ("xhr", "fetch")
            and any(
                part.lower() in {"login", "profile", "me", "userinfo", "user-info"} for part in parts.path.split("/")
            )
            and len(responses) < 8
        ):
            responses.append(response)

    page.on("response", observe)
    try:
        await login(page, account)
    finally:
        page.remove_listener("response", observe)
    flags = set()
    for response in responses:
        try:
            value = vip_flag(await response.json(), account)
        except Exception:
            continue
        if type(value) is bool:
            flags.add(value)
    return flags.pop() if len(flags) == 1 else None
