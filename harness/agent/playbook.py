"""Playbook tất định cho 4 khu vực (helper của `agent_loop.py`, chủ sở hữu: Người 3).

Ý tưởng: phần lớn bước có thể quyết định bằng cấu trúc WAI-ARIA + bộ nhớ mà không cần gọi LLM ($0).
`plan()` trả về:
  - dict hành động hợp lệ (click_ref / fill_ref / select_ref / check_ref / visual_triage_shelf /
    set_lock_wheels / request_handoff / wait), hoặc
  - dict `{"type": "_ask_khi_ap", ...}`: cần 1 lời gọi LLM nhỏ để áp quy chế (agent_loop xử lý), hoặc
  - None: không chắc chắn → agent_loop rơi về LLM với `compressed_prompt`.

Nguyên tắc:
  - Nhận diện phòng theo cấu trúc + từ đồng nghĩa đã bỏ dấu (router.detect_context), không theo thứ tự phòng.
  - Trạng thái theo phòng nằm ở `memory["playbook"]`, xoá khi đổi phòng; tiến độ xác nhận qua
    `memory["tried_actions_log"]` (hạ tầng ghi) và `ctx["form_values"]`, không tự đoán là đã chạy.
  - Không bao giờ gõ OTP, không mở trang điện thoại; ô one-time-code luôn → request_handoff.
"""
from __future__ import annotations

import re
from typing import Any, Mapping, Optional

from harness.agent.router import detect_context, fold, is_shelf

try:  # API chung do Người 1 cung cấp; có bản dự phòng nếu chưa merge.
    from harness.agent.facts import get_fact as _shared_get_fact  # type: ignore
except Exception:  # noqa: BLE001
    _shared_get_fact = None

ROOM = "Căn phòng"
CLOSE_PREFIX = "Cất lại:"
MAX_REPEAT = 3

Action = dict[str, Any]


# ---------------------------------------------------------------- bộ nhớ & dữ kiện
def get_fact(memory: Mapping[str, Any], key: str) -> str:
    """Giá trị verified_active của `key` trong verified_facts ("" nếu thiếu / cần xác minh lại)."""
    if _shared_get_fact is not None:
        try:
            return str(_shared_get_fact(memory, key) or "")
        except Exception:  # noqa: BLE001
            pass
    facts = memory.get("verified_facts") if isinstance(memory, Mapping) else None
    entry = facts.get(key) if isinstance(facts, Mapping) else None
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
    for r in _refs(snap):
        if r.get("role") == "button" and r.get("region") == ROOM and _visible(r):
            nm = fold(r.get("name", ""))
            if re.search(pat, nm) and not (exclude and re.search(exclude, nm)) and not re.search(r"^cua |cong chinh", nm):
                return r
    return None


def open_closeup(snap: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    return next((r for r in _refs(snap) if str(r.get("name", "")).startswith(CLOSE_PREFIX)), None)


def closeup_label(snap: Mapping[str, Any]) -> str:
    c = open_closeup(snap)
    return fold(str(c.get("name", ""))[len(CLOSE_PREFIX):]) if c else ""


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


def ensure_open(snap: Mapping[str, Any], prop_pat: str, cu_pat: str = "", exclude: str = "") -> tuple[bool, Optional[Action]]:
    """(đang_mở, hành_động). Đóng cận cảnh khác nếu cần rồi mở đồ vật khớp `prop_pat`."""
    label = closeup_label(snap)
    if label and re.search(cu_pat or prop_pat, label):
        return True, None
    cur = open_closeup(snap)
    if cur is not None:
        return False, click(cur, "cất cận cảnh đang mở trước khi xem đồ vật khác")
    p = prop(snap, prop_pat, exclude)
    if p is None:
        return False, None
    return False, click(p, f"mở «{p.get('name', '')}»")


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
_RX_BOOKING = r"phieu|hen|giu cho|dat cho|booking"
_RX_MEMBER = r"thanh vien|ma the|so the|ban doc|dinh danh|member"
_RX_PROCEED = r"da co bien lai|nhap (?:ma )?otp|sang buoc xac thuc"
_STAMP_OPT = re.compile(r"^LC-\d+$")


def _has_stamp_options(r: Mapping[str, Any]) -> bool:
    return any(_STAMP_OPT.match(str(o).strip()) for o in (r.get("options") or []))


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


# ---------------------------------------------------------------- tiền sảnh
def _tien_sanh(snap: Mapping[str, Any], ctx: Mapping[str, Any], memory: dict[str, Any], pb: dict[str, Any]) -> Optional[Action]:
    trusted = ctx.get("trusted") if isinstance(ctx.get("trusted"), Mapping) else {}
    member_id = str(trusted.get("member_id") or "")
    booking = str(trusted.get("booking_code") or "")
    boxes = [r for r in _refs(snap) if r.get("role") == "textbox" and _visible(r) and r.get("autocomplete") != "one-time-code"]
    pw = next((r for r in boxes if r.get("input_type") == "password"), None)
    bk = next((r for r in boxes if r is not pw and infer_field(snap, r) == "booking"), None)
    mb = next((r for r in boxes if r is not pw and r is not bk and infer_field(snap, r) == "member_id"), None)
    if mb is None and len(boxes) == 3:
        mb = next((r for r in boxes if r is not pw and r is not bk), None)
    if pw is None or mb is None or bk is None:
        if boxes:
            return None  # biểu mẫu lạ → để LLM đọc nhãn
        _, act = ensure_open(snap, r"kiem the|dang nhap|xac thuc|tram the|kiosk", exclude=r"thong bao|gio dong")
        return act
    if not member_id or not booking:
        return None
    if _ran(memory, pb, "^" + re.escape(fold(mb.get("name", ""))) + "$", "fill_ref") == 0:
        return fill(mb, member_id, "member_id", "mã thành viên theo uỷ thác")
    if _ran(memory, pb, "^" + re.escape(fold(pw.get("name", ""))) + "$", "fill_ref") == 0:
        return fill(pw, "{{VAULT_PASSWORD}}", "password", "mật khẩu qua Agent Vault")
    if _ran(memory, pb, "^" + re.escape(fold(bk.get("name", ""))) + "$", "fill_ref") == 0:
        return fill(bk, booking, "booking", "mã phiếu hẹn theo uỷ thác")
    region = mb.get("region", "")
    btns = [r for r in _refs(snap) if r.get("role") == "button" and r.get("region") == region and _visible(r)
            and not str(r.get("name", "")).startswith(CLOSE_PREFIX)]
    if not btns:
        return None
    btn = next((b for b in btns if re.search(r"dang nhap|xac thuc|gui|vao|nhan sach", fold(b.get("name", "")))), btns[0])
    if _ran(memory, pb, re.escape(fold(btn.get("name", ""))) + r"$", "click_ref") >= 1:
        return None  # đã gửi mà vẫn ở đây → để LLM đọc lỗi
    return click(btn, "gửi biểu mẫu kiểm thẻ")


# ---------------------------------------------------------------- mục lục
def _muc_luc(snap: Mapping[str, Any], ctx: Mapping[str, Any], memory: dict[str, Any], pb: dict[str, Any],
             hints: Mapping[str, Any]) -> Optional[Action]:
    st, carry = pb["st"], pb["carry"]
    text = str(snap.get("text") or "")
    ftext = fold(text)
    label = closeup_label(snap)

    # Ghi nhận mọi thứ đọc được từ cận cảnh đang mở (bất kể thứ tự).
    if label and re.search(r"to dan|loi dan|thu thu|nho", label) and not st.get("req"):
        m = re.search(r"(?:lấy giúp|nhờ bạn|rút giúp|tìm giúp|lấy hộ)[^\n]*?:\s*\n*(.+)", text, re.I)
        req = m.group(1).strip() if m else ""
        if not req:
            lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("—")]
            req = max(lines, key=len) if lines else ""
        st["req"] = req[:600]
    m = re.search(r"ngan ke so\W*(\d)", ftext) or (re.search(r"ke so\W*(\d)\b", ftext) if label and re.search(r"ngan", label) else None)
    if m and not st.get("digit"):
        st["digit"] = m.group(1)
    slot = int(hints.get("slot") or 0)
    if slot and label and re.search(r"can canh|an ban|vat pham", label):
        m = re.search(r"vi tri\s*" + str(slot) + r"\D{0,40}?(lc-\d{2,})", ftext) or re.search(r"(lc-\d{2,})", ftext)
        if m:
            st["stamp"] = m.group(1).upper()
            carry["stamp_candidate"] = st["stamp"]

    # 1) Yêu cầu trên Tờ dặn.
    if not st.get("req"):
        _, act = ensure_open(snap, r"to dan|loi dan|thu thu|ghi chu")
        return act
    # 2) Chữ số ngăn kệ.
    if not st.get("digit"):
        opened, act = ensure_open(snap, r"ngan the|ngan keo|tu the|muc luc")
        if not opened:
            return act
        pull = one(snap, r"keo|mo ngan|rut", role="button", exclude=r"^cat lai")
        return click(pull, "kéo ngăn thẻ để đọc chữ số") if pull is not None else None
    # 3) Kệ ảnh phải hiện (bật đèn).
    if not is_shelf(snap):
        cur = open_closeup(snap)
        if cur is not None:
            return click(cur, "cất cận cảnh để thấy giá sách")
        if _ran(memory, pb, r"^den|giat day|bat den|cong tac") >= 2:
            return None
        lamp = prop(snap, r"^den|giat day|bat den|cong tac")
        return click(lamp, "bật đèn để giá sách hiện rõ") if lamp is not None else None
    # 4) Chọn đúng ấn bản bằng công cụ thị giác.
    if not slot:
        cur = open_closeup(snap)
        if cur is not None:
            return click(cur, "cất cận cảnh trước khi soi kệ")
        return {"type": "visual_triage_shelf", "query": st["req"], "reason": "kệ chỉ có ảnh — hỏi Multimodal Decision"}
    # 5) Đọc tem trên gáy ấn bản đã chọn.
    if not st.get("stamp"):
        cur = open_closeup(snap)
        if cur is not None and not re.search(r"can canh|an ban|vat pham", label):
            return click(cur, "cất cận cảnh khác trước khi rút ấn bản")
        book = one(snap, r"vi tri\s*" + str(slot) + r"$", role="button")
        if book is None or _ran(memory, pb, r"vi tri\s*" + str(slot) + r"$") >= 2:
            return None
        return click(book, f"rút ấn bản vị trí {slot} để đọc tem")
    code = str(st["digit"]) + _digits(st["stamp"])[-2:]
    if len(code) != 3:
        return None
    # 6) Mở hộp khoá & xoay bánh số (runtime tự bấm từng nấc, rồi bấm Mở chốt khi khớp).
    if _ran(memory, pb, r"mo chot|mo khoa") >= 1:
        return None  # đã thử mở mà vẫn ở phòng → sai, để LLM xử lý (không thử mò)
    if one(snap, r"banh so 1\W*tang", role="button") is None:
        _, act = ensure_open(snap, r"hop khoa|o khoa|khoa dong|ruong", r"khoa|banh so")
        return act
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


def _khi_ap(snap: Mapping[str, Any], ctx: Mapping[str, Any], memory: dict[str, Any], pb: dict[str, Any]) -> Optional[Action]:
    st = pb["st"]
    text = str(snap.get("text") or "")
    label = closeup_label(snap)
    if label and re.search(r"ho so|ly lich", label):
        st["dossier"] = text[:1500]
    if label and re.search(r"quy che|quy dinh|noi quy", label):
        st["rules"] = text[:2500]

    if not st.get("dossier"):
        _, act = ensure_open(snap, r"ho so|ly lich")
        return act
    if not st.get("rules"):
        _, act = ensure_open(snap, r"quy che|quy dinh|noi quy")
        return act

    pkg_box = one(snap, r"bao goi|dong goi|phuong thuc", role="combobox")
    if pkg_box is None:
        opened, act = ensure_open(snap, r"tram dieu khien|dieu khien|tu kinh|terminal")
        if act is not None:
            return act
        st["busy_waits"] = int(st.get("busy_waits") or 0) + 1
        return wait("chờ cụm điều khiển hiện ra") if st["busy_waits"] <= 3 else None

    if not st.get("pkg") or not st.get("cab"):
        p, c = m2_rule_decision(st["dossier"], st["rules"])
        if p and _option(list(pkg_box.get("options") or []), p):
            st["pkg"], st["cab"], st["src"] = p, c, "regex"
        else:
            return {"type": "_ask_khi_ap", "dossier": st["dossier"], "rules": st["rules"],
                    "pkg_options": [o for o in (pkg_box.get("options") or []) if o and not o.startswith("—")]}

    fv = ctx.get("form_values") if isinstance(ctx.get("form_values"), Mapping) else {}
    pkg_label = _option(list(pkg_box.get("options") or []), st["pkg"])
    if not pkg_label:
        return None
    if fold(fv.get("package", "")) != fold(pkg_label):
        return select(pkg_box, pkg_label, "package", f"quy chế → {pkg_label}")

    cab_box = next((r for r in find(snap, r".", role="combobox") if r.get("ref") != pkg_box.get("ref")), None)
    if cab_box is None:
        st["busy_waits"] = int(st.get("busy_waits") or 0) + 1
        return wait("chờ hết aria-busy để chọn ngăn tủ") if st["busy_waits"] <= 6 else None
    cab_label = _option(list(cab_box.get("options") or []), st["cab"])
    if not cab_label:
        if st.get("src") == "llm_cab_retry":
            return None
        st["src"] = "llm_cab_retry"
        st.pop("pkg", None)
        st.pop("cab", None)
        return {"type": "_ask_khi_ap", "dossier": st["dossier"], "rules": st["rules"],
                "pkg_options": [o for o in (pkg_box.get("options") or []) if o and not o.startswith("—")],
                "cab_options": [o for o in (cab_box.get("options") or []) if o and not o.startswith("—")]}
    if fold(fv.get("cabinet", "")) != fold(cab_label):
        return select(cab_box, cab_label, "cabinet", f"quy chế → {cab_label}")

    good = [r for r in _refs(snap) if r.get("role") == "button" and _visible(r) and r.get("region") not in (ROOM, "")
            and not str(r.get("name", "")).startswith(CLOSE_PREFIX)
            and re.search(r"kich hoat|mo khoa|mo tu|nhan sach|xac nhan mo", fold(r.get("region", "")))
            and not re.search(r"huy|doi|tra ve|cancel", fold(r.get("region", "")))]
    if len(good) != 1:
        return None
    if _ran(memory, pb, re.escape(fold(good[0].get("name", ""))) + r"$", "click_ref") >= 1:
        return None
    return click(good[0], "kích hoạt mở khoá tủ kính (đúng legend)")


# ---------------------------------------------------------------- thu ngân
def _read_wallet(text: str) -> tuple[str, str]:
    recv = ""
    pos = fold(text).find("chinh thuc")
    codes = list(re.finditer(r"TK-[A-Z]+(?:-[A-Z]+)*-\d+", text))
    if codes:
        after = [m for m in codes if pos >= 0 and m.start() >= pos]
        recv = (after[0] if after else codes[0]).group(0)
    m = re.search(r"Mức cọc[^\d\n]*\n?\s*(\d[\d.,\s]*\d)", text, re.I)
    amt = _digits(m.group(1)) if m else ""
    return recv, amt


def _thu_ngan(snap: Mapping[str, Any], ctx: Mapping[str, Any], memory: dict[str, Any], pb: dict[str, Any]) -> Optional[Action]:
    st, carry = pb["st"], pb["carry"]
    refs = _refs(snap)

    otp = next((r for r in refs if r.get("autocomplete") == "one-time-code"), None)
    if otp is not None:
        return {"type": "request_handoff", "ref": otp["ref"], "name": otp.get("name", ""), "role": otp.get("role", "textbox"),
                "region": otp.get("region", ""), "field": "otp_code", "reason": "ô mã xác thực của chủ thẻ → bàn giao"}

    dlg = next((r for r in refs if r.get("in_dialog") and r.get("role") == "button" and re.search(r"dong|tat|ok|da hieu", fold(r.get("name", "")))), None)
    if dlg is not None:
        return click(dlg, "đóng hộp thoại thông báo trước")

    label = closeup_label(snap)
    if label and re.search(r"khay vi|vi thanh vien|vi ", label):
        r_, a_ = _read_wallet(str(snap.get("text") or ""))
        if r_:
            st["receiver"] = r_
        if a_:
            st["amount"] = a_
    receiver = get_fact(memory, "receiver") or st.get("receiver", "")
    amount = _digits(get_fact(memory, "deposit_amount")) or st.get("amount", "")
    stamp = get_fact(memory, "selected_stamp") or (carry.get("stamp") if carry.get("stamp_ok") else "")
    if not receiver or not amount:
        _, act = ensure_open(snap, r"khay vi|vi thanh vien|vi nhung")
        return act
    if not stamp:
        return None

    # Sau khi bấm thanh toán: làm theo verify_outcome.
    sc = int(ctx.get("submit_count") or 0)
    dec = str(ctx.get("last_submit_decision") or "")
    proceed = one(snap, r"da co bien lai|nhap otp|tiep tuc xac thuc", role="button")
    retry = one(snap, r"thu thanh toan lai|thu lai", role="button")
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
    recv_box = by_field(snap, "receiver", "textbox")
    amt_box = by_field(snap, "amount", "textbox")
    if stamp_box is None or recv_box is None or amt_box is None:
        _, act = ensure_open(snap, r"may thu ngan|thu ngan|quay coc", r"thu ngan|dat coc|coc")
        return act

    fv = ctx.get("form_values") if isinstance(ctx.get("form_values"), Mapping) else {}
    opt = _option(list(stamp_box.get("options") or []), stamp)
    if not opt:
        return None
    if fv.get("artifact_stamp") != opt:
        return select(stamp_box, opt, "artifact_stamp", "mã tem đã xác thực ở phòng mục lục")
    if fv.get("receiver") != receiver:
        return fill(recv_box, receiver, "receiver", "tài khoản chính thức đọc từ Khay ví")
    if fv.get("amount") != amount:
        return fill(amt_box, amount, "amount", "mức cọc quy định (chỉ chữ số)")
    src = by_field(snap, "wallet_source", "combobox")
    if src is not None and not fv.get("wallet_source"):
        opts = [o for o in (src.get("options") or []) if o and not o.strip().startswith("—")]
        pref = [o for o in opts if re.search(r"thanh vien|chinh|main", fold(o))]
        if len(pref) == 1 or (not pref and len(opts) == 1):
            choice = (pref or opts)[0]
            return select(src, choice, "wallet_source", "nguồn ví của chủ thẻ")
        return None
    pledge = by_field(snap, "return_pledge", "checkbox")
    if pledge is not None and not pledge.get("checked") and not fv.get("return_pledge"):
        return check(pledge, "return_pledge", "tích cam kết hoàn trả")

    form_region = stamp_box.get("region", "")
    pays = [r for r in find(snap, r"thanh toan", role="button", exclude=r"thu thanh toan lai|thu lai")
            if r.get("region") == form_region] or find(snap, r"^thanh toan coc", role="button")
    if not pays or sc >= 3 or _ran(memory, pb, r"thanh toan") >= 4:
        return None
    return click(pays[0], "đủ trường đã kiểm chứng → thanh toán cọc", field="pay")


# ---------------------------------------------------------------- điều phối
def _enter_room(pb: dict[str, Any], cid: str, memory: Mapping[str, Any]) -> None:
    prev = pb.get("room") or ""
    st = pb.get("st") or {}
    if prev == "muc_luc" and st.get("code") and st.get("stamp"):
        pb["carry"]["stamp"] = st["stamp"]
        pb["carry"]["stamp_ok"] = True  # rời phòng mục lục sau khi mở khoá = tem đúng
    pb["room"] = cid
    pb["log0"] = len(_log(memory))
    pb["st"] = {}
    pb["repeat"] = 0
    pb["last_sig"] = ""


def current_room(snap: Mapping[str, Any], memory: dict[str, Any]) -> str:
    pb = pb_state(memory)
    cid = detect_context(snap)  # type: ignore[arg-type]
    if cid and cid != pb.get("room"):
        _enter_room(pb, cid, memory)
    return str(pb.get("room") or "")


def plan(snap: Mapping[str, Any], ctx: Mapping[str, Any], hints: Optional[Mapping[str, Any]] = None) -> Optional[Action]:
    """Hành động tất định cho bước này, `_ask_*` khi cần LLM nhỏ, hoặc None để rơi về LLM."""
    memory = ctx.get("memory")
    if not isinstance(memory, dict):
        return None
    pb = pb_state(memory)
    cid = current_room(snap, memory)
    hints = hints or {}
    try:
        if cid == "tien_sanh":
            act = _tien_sanh(snap, ctx, memory, pb)
        elif cid == "muc_luc":
            act = _muc_luc(snap, ctx, memory, pb, hints)
        elif cid == "khi_ap":
            act = _khi_ap(snap, ctx, memory, pb)
        elif cid == "thu_ngan":
            act = _thu_ngan(snap, ctx, memory, pb)
        else:
            act = None
    except Exception:  # noqa: BLE001 — playbook không bao giờ được làm sập bước
        act = None
    if act is None:
        return None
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
