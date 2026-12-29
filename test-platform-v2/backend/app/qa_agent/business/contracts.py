"""Typed data bindings. Rules contain neither user code nor remote origins."""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, model_serializer, model_validator

from app.qa_agent.pack_loader import stable_digest

Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
Title = Annotated[str, Field(min_length=1, max_length=160)]
Scalar = str | int | float | bool
FieldPath = Annotated[str, Field(pattern=r"^[\w-]+(?:\.[\w-]+)*$", max_length=200)]
Term = Annotated[str, Field(min_length=2, max_length=80)]
PRIVATE = re.compile(
    r"(?i)password|passwd|cookie|credential|secret|(?:^|[_.-])(?:access[_-]?)?token|api[_-]?key|authorization"
)
SUBJECT = r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True, allow_inf_nan=False)


class Source(StrictModel):
    name: Name
    path: str = Field(min_length=1, max_length=400)
    channel: Literal["api", "web", "h5", "admin"] = "api"
    # Values are $subject, order.member_id, debit.id or line.sku, never raw URLs.
    bindings: dict[FieldPath, str] = Field(default_factory=dict, max_length=20)
    # Fixed, non-secret query arguments (e.g. a reviewed calendar date) are not joins.
    fixed_query: dict[FieldPath, Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,40}$")]] = Field(
        default_factory=dict, max_length=10
    )
    rows: (
        Annotated[str, Field(pattern=r"^[\w-]+(?:\.[\w-]+)*(?:\[\]\.[\w-]+(?:\.[\w-]+)*)?$", max_length=200)] | None
    ) = None
    collection: bool = False
    joins: dict[FieldPath, str] = Field(default_factory=dict, max_length=15)
    filters: dict[FieldPath, Scalar] = Field(default_factory=dict, max_length=15)
    event_id: FieldPath | None = None
    watermark: FieldPath | None = None
    cursor_param: FieldPath | None = None
    next_cursor: FieldPath | None = None
    total: FieldPath | None = None
    # A reviewed full-snapshot declaration must be explicit for any collection.
    complete: bool = False
    selectors: dict[FieldPath, str] = Field(default_factory=dict, max_length=20)
    auth_profile: Name | None = None

    @model_serializer(mode="wrap")
    def serialize_source(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        # Keep the exact shape of old frozen definitions and signed evidence.
        result = handler(self)
        if not self.fixed_query:
            result.pop("fixed_query", None)
        return result

    @model_validator(mode="after")
    def valid_source(self):
        if not re.fullmatch(r"/(?:[\w./%~-]|\{[\w.-]+\})*", self.path) or any(
            c in self.path for c in ("//", "..", "%")
        ):
            raise ValueError("请填写契约中的站内相对路径")
        if not set(re.findall(r"\{([\w.-]+)\}", self.path)) <= self.bindings.keys():
            raise ValueError("缺少路径参数绑定")
        if bool(self.cursor_param) != bool(self.next_cursor) or self.cursor_param in self.bindings:
            raise ValueError("分页需要独立的游标参数和下一页字段")
        if not self.collection and any((self.next_cursor, self.total, self.event_id)):
            raise ValueError("事件和分页字段需要集合来源")
        if self.channel != "api":
            if not self.selectors or self.collection or self.rows or self.auth_profile:
                raise ValueError("页面只支持可见元素字段映射，请勿指定接口认证")
            if any(not v or len(v) > 300 for v in self.selectors.values()):
                raise ValueError("页面选择器格式错误")
        elif self.selectors:
            raise ValueError("接口不能声明页面元素")
        if self.rows and "[]" in self.rows and not self.collection:
            raise ValueError("分组展开需要集合来源")
        if self.fixed_query and (
            self.channel != "api"
            or self.cursor_param in self.fixed_query
            or self.fixed_query.keys() & self.bindings.keys()
        ):
            raise ValueError("固定查询参数仅限接口，不得与动态绑定或游标重复")
        keys = [
            *self.fixed_query,
            *self.bindings,
            *self.joins,
            *self.filters,
            *self.selectors,
            self.rows,
            self.event_id,
            self.total,
            self.next_cursor,
            self.watermark,
            self.cursor_param,
        ]
        if any(PRIVATE.search(k) for k in keys if k):
            raise ValueError("不支持把凭证字段作为业务证据")
        if set(self.joins) & set(self.filters):
            raise ValueError("同一字段不能既是关联键又是筛选条件")
        return self


class Check(StrictModel):
    id: Name
    label: Title
    source: Name
    kind: Literal["eq", "sum", "count", "event_count", "elapsed_lte", "unique", "all_eq"]
    field: FieldPath | None = None
    expected: Scalar | None = None
    reference: str | None = None
    seconds: int | None = Field(default=None, ge=0, le=31_536_000)

    @model_validator(mode="after")
    def valid_check(self):
        if (self.kind not in ("count", "event_count")) != bool(self.field):
            raise ValueError("请核对断言需要的字段")
        if self.field and PRIVATE.search(self.field):
            raise ValueError("不支持凭证字段")
        if self.kind == "elapsed_lte":
            if self.seconds is None or not self.reference or self.expected is not None:
                raise ValueError("时间窗必须有起点和秒数")
        elif self.kind == "unique":
            if self.reference or self.expected is not None or self.seconds is not None:
                raise ValueError("唯一性只需要一个字段")
        elif (self.expected is None) == (self.reference is None) or self.seconds is not None:
            raise ValueError("预期只能选择一个固定值或来源字段")
        if (
            self.kind in ("count", "event_count")
            and self.expected is not None
            and (type(self.expected) is not int or self.expected < 0)
        ):
            raise ValueError("数量预期应是非负整数")
        if self.kind == "sum" and self.expected is not None and type(self.expected) not in (int, float):
            raise ValueError("合计预期必须是数字")
        return self


def reference_parts(ref: str) -> tuple[str, str]:
    alias, _, path = ref.partition(".")
    if not re.fullmatch(r"[\w-]+(?:\.[\w-]+)*", path) or PRIVATE.search(path) or len(path) > 200:
        raise ValueError("请用 来源名.字段 指定引用")
    return alias, path


class Definition(StrictModel):
    rule_key: Name
    title: Title
    aliases: list[Term] = Field(min_length=1, max_length=40)
    subject_label: Title
    subject_prefix: str = Field(default="", pattern=r"^[a-zA-Z0-9_-]{0,30}$")
    identity: FieldPath
    # Preconditions deliberately block a rule when the subject is ineligible.
    applies: dict[FieldPath, Scalar] = Field(default_factory=dict, max_length=15)
    lines: FieldPath | None = None
    line_key: FieldPath | None = None
    sources: list[Source] = Field(min_length=1, max_length=12)
    checks: list[Check] = Field(min_length=1, max_length=60)
    rationale: str = Field(default="", max_length=1500)
    document_ids: list[str] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def connected(self):
        if bool(self.lines) != bool(self.line_key):
            raise ValueError("按明细核对时需要明细集合和唯一行号")
        if any(PRIVATE.search(k) for k in [self.identity, self.lines, self.line_key, *self.applies] if k):
            raise ValueError("凭证字段不能用作身份或条件")
        seen: set[str] = set()
        required: set[str] = set()
        if self.lines:
            seen.add("line")
        for i, src in enumerate(self.sources):
            if src.name in seen or src.name == "line":
                raise ValueError("来源名重复或使用了保留名 line")
            if i == 0 and (src.joins or src.filters or any(v != "$subject" for v in src.bindings.values())):
                raise ValueError("首个来源只允许绑定当前对象编号")
            if i and not src.joins:
                raise ValueError(f"缺少 {src.name} 与上游业务对象的关联键")
            for ref in [*src.bindings.values(), *src.joins.values()]:
                if ref == "$subject":
                    continue
                owner, _ = reference_parts(ref)
                if owner not in seen:
                    raise ValueError(f"引用了未解析的来源 {owner}")
                required.add(owner)
            seen.add(src.name)
        if any(c.id == "subject" for c in self.checks):
            raise ValueError("subject 是对象身份检查的保留标识")
        if len({c.id for c in self.checks}) != len(self.checks):
            raise ValueError("检查标识重复")
        for check in self.checks:
            if check.source not in seen:
                raise ValueError(f"未知来源 {check.source}")
            required.add(check.source)
            if check.reference and check.reference != "$subject":
                owner, _ = reference_parts(check.reference)
                if owner not in seen or owner == check.source:
                    raise ValueError("禁止来源自证或引用未知来源")
                required.add(owner)
        unused = seen - required - {self.sources[0].name}
        if unused:
            raise ValueError(f"来源未用于判定 {sorted(unused)}")
        return self


class FrozenPlan(StrictModel):
    project_id: int
    pack_slug: str
    version_id: str | None = None
    environment: str = "test"
    revision: str | None = None
    subject: str = Field(pattern="^" + SUBJECT + "$")
    definition: Definition
    origin: Literal["reviewed", "instruction", "sampled"]
    graph: list[dict[str, Any]] = Field(default_factory=list)
    binding_digest: str
    missing: list[str] = Field(default_factory=list)
    source_text: str = ""

    def digest(self) -> str:
        return stable_digest(self.model_dump(mode="json"))
