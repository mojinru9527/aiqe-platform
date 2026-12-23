"""Explicit ownership and least-action policies for Test5 checks."""

import re
import json
from pathlib import Path


def keys(s):
    return frozenset(s.split())


LIVE = keys("HOST-01 HOST-02 HOST-06 LINK-01 LINK-02 LINK-03 LINK-04 LINK-06")
# No positive verdict until the dedicated collector can prove every condition.
PARTIAL_ONLY = keys("UX-02 NEXT-05 ACC-14 RBA-08")
RETEST = keys(
    "RBA-07 RBA-08 ACC-14 PWD-03 VIS-02 INB-05 INB-07 INB-08 SET-14 NTF-02 NTF-03 CHAT-03 CHAT-05 "
    "SEAT-15 SEAT-17 HOST-01 HOST-02 LINK-01 LINK-02 HOST-03 HOST-04 LINK-03 LINK-04 LINK-05 HOST-06 "
    "LINK-06 NEXT-05 UX-02 MC-01 MC-02 MC-03 MC-04 MC-07 MC-08 MC-10 MC-11 MC-13 MC-15 MC-18 MC-19 MC-25 TR-13 TR-25"
)
MEMBER = keys("MC-08 MC-10 MC-11 MC-15 MC-18 MC-19 MC-25 INB-07 CHAT-04 HOST-03 INB-05 HOST-04 LINK-05")
SEATS = keys(
    "RBA-07 RBA-08 NTF-02 NTF-03 SEAT-17 "
    "SEAT-01 SEAT-02 SEAT-03 SEAT-05 SEAT-06 SEAT-07 SEAT-09 SEAT-10 SEAT-13 SEAT-15 "
    "INB-01 INB-06 INB-09 VIS-03 VIS-05 TPL-01 TPL-02 TPL-03 ACC-12 SEAT-16 RBA-05 NEXT-07 CHAT-05 KPI-08 FLOW-09"
)
FORMS = keys("ACC-14 UX-02 ACC-16 PWD-01 PWD-02 PWD-03 KPI-05 ARC-01 ARC-02")
DESK = keys("VIS-02 ARC-06 CHAT-01 CHAT-02 CHAT-03 INB-08 MC-13 NEXT-10 NTF-01 VIS-01 VIS-06")
PARTIAL = keys("SET-14 MC-16 MC-23")
REPLAY = (MEMBER | SEATS | FORMS | DESK | PARTIAL | LIVE) - keys("HOST-04 LINK-05")
PHONE_CASES = keys(
    "NEXT-05 HOST-03 MC-01 MC-02 MC-03 MC-04 MC-07 MC-08 MC-10 MC-11 MC-15 MC-18 MC-19 MC-25 INB-07 TR-25 SEAT-15"
)
REAL = PHONE_CASES | keys("SEAT-15 HOST-03 TR-23 TR-25 NEXT-05")
# An approximation never substitutes for the requested device.
MOBILE_ONLY = keys("MC-11 NEXT-05")
SEMANTIC = {
    "MC-19": r"同(?:一|一个)?会员.{0,20}(?:电脑|PC|双端|手机|两台|跨端).{0,15}(?:同时|并发).{0,5}发",
    "SEAT-15": r"(?:同(?:一|一个)?会员|登录后).{0,24}(?:同时|并发).{0,5}申请人工",
    "SEAT-05": r"转接.{0,10}结束.{0,8}(?:同时|并发|竞争)|同时.{0,8}转接.{0,5}结束",
    "SEAT-09": r"交叉转接|互相转接",
    "MC-08": r"(?:切号|换号|切换账号).{0,16}(?:未读|旧账号|旧消息)",
    "MC-10": r"(?:离线回复|离线回信).{0,12}(?:合并|登录)",
    "INB-07": r"(?:换号|切号).{0,10}(?:迟到|延迟).{0,8}(?:消息|回复)",
    "CHAT-02": r"翻译失败.{0,16}(?:草稿|误发|回退)",
    "MC-25": r"退出.{0,6}浏览器.{0,3}(?:后退|返回)",
    "SEAT-07": r"转接.{0,10}(?:超时|结果未知)",
}

INTENTS = json.loads(Path(__file__).with_name("care_intents.json").read_text("utf8"))


def infer(text):
    hits = {k for k, pat in SEMANTIC.items() if re.search(pat, text, re.I)}
    if re.search("复测|回归|执行|验收", text):
        hits.update(k for k, pat in INTENTS.items() if re.search(pat, text, re.I))
    return hits


def targets(key, browsers, named):
    from app.services.eval.care_scope import WEB

    if key in MOBILE_ONLY and any(c != WEB for c in browsers):
        return [c for c in browsers if c != WEB]
    if named or key in REAL:
        return browsers or ["api"]
    return [WEB] if WEB in browsers else browsers or ["api"]
