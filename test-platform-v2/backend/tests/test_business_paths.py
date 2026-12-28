"""A new project may require a lookup before its journal can be queried."""

from copy import deepcopy

import pytest
from pydantic import ValidationError

from app.qa_agent.business.contracts import Definition
from app.qa_agent.business.drafting import _build
from tests.test_business_checks import at, execute


ROOT = "/api/orders/{orderNo}"
LOOKUP = "/api/receipts/{orderNo}"
JOURNAL = "/api/journal/{receiptRef}"


def catalog():
    def op(arg, names, prefix=""):
        return {
            "params": [{"name": arg, "in": "path", "required": True, "type": "string"}],
            "fields": [
                {
                    "path": prefix + name,
                    "type": "integer" if name == "amount" else "string",
                    "format": "date-time" if name.endswith("At") else "",
                }
                for name in names
            ],
        }

    owner = ["orderNo", "tenantId"]
    return {
        ROOT: op("orderNo", owner + ["approvedAt", "amount"]),
        JOURNAL: op("receiptRef", ["tenantId", "receiptRef", "eventId", "amount", "postedAt"], "items[]."),
        LOOKUP: op("orderNo", owner + ["receiptRef", "state"]),
    }


def draft(apis, *, check_lookup=True, explicit=True):
    text = (
        ("state=SENT。" if check_lookup else "")
        + ("按 receiptRef 取明细。" if explicit else "")
        + "恰好一次，60秒内完成"
    )
    return _build(apis, ROOT, text, "出库核验", ["出库核验"], "出库单", "QY-", [])


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("check_lookup", [False, True])
def test_initial_inference_preserves_independent_ownership_and_order(reverse, check_lookup):
    apis = catalog()
    apis[JOURNAL]["fields"].append({"path": "total", "type": "integer"})
    if reverse:
        apis = dict(reversed(apis.items()))
    raw, notes = draft(apis, check_lookup=check_lookup)
    assert any(LOOKUP in s and JOURNAL in s for s in notes)
    rule = Definition.model_validate(raw)
    assert [s.path for s in rule.sources] == [ROOT, LOOKUP, JOURNAL]
    _, via, journal = rule.sources
    assert via.joins == {"orderNo": "main.orderNo", "tenantId": "main.tenantId"}
    assert via.bindings == {"orderNo": "main.orderNo"}
    assert journal.joins == {"receiptRef": via.name + ".receiptRef", "tenantId": "main.tenantId"}
    assert journal.bindings == {"receiptRef": via.name + ".receiptRef"}
    assert len(rule.checks) == (4 if check_lookup else 3)

    owner = {"orderNo": "QY-731", "tenantId": "44"}
    entry = {"receiptRef": "R7", "tenantId": "44", "amount": 3, "postedAt": at(60), "eventId": "A"}
    receipt = {**owner, "receiptRef": "R7", "state": "SENT"}
    payload = {
        "/api/orders/QY-731": {**owner, "approvedAt": at(0), "amount": 3},
        "/api/receipts/QY-731": receipt,
        "/api/journal/R7": {
            "items": [entry, {**entry, "tenantId": "99"}, {**entry, "receiptRef": "foreign"}],
            "total": 3,
        },
    }
    ok = execute(payload, rule=raw)
    assert ok["outcome"] == "PASS"
    assert next(c for c in ok["checks"] if c.get("kind") == "sum")["excluded"] == 2
    entry["amount"] = 2
    assert execute(payload, rule=raw)["outcome"] == "FAIL"
    receipt["orderNo"] = "QY-733"
    missing = execute(payload, rule=raw)
    assert missing["outcome"] == "BLOCKED"
    assert len(missing["snapshots"]) == 2


@pytest.mark.parametrize(
    "variant",
    [
        "multiple",
        "no_anchor",
        "no_owner",
        "list",
        "wrong_type",
        "mismatched_owner",
        "no_echo",
        "no_joins",
        "bad_param",
        "owner_query_type",
        "owner_query_not_echoed",
    ],
)
def test_ambiguous_explicit_lookup_never_degrades_to_status_only(variant):
    apis = catalog()
    if variant == "multiple":
        apis["/api/more/{orderNo}"] = deepcopy(apis[LOOKUP])
    elif variant == "no_anchor":
        apis[LOOKUP]["fields"].pop(0)
    elif variant == "no_owner":
        apis[LOOKUP]["fields"].pop(1)
    elif variant == "list":
        for f in apis[LOOKUP]["fields"]:
            f["path"] = "rows[]." + f["path"]
    elif variant == "wrong_type":
        apis[LOOKUP]["fields"][2]["type"] = "integer"
    elif variant == "mismatched_owner":
        apis[JOURNAL]["fields"][0]["type"] = "integer"
    elif variant == "no_echo":
        apis[JOURNAL]["fields"].pop(1)
    elif variant == "no_joins":
        del apis[JOURNAL]["fields"][:2]
    elif variant == "owner_query_type":
        apis[JOURNAL]["params"].append({"name": "tenantId", "in": "query", "type": "integer", "required": True})
    elif variant == "owner_query_not_echoed":
        apis[ROOT]["fields"].append({"path": "shopId", "type": "string"})
        apis[JOURNAL]["params"].append({"name": "shopId", "in": "query", "type": "string", "required": True})
    else:
        apis[JOURNAL]["params"][0]["type"] = "integer"
    raw, notes = draft(apis)
    assert any("无法唯一验证" in s and "receiptRef" in s for s in notes)
    journal = next(s for s in raw["sources"] if s["path"] == JOURNAL)
    assert journal["bindings"]["receiptRef"] == ""
    with pytest.raises(ValidationError):
        Definition.model_validate(raw)


def test_one_unrelated_catalog_path_does_not_create_a_missing_obligation():
    apis = catalog()
    del apis[LOOKUP]
    raw, _ = _build(
        apis, ROOT, "amount=3\nGET /api/journal/{receiptRef} · 与本次无关", "金额", ["订单检查"], "订单", "QY-", []
    )
    assert len(Definition.model_validate(raw).sources) == 1


@pytest.mark.parametrize("problem", ["ownership", "absent", "type", "ambiguous", "ok"])
def test_join_only_dependency_verified_before_network_and_explains_mismatch(problem):
    # Journal URL can be constructed without the receipt. It still needs
    # the validated receipt to distinguish events that belong to this order.
    apis = catalog()
    raw, _ = draft(apis)
    _, lookup, journal = raw["sources"]
    journal.update(path="/api/entries/{tenantId}", bindings={"tenantId": "main.tenantId"}, total="total")
    owner = {"orderNo": "QY-731", "tenantId": "44"}
    receipt = {**owner, "receiptRef": "R7", "state": "SENT"}
    if problem == "ownership":
        receipt["tenantId"] = "unrelated-private-value"
    elif problem == "absent":
        del receipt["receiptRef"]
    elif problem == "type":
        receipt["tenantId"] = 44
    elif problem == "ambiguous":
        lookup.update(rows="receipts", collection=True, complete=True)
    record = {"receiptRef": "R7", "tenantId": "44", "amount": 3, "postedAt": at(60), "eventId": "A"}
    payload = {
        "/api/orders/QY-731": {**owner, "approvedAt": at(0), "amount": 3},
        "/api/receipts/QY-731": {"receipts": [receipt, receipt]} if problem == "ambiguous" else receipt,
        "/api/entries/44": {"items": [record], "total": 1},
    }
    if problem == "ambiguous":
        raw["checks"] = [c for c in raw["checks"] if c["source"] != lookup["name"]]
    result = execute(payload, rule=raw)
    paths = {e["path"] for e in result["snapshots"].values()}
    assert ("/api/entries/44" in paths) == (problem == "ok")
    assert result["outcome"] == ("PASS" if problem == "ok" else "BLOCKED")
    if problem == "ownership":
        issues = result["diagnostics"]
        assert "tenantId 与 main.tenantId 不符" in issues["source-related_1"]
        assert "未查询 /api/entries/{tenantId}" in issues["source-related_2"]
        assert all("unrelated-private-value" not in msg for msg in issues.values())
        assert "tenantId" in issues["comparison_2"]
    if problem == "ok":
        assert not result["diagnostics"]
