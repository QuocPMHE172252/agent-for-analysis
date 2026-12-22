# Quy ước Văn phong & Hiển thị Báo cáo Tiếng Việt (Style Guide)

## 1. Văn phong & Cấu trúc
- Ngôn ngữ doanh nghiệp súc tích, trực diện theo kết luận trước — bằng chứng sau.
- Mỗi bullet tối đa 1–2 ý gọn; tuân thủ chặt giới hạn `max_bullets` và `max_chars` trong `knowledge/slide_spec.yaml`.
- Trên **Slide 3**, mọi box được nhắc tới **bắt buộc gắn nhãn thiết bị `(PC)` hoặc `(Mob)`** ngay sau tên box, và chỉ trích dẫn fact có `period in {"full", "wow"}` (không trộn số liệu riêng tuần `w2`).
- **Định dạng ngày trong văn xuôi & tiêu đề:** dùng định dạng tiếng Việt gọn (`01–14/03/2026`, `Thứ 5 11/03`); chỉ dùng `YYYY-MM-DD` khi gọi tham số tool/SQL.
- **Caption ảnh trong memo:** không lặp nguyên văn tiêu đề xanh đậm đã nằm trong ảnh PNG; chỉ viết 1 dòng ghi chú/nguồn ngắn.

## 2. Quy ước Dấu & Làm tròn Số liệu
- Toàn bộ làm tròn sử dụng quy tắc `round()` (half-even) nhất quán với Python/notebook.
- **Độ chi tiết theo quy mô số trên memo gửi lãnh đạo:**
  - Số lượng lớn (`PV/ngày`, `view/ngày`, `click/ngày`, `delta click/ngày`, `user_views/ngày` khi `>= 10`): **làm tròn số nguyên** có dấu phẩy phân cách hàng nghìn (ví dụ: `45,200`, `1,050,000`, `-1,200`; tránh `.00` hoặc `.57`).
  - Tỷ lệ (`%`, `pp`), độ sâu đọc (`Depth`), tỷ số (`Ax`): **2 chữ số thập phân** (ví dụ: `-4.20%`, `-1.80pp`, `2.40`, `5.20x`).
- **Trong bảng KPI & nhãn biểu đồ:** luôn dùng `signed_formatted` có dấu tường minh (ví dụ: `+3.10%`, `-4.20%`, `-1.80pp`).
- **Trong câu văn sau động từ chỉ hướng (`tăng`, `giảm`):** luôn dùng `abs_formatted` (giá trị tuyệt đối) để tránh lỗi lặp dấu.
  - Đúng: `"Tổng click giảm 4.20% so với tuần trước"` hoặc `"Tổng click tăng 3.10%"`.
  - Sai (CẤM): `"Tổng click giảm -4.20%"`.

## 3. Thẻ Bằng chứng (Evidence Tags)
Mọi nhận định phân tích và đề xuất được hệ thống tự động gắn thẻ theo nguồn chứng cứ:
- `[DATA]`: Số liệu đo trực tiếp từ `facts[]` đã qua kiểm định.
- `[GIẢ THUYẾT LAYOUT]`: Diễn giải dựa trên sơ đồ UI đã xác minh (`ui_layout.pc`) hoặc quy tắc `lever_rules`.
- `[CẦN KIỂM CHỨNG]`: Nhận định định tính chưa được neo trực tiếp vào sơ đồ UI hoặc bảng số liệu.

## 4. Ràng buộc Độ bền, Nền nhỏ & Ngữ cảnh trống
- Khi `robust == False`: **CẤM** dùng các từ `"tăng mạnh"`, `"giảm mạnh"`, `"duy nhất"`, `"vững"`, `"áp đảo"`. Bắt buộc nêu rõ ngày đột biến chi phối và mức WoW sau khi loại cặp cùng-thứ đó.
- **Nhãn cột Độ bền rõ chiều ngày:** luôn ghi rõ hướng biến động (ví dụ: `Bền (giảm 7/7)`, `Bền (giảm 6/7)`); cấm ghi gây hiểu nhầm ngược kiểu `Bền (0/7)` hay `Bền (1/7)`. Khi trượt độ bền dù đủ số ngày cùng chiều (`>= 5/7`), bắt buộc giữ từ khóa lý do ngắn ngay trong ô bảng (ví dụ: `Chưa bền — do T5 (*1)`) và đặt diễn giải đầy đủ từ `robust_summary_vi` ở ghi chú đánh số dưới bảng.
- Khi box không đủ ngưỡng `eligible_for_wow == False`: hiển thị `n/m` (chữ xám `#6C757D`) ở cả bảng lẫn audit; **cột `Click WoW`, `CTP WoW` và `Đóng góp (pp)` đều nhất quán ghi `n/m` (hoặc `—`)**, không trộn `n/m` với số pp nhỏ như `+0.02pp` hay `-0.01pp`; cấm kéo vào câu insight biến động.
- Nhóm chuyển động rỗng: dùng nguyên văn *"Không có box nào đóng góp biến động vượt ngưỡng ±0.5 điểm phần trăm trong kỳ"*.
- Khi `context/period_notes.md` trống hoặc không tồn tại: hiển thị nguyên văn *"Không có ghi chú nào được cung cấp"*.
- Cấm tuyệt đối cụm `"% người dùng"`, `"người dùng độc nhất"` cạnh KPI cấp box (`user_box_days`).
- Cấm suy diễn vị trí giao diện, funnel drop hoặc dải 3 banner QC cho **Mobile** khi `ui_layout.mob.status == unknown`.

## 5. Vệ sinh bề mặt gửi lãnh đạo (Executive Surface)
- **CẤM** chèn mã truy vết nội bộ (`c-0001`, `c-0016`), `box_id` thô tiếng Anh (`foryou1`, `related_btv`, `cothebanquantam`, ...) hoặc cú pháp/cờ lập trình (`= true/false`, `==`, `[]`, `insufficient_history`, `ui_layout.mob.status`, `is_caution_volume`) lên `memo.md` / `memo.docx` gửi lãnh đạo.
- Trong mục *Câu hỏi cần người trả lời*, không lặp lại dãy `%` chi tiết đã trình bày ở phần phát hiện chính; dẫn chiếu ngắn gọn `(xem Phát hiện X)`.
