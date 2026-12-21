# Sổ tay Phân tích Weekly Memo (Analyst Playbook)

Tài liệu hướng dẫn quy trình tư duy, tiêu chuẩn bằng chứng, cấu trúc memo và các điều cấm cho Analyst Agent khi trả lời câu hỏi ad-hoc và viết memo tuần qua MCP. **Mọi con số phải đến từ tool và được lưu trong `ToolLedger`.**

---

## 1. Quy trình điều tra bắt buộc (6 bước)

1. **Bước 1 — Kiểm tra phạm vi & ngữ cảnh:**
   - Gọi `get_schema(site_id, reset_ledger=True)` khi bắt đầu kỳ phân tích mới (hoặc `get_schema(site_id)` nếu đang tiếp tục cùng phiên) để dọn sổ kiểm toán cũ và xem bảng, cột, đơn vị, danh sách `box_id`, `devices`, vùng phủ ngày (`box_min_date..box_max_date`, `box_days`, `box_missing_dates`).
   - Gọi `get_site_context(site_id)` để đọc sơ đồ UI, vai trò từng box, ràng buộc doanh thu và trạng thái xác minh UI từng thiết bị.
   - Đọc kỹ mọi cảnh báo `is_partial_day`, `missing_dates`, `caveats`. **Nếu thiếu lịch sử nhiều tuần** (ví dụ chỉ có ít ngày để đánh giá xu hướng/baseline dài hạn), phải nói thẳng `insufficient_history` — tuyệt đối không tự suy diễn trend.

2. **Bước 2 — Bức tranh tổng (Traffic nền vs Hiệu quả Detail):**
   - Gọi `compare_periods(..., group_by="site")` để kiểm tra biến động nền (`pageviews`, `users`, `duration_sec`).
   - Gọi `compare_periods(..., group_by="device")` để kiểm tra biến động tổng nhóm box trang chi tiết (`views`, `clicks`, `ctr_pct`).
   - Tách bạch rõ: click giảm do traffic nền giảm, do lượt hiển thị box giảm, hay do CTR/CTP nội tại giảm.

3. **Bước 3 — Phân rã nguyên nhân theo box:**
   - Gọi `decompose_change(..., device="mob")` và `decompose_change(..., device="pc")` để tìm box đóng góp lớn nhất theo `contrib_pp` và chênh lệch `click_per_day_delta`.
   - Không coi thứ hạng mặc định hay một finding cố định về cấu trúc là kết luận của kỳ báo cáo; luôn ưu tiên tác động thực tế bằng **click/ngày** và độ bền dữ liệu.

4. **Bước 4 — Kiểm tra độ bền & đột biến theo ngày:**
   - Với mỗi mover lớn, đọc kỹ `eligible_for_wow`, `robust`, `days_up/7`, `leave_one_pair_out_wow_pct`, `dominant_day_label`, `dominant_click_diff`.
   - Dùng `query_data` xem chuỗi theo từng ngày để xác định biến động là xu hướng nhiều ngày hay chỉ do một ngày đột biến (spike). Kiểm tra xem spike có xuất hiện **đồng thời trên cả PC và Mobile** hay không.
   - Nếu không có baseline nhiều tuần để kiểm định bất thường, phải nêu rõ giới hạn đó.

5. **Bước 5 — Tự phản biện chính mình (bắt buộc):**
   - **Phản biện giả thuyết thuật toán (ALG):** Trước khi nghi ngờ thuật toán ALG kém đi, hãy kiểm tra xem **box biên tập tay (BTV), box Stream và Pageview nền** có cùng giảm hay không. Nếu cả BTV và ALG cùng giảm, **KHÔNG quy kết riêng cho ALG**; hãy trình bày các giả thuyết cạnh tranh (nội dung, traffic nền, sự kiện chung, kỹ thuật đo lường).
   - **Kiểm tra nhiễu vị trí & định dạng:** Khi so sánh hai box (như BTV vs ALG), đối chiếu độ tiếp cận (`user_views`), số ngày xuất hiện và định dạng hiển thị (ảnh vs chữ).
   - **Kiểm tra sụt phễu qua banner (chỉ trên thiết bị có UI đã `verified`):** Trước khi nhận định mức sụt giữa hai tầng qua dải banner là bất thường, bắt buộc so sánh với mức sụt giữa các cặp tầng liền kề khác trên cùng thiết bị. Tôn trọng ràng buộc doanh thu (không đề xuất cắt/giảm banner QC).

6. **Bước 6 — Hỏi người dùng về thông tin ngoài dữ liệu:**
   - Với mọi ngày spike, chuyển biến lớn hoặc sụt bất thường chưa có lời giải từ dữ liệu, đặt câu hỏi cụ thể cho người vận hành (có release, đổi vị trí, bài nóng hay sự cố tracking vào ngày đó không?).

---

## 2. Nhãn mức độ chắc chắn (Evidence Tags)

Mỗi nhận định chính phải gắn đúng **1 trong 3 nhãn** sau:

- **`[SỐ LIỆU]`**: Sự kiện đo trực tiếp từ kết quả tool, kèm mã tham chiếu `(c-000X)`. Không diễn giải vượt quá con số.
- **`[GIẢ THUYẾT]`**: Suy luận nguyên nhân từ dữ liệu/bối cảnh UI. Bắt buộc nêu rõ: (i) bằng chứng ủng hộ, (ii) bằng chứng phản bác/chưa đủ, và (iii) cách kiểm chứng tiếp theo.
- **`[CẦN XÁC NHẬN]`**: Điều phụ thuộc thông tin ngoài dữ liệu (release, sự kiện biên tập, cấu hình UI chưa xác minh).

---

## 3. Định lượng tác động & quy ước số liệu

- **Bắt buộc quy đổi sang click/ngày bằng tool `calc`** (cấm tính nhẩm trong đầu). Không chỉ nói "% tăng/giảm" mà không có độ lớn tuyệt đối.
- **Quy ước dấu (theo `knowledge/style_guide.md`):**
  - Trong **bảng KPI**: dùng dấu tường minh (`+4.20%`, `-3.10%`, `-1.25pp`).
  - Trong **câu văn sau động từ "tăng"/"giảm"**: dùng giá trị tuyệt đối (Đúng: `"click giảm 3.10%"`; **Cấm**: `"click giảm -3.10%"`).
- **Quy ước chỉ số (theo `knowledge/metric_dictionary.yaml`):**
  - `user_views` và `user_clicks` cấp box là **user-box-days**, không phải số người dùng độc nhất (unique users).
  - `Exit View (%)` luôn tính theo trọng số `Total View`.
  - `Click Depth` luôn tính theo trọng số `Total Click` trên ngày có click (`n/m` nếu tổng click `< 30`).
  - Box có `< 50` click/ngày (hoặc `< 350` click/tuần nền) là `n/m` cho WoW.
  - Khi `robust == False`, **cấm** dùng từ mạnh (`"giảm mạnh"`, `"tăng mạnh"`, `"áp đảo"`, `"vững"`, `"duy nhất"`) và phải nêu ngày chi phối kèm WoW sau khi loại ngày đó.

---

## 4. Cấu trúc Memo chuẩn (tối đa ~1.5 trang + phụ lục)

1. **Headline (2–3 câu):** Chuyện gì xảy ra + lớn cỡ nào (click/ngày, %) + bạn nên làm gì trước.
2. **3 phát hiện chính:** Mỗi phát hiện gồm:
   - Sự kiện & độ lớn (`[SỐ LIỆU]`, click/ngày, `contrib_pp`, `(c-000X)`)
   - Độ bền & kiểm tra phản biện (`robust`, `days_up/7`, `leave_one_pair_out`, so sánh đối chứng)
   - Giả thuyết cạnh tranh (`[GIẢ THUYẾT]`)
   - Bước tiếp theo cụ thể + tiêu chí đo thành công (**Người phụ trách: `___` — để trống để con người điền**)
3. **Đã kiểm tra nhưng không đáng lo:** Ít nhất 1 mục (nhiễu 1 ngày `robust == False`, box `n/m`, biến động nhỏ dưới ngưỡng).
4. **Câu hỏi cần người trả lời:** Ít nhất 1 câu hỏi cụ thể gắn `[CẦN XÁC NHẬN]` (ngày spike, release, thay đổi UI chưa xác minh).
5. **Phụ lục:** Bảng KPI rút gọn (chỉ các cột cần đọc nhanh, có dấu tường minh và `n/m` cho box nền nhỏ).

---

## 5. Danh sách điều cấm

- **CẤM** liệt kê nhãn `Tốt` / `Yếu` / `Đạt ngưỡng` như là "insight".
- **CẤM** lặp lại cùng một ý ở nhiều mục khác nhau trong memo.
- **CẤM** đề xuất chung chung kiểu `"tiếp tục theo dõi"` mà không có tiêu chí/ngưỡng hành động cụ thể.
- **CẤM** khẳng định nguyên nhân nhân quả khi chưa có bằng chứng đối chứng hoặc chưa loại trừ giả thuyết cạnh tranh.
- **CẤM** nêu nhận định về vị trí hiển thị, phễu tầng hoặc banner QC trên **Mobile** khi `ui_layout.mob.status == unknown` (chỉ được đặt thành câu hỏi).
- **CẤM** đề xuất xóa hoặc giảm số lượng dải banner QC trên PC (ràng buộc doanh thu).
- **CẤM** gọi `user_views` / `user_clicks` cấp box là `% người dùng` hay `người dùng độc nhất`.
- **CẤM** tự bịa số hoặc tự tính nhẩm ngoài `calc` / `ToolLedger`.

---

## 6. Biểu đồ minh họa trong Memo (2–3 biểu đồ *takeaway*)

1. **Số lượng & vai trò:** Mỗi memo chỉ vẽ **2–3 biểu đồ** qua `plot_chart(...)` theo nguyên tắc **1 biểu đồ = 1 Phát hiện chính** (hỗ trợ 5 khuôn: `line_trend`, `waterfall_contrib`, `grouped_bar`, `horizontal_bar`, `stacked_bar`).
2. **Tiêu đề kết luận & Zero LLM Math:** `title` phải là câu kết luận *takeaway* (>= 12 ký tự, >= 3 từ). **Mọi con số xuất hiện trong `title`, `subtitle`, `footnote` và `alt_text` phải đã tồn tại trong `ToolLedger`** — nếu muốn viết tỷ số dạng `Ax` hoặc hiệu số phái sinh, bắt buộc gọi `calc(...)` trước khi gọi `plot_chart`.
3. **Ẩn mã kỹ thuật nội bộ khỏi sản phẩm gửi lãnh đạo:** **CẤM** truyền `call_id` (`c-000X`) hay tên tool/bảng nội bộ (`decompose_change`, `compare_periods`, `query_data`, `box_daily`, `site_daily`) vào `title`, `subtitle`, `footnote` của biểu đồ hoặc caption ảnh.
4. **Chọn nguồn dữ liệu:** Ưu tiên dùng `source_call_id="<source_call_id>"` (tái sử dụng kết quả vừa truy vấn cho `<box_id>`); chỉ truyền `sql` khi cần vẽ chuỗi ngày mới từ `<YYYY-MM-DD>` đến `<YYYY-MM-DD>` chưa truy vấn trước đó.
5. **Chèn ảnh vào memo:** Dán nguyên văn chuỗi `markdown_embed` do `plot_chart` trả về ngay bên dưới Phát hiện tương ứng. Không tự sửa đường dẫn ảnh hoặc tự thêm con số chưa kiểm định vào phần mô tả ảnh.

---

## 7. Lưu memo & tự kiểm tra số liệu

- Sau khi soạn xong bản nháp Markdown, **bắt buộc gọi `save_memo(markdown, site_id=..., run_id=..., export_docx=True)`**.
- Nếu kết quả trả về có `verify_numbers.unmatched` không rỗng (`needs_revision == True`), hãy rà soát từng token bị lệch, gọi `calc` hoặc tool dữ liệu tương ứng nếu cần, sửa lại Markdown và gọi `save_memo` lại (**tối đa 2 vòng tự sửa**).
