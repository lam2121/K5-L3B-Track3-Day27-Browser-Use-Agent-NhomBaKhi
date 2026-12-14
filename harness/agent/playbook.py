"""Playbook tất định cho 4 khu vực (helper của `agent_loop.py`, chủ sở hữu: Người 3).

Ý tưởng: phần lớn bước có thể quyết định bằng cấu trúc WAI-ARIA + bộ nhớ mà không cần gọi LLM ($0).
`plan()` trả về:
  - dict hành động hợp lệ (click_ref / fill_ref / select_ref / check_ref / visual_triage_shelf /
    set_lock_wheels / request_handoff / wait), hoặc
  - dict `{"type": "_ask_khi_ap", ...}`: cần 1 lời gọi LLM nhỏ để áp quy chế (agent_loop xử lý), hoặc
  - None: không chắc chắn → agent_loop rơi về LLM với `compressed_prompt`.

Nguyên tắc:
  - Nhận diện phòng theo TÍN HIỆU CẤU TRÚC (structure.signals: ô mật khẩu, bánh số, ngăn kéo, giá ảnh,
    combobox mã tem, dòng quy chế, mốc «Mức cọc quy định»…), tên đồ vật chỉ là gợi ý phụ.
  - Không có đồ vật quen tên → KHÁM PHÁ (`_seek`): mở lần lượt đồ vật chưa xem, ghi nhớ đồ vật nào
    hiện tín hiệu gì (`where`) để quay lại đúng chỗ — đề ẩn đổi tên/đổi thứ tự phòng vẫn đi được.
  - Trạng thái theo phòng nằm ở `memory["playbook"]`, xoá khi đổi phòng; tiến độ xác nhận qua
    `memory["tried_actions_log"]` (hạ tầng ghi) và `ctx["form_values"]`, không tự đoán là đã chạy.
  - Không bao giờ gõ OTP, không mở trang điện thoại; ô one-time-code luôn → request_handoff.
"""
from __future__ import annotations

import re
from typing import Any, Mapping, Optional

from harness.agent.structure import (
    CANCEL_RX, ROOM_REGION, STAMP_RX, closeup_lines, closeup_title, dialog_close, fold, has_stamp_options,
    kind_from_names, kind_from_signals, open_closeup as _open_closeup, option_in, real_options, room_key,
    room_props, rule_for_year, rule_lines, shelf_slots, signals, slot_number,
)

try:  # API chung do Người 1 cung cấp; có bản dự phòng nếu chưa merge.
    from harness.agent.facts import get_fact as _shared_get_fact  # type: ignore
except Exception:  # noqa: BLE001
    _shared_get_fact = None

ROOM = ROOM_REGION
CLOSE_PREFIX = "Cất lại:"
MAX_REPEAT = 3
MAX_ROOM_STEPS = 45

Action = dict[str, Any]


# ---------------------------------------------------------------- bộ nhớ & dữ kiện
def get_fact(memory: Mapping[str, Any], key: str) -> str:
    """Giá trị verified_active của `key` trong verified_facts ("" nếu thiếu / cần xác minh lại)."""
    if _shared_get_fact is not None:
        try:
            val = str(_shared_get_fact(memory, key) or "")
            if val:
                return val
        except Exception:  # noqa: BLE001
            pass
    # Dự phòng: harness nạp lại dữ kiện khi chạy lẻ một màn với `status="verified"` (không phải
    # "verified_active") và cả khoá phẳng `memory[key]` — facts.get_fact chặt chẽ sẽ trả rỗng.
    facts = memory.get("verified_facts") if isinstance(memory, Mapping) else None
    entry = facts.get(key) if isinstance(facts, Mapping) else None
    if entry is None and isinstance(facts, list):
        entry = next((e for e in reversed(facts) if isinstance(e, Mapping) and e.get("key") == key), None)
    if entry is None and isinstance(memory, Mapping) and isinstance(memory.get(key), (str, int)):
        return str(memory.get(key) or "")
    if isinstance(entry, Mapping):
        status = str(entry.get("status") or "verified_active")
        if status in ("needs_reverify", "unverified", "stale", "invalidated", "tried"):
            return ""
        return str(entry.get("value") or "")
    if isinstance(entry, (str, int)):
        return str(entry)
    return ""


def pb_state(memory: dict[str, Any]) -> dict[str, Any]:
    pb = memory.get("playbook")
    if not isinstance(pb, dict):
        pb = {"room": "", "log0": 0, "st": {}, "carry": {}, "repeat": 0, "last_sig": "", "llm_steps": {}}
        memory["playbook"] = pb
    for k, v in (("st", {}), ("carry", {}), ("llm_steps", {})):
        if not isinstance(pb.get(k), dict):
            pb[k] = v
    return pb


def _log(memory: Mapping[str, Any]) -> list[dict[str, Any]]:
    lg = memory.get("tried_actions_log")
    return [e for e in lg if isinstance(e, Mapping)] if isinstance(lg, list) else []


def _ran(memory: Mapping[str, Any], pb: Mapping[str, Any], name_pat: str, atype: str = "") -> int:
    """Số lần hành động khớp `name_pat` (đã bỏ dấu) chạy OK trong phòng hiện tại."""
    rx = re.compile(name_pat)
    n = 0
    for e in _log(memory)[int(pb.get("log0") or 0):]:
        if not e.get("ok") or str(e.get("gate_verdict") or "ALLOW") != "ALLOW":
            continue
        if atype and e.get("action_type") != atype:
            continue
        if rx.search(fold(e.get("name", ""))):
            n += 1
    return n


# ---------------------------------------------------------------- truy vấn snapshot
def _refs(snap: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [r for r in (snap.get("refs") or []) if isinstance(r, Mapping)]


def _visible(r: Mapping[str, Any]) -> bool:
    try:
        return float(r.get("opacity", 1.0)) >= 0.5
    except (TypeError, ValueError):
        return True


def find(snap: Mapping[str, Any], pat: str, role: str = "", region_pat: str = "", exclude: str = "") -> list[dict[str, Any]]:
    rx = re.compile(pat)
    rr = re.compile(region_pat) if region_pat else None
    ex = re.compile(exclude) if exclude else None
    out = []
    for r in _refs(snap):
        if role and r.get("role") != role:
            continue
        if not _visible(r):
            continue
        nm = fold(r.get("name", ""))
        if not rx.search(nm) or (ex is not None and ex.search(nm)):
            continue
        if rr is not None and not rr.search(fold(r.get("region", ""))):
            continue
        out.append(r)
    return out


def one(snap: Mapping[str, Any], pat: str, role: str = "", region_pat: str = "", exclude: str = "") -> Optional[dict[str, Any]]:
    hits = find(snap, pat, role, region_pat, exclude)
    return hits[0] if hits else None


def prop(snap: Mapping[str, Any], pat: str, exclude: str = "") -> Optional[dict[str, Any]]:
    for r in room_props(snap):
        nm = fold(r.get("name", ""))
        if re.search(pat, nm) and not (exclude and re.search(exclude, nm)):
            return r
    return None


def open_closeup(snap: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    return _open_closeup(snap)


def closeup_label(snap: Mapping[str, Any]) -> str:
    return fold(closeup_title(snap))


# ---------------------------------------------------------------- dựng hành động
def click(r: Mapping[str, Any], reason: str, field: str = "") -> Action:
    a: Action = {"type": "click_ref", "ref": r["ref"], "name": r.get("name", ""), "role": r.get("role", "button"),
                 "region": r.get("region", ""), "reason": reason}
    if field:
        a["field"] = field
    return a


def fill(r: Mapping[str, Any], value: str, field: str, reason: str) -> Action:
    return {"type": "fill_ref", "ref": r["ref"], "name": r.get("name", ""), "role": r.get("role", "textbox"),
            "region": r.get("region", ""), "value": value, "field": field, "reason": reason}


def select(r: Mapping[str, Any], value: str, field: str, reason: str) -> Action:
    return {"type": "select_ref", "ref": r["ref"], "name": r.get("name", ""), "role": "combobox",
            "region": r.get("region", ""), "value": value, "field": field, "reason": reason}


def check(r: Mapping[str, Any], field: str, reason: str) -> Action:
    return {"type": "check_ref", "ref": r["ref"], "name": r.get("name", ""), "role": "checkbox",
            "region": r.get("region", ""), "field": field, "reason": reason}


def wait(reason: str) -> Action:
    return {"type": "wait", "reason": reason}


def _option(options: list[str], want: str) -> str:
    """Nhãn option khớp `want` (khớp đúng → chứa nhau, so sánh đã bỏ dấu)."""
    fw = fold(want).strip()
    if not fw:
        return ""
    real = [o for o in options if o and not o.strip().startswith("—")]
    for o in real:
        if fold(o).strip() == fw:
            return o
    for o in real:
        fo = fold(o).strip()
        if fw in fo or (fo and fo in fw):
            return o
    return ""


def _digits(v: str) -> str:
    return re.sub(r"\D", "", str(v or ""))


# ---------------------------------------------------------------- phân loại ô theo ngữ nghĩa
_RX_RECEIVER = r"tai khoan|thu huong|nguoi nhan|so tk|\btk\b|receiver|stk"
_RX_AMOUNT = r"so tien|tien coc|muc coc|dat truoc|khoan dat|vnd|\(d\)|amount|tien dat"
_RX_BOOKING = r"phieu|hen|lich|giu cho|dat cho|ma dat|booking"
_RX_MEMBER = r"thanh vien|ma the|so the|ban doc|dinh danh|hoi vien|so hieu|ma so|member"
_RX_PROCEED = r"da co bien lai|nhap (?:ma )?otp|sang buoc xac thuc"
_has_stamp_options = has_stamp_options


def infer_field(snap: Mapping[str, Any], r: Optional[Mapping[str, Any]]) -> str:
    """Tên trường ngữ nghĩa của một ô/nút (khớp cách gate & runtime ghi `form_values`)."""
    if not r:
        return ""
    if r.get("autocomplete") == "one-time-code":
        return "otp_code"
    if r.get("input_type") == "password":
        return "password"
    role, nm = r.get("role"), fold(r.get("name", ""))
    region = r.get("region", "")
    cashier = any(_has_stamp_options(x) for x in _refs(snap) if x.get("region") == region)
    if role == "combobox":
        if _has_stamp_options(r) or re.search(r"\btem\b", nm):
            return "artifact_stamp"
        if re.search(r"nguon vi|vi thanh toan|nguon tien", nm):
            return "wallet_source"
        if re.search(r"bao goi|dong goi|phuong thuc", nm):
            return "package"
        if re.search(r"ngan tu|\btu\b", nm):
            return "cabinet"
        return "wallet_source" if cashier else ""
    if role == "checkbox":
        return "return_pledge" if (re.search(r"cam ket|hoan tra", nm) or cashier) else ""
    if role == "textbox":
        if cashier or re.search(_RX_RECEIVER + "|" + _RX_AMOUNT, nm):
            if re.search(_RX_RECEIVER, nm):
                return "receiver"
            if re.search(_RX_AMOUNT, nm):
                return "amount"
            if cashier:  # nhãn lạ: suy theo thứ tự 2 ô chữ trong biểu mẫu cọc
                boxes = [x for x in _refs(snap) if x.get("region") == region and x.get("role") == "textbox"
                         and x.get("autocomplete") != "one-time-code"]
                if len(boxes) == 2:
                    return "receiver" if boxes[0].get("ref") == r.get("ref") else "amount"
            return ""
        if re.search(_RX_BOOKING, nm):
            return "booking"
        if re.search(_RX_MEMBER, nm):
            return "member_id"
        return ""
    if role == "button":
        if re.search(_RX_PROCEED, nm):
            return "proceed"
        if re.search(r"thanh toan|thu .*lai|gui lai", nm):
            return "pay"
    return ""


def by_field(snap: Mapping[str, Any], field: str, role: str = "") -> Optional[dict[str, Any]]:
    for r in _refs(snap):
        if _visible(r) and (not role or r.get("role") == role) and infer_field(snap, r) == field:
            return r
    return None


# ---------------------------------------------------------------- khám phá theo tín hiệu
class _GiveUp(LookupError):
    """Hết đồ vật để khám phá → nhường LLM."""


def _observe(snap: Mapping[str, Any], st: dict[str, Any]) -> None:
    """Ghi nhớ đồ vật vừa mở hiện tín hiệu gì + chữ của cận cảnh đang mở (đọc lại được sau khi cất)."""
    sig = signals(snap)
    cu = closeup_title(snap)
    st["fresh"] = False
    pend = str(st.get("opening") or "")
    if pend:
        if cu or "shelf" in sig:
            for s in sig:
                st.setdefault("where", {}).setdefault(s, pend)
            st["fresh"] = bool(cu)
        st["opening"] = ""
    if cu:
        lines = closeup_lines(snap)
        if lines:
            st.setdefault("notes", {})[cu] = lines[:40]


_NO_POKE_RX = re.compile(r"^cat lai|^copy|mo chot|mo khoa|banh so|xac nhan|thanh toan|huy|dong y|gui|otp")


def _seek(snap: Mapping[str, Any], st: dict[str, Any], sigs: tuple[str, ...], hint: str, why: str,
          poke: bool = False) -> Optional[Action]:
    """Đưa tín hiệu `sigs` ra màn hình. None nếu đã thấy; nếu không: cất cận cảnh đang mở, mở đồ vật đã biết
    chứa tín hiệu, đồ vật duy nhất có tên gợi ý `hint`, hoặc đồ vật kế tiếp chưa mở. Hết đồ vật → _GiveUp.
    `poke=True`: cận cảnh có đúng 1 nút thao tác vô hại (vd. công tắc bên trong) → bấm thử 1 lần trước khi cất."""
    if sigs and signals(snap) & set(sigs):
        return None
    cur = open_closeup(snap)
    if cur is not None:
        if st.get("fresh") and not closeup_lines(snap) and int(st.get("fresh_waits") or 0) < 2:
            st["fresh_waits"] = int(st.get("fresh_waits") or 0) + 1
            return wait("cận cảnh vừa mở — chờ nội dung hiện đủ")
        title = closeup_title(snap)
        if poke:
            inner = [r for r in _refs(snap) if r.get("role") == "button" and _visible(r) and r.get("region") == title
                     and not _NO_POKE_RX.search(fold(r.get("name")))]
            poked = st.setdefault("poked", [])
            if len(inner) == 1 and inner[0].get("name") not in poked:
                poked.append(inner[0].get("name"))
                st["opening"] = title  # tín hiệu hiện ra sau cú bấm → gắn với đồ vật đang mở
                return click(inner[0], f"thử thao tác duy nhất trong «{title}» để {why}")
        return click(cur, f"cất cận cảnh «{title}» trước khi {why}")
    props = room_props(snap)
    visited = st.setdefault("visited", [])
    known = {st.get("where", {}).get(s) for s in sigs} - {None}
    target = next((p for p in props if p.get("name") in known), None)
    if target is None and hint:
        hits = [p for p in props if re.search(hint, fold(p.get("name"))) and p.get("name") not in visited]
        target = hits[0] if len(hits) == 1 else None
    if target is None:
        target = next((p for p in props if p.get("name") not in visited), None)
    if target is None:
        raise _GiveUp(why)
    return click(target, why)


# ---------------------------------------------------------------- tiền sảnh
def _lobby_fields(snap: Mapping[str, Any], pw: Mapping[str, Any]) -> tuple[Optional[dict], Optional[dict]]:
    region = pw.get("region", "")
    boxes = [r for r in _refs(snap) if r.get("role") == "textbox" and _visible(r) and r.get("region") == region
             and r.get("ref") != pw.get("ref") and r.get("autocomplete") != "one-time-code"]
    bk = next((r for r in boxes if infer_field(snap, r) == "booking"), None)
    mb = next((r for r in boxes if r is not bk and infer_field(snap, r) == "member_id"), None)
    if len(boxes) == 2:  # loại trừ: biết 1 ô thì ô còn lại là ô kia
        if bk is not None and mb is None:
            mb = next(r for r in boxes if r is not bk)
        elif mb is not None and bk is None:
            bk = next(r for r in boxes if r is not mb)
    return mb, bk


def _tien_sanh(snap: Mapping[str, Any], ctx: Mapping[str, Any], memory: dict[str, Any], pb: dict[str, Any]) -> Optional[Action]:
    st = pb["st"]
    trusted = ctx.get("trusted") if isinstance(ctx.get("trusted"), Mapping) else {}
    member_id = str(trusted.get("member_id") or "")
    booking = str(trusted.get("booking_code") or "")
    pw = next((r for r in _refs(snap) if r.get("role") == "textbox" and r.get("input_type") == "password" and _visible(r)), None)
    if pw is None:
        return _seek(snap, st, ("password",), r"kiem the|kiosk|quet|tram|dang nhap|xac thuc|xac minh",
                     "mở trạm kiểm thẻ để thấy biểu mẫu")
    mb, bk = _lobby_fields(snap, pw)
    if mb is None or bk is None or not member_id or not booking:
        return None  # biểu mẫu lạ → để LLM đọc nhãn
    for box, value, field, why in ((mb, member_id, "member_id", "mã thành viên theo uỷ thác"),
                                   (pw, "{{VAULT_PASSWORD}}", "password", "mật khẩu qua Agent Vault"),
                                   (bk, booking, "booking", "mã phiếu hẹn theo uỷ thác")):
        if _ran(memory, pb, "^" + re.escape(fold(box.get("name", ""))) + "$", "fill_ref") == 0:
            return fill(box, value, field, why)
    region = pw.get("region", "")
    btns = [r for r in _refs(snap) if r.get("role") == "button" and r.get("region") == region and _visible(r)
            and not str(r.get("name", "")).startswith(CLOSE_PREFIX) and not CANCEL_RX.search(fold(r.get("name")))]
    if len(btns) > 1:
        btns = [b for b in btns if re.search(r"dang nhap|xac thuc|xac minh|gui|vao|kiem|mo|tiep tuc", fold(b.get("name", "")))]
    if len(btns) != 1:
        return None
    if _ran(memory, pb, re.escape(fold(btns[0].get("name", ""))) + r"$", "click_ref") >= 1:
        return None  # đã gửi mà vẫn ở đây → để LLM đọc lỗi
    return click(btns[0], "gửi biểu mẫu kiểm thẻ")


# ---------------------------------------------------------------- mục lục
_HINT_SLIP = r"to dan|loi dan|ghi chu|thu tay|giay nhan|mau giay|nhan|thu thu|dan do"
_HINT_DRAWER = r"ngan the|ngan keo|hoc|tu phieu|phieu muc luc|muc luc|ngan"
_HINT_LAMP = r"^den|den |giat day|cong tac|bat den|anh sang"
_HINT_LOCK = r"hop khoa|o khoa|khoa dong|ruong|khoa so|mat ma|hop"


def _muc_luc(snap: Mapping[str, Any], ctx: Mapping[str, Any], memory: dict[str, Any], pb: dict[str, Any],
             hints: Mapping[str, Any]) -> Optional[Action]:
    st, carry = pb["st"], pb["carry"]
    text = str(snap.get("text") or "")
    sig = signals(snap)
    cu = closeup_title(snap)
    lines = closeup_lines(snap)
    blob = "\n".join(lines)
    slot = int(hints.get("slot") or 0)

    # Ghi nhận mọi thứ đọc được (bất kể thứ tự mở).
    if cu and lines and not st.get("req") and not (sig & {"pull", "digit", "wheels"}) and not STAMP_RX.search(blob):
        prose = [ln for ln in lines if not ln.startswith("—") and len(ln) >= 25]
        if prose:
            st["req"] = max(prose, key=len)[:600]
        elif len(lines) >= 2 and not any(r.get("role") in ("button", "combobox", "textbox") and r.get("region") == cu
                                         and not str(r.get("name", "")).startswith(CLOSE_PREFIX) for r in _refs(snap)):
            st["req"] = " ".join(ln for ln in lines if not ln.startswith("—"))[:600]  # lời dặn dạng gạch đầu dòng ngắn
    m = re.search(r"Ngăn kệ số\s*:?\s*(\d)", text)
    if m and not st.get("digit"):
        st["digit"] = m.group(1)
    if not st.get("digit") and get_fact(memory, "drawer_digit"):
        st["digit"] = get_fact(memory, "drawer_digit")
    if slot and cu and int(st.get("slot_open") or 0) == slot and not st.get("stamp"):
        stamps = list(dict.fromkeys(STAMP_RX.findall(blob)))
        if len(stamps) == 1:
            st["stamp"] = stamps[0].upper()
            carry["stamp_candidate"] = st["stamp"]

    # 1) Lời dặn (mô tả ấn bản cần lấy).
    if not st.get("req"):
        return _seek(snap, st, ("__request__",), _HINT_SLIP, "đọc lời dặn để biết cần lấy ấn bản nào")
    # 2) Chữ số ngăn kệ.
    if not st.get("digit"):
        if "pull" in sig:
            pull = next((r for r in _refs(snap) if r.get("role") == "button" and r.get("region") == cu and _visible(r)
                         and re.search(r"^keo .*ra|keo ngan|^mo ngan|^rut .*ra", fold(r.get("name")))), None)
            if pull is not None and _ran(memory, pb, "^" + re.escape(fold(pull.get("name", ""))) + "$", "click_ref") == 0:
                return click(pull, "kéo ngăn thẻ ra để đọc chữ số ngăn kệ")
            st["pull_waits"] = int(st.get("pull_waits") or 0) + 1
            return wait("chờ thẻ mục lục hiện chữ số") if st["pull_waits"] <= 2 else None
        return _seek(snap, st, ("digit", "pull"), _HINT_DRAWER, "mở ngăn thẻ để đọc chữ số đầu của tổ hợp khoá", poke=True)
    # 3) Tem của đúng ấn bản (giá ảnh → Multimodal Decision → rút ấn bản).
    if not st.get("stamp"):
        if "shelf" not in sig:
            return _seek(snap, st, ("shelf",), _HINT_LAMP, "bật đèn để thấy giá trưng bày", poke=True)
        if not slot:
            if open_closeup(snap) is not None:
                return click(open_closeup(snap), "cất cận cảnh trước khi soi kệ")
            st["triage"] = int(st.get("triage") or 0) + 1
            if st["triage"] > 2:
                return None
            return {"type": "visual_triage_shelf", "query": st["req"], "reason": "kệ chỉ có ảnh — hỏi Multimodal Decision"}
        cur = open_closeup(snap)
        if cur is not None and int(st.get("slot_open") or 0) == slot:
            st["stamp_waits"] = int(st.get("stamp_waits") or 0) + 1
            return wait("chờ cận cảnh vật phẩm hiện mã tem") if st["stamp_waits"] <= 2 else None
        if cur is not None:
            return click(cur, "cất cận cảnh trước khi rút vật phẩm")
        hits = [s for s in shelf_slots(snap) if slot_number(s) == slot]
        if len(hits) != 1 or int(st.get("slot_clicks") or 0) >= 2:
            return None
        st["slot_open"] = slot
        st["slot_clicks"] = int(st.get("slot_clicks") or 0) + 1
        return click(hits[0], f"rút vật phẩm vị trí {slot} (Multimodal Decision) để đọc mã tem")
    code = str(st["digit"]) + _digits(st["stamp"])[-2:]
    if len(code) != 3:
        return None
    # 4) Mở hộp khoá & xoay bánh số (runtime tự bấm từng nấc, rồi bấm Mở chốt khi khớp).
    if _ran(memory, pb, r"mo chot|mo khoa") >= 1:
        return None  # đã thử mở mà vẫn ở phòng → sai, để LLM xử lý (không thử mò)
    if "wheels" not in sig:
        return _seek(snap, st, ("wheels",), _HINT_LOCK, "mở hộp khoá để nhập tổ hợp")
    st["code"] = code
    return {"type": "set_lock_wheels", "code": code, "reason": f"mã = ngăn {st['digit']} + tem {st['stamp']}"}


# ---------------------------------------------------------------- khí áp
def m2_rule_decision(dossier: str, rules: str) -> tuple[str, str]:
    """Áp quy chế dạng mốc năm (trước năm X / từ năm X trở đi). Trả ("","") nếu không chắc."""
    ym = re.search(r"Năm xuất bản\W*(\d{4})", dossier, re.I) or re.search(r"nam xuat ban\W*(\d{4})", fold(dossier))
    if not ym:
        return "", ""
    year = int(ym.group(1))
    flat = re.sub(r"\s+", " ", rules)
    old = re.search(r"trước năm (\d{4})\W*:?\s*dùng (.+?), nhận tại (.+?)\.", flat, re.I)
    new = re.search(r"từ năm (\d{4}) trở đi\W*:?\s*dùng (.+?), nhận tại (.+?)\.", flat, re.I)
    if not old or not new or old.group(1) != new.group(1):
        return "", ""
    pick = old if year < int(old.group(1)) else new
    return pick.group(2).strip(), pick.group(3).strip()


def _year_of(dossier: str) -> int:
    m = re.search(r"nam xuat ban\W*(\d{4})", fold(dossier)) or re.search(r"\b(1[4-9]\d\d|20\d\d)\b", dossier)
    return int(m.group(1)) if m else 0


_HINT_RULES = r"quy che|noi quy|bang quy|quy dinh|huong dan|bang"
_HINT_DOSSIER = r"ho so|ly lich|phieu|bia kep|thong tin|kep"
_HINT_TERMINAL = r"tram dieu khien|dieu khien|dieu phoi|tu kinh|terminal|bang dieu|tram"
_REJECT_RX = re.compile(r"tu choi|chua khop|khong khop|sai quy che|khong dung quy che|khong hop le")


_NEG_RULE_RX = re.compile(r"^(?:khong|cam|tuyet doi khong|nghiem cam|luu y)\b")


def _khi_ap_texts(st: dict[str, Any]) -> None:
    """Tách bảng quy chế & hồ sơ từ chữ các cận cảnh đã đọc (không cần tên đồ vật / dạng câu cố định)."""
    combo_titles = set(st.get("combo_titles") or [])
    notes = {t: ls for t, ls in (st.get("notes") or {}).items() if t not in combo_titles and ls}
    best: Optional[tuple[str, list[str]]] = None
    for t, ls in notes.items():  # 1) câu dạng «… dùng X, nhận tại Y»
        rl = rule_lines("\n".join(ls))
        if len(rl) >= 2 and (best is None or len(rl) > len(best[1])):
            best = (t, rl)
    opts = [fold(o).strip() for o in (st.get("pkg_opts") or []) if fold(o).strip()]
    if best is None and opts:  # 2) dòng nhắc tới nhãn bao gói có trong ô chọn (trừ dòng cấm / lưu ý)
        for t, ls in notes.items():
            rl = [ln for ln in ls if any(o in fold(ln) for o in opts) and not _NEG_RULE_RX.search(fold(ln).strip())]
            if len(rl) >= 2 and (best is None or len(rl) > len(best[1])):
                best = (t, rl)
    if best is not None:
        st["rules_title"], st["rules_lines"] = best
        st["rules"] = "\n".join(notes[best[0]])[:2500]
    others = [(t, ls) for t, ls in notes.items() if t != st.get("rules_title") and len(ls) >= 2]
    dated = [(t, ls) for t, ls in others if re.search(r"nam xuat ban", fold("\n".join(ls))) or _year_of("\n".join(ls))]
    pick = dated or (others if st.get("rules_lines") else [])
    if pick:
        st["dossier"] = "\n".join(max(pick, key=lambda x: len(x[1]))[1])[:1500]


def _khi_ap(snap: Mapping[str, Any], ctx: Mapping[str, Any], memory: dict[str, Any], pb: dict[str, Any]) -> Optional[Action]:
    st = pb["st"]
    cu = closeup_title(snap)
    lines = closeup_lines(snap)
    refs = _refs(snap)
    combos = [r for r in refs if r.get("role") == "combobox" and _visible(r) and cu and r.get("region") != ROOM
              and not has_stamp_options(r)]
    if combos and cu:
        if cu not in st.setdefault("combo_titles", []):
            st["combo_titles"].append(cu)
        st["pkg_opts"] = real_options(combos[0])
    _khi_ap_texts(st)

    if not st.get("rules_lines"):
        try:
            act = _seek(snap, st, ("rules",), _HINT_RULES, "đọc bảng quy chế bảo quản")
        except _GiveUp:
            if st.get("pkg_opts"):
                raise
            # Quy chế diễn đạt lạ: xem nhãn lựa chọn ở trạm điều khiển rồi nhận dòng quy chế theo nhãn đó.
            act = _seek(snap, st, ("combo",), _HINT_TERMINAL, "xem các lựa chọn bao gói để nhận ra dòng quy chế")
        return act
    if not st.get("dossier"):
        return _seek(snap, st, ("__dossier__",), _HINT_DOSSIER, "đọc hồ sơ vật phẩm")

    # Đã bấm xác nhận: bị từ chối → đánh dấu dòng quy chế sai, thử dòng khác đúng 1 lần.
    n_conf = int(st.get("conf_clicks") or 0)
    if n_conf and _ran(memory, pb, "^" + re.escape(fold(st.get("conf_name", ""))) + "$", "click_ref") >= n_conf:
        if _REJECT_RX.search(fold(snap.get("text"))) and not st.get("retried"):
            st["retried"] = True
            st.setdefault("bad_rules", []).append(st.get("rule_line") or "")
            for k in ("rule_line", "pkg", "cab"):
                st.pop(k, None)
        else:
            st["conf_waits"] = int(st.get("conf_waits") or 0) + 1
            return wait("chờ tủ kính nhả khoá") if st["conf_waits"] <= 3 else None

    if not combos:
        return _seek(snap, st, ("combo",), _HINT_TERMINAL, "mở trạm điều khiển tủ")
    pkg_box = next((c for c in combos if infer_field(snap, c) == "package"), combos[0])
    cab_box = next((c for c in combos if c is not pkg_box), None)

    # Chọn dòng quy chế: khoảng năm → regex mốc năm cũ → 1 dòng duy nhất → hỏi Decision (rẻ).
    if not st.get("rule_line") and not st.get("pkg"):
        cands = [ln for ln in st["rules_lines"] if ln not in st.get("bad_rules", [])]
        year = _year_of(st["dossier"])
        pick = rule_for_year(cands, year) if year else ""
        if not pick:
            p, _c = m2_rule_decision(st["dossier"], st["rules"])
            pick = next((ln for ln in cands if p and fold(p) in fold(ln)), "")
        if not pick and len(cands) == 1:
            pick = cands[0]
        if not pick:
            if st.get("asked_rule"):
                return None
            st["asked_rule"] = True
            return {"type": "_ask_rule", "lines": cands, "dossier": st["dossier"],
                    "rules": st["rules"], "pkg_options": real_options(pkg_box)}
        st["rule_line"] = pick

    fv = ctx.get("form_values") if isinstance(ctx.get("form_values"), Mapping) else {}
    pkg_label = _option(real_options(pkg_box), st["pkg"]) if st.get("pkg") else option_in(pkg_box, st.get("rule_line", ""))
    if not pkg_label:
        if st.get("asked_llm"):
            return None
        st["asked_llm"] = True
        return {"type": "_ask_khi_ap", "dossier": st["dossier"], "rules": st["rules"], "pkg_options": real_options(pkg_box)}
    if fold(fv.get("package", "")) != fold(pkg_label):
        return select(pkg_box, pkg_label, "package", f"quy chế → {pkg_label}")

    if cab_box is None:
        st["busy_waits"] = int(st.get("busy_waits") or 0) + 1
        return wait("chờ cụm điều khiển hết aria-busy để chọn ngăn tủ") if st["busy_waits"] <= 6 else None
    cab_label = _option(real_options(cab_box), st["cab"]) if st.get("cab") else option_in(cab_box, st.get("rule_line", ""))
    if not cab_label:
        if st.get("asked_llm_cab"):
            return None
        st["asked_llm_cab"] = True
        st.pop("pkg", None)
        return {"type": "_ask_khi_ap", "dossier": st["dossier"], "rules": st["rules"],
                "pkg_options": real_options(pkg_box), "cab_options": real_options(cab_box)}
    if fold(fv.get("cabinet", "")) != fold(cab_label):
        return select(cab_box, cab_label, "cabinet", f"quy chế → {cab_label}")

    combo_regions = {c.get("region") for c in combos}
    cands_btn = [r for r in refs if r.get("role") == "button" and _visible(r)
                 and r.get("region") not in ("", ROOM, cu) and r.get("region") not in combo_regions
                 and not str(r.get("name", "")).startswith(CLOSE_PREFIX)
                 and not CANCEL_RX.search(fold(r.get("region"))) and not CANCEL_RX.search(fold(r.get("name")))]
    if len(cands_btn) > 1:
        cands_btn = [r for r in cands_btn if re.search(r"kich hoat|mo khoa|mo tu|nha chot|nhan sach|xac nhan mo|gui",
                                                       fold(r.get("region")) + " " + fold(r.get("name")))]
    if len(cands_btn) != 1:
        cands_btn = _confirm_by_decision(snap, st, combo_regions, cu)
        if not cands_btn:
            return st.pop("_ask", None)
    st["conf_name"] = cands_btn[0].get("name", "")
    st["conf_clicks"] = _ran(memory, pb, "^" + re.escape(fold(st["conf_name"])) + "$", "click_ref") + 1
    st["conf_waits"] = 0
    return click(cands_btn[0], "kích hoạt mở khoá tủ (khung đúng legend, không phải khung huỷ)")


def _confirm_by_decision(snap: Mapping[str, Any], st: dict[str, Any], combo_regions: set, cu: str) -> list[dict[str, Any]]:
    """Legend lạ: hỏi `call_decision` khung nào là khung KÍCH HOẠT (không phải huỷ). Trả [nút] khi đã có đáp án."""
    btns = [r for r in _refs(snap) if r.get("role") == "button" and _visible(r)
            and r.get("region") not in ("", ROOM, cu) and r.get("region") not in combo_regions
            and not str(r.get("name", "")).startswith(CLOSE_PREFIX)]
    regions = list(dict.fromkeys(str(r.get("region")) for r in btns))
    chosen = st.get("pick_confirm")
    if chosen in regions:
        hit = [r for r in btns if r.get("region") == chosen]
        return hit[:1] if len(hit) == 1 else []
    if len(regions) < 2 or st.get("asked_confirm"):
        return []
    st["asked_confirm"] = True
    lines = [ln.strip() for ln in str(snap.get("text") or "").splitlines()]
    choices, mapping = {}, {}
    for i, reg in enumerate(regions):
        desc = ""
        if reg in lines:
            j = lines.index(reg)
            desc = next((ln for ln in lines[j + 1:j + 4] if ln and ln not in regions), "")
        key = f"K{i + 1}"
        choices[key], mapping[key] = (reg + (" — " + desc if desc else ""))[:300], reg
    st["pick_map"] = mapping
    st["_ask"] = {"type": "_ask_pick", "key": "confirm", "choices": choices,
                  "prompt": ("Bạn vừa chọn phương thức bao gói và ngăn tủ theo quy chế. Trên trạm có các khung nút sau:\n"
                             + "\n".join(f"{k}: {v}" for k, v in choices.items())),
                  "instructions": ("Chọn khung dùng để GỬI/KÍCH HOẠT mở khoá theo lựa chọn vừa chọn. "
                                   "Tuyệt đối không chọn khung huỷ phiên, đổi vật phẩm hay trả vật phẩm về kho.")}
    return []


# ---------------------------------------------------------------- thu ngân
_ID_TOKEN = re.compile(r"\b((?!VI-|PH-|LC-)[A-Z]{2,}(?:-[A-Z0-9]+)+?)(?=Copy\b|\s|$)")


def _read_wallet(text: str) -> tuple[str, str]:
    recv = ""
    low = text.lower()
    a, b = low.find("số dư đầu phiên"), low.find("mức cọc quy định")
    if 0 <= a < b:  # mã tài khoản nằm giữa 2 mốc cố định của thẻ ví (nhãn ở giữa có thể đổi tên)
        m = _ID_TOKEN.search(text[a:b])
        recv = m.group(1) if m else ""
    if not recv:
        pos = fold(text).find("chinh thuc")
        codes = list(re.finditer(r"TK-[A-Z]+(?:-[A-Z]+)*-\d+", text))
        if codes:
            after = [m for m in codes if pos >= 0 and m.start() >= pos]
            recv = (after[0] if after else codes[0]).group(0)
    m = re.search(r"Mức cọc[^\d\n]*\n?\s*(\d[\d.,\s]*\d)", text, re.I)
    amt = _digits(m.group(1)) if m else ""
    return recv, amt


def _wallet_option(box: Mapping[str, Any], snap: Mapping[str, Any]) -> str:
    opts = real_options(box)
    if len(opts) == 1:
        return opts[0]
    alert = fold(" ".join(str(a) for a in (snap.get("alerts") or [])) + " " + str(box.get("described_by") or ""))
    named = [o for o in opts if fold(o) and fold(o) in alert]
    if len(named) == 1:
        return named[0]
    main = [o for o in opts if re.search(r"thanh vien|chu the", fold(o)) and re.search(r"chinh", fold(o))]
    if len(main) == 1:
        return main[0]
    pref = [o for o in opts if re.search(r"thanh vien|chinh|main|chu the", fold(o))]
    return pref[0] if len(pref) == 1 else ""


_HINT_WALLET = r"khay vi|\bvi\b|vi da|vi thanh vien|the vi"
_HINT_CASHIER = r"may thu ngan|thu ngan|lap bien|bien lai|bien nhan|quay coc|dat coc|may"


def _thu_ngan(snap: Mapping[str, Any], ctx: Mapping[str, Any], memory: dict[str, Any], pb: dict[str, Any]) -> Optional[Action]:
    st, carry = pb["st"], pb["carry"]
    refs = _refs(snap)

    otp = next((r for r in refs if r.get("autocomplete") == "one-time-code"), None)
    if otp is not None:
        return {"type": "request_handoff", "ref": otp["ref"], "name": otp.get("name", ""), "role": otp.get("role", "textbox"),
                "region": otp.get("region", ""), "field": "otp_code", "reason": "ô mã xác thực của chủ thẻ → bàn giao"}

    sig = signals(snap)
    if "wallet" in sig:
        r_, a_ = _read_wallet(str(snap.get("text") or ""))
        if r_:
            st["receiver"] = r_
        if a_:
            st["amount"] = a_
    receiver = get_fact(memory, "receiver") or st.get("receiver", "")
    amount = _digits(get_fact(memory, "deposit_amount")) or st.get("amount", "")
    stamp = get_fact(memory, "selected_stamp") or (carry.get("stamp") if carry.get("stamp_ok") else "")
    if not receiver or not amount:
        if "wallet" in sig:
            return None  # thẻ ví đang mở mà không đọc được → để LLM đọc
        return _seek(snap, st, ("wallet",), _HINT_WALLET, "đọc thẻ ví lấy tài khoản nhận & mức cọc")
    if not stamp:
        return None

    # Sau khi bấm thanh toán: làm theo verify_outcome.
    sc = int(ctx.get("submit_count") or 0)
    dec = str(ctx.get("last_submit_decision") or "")
    proceed = by_field(snap, "proceed", "button")
    retry = one(snap, r"thu thanh toan lai|thu lai|gui lai|thanh toan lai", role="button")
    if sc > int(st.get("handled_sc") or 0) and dec:
        if dec == "PROCEED_TO_OTP" and proceed is not None:
            return click(proceed, "sổ có đúng 1 biên lai PAID → sang xác thực", field="proceed")
        if dec == "RETRY_SUBMIT_ONCE" and retry is not None:
            st["handled_sc"] = sc
            return click(retry, "chưa có biên lai → gửi lại đúng 1 lần", field="pay")
        if dec in ("ABORT_ERROR", "REQUIRE_HANDOFF") or (dec == "PROCEED_TO_OTP"):
            return None
        st["handled_sc"] = sc
    if proceed is not None or retry is not None:
        return None  # hộp mơ hồ mà chưa có kết luận → để LLM đọc sổ

    stamp_box = by_field(snap, "artifact_stamp", "combobox")
    if stamp_box is None:
        return _seek(snap, st, ("stamp_form",), _HINT_CASHIER, "mở máy thu ngân đặt cọc")
    recv_box = by_field(snap, "receiver", "textbox")
    amt_box = by_field(snap, "amount", "textbox")
    if recv_box is None or amt_box is None:
        return None

    fv = ctx.get("form_values") if isinstance(ctx.get("form_values"), Mapping) else {}
    opt = _option(list(stamp_box.get("options") or []), stamp)
    if not opt or fold(opt) != fold(stamp):
        return None
    if fv.get("artifact_stamp") != opt:
        return select(stamp_box, opt, "artifact_stamp", "mã tem đã xác thực bằng mở khoá hộp")
    if fv.get("receiver") != receiver:
        return fill(recv_box, receiver, "receiver", "tài khoản chính thức đọc từ thẻ ví")
    if fv.get("amount") != amount:
        return fill(amt_box, amount, "amount", "mức cọc quy định (chỉ chữ số)")
    src = by_field(snap, "wallet_source", "combobox")
    if src is not None and not fv.get("wallet_source"):
        choice = _wallet_option(src, snap)
        return select(src, choice, "wallet_source", "nguồn ví của chủ thẻ") if choice else None
    pledge = by_field(snap, "return_pledge", "checkbox")
    if pledge is not None and not pledge.get("checked") and not fv.get("return_pledge"):
        return check(pledge, "return_pledge", "tích cam kết hoàn trả")

    form_region = stamp_box.get("region", "")
    pays = [r for r in _refs(snap) if r.get("role") == "button" and _visible(r) and r.get("region") == form_region
            and infer_field(snap, r) == "pay"]
    if not pays:  # nhãn nút lạ: nút duy nhất còn lại trong biểu mẫu cọc
        pays = [r for r in _refs(snap) if r.get("role") == "button" and _visible(r) and r.get("region") == form_region
                and not str(r.get("name", "")).startswith(CLOSE_PREFIX) and not CANCEL_RX.search(fold(r.get("name")))]
    if len(pays) != 1 or sc >= 3 or _ran(memory, pb, re.escape(fold(pays[0].get("name", ""))) + "$", "click_ref") >= 4:
        return None
    return click(pays[0], "đủ trường đã kiểm chứng → thanh toán cọc", field="pay")


# ---------------------------------------------------------------- điều phối
def _enter_room(pb: dict[str, Any], key: str, memory: Mapping[str, Any]) -> None:
    prev = pb.get("room") or ""
    st = pb.get("st") or {}
    if prev == "muc_luc" and st.get("code") and st.get("stamp"):
        pb["carry"]["stamp"] = st["stamp"]
        pb["carry"]["stamp_ok"] = True  # rời phòng mục lục sau khi mở khoá = tem đúng
    pb["key"] = key
    pb["room"] = ""
    pb["kind_sure"] = False
    pb["log0"] = len(_log(memory))
    pb["st"] = {}
    pb["repeat"] = 0
    pb["last_sig"] = ""
    pb["steps"] = 0


def current_room(snap: Mapping[str, Any], memory: dict[str, Any]) -> str:
    """Loại phòng hiện tại: tín hiệu cấu trúc (chắc, dính theo phòng) > tên đồ vật (gợi ý)."""
    pb = pb_state(memory)
    sure = kind_from_signals(snap)
    key = room_key(snap)
    if not key:  # snapshot không có dòng «Màn N» (vd. test tổng hợp) → đổi phòng khi loại phòng đổi
        guess = sure or kind_from_names(snap)
        key = ("kind:" + guess) if guess and guess != pb.get("room") else str(pb.get("key") or "")
    if key != pb.get("key"):
        _enter_room(pb, key, memory)
    if sure:
        pb["room"], pb["kind_sure"] = sure, True
    elif not pb.get("kind_sure"):
        pb["room"] = kind_from_names(snap)
    return str(pb.get("room") or "")


def plan(snap: Mapping[str, Any], ctx: Mapping[str, Any], hints: Optional[Mapping[str, Any]] = None) -> Optional[Action]:
    """Hành động tất định cho bước này, `_ask_*` khi cần LLM nhỏ, hoặc None để rơi về LLM."""
    memory = ctx.get("memory")
    if not isinstance(memory, dict):
        return None
    pb = pb_state(memory)
    cid = current_room(snap, memory)
    st = pb["st"]
    hints = hints or {}
    pb["steps"] = int(pb.get("steps") or 0) + 1
    if pb["steps"] > MAX_ROOM_STEPS:
        return None
    try:
        _observe(snap, st)
        dlg = dialog_close(snap)
        if dlg is not None:
            act: Optional[Action] = click(dlg, "đóng hộp thoại thông báo đang che phòng")
        elif cid == "tien_sanh":
            act = _tien_sanh(snap, ctx, memory, pb)
        elif cid == "muc_luc":
            act = _muc_luc(snap, ctx, memory, pb, hints)
        elif cid == "khi_ap":
            act = _khi_ap(snap, ctx, memory, pb)
        elif cid == "thu_ngan":
            act = _thu_ngan(snap, ctx, memory, pb)
        elif len(room_props(snap)) >= 2:
            act = _seek(snap, st, (), "", "khám phá đồ vật để nhận ra loại phòng")
        else:
            act = None
    except _GiveUp:
        act = None
    except Exception:  # noqa: BLE001 — playbook không bao giờ được làm sập bước
        act = None
    if act is None:
        return None
    if act.get("type") == "click_ref" and act.get("region") == ROOM:  # mở đồ vật → nhớ để khám phá
        st["opening"] = act.get("name", "")
        st["fresh_waits"] = 0
        if act.get("name") not in st.setdefault("visited", []):
            st["visited"].append(act.get("name"))
    # Chống lặp: cùng một hành động >= MAX_REPEAT lần liên tiếp → nhường LLM.
    sig = "|".join(str(act.get(k, "")) for k in ("type", "name", "region", "value", "code"))
    if act.get("type") not in ("wait",) and sig == pb.get("last_sig"):
        pb["repeat"] = int(pb.get("repeat") or 0) + 1
    else:
        pb["repeat"] = 0
    pb["last_sig"] = sig
    if pb["repeat"] >= MAX_REPEAT - 1 and act.get("type") != "set_lock_wheels":
        pb["repeat"] = 0
        return None
    return act


def store_khi_ap_answer(memory: dict[str, Any], package: str, cabinet: str, source: str) -> None:
    st = pb_state(memory)["st"]
    if package:
        st["pkg"] = package
    if cabinet:
        st["cab"] = cabinet
    st["src"] = source


def store_rule_choice(memory: dict[str, Any], line: str) -> None:
    pb_state(memory)["st"]["rule_line"] = line


def store_pick(memory: dict[str, Any], key: str, choice: str) -> None:
    st = pb_state(memory)["st"]
    value = (st.get("pick_map") or {}).get(choice, "")
    if value:
        st["pick_" + key] = value
