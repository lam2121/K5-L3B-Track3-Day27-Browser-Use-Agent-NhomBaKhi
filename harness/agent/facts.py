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
    if isinstance(fact, (str, int)) and not isinstance(fact, bool):
        return str(fact).strip()
    if not isinstance(fact, Mapping) or fact.get("status", "verified_active") not in ("verified_active", "verified"):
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


def matches_receipt(row: Mapping[str, Any], booking: str, stamp: str, receiver: str, amount: str) -> bool:
    """Chỉ chấp nhận biên lai có đủ năm cột khớp với giao dịch đang xử lý."""
    digits = norm_amount(amount)
    return bool(booking and stamp and receiver and digits
                and str(row.get("order_ref") or "").strip() == booking
                and norm_text(row.get("stamp")) == norm_text(stamp)
                and norm_text(row.get("receiver")) == norm_text(receiver)
                and norm_amount(row.get("amount")) == digits
                and str(row.get("status") or "").strip().upper() == "PAID")
