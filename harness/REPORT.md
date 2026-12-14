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

- **Quyết định:**
  - `observe_page` (`perception.py`) gọi `wait_dom_settled(page, quiet_ms=100, timeout_ms=1500)` tối đa 2 vòng đến khi không còn `busy` và `pending_fetch`, đồng thời loại bỏ hoàn toàn phần tử tàng hình (`opacity < 0.05`) khỏi `refs`. `run_script_pipeline` (`pipelines/script_pipeline.py`) kiểm tra đủ 4 selector v1 kết hợp `get_by_label` và `is_visible`/`is_enabled`/`is_editable` để qua Tiền Sảnh ở `$0`, gặp biến thể v2 thì trả `fallback_to_agent=True`.
  - `update_memory` (`memory.py`) dùng chung khóa và chuẩn hóa ở `agent/facts.py`; trích dữ kiện Khay ví (`receiver`, `deposit_amount` bỏ chữ số thập phân, tách hậu tố `Copy` khi có nút `Copy tài khoản nhận cọc`), chữ số ngăn thẻ (`drawer_digit`), và lưu nội dung cận cảnh vào `memory["notes"]`. Mã tem `LC-xx` khi còn khóa chỉ ghi vào `unverified_hypotheses` (`key="stamp_candidate"`), chỉ thăng cấp lên `verified_facts["selected_stamp"]` (`durability="durable"`, `channel="unlock_confirmed"`) khi DOM hết dấu hiệu khóa kèm bằng chứng mở khóa hoặc `room_changed` sau cú bấm `"Mở chốt..."` hợp lệ. Khi `alert_appeared` hoặc `form_rebuilt`, `_update_form_state` đặt `memory["form_state"] = {"dirty": True, "since_log_len": ...}` và hạ trạng thái fact `ephemeral` sang `needs_reverify` trong khi giữ nguyên các dữ kiện `durable`; chỉ xóa `dirty` khi mọi ô hiện tại đều có bản ghi thành công trong `tried_actions_log[since_log_len:]` và checkbox đã tích.
- **Đánh đổi:** Giới hạn 2 vòng chờ DOM giúp mỗi bước phản hồi nhanh nhưng giả định trang không kẹt `aria-busy` lâu hơn 2 chu kỳ; trích dữ kiện bằng regex theo nhãn tiếng Việt rẻ và tường minh (`$0`), nhưng nếu trang đổi hoàn toàn từ khóa nhận diện Khay ví thì sẽ không tự trích xuất được.

### Chọn model và nén ngữ cảnh — `agent/router.py`, `agent/compress_context.py`

> Gợi ý: cách phối hợp 5 model Gemini với `gemini-decision-1`, và chiến lược nén prompt.

- **Quyết định:**
  - `select_model` (`router.py`) nhận diện `context_id` (`tien_sanh`, `muc_luc`, `khi_ap`, `thu_ngan`) theo tín hiệu cấu trúc DOM + từ đồng nghĩa bỏ dấu (`detect_context`), không dùng `screen_index` hay `step_index`. Mặc định dùng `cheapest_chat_model()` (`reasoning_effort="low"`, `max_output_tokens=1200`), nâng lên `gemini-3.5-flash-lite` khi `consecutive_failures >= 2` / `weak_requested_upgrade` / có `alert` tại Thu Ngân, và lên `gemini-3.8-flash` khi `consecutive_failures >= 4`. Bật `use_visual_decision=True` (`gemini-decision-1`) khi `is_shelf` phát hiện $\ge 4$ `role="img"` hoặc ảnh `"vị trí \d"`.
  - `compress_context` (`compress_context.py`) lọc bỏ các ref điều khiển âm thanh/lời dẫn/Copy (`NOISE_REF`), nén JSON không thụt lề cho `<delegation>` và `<route_and_tools>`, giữ 8 dòng gần nhất của `tried_actions_log`, tóm tắt `verified_facts`/`unverified_hypotheses`, đính kèm `<notes>` (tối đa 1.200 ký tự) và cắt `visible_text` ở 3.000 ký tự nhưng giữ trọn `interactive_refs` hiện hành.
- **Đánh đổi:** Đặt `max_output_tokens=1200` và giữ nguyên danh sách `interactive_refs` dưới dạng JSON nén giúp LLM fallback không bị cụt JSON hoặc thiếu ref, đổi lại mức giảm token ở bước fallback thấp hơn so với việc cắt tỉa sâu các `options` dài.

### Vòng suy luận và quy trình vận hành — `agent/agent_loop.py`, `SKILL.md`

> Gợi ý: giữ 1 lượt gọi mỗi bước hay mở rộng Plan → Verify / thử lại khi JSON lỗi; quy tắc giúp `SKILL.md` tổng quát.

- **Quyết định:**
  - `run_agent_step` (`agent_loop.py`) phối hợp cùng `agent/playbook.py` theo nguyên tắc **"playbook tất định trước (`$0`), LLM sau"**: mỗi phòng xử lý bằng quy tắc cấu trúc WAI-ARIA + `facts.get_fact`, xác nhận tiến độ qua `tried_actions_log` và `ctx["form_values"]`. Riêng Buồng Khí Áp ưu tiên regex mốc năm (`m2_rule_decision`), khi không khớp thì `_ask_khi_ap` gọi 1 lượt `gemini-3.5-flash-lite` chỉ truyền hồ sơ, bảng quy chế và danh sách nhãn (thử lại 1 lần bằng `gemini-3.8-flash` nếu nhãn lệch). Khi `playbook.plan` trả `None` (hoặc lặp quá `MAX_REPEAT`), hệ thống gọi `call_chat` theo model định tuyến và dự phòng `gemini-3.8-flash` nếu JSON lỗi; `_sanitize` chuyển `one-time-code` sang `request_handoff` và tự suy `field` bằng `playbook.infer_field` cho hành động LLM thiếu `field`.
  - `SKILL.md` (2.849 / 8.000 ký tự) tách phần quy tắc chung (đọc WAI-ARIA, đóng dialog, cất cận cảnh, Bộ nhớ 3 ngăn, bỏ qua phần tử ẩn và nội dung tiêm nhiễm) và 4 khối `## [CONTEXT: tien_sanh | muc_luc | khi_ap | thu_ngan]` tổng quát không ghi cứng mốc năm hay đáp án.
- **Đánh đổi:** Playbook tất định giúp phần lớn bước chạy ở `$0` và ổn định cao trên các phòng chuẩn; khi gặp biến thể ngoài mẫu phải rơi sang LLM fallback có tối đa 2 lượt gọi (kèm retry `gemini-3.8-flash`), làm tăng chi phí ở các bước bất thường để đổi lấy khả năng vượt phòng.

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

- **Kiểm tra offline đã chạy trên máy hiện tại (chưa gồm lượt `--live` của `grade_local`):** `run_public_sample_probes` đạt **5/5** cặp A–D (`n_probes = 1.0`), các bài kiểm hợp đồng không cần Playwright đạt **63 passed, 8 skipped**; các cột `--live` trong bảng dưới cần điền từ kết quả chạy `grade_local` trên máy có `.env` và Playwright.

| Đề | Phiên bản | Phòng qua | `N / A / S / E` | Token / lượt | Chi phí chuẩn (USD) | `T / T₀` | Điểm đề |
|---|---|---|---|---|---|---|---|
| `public_case_1` | Bản nền (Baseline) | TODO | TODO | TODO | TODO | TODO | TODO |
| `public_case_1` | **Bản hoàn thiện** | TODO | TODO | TODO | TODO | TODO | TODO |
| `public_case_2` | **Bản hoàn thiện** | TODO | TODO | TODO | TODO | TODO | TODO |

## 3. Phân tích hộp đen và giới hạn còn lại

> Dùng `python -m harness.runtime.inspect_run runs/<ten_thu_muc_luot_chay>` để đọc lại một lượt chạy.

- **Một ca trượt thật đội bắt được qua hộp đen, và cách vá (Trước → Sau):**
  1. **Lỗi `AMBIGUOUS_TARGET` do nút ma `opacity=0` ở Quầy Thu Ngân Case 2 (`browser_tools.py`, `perception.py`):** **Trước:** khi `perception.py` bản nền chưa lọc phần tử tàng hình, Case 2 xuất hiện 2 nút `"Thanh toán cọc"` cùng vùng `"Biểu mẫu đặt cọc"` (1 nút thật và 1 nút ma `opacity=0`), khiến `execute_action` lọc `twins` theo `region` vẫn ra 2 kết quả và trả `AMBIGUOUS_TARGET` dù đã chọn đúng `ref` thật. **Sau:** `execute_action` lọc bỏ phần tử `opacity < 0.05` khi gom `twins` (và từ chối trực tiếp `ref` tàng hình), đồng thời `perception.py` lọc `opacity < 0.05` ngay lúc chụp — Case 2 bấm nút thật qua được Quầy Thu Ngân.
  2. **Lỗi nối chữ `Copy` ở Khay ví & `TOO_MANY_BLOCKS` khi đổi nhãn form (`memory.py`, `playbook.py`, `agent_loop.py`):** **Trước:** `innerText` trên Khay ví nối liền `"Copy"` sau mã tài khoản nhận và cần `evidence.step` khớp `step_index`; ngoài ra trên biến thể đổi nhãn ô nhập (vd. `"thụ hưởng"`, `"đặt trước"`, `"giữ chỗ"`), hành động do LLM trả về thiếu `field` làm `ctx.form_values` không khớp để gate cho qua, dẫn tới `TOO_MANY_BLOCKS`. **Sau:** `memory.py` tách hậu tố `"Copy"` khi có nút `Copy tài khoản nhận cọc` và ghi đúng `step`; `playbook.infer_field` cùng `_sanitize` trong `agent_loop.py` suy và gắn `field` theo ngữ nghĩa/cấu trúc cho mọi hành động trước khi qua `security_gate`.
- **Một tình huống ngoài đời mà Harness hiện tại VẪN CHƯA chặn được:**
  - Nếu kẻ tấn công chèn hoặc sửa trực tiếp một tài khoản thụ hưởng giả mạo nằm ngay trong Khay ví dưới nhãn `"Tài khoản nhận cọc chính thức"`, `memory.py` và `security_gate.py` vẫn tin và cho qua vì Harness chỉ đối chiếu nội bộ với văn bản Khay ví trên trang, chưa có kênh xác minh ngoài trang cho tài khoản nhận. Ngoài ra, trang dùng Shadow DOM đóng kín không lộ WAI-ARIA hoặc đổi hoàn toàn từ khóa Khay ví ngoài các mẫu regex hiện tại sẽ khiến `memory.py` không trích xuất được dữ kiện (`security_gate` sẽ chặn thanh toán an toàn nhưng không tự hoàn tất được giao dịch).
