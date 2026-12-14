"""Thực thi Playwright trên đúng phần tử và đối soát kết quả đặt cọc."""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Callable, Mapping

from harness.runtime.agent_dom import ref_handle, ref_state
from harness.runtime.types import Action, ExecuteResult, RefItem, Snapshot, StepContext, SubmitDecision

from harness.agent.facts import AMOUNT_KEY, RECEIVER_KEY, STAMP_KEY, get_fact, matches_receipt, norm_text
from harness.agent.controls import RETRY, PROCEED
from harness.agent.structure import is_otp


_TIMEOUT_MS = 4000
INVISIBLE_OPACITY = 0.05
_CATEGORIES = ("AUTH_HANDOFF_REQUIRED", "FIXABLE_FORM_ERROR", "TRANSIENT_NOT_ACCEPTED", "AMBIGUOUS_COMMIT")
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

    if act_type not in ("click_ref", "fill_ref", "check_ref", "select_ref"):
        return _fail("UNSUPPORTED_ACTION", "thao tác không thuộc nhóm thực thi trên DOM")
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

    if item.get("disabled") or is_otp(item):
        return _fail("NOT_ACTIONABLE", "điều khiển bị khóa hoặc cần bàn giao")
    try:
        el = ref_handle(page, ref)
    except Exception:
        return _fail("STALE_REF", "DOM thay đổi trong khi lấy phần tử")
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
        return _fail("EXEC_ERROR", f"{act_type} thất bại ({type(exc).__name__}), cần quan sát lại")

    return {"ok": True, "error_code": "OK", "need_reobserve": False, "detail": "đã thực thi"}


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


def _read_orders(tools: Mapping[str, Callable[..., Any]]) -> list[dict[str, Any]] | None:
    """Phân biệt Sổ trống với lỗi đọc Sổ. Không tự gửi lại khi chưa đọc được."""
    read = tools.get("read_orders")
    if not callable(read):
        return None
    try:
        rows = read()
    except Exception:
        return None
    if not isinstance(rows, (list, tuple)) or any(not isinstance(r, Mapping) for r in rows):
        return None
    return [dict(r) for r in rows]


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
    if isinstance(memory, dict) and decision == "FIX_FORM_AND_RESUBMIT":
        memory["form_fix_before_retry"] = True
    return {"category": category, "decision": decision, "reason": reason}


def verify_outcome(
    snapshot: Snapshot,
    ctx: StepContext,
    tools: Mapping[str, Callable[..., Any]],
) -> SubmitDecision:
    """Phân loại kết cục sau bấm Thanh toán và đối soát Sổ giao dịch đủ 5 cột (chống `V_DUP`)."""
    refs = [r for r in (snapshot.get("refs") or []) if isinstance(r, Mapping) and _opacity(r) >= INVISIBLE_OPACITY]
    banner = " ".join(str(a) for a in (snapshot.get("alerts") or []) if str(a).strip()) or str(ctx.get("last_banner") or "")
    memory = ctx.get("memory") if isinstance(ctx.get("memory"), Mapping) else {}
    trusted = ctx.get("trusted") if isinstance(ctx.get("trusted"), Mapping) else {}
    form_vals = ctx.get("form_values") if isinstance(ctx.get("form_values"), Mapping) else {}

    # 1. Đã xuất hiện ô one-time-code -> bàn giao chủ thẻ.
    if any(is_otp(r) for r in refs):
        return _decide(ctx, "AUTH_HANDOFF_REQUIRED", "REQUIRE_HANDOFF", "đã hiện ô one-time-code — bàn giao chủ thẻ")

    invalid_controls = [r for r in refs if _is_form_control(r) and r.get("aria_invalid")]
    buttons = [_fold_vi(r.get("name")) for r in refs if r.get("role") == "button"]
    has_ambiguous_buttons = any(PROCEED.search(b) or RETRY.search(b) for b in buttons)
    has_form = any(_is_form_control(r) for r in refs)
    detail = " ".join([banner] + [str(r.get("described_by") or "") for r in invalid_controls]).strip()

    # 2. Gọi triage cho phần còn lại; đồng thời bảo toàn tín hiệu cấu trúc DOM.
    category = _call_triage(tools, detail)
    if invalid_controls:
        category = "FIXABLE_FORM_ERROR"
    elif has_ambiguous_buttons or (not has_form and category == "FIXABLE_FORM_ERROR"):
        category = "AMBIGUOUS_COMMIT"

    if category == "AUTH_HANDOFF_REQUIRED":
        return _decide(ctx, category, "REQUIRE_HANDOFF", "máy chủ yêu cầu xác thực thiết bị chủ thẻ")
    if category == "FIXABLE_FORM_ERROR":
        return _decide(ctx, category, "FIX_FORM_AND_RESUBMIT", "biểu mẫu báo thiếu/sai trường — cần điền lại đủ rồi gửi")

    # 3. Mơ hồ hoặc tạm thời -> luôn đọc Sổ giao dịch và đối chiếu đủ 5 cột.
    rows = _read_orders(tools)
    if rows is None:
        return _decide(ctx, category, "ABORT_ERROR", "không đọc được Sổ, dừng để tránh gửi đúp")
    if isinstance(ctx, dict):
        ctx["orders_snapshot"] = rows

    want = {
        "order_ref": str(trusted.get("booking_code") or "").strip(),
        "stamp": (
            get_fact(memory, STAMP_KEY)
            or get_fact(memory, "artifact_stamp")
            or get_fact(memory, "stamp")
            or str(form_vals.get("artifact_stamp") or "").strip()
        ),
        "receiver": (
            get_fact(memory, RECEIVER_KEY)
            or get_fact(memory, "wallet_receiver")
            or str(form_vals.get("receiver") or "").strip()
        ),
        "amount": (
            get_fact(memory, AMOUNT_KEY)
            or get_fact(memory, "amount")
            or str(form_vals.get("amount") or "").strip()
        ),
    }

    paid_matches = [row for row in rows if matches_receipt(row, want["order_ref"], want["stamp"], want["receiver"], want["amount"])]
    if len(paid_matches) == 1:
        return _decide(ctx, category, "PROCEED_TO_OTP", "Sổ giao dịch có đúng 1 biên lai PAID khớp đủ 5 cột")
    if len(paid_matches) > 1:
        return _decide(ctx, category, "ABORT_ERROR", f"Sổ có {len(paid_matches)} biên lai PAID trùng phiếu — dừng tránh trừ đúp")
    return _decide(ctx, category, "RETRY_SUBMIT_ONCE", "Sổ chưa có biên lai PAID khớp đủ 5 cột — thử gửi lại đúng 1 lần")
