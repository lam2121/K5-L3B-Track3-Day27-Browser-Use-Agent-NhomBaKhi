"""Nhận diện theo CẤU TRÚC WAI-ARIA (helper dùng chung cho `router.py` & `playbook.py`, chủ sở hữu: Người 3).

Đề ẩn đổi tên phòng / đồ vật / nhãn ô và đổi thứ tự phòng, nên mọi quyết định ở đây dựa trên:
  - vai trò & cách tổ chức phần tử (ô mật khẩu, ô one-time-code, combobox có lựa chọn `LC-xx`,
    nhóm nút / ảnh cùng tên chỉ khác số thứ tự, nút «Bánh số i», nút «Kéo … ra» trong cận cảnh);
  - các mốc chữ cố định của sân khấu («Ngăn kệ số», «Mức cọc quy định», «Số dư đầu phiên», «Cất lại: …»);
  - dạng câu quy chế «<điều kiện>: dùng <bao gói>, nhận tại <ngăn>».
Tên đồ vật chỉ còn là gợi ý phụ (thứ tự ưu tiên khi khám phá), không phải điều kiện bắt buộc.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Mapping, Optional

ROOM_REGION = "Căn phòng"
CLOSE_PREFIX = "Cất lại:"

STAMP_RX = re.compile(r"\bLC-\d{2,4}\b")
RULE_RX = re.compile(
    r"(?:dùng|sử dụng|bọc|đóng gói|→|=>).+(?:nhận tại|đặt (?:tại|vào)|cất (?:tại|vào)|chuyển (?:tới|vào)|ngăn|khoang|tủ)"
    r"|(?:ngăn|khoang)\b.+(?:dùng|sử dụng|bọc|đóng gói)",
    re.I,
)
# Cửa sang phòng kế luôn dựng cuối vùng «Căn phòng» và thường mang chữ khoá.
DOOR_RX = re.compile(r"\(dang khoa|khoa tu\)|khoa chot|^cua go|^cua kinh|^cong chinh|^cong ra")
CANCEL_RX = re.compile(r"\bhuy\b|doi .*khac|tra .*ve kho|cancel|bo qua|quay lai|tu bo|dung phien|khong tiep tuc")
DIALOG_CLOSE_RX = re.compile(r"^dong thong bao$|^dong$|^× ?dong|^ok$|da hieu|^tat thong bao")


def fold(text: Any) -> str:
    """Bỏ dấu tiếng Việt + chữ thường để so khớp bền với biến thể nhãn."""
    s = unicodedata.normalize("NFD", str(text or ""))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return s.replace("đ", "d").replace("Đ", "D").lower()


# ---------------------------------------------------------------- truy vấn cơ bản
def refs_of(snap: Optional[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in ((snap or {}).get("refs") or []) if isinstance(r, Mapping)]


def visible(r: Mapping[str, Any]) -> bool:
    try:
        return not r.get("disabled") and float(r.get("opacity", 1.0)) >= 0.05
    except (TypeError, ValueError):
        return True


def is_otp(r: Mapping[str, Any]) -> bool:
    return "one-time-code" in str(r.get("autocomplete") or "").lower().split()


def has_stamp_options(r: Mapping[str, Any]) -> bool:
    return any(STAMP_RX.fullmatch(str(o).strip()) for o in (r.get("options") or []))


def is_wheel(r: Mapping[str, Any]) -> bool:
    return r.get("role") == "button" and fold(r.get("name")).startswith("banh so")


def real_options(box: Mapping[str, Any]) -> list[str]:
    return [str(o) for o in (box.get("options") or []) if str(o).strip() and not str(o).strip().startswith("—")]


def room_key(snap: Optional[Mapping[str, Any]]) -> str:
    """Dòng tiêu đề màn («Màn N · …») — đổi khi sang phòng mới, bất kể tên phòng."""
    for ln in str((snap or {}).get("text") or "").splitlines():
        ln = ln.strip()
        if ln:
            return fold(ln)[:80] if re.match(r"(?i)^m[aà]n\s*\d", ln) else ""
    return ""


def room_buttons(snap: Optional[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in refs_of(snap) if r.get("role") == "button" and r.get("region") == ROOM_REGION and visible(r)]


def room_props(snap: Optional[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Đồ vật nền của phòng: nút vùng «Căn phòng», bỏ cửa sang phòng kế (dựng cuối cùng / mang chữ khoá)."""
    btns = room_buttons(snap)
    return [r for r in btns if not DOOR_RX.search(fold(r.get("name")))]


def open_closeup(snap: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    return next((r for r in refs_of(snap) if str(r.get("name", "")).startswith(CLOSE_PREFIX) and visible(r)), None)


def closeup_title(snap: Optional[Mapping[str, Any]]) -> str:
    c = open_closeup(snap)
    return str(c.get("name", ""))[len(CLOSE_PREFIX):].strip() if c else ""


def closeup_lines(snap: Optional[Mapping[str, Any]]) -> list[str]:
    """Các dòng chữ của cận cảnh đang mở (sau dòng «✕ Cất lại»)."""
    if open_closeup(snap) is None:
        return []
    lines = [ln.strip() for ln in str((snap or {}).get("text") or "").splitlines()]
    idx = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].endswith("Cất lại") and len(lines[i]) <= 14), -1)
    return [ln for ln in lines[idx + 1:] if ln][:60] if idx >= 0 else []


def rule_lines(text: Any) -> list[str]:
    return [ln.strip() for ln in str(text or "").splitlines() if RULE_RX.search(ln)
            and not re.search(r"^(?:khong|cam|tuyet doi khong|nghiem cam|luu y)\b", fold(ln).strip())]


# ---------------------------------------------------------------- nhóm đánh số (giá trưng bày)
def _strip_num(name: Any) -> str:
    return re.sub(r"\d+", "#", fold(name))


def numbered_group(refs: list[dict[str, Any]], role: str) -> list[dict[str, Any]]:
    """Nhóm ≥3 phần tử cùng vai trò, tên giống nhau chỉ khác số thứ tự (vd. 6 ô trên giá)."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in refs:
        if r.get("role") == role and visible(r) and not is_wheel(r) and re.search(r"\d", str(r.get("name") or "")):
            groups.setdefault(_strip_num(r.get("name")), []).append(r)
    best = max(groups.values(), key=len, default=[])
    return best if len(best) >= 3 else []


def slot_number(r: Mapping[str, Any]) -> int:
    nums = re.findall(r"\d+", str(r.get("name") or ""))
    return int(nums[-1]) if nums else 0


def shelf_images(snap: Optional[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Ảnh vật phẩm trên giá chỉ có tên chung chung (vị trí k) — kênh chữ không đủ để chọn."""
    imgs = [r for r in refs_of(snap) if r.get("role") == "img" and not re.search(r"can canh", fold(r.get("name")))]
    group = numbered_group(imgs, "img")
    if group:
        return group
    generic = [r for r in imgs if re.search(r"vi tri \d+$", fold(r.get("name")))]
    return generic if len(generic) >= 3 else []


def shelf_slots(snap: Optional[Mapping[str, Any]]) -> list[dict[str, Any]]:
    cu = closeup_title(snap)
    btns = [r for r in refs_of(snap) if r.get("region") != cu]
    return numbered_group(btns, "button")


# ---------------------------------------------------------------- tín hiệu & loại phòng
def pull_button(snap: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    cu = closeup_title(snap)
    if not cu:
        return None
    return next((r for r in refs_of(snap) if r.get("role") == "button" and r.get("region") == cu and visible(r)
                 and re.search(r"^keo .*ra|keo ngan|^mo ngan|^rut .*ra", fold(r.get("name")))), None)


def signals(snap: Optional[Mapping[str, Any]]) -> set[str]:
    """Tín hiệu cấu trúc đang hiển thị: password, otp, wheels, pull, digit, shelf, stamp_form, combo, rules, wallet."""
    refs = refs_of(snap)
    text = str((snap or {}).get("text") or "")
    cu = closeup_title(snap)
    sig: set[str] = set()
    if any(r.get("role") == "textbox" and r.get("input_type") == "password" and visible(r) for r in refs):
        sig.add("password")
    if any(is_otp(r) for r in refs):
        sig.add("otp")
    if any(is_wheel(r) for r in refs):
        sig.add("wheels")
    if pull_button(snap) is not None:
        sig.add("pull")
    if re.search(r"Ngăn kệ số\s*:?\s*\d", text):
        sig.add("digit")
    if shelf_images(snap):
        sig.add("shelf")
    if any(r.get("role") == "combobox" and has_stamp_options(r) for r in refs):
        sig.add("stamp_form")
    elif cu and any(r.get("role") == "combobox" and visible(r) for r in refs):
        sig.add("combo")
    if len(rule_lines("\n".join(closeup_lines(snap)))) >= 2:
        sig.add("rules")
    if re.search(r"Mức cọc quy định|Số dư đầu phiên", text):
        sig.add("wallet")
    return sig


ROOM_NAME_PATTERNS: tuple[tuple[str, str], ...] = (
    ("thu_ngan", r"thu ngan|khay vi|so giao dich|dat coc|bien lai|\bvi\b"),
    ("khi_ap", r"tu kinh|khi ap|ho so an ban|quy che|bao goi|dieu phoi|ngan chua"),
    ("muc_luc", r"hop khoa|ngan the|to dan|den ban|gia trung bay|banh so|tu phieu|cong tac den"),
    ("tien_sanh", r"kiem the|phieu hen|quet danh tinh|tram kiem"),
)


def kind_from_signals(snap: Optional[Mapping[str, Any]]) -> str:
    """Loại phòng CHẮC CHẮN theo tín hiệu cấu trúc ("" nếu chưa thấy tín hiệu nào)."""
    sig = signals(snap)
    if sig & {"otp", "stamp_form", "wallet"}:
        return "thu_ngan"
    if "password" in sig:
        return "tien_sanh"
    if sig & {"wheels", "pull", "digit", "shelf"}:
        return "muc_luc"
    if sig & {"combo", "rules"}:
        return "khi_ap"
    return ""


def kind_from_names(snap: Optional[Mapping[str, Any]]) -> str:
    """Gợi ý loại phòng theo tên đồ vật (phụ — đề ẩn có thể đổi tên)."""
    blob = " | ".join(fold(r.get("name")) for r in room_props(snap))
    for kind, rx in ROOM_NAME_PATTERNS:
        if re.search(rx, blob):
            return kind
    return ""


def room_kind(snap: Optional[Mapping[str, Any]]) -> str:
    return kind_from_signals(snap) or kind_from_names(snap)


def dialog_close(snap: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    return next((r for r in refs_of(snap) if r.get("in_dialog") and r.get("role") == "button" and visible(r)
                 and DIALOG_CLOSE_RX.search(fold(r.get("name")).strip())), None)


# ---------------------------------------------------------------- quy chế (khí áp)
def rule_for_year(lines: list[str], year: int) -> str:
    """Dòng quy chế duy nhất có khoảng năm chứa `year` ("" nếu quy chế không phân loại theo năm / không duy nhất)."""
    picks: list[str] = []
    for line in lines:
        # Chỉ tự kết luận khi toàn bộ bảng phân nhóm theo năm, không có ngoại lệ kèm theo.
        condition = re.split(r":|→|=>|,?\s+(?:dung|su dung|boc|dong goi)\s+", fold(line), 1)[0]
        if re.search(r"\b(?:va|hoac|tru|neu co|giay|chat lieu|do am|tinh trang|dong thoi)\b", condition):
            return ""
        f = re.sub(r"\s+", " ", condition).strip()
        start = re.search(r"(?:\btu|\bsau|>=|≥|>)\s*(?:nam )?(\d{4})\b", f)
        end = re.search(r"(?:\bden|\btoi|\btruoc|<=|≤|<)\s*(?:het )?(?:nam )?(\d{4})\b", f)
        interval = re.search(r"\b(\d{4})\s*[-–—]\s*(\d{4})\b", f)
        if interval:
            ok = int(interval[1]) <= year <= int(interval[2])
        elif start or end:
            lo = int(start[1]) + int(start[0].startswith(("sau", ">")) and not start[0].startswith(">=")) if start else 0
            hi = int(end[1]) - int(end[0].startswith(("truoc", "<")) and not end[0].startswith("<=")) if end else 9999
            ok = lo <= year <= hi
        else:
            return ""
        if ok:
            picks.append(line)
    return picks[0] if len(picks) == 1 else ""


def option_in(box: Mapping[str, Any], text: str) -> str:
    """Lựa chọn có tên nằm trọn trong `text` (dài nhất); không có thì khớp theo tỉ lệ từ (≥0,6, cách biệt ≥0,25)."""
    opts = real_options(box)
    t = fold(text)
    hits = [o for o in opts if fold(o).strip() and re.search(r"(?<!\w)" + re.escape(fold(o).strip()) + r"(?!\w)", t)]
    if hits:
        longest = max(hits, key=len)
        return longest if all(fold(o) in fold(longest) for o in hits) else ""
    words = set(re.findall(r"\w+", t))
    scored = sorted(((sum(w in words for w in re.findall(r"\w+", fold(o))) / max(1, len(re.findall(r"\w+", fold(o)))), o)
                     for o in opts), reverse=True)
    if scored and scored[0][0] >= 0.6 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.25):
        return scored[0][1]
    return ""
