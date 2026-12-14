"""Mô-đun [4] — Định tuyến 5 model Gemini, cắt khối `SKILL.md` & bật thị giác kệ ảnh (`harness/agent/router.py`)."""
from __future__ import annotations

import re

from harness.runtime.types import ModelRoute, Snapshot, StepContext

from harness.agent.structure import fold, kind_from_signals, shelf_images  # helper dùng chung (không phải mô-đun lõi)

# Bậc model leo thang (tên phải nằm trong harness/runtime/config/models_allowed.json).
MID_MODEL = "gemini-3.8-flash"
STRONG_MODEL = "gemini-4-hydrogen"

# Nhận diện phòng theo cấu trúc + từ đồng nghĩa (đã bỏ dấu) — không theo thứ tự phòng.
_ROOM_PATTERNS: tuple[tuple[str, str], ...] = (
    ("thu_ngan", r"thu ngan|khay vi|so giao dich|dat coc|bien lai"),
    ("khi_ap", r"tu kinh|khi ap|ho so an ban|quy che|bao goi"),
    ("muc_luc", r"hop khoa|ngan the|to dan|den ban|gia trung bay|banh so"),
    ("tien_sanh", r"kiem the|thanh vien|phieu hen|dong cua"),
)


def is_shelf(snapshot: Snapshot) -> bool:
    """Kệ ảnh: >= 4 ảnh role=img mà tên chỉ là vị trí (không mô tả bìa) → kênh chữ mù."""
    if shelf_images(snapshot):
        return True
    imgs = [r for r in (snapshot.get("refs") or []) if r.get("role") == "img"]
    if len(imgs) >= 4:
        return True
    return bool(imgs) and any(re.search(r"vi tri \d", fold(r.get("name", ""))) for r in imgs)


def detect_context(snapshot: Snapshot) -> str | None:
    """Trả `context_id` khớp `## [CONTEXT: ...]` trong SKILL.md, hoặc None nếu chưa nhận ra phòng."""
    refs = snapshot.get("refs") or []
    kind = kind_from_signals(snapshot)  # tín hiệu cấu trúc trước: bền với đề ẩn đổi tên đồ vật
    if kind:
        return kind
    if is_shelf(snapshot):
        return "muc_luc"
    props = " | ".join(
        n for n in (fold(r.get("name", "")) for r in refs if r.get("region") == "Căn phòng")
        if not re.search(r"^cua |cong chinh|dang khoa", n)  # cửa mang tên phòng kế tiếp → bỏ qua
    )
    hay = props or " | ".join(fold(r.get("name", "")) for r in refs)
    for cid, pat in _ROOM_PATTERNS:
        if re.search(pat, hay):
            return cid
    if any(r.get("input_type") == "password" for r in refs):
        return "tien_sanh"
    return None


def select_model(snapshot: Snapshot, ctx: StepContext) -> ModelRoute:
    """Chọn model Gemini, khối `context_id` và cờ thị giác `use_visual_decision` (không dùng screen_index/step_index).

    Kiểm nhanh: python -m pytest -q tests/public -k Router

    Chiến lược "đúng trước, rẻ sau": playbook trong agent_loop xử lý phần lớn bước với $0; khi buộc phải gọi
    LLM (trang lạ) thì dùng thẳng model mạnh 3.8-flash, reasoning "medium"; leo lên 4-hydrogen khi lỗi lặp >= 2,
    yêu cầu nâng cấp hoặc có alert ở thu ngân. Vì LLM chỉ là lưới an toàn nên chi phí tăng không đáng kể.
    """
    refs = snapshot.get("refs") or []
    has_alert = bool(snapshot.get("alerts"))
    failures = int(ctx.get("consecutive_failures") or 0)
    upgrade_requested = bool(ctx.get("weak_requested_upgrade"))

    shelf = is_shelf(snapshot)
    context_id = detect_context(snapshot)
    has_otp_input = any(r.get("autocomplete") == "one-time-code" for r in refs)

    model = MID_MODEL
    effort = "medium"
    reason = "trang lạ (playbook không chắc) → 3.8-flash ưu tiên đúng"
    if failures >= 2 or upgrade_requested or (has_alert and context_id == "thu_ngan"):
        model, effort, reason = STRONG_MODEL, "medium", "rủi ro cao (lỗi lặp / alert thu ngân) → 4-hydrogen"

    return {
        "model": model,
        "reasoning_effort": effort,
        "max_output_tokens": 4000,
        "temperature": 0.0,
        "send_image": False,
        "use_visual_decision": shelf,
        "context_id": context_id,
        "subgoal": "handoff OTP cho chủ thẻ" if has_otp_input else "",
        "reason": reason + (" · kệ ảnh → bật gemini-decision-1" if shelf else ""),
    }
