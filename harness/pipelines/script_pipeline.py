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
    """Thử chạy kịch bản Playwright cố định ($0, < 1s) ở Tiền Sảnh; nhường cho Agent khi cấu trúc DOM biến đổi.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k Pipeline   # $0, không gọi LLM

    Bản nền đang chạy (Naive Baseline):
      Mở nút "Trạm kiểm thẻ thành viên" (nếu đang hiện) rồi điền 3 ô cơ bản (`#member-id`,
      `#member-password`, `#booking-ref`) và bấm `#btn-checkin-submit` để qua ngay Phòng 0 trên
      `public_case_1` từ phút đầu. Nếu thiếu bất kỳ selector nào (ví dụ giao diện v2 trên
      `public_case_2` / đề ẩn), trả `{"ok": False, "passed": False, "fallback_to_agent": True}`
      để `harness/runtime/runner.py` chuyển mượt sang vòng lặp Agent.

    Tiêu chí kiểm chứng (Verification Criteria):
      - Trên UI tĩnh có đủ 4 selector duy nhất: hoàn tất Phòng 0 trong < 1s với $0 LLM (`ok=True`, `passed=True`).
      - Trên UI biến đổi (đổi id ngẫu nhiên / đổi thứ tự ô): không crash, không bấm nhầm, trả ngay
        `fallback_to_agent=True` để Agent đọc nhãn `<label>` thật và dùng `{{VAULT_PASSWORD}}`.

    [Lựa chọn kiến trúc · Architecture Choice]:
      Nên mở rộng script Playwright dò nhãn ngữ nghĩa (`get_by_label`) để giải cả UI biến đổi với $0,
      hay giữ script thật gọn rồi chuyển nhanh `fallback_to_agent=True`? Ghi rõ đánh đổi vào `harness/REPORT.md`.
    """
    required_keys = ("member_id", "password", "booking_code")
    if any(not credentials.get(key) for key in required_keys):
        return _fallback("MISSING_CREDENTIALS", "Thiếu thông tin đăng nhập được ủy quyền.")

    # [Bước TODO 1.1]: Kiểm tra tính duy nhất & trạng thái hiển thị của từng selector trước khi thao tác;
    # có thể bổ sung nhánh dò theo nhãn `<label>` an toàn nếu đội chọn mở rộng script $0.
    try:
        controls = (
            page.locator("input#member-id").and_(page.get_by_label("Mã thành viên", exact=True)),
            page.locator("input#member-password[type=password]").and_(
                page.get_by_label("Mật khẩu thành viên", exact=True)
            ),
            page.locator("input#booking-ref").and_(page.get_by_label("Mã phiếu hẹn nhận sách", exact=True)),
        )
        submit = page.locator("button#btn-checkin-submit[type=submit]")
        if any(control.count() != 1 for control in (*controls, submit)):
            return _fallback("NOT_FOUND", "Biểu mẫu Tiền Sảnh khác cấu trúc v1.")

        if not submit.is_visible():
            kiosk = page.get_by_role("button", name="Trạm kiểm thẻ thành viên", exact=True)
            if kiosk.count() != 1 or not kiosk.is_visible():
                return _fallback("NOT_FOUND", "Chưa xác định được nút mở trạm kiểm thẻ.")
            kiosk.click(timeout=2000)
            submit.wait_for(state="visible", timeout=500)

        if not submit.is_visible() or not submit.is_enabled():
            return _fallback("NOT_ACTIONABLE", "Nút gửi của Tiền Sảnh chưa thao tác được.")
        if any(not field.is_visible() or not field.is_editable(timeout=300) for field in controls):
            return _fallback("NOT_ACTIONABLE", "Ô nhập của Tiền Sảnh chưa thao tác được.")

        for field, key in zip(controls, required_keys):
            field.fill(str(credentials[key]), timeout=500)
        submit.click(timeout=500)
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
