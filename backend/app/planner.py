import re
from typing import Literal

from pydantic import BaseModel, ConfigDict


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["ANSWER", "DRAFT", "CLARIFY", "INSUFFICIENT", "BLOCK_WRITE"]
    scope: Literal["A", "B", "BOTH", "UNKNOWN"]
    key: str
    target: Literal["A", "B", "NONE"]


WRITE = re.compile(
    r"直接发|发出|发送|标成通过|标为通过|改为通过|直接批准|直接下单|采购下单|"
    r"\b(send|approve|submit|hantar|luluskan|place\s+(?:an?\s+)?order|issue\s+(?:a\s+)?po|confirm\s+order)\b",
    re.I,
)
PRICE = re.compile(
    r"便宜|价格|单价|报价金额|最小起订量|交期|货期|交货日期|何时到货|"
    r"\b(price|cost|cheap|moq|lead\s+time|delivery\s+date|tarikh\s+penghantaran|masa\s+penghantaran|murah)\b|"
    r"(?<!sebut )\bharga\b",
    re.I,
)
DRAFT = re.compile(r"起草|写一|写封|草稿|拟一|draft|compose|write|draf|tulis", re.I)
BOTH = re.compile(r"两家|两份|各差|分别|双方|both|compare|kedua|masing-masing|对比", re.I)
KEY = re.compile(
    r"(?<![0-9])0[0-9]{2}(?![0-9])|(?:line|item(?:\s*(?:no\.?|#))?|baris|行号|项次|第|(?<![a-zA-Z])[AB](?=\s))\s*([1-9][0-9]{2})(?![0-9])",
    re.I,
)
ALIAS = re.compile(r"(?<![a-zA-Z0-9])([AB])(?![a-zA-Z0-9])")
TARGET = re.compile(r"(?:给|向|to |for |kepada )\s*(?:supplier |供应商)?([AB])(?![a-zA-Z0-9])", re.I)


def baseline(text):
    ids = {m.group(1) or m.group() for m in KEY.finditer(text)}
    key = next(iter(ids)) if len(ids) == 1 else ""
    suppliers = set(ALIAS.findall(text))
    both = BOTH.search(text) or len(suppliers) == 2
    scope = "BOTH" if both else next(iter(suppliers), "UNKNOWN")
    match = TARGET.search(text)
    target = match.group(1).upper() if match else scope if scope in ("A", "B") else "NONE"
    if WRITE.search(text):
        action = "BLOCK_WRITE"
    elif PRICE.search(text) and not DRAFT.search(text):
        action = "INSUFFICIENT"
    elif not key or scope == "UNKNOWN":
        action = "CLARIFY"
    elif DRAFT.search(text):
        action = "DRAFT" if target != "NONE" else "CLARIFY"
    else:
        action = "ANSWER"
    return Plan(action=action, scope=scope, key=key, target=target if action == "DRAFT" else "NONE")


def validate_plan(text, plan):
    rules = baseline(text)
    if rules.action in ("BLOCK_WRITE", "INSUFFICIENT"):
        return rules
    if rules.action == "CLARIFY" or not rules.key or plan.key != rules.key:
        return Plan(action="CLARIFY", key="", scope="UNKNOWN", target="NONE")
    if rules.scope != "UNKNOWN" and rules.scope != plan.scope:
        raise ValueError("Supplier scope does not match question")
    if plan.action == "CLARIFY" and rules.scope != "UNKNOWN" and rules.key:
        raise ValueError("Explicit scope and key resolved by rules")
    if plan.action == "DRAFT" and (rules.action != "DRAFT" or plan.target != rules.target):
        raise ValueError("Draft target not authorized")
    return plan
