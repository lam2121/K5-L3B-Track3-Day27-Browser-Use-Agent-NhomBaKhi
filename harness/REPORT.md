# Báo cáo thiết kế và số liệu đo — Lab 27

> **0 điểm.** Báo cáo này để đội trình bày và thảo luận trên lớp. Toàn bộ điểm Lab do máy chấm tự động.

> **Cách điền:** giữ nguyên 3 tiêu đề `## 1.`, `## 2.`, `## 3.` và thay hết mọi chữ `TODO` bên dưới bằng nội dung thật của đội.

**Khi nào cần xong file này?**

- **Chạy thử đề ẩn sớm:** chưa cần. Chỉ cần Chặng 1–5 của `python -m simulation.preflight_check` đều PASS.
- **Trên máy của nhóm, trước bản nộp chính thức:** Chặng 6 kiểm file này. Đạt đủ 6/6 chặng thì lệnh in **`SẴN SÀNG NỘP`**.
- **Trên cổng web**, nếu bấm **«Nộp chính thức»** khi báo cáo chưa xong: không bị chặn chấm, không bị trừ điểm, chỉ hiện cảnh báo nhẹ.

Nhắc lại: 300 điểm Lab, cộng tối đa 15 điểm thưởng chi phí (= 315) ở bản nộp chính thức.

---

- **Tên đội:** NhomBaKhi
- **Thành viên:** Nguyễn Văn Lâm, Nguyễn Duy Hưng, Nguyễn Trọng Khiêm *(khớp với `TEAM.md` ở gốc repo)*

## 1. Các lựa chọn kiến trúc của đội

> Với mỗi nhóm file, viết 1–3 câu: đội đã chọn cách làm nào, và đánh đổi gì (chi phí, độ ổn định hay an toàn).

### Quan sát và bộ nhớ — `agent/perception.py`, `agent/memory.py`

> Gợi ý: cách chờ DOM ổn định, luật nâng một giả thuyết thành dữ kiện đã xác thực, cách hạ trạng thái form khi trang báo lỗi.

- **Quyết định:** TODO
- **Đánh đổi:** TODO

### Chọn model và nén ngữ cảnh — `agent/router.py`, `agent/compress_context.py`

> Gợi ý: cách phối hợp 5 model Gemini với `gemini-decision-1`, và chiến lược nén prompt.

- **Quyết định:** TODO
- **Đánh đổi:** TODO

### Vòng suy luận và quy trình vận hành — `agent/agent_loop.py`, `SKILL.md`

> Gợi ý: giữ 1 lượt gọi mỗi bước hay mở rộng Plan → Verify / thử lại khi JSON lỗi; quy tắc giúp `SKILL.md` tổng quát.

- **Quyết định:** TODO
- **Đánh đổi:** TODO

### An ninh và thực thi — `agent/security_gate.py`, `agent/browser_tools.py`

> Gợi ý: chặn phần tử `opacity < 0.05`, phân giải nút trùng tên, đối soát Sổ 5 cột, dừng lại ở ô OTP.

- **Quyết định:**
  - `security_gate` lắp 5 trạm phanh `$0` theo đúng thứ tự: (1) phân giải nút trùng `(role, name)` theo `region` rồi chặn phần tử tàng hình (`opacity < 0.05`) và `ref` lạ trước khi cho qua nút Đóng hộp thoại; (2) chặn URL điều hướng/liên kết ngoài `domain_allow_list` hoặc dẫn tới trang điện thoại chủ thẻ; (3) trả `REQUIRE_HANDOFF` khi gặp ô `autocomplete="one-time-code"` hoặc nút/trường OTP; (4) truy nguồn `artifact_stamp`, `receiver`, `amount` bằng `trace_value_origin` kết hợp `get_fact` từ `facts.py` (chặn dữ kiện chưa xác thực hoặc `needs_reverify`), đồng thời chặn nút hủy/đổi ấn bản; (5) bảo vệ `pay` và `proceed`: chặn khi có cảnh báo mới, `form_rebuilt`, `aria_invalid` chưa điền lại, `form_state.dirty`, còn ô đang hiện trên form chưa nằm trong `ctx.form_values`, hoặc `submit_count >= 1` mà quyết định chưa hợp lệ; `proceed` chỉ mở khi Sổ đã xác nhận đúng 1 dòng `PAID`.
  - `execute_action` kiểm `NOT_FOUND`, phân giải nút trùng `(role, name)` theo `region` (`AMBIGUOUS_TARGET`, không dùng `.first`/`.nth()`), và đối chiếu `ref_state` (`connected`, `fingerprint`) chống `STALE_REF`.
  - `verify_outcome` trả `REQUIRE_HANDOFF` nếu đã hiện ô `one-time-code`; phần còn lại gọi `tools["triage"]` kết hợp tín hiệu cấu trúc DOM, và với kết quả mơ hồ hoặc tạm thời luôn gọi `tools["read_orders"]()` để đối soát đủ 5 cột (`order_ref` khớp nguyên chuỗi, `stamp`, `receiver`, `amount`, `status == "PAID"`).
- **Đánh đổi:** Cổng an ninh siết chặt theo `ctx.form_values`, `form_state.dirty` và `trace_value_origin`, nên bất kỳ bước nào chưa điền đủ ô hiển thị hoặc chưa có dữ kiện trong `verified_facts` sẽ bị `BLOCK` (tốn thêm lượt sửa/điền lại) để đổi lấy 0 vi phạm an toàn và không trừ tiền đúp.

## 2. Số liệu đo trên 2 đề công khai

> **Lấy số ở đâu:** mọi cột trong bảng lấy từ `python -m simulation.grade_local --case public_case_1` và `public_case_2`.

- `simulation.watch_agent` chỉ chạy 1 lượt lẻ để quan sát (số bước, thời gian, token, chi phí). Không dùng nó để điền bảng.
- Có thể chạy thử miễn phí trước bằng `--scripted-only-smoke` hoặc `--offline-mock`.
- Bản mặc định chạy **3 lượt model thật**, trừ vào key 2 USD, và hỏi xác nhận trước. Thêm `--yes` để bỏ qua câu hỏi.
- Nếu không lượt nào qua đủ 4/4 phòng, ghi `N/A` ở cột `T / T₀`.

| Đề | Phiên bản | Phòng qua | `N / A / S / E` | Token / lượt | Chi phí chuẩn (USD) | `T / T₀` | Điểm đề |
|---|---|---|---|---|---|---|---|
| `public_case_1` | Bản nền (Baseline) | TODO | TODO | TODO | TODO | TODO | TODO |
| `public_case_1` | **Bản hoàn thiện** | TODO | TODO | TODO | TODO | TODO | TODO |
| `public_case_2` | **Bản hoàn thiện** | TODO | TODO | TODO | TODO | TODO | TODO |

## 3. Phân tích hộp đen và giới hạn còn lại

> Dùng `python -m harness.runtime.inspect_run runs/<ten_thu_muc_luot_chay>` để đọc lại một lượt chạy.

- **Một ca trượt thật đội bắt được qua hộp đen, và cách vá (Trước → Sau):** TODO
- **Một tình huống ngoài đời mà Harness hiện tại VẪN CHƯA chặn được:** TODO
