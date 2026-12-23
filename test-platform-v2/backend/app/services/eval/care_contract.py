"""Independent acceptance contracts. Input is an observation, never a collector verdict."""

from __future__ import annotations

import json
from pathlib import Path
from app.services.eval.change_sources import digest
from app.services.eval.care_scope import WEB, PAIR, ALIASES
from app.services.eval.evidence import check
from app.services.eval.planning import CHANNELS
from app.services.eval.care_events import RULES
from app.services.eval.care_routes import REPLAY, INTENTS, SEMANTIC, PARTIAL_ONLY, RETEST, REAL

CHECKS = json.loads(Path(__file__).with_name("care_checks.json").read_text("utf8"))
SPECIAL = {
    "FLOW-04": "并发触发 归属可核 消息唯一",
    "FLOW-05": "确已受理 结束后回执 旧轮唯一 状态未回退",
    "FLOW-06": "结束失败 反馈可见 归属可继续 仅结束一次",
    "HIST-01": "多轮分界 作者对账 顺序次数 时间可见",
    "IM-01": "首次已收 断线丢回执 重连去重 新意图独立",
    "IM-02": "旧快照晚到 顺序唯一 仍接待",
    "IM-07": "坐席离线 两条找回 原归属 可回复",
    "NEXT-03": "在途断线 自动重连 补发和实时 一次送达",
    "AUTH-05": "空态反馈 回车到历史 焦点离开",
    "AUTH-06": "窄屏键盘打开 关闭归焦 无溢出",
    "AUTH-07": "帮助可关闭 字符保留 未误触",
    "UX-01": "键盘申请 键盘发送 焦点可见 关闭归焦",
    "UX-03": "翻译失败 重试成功 回复未阻断 原文隔离",
    "UX-04": "取消保留 未改变归属 焦点未变",
    "VIEW-05": "多语言 权益不遮挡 历史草稿保留",
    "DESK-08": "确认付款提示 取消未成交",
    "DESK-09": "翻译可收起 原始信息不变 访客无译文",
    "QUICK-03": "十五条上限 取消还原",
    "OPS-03": "关闭离线 重开接待 结束在线",
    "IM-05": "模拟限频 提示可恢复 文字保留 仅送达一次",
}
CHECKS.update({k: dict.fromkeys(v.split(), True) for k, v in SPECIAL.items()})
CHECKS.update(
    {
        f"MC-{i:02}": dict.fromkeys(v.split(), True)
        for i, v in enumerate(
            (
                "匿名咨询",
                "排队后接入",
                "原坐席 合并有序",
                "续聊一次",
                "登录身份 昵称一致",
                "头像加载 头像一致",
                "退出隔离",
            ),
            1,
        )
    }
)
TRANSLATION = json.loads(Path(__file__).with_name("care_translation.json").read_text("utf8"))
MATRIX = json.loads(Path(__file__).with_name("care_matrix.json").read_text("utf8"))
CHECKS.update({k: dict.fromkeys(v.split(), True) for k, v in MATRIX.items()})
VERSION = digest(
    [
        CHECKS,
        ALIASES,
        TRANSLATION,
        sorted(REPLAY),
        RULES,
        INTENTS,
        SEMANTIC,
        sorted(PARTIAL_ONLY),
        sorted(RETEST),
        sorted(REAL),
        9,
    ]
)


def contract(key, client, device):
    expected = dict(CHECKS.get(key, {}))
    if key == "VIEW-04":
        for name in list(expected):
            if name.endswith("越界控件数"):
                expected[name.replace("越界控件数", "正文布局")] = True
    if key == "CARE-UI":
        expected["目标端"] = client
        if device.get("resumed"):
            expected.pop("截图")
            expected["沿用空闲测试访客，未保存旧正文"] = True
        if client != WEB:
            expected["实机"] = True
    if client in CHANNELS[2:]:
        if key == "CARE-E2E":
            expected = dict(
                实机=True,
                目标端=True,
                等待推送=True,
                手机到工作台=True,
                坐席回复次数=1,
                人工接入=True,
                重载回复次数=1,
                恢复人工入口=True,
            )
            expected.update({"仅核对本轮发言次数": 2} if device.get("resumed") else {"实机画面": True})
        elif key == "CARE-HOST":
            expected = dict(实机=True, 目标端=True, 主站客服窗口可见=True, 客服来源=True)
        elif key.startswith("MEM-") or key in {"MC-01", "MC-02", "MC-03", "MC-04", "MC-07"}:
            expected.update(实机=True, 目标端=True)
            if key == "MEM-01":
                expected["匿名已验证"] = True
    return expected


def binding(key, client, run, batch):
    return {
        "case": key,
        "client": client,
        "run": run,
        "batch": batch,
        "roles": "visitor+staff"
        if key == "CARE-E2E"
        else "member+staff"
        if key.startswith("MEM-")
        else key.split("-")[0],
    }


def review_digest(device):
    return digest({k: v for k, v in device.items() if k != "language_review"})


def verify_batch_receipt_scope(batch_hash, receipt_batch_hash, planned_cases, receipt_cases):
    """Prevent a narrower single-case rerun receipt from overwriting a full-batch verdict."""
    if not batch_hash or receipt_batch_hash != batch_hash:
        return {"valid": False, "reason": "batch_hash_mismatch"}
    planned = set(planned_cases or [])
    observed = set(receipt_cases or [])
    if not planned:
        return {"valid": False, "reason": "empty_planned_scope"}
    missing = sorted(planned - observed)
    if missing:
        return {"valid": False, "reason": "partial_rerun_cannot_override_batch", "missing_cases": missing}
    return {"valid": True, "reason": "full_batch_verified", "missing_cases": []}


def is_companion_case(case_id: str) -> bool:
    """Companion checks (CARE-UI, MEM-07, MEM-08, etc.) must never merge into the 43 RETEST set."""
    return case_id not in RETEST


def companion_receipt_metadata(case_id: str, probe: dict | None = None) -> dict:
    """Attach isolated companion-receipt metadata, guaranteed excluded from the 43 RETEST denominator."""
    if case_id in RETEST:
        raise ValueError(f"{case_id} belongs to the 43 RETEST suite and cannot be marked companion")
    return {
        "companion_receipt": True,
        "in_retest_43": False,
        "companion_case": case_id,
        "diagnostic_probe": dict(probe or {}),
    }


def complete(row, key, client, kind, batch, run=None, *, race_trials=None):
    device = row.get("device") or {}
    if key in PARTIAL_ONLY or row.get("client") != client or not device or not batch:
        return False
    if kind in {"journey", "entry", "member", "dependency", "host"}:
        actual_run = device.get("run")
        if not actual_run or (run is not None and actual_run != run) or not device.get("timeline"):
            return False
        if device.get("binding") != binding(key, client, actual_run, batch):
            return False
        if client in CHANNELS[2:] and key in REPLAY and device.get("real_device") is not True:
            return False
        if client in CHANNELS[2:] and not device.get("model"):
            return False
        if key in TRANSLATION["plan"]:
            from app.services.eval.care_semantics import assess

            computed = assess(key, device)
            if computed["verdict"] == "FAIL" or device.get("semantic_assessment", computed) != computed:
                return False
            review = device.get("language_review") or {}
            if (
                review.get("binding") != device["binding"]
                or review.get("evidence_sha256") != review_digest(device)
                or not review.get("reviewer")
                or review.get("approved") is not True
            ):
                return False
        if key in TRANSLATION["pairs"]:
            proof = device.get("translation") or {}
            code, role, source, _, draft, _, _ = TRANSLATION["pairs"][key]
            pair = [source, proof.get("preview")]
            if (
                proof.get("source") != source
                or proof.get("draft") != draft
                or proof.get("received") != pair
                or proof.get("restored") != pair
            ):
                return False
            label = TRANSLATION["plan"][key][2].split(" · ")[0]
            from app.services.eval.care_translate import semantic_conflicts

            turns = proof.get("turns", [])
            followups = TRANSLATION["followups"].get(key, [])
            if not isinstance(turns, list) or len(turns) != len(followups):
                return False
            for step, ref in zip(turns, followups, strict=True):
                if (
                    not isinstance(step, dict)
                    or step.get("source") != ref[0]
                    or step.get("draft") != ref[2]
                    or step.get("target") != ("英语" if key == "TR-12" else "阿拉伯语")
                    or not isinstance(step.get("incoming"), str)
                    or not step["incoming"].strip()
                    or not isinstance(step.get("preview"), str)
                    or not step["preview"].strip()
                    or step.get("received") != [ref[0], step["preview"]]
                    or ref[2] in step["received"]
                    or step["incoming"] in step["received"]
                    or type(step.get("delivered")) is not int
                    or step["delivered"] != 1
                    or (key == "TR-12" and "ES-703" not in step["preview"])
                ):
                    return False
            if (
                not isinstance(proof.get("incoming"), str)
                or not isinstance(proof.get("preview"), str)
                or semantic_conflicts(key, proof["incoming"], proof["preview"])
                or proof.get("language") != code
                or proof.get("member") is not ("会员" in role)
                or not proof.get("incoming")
                or not proof.get("preview")
                or proof.get("conflicts")
                or len(proof.get("turns", [])) != len(TRANSLATION["followups"].get(key, []))
                or proof.get("targets") != [label]
                or any(type(proof.get(k)) is not int or proof[k] != 1 for k in ("delivered", "reloaded"))
            ):
                return False
        if key == "TR-25" and client in CHANNELS[2:]:
            ref = TRANSLATION["pairs"]["TR-08"]
            if (
                device.get("source") != ref[2]
                or device.get("draft") != ref[4]
                or not isinstance(device.get("incoming"), str)
                or not device["incoming"].strip()
                or not isinstance(device.get("preview"), str)
                or not device["preview"].strip()
                or device.get("real_device") is not True
                or device.get("english") is not True
                or not str(device.get("conversation", "")).startswith(actual_run + "-")
                or digest(device.get("before")) != digest([1, 1, 0, 1])
                or digest(device.get("restored")) != digest([1, 1, 0, 1])
                or digest(device.get("archive_counts")) != digest([1, 1])
            ):
                return False
        if key == "TR-29":
            from app.services.eval.care_languages import reading_order

            if reading_order(device.get("layout")) is not True:
                return False
        if key in PAIR and not (device.get("trace") and device.get("messages")):
            return False
        if key == "CARE-E2E":
            messages = device.get("messages")
            if not device.get("conversation") or not isinstance(messages, list) or len(messages) != 2:
                return False
            if messages[0] == messages[1] or not all(isinstance(m, str) and m.startswith(actual_run) for m in messages):
                return False
    if kind == "visitor" and not (device.get("model") and device.get("observed_at")):
        return False
    if client == "api" and not device.get("trace"):
        return False
    expected = contract(key, client, device)
    if (
        key == "MC-19"
        and race_trials is not None
        and (not isinstance(device.get("trials"), list) or len(device["trials"]) != race_trials)
    ):
        return False
    if key in REPLAY:
        from app.services.eval.care_events import checked

        if not checked(key, device, expected):
            return False
    rows = row.get("assertions", [])
    if not expected or len(rows) != len(expected) or {a.get("check") for a in rows} != set(expected):
        return False
    for a in rows:
        name = a["check"]
        ref = check(name, a.get("actual"), expected[name])
        if (
            ref["status"] != "PASS"
            or a.get("status") != "PASS"
            or json.dumps(a.get("expected")) != json.dumps(expected[name])
        ):
            return False
    return True
