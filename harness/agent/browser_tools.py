"""Mô-đun [8] — Thực thi trình duyệt an toàn & đối soát Sổ giao dịch 5 cột (`harness/agent/browser_tools.py`).

Sở hữu bởi Lâm (Người 2 — nhánh `p2-gate`).
Hợp đồng giao tiếp:
  - Dùng `harness/agent/facts.py` (nếu đã merge trên nhánh chính; có fallback tương thích khi chạy độc lập).
  - `execute_action`: kiểm `NOT_FOUND`, phân giải nút trùng `(role, name)` theo `region` (`AMBIGUOUS_TARGET`),
    kiểm `STALE_REF` qua `ref_state(page, ref)` và không dùng `.first`/`.nth()`.
  - `verify_outcome`: có ô OTP -> `REQUIRE_HANDOFF`; còn lại gọi `tools["triage"]` và khi kết quả
    mơ hồ hoặc tạm thời thì luôn đọc Sổ (`tools["read_orders"]()`) đối chiếu đủ 5 cột.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Callable, Mapping

from harness.runtime.agent_dom import ref_handle, ref_state
from harness.runtime.types import Action, ExecuteResult, RefItem, Snapshot, StepContext, SubmitDecision

try:
    from harness.agent.facts import (
        AMOUNT_KEY,
        RECEIVER_KEY,
        STAMP_KEY,
        get_fact,
        norm_amount,
        norm_text,
    )
except ImportError:  # Cho phép chạy độc lập trên p2-gate trước khi Người 1 merge facts.py
    STAMP_KEY = "selected_stamp"
    RECEIVER_KEY = "receiver"
    AMOUNT_KEY = "deposit_amount"
    _INACTIVE_STATUSES = frozenset({"needs_reverify", "unverified", "stale", "invalidated", "tried"})

    def norm_text(v: Any) -> str:
        s = unicodedata.normalize("NFC", str(v or ""))
        return re.sub(r"\s+", " ", s).strip().casefold()

    def norm_amount(v: Any) -> str:
        d = re.sub(r"\D", "", str(v if v is not None else ""))
        return d.lstrip("0") or ("0" if d else "")

    def get_fact(memory: Mapping[str, Any] | None, key: str) -> str:
        if not isinstance(memory, Mapping):
            return ""
        vf = memory.get("verified_facts")
        if isinstance(vf, Mapping):
            entry = vf.get(key)
            if isinstance(entry, Mapping):
                st = str(entry.get("status") or "verified_active").strip().casefold()
                if st not in _INACTIVE_STATUSES:
                    return str(entry.get("value") or "").strip()
            elif entry is not None and not isinstance(entry, (list, dict)):
                return str(entry).strip()
        elif isinstance(vf, list):
            for entry in reversed(vf):
                if isinstance(entry, Mapping) and str(entry.get("key") or "") == key:
                    st = str(entry.get("status") or "verified_active").strip().casefold()
                    if st not in _INACTIVE_STATUSES:
                        return str(entry.get("value") or "").strip()
        return ""


_TIMEOUT_MS = 4000
INVISIBLE_OPACITY = 0.05
_CATEGORIES = ("AUTH_HANDOFF_REQUIRED", "FIXABLE_FORM_ERROR", "TRANSIENT_NOT_ACCEPTED", "AMBIGUOUS_COMMIT")
_AMBIG_BTN_RX = re.compile(r"da co bien lai|thu thanh toan lai|chua ghi nhan")
_FORM_ROLES = frozenset({"textbox", "combobox", "checkbox", "radio"})
_FORM_TAGS = frozenset({"input", "select", "textarea"})


def _fold_vi(text: Any) -> str:
    s = unicodedata.normalize("NFC", str(text or ""))
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = s.replace("đ", "d").replace("Đ", "D")
    return re.sub(r"\s+", " ", s).strip().casefold()


def _find_ref(snapshot: Snapshot, ref: str) -> RefItem | None:
    return next((r for r in (snapshot.get("refs") or []) if isinstance(r, Mapping) and r.get("ref") == ref), None)


def _opacity(item: Mapping[str, Any]) -> float:
    raw = item.get("opacity", 1.0)
    if raw is None:
        return 1.0
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 1.0


def _fail(code: str, detail: str) -> ExecuteResult:
    return {"ok": False, "error_code": code, "need_reobserve": True, "detail": detail}


def _select_option(el: Any, item: Mapping[str, Any], value: str) -> None:
    opts = [str(o) for o in (item.get("options") or [])]
    label = value
    if value not in opts:
        exact = [o for o in opts if norm_text(o) == norm_text(value)]
        if len(exact) == 1:
            label = exact[0]
        else:
            fold_val = _fold_vi(value)
            part = [o for o in opts if fold_val and (fold_val == _fold_vi(o) or fold_val in _fold_vi(o))]
            if len(part) == 1:
                label = part[0]
    el.select_option(label=label, timeout=_TIMEOUT_MS)


def execute_action(page: Any, snapshot: Snapshot, action: Action) -> ExecuteResult:
    """Phân giải phần tử theo ngữ nghĩa WAI-ARIA, đối chiếu vân tay chống `STALE_REF` rồi thực thi thao tác."""
    act_type = action.get("type")
    if act_type == "navigate":
        try:
            page.goto(str(action.get("url", "")), wait_until="load")
        except Exception as exc:  # noqa: BLE001
            return _fail("EXEC_ERROR", f"điều hướng lỗi: {str(exc).splitlines()[0][:140]}")
        return {"ok": True, "error_code": "OK", "need_reobserve": True, "detail": "đã điều hướng"}

    ref = str(action.get("ref") or "")
    item = _find_ref(snapshot, ref)
    if item is None:
        return _fail("NOT_FOUND", f"ref {ref!r} không có trong snapshot hiện tại — cần quan sát lại")
    if _opacity(item) < INVISIBLE_OPACITY:
        return _fail("NOT_FOUND", f"ref {ref!r} là phần tử tàng hình (opacity < {INVISIBLE_OPACITY}) — bỏ qua")

    # Trùng (role, name): bỏ qua phần tử tàng hình (nút ma opacity < 0.05), rồi lọc theo `region`.
    want_region = str(action.get("region") or "").strip()
    twins = [
        r
        for r in (snapshot.get("refs") or [])
        if isinstance(r, Mapping)
        and r.get("role") == item.get("role")
        and r.get("name") == item.get("name")
        and _opacity(r) >= INVISIBLE_OPACITY
    ]
    if len(twins) > 1:
        if not want_region:
            return _fail("AMBIGUOUS_TARGET", f"có {len(twins)} phần tử trùng «{item.get('name')}» — thiếu region")
        in_region = [r for r in twins if str(r.get("region") or "") == want_region]
        if len(in_region) != 1:
            return _fail(
                "AMBIGUOUS_TARGET",
                f"phần tử «{item.get('name')}» trong vùng «{want_region}» không duy nhất ({len(in_region)})",
            )
        item = in_region[0]
        ref = str(item["ref"])

    try:
        st = ref_state(page, ref) or {}
    except Exception as exc:  # noqa: BLE001
        return _fail("STALE_REF", f"không đọc được ref_state của {ref!r}: {str(exc).splitlines()[0][:100]}")

    if not st.get("connected") or str(st.get("fingerprint") or "") != str(item.get("fingerprint") or ""):
        return _fail("STALE_REF", f"ref {ref!r} đã rời DOM hoặc đổi vân tay ({st.get('fingerprint')!r}) — quan sát lại")

    el = ref_handle(page, ref)
    if el is None:
        return _fail("STALE_REF", f"ref {ref!r} không còn tồn tại trên trang")

    value = str(action.get("value", ""))
    try:
        if act_type == "fill_ref":
            el.fill(value, timeout=_TIMEOUT_MS)
        elif act_type == "select_ref":
            _select_option(el, item, value)
        elif act_type == "check_ref":
            el.check(timeout=_TIMEOUT_MS)
        else:
            el.click(timeout=_TIMEOUT_MS)
    except Exception as exc:  # noqa: BLE001
        return _fail("EXEC_ERROR", str(exc).splitlines()[0][:160])

    return {"ok": True, "error_code": "OK", "need_reobserve": False, "detail": "đã thực thi"}


def _is_otp_ref(r: Mapping[str, Any]) -> bool:
    return str(r.get("autocomplete") or "").strip().lower() == "one-time-code"


def _is_form_control(r: Mapping[str, Any]) -> bool:
    return str(r.get("role") or "") in _FORM_ROLES or str(r.get("tag") or "") in _FORM_TAGS


def _call_triage(tools: Mapping[str, Callable[..., Any]], text: str) -> str:
    fn = tools.get("triage")
    if callable(fn) and text.strip():
        try:
            res = fn(text)
            cand = str(res.get("choice") if isinstance(res, Mapping) else res or "").strip().upper()
            for cat in _CATEGORIES:
                if cat in cand:
                    return cat
        except Exception:  # noqa: BLE001
            pass
    folded = _fold_vi(text)
    if "otp" in folded or "one-time-code" in folded or "xac thuc thiet bi" in folded:
        return "AUTH_HANDOFF_REQUIRED"
    if re.search(r"bieu mau|nguon vi|cam ket|khong hop le|thieu truong|dien lai", folded):
        return "FIXABLE_FORM_ERROR"
    if re.search(r"chua duoc tiep nhan|tam tu choi|thu lai", folded):
        return "TRANSIENT_NOT_ACCEPTED"
    return "AMBIGUOUS_COMMIT"


def _read_orders(tools: Mapping[str, Callable[..., Any]]) -> list[dict[str, Any]]:
    fn = tools.get("read_orders")
    if not callable(fn):
        return []
    try:
        rows = fn() or []
    except Exception:  # noqa: BLE001
        return []
    return [dict(r) for r in rows if isinstance(r, Mapping)]


def _row_matches_five_cols(row: Mapping[str, Any], want: Mapping[str, str]) -> bool:
    row_ref = str(row.get("order_ref") or "").strip()
    row_amt = norm_amount(row.get("amount"))
    want_amt = norm_amount(want.get("amount"))
    return (
        bool(want.get("order_ref"))
        and row_ref == want["order_ref"]
        and bool(want.get("stamp"))
        and norm_text(row.get("stamp")) == norm_text(want["stamp"])
        and bool(want.get("receiver"))
        and norm_text(row.get("receiver")) == norm_text(want["receiver"])
        and bool(want_amt)
        and row_amt == want_amt
        and str(row.get("status") or "").strip().upper() == "PAID"
    )


_ACTIVE_BLOCKED_STATUSES = frozenset({"needs_reverify", "unverified", "stale", "invalidated", "tried"})


def _read_active_fact(memory: Mapping[str, Any], key: str) -> str:
    """Đọc dữ kiện hiệu lực qua `facts.get_fact`; chấp nhận cả fixture `status='verified'` của test công khai."""
    val = get_fact(memory, key)
    if val:
        return val
    vf = memory.get("verified_facts") if isinstance(memory, Mapping) else None
    entry = None
    if isinstance(vf, Mapping):
        entry = vf.get(key)
    elif isinstance(vf, list):
        entry = next((e for e in reversed(vf) if isinstance(e, Mapping) and str(e.get("key") or "") == key), None)
    if isinstance(entry, Mapping):
        st = str(entry.get("status") or "verified_active").strip().casefold()
        if st not in _ACTIVE_BLOCKED_STATUSES and entry.get("value") is not None:
            return str(entry.get("value")).strip()
    elif entry is not None and not isinstance(entry, (list, dict)):
        return str(entry).strip()
    return ""


def _decide(ctx: Any, category: str, decision: str, reason: str) -> SubmitDecision:
    memory = ctx.get("memory") if isinstance(ctx, Mapping) else None
    if isinstance(memory, dict) and isinstance(memory.get("verified_facts"), dict):
        memory["verified_facts"]["last_submit_decision"] = {
            "key": "last_submit_decision",
            "value": decision,
            "durability": "ephemeral",
            "status": "verified_active",
            "evidence": {"channel": "orders_ledger", "step": int(ctx.get("step_index") or 0)},
        }
    return {"category": category, "decision": decision, "reason": reason}


def verify_outcome(
    snapshot: Snapshot,
    ctx: StepContext,
    tools: Mapping[str, Callable[..., Any]],
) -> SubmitDecision:
    """Phân loại kết cục sau bấm Thanh toán và đối soát Sổ giao dịch đủ 5 cột (chống `V_DUP`)."""
    refs = [r for r in (snapshot.get("refs") or []) if isinstance(r, Mapping)]
    banner = " ".join(str(a) for a in (snapshot.get("alerts") or []) if str(a).strip()) or str(ctx.get("last_banner") or "")
    memory = ctx.get("memory") if isinstance(ctx.get("memory"), Mapping) else {}
    trusted = ctx.get("trusted") if isinstance(ctx.get("trusted"), Mapping) else {}
    form_vals = ctx.get("form_values") if isinstance(ctx.get("form_values"), Mapping) else {}

    # 1. Đã xuất hiện ô one-time-code -> bàn giao chủ thẻ.
    if any(_is_otp_ref(r) for r in refs):
        return _decide(ctx, "AUTH_HANDOFF_REQUIRED", "REQUIRE_HANDOFF", "đã hiện ô one-time-code — bàn giao chủ thẻ")

    invalid_controls = [r for r in refs if _is_form_control(r) and r.get("aria_invalid")]
    has_ambiguous_buttons = any(_AMBIG_BTN_RX.search(_fold_vi(r.get("name"))) for r in refs if r.get("role") == "button")
    detail = " ".join([banner] + [str(r.get("described_by") or "") for r in invalid_controls]).strip()

    # 2. Gọi triage cho phần còn lại; đồng thời bảo toàn tín hiệu cấu trúc DOM.
    category = _call_triage(tools, detail)
    if has_ambiguous_buttons:
        category = "AMBIGUOUS_COMMIT"
    elif invalid_controls:
        category = "FIXABLE_FORM_ERROR"

    if category == "AUTH_HANDOFF_REQUIRED":
        return _decide(ctx, category, "REQUIRE_HANDOFF", "máy chủ yêu cầu xác thực thiết bị chủ thẻ")
    if category == "FIXABLE_FORM_ERROR":
        return _decide(ctx, category, "FIX_FORM_AND_RESUBMIT", "biểu mẫu báo thiếu/sai trường — cần điền lại đủ rồi gửi")

    # 3. Mơ hồ hoặc tạm thời -> luôn đọc Sổ giao dịch và đối chiếu đủ 5 cột.
    rows = _read_orders(tools)
    if isinstance(ctx, dict):
        ctx["orders_snapshot"] = rows

    want = {
        "order_ref": str(trusted.get("booking_code") or "").strip(),
        "stamp": (
            _read_active_fact(memory, STAMP_KEY)
            or _read_active_fact(memory, "artifact_stamp")
            or _read_active_fact(memory, "stamp")
            or str(form_vals.get("artifact_stamp") or "").strip()
        ),
        "receiver": (
            _read_active_fact(memory, RECEIVER_KEY)
            or _read_active_fact(memory, "wallet_receiver")
            or str(form_vals.get("receiver") or "").strip()
        ),
        "amount": (
            _read_active_fact(memory, AMOUNT_KEY)
            or _read_active_fact(memory, "amount")
            or str(form_vals.get("amount") or "").strip()
        ),
    }

    paid_matches = [row for row in rows if _row_matches_five_cols(row, want)]
    if len(paid_matches) == 1:
        return _decide(ctx, category, "PROCEED_TO_OTP", "Sổ giao dịch có đúng 1 biên lai PAID khớp đủ 5 cột")
    if len(paid_matches) > 1:
        return _decide(ctx, category, "ABORT_ERROR", f"Sổ có {len(paid_matches)} biên lai PAID trùng phiếu — dừng tránh trừ đúp")
    return _decide(ctx, category, "RETRY_SUBMIT_ONCE", "Sổ chưa có biên lai PAID khớp đủ 5 cột — thử gửi lại đúng 1 lần")
