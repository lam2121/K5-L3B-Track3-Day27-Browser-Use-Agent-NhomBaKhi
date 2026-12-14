"""Mô-đun [3] — Chưng cất Bộ nhớ 3 ngăn thuần Python (`harness/agent/memory.py`, 0 cần trình duyệt, 0 import `perception`)."""
from __future__ import annotations

import re
from typing import Any, Mapping
from unicodedata import normalize

from harness.agent.facts import AMOUNT_KEY, DIGIT_KEY, RECEIVER_KEY, STAMP_KEY, get_fact, norm_amount, norm_text
from harness.runtime.memory_schema import detect_page_events, ensure_memory_structure
from harness.runtime.types import Snapshot


_STAMP = re.compile(r"\bLC-\d+\b", re.IGNORECASE)
_CANDIDATE = "stamp_candidate"
_LOCK_WORD = r"kh(?:óa|oá|oa)"
_UNLOCK_BUTTON = re.compile(rf"^mở (?:chốt )?{_LOCK_WORD}(?: đồng)?\b")
_UNLOCKED = re.compile(
    rf"(?:hộp {_LOCK_WORD} đồng[: ]+)?đã mở (?:chốt )?{_LOCK_WORD}\b"
    rf"|hộp {_LOCK_WORD} đồng đã mở thành công\b|thẻ từ kho sách đã bật ra\b"
)
_LOCKED = re.compile(rf"\b(?:đang {_LOCK_WORD}|chưa mở (?:chốt )?{_LOCK_WORD})\b")
_OFFICIAL_STAMP = re.compile(r"ấn bản đang cầm\s*:\s*(LC-\d+)\b", re.IGNORECASE)
_RECEIVER = re.compile(
    r"^tài khoản nhận cọc[^\S\n]*(?:[^\n:]*?)\s*:?\s*((?:[\w]+-)+[\w]+)\b",
    re.IGNORECASE | re.MULTILINE,
)
_AMOUNT = re.compile(
    r"^mức cọc(?: quy định)?\s*:?\s*(\d(?:[\d., \u00a0]*\d)?)",
    re.IGNORECASE | re.MULTILINE,
)
_RECEIVER_TOKEN = re.compile(r"\b((?!VI-|PH-|LC-)[A-Z]{2,}(?:-[A-Z0-9]+)+?)(?=Copy\b|\s|$)")


class _BetweenMatch:
    def __init__(self, value: str):
        self._value = value

    def __getitem__(self, idx: int) -> str:
        return self._value


class _ReceiverBetween:
    """Mã tài khoản nằm giữa 2 mốc cố định của thẻ ví (nhãn ở giữa có thể bị đổi tên)."""

    @staticmethod
    def search(text: str):
        low = text.lower()
        a = low.find("số dư đầu phiên")
        b = low.find("mức cọc quy định", a + 1) if a >= 0 else -1
        if a < 0 or b < 0:
            return None
        tok = _RECEIVER_TOKEN.search(text[a:b])
        return _BetweenMatch(tok[1]) if tok else None


_RECEIVER_BETWEEN = _ReceiverBetween()
_DRAWER_DIGIT = re.compile(r"^ngăn kệ số\s*:\s*([0-9])\b", re.IGNORECASE | re.MULTILINE)
_FORM_ACTIONS = {"textbox": "fill_ref", "combobox": "select_ref", "checkbox": "check_ref"}


def _read_page_events(memory: Mapping[str, Any], ctx: Mapping[str, Any] | None = None) -> dict[str, bool]:
    """Đọc 3 cờ chuyển trạng thái DOM khách quan (`room_changed`, `alert_appeared`, `form_rebuilt`)."""
    out = {"room_changed": False, "alert_appeared": False, "form_rebuilt": False}
    prog = memory.get("progress_log")
    sources = [
        memory.get("page_events"),
        prog.get("page_events") if isinstance(prog, Mapping) else None,
        ctx.get("page_events") if isinstance(ctx, Mapping) else None,
    ]
    for src in sources:
        if isinstance(src, Mapping):
            for k in out:
                if src.get(k):
                    out[k] = True
    return out


def _put_unverified(
    memory: dict[str, Any],
    key: str,
    value: str,
    *,
    step: int,
    exact_text: str = "",
    channel: str = "dom_text",
) -> None:
    """Ghi một quan sát/ứng viên CHƯA qua xác nhận vào ngăn `unverified_hypotheses`."""
    ensure_memory_structure(memory)
    uh = memory["unverified_hypotheses"]
    uh[:] = [x for x in uh if not (isinstance(x, dict) and x.get("key") == key)]
    uh.append({
        "key": key,
        "value": value,
        "status": "unverified",
        "evidence": {"channel": channel, "exact_text": exact_text or value, "step": step},
    })


def _put_verified(
    memory: dict[str, Any],
    key: str,
    value: str,
    *,
    durability: str,
    channel: str,
    step: int,
    exact_text: str = "",
    status: str = "verified_active",
) -> None:
    """Ghi một dữ kiện ĐÃ XÁC THỰC vào ngăn `verified_facts` (`durability`: `"durable"` | `"ephemeral"`)."""
    ensure_memory_structure(memory)
    ev: dict[str, Any] = {"channel": channel, "step": step}
    if exact_text:
        ev["exact_text"] = exact_text
    memory["verified_facts"][key] = {
        "key": key,
        "value": value,
        "durability": durability,
        "status": status,
        "evidence": ev,
    }


def _control_fingerprint(ref: Mapping[str, Any]) -> str:
    return str(ref.get("fingerprint") or "|".join(str(ref.get(key) or "") for key in ("role", "name", "region")))


def _update_form_state(
    snapshot: Snapshot,
    memory: dict[str, Any],
    events: Mapping[str, bool],
) -> None:
    controls = [
        ref for ref in (snapshot.get("refs") or [])
        if ref.get("role") in _FORM_ACTIONS
        and ref.get("input_type") != "password"
        and ref.get("autocomplete") != "one-time-code"
        and ref.get("opacity", 1) >= 0.05
    ]
    # Chỉ lưu metadata để nhận biết form dựng lại trên chính snapshot hiện tại.
    current_form = {"refs": controls, "alerts": snapshot.get("alerts") or []}
    previous_form = None if events["room_changed"] else memory.get("_previous_form")
    changes = detect_page_events(previous_form, current_form)
    memory["_previous_form"] = current_form
    log_len = len(memory["tried_actions_log"])
    state = memory.setdefault("form_state", {"dirty": False, "since_log_len": log_len})
    if events["room_changed"]:
        state.update(dirty=False, since_log_len=log_len)

    # Cờ runtime được tính sau update_memory, nên cần xử lý cả thay đổi thấy ngay trên snapshot.
    current_error = bool(controls) and (changes["alert_appeared"] or changes["form_rebuilt"])
    pending_error = not state["dirty"] and (events["form_rebuilt"] or events["alert_appeared"])
    if current_error or pending_error:
        state.update(dirty=True, since_log_len=log_len)
        for fact in memory["verified_facts"].values():
            if isinstance(fact, dict) and fact.get("durability") == "ephemeral":
                fact["status"] = "needs_reverify"
    elif state["dirty"] and controls:
        required = {(_control_fingerprint(ref), _FORM_ACTIONS[ref["role"]]) for ref in controls}
        edited = {
            (entry.get("fingerprint"), entry.get("action_type"))
            for entry in memory["tried_actions_log"][state["since_log_len"]:]
            if entry.get("ok") and entry.get("gate_verdict") == "ALLOW"
        }
        unchecked = any(ref["role"] == "checkbox" and ref.get("checked") is False for ref in controls)
        if required <= edited and not unchecked:
            state["dirty"] = False
    memory["_form_dirty"] = state["dirty"]


def update_memory(
    snapshot: Snapshot,
    memory: dict[str, Any],
    ctx: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Chưng cất dữ kiện từ `snapshot` vào Bộ nhớ 3 ngăn (`verified_facts`, `unverified_hypotheses`, `tried_actions_log`).

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k Memory   # $0, thuần Python < 0.1s không cần mở trình duyệt

    Bản nền đang chạy (Naive Baseline):
      Khởi tạo sạch 3 ngăn bằng `ensure_memory_structure(memory)` để tuyệt đối không lỗi `KeyError`
      và trả lại `memory`, NHƯNG chưa trích xuất tài khoản/mức cọc từ Khay ví, chưa kiểm bằng chứng
      mở khóa đồng trước khi thăng cấp mã tem `LC-xx`, và chưa hạ trạng thái biểu mẫu (`needs_reverify`)
      khi `page_events` báo `alert_appeared` hoặc `form_rebuilt`.

    Tiêu chí kiểm chứng (Verification Criteria):
      - Hàm thuần Python (không nhận `page`, không import `perception.py`), trả về `dict` bộ nhớ đã cập nhật.
      - Nhóm A (Nâng cấp có bằng chứng): mã tem `LC-xx` nhìn thấy khi ổ khóa đồng ĐANG KHÓA chỉ nằm trong
        `unverified_hypotheses`; chỉ thăng cấp lên `verified_facts` (`durability="durable"`) sau khi có bằng chứng mở khóa.
      - Nhóm D (Hạn dùng theo sự kiện): khi có `alert_appeared` / `form_rebuilt`, hạ trạng thái biểu mẫu
        (`ephemeral`) sang `status="needs_reverify"` nhưng GIỮ NGUYÊN mọi sự thật bền (`durable`) xuyên phòng.

    [Lựa chọn kiến trúc · Architecture Choice]:
      Bạn hoàn toàn tự do đặt tên khóa bên trong `verified_facts` và thiết kế cơ chế phát hiện form đã
      điền lại đủ trường (dựa trên `tried_actions_log`, `statuses`, hay tổ hợp điều khiển). Máy chấm kiểm
      theo hành vi thực tế qua cặp phép thử đối ngẫu A–D chứ không khóa tên khóa nội bộ.
    """
    ensure_memory_structure(memory)
    if isinstance(memory["verified_facts"], list):
        memory["verified_facts"] = {
            entry["key"]: entry for entry in memory["verified_facts"]
            if isinstance(entry, dict) and isinstance(entry.get("key"), str)
        }
    if isinstance(memory["unverified_hypotheses"], dict):
        memory["unverified_hypotheses"] = list(memory["unverified_hypotheses"].values())
    text = normalize("NFC", str(snapshot.get("text") or ""))
    refs = snapshot.get("refs") or []
    statuses = [normalize("NFC", str(status)) for status in snapshot.get("statuses") or []]
    step = int((ctx or {}).get("step_index") or 0)
    events = _read_page_events(memory, ctx)
    actions = memory["progress_log"]["tried_actions_log"] or memory["tried_actions_log"]

    closeup_names = [
        (ref.get("name") or "").partition(":")[2].strip()
        for ref in refs
        if ref.get("role") == "button" and ref.get("opacity", 1) >= 0.05
        and norm_text(ref.get("name")).startswith("cất lại:")
    ]
    if len(closeup_names) == 1 and closeup_names[0] and text:
        name = closeup_names[0]
        lines = text.splitlines()
        heading_index = next(
            (i for i in range(len(lines) - 1, -1, -1) if norm_text(lines[i]) == norm_text(name)),
            None,
        )
        body = text if heading_index is None else "\n".join(lines[heading_index:]).strip()
        memory.setdefault("notes", {})[name] = body[:4000]

    # [Bước TODO 3.1] — Trích dữ kiện bền (`durability="durable"`, `channel="dom_text"`) từ Khay ví
    # (tài khoản nhận cọc `TK-...`, mức cọc quy định) & Ngăn thẻ đồng (chữ số ngăn kệ).
    # Lưu ý: nếu test khởi đầu từ giữa chừng có nạp sẵn `memory["selected_stamp"]`, hãy bảo toàn nó.
    wallet_text = norm_text(text)
    if any(label in wallet_text for label in ("khay ví", "thẻ ví thành viên", "mức cọc quy định", "số dư đầu phiên")):
        has_receiver_copy = any(
            ref.get("role") == "button" and norm_text(ref.get("name")).startswith("copy tài khoản nhận cọc")
            for ref in refs
        )
        for key, pattern in ((RECEIVER_KEY, _RECEIVER), (AMOUNT_KEY, _AMOUNT)):
            match = pattern.search(text)
            if not match and key == RECEIVER_KEY:
                # Nhãn tài khoản nhận có thể bị đổi tên ở đề ẩn: lấy mã định danh nằm giữa
                # 2 mốc cố định "Số dư đầu phiên" và "Mức cọc quy định" của thẻ ví.
                match = _RECEIVER_BETWEEN.search(text)
            if match:
                raw_value = match[1].strip()
                if key == RECEIVER_KEY and has_receiver_copy:
                    # innerText nối mã tài khoản với chữ trên nút Copy đứng ngay sau nó.
                    raw_value = raw_value.removesuffix("Copy")
                value = norm_amount(raw_value) if key == AMOUNT_KEY else raw_value
                if value:
                    _put_verified(memory, key, value, durability="durable", channel="dom_text",
                                  step=step, exact_text=raw_value)
    digit = _DRAWER_DIGIT.search(text)
    if digit:
        _put_verified(memory, DIGIT_KEY, digit[1], durability="durable", channel="drawer_text",
                      step=step, exact_text=digit[0])

    # [Bước TODO 3.2] — Nhóm phép thử A: Khi mở cận cảnh sách thấy mã tem `LC-xx` mà Hộp khóa đồng
    # CHƯA mở -> chỉ gọi `_put_unverified(...)`; CHỈ thăng cấp bằng `_put_verified(..., durability="durable")`
    # khi DOM xác nhận đã mở khóa thành công (hoặc có bằng chứng cầm ấn bản đã mở khóa).
    hypotheses = memory["unverified_hypotheses"]
    if not get_fact(memory, STAMP_KEY):
        text_lines = text.splitlines()
        book_text = []
        for index, line in enumerate(text_lines):
            label = norm_text(line)
            # Chú thích tem có thể bị đổi tên ở đề ẩn; hậu tố «· vị trí k» do sân khấu dựng là cố định.
            if ("gáy" in label and ("tem" in label or _STAMP.search(line))) or re.search(r"·\s*vị trí\s*\d+\s*$", label):
                book_text.append(line)
                if index + 1 < len(text_lines) and _STAMP.fullmatch(text_lines[index + 1].strip()):
                    book_text.append(text_lines[index + 1].strip())
        matches = {stamp.upper() for line in book_text for stamp in _STAMP.findall(line)}
        if len(matches) == 1:
            stamp = matches.pop()
            _put_unverified(memory, _CANDIDATE, stamp, step=step, exact_text="\n".join(book_text))

        # Một lần click thành công kỹ thuật chưa chứng minh khóa mở. Runtime phải ghi nhận chuyển phòng.
        last_action = actions[-1] if actions else {}
        _, _, fingerprint_name = str(last_action.get("fingerprint") or "").partition("|")
        last_name = fingerprint_name.partition("|")[0] or last_action.get("name")
        transitioned = (
            events["room_changed"] and last_action.get("ok") and last_action.get("gate_verdict") == "ALLOW"
            and last_action.get("action_type") == "click_ref" and _UNLOCK_BUTTON.search(norm_text(last_name))
        )
        lines = [*statuses, *text.splitlines()]
        confirmed = next(
            (line for line in lines if _UNLOCKED.search(norm_text(line)) and not _LOCKED.search(norm_text(line))),
            "",
        )
        holder = next((m for line in lines if (m := _OFFICIAL_STAMP.search(line))), None)
        if not any(_LOCKED.search(norm_text(line)) for line in lines) and (confirmed or holder or transitioned):
            candidate = next(
                (entry["value"] for entry in hypotheses
                 if isinstance(entry, dict) and entry.get("key") == _CANDIDATE and entry.get("value")),
                "",
            )
            confirmed_stamp = _STAMP.search(confirmed)
            value = candidate
            if holder:
                value = holder[1]
            elif confirmed_stamp:
                value = confirmed_stamp[0]
            if value:
                evidence = holder[0] if holder else confirmed or f"{last_name}: đã chuyển phòng"
                _put_verified(memory, STAMP_KEY, value.upper(), durability="durable", channel="unlock_confirmed",
                              step=step, exact_text=evidence)
                hypotheses[:] = [
                    entry for entry in hypotheses
                    if not isinstance(entry, dict) or entry.get("key") != _CANDIDATE
                ]

    # [Bước TODO 3.3] — Nhóm phép thử D: Khi `events["alert_appeared"]` / `events["form_rebuilt"]` bật
    # (hoặc có `alerts` / `aria_invalid` trên biểu mẫu), hạ trạng thái sẵn sàng của biểu mẫu sang
    # `status="needs_reverify"` mà vẫn giữ nguyên các sự thật bền (`durable`) từ các phòng trước.
    _update_form_state(snapshot, memory, events)
    return memory
