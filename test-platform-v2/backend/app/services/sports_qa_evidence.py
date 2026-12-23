"""Bridge fenced runner bundles into AIQE artifacts for sports runs only."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path

from app.aiqe.schemas.contracts import EvidenceFile
from app.services import execution_evidence_store as store

TYPES = {
    ".png": ("screenshot", "image/png"),
    ".zip": ("trace", "application/zip"),
    ".json": ("log", "application/json"),
    ".html": ("dom", "text/html"),
    ".webm": ("video", "video/webm"),
}

# Only our fixed sanitizer reasons may enter a user-visible diagnostic. Never
# forward arbitrary exception text (which may contain local paths or secrets).
TRACE_REJECTIONS = {
    "trace line exceeds 1 MiB budget": ("TRACE_LINE_BUDGET", "Trace单行超过1 MiB脱敏上限"),
    "trace member exceeds 8 MiB budget": ("TRACE_MEMBER_BUDGET", "Trace成员超过8 MiB脱敏上限"),
    "trace expanded size exceeds limit": ("TRACE_ARCHIVE_BUDGET", "Trace展开后超过50 MiB上限"),
    "trace contains too many members": ("TRACE_MEMBER_COUNT", "Trace超过1000个成员上限"),
    "invalid trace archive": ("TRACE_INVALID_ARCHIVE", "Trace压缩包无效"),
    "trace binary resource contains a secret": ("TRACE_SECRET_REJECTED", "Trace二进制成员包含凭据，已拒收"),
    "trace textual resource still contains sensitive data": ("TRACE_SECRET_REJECTED", "Trace文字成员仍含凭据，已拒收"),
}


def sanitize_trace(content: bytes, known_secrets=()) -> bytes:
    try:
        return _sanitize_trace(content, known_secrets)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise store.EvidenceStoreError("invalid trace archive") from exc


def _sanitize_trace(content: bytes, known_secrets=()) -> bytes:
    """Redact archive members, not random compressed bytes; keep a usable Trace ZIP.

    No extraction to disk. Refuse malformed archives/oversized expansion, scan raw
    binary resources for known secrets, and redact textual trace/source members.
    """
    from app.aiqe.services.evidence_redactor import redact

    output = io.BytesIO()
    total = 0
    with zipfile.ZipFile(io.BytesIO(content)) as source, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target:
        if len(source.infolist()) > 1000:
            raise store.EvidenceStoreError("trace contains too many members")
        for info in source.infolist():
            total += info.file_size
            if total > 50 * 1024 * 1024:
                raise store.EvidenceStoreError("trace expanded size exceeds limit")
            if info.file_size > 8 * 1024 * 1024:
                raise store.EvidenceStoreError("trace member exceeds 8 MiB budget")
            raw = source.read(info)
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                if any(value and str(value).encode() in raw for value in known_secrets):
                    raise store.EvidenceStoreError("trace binary resource contains a secret") from None
            else:
                # NDJSON traces and bundled sources are text; redact actual values
                # before recompressing rather than matching ZIP's arbitrary bytes.
                cleaned_lines = []
                for line in io.StringIO(text):
                    if len(line) > 1024 * 1024:
                        raise store.EvidenceStoreError("trace line exceeds 1 MiB budget")
                    try:
                        parsed = json.loads(line)
                    except ValueError:
                        cleaned_lines.append(str(redact(line, known_secrets=known_secrets)))
                    else:
                        cleaned_lines.append(
                            json.dumps(
                                redact(
                                    parsed,
                                    known_secrets=known_secrets,
                                    extra_sensitive_fields=("cookies", "storageState", "localStorage"),
                                ),
                                ensure_ascii=False,
                            )
                            + "\n"
                        )
                cleaned = "".join(cleaned_lines)
                raw = cleaned.encode("utf-8")
                # Scan actual credential values after structured redaction; regex
                # matching token=*** would incorrectly reject masked source text.
                if any(value and str(value) in cleaned for value in known_secrets):
                    raise store.EvidenceStoreError("trace textual resource still contains sensitive data")
            target.writestr(info.filename, raw)
    return output.getvalue()


def redact_runner_execution(execution, inputs: dict):
    """Runner-local credentials are removed before any upload/result report."""
    from app.aiqe.services.evidence_redactor import redact

    secrets = []
    raw = inputs.get("sports_storage_state")
    if raw:
        secrets.append(str(raw))
        try:
            state = json.loads(raw)
            if not isinstance(state, dict) or set(state) - {"cookies", "origins"}:
                raise ValueError("invalid browser state")
            secrets.extend(str(cookie["value"]) for cookie in state.get("cookies", []) if cookie.get("value"))
            secrets.extend(
                str(item["value"])
                for entry in state.get("origins", [])
                for item in entry.get("localStorage", [])
                if item.get("value")
            )
        except (ValueError, TypeError, KeyError, AttributeError):
            # Without a complete secret inventory no original detail or file is safe to report.
            from app.aiqe.services.node_executor import NodeExecution

            return NodeExecution(status="BLOCKED", error_class="SPORTS_AUTH_STATE_INVALID")
    secrets.extend(
        str(value)
        for key, value in (inputs.get("headers") or {}).items()
        if key.lower() in {"authorization", "cookie", "x-api-key"} and value
    )
    execution.detail = redact(execution.detail, known_secrets=secrets)
    execution.data = redact(execution.data, known_secrets=secrets)
    if execution.observation is not None:
        execution.observation = redact(execution.observation, known_secrets=secrets)
    clean_files = []
    seen_names = set()
    for index, file in enumerate(execution.evidence):
        original_name = file.name
        sequence = 0
        while file.name in seen_names:
            sequence += 1
            file = file.model_copy(update={"name": f"{index:04d}-{sequence}-{original_name}"})
        seen_names.add(file.name)
        if file.artifact_type == "trace":
            try:
                clean_files.append(file.model_copy(update={"content": sanitize_trace(file.content, secrets)}))
            except (ValueError, OSError) as exc:
                code, message = TRACE_REJECTIONS.get(
                    str(exc), ("TRACE_SANITIZATION_FAILED", "Trace脱敏未完成，证据未入库")
                )
                rejection = {"code": code, "message": message, "stage": "trace_sanitization"}
                execution.detail.setdefault("sports_evidence_errors", []).append(rejection)
                clean_files.append(
                    EvidenceFile(
                        name=f"trace-rejection-{index:04d}.json",
                        artifact_type="log",
                        mime_type="application/json",
                        content=json.dumps(rejection, ensure_ascii=False).encode("utf-8"),
                    )
                )
                continue  # Required trace is then missing, making the report NOT_PROVEN.
        elif file.mime_type.startswith("text/") or file.mime_type == "application/json":
            clean_files.append(
                file.model_copy(
                    update={
                        "content": str(
                            redact(file.content.decode("utf-8", errors="replace"), known_secrets=secrets)
                        ).encode()
                    }
                )
            )
        elif not any(value.encode() in file.content for value in secrets):
            clean_files.append(file)
    execution.evidence = clean_files
    return execution


def bundle_files(job_id: int, attempt: int) -> list[EvidenceFile]:
    manifest = store.load_manifest(job_id, attempt)
    if not manifest:
        return []
    if manifest.get("job_id") != job_id or manifest.get("attempt") != attempt:
        raise store.EvidenceStoreError("sports bundle identity mismatch")
    result = []
    for entry in manifest.get("files") or []:
        path = store.resolve_file(job_id, attempt, entry["name"])
        content = path.read_bytes()
        sha = hashlib.sha256(content).hexdigest()
        if sha != entry.get("sha256") or len(content) != entry.get("size"):
            raise store.EvidenceStoreError("sports bundle hash mismatch")
        kind, mime = TYPES.get(Path(entry["name"]).suffix.lower(), ("log", "text/plain"))
        if entry["name"].endswith(".request.json"):
            kind = "request"
        elif entry["name"].endswith(".response.json"):
            kind = "response"
        result.append(EvidenceFile(name=entry["name"], artifact_type=kind, mime_type=mime, content=content, sha256=sha))
    return result


def validate_upload(db, job, node_id: str, fencing_token: int | None) -> None:
    from app.aiqe.models.run import TestRun
    from app.aiqe.services import lease

    run = db.get(TestRun, job.run_id) if job.run_id else None
    if run is None or run.source_type != "sports_qa":
        return
    if fencing_token is None:
        raise store.EvidenceStoreError("FENCING_TOKEN_REQUIRED")
    lease.fenced_job_write(db, job_id=job.id, node_id=node_id, attempt=fencing_token)
    lease.assert_current(
        db, node_run_id=job.node_run_id, fencing_token=fencing_token, job_expires_at=job.lease_expires_at, job_id=job.id
    )
