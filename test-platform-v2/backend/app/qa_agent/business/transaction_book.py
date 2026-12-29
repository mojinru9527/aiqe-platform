"""Execute real, disposable SQLite transactions. No service calls or platform credentials."""

import re
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from app.qa_agent.business.registry import invalid
from app.qa_agent.pack_loader import stable_digest


SCENARIOS = {
    "成功后退款": "refund",
    "重复提交并退款": "duplicate",
    "余额不足": "balance",
    "库存不足": "stock",
    "发放失败后补偿": "compensate",
    "扣款中断回滚": "interrupt",
}


def candidates(graph, grant, pack):
    from app.qa_agent.business.discovery import _label, _links, _operations

    if not grant.discovery.sandbox:
        return []
    groups = _links(graph, _operations(graph, grant, pack))
    return [
        dict(
            name=_label(graph["known"][r]),
            route=list(r),
            reads=[list(x) for x in groups[r]],
            branches=graph["hints"][r].outcomes,
        )
        for r in groups
        if r[1] == "POST"
    ]


def sandbox_plan(db, scope, grant, pack, graph, query, context):
    from app.qa_agent.business.journeys import history

    allowed = candidates(graph, grant, pack)
    if context.get("parent_run_id") and re.fullmatch(r"(?:请)?(?:再测一次|复测上次交易沙箱)", query):
        selected = context["rule_key"].removeprefix("journey_sandbox:")
    else:
        selected = re.sub(r"^(?:请)?(?:在)?交易沙箱(?:中)?(?:测试|验证|执行)?", "", query)
    matches = [(obj, s) for obj in allowed for s in SCENARIOS if obj["name"] + s == selected]
    if len(matches) != 1:
        invalid("交易沙箱要求唯一的源码候选与已支持场景，禁止真实下单")
    obj, scenario = matches[0]
    label = "交易沙箱 · " + selected
    key = stable_digest(["sql-v1", vars(scope), obj, scenario, grant.services[obj["route"][0]].digest])
    state = history(db, scope, key)
    count = state["reads"]
    actions = ["初始化隔离账户与库存", "执行数据库事务 · " + scenario, "独立连接核对双边分录、权益和库存"]
    if state["book_path"]:
        actions.append("比对已验证路径 · " + " → ".join(state["book_path"]) + "，重放相同请求并核对整本账")
    actions.append("销毁本轮隔离数据库")
    steps = [dict(id=i + 1, flow=label, action=a, depends_on=i or None) for i, a in enumerate(actions)]
    plan = dict(
        origin="journey",
        scope=vars(scope),
        instruction=query,
        write=False,
        subject="",
        label=label,
        nodes=[],
        steps=steps,
        sandbox=SCENARIOS[scenario],
        key=key,
        reads=count,
        candidate=obj,
        expected_path=state["book_path"],
    )
    sources = [
        dict(service=s, method=m, path=p, channel="api", name="契约参考 · 不调用")
        for s, m, p in [obj["route"], *obj["reads"]]
    ]
    binding = dict(
        origin="journey",
        rule_key="journey_sandbox:" + selected,
        title=label,
        subject="一次性测试账本",
        sources=sources,
        write=False,
        identity="order",
        steps=steps,
        checks=[],
        missing=[],
        edge_ids=[key],
        relations=[key],
        reads=count,
        selection="本机 SQLite 事务，使用测试金额和库存。仅参考项目契约，不请求交易服务。",
        digest=stable_digest(plan),
    )
    return dict(plan=plan, business_binding=binding)


class InterruptedDebit(Exception):
    pass


def _open_book(db, funds, stock):
    db.executescript("""
        CREATE TABLE wallet(id TEXT PRIMARY KEY, amount INTEGER NOT NULL CHECK(amount>=0));
        CREATE TABLE inventory(units INTEGER NOT NULL CHECK(units>=0));
        CREATE TABLE orders(id TEXT PRIMARY KEY, state TEXT NOT NULL);
        CREATE TABLE posting(order_id TEXT, phase TEXT, account TEXT, delta INTEGER NOT NULL,
                             PRIMARY KEY(order_id,phase,account));
        CREATE TABLE entitlement(order_id TEXT PRIMARY KEY, account TEXT);
    """)
    with db:
        db.executemany("INSERT INTO wallet VALUES (?,?)", [("buyer", funds), ("shop", 0), ("control", 1000)])
        db.execute("INSERT INTO inventory VALUES (?)", (stock,))


def _pay(db, case, price):
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM orders WHERE id='order'").fetchone():
            return "duplicate"
        if db.execute("SELECT units FROM inventory").fetchone()[0] < 1:
            return "rejected-stock"
        if db.execute("SELECT amount FROM wallet WHERE id='buyer'").fetchone()[0] < price:
            return "rejected-balance"
        db.execute("INSERT INTO orders VALUES ('order','paid')")
        db.execute("UPDATE inventory SET units=units-1")
        db.execute("UPDATE wallet SET amount=amount-? WHERE id='buyer'", (price,))
        if case == "interrupt":
            raise InterruptedDebit
        db.execute("UPDATE wallet SET amount=amount+? WHERE id='shop'", (price,))
        db.executemany("INSERT INTO posting VALUES ('order','charge',?,?)", [("buyer", -price), ("shop", price)])
        return "paid"


def _deliver(db, fail):
    with db:
        db.execute("INSERT INTO entitlement VALUES ('order','buyer')")
        if fail:
            # Duplicate fulfilment trips the actual unique constraint. Both inserts must roll back.
            db.execute("INSERT INTO entitlement VALUES ('order','buyer')")
        db.execute("UPDATE orders SET state='delivered' WHERE id='order' AND state='paid'")


def _reverse(db, price, end):
    with db:
        updated = db.execute("UPDATE orders SET state=? WHERE id='order' AND state IN ('paid','delivered')", (end,))
        if updated.rowcount != 1:
            return False
        db.execute("DELETE FROM entitlement WHERE order_id='order'")
        db.execute("UPDATE inventory SET units=units+1")
        for account, delta in [("shop", -price), ("buyer", price)]:
            db.execute("UPDATE wallet SET amount=amount+? WHERE id=?", (delta, account))
            db.execute("INSERT INTO posting VALUES ('order','reverse',?,?)", (account, delta))
        return True


def _verify(reader, funds, stock, price, phase):
    from app.qa_agent.business.journey_runner import require

    paid = phase in ("paid", "delivered")
    debit = price if paid else 0
    wallets = dict(reader.execute("SELECT id,amount FROM wallet"))
    require(wallets == dict(buyer=funds - debit, shop=debit, control=1000))
    require(reader.execute("SELECT units FROM inventory").fetchall() == [(stock - int(paid),)])
    expected = [] if phase == "initial" else [("order", phase)]
    require(reader.execute("SELECT * FROM orders").fetchall() == expected)
    require(
        reader.execute("SELECT * FROM entitlement").fetchall() == ([("order", "buyer")] if phase == "delivered" else [])
    )
    postings = []
    if expected:
        postings = [("order", "charge", "buyer", -price), ("order", "charge", "shop", price)]
        if not paid:
            postings.extend([("order", "reverse", "buyer", price), ("order", "reverse", "shop", -price)])
    require(sorted(reader.execute("SELECT * FROM posting")) == sorted(postings))


def run_book(plan, cancelled):
    from app.qa_agent.business.journey_runner import require, Stop

    case = plan["sandbox"]
    funds = 0 if case == "balance" else 1000
    stock = 0 if case == "stock" else 2
    price = 125
    path = []
    checks = []

    def check(message, status="PASS"):
        checks.append(dict(id=f"book_{len(checks)}", label=message, status=status, passed=status == "PASS"))

    with TemporaryDirectory(prefix="aiqe-book-") as root:
        dbfile = Path(root) / "book.sqlite"
        with closing(sqlite3.connect(dbfile)) as db, closing(sqlite3.connect(dbfile)) as reader:
            reader.execute("PRAGMA query_only=ON")

            def confirm(phase):
                require(not cancelled())
                _verify(reader, funds, stock, price, phase)
                path.append(phase)
                check("独立回读余额、库存、订单、权益、分录和对照账户 · " + phase)

            try:
                _open_book(db, funds, stock)
                confirm("initial")
                try:
                    paid = _pay(db, case, price)
                except InterruptedDebit:
                    paid = "rolled-back"
                expected = {"stock": "rejected-stock", "balance": "rejected-balance", "interrupt": "rolled-back"}.get(
                    case, "paid"
                )
                require(paid == expected)
                if paid != "paid":
                    path.append(paid)
                    check("预期拒绝或中断已发生 · " + paid)
                    end = "initial"
                else:
                    confirm("paid")
                    if case == "duplicate":
                        require(_pay(db, case, price) == "duplicate")
                        _verify(reader, funds, stock, price, "paid")
                        check("重复下单未再次扣款")
                    try:
                        _deliver(db, case == "compensate")
                    except sqlite3.IntegrityError:
                        require(case == "compensate")
                        _verify(reader, funds, stock, price, "paid")
                        path.append("delivery-failed")
                        check("发放冲突已回滚，开始补偿已提交扣款")
                        end = "compensated"
                    else:
                        require(case != "compensate")
                        confirm("delivered")
                        end = "refunded"
                    require(_reverse(db, price, end))
                confirm(end)
                if plan.get("expected_path"):
                    require(path == plan["expected_path"])
                    check("复核历史状态转换顺序一致")
                if plan["reads"] >= 2:
                    if end == "initial":
                        try:
                            retry = _pay(db, case, price)
                        except InterruptedDebit:
                            retry = "rolled-back"
                        require(retry == expected)
                    else:
                        require(_pay(db, case, price) == "duplicate" and not _reverse(db, price, end))
                    _verify(reader, funds, stock, price, end)
                    check("复用已验证路径 · 重放后账本与权益均未重复变化")
            except (Stop, sqlite3.Error):
                check("沙箱已取消或未能确认事务一致性", "BLOCKED" if cancelled() else "FAIL")
    require(not dbfile.exists())
    check("本轮隔离账本已销毁")
    status = next((c["status"] for c in checks if not c["passed"]), "PASS")
    fact = dict(
        label=plan["label"],
        relation=plan["key"],
        status=status,
        observed=True,
        subject="",
        matches={},
        path=[],
        book=path,
        signals=[],
        neighbors={},
        differences=[],
        active=[],
    )
    result = dict(
        outcome=status,
        requests=0,
        checks=checks,
        plan_digest=stable_digest(plan),
        journey=fact,
        journeys=[fact],
        evidence_digest=stable_digest([plan, checks, path]),
        counts={s: sum(c["status"] == s for c in checks) for s in ("PASS", "FAIL", "BLOCKED")},
    )
    return dict(
        outcome=status,
        assertions=checks,
        business_result=result,
        reason="隔离交易 · " + " → ".join(path),
        teardown_verified=True,
        summary=dict(check_count=len(checks), verified_checks=result["counts"]["PASS"]),
    )
