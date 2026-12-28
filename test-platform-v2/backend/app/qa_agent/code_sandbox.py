"""Controlled Code-Act Sandbox Executor (100% project-agnostic, Fail-Closed).

Allows the Senior QA Agent to synthesize and safely execute bounded Python probes
(HTTP / Playwright / WebSocket) when fixed primitives are insufficient, while enforcing:
1. Static AST whitelist & dangerous-call ban before any execution.
2. Runtime TargetBoundary enforcement (`SandboxHttpGuard` for httpx & Playwright `page.route`).
3. Strict process timeout (default 60s, max 180s) & 2MB output cap with mandatory cleanup callback.
4. Standardized redacted whitebox trace steps (`RunTraceStep`) ready for DB persistence.
"""

from __future__ import annotations

import ast
import ipaddress
import json
import os
import subprocess
import posixpath
import sys
import tempfile
import textwrap
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, Field

from app.aiqe.services.evidence_redactor import redact_result
from app.qa_agent.pack_loader import stable_digest
from app.qa_agent.risk_policy import normalize_origin
from app.qa_agent.schema import ProjectPackConfig

DEFAULT_TIMEOUT_SECONDS = 60
MAX_TIMEOUT_SECONDS = 180
MAX_OUTPUT_BYTES = 2 * 1024 * 1024  # 2 MiB

ALLOWED_IMPORT_ROOTS: frozenset[str] = frozenset(
    {
        "httpx",
        "playwright",
        "websockets",
        "json",
        "re",
        "asyncio",
        "time",
        "unicodedata",
        "math",
        "datetime",
        "hashlib",
        "base64",
        "collections",
        "dataclasses",
        "typing",
        "itertools",
        "functools",
        "statistics",
        "string",
    }
)

ALLOWED_EXACT_IMPORTS: frozenset[str] = frozenset({"urllib.parse"})

FORBIDDEN_IMPORT_ROOTS: frozenset[str] = frozenset(
    {
        "os",
        "sys",
        "subprocess",
        "shutil",
        "socket",
        "http",
        "ftplib",
        "smtplib",
        "ctypes",
        "importlib",
        "pickle",
        "marshal",
        "tempfile",
        "pathlib",
        "glob",
        "signal",
        "multiprocessing",
        "threading",
        "builtins",
        "inspect",
        "gc",
        "pty",
        "fcntl",
        "resource",
        "winreg",
    }
)

FORBIDDEN_BUILTINS: frozenset[str] = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "__import__",
        "breakpoint",
        "input",
        "globals",
        "locals",
        "vars",
        "getattr",
        "setattr",
        "delattr",
        "memoryview",
    }
)

FORBIDDEN_ATTRS: frozenset[str] = frozenset(
    {
        "__subclasses__",
        "__bases__",
        "__base__",
        "__mro__",
        "__builtins__",
        "__globals__",
        "__code__",
        "__class__",
        "__dict__",
        "__import__",
        "__loader__",
        "__spec__",
        "system",
        "popen",
        "Popen",
        "spawn",
        "spawnl",
        "spawnv",
        "fork",
        "kill",
        "unlink",
        "rmdir",
        "rmtree",
    }
)

PERMANENT_DENIED_PATHS: tuple[str, ...] = (
    "/pay",
    "/payment",
    "/recharge",
    "/withdraw",
    "/refund",
    "/transfer",
    "/drop",
)

_WRITE_OPEN_MODES = ("w", "a", "x", "+")


class AstAuditResult(BaseModel):
    ok: bool
    violations: list[str] = Field(default_factory=list)
    imports: list[str] = Field(default_factory=list)


class RunTraceStep(BaseModel):
    """Standardized whitebox execution trace step persisted to `qa_run_traces`."""

    step_index: int = Field(ge=0)
    step_id: str = Field(min_length=1, max_length=80)
    status: Literal["PASS", "FAIL", "BLOCKED", "SKIPPED"] = "PASS"
    thought: str = ""
    action: dict[str, Any] = Field(default_factory=dict)
    observation: dict[str, Any] = Field(default_factory=dict)
    screenshot_ref: str = ""
    assertions: list[dict[str, Any]] = Field(default_factory=list)
    duration_ms: int = Field(default=0, ge=0)
    created_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class CodeActExecutionResult(BaseModel):
    """Sealed, redacted result of one Code-Act sandbox probe execution."""

    run_id: str
    outcome: Literal["PASS", "FAIL", "BLOCKED", "TIMEOUT"]
    exit_code: int = -1
    duration_ms: int = 0
    timed_out: bool = False
    output_truncated: bool = False
    cleanup_invoked: bool = False
    ast_audit: AstAuditResult
    stdout: str = ""
    stderr: str = ""
    trace_steps: list[RunTraceStep] = Field(default_factory=list)
    blocked_reason: str = ""
    redacted_fields: list[str] = Field(default_factory=list)
    result_proof: str = ""


def _is_write_open_call(node: ast.Call) -> tuple[bool, str]:
    """Detect `open(...)` attempting writes or escaping workspace."""
    if not isinstance(node.func, ast.Name) or node.func.id != "open":
        return False, ""
    mode_val: str | None = None
    if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str):
        mode_val = node.args[1].value
    for kw in node.keywords:
        if kw.arg == "mode":
            if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                mode_val = kw.value.value
            else:
                return True, "FORBIDDEN_OPEN_DYNAMIC_MODE: open() mode must be a static read-only literal"
    if len(node.args) >= 2 and mode_val is None:
        return True, "FORBIDDEN_OPEN_DYNAMIC_MODE: open() mode must be a static read-only literal"
    if mode_val and any(flag in mode_val for flag in _WRITE_OPEN_MODES):
        return True, f"FORBIDDEN_OPEN_WRITE: open(..., mode={mode_val!r}) is prohibited in sandbox"
    if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
        raw_path = node.args[0].value
        if ".." in raw_path or raw_path.startswith(("/", "\\")) or (len(raw_path) >= 2 and raw_path[1] == ":"):
            return True, f"FORBIDDEN_OPEN_OUTSIDE_WORKSPACE: path {raw_path!r} escapes sandbox workspace"
    return True, "FORBIDDEN_OPEN_FILE_ACCESS: direct file open() is prohibited in Code-Act sandbox"


def validate_sandbox_script(code: str) -> AstAuditResult:
    """Perform fail-closed static AST security inspection prior to executing any Code-Act script."""
    if not isinstance(code, str) or not code.strip():
        return AstAuditResult(ok=False, violations=["EMPTY_SCRIPT: sandbox code must be non-empty"])

    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return AstAuditResult(ok=False, violations=[f"SYNTAX_ERROR: line {exc.lineno}: {exc.msg}"])

    violations: list[str] = []
    imports: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod = alias.name
                root = mod.split(".", 1)[0]
                imports.append(mod)
                if mod in ALLOWED_EXACT_IMPORTS:
                    continue
                if root in FORBIDDEN_IMPORT_ROOTS or root not in ALLOWED_IMPORT_ROOTS:
                    violations.append(f"FORBIDDEN_IMPORT: module '{mod}' is not in sandbox whitelist")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            root = mod.split(".", 1)[0]
            imports.append(mod)
            if node.level and node.level > 0:
                violations.append("FORBIDDEN_RELATIVE_IMPORT: relative imports are prohibited in sandbox")
            elif mod in ALLOWED_EXACT_IMPORTS or any(mod.startswith(f"{ex}.") for ex in ALLOWED_EXACT_IMPORTS):
                continue
            elif root in FORBIDDEN_IMPORT_ROOTS or root not in ALLOWED_IMPORT_ROOTS:
                violations.append(f"FORBIDDEN_IMPORT_FROM: module '{mod}' is not in sandbox whitelist")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                fname = node.func.id
                if fname in FORBIDDEN_BUILTINS:
                    violations.append(f"FORBIDDEN_BUILTIN: call to '{fname}()' is prohibited")
                elif fname == "open":
                    bad, reason = _is_write_open_call(node)
                    if bad:
                        violations.append(reason)
            elif isinstance(node.func, ast.Attribute):
                if node.func.attr in FORBIDDEN_ATTRS:
                    violations.append(f"FORBIDDEN_CALL_ATTR: call to '.{node.func.attr}()' is prohibited")
        elif isinstance(node, ast.Attribute):
            if node.attr in FORBIDDEN_ATTRS:
                violations.append(f"FORBIDDEN_ATTRIBUTE: access to '.{node.attr}' is prohibited")

    return AstAuditResult(ok=not violations, violations=violations, imports=sorted(set(imports)))


def _is_private_ip_host(host: str, allow_private_cidrs: Sequence[str]) -> bool:
    clean = (host or "").strip().lower().strip("[]")
    if not clean:
        return True
    if clean in {"localhost", "localhost.localdomain"}:
        return not any(c in {"127.0.0.0/8", "127.0.0.1/32", "localhost"} for c in allow_private_cidrs)
    try:
        ip_obj = ipaddress.ip_address(clean)
    except ValueError:
        return False
    if not (ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved):
        return False
    for cidr in allow_private_cidrs:
        try:
            if ip_obj in ipaddress.ip_network(cidr, strict=False):
                return False
        except ValueError:
            continue
    return True


class SandboxHttpGuard:
    """Fail-closed outbound request boundary validator for httpx & Playwright routes."""

    def __init__(
        self,
        *,
        allowed_origins: Sequence[str],
        denied_paths: Sequence[str] = (),
        allow_private_cidrs: Sequence[str] = (),
    ) -> None:
        self.allowed_origins: frozenset[str] = frozenset(
            orig for o in allowed_origins if (orig := self._normalize_any_origin(o))
        )
        merged_denied = list(PERMANENT_DENIED_PATHS) + [p for p in denied_paths if p]
        self.denied_paths: tuple[str, ...] = tuple(dict.fromkeys(p.strip().lower() for p in merged_denied if p.strip()))
        self.allow_private_cidrs: tuple[str, ...] = tuple(allow_private_cidrs)

    @staticmethod
    def _normalize_any_origin(url: str) -> str:
        parsed = urlsplit((url or "").strip())
        scheme = parsed.scheme.lower()
        if scheme in ("ws", "wss"):
            http_scheme = "https" if scheme == "wss" else "http"
            return f"{http_scheme}://{parsed.netloc.lower()}" if parsed.netloc else ""
        return normalize_origin(url)

    def check_url(self, url: str) -> tuple[bool, str]:
        raw = (url or "").strip()
        parsed = urlsplit(raw)
        if parsed.scheme.lower() not in ("http", "https", "ws", "wss") or not parsed.netloc:
            return False, f"INVALID_URL_SCHEME: {raw!r}"
        origin = self._normalize_any_origin(raw)
        if not self.allowed_origins:
            return False, "EMPTY_ALLOWED_ORIGINS: sandbox requires explicit allowed_origins"
        if origin not in self.allowed_origins:
            return False, f"ORIGIN_NOT_ALLOWED: {origin} is outside allowed_origins"
        host = parsed.hostname or ""
        if _is_private_ip_host(host, self.allow_private_cidrs):
            # Explicitly allow loopback/private ONLY if exact origin was explicitly declared
            # AND allow_private_cidrs explicitly opts into it (or localhost is not bypassing proxy).
            # For SSRF safety, metadata/unlisted private IPs are already rejected by origin check,
            # and even listed private IPs require allow_private_cidrs unless explicitly allowed.
            return False, f"PRIVATE_NETWORK_BLOCKED: host {host!r} requires explicit allow_private_cidrs"
        raw_path = unquote(parsed.path or "/")
        norm_path = posixpath.normpath(raw_path).replace("\\", "/").lower()
        path_low = f"{raw_path.lower()} {norm_path}"
        for denied in self.denied_paths:
            if denied in path_low:
                return False, f"DENIED_PATH_BLOCKED: path '{parsed.path}' matches forbidden rule '{denied}'"
        return True, ""

    def assert_allowed(self, url: str) -> None:
        ok, reason = self.check_url(url)
        if not ok:
            raise PermissionError(reason)

    def httpx_sync_hook(self, request: Any) -> None:
        self.assert_allowed(str(request.url))

    async def httpx_async_hook(self, request: Any) -> None:
        self.assert_allowed(str(request.url))

    def build_playwright_route_handler(self) -> Callable[[Any], Any]:
        """Return a Playwright `page.route('**/*', handler)` callback enforcing target boundaries."""

        def _handle(route: Any) -> Any:
            url = str(getattr(route.request, "url", ""))
            ok, _reason = self.check_url(url)
            if not ok:
                return route.abort("blockedbyclient")
            return route.continue_()

        return _handle


def build_guard_from_pack(pack: ProjectPackConfig, environment: str = "test") -> SandboxHttpGuard:
    """Build a fail-closed `SandboxHttpGuard` from a ProjectPackConfig and target environment."""
    env = pack.environments.get(environment)
    origins: list[str] = list(pack.target_boundary.allowed_origins)
    if env is not None:
        for u in (env.web_url, env.api_url, env.admin_url, *env.extra_urls.values()):
            if u:
                origins.append(u)
    return SandboxHttpGuard(
        allowed_origins=origins,
        denied_paths=pack.target_boundary.denied_paths,
        allow_private_cidrs=pack.target_boundary.allow_private_cidrs,
    )


def _build_subprocess_harness(
    user_code: str,
    *,
    allowed_origins: list[str],
    denied_paths: list[str],
    allow_private_cidrs: list[str],
    trace_file: str,
) -> str:
    """Generate a self-contained guarded Python script executed inside the sandbox subprocess."""
    config_json = json.dumps(
        {
            "allowed_origins": allowed_origins,
            "denied_paths": denied_paths,
            "allow_private_cidrs": allow_private_cidrs,
            "trace_file": trace_file,
        },
        ensure_ascii=False,
    )
    prelude = textwrap.dedent(
        f"""
        import ipaddress as _ipaddress
        import json as _json
        import time as _time
        from datetime import datetime as _dt, timezone as _tz
        from urllib.parse import urlsplit as _urlsplit

        _SANDBOX_CFG = _json.loads({config_json!r})
        _ALLOWED_ORIGINS = set(_SANDBOX_CFG["allowed_origins"])
        _DENIED_PATHS = tuple(_SANDBOX_CFG["denied_paths"])
        _ALLOW_CIDRS = tuple(_SANDBOX_CFG["allow_private_cidrs"])
        _TRACE_FILE = _SANDBOX_CFG["trace_file"]
        _TRACE_STEPS = []

        def _norm_origin(url: str) -> str:
            p = _urlsplit(str(url or "").strip())
            sc = p.scheme.lower()
            if sc in ("ws", "wss"):
                sc = "https" if sc == "wss" else "http"
            return f"{{sc}}://{{p.netloc.lower()}}" if sc in ("http", "https") and p.netloc else ""

        def _check_sandbox_url(url: str) -> None:
            raw = str(url or "").strip()
            p = _urlsplit(raw)
            if p.scheme.lower() not in ("http", "https", "ws", "wss") or not p.netloc:
                raise PermissionError(f"INVALID_URL_SCHEME: {{raw!r}}")
            orig = _norm_origin(raw)
            if not _ALLOWED_ORIGINS or orig not in _ALLOWED_ORIGINS:
                raise PermissionError(f"ORIGIN_NOT_ALLOWED: {{orig}}")
            host = (p.hostname or "").strip().lower().strip("[]")
            is_priv = False
            if host in ("localhost", "localhost.localdomain"):
                is_priv = True
            else:
                try:
                    ip = _ipaddress.ip_address(host)
                    is_priv = ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                except ValueError:
                    is_priv = False
            if is_priv:
                permitted = False
                for cidr in _ALLOW_CIDRS:
                    if cidr == "localhost" and host == "localhost":
                        permitted = True
                        break
                    try:
                        if _ipaddress.ip_address(host) in _ipaddress.ip_network(cidr, strict=False):
                            permitted = True
                            break
                    except ValueError:
                        continue
                if not permitted:
                    raise PermissionError(f"PRIVATE_NETWORK_BLOCKED: {{host}}")
            from urllib.parse import unquote as _unquote
            import posixpath as _posixpath
            _raw_p = _unquote(p.path or "/")
            path_low = f"{{_raw_p.lower()}} {{_posixpath.normpath(_raw_p).replace('\\\\', '/').lower()}}"
            for dp in _DENIED_PATHS:
                if dp and dp in path_low:
                    raise PermissionError(f"DENIED_PATH_BLOCKED: {{p.path}} matches {{dp}}")

        try:
            import httpx as _httpx
            _orig_client_init = _httpx.Client.__init__
            _orig_async_init = _httpx.AsyncClient.__init__

            def _guarded_client_init(self, *args, **kwargs):
                hooks = dict(kwargs.get("event_hooks") or {{}})
                req_hooks = list(hooks.get("request") or [])
                req_hooks.insert(0, lambda req: _check_sandbox_url(str(req.url)))
                hooks["request"] = req_hooks
                kwargs["event_hooks"] = hooks
                return _orig_client_init(self, *args, **kwargs)

            async def _async_check(req):
                _check_sandbox_url(str(req.url))

            def _guarded_async_init(self, *args, **kwargs):
                hooks = dict(kwargs.get("event_hooks") or {{}})
                req_hooks = list(hooks.get("request") or [])
                req_hooks.insert(0, _async_check)
                hooks["request"] = req_hooks
                kwargs["event_hooks"] = hooks
                return _orig_async_init(self, *args, **kwargs)

            _httpx.Client.__init__ = _guarded_client_init
            _httpx.AsyncClient.__init__ = _guarded_async_init
        except ModuleNotFoundError as exc:
            if exc.name != "httpx":
                raise

        try:
            import websockets as _ws
            _orig_ws_connect = getattr(_ws, "connect", None)
            if callable(_orig_ws_connect):
                def _guarded_ws_connect(uri, *args, **kwargs):
                    _check_sandbox_url(str(uri))
                    return _orig_ws_connect(uri, *args, **kwargs)
                _ws.connect = _guarded_ws_connect
        except ModuleNotFoundError as exc:
            if exc.name != "websockets":
                raise

        try:
            from playwright.sync_api import BrowserContext as _SyncCtx
            _orig_sync_new_page = _SyncCtx.new_page

            def _guarded_sync_new_page(self, *args, **kwargs):
                page = _orig_sync_new_page(self, *args, **kwargs)
                def _route_handler(route):
                    try:
                        _check_sandbox_url(str(route.request.url))
                        route.continue_()
                    except Exception:
                        route.abort("blockedbyclient")
                page.route("**/*", _route_handler)
                return page

            _SyncCtx.new_page = _guarded_sync_new_page
        except ModuleNotFoundError as exc:
            if exc.name != "playwright":
                raise

        try:
            from playwright.async_api import BrowserContext as _AsyncCtx
            _orig_async_new_page = _AsyncCtx.new_page

            async def _guarded_async_new_page(self, *args, **kwargs):
                page = await _orig_async_new_page(self, *args, **kwargs)
                async def _async_route_handler(route):
                    try:
                        _check_sandbox_url(str(route.request.url))
                        await route.continue_()
                    except Exception:
                        await route.abort("blockedbyclient")
                await page.route("**/*", _async_route_handler)
                return page

            _AsyncCtx.new_page = _guarded_async_new_page
        except ModuleNotFoundError as exc:
            if exc.name != "playwright":
                raise

        def emit_trace(
            step_id: str,
            *,
            thought: str = "",
            action: dict | None = None,
            observation: dict | None = None,
            status: str = "PASS",
            screenshot_ref: str = "",
            assertions: list | None = None,
            duration_ms: int = 0,
        ) -> None:
            _TRACE_STEPS.append({{
                "step_index": len(_TRACE_STEPS),
                "step_id": str(step_id or f"step-{{len(_TRACE_STEPS)+1}}")[:80],
                "status": status if status in ("PASS", "FAIL", "BLOCKED", "SKIPPED") else "BLOCKED",
                "thought": str(thought or ""),
                "action": action if isinstance(action, dict) else {{}},
                "observation": observation if isinstance(observation, dict) else {{}},
                "screenshot_ref": str(screenshot_ref or ""),
                "assertions": assertions if isinstance(assertions, list) else [],
                "duration_ms": max(0, int(duration_ms or 0)),
                "created_at": _dt.now(_tz.utc).isoformat(),
            }})

        def _flush_traces() -> None:
            with open(_TRACE_FILE, "w", encoding="utf-8") as _fh:
                _json.dump(_TRACE_STEPS, _fh, ensure_ascii=False)

        try:
        """
    )
    indented_user = textwrap.indent(user_code, "    ")
    epilogue = "\nfinally:\n    _flush_traces()\n"
    return prelude + indented_user + epilogue


class CodeActSandboxRunner:
    """Executes AST-audited Code-Act scripts in an isolated bounded subprocess."""

    def __init__(
        self,
        guard: SandboxHttpGuard,
        *,
        timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
        max_output_bytes: int = MAX_OUTPUT_BYTES,
        python_executable: str | None = None,
    ) -> None:
        self.guard = guard
        self.timeout_seconds = max(1, min(int(timeout_seconds), MAX_TIMEOUT_SECONDS))
        self.max_output_bytes = max(4096, min(int(max_output_bytes), MAX_OUTPUT_BYTES))
        self.python_executable = python_executable or sys.executable

    def run(
        self,
        code: str,
        *,
        run_id: str = "",
        known_secrets: Sequence[str] = (),
        on_cleanup: Callable[[], None] | None = None,
    ) -> CodeActExecutionResult:
        rid = run_id or f"sandbox-{int(time.time() * 1000)}"
        audit = validate_sandbox_script(code)
        if not audit.ok:
            cleanup_ran = False
            if on_cleanup is not None:
                on_cleanup()
                cleanup_ran = True
            return self._seal_result(
                CodeActExecutionResult(
                    run_id=rid,
                    outcome="BLOCKED",
                    exit_code=-1,
                    cleanup_invoked=cleanup_ran,
                    ast_audit=audit,
                    blocked_reason="; ".join(audit.violations),
                ),
                known_secrets=known_secrets,
            )

        t0 = time.perf_counter()
        timed_out = False
        output_truncated = False
        cleanup_ran = False
        exit_code = -1
        raw_stdout = ""
        raw_stderr = ""
        parsed_traces: list[RunTraceStep] = []

        with tempfile.TemporaryDirectory(prefix="aiqe_sandbox_") as tmpdir:
            script_path = Path(tmpdir) / "probe.py"
            trace_path = Path(tmpdir) / "traces.json"
            harness = _build_subprocess_harness(
                code,
                allowed_origins=sorted(self.guard.allowed_origins),
                denied_paths=list(self.guard.denied_paths),
                allow_private_cidrs=list(self.guard.allow_private_cidrs),
                trace_file=str(trace_path),
            )
            script_path.write_text(harness, encoding="utf-8")

            env = {
                "PATH": os.environ.get("PATH", ""),
                "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
                "TEMP": tmpdir,
                "TMP": tmpdir,
                "PYTHONIOENCODING": "utf-8",
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            proc = subprocess.Popen(
                [self.python_executable, str(script_path)],
                cwd=tmpdir,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                out_bytes, err_bytes = proc.communicate(timeout=self.timeout_seconds)
                exit_code = int(proc.returncode or 0)
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    from app.core.process_tree import terminate_process_tree

                    terminate_process_tree(proc)
                except Exception:
                    proc.kill()
                out_bytes, err_bytes = proc.communicate()
                exit_code = -9
            finally:
                if on_cleanup is not None:
                    try:
                        on_cleanup()
                    finally:
                        cleanup_ran = True

            if len(out_bytes) > self.max_output_bytes:
                out_bytes = out_bytes[: self.max_output_bytes]
                output_truncated = True
            if len(err_bytes) > self.max_output_bytes:
                err_bytes = err_bytes[: self.max_output_bytes]
                output_truncated = True

            raw_stdout = out_bytes.decode("utf-8", errors="replace")
            raw_stderr = err_bytes.decode("utf-8", errors="replace")

            if trace_path.is_file():
                try:
                    raw_list = json.loads(trace_path.read_text(encoding="utf-8"))
                    if isinstance(raw_list, list):
                        parsed_traces = [RunTraceStep.model_validate(item) for item in raw_list]
                except Exception:
                    parsed_traces = []

        duration_ms = round((time.perf_counter() - t0) * 1000)
        blocked_reason = ""
        if timed_out:
            outcome: Literal["PASS", "FAIL", "BLOCKED", "TIMEOUT"] = "TIMEOUT"
            blocked_reason = f"SANDBOX_TIMEOUT: exceeded {self.timeout_seconds}s"
        elif "PermissionError:" in raw_stderr and (
            "ORIGIN_NOT_ALLOWED" in raw_stderr
            or "DENIED_PATH_BLOCKED" in raw_stderr
            or "PRIVATE_NETWORK_BLOCKED" in raw_stderr
        ):
            outcome = "BLOCKED"
            blocked_reason = raw_stderr.strip().splitlines()[-1][:300]
        elif exit_code == 0:
            has_step_fail = any(
                step.status == "FAIL" or any(a.get("passed") is False or a.get("status") == "FAIL" for a in step.assertions)
                for step in parsed_traces
            )
            has_step_blocked = any(s.status == "BLOCKED" for s in parsed_traces)
            if has_step_fail:
                outcome = "FAIL"
            elif not parsed_traces or all(s.status == "SKIPPED" for s in parsed_traces):
                outcome = "BLOCKED"
                blocked_reason = "SANDBOX_NO_EVIDENCE: 没有可验证的执行轨迹"
            elif has_step_blocked:
                outcome = "BLOCKED"
                blocked_reason = "SANDBOX_STEP_BLOCKED: 沙盒探针内存在被阻塞步骤"
            else:
                outcome = "PASS"
        else:
            outcome = "FAIL"

        if not parsed_traces:
            parsed_traces.append(
                RunTraceStep(
                    step_index=0,
                    step_id="sandbox-exec",
                    status="PASS" if outcome == "PASS" else ("BLOCKED" if outcome in ("BLOCKED", "TIMEOUT") else "FAIL"),
                    thought="Code-Act sandbox execution summary",
                    action={"kind": "code_act_sandbox", "imports": audit.imports},
                    observation={
                        "exit_code": exit_code,
                        "stdout_preview": raw_stdout[:1000],
                        "stderr_preview": raw_stderr[:1000],
                        "timed_out": timed_out,
                        "output_truncated": output_truncated,
                    },
                    duration_ms=duration_ms,
                )
            )

        res = CodeActExecutionResult(
            run_id=rid,
            outcome=outcome,
            exit_code=exit_code,
            duration_ms=duration_ms,
            timed_out=timed_out,
            output_truncated=output_truncated,
            cleanup_invoked=cleanup_ran,
            ast_audit=audit,
            stdout=raw_stdout,
            stderr=raw_stderr,
            trace_steps=parsed_traces,
            blocked_reason=blocked_reason,
        )
        return self._seal_result(res, known_secrets=known_secrets)

    @staticmethod
    def _seal_result(
        result: CodeActExecutionResult,
        *,
        known_secrets: Sequence[str] = (),
    ) -> CodeActExecutionResult:
        raw = result.model_dump(mode="json")
        red = redact_result(
            {
                "stdout": raw["stdout"],
                "stderr": raw["stderr"],
                "blocked_reason": raw["blocked_reason"],
                "trace_steps": raw["trace_steps"],
            },
            known_secrets=known_secrets,
        )
        safe = dict(red.value)
        updated = result.model_copy(
            update={
                "stdout": safe["stdout"],
                "stderr": safe["stderr"],
                "blocked_reason": safe["blocked_reason"],
                "trace_steps": [RunTraceStep.model_validate(s) for s in safe["trace_steps"]],
                "redacted_fields": list(red.redacted_fields),
            }
        )
        proof = stable_digest(updated.model_dump(mode="json", exclude={"result_proof"}))
        return updated.model_copy(update={"result_proof": proof})


def crystallize_probe_to_asset(
    *,
    pack_slug: str,
    title: str,
    code: str,
    result: CodeActExecutionResult,
) -> dict[str, Any]:
    """Promote a PASSed Code-Act probe into a reusable regression asset descriptor."""
    if result.outcome != "PASS":
        raise ValueError(f"Only PASS sandbox probes can be crystallized (got {result.outcome})")
    audit = validate_sandbox_script(code)
    if not audit.ok:
        raise ValueError("Script failed AST audit: " + "; ".join(audit.violations))
    asset = {
        "schema_version": "code_act_asset/v1",
        "pack_slug": pack_slug,
        "title": title.strip() or f"sandbox-asset-{result.run_id}",
        "source_run_id": result.run_id,
        "imports": audit.imports,
        "code": code,
        "trace_step_count": len(result.trace_steps),
        "verified_proof": result.result_proof,
        "created_at": datetime.now(UTC).isoformat(),
    }
    asset["asset_digest"] = stable_digest(asset)
    return asset
