"""Correlate authorized event snapshots. A successful command is not a client observation."""

from __future__ import annotations

from functools import partial
from typing import Any

from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.verification.checks import Checks, Unavailable, collect_parallel
from app.qa_agent.verification.sources import (
    APP_CLIENTS,
    CHAT_FIELDS,
    WEB_CLIENTS,
    Evidence,
    clients_for,
    names,
    object_keys,
)


def _time(data: dict[str, Any], key: str) -> int:
    value = data.get(key)
    if type(value) is not int or value <= 0 or value > data["observed_ms"]:
        raise Unavailable(f"缺少有效时间 {key}")
    return value


def _boolean(data: dict[str, Any], key: str) -> bool:
    value = data.get(key)
    if type(value) is not bool:
        raise Unavailable(f"缺少观察 {key}")
    return value


def _event_window(data: dict[str, Any]) -> tuple[int, int]:
    at = _time(data, "event_ms")
    budget = data.get("budget_ms")
    if type(budget) is not int or not 0 < budget <= 3600000:
        raise Unavailable("未取得已确认的传播时限")
    if data["observed_ms"] - at > 3600000:
        raise Unavailable("事件已超出本次实时核验范围")
    return at, budget


def _snapshot_ref(data: dict[str, Any]) -> dict[str, Any]:
    return {key: data[key] for key in ("observed_ms", "source_ref", "version_ref")}


def _chat(data: dict[str, Any], at: int, budget: int, sent_ms: int) -> tuple[bool, str]:
    sent, removed, history, reconnected, switched = [
        _time(data, k) for k in ("displayed_ms", "removed_ms", "history_ms", "reconnected_ms", "switched_ms")
    ]
    if not sent_ms <= sent < at <= removed <= min(history, reconnected, switched):
        return False, "显示、撤回、历史或重连时序异常"
    if removed - at > budget:
        return False, f"撤回晚到 {removed - at} ms"
    if _boolean(data, "locally_muted"):
        return False, "个人屏蔽不能证明全局撤回"
    for key, label in [("history_visible", "历史"), ("reconnect_visible", "重连"), ("switch_visible", "切流")]:
        if _boolean(data, key):
            return False, f"{label}后原消息仍可见"
    return True, f"{removed - at} ms 后消失，历史、重连和切流均未复现"


def _ad(data: dict[str, Any], at: int, budget: int) -> tuple[bool, str]:
    start, last, first, later, foreground = [
        _time(data, k) for k in ("ad_start_ms", "last_ad_ms", "first_live_ms", "next_live_ms", "foreground_ms")
    ]
    if not start <= last < first < later or not start < at <= first <= foreground:
        return False, "广告帧、关闭事件和直播画面顺序不符"
    if first - at > budget:
        return False, f"直播首帧晚到 {first - at} ms"
    if not _boolean(data, "video_visible") or _boolean(data, "foreground_ad"):
        return False, "无直播画面或回前台仍是广告"
    begin, end = data.get("position_ms"), data.get("next_position_ms")
    if type(begin) is not int or type(end) is not int:
        raise Unavailable("缺少两次有效的播放时钟读数")
    if begin < 0 or end <= begin:
        return False, "播放时钟未推进"
    stream = data.get("live_stream_id")
    if not isinstance(stream, str) or not stream.strip():
        raise Unavailable("未取得恢复播放的直播流标识")
    if stream != data.get("expected_stream_id"):
        return False, "直播流与活动关联不符"
    return True, f"最后广告帧相对关闭 {last - at} ms，直播首帧 {first - at} ms，时钟推进 {end - begin} ms"


def reconcile(
    checks: Checks,
    evidence: Evidence,
    params: dict[str, Any],
    target: dict[str, str],
    *,
    event_ms: int | None = None,
    mandatory_config: bool = False,
) -> None:
    sources = names(params.get("sources"), [], maximum=3)
    if mandatory_config and "konfi" not in sources:
        sources.insert(0, "konfi")
    if not set(sources).issubset({"konfi", "db", "log"}):
        raise Unavailable("取证来源必须为 Konfi、DB 或日志")
    location: dict[str, Any] = {k: target[k] for k in ("site", "node", "sport") if k in target}
    for source in sources:
        fields = {
            "konfi": ("form_key", "config_version", "channel", "locale"),
            "db": ("user_alias",),
            "log": ("trace_id", "service"),
        }[source]
        try:
            scope = {**target, **object_keys(params, *fields)}
            data = evidence.get(source, "auditor", scope)
            if source == "konfi":
                ok = _boolean(data, "active") and _time(data, "effective_ms") <= (event_ms or checks.started_ms)
            elif source == "db":
                ok = _boolean(data, "entity_matches") and _time(data, "persisted_ms") >= (event_ms or 1)
            else:
                consumed_at = _time(data, "consumed_ms")
                ok = _boolean(data, "consumed") and (event_ms or checks.started_ms) <= consumed_at
            checks.add(
                source.upper(),
                "同对象、版本和时间窗",
                "已核对" if ok else "状态或时间不符",
                ok,
                role="auditor",
                **location,
                **_snapshot_ref(data),
            )
        except Unavailable as exc:
            checks.add(source.upper(), "同对象只读汇总", str(exc), None, role="auditor", **location)
        except Exception as exc:
            checks.add(
                source.upper(),
                "同对象只读汇总",
                f"来源不可用（{type(exc).__name__}）",
                None,
                role="auditor",
                **location,
            )


def check_event(checks: Checks, evidence: Evidence, params: dict[str, Any]) -> None:
    clients = clients_for(params, multiple=checks.flow != "chat_recall")
    if checks.flow != "chat_recall":
        _observe_event(checks, evidence, params, clients)
        return

    # Even identical numeric room/user IDs have independent meanings in the two systems.
    groups = {
        name: [client for client in clients if client in allowed]
        for name, allowed in (("web", WEB_CLIENTS), ("app", APP_CLIENTS))
        if allowed.intersection(clients)
    }
    checks.target["clients"] = clients
    if "app" not in groups and any("app_" + k in params for k in CHAT_FIELDS):
        raise Unavailable("提供了 App 聊天室目标，请指定原生观察端")
    for name, group in groups.items():
        section = Checks(checks.flow, checks.oracle, checks.run_id, checks.started_ms)
        section.target.update(account_scope=name, clients=group)
        values = params
        if name == "app" and (len(groups) > 1 or any("app_" + k in params for k in CHAT_FIELDS)):
            # Never fill missing native IDs, viewer aliases or audit selectors from Web.
            values = {k: params.get("app_" + k) for k in CHAT_FIELDS}
            values["sources"] = params.get("sources")
        if len(group) < 2:
            section.add(group[0].upper(), "同一账号体系内的两端独立观察",
                        "Web 与 App 的用户和弹幕隔离，不能互为第二个观察端", None, role=f"viewer:{group[0]}")
        else:
            try:
                _observe_event(section, evidence, values, group)
            except Unavailable as exc:
                section.add("前置证据", "独立聊天室证据", str(exc), None)
        for item in section.items:
            item["scope"]["account_scope"] = name
        checks.items.extend(section.items)
        if len(groups) == 1:
            checks.target.update(section.target)
        else:
            checks.target[name] = section.target


def _observe_event(checks: Checks, evidence: Evidence, params: dict[str, Any], clients: list[str]) -> None:
    chat = checks.flow == "chat_recall"
    fields = (
        ("room_id", "message_id")
        if chat
        else ("match_id", "phase", "slot_id", "activity_id", "activity_version", "stream_id")
    )
    role = "moderator" if chat else "operator"
    checks.target["clients"] = clients

    def block_viewers() -> None:
        for client in clients:
            checks.add(client.upper(), "同一事件后的客户端状态", "等待管理端确认事件", None, role=f"viewer:{client}")

    try:
        target = object_keys(params, "event_id", *fields)
        if chat:
            target["account_scope"] = checks.target["account_scope"]
        target["object_type"] = "room_message" if chat else "halftime_ad"
        target["object_key"] = target["message_id" if chat else "activity_id"]
        checks.target.update(target)
        event = evidence.get("event", role, target)
        at, budget = _event_window(event)
        action = event.get("action")
        if not isinstance(action, str) or not action.strip():
            raise Unavailable("缺少管理端操作类型")
        ok = action == ("global_recall" if chat else "close_halftime") and _boolean(event, "confirmed")
        if chat:
            ok = ok and _time(event, "sent_ms") < at
        else:
            ok = ok and _boolean(event, "material_present") and target["phase"] == "halftime"
    except Exception as exc:
        reason = str(exc) if isinstance(exc, Unavailable) else "管理端事件暂不可用"
        checks.add("管理端", "本次事件", reason, None, role=role)
        block_viewers()
        return
    checks.add(
        "管理端",
        "全局撤回" if chat else "中场关闭广告",
        "已确认事件" if ok else "事件类型、时序或素材不符",
        ok,
        role=role,
        event_ms=at,
        budget_ms=budget,
        **_snapshot_ref(event),
    )
    if not ok:
        block_viewers()
        return
    jobs = {
        client: partial(evidence.get, "device", f"viewer:{client}", {**target, "client": client}) for client in clients
    }
    if chat:
        try:
            control = object_keys(params, "control_room_id", "control_message_id")
            if control["control_room_id"] == target["room_id"]:
                raise Unavailable("异房对照不能使用原房间")
            jobs["control"] = partial(evidence.get, "device", "control", {**target, **control})
        except Unavailable as exc:
            checks.add("异房对照", "其他房间消息保留", str(exc), None, role="control")
    observations = collect_parallel(jobs)
    devices: set[str] = set()
    viewers: set[str] = set()
    for client in jobs:
        datum = observations[client]
        is_control = client == "control"
        expected = "其他房间消息保留" if is_control else ("撤回且不复现" if chat else "直播画面恢复并推进")
        role = "control" if is_control else f"viewer:{client}"
        try:
            if isinstance(datum, Unavailable):
                raise datum
            if _time(datum, "event_ms") != at:
                raise Unavailable("证据重复或不是同一次事件")
            if is_control:
                ok = _boolean(datum, "visible") and _time(datum, "checked_ms") >= at
                actual = "对照消息仍可见" if ok else "其他房间消息受影响"
            else:
                identity = object_keys(datum, "device_id", "viewer_alias")
                if (
                    identity["device_id"] in devices
                    or identity["viewer_alias"] in viewers
                    or datum.get("platform") != client
                    or (client in APP_CLIENTS and datum.get("native") is not True)
                    or (client in WEB_CLIENTS and datum.get("native", False) is not False)
                ):
                    raise Unavailable("设备、观众重复或实际平台不符")
                devices.add(identity["device_id"])
                viewers.add(identity["viewer_alias"])
                if chat:
                    ok, actual = _chat(datum, at, budget, event["sent_ms"])
                else:
                    ok, actual = _ad({**datum, "expected_stream_id": target["stream_id"]}, at, budget)
            checks.add(
                client.upper(),
                expected,
                actual,
                ok,
                role=role,
                **_snapshot_ref(datum),
                device_ref=stable_digest(datum.get("device_id"))[:12] if not is_control else "",
            )
        except Unavailable as exc:
            checks.add(client.upper(), expected, str(exc), None, role=role)
    reconcile(checks, evidence, params, target, event_ms=at, mandatory_config=not chat)
