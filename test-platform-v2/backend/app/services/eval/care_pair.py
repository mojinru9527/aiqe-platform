"""Pair the dedicated Test5 single visitor CLI with a narrowly guarded UI operator."""

from __future__ import annotations
import asyncio
import hashlib
import os
import json
import sys
import tempfile
from pathlib import Path
from app.services.eval.care_chat import archive
from app.services.eval.care_journey import messages
from app.services.eval.change_sources import digest

KEYS = "MSG-04 MSG-05 REST-01 HIST-02"


def aligned(items, expected):
    ids = [i.get("id_hash") for i in items]
    return (
        bool(expected)
        and all(ids)
        and len(set(ids)) == len(expected)
        and [i.get("body_hash") for i in items] == [hashlib.sha256(s.encode()).hexdigest()[:12] for s in expected]
        and [i.get("sender") for i in items] == ["visitor", "agent", "visitor", "agent", "agent"][: len(expected)]
    )


async def paired(lab):
    path = Path(os.getenv("QA_CARE_ROOT_" + str(lab.es.project_id), "")) / "acceptance" / "second_visitor.py"
    if not path.is_absolute() or not path.is_file():
        lab.missing(KEYS, "缺少 Test5 单访客工具", "BLOCKED_RESOURCE", "api")
        return
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() in {"PATH", "SYSTEMROOT", "TEMP", "TMP", "WINDIR", "HOME", "USERPROFILE"}
    }
    tag = lab.pair_tag
    env["PYTHONIOENCODING"] = "utf-8"
    with tempfile.TemporaryDirectory() as td:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-u",
            str(path),
            "--execute-test5",
            "--output",
            str(Path(td) / "run.jsonl"),
            "--tag",
            tag,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=env,
            cwd=td,
        )
        events = []

        async def read(step, action=""):
            if action:
                proc.stdin.write((action + "\n").encode())
                await proc.stdin.drain()
            for _ in range(32):
                row = json.loads(await asyncio.wait_for(proc.stdout.readline(), 14))
                events.append(row)
                if row["step"] in ("step_failed", "receipt_timeout") or row.get("same_chat") is False:
                    raise ValueError("incomplete trace")
                if row["step"] == step:
                    return row
            raise ValueError("missing step")

        try:
            fresh = await read("fresh")
            if fresh["tag"] != tag or fresh["status"] != "bot" or not fresh["prefix"]:
                raise ValueError("wrong visitor")
            key = lab.opened[tag] = fresh["prefix"]
            waiting = await read("waiting_snapshot", "queue")
            invalid = await read("after_invalid", "bounds")
            errors = [
                e for e in events if e["step"] == "receipt" and e["kind"] == "chat.error" and not e.get("id_hash")
            ]
            await lab.pick(tag)
            await lab.take(tag)
            texts = [
                tag + "-WAIT 测试访客B，排队留言",
                tag + "-LIVE 在线回复 B",
                tag + "-RETRY 同一请求重试",
                tag + "-OFF1 离线期间第一条",
                tag + "-OFF2 离线期间第二条",
            ]
            await lab.say(tag, texts[1])
            retry = await read("retry_result", "retry")
            await asyncio.sleep(0.5)
            visible = (await messages(lab.panel)).count(texts[2])
            await read("ws_closed", "offline")
            await lab.say(tag, texts[3])
            await lab.say(tag, texts[4])
            await lab.end(tag)
            resumed = await read("after_reopen", "online")
            final = await read("finish", "finish")
            done = await read("end")
            if (
                await asyncio.wait_for(proc.wait(), 6)
                or done.get("confirmed") is not True
                or done.get("needs_staff_check") is not False
            ):
                raise ValueError("unconfirmed cleanup")
            history = await archive(lab, key)
            details = {
                "trace": digest(events),
                "steps": len(events),
                "messages": [v["id_hash"] for v in final["items"]],
            }

            def save(case, **facts):
                lab.record(case, client="api", details=details, **facts)

            save(
                "MSG-04",
                两次明确拒绝=sorted(e["length"] for e in errors) == [3, 2001],
                仍等待=invalid["status"] == "waiting",
                未入账=waiting["items"] == invalid["items"] and aligned(invalid["items"], texts[:1]),
                后续发送=visible == 1,
            )
            save(
                "MSG-05",
                同请求同回执=retry["same_receipt"],
                服务端一次=(retry["stored"], 1),
                工作台一次=(visible, 1),
                归档一次=(history.count(texts[2]), 1),
            )
            save(
                "REST-01",
                断线恢复=aligned(resumed["items"], texts),
                已结束=resumed["status"] == "bot",
                重开后稳定=final["items"] == resumed["items"],
            )
            save("HIST-02", 作者顺序及消息编号=aligned(final["items"], texts), 归档逐条相同=history == texts)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
