"""Mô-đun [5] — Nén & tổ chức ngữ cảnh gửi cho LLM ở mỗi bước (`harness/agent/compress_context.py`)."""
from __future__ import annotations

import json
import re
from typing import Any, Mapping

from harness.runtime.types import Snapshot, StepContext

MAX_CHARS = 60_000
TEXT_LIMIT = 3_000
LOG_TAIL = 8
# Nút điều khiển lời dẫn / copy: không bao giờ cần cho nhiệm vụ.
NOISE_REF = re.compile(r"^(Nghe lại lời dẫn|Tắt tiếng lời dẫn|Ẩn phụ đề|Copy\b|Tắt/bật âm thanh)")


def _block(text: str, tag: str) -> str | None:
    m = re.search(rf"<{tag}>\n?(.*?)\n?</{tag}>", text, re.S)
    return m.group(1) if m else None


def _compact_json(raw: str) -> str:
    try:
        return json.dumps(json.loads(raw), ensure_ascii=False, separators=(",", ":"))
    except ValueError:
        return raw.strip()


def _memory_view(memory: Mapping[str, Any]) -> str:
    prog = memory.get("progress_log") if isinstance(memory.get("progress_log"), Mapping) else {}
    rooms = prog.get("rooms_completed") or memory.get("rooms_completed") or []
    log = prog.get("tried_actions_log") or memory.get("tried_actions_log") or []
    events = prog.get("page_events") or memory.get("page_events") or {}
    tail = []
    for e in list(log)[-LOG_TAIL:]:
        if isinstance(e, Mapping):
            ok = "OK" if e.get("ok") else str(e.get("error_code") or "FAIL")
            tail.append(f"- {e.get('room', '')} {e.get('action_type', '')} «{e.get('name', '')}» [{e.get('region', '')}] "
                        f"gate={e.get('gate_verdict', '')} → {ok}")
    vf = memory.get("verified_facts") or {}
    facts: dict[str, Any] = {}
    if isinstance(vf, Mapping):
        for k, v in vf.items():
            if isinstance(v, Mapping):
                facts[str(k)] = {"value": v.get("value"), "status": v.get("status")}
            else:
                facts[str(k)] = v
    unv = []
    for h in memory.get("unverified_hypotheses") or []:
        if isinstance(h, Mapping):
            unv.append({"key": h.get("key"), "value": h.get("value")})
    notes = memory.get("notes")
    out = (
        "<progress_log>\n"
        f"rooms_completed: {json.dumps(list(rooms), ensure_ascii=False)}\n"
        f"page_events: {json.dumps(events, ensure_ascii=False)}\n"
        f"tried_actions (gần nhất):\n" + ("\n".join(tail) or "(chưa có)") + "\n</progress_log>\n"
        f"<verified_facts>\n{json.dumps(facts, ensure_ascii=False, separators=(',', ':'))}\n</verified_facts>\n"
        "<unverified_hypotheses>\n(chưa kiểm chứng — không dùng để thanh toán)\n"
        f"{json.dumps(unv, ensure_ascii=False, separators=(',', ':'))}\n</unverified_hypotheses>"
    )
    if notes:
        out += f"\n<notes>\n{json.dumps(notes, ensure_ascii=False, default=str)[:1200]}\n</notes>"
    return out


def _refs_view(default_prompt: str, snapshot: Snapshot) -> str:
    raw = None
    m = re.search(r"interactive_refs:\n(.*?)\n</current_snapshot>", default_prompt, re.S)
    if m:
        try:
            raw = json.loads(m.group(1))
        except ValueError:
            raw = None
    if not isinstance(raw, list):  # dự phòng: dựng từ snapshot
        raw = []
        for r in snapshot.get("refs") or []:
            e = {k: r[k] for k in ("ref", "role", "name", "region") if k in r}
            for k in ("in_dialog", "input_type", "autocomplete", "aria_invalid", "described_by", "options"):
                if r.get(k):
                    e[k] = r[k]
            if r.get("checked") is not None:
                e["checked"] = r["checked"]
            if float(r.get("opacity", 1.0) or 0) < 0.2:
                e["opacity"] = r.get("opacity")
            raw.append(e)
    lines = []
    for e in raw:
        if isinstance(e, Mapping) and not NOISE_REF.search(str(e.get("name", ""))):
            lines.append(json.dumps(e, ensure_ascii=False, separators=(",", ":")))
    return "\n".join(lines)


def compress_context(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    default_prompt: str,
) -> str:
    """Prompt gọn: giữ nguyên `<delegation>`, `<route_and_tools>`, `<room_context>`, mọi ref hiện hành và alert;
    bỏ thụt lề JSON, chỉ giữ 8 dòng log gần nhất, cắt `visible_text` ≤ 3000 ký tự.

    Kiểm nhanh: python -m pytest -q tests/public -k CompressContext
    Mọi lỗi → trả `default_prompt` (an toàn).
    """
    try:
        if "<current_snapshot>" not in default_prompt or "<route_and_tools>" not in default_prompt:
            return default_prompt[:MAX_CHARS] or "(trống)"
        memory = ctx.get("memory") if isinstance(ctx.get("memory"), Mapping) else {}
        delegation = _compact_json(_block(default_prompt, "delegation") or "{}")
        route_view = _compact_json(_block(default_prompt, "route_and_tools") or "{}")
        room_ctx = (_block(default_prompt, "room_context") or "").strip()
        text = str(snapshot.get("text") or "")
        if len(text) > TEXT_LIMIT:
            text = text[:TEXT_LIMIT] + " …(cắt)"
        out = (
            f"<delegation>\n{delegation}\n</delegation>\n"
            f"{_memory_view(memory)}\n"
            f"<route_and_tools>\n{route_view}\n</route_and_tools>\n"
            f"<room_context>\n{room_ctx}\n</room_context>\n"
            "<current_snapshot>\n"
            f"snapshot_id: {snapshot.get('snapshot_id')}\n"
            f"alerts: {json.dumps(snapshot.get('alerts') or [], ensure_ascii=False)}\n"
            f"statuses: {json.dumps(snapshot.get('statuses') or [], ensure_ascii=False)}\n"
            f"visible_text:\n{text}\n"
            f"interactive_refs (mỗi dòng 1 ref):\n{_refs_view(default_prompt, snapshot)}\n"
            "</current_snapshot>\n"
            "Hãy chọn 1 hành động JSON tiếp theo hợp lý nhất."
        )
        if not out.strip() or len(out) > MAX_CHARS:
            return default_prompt[:MAX_CHARS]
        return out
    except Exception:  # noqa: BLE001
        return default_prompt[:MAX_CHARS] or "(trống)"
