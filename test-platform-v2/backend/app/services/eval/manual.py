"""Manual observations remain human attestations. Never accept a mere verdict as evidence."""

from __future__ import annotations

import base64
import hashlib
import re
import struct
import zlib

from sqlalchemy import select

from app.models.eval_set import EvalItem, EvalSet
from app.services.eval.mobile_h5 import store_screenshots
from app.services.eval.news_evidence import artifacts_valid, digest


def _png(encoded: str) -> bytes:
    if not isinstance(encoded, str) or len(encoded) > 4 * 1024 * 1024:
        raise ValueError("请附不超过 3 MiB 的脱敏 PNG")
    try:
        data = base64.b64decode(encoded, validate=True)
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError
        offset = 8
        seen: list[bytes] = []
        compressed = bytearray()
        while offset < len(data):
            size, tag = struct.unpack_from(">I4s", data, offset)
            end = offset + 8 + size
            if zlib.crc32(data[offset + 4 : end]) != struct.unpack_from(">I", data, end)[0]:
                raise ValueError
            if tag == b"IHDR":
                w, h = struct.unpack_from(">II", data, offset + 8)
                if not (16 <= w <= 16384 and 16 <= h <= 16384 and size == 13 and not seen):
                    raise ValueError
            if tag == b"IDAT" and size:
                compressed.extend(data[offset + 8 : end])
                seen.append(tag)
            elif tag in (b"IHDR", b"IEND"):
                seen.append(tag)
            offset = end + 4
        if not seen or seen[0] != b"IHDR" or seen[-1] != b"IEND" or b"IDAT" not in seen:
            raise ValueError
        stream = zlib.decompressobj()
        pixels = stream.decompress(compressed, 32 * 1024 * 1024)
        if not stream.eof or stream.unused_data or len(pixels) < h * (1 + (w + 7) // 8):
            raise ValueError
        return data
    except (ValueError, struct.error, zlib.error) as exc:
        raise ValueError("通过结论需要有效的脱敏现场 PNG 截图") from exc


def attest(db, es, item, entry: dict, summary: dict) -> None:
    if (
        not es.eval_set_hash
        or len(entry["note"]) < 5
        or re.fullmatch(r"(ok|pass|通过|正常|成功|测试通过|[.。\s])+", entry["note"], re.I)
    ):
        raise ValueError("通过需要冻结基线和具体实测值，不能只填 OK")
    fields = {}
    for k in ("build", "role", "environment"):
        val = summary.get(k)
        if not isinstance(val, str) or not val.strip() or len(val) > 128:
            raise ValueError("请填写实际构建号、角色和测试环境")
        fields[k] = val.strip()
    if fields["environment"].lower() not in {"test", "test5"}:
        raise ValueError("证据环境不属于测试环境")
    data = _png(summary.get("evidence_png", ""))
    sha = hashlib.sha256(data).hexdigest()
    # Scope deduplication to this project. Never re-use an earlier proof in a retest.
    candidates = db.scalars(
        select(EvalItem.execution_summary_json)
        .join(EvalSet, EvalSet.id == EvalItem.eval_set_id)
        .where(EvalSet.project_id == es.project_id, EvalItem.execution_summary_json.contains(sha))
        .limit(1)
    )
    if candidates.first():
        raise ValueError("截图已使用，请提交本次目标端的独立取证")
    shots = store_screenshots(es.project_id, es.id, {"screenshot_png": data})
    if shots.get("initial") != sha:
        raise ValueError("截图未保存，不能确认通过")
    entry.update(**fields, device={"screenshots": shots}, evidence_type="human", set_hash=es.eval_set_hash)
    entry["proof"] = digest([es.id, item.id, entry])


def valid(es, item, history, clients, checked) -> bool:
    latest = {h.get("client"): h for h in history}
    for client in clients:
        entry = latest.get(client, {})
        payload = {k: v for k, v in entry.items() if k != "proof"}
        if (
            entry.get("outcome") != "PASS"
            or not es.eval_set_hash
            or entry.get("set_hash") != es.eval_set_hash
            or entry.get("proof") != digest([es.id, item.id, payload])
            or not entry.get("device", {}).get("screenshots")
            or not artifacts_valid(es, entry, checked)
        ):
            return False
    return True
