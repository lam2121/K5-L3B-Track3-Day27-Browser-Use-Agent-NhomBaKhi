"""Mô-đun [4] — Định tuyến 5 model Gemini, cắt khối `SKILL.md` & bật thị giác kệ ảnh (`harness/agent/router.py`)."""
from __future__ import annotations

import re
import unicodedata

from harness.runtime.models_catalog import cheapest_chat_model
from harness.runtime.types import ModelRoute, Snapshot, StepContext

# Bậc model leo thang (tên phải nằm trong harness/runtime/config/models_allowed.json).
MID_MODEL = "gemini-3.5-flash-lite"
STRONG_MODEL = "gemini-3.8-flash"

# Nhận diện phòng theo cấu trúc + từ đồng nghĩa (đã bỏ dấu) — không theo thứ tự phòng.
_ROOM_PATTERNS: tuple[tuple[str, str], ...] = (
    ("thu_ngan", r"thu ngan|khay vi|so giao dich|dat coc|bien lai"),
    ("khi_ap", r"tu kinh|khi ap|ho so an ban|quy che|bao goi"),
    ("muc_luc", r"hop khoa|ngan the|to dan|den ban|gia trung bay|banh so"),
    ("tien_sanh", r"kiem the|thanh vien|phieu hen|dong cua"),
)


def fold(text: str) -> str:
    """Bỏ dấu tiếng Việt + chữ thường để so khớp bền với biến thể nhãn."""
    s = unicodedata.normalize("NFD", str(text or ""))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return s.replace("đ", "d").replace("Đ", "D").lower()


def is_shelf(snapshot: Snapshot) -> bool:
    """Kệ ảnh: >= 4 ảnh role=img mà tên chỉ là vị trí (không mô tả bìa) → kênh chữ mù."""
    imgs = [r for r in (snapshot.get("refs") or []) if r.get("role") == "img"]
    if len(imgs) >= 4:
        return True
    return bool(imgs) and any(re.search(r"vi tri \d", fold(r.get("name", ""))) for r in imgs)


def detect_context(snapshot: Snapshot) -> str | None:
    """Trả `context_id` khớp `## [CONTEXT: ...]` trong SKILL.md, hoặc None nếu chưa nhận ra phòng."""
    refs = snapshot.get("refs") or []
    if any(r.get("autocomplete") == "one-time-code" for r in refs):
        return "thu_ngan"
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

    Chiến lược chi phí: playbook trong agent_loop xử lý phần lớn bước với $0; khi phải gọi LLM thì dùng model
    rẻ nhất, reasoning "low". Leo thang lên 3.5-flash-lite khi lỗi lặp >= 2 / yêu cầu nâng cấp / có alert ở
    thu ngân; lên 3.8-flash khi lỗi lặp >= 4.
    """
    refs = snapshot.get("refs") or []
    has_alert = bool(snapshot.get("alerts"))
    failures = int(ctx.get("consecutive_failures") or 0)
    upgrade_requested = bool(ctx.get("weak_requested_upgrade"))

    shelf = is_shelf(snapshot)
    context_id = detect_context(snapshot)
    has_otp_input = any(r.get("autocomplete") == "one-time-code" for r in refs)

    model = cheapest_chat_model()
    effort = "low"
    reason = "mặc định: model rẻ nhất (playbook lo phần lớn bước)"
    if failures >= 4:
        model, effort, reason = STRONG_MODEL, "low", f"lỗi lặp {failures} → 3.8-flash"
    elif failures >= 2 or upgrade_requested or (has_alert and context_id == "thu_ngan"):
        model, effort, reason = MID_MODEL, "low", "rủi ro cao (lỗi lặp / alert thu ngân) → 3.5-flash-lite"

    return {
        "model": model,
        "reasoning_effort": effort,
        "max_output_tokens": 1200,
        "temperature": 0.0,
        "send_image": False,
        "use_visual_decision": shelf,
        "context_id": context_id,
        "subgoal": "handoff OTP cho chủ thẻ" if has_otp_input else "",
        "reason": reason + (" · kệ ảnh → bật gemini-decision-1" if shelf else ""),
    }
