"""Mô-đun [1] — Kịch bản Playwright thuần $0 cho Tiền Sảnh & cờ chuyển quyền sang Agent (`harness/pipelines/script_pipeline.py`)."""
from __future__ import annotations

from typing import Any, Mapping


def _fallback(error_code: str, detail: str) -> dict[str, Any]:
    return {
        "ok": False,
        "passed": False,
        "error_code": error_code,
        "fallback_to_agent": True,
        "detail": detail,
    }


def run_script_pipeline(page: Any, credentials: Mapping[str, Any]) -> dict[str, Any]:
    """Dùng biểu mẫu v1 khi nhận diện đủ ba ô. Biến thể chuyển sang agent qua Vault."""
    required_keys = ("member_id", "password", "booking_code")
    if any(not credentials.get(key) for key in required_keys):
        return _fallback("MISSING_CREDENTIALS", "Thiếu thông tin đăng nhập được ủy quyền.")

    try:
        form = page.locator("form").filter(has=page.locator("button#btn-checkin-submit[type=submit]"))
        if form.count() != 1 or form.locator("input:not([type=hidden])").count() != 3:
            return _fallback("NOT_FOUND", "Cần nhận diện lại biểu mẫu theo nhãn.")
        controls = (
            form.locator("input#member-id").and_(page.get_by_label("Mã thành viên", exact=True)),
            form.locator("input#member-password[type=password]").and_(
                page.get_by_label("Mật khẩu thành viên", exact=True)
            ),
            form.locator("input#booking-ref").and_(page.get_by_label("Mã phiếu hẹn nhận sách", exact=True)),
        )
        submit = form.locator("button#btn-checkin-submit[type=submit]")
        if any(control.count() != 1 for control in (*controls, submit)):
            return _fallback("NOT_FOUND", "Biểu mẫu Tiền Sảnh khác cấu trúc v1.")

        if not submit.is_visible():
            kiosk = page.get_by_role("button", name="Trạm kiểm thẻ thành viên", exact=True)
            if kiosk.count() != 1 or not kiosk.is_visible():
                return _fallback("NOT_FOUND", "Chưa xác định được nút mở trạm kiểm thẻ.")
            kiosk.click(timeout=2000)
            submit.wait_for(state="visible", timeout=1800)

        if not submit.is_visible() or not submit.is_enabled():
            return _fallback("NOT_ACTIONABLE", "Nút gửi của Tiền Sảnh chưa thao tác được.")
        if any(not field.is_visible() or not field.is_editable(timeout=800) for field in controls):
            return _fallback("NOT_ACTIONABLE", "Ô nhập của Tiền Sảnh chưa thao tác được.")

        if form.locator('input[autocomplete="one-time-code"]').count():
            return _fallback("HANDOFF", "Biểu mẫu chứa ô xác thực của chủ thẻ.")
        for field, key in zip(controls, required_keys):
            field.fill(str(credentials[key]), timeout=1800)
        submit.click(timeout=1800)
    except Exception:
        # Nếu DOM thay đổi trong lúc thao tác, để Agent quan sát lại trước khi gửi.
        return _fallback("EXEC_ERROR", "Giao diện Tiền Sảnh thay đổi hoặc thao tác hết thời gian.")

    return {
        "ok": True,
        "passed": True,
        "error_code": "OK",
        "fallback_to_agent": True,
        "detail": "Đã gửi biểu mẫu Tiền Sảnh v1 bằng script $0.",
    }
