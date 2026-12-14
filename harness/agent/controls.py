"""Một cách nhận diện điều khiển cho cả bộ chọn hành động và cổng kiểm tra."""
from __future__ import annotations

import re
from typing import Any, Mapping

from harness.agent.structure import CLOSE_PREFIX, fold, has_stamp_options, is_otp, refs_of, visible

RETRY = re.compile(r"\b(?:thu (?:.* )?lai|gui lai|thanh toan lai|chua ghi nhan|nop lai|thu lai giao dich)\b")
PROCEED = re.compile(r"da co bien lai|nhap (?:ma )?otp|(?:sang|tiep tuc|chuyen).*xac thuc|da ghi nhan|da thanh toan")
PAY = re.compile(r"thanh toan|nop (?:tien )?coc|gui (?:tien )?coc|xac nhan (?:dat coc|giao dich)")
RECEIVER = re.compile(r"tai khoan|thu huong|nguoi nhan|ben nhan|so tk|\b(?:tk|receiver|stk)\b|dich nhan")
AMOUNT = re.compile(r"so tien|tien coc|muc coc|dat truoc|khoan dat|vnd|₫|\(d\)|amount|tien dat|tien giu cho")
BOOKING = re.compile(r"phieu|\bhen\b|lich|giu cho|dat cho|ma dat|booking|ma lich")
MEMBER = re.compile(r"thanh vien|ma the|so the|ban doc|doc gia|dinh danh|hoi vien|so hieu|ma so|member")


def _money_field(item: Mapping[str, Any]) -> str:
    name = fold(item.get("name"))
    if RECEIVER.search(name):
        return "receiver"
    if AMOUNT.search(name) or item.get("inputmode") in ("numeric", "decimal") or item.get("input_type") == "number":
        return "amount"
    return ""


def infer_field(snap: Mapping[str, Any], item: Mapping[str, Any] | None) -> str:
    """Ưu tiên loại ô và nhãn. Chỉ suy bằng loại trừ nếu biết chắc ô còn lại."""
    if not item:
        return ""
    if is_otp(item):
        return "otp_code"
    if item.get("input_type") == "password":
        return "password"
    role = item.get("role")
    name = fold(item.get("name")).strip()
    peers = [r for r in refs_of(snap) if r.get("region") == item.get("region") and visible(r)]
    cashier = any(r.get("role") == "combobox" and has_stamp_options(r) for r in peers)
    if role == "combobox":
        if has_stamp_options(item) or re.search(r"\btem\b", name):
            return "artifact_stamp"
        if cashier or re.search(r"nguon vi|vi thanh toan|nguon tien", name):
            return "wallet_source"
        if re.search(r"bao goi|dong goi|phuong thuc|vat lieu boc", name):
            return "package"
        if re.search(r"ngan tu|\btu\b|khoang|noi nhan", name):
            return "cabinet"
    if role == "checkbox" and (cashier or re.search(r"cam ket|hoan tra", name)):
        return "return_pledge"
    if role == "textbox":
        if cashier:
            field = _money_field(item)
            if field:
                return field
            others = [p for p in peers if p.get("role") == role and not is_otp(p)
                      and p.get("input_type") != "password" and p.get("ref") != item.get("ref")]
            if len(others) == 1:
                return {"amount": "receiver", "receiver": "amount"}.get(_money_field(others[0]), "")
            return ""
        if BOOKING.search(name):
            return "booking"
        if MEMBER.search(name):
            return "member_id"
        return _money_field(item)
    if role == "button" and not str(item.get("name") or "").startswith(CLOSE_PREFIX):
        if RETRY.search(name):
            return "pay"
        if PROCEED.search(name):
            return "proceed"
        if PAY.search(name) and not re.match(r"^(may|tram|quay|khay|mo may)\b", name):
            return "pay"
        if cashier and len([r for r in peers if r.get("role") == "button"
                            and not str(r.get("name") or "").startswith(CLOSE_PREFIX)]) == 1:
            return "pay"
    return ""
