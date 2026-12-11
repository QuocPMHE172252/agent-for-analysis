# Quy ước Văn phong & Hiển thị Báo cáo Tiếng Việt (Style Guide)

## 1. Văn phong & Cấu trúc
- Ngôn ngữ doanh nghiệp súc tích, trực diện theo kết luận trước — bằng chứng sau.
- Mỗi bullet tối đa 1–2 ý gọn; tuân thủ chặt giới hạn `max_bullets` và `max_chars` trong `knowledge/slide_spec.yaml`.
- Trên **Slide 3**, mọi box được nhắc tới **bắt buộc gắn nhãn thiết bị `(PC)` hoặc `(Mob)`** ngay sau tên box, và chỉ trích dẫn fact có `period in {"full", "wow"}` (không trộn số liệu riêng tuần `w2`).

## 2. Quy ước Dấu & Làm tròn Số liệu
- Toàn bộ làm tròn sử dụng quy tắc `round()` (half-even) nhất quán với Python/notebook.
- **Trong bảng KPI & nhãn biểu đồ:** luôn dùng `signed_formatted` có dấu tường minh (ví dụ: `+3.77%`, `-5.60%`, `-1.53pp`).
- **Trong câu văn sau động từ chỉ hướng (`tăng`, `giảm`):** luôn dùng `abs_formatted` (giá trị tuyệt đối) để tránh lỗi lặp dấu.
  - Đúng: `"Tổng click giảm 5.60% so với tuần trước"` hoặc `"Tổng click tăng 3.77%"`.
  - Sai (CẤM): `"Tổng click giảm -5.60%"`.

## 3. Thẻ Bằng chứng (Evidence Tags)
Mọi nhận định phân tích và đề xuất được hệ thống tự động gắn thẻ theo nguồn chứng cứ:
- `[DATA]`: Số liệu đo trực tiếp từ `facts[]` đã qua kiểm định.
- `[GIẢ THUYẾT LAYOUT]`: Diễn giải dựa trên sơ đồ UI đã xác minh (`ui_layout.pc`) hoặc quy tắc `lever_rules`.
- `[CẦN KIỂM CHỨNG]`: Nhận định định tính chưa được neo trực tiếp vào sơ đồ UI hoặc bảng số liệu.

## 4. Ràng buộc Độ bền, Nền nhỏ & Ngữ cảnh trống
- Khi `robust == False`: **CẤM** dùng các từ `"tăng mạnh"`, `"giảm mạnh"`, `"duy nhất"`, `"vững"`, `"áp đảo"`. Bắt buộc nêu rõ ngày đột biến chi phối và mức WoW sau khi loại cặp cùng-thứ đó.
- Khi box không đủ ngưỡng `eligible_for_wow == False`: hiển thị `n/m` (chữ xám `#6C757D`) ở cả bảng lẫn audit; cấm kéo vào câu insight biến động.
- Nhóm chuyển động rỗng: dùng nguyên văn *"Không có box nào đóng góp biến động vượt ngưỡng ±0.5 điểm phần trăm trong kỳ"*.
- Khi `context/period_notes.md` trống hoặc không tồn tại: hiển thị nguyên văn *"Không có ghi chú nào được cung cấp"*.
- Cấm tuyệt đối cụm `"% người dùng"`, `"người dùng độc nhất"` cạnh KPI cấp box (`user_box_days`).
- Cấm suy diễn vị trí giao diện, funnel drop hoặc dải 3 banner QC cho **Mobile** khi `ui_layout.mob.status == unknown`.
