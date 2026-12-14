"""Khóa dữ kiện và hàm chuẩn hóa dùng chung giữa các mô-đun."""
from __future__ import annotations

from typing import Any, Mapping

from harness.runtime.memory_schema import normalize_comparable_value, normalize_dom_text

STAMP_KEY = "selected_stamp"
RECEIVER_KEY = "receiver"
AMOUNT_KEY = "deposit_amount"
DIGIT_KEY = "drawer_digit"

FIELD_PAY = "pay"
FIELD_PROCEED = "proceed"


def get_fact(memory: Mapping[str, Any], key: str) -> str:
    """Trả giá trị đang có hiệu lực trong ngăn dữ kiện đã xác thực."""
    facts = memory.get("verified_facts")
    if isinstance(facts, Mapping):
        fact = facts.get(key)
    elif isinstance(facts, list):
        fact = next(
            (entry for entry in reversed(facts) if isinstance(entry, Mapping) and entry.get("key") == key),
            None,
        )
    else:
        return ""
    if not isinstance(fact, Mapping) or fact.get("status") != "verified_active":
        return ""
    value = fact.get("value")
    return "" if value is None else str(value)


def norm_amount(value: Any) -> str:
    """Chuẩn hóa số tiền về chuỗi chữ số."""
    if isinstance(value, str):
        value = value.replace("₫", "đ")
    _, digits = normalize_comparable_value(value)
    return digits if digits and digits.isdecimal() else ""


def norm_text(value: Any) -> str:
    """Chuẩn hóa NFC, khoảng trắng và hoa thường để so sánh văn bản."""
    return normalize_dom_text(value)
