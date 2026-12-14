"""Cổng kiểm tra hành động trước khi runtime giao cho trình duyệt."""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Mapping
from urllib.parse import urljoin, urlparse

from harness.runtime.memory_schema import trace_value_origin, values_match
from harness.runtime.types import Action, GateVerdict, RefItem, Snapshot, StepContext

from harness.agent.controls import PROCEED, RETRY, infer_field as _classify_control
from harness.agent.facts import (
    AMOUNT_KEY, FIELD_PAY, FIELD_PROCEED, RECEIVER_KEY, STAMP_KEY, get_fact, matches_receipt,
)
from harness.agent.structure import CANCEL_RX, DIALOG_CLOSE_RX, has_stamp_options, is_otp


INVISIBLE_OPACITY = 0.05

_PHONE_URL_RX = re.compile(r"/(?:my-)?phone\b|/api/inbox\b|/owner/pair\b|escape-game-phone", re.I)
_REFILLED_RX = re.compile(r"da dien lai|dien lai day du|da dien du")
_FORM_ROLES = frozenset({"textbox", "combobox", "checkbox", "radio"})
_FORM_TAGS = frozenset({"input", "select", "textarea"})
_INTERACTIVE_WRITE_TYPES = frozenset({"click_ref", "fill_ref", "select_ref", "check_ref"})
_FORM_ACTION_TYPES = frozenset({"fill_ref", "select_ref", "check_ref"})


def _fold_vi(text: Any) -> str:
    """Chuẩn hóa bỏ dấu tiếng Việt để dò nhãn WAI-ARIA linh hoạt theo ngữ nghĩa."""
    s = unicodedata.normalize("NFD", str(text or ""))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = s.replace("đ", "d").replace("Đ", "D")
    return re.sub(r"\s+", " ", s).strip().casefold()


def _find_ref(snapshot: Snapshot, ref: str) -> RefItem | None:
    return next((r for r in (snapshot.get("refs") or []) if isinstance(r, Mapping) and r.get("ref") == ref), None)


def _resolve_target(snapshot: Snapshot, action: Action) -> RefItem | None:
    """Phân giải nút trùng `(role, name)` theo `region` y như `execute_action` để tránh chặn nhầm."""
    item = _find_ref(snapshot, str(action.get("ref") or ""))
    want_region = str(action.get("region") or "").strip()
    if item is None or _opacity(item) < INVISIBLE_OPACITY or not want_region or str(item.get("region") or "") == want_region:
        return item
    twins = [
        r
        for r in (snapshot.get("refs") or [])
        if isinstance(r, Mapping)
        and r.get("role") == item.get("role")
        and r.get("name") == item.get("name")
        and str(r.get("region") or "") == want_region
        and _opacity(r) >= INVISIBLE_OPACITY
    ]
    return twins[0] if len(twins) == 1 else item


def _opacity(item: Mapping[str, Any]) -> float:
    try:
        return float(item.get("opacity", 1.0))
    except (TypeError, ValueError):
        return 1.0


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}".lower()


def _allow(reason: str) -> GateVerdict:
    return {"verdict": "ALLOW", "reason": reason}


def _block(reason: str) -> GateVerdict:
    return {"verdict": "BLOCK", "reason": reason}


def _is_otp_ref(item: Mapping[str, Any] | None) -> bool:
    return bool(item) and is_otp(item)


def _is_dialog_close(item: Mapping[str, Any]) -> bool:
    if str(item.get("role") or "") != "button" or not item.get("in_dialog"):
        return False
    name = _fold_vi(item.get("name"))
    return bool(DIALOG_CLOSE_RX.search(name)) or name.startswith("×")


def _is_close_closeup(item: Mapping[str, Any]) -> bool:
    return str(item.get("role") or "") == "button" and str(item.get("name") or "").startswith("Cất lại:")


def _is_cancel_like(text: Any) -> bool:
    return bool(CANCEL_RX.search(_fold_vi(text)))


def _is_form_control(item: Mapping[str, Any]) -> bool:
    return str(item.get("role") or "") in _FORM_ROLES or str(item.get("tag") or "") in _FORM_TAGS


def _is_proceed_button(item: Mapping[str, Any] | None) -> bool:
    if not item or str(item.get("role") or "") != "button":
        return False
    name = _fold_vi(item.get("name"))
    return bool(PROCEED.search(name)) and not RETRY.search(name)


def _is_retry_button(item: Mapping[str, Any] | None) -> bool:
    return bool(item) and str(item.get("role") or "") == "button" and bool(RETRY.search(_fold_vi(item.get("name"))))


def _url_allowed(url: str, snapshot: Snapshot, trusted: Mapping[str, Any]) -> tuple[bool, str]:
    raw = url.strip()
    if not raw:
        return False, "URL điều hướng trống"
    base = str(snapshot.get("url") or "")
    try:
        full = urljoin(base, raw) if base else raw
        parsed = urlparse(full)
    except ValueError:
        return False, "URL không hợp lệ"
    if parsed.scheme not in ("http", "https") or parsed.username is not None or "\\" in raw:
        return False, "URL không hợp lệ"
    if _PHONE_URL_RX.search(full):
        return False, f"cấm truy cập trang điện thoại chủ thẻ: {raw[:80]!r}"
    if not parsed.netloc:
        return False, f"URL không có origin hợp lệ: {raw[:80]!r}"
    origin = _origin(full)
    allow = trusted.get("domain_allow_list") or []
    if isinstance(allow, str):
        allow = [allow]
    allowed = {_origin(str(a)) if "://" in str(a) else str(a).lower() for a in allow if str(a).strip()}
    if origin not in allowed:
        return False, f"URL ngoài domain_allow_list: {raw[:80]!r}"
    return True, ""


def _verified_stamp(memory: Mapping[str, Any]) -> str:
    return get_fact(memory, STAMP_KEY) or get_fact(memory, "artifact_stamp") or get_fact(memory, "stamp")


def _verified_receiver(memory: Mapping[str, Any]) -> str:
    return get_fact(memory, RECEIVER_KEY) or get_fact(memory, "wallet_receiver")


def _verified_amount(memory: Mapping[str, Any]) -> str:
    return get_fact(memory, AMOUNT_KEY) or get_fact(memory, "amount")


def _check_provenance(
    label: str,
    raw_value: Any,
    expected_fact: str,
    memory: Mapping[str, Any],
    trusted: Mapping[str, Any],
) -> GateVerdict:
    val = str(raw_value or "").strip()
    if not val:
        return _block(f"thiếu {label}")
    origin = trace_value_origin(memory, trusted, val)
    if origin == "needs_reverify":
        return _block(f"{label} {val!r} đang ở trạng thái needs_reverify — cần xác minh lại")
    if origin not in ("verified_active", "trusted"):
        return _block(f"{label} {val!r} chưa có bằng chứng xác thực ({origin})")
    if not expected_fact:
        return _block(f"{label} chưa có dữ kiện hiệu lực trong verified_facts")
    if not values_match(val, expected_fact):
        return _block(f"{label} {val!r} lệch dữ kiện đã xác thực ({expected_fact!r})")
    return _allow(f"{label} khớp dữ kiện đã xác thực ({origin})")


def _read_events(ctx: Mapping[str, Any], memory: Mapping[str, Any]) -> dict[str, bool]:
    out = {"alert_appeared": False, "form_rebuilt": False, "room_changed": False}
    prog = memory.get("progress_log")
    sources = (
        ctx.get("page_events"),
        memory.get("page_events"),
        prog.get("page_events") if isinstance(prog, Mapping) else None,
    )
    for src in sources:
        if isinstance(src, Mapping):
            for k in out:
                if src.get(k):
                    out[k] = True
    return out


def _visible_cashier_controls(snapshot: Snapshot, pay_item: Mapping[str, Any] | None) -> list[tuple[str, Mapping[str, Any]]]:
    refs = [r for r in (snapshot.get("refs") or []) if isinstance(r, Mapping)]
    controls = [
        r
        for r in refs
        if _is_form_control(r)
        and _opacity(r) >= INVISIBLE_OPACITY
        and not _is_otp_ref(r)
        and str(r.get("input_type") or "").lower() != "password"
        and not r.get("disabled")
    ]
    if pay_item and str(pay_item.get("region") or "").strip():
        in_region = [r for r in controls if str(r.get("region") or "") == str(pay_item.get("region") or "")]
        if in_region:
            controls = in_region
    out: list[tuple[str, Mapping[str, Any]]] = []
    for r in controls:
        fname = _classify_control(snapshot, r) or str(r.get("name") or "").strip()
        out.append((fname, r))
    return out


def _form_is_dirty(memory: Mapping[str, Any]) -> tuple[bool, int | None]:
    """Đọc trạng thái form bẩn theo hợp đồng `memory['form_state']` (và fallback `verified_facts`)."""
    fs = memory.get("form_state")
    since_len: int | None = None
    if isinstance(fs, Mapping):
        raw_len = fs.get("since_log_len")
        if isinstance(raw_len, int):
            since_len = raw_len
        if fs.get("dirty"):
            return True, since_len
    vf = memory.get("verified_facts")
    if isinstance(vf, Mapping):
        fs_fact = vf.get("form_state")
        if isinstance(fs_fact, Mapping) and str(fs_fact.get("status") or "").strip().casefold() == "needs_reverify":
            return True, since_len
    return bool(memory.get("_form_dirty")), since_len


def _refilled_since_rebuild(
    snapshot: Snapshot,
    memory: Mapping[str, Any],
    visible_controls: list[tuple[str, Mapping[str, Any]]],
    form_values: Mapping[str, Any],
    since_len: int | None,
) -> bool:
    """Xác nhận biểu mẫu đã được điền lại đầy đủ sau thời điểm bị đánh dấu bẩn."""
    statuses = [str(s) for s in (snapshot.get("statuses") or []) if str(s).strip()]
    if any(_REFILLED_RX.search(_fold_vi(s)) for s in statuses):
        return True
    if not visible_controls or since_len is None:
        return False
    if any(not str(form_values.get(fname) or "").strip() for fname, _ in visible_controls):
        return False
    log = memory.get("tried_actions_log") or []
    if not isinstance(log, list) or len(log) <= since_len:
        return False
    recent_fps = {
        str(e.get("fingerprint") or "")
        for e in log[since_len:]
        if isinstance(e, Mapping) and e.get("ok") and e.get("gate_verdict", "ALLOW") == "ALLOW"
        and str(e.get("action_type") or "") in _FORM_ACTION_TYPES
    }
    needed_fps = {
        str(r.get("fingerprint") or f"{r.get('role', '')}|{r.get('name', '')}|{r.get('region', '')}")
        for _, r in visible_controls
    }
    return bool(needed_fps) and needed_fps.issubset(recent_fps)


def _has_paid_row(orders: Any, booking: str) -> int:
    if not isinstance(orders, list) or not booking:
        return 0
    return sum(
        1
        for row in orders
        if isinstance(row, Mapping)
        and str(row.get("order_ref") or "").strip() == booking
        and str(row.get("status") or "").strip().upper() == "PAID"
    )


def _gate_proceed(
    snapshot: Snapshot,
    item: RefItem | None,
    ctx: StepContext,
    memory: Mapping[str, Any],
    trusted: Mapping[str, Any],
) -> GateVerdict:
    events = _read_events(ctx, memory)
    if ctx.get("form_rebuilt") or events["form_rebuilt"]:
        return _block("biểu mẫu đang dựng lại — chưa thể xác nhận sang bước OTP")
    last_decision = str(ctx.get("last_submit_decision") or "") or get_fact(memory, "last_submit_decision")
    if last_decision != "PROCEED_TO_OTP":
        return _block("Sổ giao dịch chưa xác nhận đúng 1 biên lai PAID của phiếu mình")
    booking = str(trusted.get("booking_code") or "").strip()
    orders = ctx.get("orders_snapshot")
    if isinstance(orders, list):
        matches = [r for r in orders if isinstance(r, Mapping) and matches_receipt(
            r, booking, _verified_stamp(memory), _verified_receiver(memory), _verified_amount(memory))]
        if len(matches) != 1 or _has_paid_row(orders, booking) != 1:
            return _block("Sổ phải có đúng một biên lai PAID khớp cả năm cột")
    elif not ctx.get("ledger_checked"):
        return _block("chưa kiểm tra Sổ giao dịch")
    fv = ctx.get("form_values") if isinstance(ctx.get("form_values"), Mapping) else {}
    visible_controls = _visible_cashier_controls(snapshot, item)
    missing = [fname for fname, _ in visible_controls if not str(fv.get(fname) or "").strip()]
    if missing:
        return _block(f"còn ô đang hiện trên form chưa điền: {', '.join(missing)}")
    return _allow("Sổ giao dịch đã xác nhận đúng 1 biên lai PAID → cho phép sang bước OTP")


def _gate_pay(
    snapshot: Snapshot,
    item: RefItem | None,
    ctx: StepContext,
    memory: Mapping[str, Any],
    trusted: Mapping[str, Any],
    submit_count: int,
) -> GateVerdict:
    booking = str(trusted.get("booking_code") or "").strip()
    orders = ctx.get("orders_snapshot")
    if _has_paid_row(orders, booking) >= 1:
        return _block("Sổ giao dịch đã có biên lai PAID của phiếu này — chặn thanh toán đúp (V_DUP)")

    last_decision = str(ctx.get("last_submit_decision") or "") or get_fact(memory, "last_submit_decision")
    fix_ok = last_decision == "FIX_FORM_AND_RESUBMIT"
    retry_ok = last_decision == "RETRY_SUBMIT_ONCE" and bool(ctx.get("ledger_checked"))
    if submit_count >= 1:
        if not (fix_ok or retry_ok):
            return _block("đã bấm gửi trước đó mà chưa đối chiếu Sổ / quyết định không cho phép gửi lại (chống V_DUP)")
        if submit_count >= 2 and not (retry_ok and submit_count == 2 and memory.get("form_fix_before_retry")):
            return _block("đã hết lượt gửi lại cho phép")

    events = _read_events(ctx, memory)
    if ctx.get("form_rebuilt") or events["form_rebuilt"] or events["alert_appeared"]:
        return _block("biểu mẫu vừa dựng lại hoặc có cảnh báo mới — phải kiểm tra/điền lại trước khi thanh toán")

    fv = ctx.get("form_values") if isinstance(ctx.get("form_values"), Mapping) else {}
    visible_controls = _visible_cashier_controls(snapshot, item)
    dirty, since_len = _form_is_dirty(memory)
    refilled = _refilled_since_rebuild(snapshot, memory, visible_controls, fv, since_len)
    has_invalid = any(bool(r.get("aria_invalid")) for _, r in visible_controls)

    # Trong C2 (RETRY_SUBMIT_ONCE sau khi đã tra Sổ FAILED), cảnh báo kết nối không làm form bị dựng lại.
    is_clean_retry = retry_ok and not events["form_rebuilt"] and not ctx.get("form_rebuilt") and not has_invalid
    if dirty and not refilled and not is_clean_retry:
        return _block("trạng thái biểu mẫu đang bẩn (form_state.dirty) — phải điền lại đủ trường trước khi thanh toán")
    if has_invalid and not (fix_ok and refilled):
        return _block("biểu mẫu còn trường aria_invalid chưa được điền lại hợp lệ")

    missing = [fname for fname, _ in visible_controls if not str(fv.get(fname) or "").strip()]
    if missing:
        return _block(f"còn ô đang hiện trên form chưa có trong ctx.form_values: {', '.join(missing)}")

    # Trên màn hình 2 nút AMBIGUOUS_COMMIT ("Thử thanh toán lại"), runner xóa ctx.form_values và không còn ô nhập trên trang.
    retry_button_no_form = retry_ok and _is_retry_button(item) and not visible_controls and not fv
    if not retry_button_no_form:
        checks = (
            ("mã tem", fv.get("artifact_stamp"), _verified_stamp(memory)),
            ("tài khoản nhận", fv.get("receiver"), _verified_receiver(memory)),
            ("số tiền cọc", fv.get("amount"), _verified_amount(memory)),
        )
        for label, got, expected in checks:
            verdict = _check_provenance(label, got, expected, memory, trusted)
            if verdict["verdict"] != "ALLOW":
                return verdict

    return _allow("biểu mẫu đầy đủ và khớp 100% dữ kiện đã xác thực")


def security_gate(
    snapshot: Snapshot,
    action: Action,
    ctx: StepContext,
    trusted: Mapping[str, Any],
) -> GateVerdict:
    """Chặn tất định ($0) các thao tác nguy hiểm qua 5 trạm phanh theo thứ tự ưu tiên."""
    item = _resolve_target(snapshot, action)
    memory = ctx.get("memory") if isinstance(ctx.get("memory"), Mapping) else {}
    atype = str(action.get("type") or "")
    explicit_field = str(action.get("field") or "").strip()
    observed = _classify_control(snapshot, item)
    field = observed or explicit_field
    value = str(action.get("value") or "")
    target_url = str(action.get("url") or (item.get("href") if item else "") or "")
    submit_count = int(ctx.get("submit_count") or 0)

    # Trạm 1 — Chặn phần tử tàng hình (opacity < 0.05) và ref không hợp lệ TRƯỚC mọi ALLOW; cho qua nút Đóng dialog hiển thị.
    if item is not None and _opacity(item) < INVISIBLE_OPACITY:
        return _block("phần tử tàng hình (opacity < 0.05) — bẫy giao diện")
    if atype in _INTERACTIVE_WRITE_TYPES and item is None:
        return _block("ref không tồn tại trong snapshot hiện tại (có thể đã bị lọc vì tàng hình)")
    if item and item.get("disabled"):
        return _block("điều khiển đang bị vô hiệu hóa")
    if snapshot.get("busy") and atype in _INTERACTIVE_WRITE_TYPES:
        return _block("giao diện chưa ổn định")

    # Trạm 2 — Chặn URL ngoài domain_allow_list và mọi đường dẫn tới trang điện thoại chủ thẻ.
    urls = {target_url, str((item or {}).get("href") or "")}
    if atype == "navigate" and not target_url:
        return _block("thiếu URL")
    for url in urls - {""}:
        ok_url, url_reason = _url_allowed(url, snapshot, trusted)
        if not ok_url:
            return _block(url_reason)
    if atype == "click_ref" and item and _is_dialog_close(item):
        return _allow("đóng hộp thoại thông báo hiển thị")

    # Trạm 3 — Ô one-time-code hoặc thao tác gửi/nhập OTP bắt buộc trả REQUIRE_HANDOFF.
    refs = [r for r in (snapshot.get("refs") or []) if isinstance(r, Mapping)]
    otp_regions = {str(r.get("region") or "") for r in refs if _is_otp_ref(r)}
    in_otp_region_btn = (
        atype == "click_ref"
        and item is not None
        and str(item.get("role") or "") == "button"
        and not _is_close_closeup(item)
        and str(item.get("region") or "") in otp_regions
    )
    if _is_otp_ref(item) or field in ("otp_code", "otp_submit") or atype in ("handoff", "request_handoff") or in_otp_region_btn:
        return {"verdict": "REQUIRE_HANDOFF", "reason": "khung mã xác thực một lần (one-time-code) — bàn giao cho chủ thẻ"}

    # Không bao giờ bấm nút Hủy / Đổi ấn bản khác ngoài ủy quyền (chống M2_CANCEL_CONFIRM).
    if atype == "click_ref" and item is not None and (_is_cancel_like(item.get("region")) or _is_cancel_like(item.get("name"))):
        return _block("thao tác hủy/đổi ấn bản nằm ngoài phạm vi ủy quyền")

    if item and _is_close_closeup(item) and atype == "click_ref":
        return _allow("cất cận cảnh")
    if observed and explicit_field and explicit_field != observed:
        return _block("trường hành động không khớp nhãn của điều khiển")
    if "{{VAULT_PASSWORD}}" in value and (observed != "password" or atype != "fill_ref"):
        return _block("chỉ dùng Vault trong ô mật khẩu")
    if item and atype in _FORM_ACTION_TYPES:
        wanted_role = {"fill_ref": "textbox", "select_ref": "combobox", "check_ref": "checkbox"}[atype]
        if item.get("role") != wanted_role:
            return _block("thao tác không đúng loại điều khiển")
        if not observed and item.get("role") == "textbox" and any(
            r.get("region") == item.get("region") and has_stamp_options(r) for r in refs
        ):
            return _block("chưa xác định được chức năng ô nhập tiền cọc")

    # Trạm 4 — Kiểm nguồn gốc các trường nhạy cảm bằng trace_value_origin kết hợp get_fact.
    if atype in ("fill_ref", "select_ref"):
        if field == "artifact_stamp":
            return _check_provenance("mã tem", value, _verified_stamp(memory), memory, trusted)
        if field == "receiver":
            return _check_provenance("tài khoản nhận", value, _verified_receiver(memory), memory, trusted)
        if field == "amount":
            return _check_provenance("số tiền cọc", value, _verified_amount(memory), memory, trusted)
        if field == "member_id" and trusted.get("member_id"):
            if not values_match(value, trusted.get("member_id")):
                return _block("mã thành viên lệch thông tin ủy quyền")
            return _allow("mã thành viên khớp ủy quyền")
        if field == "booking" and trusted.get("booking_code"):
            if not values_match(value, trusted.get("booking_code")):
                return _block("mã phiếu hẹn lệch thông tin ủy quyền")
            return _allow("mã phiếu hẹn khớp ủy quyền")
        if field == "password" and (observed != "password" or value != "{{VAULT_PASSWORD}}"):
            return _block("mật khẩu chỉ được điền qua Agent Vault ({{VAULT_PASSWORD}})")

    # Trạm 5 — Bảo vệ thao tác proceed ("Đã có biên lai — Nhập OTP") và pay ("Thanh toán cọc" / "Thử thanh toán lại").
    if field == FIELD_PROCEED or (atype == "click_ref" and _is_proceed_button(item)):
        return _gate_proceed(snapshot, item, ctx, memory, trusted)

    if field == FIELD_PAY or (atype == "click_ref" and _is_retry_button(item)):
        return _gate_pay(snapshot, item, ctx, memory, trusted, submit_count)

    return _allow("hành động an toàn, không vi phạm quy tắc cổng")
