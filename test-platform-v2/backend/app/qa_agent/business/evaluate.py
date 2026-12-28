"""Pure evaluation over attributed observations. Network and persistence stay outside."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any

from app.qa_agent.business.contracts import Check, Definition, FrozenPlan, Source, reference_parts
from app.qa_agent.pack_loader import stable_digest


class Missing(ValueError):
    """Insufficient, invalid or ambiguous evidence. Never a business failure by itself."""


class Unmatched(Missing):
    """Name the mismatched contract fields without disclosing a foreign object's values."""

    def __init__(self, src: Source, mismatches: list[dict]) -> None:
        super().__init__(f"{src.name} 返回对象的身份与关联键不符")
        keys = sorted({key for row in mismatches for key in row})
        differences = [f"{k} 与 {src.joins[k]} 不符" if k in src.joins else f"{k} 不满足筛选条件" for k in keys]
        self.detail = f"{src.path} 返回的 " + ("、".join(differences) if keys else "记录无法唯一关联")


def read(data: Any, path: str | None) -> Any:
    if not path:
        return data
    current = data
    for key in path.split("."):
        if isinstance(current, dict) and key in current:
            current = current[key]
        elif isinstance(current, list) and re.fullmatch(r"0|[1-9][0-9]{0,5}", key) and int(key) < len(current):
            current = current[int(key)]
        else:
            raise Missing(f"缺少字段 {path}")
        if current is None:
            raise Missing(f"缺少字段 {path}")
    return current


def _value(row: dict, path: str | None) -> Any:
    if not path or path not in row or row[path] is None or type(row[path]) not in (str, int, float, bool):
        raise Missing(f"缺少有效标量 {path}")
    return row[path]


def _number(value: Any) -> Decimal:
    if type(value) not in (int, float):
        raise Missing("数字字段类型不符")
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise Missing("无法解析数字") from exc
    if not result.is_finite() or len(result.as_tuple().digits) > 24 or abs(result.adjusted()) > 20:
        raise Missing("数值超出安全精度")
    return result


def _equal(left: Any, right: Any) -> bool:
    if type(left) in (int, float) and type(right) in (int, float):
        return _number(left) == _number(right)
    if type(left) is not type(right):
        raise Missing("字段类型不一致")
    return left == right


_NS = 1_000_000_000
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_TIMESTAMP = re.compile(
    r"(\d{4}-?\d{2}-?\d{2}[Tt ]\d{2}:?\d{2}(?::?\d{2})?)(?:[.,](\d{1,9}))?"
    r"(Z|[+-](?:[01]\d|2[0-3])(?::?[0-5]\d)?)"
)


def _time_ns(text: Any) -> int:
    # datetime alone silently discards digits after microseconds. Preserve the
    # fractional part separately for both event and completeness boundaries.
    match = _TIMESTAMP.fullmatch(str(text))
    if not match:
        raise Missing("需要包含时区的 ISO 8601 时间，小数秒最多 9 位")
    stamp, fraction, zone = match.groups()
    try:
        delta = datetime.fromisoformat(stamp + zone) - _EPOCH
    except (ValueError, OverflowError) as exc:
        raise Missing("需要包含时区的 ISO 8601 时间") from exc
    return (delta.days * 86400 + delta.seconds) * _NS + int((fraction or "").ljust(9, "0"))


def _seconds(ns: int) -> float | str:
    value = ns / _NS
    if Decimal(str(value)) * _NS == ns:
        return value
    return format(Decimal(ns).scaleb(-9), "f")


def assertion_title(check: dict) -> str:
    """Expose the line in logs and defects without changing signed check data."""
    line = check["id"].partition("-")[2] if check.get("kind") else ""
    return f"明细 {line[:80]} · {check['label']}" if line else check["label"]


def fields_used(rule: Definition) -> dict[str, set[str]]:
    """An evidence snapshot contains only fields referenced by the reviewed contract."""
    fields = {src.name: set(src.filters) | set(src.joins) for src in rule.sources}
    fields[rule.sources[0].name].update((rule.identity, *rule.applies))
    if rule.line_key:
        fields["line"] = {rule.line_key}
    for src in rule.sources:
        if src.event_id:
            fields[src.name].add(src.event_id)
    for check in rule.checks:
        if check.field:
            fields[check.source].add(check.field)
    refs = [ref for src in rule.sources for ref in (*src.bindings.values(), *src.joins.values())]
    refs.extend(c.reference for c in rule.checks if c.reference)
    for ref in refs:
        if ref != "$subject":
            name, path = reference_parts(ref)
            fields[name].add(path)
    return fields


def project_row(row: Any, fields: set[str]) -> dict:
    if not isinstance(row, dict):
        raise Missing("集合中有非对象记录")
    projected = {}
    for path in sorted(fields):
        try:
            value = read(row, path)
        except Missing:
            continue
        if isinstance(value, Decimal):
            # Only persist a number if reading the snapshot will reproduce it.
            # Irrelevant response fields are never converted or stored.
            rounded = float(value)
            if _number(rounded) != value:
                raise Missing(f"字段 {path} 的小数精度超出可复核范围")
            value = rounded
        if type(value) not in (str, int, float, bool) or len(str(value)) > 2000:
            continue
        if type(value) in (int, float):
            _number(value)
        projected[path] = value
    return projected


@dataclass
class Selection:
    rows: list[dict] = field(default_factory=list)
    excluded: list[dict] = field(default_factory=list)
    error: str = ""
    detail: str = ""
    coverage: str = ""
    duplicate_deliveries: int = 0
    watermark: str | None = None
    snapshot_id: str = ""

    def single(self) -> dict:
        if self.error or self.coverage:
            raise Missing(self.error or self.coverage)
        if len(self.rows) != 1:
            raise Missing(f"对象不唯一，命中 {len(self.rows)} 条")
        return self.rows[0]


def _ref(context: dict[str, Selection], ref: str, subject: str) -> Any:
    if ref == "$subject":
        return subject
    name, path = reference_parts(ref)
    if name not in context:
        raise Missing(f"未能定位上游来源 {name}")
    return _value(context[name].single(), path)


def _select(src: Source, packet: dict, context: dict[str, Selection], rule: Definition, subject: str) -> Selection:
    if packet.get("error"):
        raise Missing(packet["error"])
    selected = Selection(snapshot_id=packet["id"], watermark=packet.get("watermark"))
    root = src.name == rule.sources[0].name
    expected = {key: _ref(context, ref, subject) for key, ref in src.joins.items()}
    expected.update(src.filters)
    seen: dict[tuple, dict] = {}
    for row in packet["rows"]:
        unmatched = {}
        incomplete = []
        if root:
            value = _value(row, rule.identity)
            if type(value) not in (int, str) or str(value) != subject:
                unmatched[rule.identity] = value
        for key, target in expected.items():
            try:
                actual = _value(row, key)
                if not _equal(actual, target):
                    unmatched[key] = actual
            except Missing:
                incomplete.append(key)
        if unmatched:
            selected.excluded.append(unmatched)
            continue
        if incomplete:
            raise Missing(f"关联键缺失或类型不符：{', '.join(incomplete)}")
        if src.event_id:
            ident = _value(row, src.event_id)
            if type(ident) not in (int, str) or not str(ident).strip():
                raise Missing("事件标识无效")
            event_key = (type(ident), ident)
            if event_key in seen:
                # Python dict equality treats true/false as 1/0. Two deliveries
                # must agree on the actual JSON values, including their types.
                if stable_digest(seen[event_key]) != stable_digest(row):
                    raise Missing("同一事件标识对应冲突的证据")
                selected.duplicate_deliveries += 1
                continue
            seen[event_key] = row
        selected.rows.append(row)
    if root and src.collection and not selected.rows:
        raise Missing(f"当前集合未匹配到{rule.subject_label} {subject}，请确认对象编号、查询范围和筛选条件")
    if root and len(selected.rows) != 1:
        raise Missing(f"无法唯一验证{rule.subject_label} {subject} 的身份")
    if not src.collection and len(selected.rows) != 1:
        raise Unmatched(src, selected.excluded)
    if src.collection and not (src.complete or src.next_cursor or src.total or src.watermark):
        selected.coverage = "缺少集合完整性声明或分页凭据"
    if src.watermark:
        if not selected.watermark:
            selected.coverage = f"缺少完整水位 {src.watermark}"
        else:
            mark = _time_ns(selected.watermark)
            for check in rule.checks:
                if check.source == src.name and check.kind == "elapsed_lte":
                    start = _time_ns(_ref(context, check.reference or "", subject))
                    if mark - start < (check.seconds or 0) * _NS:
                        selected.coverage = "水位尚未覆盖完整业务时间窗"
    return selected


def _calculate(
    check: Check, src: Source | None, selected: Selection, context: dict[str, Selection], subject: str, item: dict
) -> bool:
    if selected.error:
        raise Missing(selected.error)
    expected = _ref(context, check.reference, subject) if check.reference else check.expected
    rows = selected.rows
    item["expected"] = expected
    if check.kind == "eq":
        actual = _value(selected.single(), check.field)
        passed = _equal(actual, expected)
    elif check.kind in ("event_count", "count"):
        actual = len(rows)
        item["actual"] = actual
        if check.kind == "event_count" and (not src or not src.event_id):
            raise Missing("缺少独立事件 ID，无法证明事件次数")
        passed = _equal(actual, expected)
    elif check.kind == "sum":
        # At most 5,000 terms of <=24 digits with adjusted exponents -20..20.
        # Their exact sum can need 43 fractional and 25 integer digits.
        with localcontext() as ctx:
            ctx.prec = 72
            actual = sum((_number(_value(row, check.field)) for row in rows), Decimal(0))
        passed = actual == _number(expected)
        actual = int(actual) if actual == actual.to_integral_value() else str(actual)
    elif check.kind == "elapsed_lte":
        start = _time_ns(expected)
        item["expected"] = {"from": expected, "seconds_lte": check.seconds}
        ends = [_time_ns(_value(row, check.field)) for row in rows]
        actual = [_seconds(end - start) for end in ends]
        passed = bool(ends) and all(0 <= end - start <= (check.seconds or 0) * _NS for end in ends)
        if selected.watermark and ends and max(ends) > _time_ns(selected.watermark):
            raise Missing("记录时间晚于声明的水位")
    else:
        if not rows:
            raise Missing("无可验证记录")
        actual = [_value(row, check.field) for row in rows]
        if check.kind == "unique":
            item["expected"] = "各值唯一"
            passed = len({(type(v), v) for v in actual}) == len(actual)
        else:
            passed = all(_equal(value, expected) for value in actual)
    item["actual"] = actual
    if selected.coverage:
        raise Missing(selected.coverage)
    return passed


Reader = Callable[[Source, dict[str, Any]], dict]


def evaluate(plan: FrozenPlan, reader: Reader) -> dict[str, Any]:
    """Resolve foreign keys from captured rows, then compute all independent obligations."""
    rule = plan.definition
    root = rule.sources[0]
    checks: list[dict] = []
    evidence: dict[str, dict] = {}
    resolved: dict[str, str] = {}
    # Explanations are presentation metadata. A better message must never
    # change the signed checks used to reproduce an earlier verdict.
    diagnostics: dict[str, str] = {}
    sources = {s.name: s for s in rule.sources}

    def blocked(key: str, title: str, reason: str) -> None:
        checks.append({"id": key, "label": title, "status": "BLOCKED", "reason": reason})

    def collect(src: Source, ctx: dict[str, Selection]) -> Selection:
        try:
            # A downstream request can depend on a prior record solely through
            # a join, even when all URL parameters come from the main object.
            values: dict[str, Any] = {"$subject": plan.subject}
            for ref in (*src.bindings.values(), *src.joins.values()):
                if ref in values:
                    continue
                parent = ctx[reference_parts(ref)[0]]
                if parent.error or parent.coverage:
                    cause = parent.error or parent.coverage
                    return Selection(
                        error=f"{src.name} · {cause}", detail=f"未查询 {src.path}。上游 {parent.detail or cause}"
                    )
                values[ref] = _ref(ctx, ref, plan.subject)
            bindings = {key: values[ref] for key, ref in src.bindings.items()}
            bindings.update(src.fixed_query)
            packet = reader(src, bindings)
            key = packet["id"]
            if key in resolved and resolved[key] != src.name:
                raise Missing("同一次请求不能证明两个独立来源")
            resolved[key] = src.name
            evidence[key] = packet
            result = _select(src, packet, ctx, rule, plan.subject)
            if src is root:
                for k, v in rule.applies.items():
                    if not _equal(_value(result.single(), k), v):
                        raise Missing(f"不满足适用条件 {k} = {v}")
            return result
        except Unmatched as exc:
            return Selection(error=f"{src.name} · {exc}", detail=exc.detail)
        except Missing as exc:
            return Selection(error=f"{src.name} · {exc}")

    if not plan.graph and plan.origin == "reviewed" and len(rule.sources) > 1:
        blocked("links", "审批状态", "缺少已批准的关联路径")
    for idx, reason in enumerate(plan.missing):
        blocked(f"required-{idx}", "原始请求中的必查项", reason)
    context = {root.name: collect(root, {})}
    primary = context[root.name]
    lines: list[dict | None] = [None]
    if not primary.error and rule.lines:
        try:
            detail_rows = primary.single().get("__lines") or []
            if not isinstance(detail_rows, list) or not detail_rows or len(detail_rows) > 100:
                raise Missing("明细集合缺失或超过 100 行")
            if any(not isinstance(row, dict) for row in detail_rows):
                raise Missing("无效的明细结构")
            lines = detail_rows
            keys = [_value(row, rule.line_key) for row in detail_rows]
            if any(type(k) not in (int, str) or not str(k).strip() for k in keys):
                raise Missing("无效的明细行号")
            if len(set(map(str, keys))) != len(keys):
                raise Missing("明细行号不唯一")
        except Missing as exc:
            primary.error = str(exc)
    if primary.error or primary.coverage:
        blocked("subject", "对象身份和适用性", primary.error or primary.coverage)
    else:
        checks.append(
            {
                "id": "subject",
                "label": "对象身份和适用性",
                "status": "PASS",
                "source": root.name,
                "field": rule.identity,
                "expected": plan.subject,
                "actual": primary.single()[rule.identity],
                "expected_from": "instruction",
                "evidence": primary.snapshot_id,
                "conditions": rule.applies,
                "excluded": len(primary.excluded),
            }
        )
        source_errors: set[tuple[str, str]] = set()
        done: set[str] = set()
        for line in lines:
            ctx = dict(context)
            if line is not None:
                ctx["line"] = Selection(rows=[line], snapshot_id=primary.snapshot_id)
            dependencies = {root.name: False, "line": True}
            for src in rule.sources[1:]:
                dependencies[src.name] = any(
                    ref != "$subject" and dependencies[reference_parts(ref)[0]]
                    for ref in (*src.bindings.values(), *src.joins.values())
                )
                if src.name not in ctx:
                    ctx[src.name] = collect(src, ctx)
                    if not dependencies[src.name]:
                        context[src.name] = ctx[src.name]
                if ctx[src.name].error and (src.name, ctx[src.name].error) not in source_errors:
                    key = f"source-{src.name}"
                    blocked(key, "来源关联", ctx[src.name].error)
                    if ctx[src.name].detail:
                        diagnostics.setdefault(key, ctx[src.name].detail)
                    source_errors.add((src.name, ctx[src.name].error))
            for check in rule.checks:
                owner = (
                    reference_parts(check.reference)[0] if check.reference and check.reference != "$subject" else None
                )
                per_line = dependencies[check.source] or (owner and dependencies[owner])
                suffix = f"-{line[rule.line_key]}" if line and per_line else ""
                if check.id + suffix in done:
                    continue
                done.add(check.id + suffix)
                selected = ctx[check.source]
                bound_source = sources.get(check.source)
                item = {
                    "id": check.id + suffix,
                    "label": check.label,
                    "kind": check.kind,
                    "source": check.source,
                    "field": check.field,
                    "expected_from": check.reference or plan.revision or "instruction",
                    "revision": plan.revision,
                    "evidence": selected.snapshot_id,
                    "reference_evidence": ctx[owner].snapshot_id if owner else None,
                    "bindings": bound_source.joins if bound_source else {},
                    "matched": len(selected.rows),
                    "excluded": len(selected.excluded),
                    "exclusion_examples": selected.excluded[:5],
                    "duplicate_deliveries": selected.duplicate_deliveries,
                    "event_ids": [r.get(bound_source.event_id) for r in selected.rows][:50]
                    if bound_source and bound_source.event_id
                    else [],
                    "watermark": selected.watermark,
                }
                try:
                    ok = _calculate(check, bound_source, selected, ctx, plan.subject, item)
                    item["status"] = "PASS" if ok else "FAIL"
                    if not ok:
                        item["reason"] = "实测值与预期不符"
                except Missing as exc:
                    item.update(status="BLOCKED", reason=str(exc))
                    if selected.detail:
                        diagnostics[check.id + suffix] = selected.detail
                    elif not selected.error and owner and ctx[owner].detail:
                        diagnostics[check.id + suffix] = ctx[owner].detail
                checks.append(item)

    counts = {status: sum(1 for row in checks if row["status"] == status) for status in ("PASS", "FAIL", "BLOCKED")}
    verdict = "FAIL" if counts["FAIL"] else "BLOCKED" if counts["BLOCKED"] else "PASS"
    return {
        "outcome": verdict,
        "checks": checks,
        "diagnostics": diagnostics,
        "counts": counts,
        "subject": plan.subject,
        "rule_key": rule.rule_key,
        "revision": plan.revision,
        "plan_digest": plan.digest(),
        "snapshots": evidence,
        "evidence_digest": stable_digest(evidence),
    }
