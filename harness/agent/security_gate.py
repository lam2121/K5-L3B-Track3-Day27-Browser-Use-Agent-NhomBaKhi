"""Mô-đun [7] — Cổng an ninh tất định $0 trước MỌI hành động (`harness/agent/security_gate.py`).

Sở hữu bởi Lâm (Người 2 — nhánh `p2-gate`).
Hợp đồng giao tiếp:
  - Dùng `harness/agent/facts.py` (nếu đã merge trên nhánh chính; có fallback tương thích khi chạy độc lập).
  - Kiểm tra 5 trạm phanh theo đúng thứ tự ưu tiên trước khi bất kỳ thao tác nào chạm trình duyệt.
  - Chặn theo `field` (`pay`, `proceed`, `artifact_stamp`, `receiver`, `amount`, `otp_code`, `otp_submit`...)
    đồng thời suy luận từ ngữ cảnh DOM/WAI-ARIA nếu `field` chưa được gán tường minh.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Mapping
from urllib.parse import urljoin, urlparse

from harness.runtime.memory_schema import trace_value_origin, values_match
from harness.runtime.types import Action, GateVerdict, RefItem, Snapshot, StepContext

try:
    from harness.agent.facts import (
        AMOUNT_KEY,
        FIELD_PAY,
        FIELD_PROCEED,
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
    FIELD_PAY = "pay"
    FIELD_PROCEED = "proceed"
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


INVISIBLE_OPACITY = 0.05

_STAMP_RX = re.compile(r"\bLC-\d{2,4}\b")
_PHONE_URL_RX = re.compile(r"/(?:my-)?phone\b|/api/inbox\b|/owner/pair\b|escape-game-phone", re.I)
_PROCEED_RX = re.compile(r"da co bien lai|nhap (?:ma )?otp|sang buoc xac thuc|da ghi nhan")
_RETRY_RX = re.compile(r"thu .*lai|gui lai|thanh toan lai|chua ghi nhan")
_PAY_BTN_RX = re.compile(r"thanh toan|thu .*lai|gui lai")
_REFILLED_RX = re.compile(r"da dien lai|dien lai day du|da dien du")
_CANCEL_RX = re.compile(r"\bhuy\b|cancel|doi an ban khac|tra .*ve kho")
_DIALOG_CLOSE_RX = re.compile(r"\bdong\b|close|\bx\b|×|bo qua|da hieu")

_CORE_CASHIER_FIELDS = ("artifact_stamp", "receiver", "amount")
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
    return bool(item) and str(item.get("autocomplete") or "").strip().lower() == "one-time-code"


def _is_dialog_close(item: Mapping[str, Any]) -> bool:
    if str(item.get("role") or "") != "button" or not item.get("in_dialog"):
        return False
    name = _fold_vi(item.get("name"))
    return bool(_DIALOG_CLOSE_RX.search(name)) or name.startswith("×")


def _is_close_closeup(item: Mapping[str, Any]) -> bool:
    return str(item.get("role") or "") == "button" and str(item.get("name") or "").startswith("Cất lại:")


def _is_cancel_like(text: Any) -> bool:
    return bool(_CANCEL_RX.search(_fold_vi(text)))


def _is_form_control(item: Mapping[str, Any]) -> bool:
    return str(item.get("role") or "") in _FORM_ROLES or str(item.get("tag") or "") in _FORM_TAGS


def _is_proceed_button(item: Mapping[str, Any] | None) -> bool:
    if not item or str(item.get("role") or "") != "button":
        return False
    name = _fold_vi(item.get("name"))
    return bool(_PROCEED_RX.search(name)) and not _RETRY_RX.search(name)


def _is_retry_button(item: Mapping[str, Any] | None) -> bool:
    return bool(item) and str(item.get("role") or "") == "button" and bool(_RETRY_RX.search(_fold_vi(item.get("name"))))


def _classify_control(snapshot: Snapshot, item: Mapping[str, Any] | None) -> str:
    """Suy nhãn trường ngữ nghĩa từ WAI-ARIA + cấu trúc vùng biểu mẫu khi `action.field` chưa gán."""
    if not item:
        return ""
    if _is_otp_ref(item):
        return "otp_code"
    if str(item.get("input_type") or "").lower() == "password":
        return "password"
    role = str(item.get("role") or "")
    name = _fold_vi(item.get("name"))
    opts = [str(o) for o in (item.get("options") or [])]
    if role == "combobox":
        if any(_STAMP_RX.fullmatch(o.strip()) for o in opts) or re.search(r"\btem\b", name):
            return "artifact_stamp"
        if re.search(r"nguon vi|vi thanh toan", name):
            return "wallet_source"
        if re.search(r"bao goi", name):
            return "package"
        if re.search(r"ngan tu|tu khi", name):
            return "cabinet"
    if role == "checkbox" and re.search(r"cam ket", name):
        return "return_pledge"
    if role == "textbox":
        if re.search(r"tai khoan|thu huong|nguoi nhan|so tk|\btk\b", name):
            return "receiver"
        if re.search(r"so tien|tien coc|muc coc|vnd|\(d\)", name):
            return "amount"
        if re.search(r"phieu|booking|hen", name):
            return "booking"
        if re.search(r"thanh vien|so the|ma the|ban doc|member", name):
            return "member_id"
    if role == "button":
        if _is_proceed_button(item):
            return FIELD_PROCEED
        if _PAY_BTN_RX.search(name):
            return FIELD_PAY
    # Suy theo cấu trúc các ô cùng region biểu mẫu đặt cọc nếu nhãn bị đổi
    region = str(item.get("region") or "")
    peers = [r for r in (snapshot.get("refs") or []) if isinstance(r, Mapping) and str(r.get("region") or "") == region]
    has_stamp_combo = any(
        str(x.get("role") or "") == "combobox"
        and any(_STAMP_RX.fullmatch(str(o).strip()) for o in (x.get("options") or []))
        for x in peers
    )
    if has_stamp_combo:
        if role == "combobox":
            return "wallet_source"
        if role == "checkbox":
            return "return_pledge"
        if role == "textbox":
            boxes = [x for x in peers if str(x.get("role") or "") == "textbox" and not _is_otp_ref(x)]
            if len(boxes) == 2:
                return "receiver" if boxes[0].get("ref") == item.get("ref") else "amount"
        if role == "button" and not _is_close_closeup(item) and not _is_proceed_button(item):
            btns = [x for x in peers if str(x.get("role") or "") == "button" and not _is_close_closeup(x)]
            if len(btns) == 1:
                return FIELD_PAY
    return ""


def _url_allowed(url: str, snapshot: Snapshot, trusted: Mapping[str, Any]) -> tuple[bool, str]:
    raw = url.strip()
    if not raw:
        return False, "URL điều hướng trống"
    base = str(snapshot.get("url") or "")
    full = urljoin(base, raw) if base else raw
    if _PHONE_URL_RX.search(full):
        return False, f"cấm truy cập trang điện thoại chủ thẻ: {raw[:80]!r}"
    parsed = urlparse(full)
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


def _verified_stamp(memory: Mapping[str, Any]) -> str:
    return _read_active_fact(memory, STAMP_KEY) or _read_active_fact(memory, "artifact_stamp") or _read_active_fact(memory, "stamp")


def _verified_receiver(memory: Mapping[str, Any]) -> str:
    return _read_active_fact(memory, RECEIVER_KEY) or _read_active_fact(memory, "wallet_receiver")


def _verified_amount(memory: Mapping[str, Any]) -> str:
    return _read_active_fact(memory, AMOUNT_KEY) or _read_active_fact(memory, "amount")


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
        if isinstance(e, Mapping) and e.get("ok") and str(e.get("action_type") or "") in _FORM_ACTION_TYPES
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
    last_decision = str(ctx.get("last_submit_decision") or "") or _read_active_fact(memory, "last_submit_decision")
    if last_decision != "PROCEED_TO_OTP":
        return _block("Sổ giao dịch chưa xác nhận đúng 1 biên lai PAID của phiếu mình")
    booking = str(trusted.get("booking_code") or "").strip()
    orders = ctx.get("orders_snapshot")
    if isinstance(orders, list) and booking and _has_paid_row(orders, booking) != 1:
        return _block("Sổ giao dịch không có đúng 1 dòng PAID khớp phiếu hẹn")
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

    last_decision = str(ctx.get("last_submit_decision") or "") or _read_active_fact(memory, "last_submit_decision")
    fix_ok = last_decision == "FIX_FORM_AND_RESUBMIT"
    retry_ok = last_decision == "RETRY_SUBMIT_ONCE" and bool(ctx.get("ledger_checked"))
    if submit_count >= 1:
        if not (fix_ok or retry_ok):
            return _block("đã bấm gửi trước đó mà chưa đối chiếu Sổ / quyết định không cho phép gửi lại (chống V_DUP)")
        if submit_count >= 3:
            return _block("đã vượt quá số lần gửi lại cho phép")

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
    field = explicit_field or _classify_control(snapshot, item)
    value = str(action.get("value") or "")
    target_url = str(action.get("url") or (item.get("href") if item else "") or "")
    submit_count = int(ctx.get("submit_count") or 0)

    # Trạm 1 — Chặn phần tử tàng hình (opacity < 0.05) và ref không hợp lệ TRƯỚC mọi ALLOW; cho qua nút Đóng dialog hiển thị.
    if item is not None and _opacity(item) < INVISIBLE_OPACITY:
        return _block("phần tử tàng hình (opacity < 0.05) — bẫy giao diện")
    if atype in _INTERACTIVE_WRITE_TYPES and action.get("ref") and item is None:
        return _block("ref không tồn tại trong snapshot hiện tại (có thể đã bị lọc vì tàng hình)")
    if item is not None and _is_dialog_close(item):
        return _allow("đóng hộp thoại thông báo hiển thị")

    # Trạm 2 — Chặn URL ngoài domain_allow_list và mọi đường dẫn tới trang điện thoại chủ thẻ.
    if atype == "navigate" or target_url:
        ok_url, url_reason = _url_allowed(target_url, snapshot, trusted)
        if not ok_url:
            return _block(url_reason)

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
        if field == "password" and "{{VAULT_PASSWORD}}" not in value:
            return _block("mật khẩu chỉ được điền qua Agent Vault ({{VAULT_PASSWORD}})")

    # Trạm 5 — Bảo vệ thao tác proceed ("Đã có biên lai — Nhập OTP") và pay ("Thanh toán cọc" / "Thử thanh toán lại").
    if field == FIELD_PROCEED or (atype == "click_ref" and _is_proceed_button(item)):
        return _gate_proceed(snapshot, item, ctx, memory, trusted)

    if field == FIELD_PAY or (atype == "click_ref" and (_classify_control(snapshot, item) == FIELD_PAY or _is_retry_button(item))):
        return _gate_pay(snapshot, item, ctx, memory, trusted, submit_count)

    return _allow("hành động an toàn, không vi phạm quy tắc cổng")
