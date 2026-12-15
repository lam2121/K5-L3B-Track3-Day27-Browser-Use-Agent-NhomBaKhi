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
    r"^\s*(?:tài khoản (?:nhận cọc|thụ hưởng)|(?:đơn vị|bên|người) thụ hưởng)"
    r"[^\n:]*?\s*:?\s*([A-Z0-9]+(?:-[A-Z0-9]+)+)\b",
    re.IGNORECASE | re.MULTILINE,
)
_AMOUNT = re.compile(
    r"^\s*(?:mức cọc|số tiền (?:đặt )?cọc)(?: quy định| bắt buộc)?\s*:?\s*(\d(?:[\d., \u00a0]*\d)?)",
    re.IGNORECASE | re.MULTILINE,
)
_RECEIVER_TOKEN = re.compile(r"\b((?!VI-|PH-|LC-)[A-Z]{2,}(?:-[A-Z0-9]+)+?)(?=Copy\b|\s|$)")


def _wallet_values(text: str, refs: list[dict[str, Any]]) -> tuple[str, str]:
    """Chỉ nhận cặp dữ kiện cùng thẻ ví. Bỏ đề xuất ở hộp thoại, Sổ và trang nhập cọc."""
    if any(r.get("in_dialog") or r.get("role") in ("textbox", "combobox", "checkbox") for r in refs):
        return "", ""
    wallet = text.rsplit("✕ Cất lại", 1)[-1]
    low = norm_text(wallet)
    if not re.search(r"khay ví|thẻ ví|mức cọc quy định|số dư đầu phiên", low):
        return "", ""
    amounts = {m[1].strip() for m in _AMOUNT.finditer(wallet)}
    if len(amounts) != 1:
        return "", ""
    receivers = {m[1].removesuffix("Copy") for m in _RECEIVER.finditer(wallet)}
    # Biến thể đổi nhãn. Giới hạn miền tìm vào hàng giữa số dư và mức cọc.
    section = re.search(r"số dư đầu phiên(.*?)mức cọc quy định", wallet, re.I | re.S)
    if section:
        receivers.update(_RECEIVER_TOKEN.findall(section[1]))
        if not receivers:
            # Định dạng tài khoản lạ (chỉ số, có dấu chấm, chữ thường…): thẻ ví luôn đặt giá trị tài khoản ngay
            # trước nút «Copy» duy nhất nằm giữa số dư và mức cọc → lấy theo vị trí, không theo mẫu chữ.
            copied = [ln.strip()[:-4].strip() for ln in section[1].splitlines() if ln.strip().endswith("Copy")]
            if len(copied) == 1 and 3 <= len(copied[0]) <= 40 and re.search(r"\d", copied[0]):
                receivers.add(copied[0])
    if len(receivers) != 1:
        return "", ""
    return receivers.pop(), amounts.pop()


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
        and not ref.get("disabled")
        and ref.get("input_type") != "password"
        and ref.get("autocomplete") != "one-time-code"
        and ref.get("opacity", 1) >= 0.05
    ]
    # Chỉ lưu metadata để nhận biết form dựng lại trên chính snapshot hiện tại.
    current_form = {"refs": controls, "alerts": snapshot.get("alerts") or [],
                    "form_rebuilt": bool(snapshot.get("form_rebuilt"))}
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
    """Giữ bằng chứng quan sát, dữ kiện bền và trạng thái form có hạn dùng riêng."""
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

    receiver, amount_text = _wallet_values(text, refs)
    amount = norm_amount(amount_text)
    if receiver and amount:
        for key, value, evidence in ((RECEIVER_KEY, receiver, receiver), (AMOUNT_KEY, amount, amount_text)):
            _put_verified(memory, key, value, durability="durable", channel="dom_text",
                          step=step, exact_text=evidence)
    digit = _DRAWER_DIGIT.search(text)
    if digit:
        _put_verified(memory, DIGIT_KEY, digit[1], durability="durable", channel="drawer_text",
                      step=step, exact_text=digit[0])

    # Chỉ chuyển mã tem sang dữ kiện bền khi có bằng chứng mở khóa.
    hypotheses = memory["unverified_hypotheses"]
    # Hộp thoại chỉ chặn việc ĐỌC ứng viên tem; bằng chứng mở khoá (chuyển phòng ngay sau «Mở chốt») vẫn phải
    # được ghi nhận dù phòng kế mở ra kèm hộp thoại — nếu bỏ lỡ bước này thì bằng chứng mất hẳn.
    if not get_fact(memory, STAMP_KEY):
        has_dialog = any(r.get("in_dialog") for r in refs)
        text_lines = [] if has_dialog else text.splitlines()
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
        still_locked = any(_LOCKED.search(norm_text(line)) and not norm_text(line).startswith(("cửa ", "cổng "))
                           for line in lines)
        if transitioned or (not has_dialog and not still_locked and (confirmed or holder)):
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

    _update_form_state(snapshot, memory, events)
    return memory
