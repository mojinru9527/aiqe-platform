"""Independent read-only lending application for onboarding tests. Loopback only.

Seed separate SQLite tables. The consumer sees the OpenAPI contract and a short PRD,
never the labels for the counterexamples. Credentials are injected at process start.
"""

from __future__ import annotations

import hmac
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from html import escape
from pathlib import Path
from time import sleep

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field


class Loan(BaseModel):
    loan_no: str = Field(title="借阅单号")
    card_id: str = Field(title="读者卡号")
    copy_id: str = Field(title="馆藏复本号")
    branch_id: str = Field(title="还书馆")
    status: str = Field(title="归还状态")
    units: int = Field(title="原借阅额度")
    closed_at: datetime = Field(title="还书时间")


class Shelf(BaseModel):
    loan_no: str
    copy_id: str
    branch_id: str
    availability: str = Field(title="馆藏状态")


class Credit(BaseModel):
    event_id: str
    card_id: str
    loan_no: str
    action: str
    units: int = Field(title="恢复额度")
    posted_at: datetime = Field(title="恢复时间")


class Statement(BaseModel):
    events: list[Credit]
    next_cursor: str
    total: int
    as_of: datetime


def seed(db: sqlite3.Connection):
    db.executescript("""
        CREATE TABLE loans(loan_no TEXT PRIMARY KEY,card_id TEXT,copy_id TEXT,branch_id TEXT,
                           status TEXT,units INTEGER,closed_at TEXT);
        CREATE TABLE copies(loan_no TEXT,copy_id TEXT,branch_id TEXT,availability TEXT);
        CREATE TABLE credits(event_id TEXT,card_id TEXT,loan_no TEXT,action TEXT,units INTEGER,posted_at TEXT);
    """)
    start = datetime(2026, 9, 21, 4, 50, tzinfo=UTC)
    for n in range(101, 118):
        loan, card, copy, branch = f"L-{n}", f"C-{n}", f"B-{n}", f"D-{n % 3}"
        quota = n % 4 + 2
        db.execute(
            "INSERT INTO loans VALUES (?,?,?,?,?,?,?)",
            (loan, card, copy, branch, "RENTED" if n == 109 else "RETURNED", quota, start.isoformat()),
        )
        db.execute("INSERT INTO copies VALUES (?,?,?,?)", (loan, copy, branch, "REPAIR" if n == 105 else "AVAILABLE"))

        def put(key, owner, amount, seconds, action="RETURN"):
            ts = start + timedelta(seconds=seconds)
            db.execute("INSERT INTO credits VALUES (?,?,?,?,?,?)", (key, card, owner, action, amount, ts.isoformat()))

        put("X-1", "L-999", 900 if n == 107 else quota, 9)
        put("X-2", loan, quota + 3, 14, "GIFT")
        delay = {101: 45, 102: 46, 110: 59, 111: 120, 112: 121, 113: -2}.get(n, 31)
        if n != 104:
            put("E-1", loan, quota - 1 if n == 106 else quota, delay)
        if n == 103:
            put("E-2", loan, quota, 10)
        if n in (108, 114):
            put("E-1", loan, quota if n == 108 else quota + 2, delay)
    db.commit()


def create_app(path: Path, token: str) -> FastAPI:
    app = FastAPI(title="栖页图书馆 · 在借管理", version="2.1.0")
    if not path.exists():
        with sqlite3.connect(path) as db:
            seed(db)

    def rows(sql: str, *args):
        db = sqlite3.connect(path)
        try:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute(sql, args)]
        finally:
            db.close()

    def require_reader(credential: HTTPAuthorizationCredentials = Depends(HTTPBearer())):
        if not token or not hmac.compare_digest(credential.credentials, token):
            raise HTTPException(403)

    @app.get("/v2/loans/{loan_no}", summary="按借阅单号查询原始额度和归还状态", dependencies=[Depends(require_reader)])
    def detail(loan_no: str) -> Loan:
        found = rows("SELECT * FROM loans WHERE loan_no=?", loan_no)
        if not found:
            raise HTTPException(404)
        if loan_no == "L-117":
            sleep(4)
        return Loan(**found[0])

    @app.get(
        "/v2/cards/{card_id}/statement", summary="按读者卡分页查询额度变更", dependencies=[Depends(require_reader)]
    )
    def statement(card_id: str, cursor: str = "") -> Statement:
        stream = rows("SELECT * FROM credits WHERE card_id=? ORDER BY rowid", card_id)
        start = int(cursor or 0)
        end = start + 2
        return Statement(
            events=stream[start:end],
            next_cursor="2" if card_id == "C-115" else str(end) if end < len(stream) else "",
            total=len(stream),
            as_of="2026-09-21T04:50:30Z" if card_id == "C-116" else "2026-09-21T05:00:00Z",
        )

    @app.get(
        "/v2/branches/{branch_id}/copies/{copy_id}",
        summary="按馆和复本号查询上架状态",
        dependencies=[Depends(require_reader)],
    )
    def shelf(branch_id: str, copy_id: str) -> Shelf:
        found = rows("SELECT * FROM copies WHERE copy_id=? AND branch_id=?", copy_id, branch_id)
        if not found:
            raise HTTPException(404)
        return Shelf(**found[0])

    @app.get("/v2", include_in_schema=False)
    def ping():
        return {"ok": True}

    @app.get("/visible/{loan}", include_in_schema=False)
    def status(loan: str, channel: str):
        found = rows("SELECT loan_no,availability FROM copies WHERE loan_no=?", loan)
        if not found:
            raise HTTPException(404)
        if channel == "h5" and loan == "L-107":
            found[0]["availability"] = "RENTED"
        return found[0]

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    @app.get("/h5", response_class=HTMLResponse, include_in_schema=False)
    @app.get("/admin", response_class=HTMLResponse, include_in_schema=False)
    @app.get("/{channel}/returns/{loan}", response_class=HTMLResponse, include_in_schema=False)
    def screen(channel: str = "web", loan: str = "L-101"):
        import re

        if not re.fullmatch(r"L-\d{3}", loan) or channel not in ("h5", "admin", "web"):
            raise HTTPException(404)
        return f"""<!doctype html><html lang="zh"><meta charset="utf-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <title>栖页图书馆</title>
        <style>body{{background:#f7f4eb;color:#104740;margin:9%;font:18px system-ui}}
        a{{display:inline-block;color:#104740;margin:8px}}section{{padding:24px;border:1px solid #aba;border-radius:12px}}
        p{{font-size:15px}}</style><h1>栖页图书馆</h1><p>归还回执 · {escape(channel)}</p>
        <section><p>借阅单</p><strong id="loan"></strong><p>可借状态</p><strong id="state"></strong></section>
        <a href="/h5/returns/L-101">读者端</a><a href="/admin/returns/L-101">馆员端</a>
        <script>fetch('/visible/{loan}?channel={channel}').then(r=>r.json()).then(d=>{{
        document.getElementById('loan').textContent=d.loan_no;
        document.getElementById('state').textContent=d.availability;}})</script></html>"""

    return app


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        create_app(Path(os.environ["LIBRARY_FILE"]), os.environ["QA_FIXTURE_READ"]),
        host="127.0.0.1",
        port=int(os.environ.get("LIBRARY_PORT", "8542")),
    )
