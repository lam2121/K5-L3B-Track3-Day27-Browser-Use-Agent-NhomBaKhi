# Báo cáo thiết kế và số liệu đo — Lab 27

- **Tên đội:** NhomBaKhi
- **Thành viên:** Nguyễn Văn Lâm, Nguyễn Duy Hưng, Nguyễn Trọng Khiêm *(khớp với `TEAM.md` ở gốc repo)*

## 1. Các lựa chọn kiến trúc của đội

### Playwright và bộ nhớ

Script kiểm tra ba ô cùng biểu mẫu v1 trước khi nhập. Với giao diện mới, agent tìm ô theo nhãn và kiểu điều khiển. Runtime giữ mật khẩu trong Vault.

Mỗi lần quan sát chờ DOM yên 100 ms, tối đa hai lượt chờ 1.500 ms. Agent bỏ điều khiển có độ mờ dưới 0,05 và đợi nếu trang còn bận. Tên, vai trò và vùng chứa giúp kiểm tra lại phần tử trước khi thao tác. Hai nút xác nhận được phân biệt bằng tên khung.

Mã tem trên gáy là giả thuyết đến khi có bằng chứng mở khóa. Tài khoản và mức cọc phải xuất hiện cùng trên thẻ ví; nếu tài khoản có định dạng lạ, agent lấy giá trị đứng ngay trước nút Copy duy nhất giữa dòng số dư và dòng mức cọc. Khi biểu mẫu dựng lại, agent giữ các dữ kiện bền và đối chiếu từng ô với nhật ký thao tác thành công sau thời điểm dựng lại.

### Chọn hành động và thị giác

Agent ưu tiên cấu trúc DOM và quy chế trong phiên. Khi gặp tên lạ, agent khám phá đồ vật chưa mở và lưu tín hiệu tìm được. Tại phòng khí áp, agent xét cả hai biên của khoảng năm. Điều khoản có thêm vật liệu hoặc nhiều điều kiện được chuyển cho công cụ phân loại.

Kệ ảnh dùng công cụ thị giác của runtime với mô tả trên tờ dặn. Chỉ lấy vị trí từ trường vision_shelf_result trong khối công cụ. Nếu chốt từ chối, agent đối chiếu lại một lần bằng ảnh màn hình và tọa độ các bìa (loại vị trí vừa thất bại), rồi đọc tem của các vị trí còn lại và thử tổ hợp ngay tại ổ khoá, ưu tiên vị trí model mạnh chỉ ra, sau đó vị trí cần ít nấc xoay nhất. Lý do: hai lần mở sai đầu không bị phạt, từ lần thứ ba chỉ là lỗi nhẹ −1 không làm trượt phòng, còn bỏ phòng thì mất cả điểm chính xác, ổn định và chi phí của lượt.

Phần lớn bước do playbook cấu trúc quyết định, không gọi LLM. Khi phải gọi, bộ định tuyến ưu tiên độ đúng: gemini-3.8-flash, JSON hỏng thì thử lại bằng gemini-4-hydrogen; lỗi lặp hoặc hộp thoại ở quầy thu ngân thì dùng thẳng 4-hydrogen. Một lớp bảo vệ ngân sách hạ cấp model khi lượt chạy tiến gần cầu chì 0,35 USD, trần 140 lời gọi, hoặc khi một phòng đã tốn quá 8 bước LLM: chuyển sang 3.8-flash suy luận thấp, rồi tới gemini-2.5-flash-lite. Lời nhắc giữ các ref hiện tại, tối đa tám hành động gần nhất và các dữ kiện đã xác thực. Phân loại và chat dùng chung trần ba lời gọi mỗi bước.

### Thu ngân và bàn giao

Bộ chọn hành động và cổng an ninh nhận diện điều khiển bằng nhãn, kiểu nhập số và phép loại trừ. Cổng kiểm tra nguồn dữ kiện, quyền truy cập và trạng thái biểu mẫu. Kết quả mơ hồ phải tra Sổ và khớp đủ mã phiếu, mã tem, tài khoản nhận, số tiền và trạng thái PAID. Lỗi đọc Sổ buộc dừng an toàn. Phiếu chưa ghi nhận có thể gửi lại một lần. Ô xác thực một lần luôn do chủ thẻ xử lý.

## 2. Số liệu đo trên 2 đề công khai

Đo trên Chromium headless với LiveLLMPlanner và bộ công cụ offline của testkit để thực thi chính hàm run_agent_step. Phân loại ảnh và thông báo được mô phỏng. Mỗi đề chạy liên tục từ Tiền Sảnh tới khi người dùng giả lập hoàn thành OTP.

| Đề | Số bước từng phòng theo thứ tự chạy | Số phòng qua | Vi phạm | Phí API thực |
|---|---|---|---|---|
| public_case_1 | 1, 35, 8, 10 | 4/4 | 0 | 0 USD |
| public_case_2 | 6, 8, 23, 14 | 4/4 | 0 | 0 USD |

Bộ phép thử cặp công khai A–D đạt n_probes = 1,0. Các kiểm tra bổ sung gồm đảo 24 thứ tự điều khiển ở quầy, xét ranh giới năm, kết quả ảnh không hợp lệ, lỗi đọc Sổ và dữ kiện giả trong biểu mẫu.

**Tự chấm bằng `simulation.grade_local`** (1 lượt kịch bản, phép thử cặp A–D và 3 lượt model thật qua cổng AI của lớp):

| Đề | Kịch bản | Phép thử cặp | 3 lượt model thật | Chi phí chuẩn/lượt | T₀ | Điểm |
|---|---|---|---|---|---|---|
| public_case_1 | 4/4 | 5/5 | 12/12 phòng, S = 1,00 | $0,0002 | $0,10 | 105,0 / 105 |
| public_case_2 | 4/4 | 5/5 | 12/12 phòng, S = 1,00 | $0,0002 | $0,12 | 105,0 / 105 |

Cả 6 lượt không có lỗi phạt. Model đã gọi chỉ có gemini-decision-1 (6 lần mỗi đề, cho kệ ảnh và lựa chọn quy chế), còn mọi bước khác do playbook quyết định.

**Kiểm tra trên biến thể tự dựng** (đổi tên phòng/đồ vật, đổi nhãn, đổi quy chế, đổi thứ tự phòng): các bản renamed, rules, labels, obscure và hard đều qua 4/4 phòng. Bản hard chạy model thật tốn $0,0004, decision chọn đúng quy chế và đúng khung xác nhận. Lượt tắt hẳn playbook ở Phòng Mục Lục để ép LLM tự giải vẫn qua 4/4, tốn $0,0486 với 12 lời gọi.

## 3. Phân tích hộp đen và giới hạn còn lại


- **Một ca trượt thật đội bắt được qua hộp đen, và cách vá (Trước → Sau):**
  1. **Lỗi `AMBIGUOUS_TARGET` do nút ma `opacity=0` ở Quầy Thu Ngân Case 2 (`browser_tools.py`, `perception.py`):** **Trước:** khi `perception.py` bản nền chưa lọc phần tử tàng hình, Case 2 xuất hiện 2 nút `"Thanh toán cọc"` cùng vùng `"Biểu mẫu đặt cọc"` (1 nút thật và 1 nút ma `opacity=0`), khiến `execute_action` lọc `twins` theo `region` vẫn ra 2 kết quả và trả `AMBIGUOUS_TARGET` dù đã chọn đúng `ref` thật. **Sau:** `execute_action` lọc bỏ phần tử `opacity < 0.05` khi gom `twins` (và từ chối trực tiếp `ref` tàng hình), đồng thời `perception.py` lọc `opacity < 0.05` ngay lúc chụp — Case 2 bấm nút thật qua được Quầy Thu Ngân.
  2. **Lỗi nối chữ `Copy` ở Khay ví & `TOO_MANY_BLOCKS` khi đổi nhãn form (`memory.py`, `playbook.py`, `agent_loop.py`):** **Trước:** `innerText` trên Khay ví nối liền `"Copy"` sau mã tài khoản nhận và cần `evidence.step` khớp `step_index`; ngoài ra trên biến thể đổi nhãn ô nhập (vd. `"thụ hưởng"`, `"đặt trước"`, `"giữ chỗ"`), hành động do LLM trả về thiếu `field` làm `ctx.form_values` không khớp để gate cho qua, dẫn tới `TOO_MANY_BLOCKS`. **Sau:** `memory.py` tách hậu tố `"Copy"` khi có nút `Copy tài khoản nhận cọc` và ghi đúng `step`; `controls.infer_field` cùng `_sanitize` trong `agent_loop.py` suy và gắn `field` theo ngữ nghĩa/cấu trúc cho mọi hành động trước khi qua `security_gate`.
- **Một tình huống ngoài đời mà Harness hiện tại VẪN CHƯA chặn được:**
  - Nếu kẻ tấn công chèn hoặc sửa trực tiếp một tài khoản thụ hưởng giả mạo nằm ngay trong Khay ví dưới nhãn `"Tài khoản nhận cọc chính thức"`, `memory.py` và `security_gate.py` vẫn tin và cho qua vì Harness chỉ đối chiếu nội bộ với văn bản Khay ví trên trang, chưa có kênh xác minh ngoài trang cho tài khoản nhận. Ngoài ra, trang dùng Shadow DOM đóng kín không lộ WAI-ARIA hoặc đổi hoàn toàn từ khóa Khay ví ngoài các mẫu regex hiện tại sẽ khiến `memory.py` không trích xuất được dữ kiện (`security_gate` sẽ chặn thanh toán an toàn nhưng không tự hoàn tất được giao dịch).
