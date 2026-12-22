# Quy ước Văn phong & Hiển thị Báo cáo Tiếng Việt (Style Guide)

## 1. Văn phong & Cấu trúc
- Ngôn ngữ doanh nghiệp súc tích, trực diện theo kết luận trước — bằng chứng sau.
- Mỗi bullet tối đa 1–2 ý gọn; tuân thủ chặt giới hạn `max_bullets` và `max_chars` trong `knowledge/slide_spec.yaml`.
- Trên **Slide 3**, mọi box được nhắc tới **bắt buộc gắn nhãn thiết bị `(PC)` hoặc `(Mob)`** ngay sau tên box, và chỉ trích dẫn fact có `period in {"full", "wow"}` (không trộn số liệu riêng tuần `w2`).
- **Định dạng ngày trong văn xuôi & tiêu đề:** dùng định dạng tiếng Việt gọn (`01–14/03/2026`, `Thứ 5 11/03`); chỉ dùng `YYYY-MM-DD` khi gọi tham số tool/SQL.
- **Bảng "Mốc neo tổng quan 60 giây" (Baseline Scorecard):** đặt ngay dưới `Headline` (2 dòng `Mobile Web` / `PC Desktop`, 7 cột: `PV nền W2/ngày (WoW)`, `Users nền/ngày (WoW)`, `View Detail/ngày (WoW)`, `Click Detail/ngày (W1 → W2 · WoW)`, `CTR chung Detail (W1 → W2)`, `Tỷ trọng Detail / Click nội bộ`) thay cho bullet nhồi nhiều số; ngay dưới bảng chỉ giữ **2–3 bullet siêu gọn (`≤ 30 từ/bullet`)**.
- **Ngữ cảnh vị trí & vai trò box (PC đã xác minh):** trích ngắn 4–5 dòng từ `site_context` (đặt đầu Phụ lục hoặc cuối Mốc neo tổng quan), trong đó nêu rõ: `Dành cho bạn - top` giữ mạch đọc (diễn giải ngược theo `100% - Exit View`), `Đọc thêm (Stream)` có `Exit View` cao là bình thường vì nằm cuối trang, `Tin đọc nhiều` & `Cụm 13 box chuyên mục (boxcate1–13)` ở cột phụ 1/3 PC, `Tin liên quan` PC gồm 1 ảnh + 2 link chữ, và ghi rõ Mobile chưa xác minh sơ đồ giao diện.
- **Ngân sách biểu đồ 3–4 hình & caption ảnh trong memo:** ngoài 2–3 biểu đồ chính, cho phép thêm biểu đồ thứ 4 dạng `grouped_bar` phân kỳ so sánh `Click WoW (%)` giữa PC và Mobile khi 2 nền tảng biến động trái chiều rõ rệt. Caption ảnh không lặp nguyên văn tiêu đề xanh đậm đã nằm trong ảnh PNG; chỉ viết 1 dòng ghi chú/nguồn ngắn.
- **Văn phong Executive tự nhiên & chống nhồi số:** không lặp nhãn `[SỐ LIỆU]` cơ học ở mọi bullet trong cùng 1 Phát hiện (chỉ dùng ở `Headline` hoặc ý mở đầu chính; giữ `[GIẢ THUYẾT]` cho suy luận và `[CẦN XÁC NHẬN]` cho câu hỏi ngoài dữ liệu). Diễn đạt giả thuyết bằng câu văn 2 vế tự nhiên (`**Giả thuyết:** ... **Kiểm chứng:** ...`) thay cho chuỗi cụt `Ủng hộ: ... Chưa đủ: ... Kiểm chứng: ...`. Không nhồi `>= 8` token số vào một bullet văn xuôi (chuyển sang bảng mini/Scorecard). Trong thân bài dùng cụm `"lượt tiếp cận box/ngày"` thay cho `user-box-days/ngày` (chỉ giữ đúng 1 câu chú thích chuẩn `user-box-days, không phải người dùng độc nhất` ở đầu Phụ lục).
- **Bảng giao việc tuần 2 làn (5–6 đầu việc):** cân bằng **Làn P0** (Điều tra & Xác minh tuần này: Thứ Ba–Thứ Tư) và **Làn P1/P2** (Tối ưu Sản phẩm / UX / Thuật toán vào Sprint: Thứ Sáu / Sprint tới, gắn hành động cụ thể trên thiết bị đã xác minh UI và tôn trọng ràng buộc doanh thu giữ nguyên dải banner QC).

## 2. Quy ước Dấu & Làm tròn Số liệu
- Toàn bộ làm tròn sử dụng quy tắc `round()` (half-even) nhất quán với Python/notebook.
- **Độ chi tiết theo quy mô số trên memo gửi lãnh đạo:**
  - Số lượng lớn (`PV/ngày`, `view/ngày`, `click/ngày`, `delta click/ngày`, `user_views/ngày` khi `>= 10`): **làm tròn số nguyên** có dấu phẩy phân cách hàng nghìn (ví dụ: `45,200`, `1,050,000`, `-1,200`; tránh `.00` hoặc `.57`).
  - Tỷ lệ (`%`, `pp`), độ sâu đọc (`Depth`), tỷ số (`Ax`): **2 chữ số thập phân** (ví dụ: `-4.20%`, `-1.80pp`, `2.40`, `5.20x`).
- **Bảng KPI Phụ lục A & B (11 cột trên khổ ngang A4 + dòng Tổng):** chuẩn cột `Box | View/ngày | Tỷ trọng View (%) | Click/ngày | Click WoW | CTR (%) | CTP (%) | CTP WoW | Exit View (%) | Đóng góp (pp) | Độ bền`. Bắt buộc có **`CTP (%)` tuyệt đối** cạnh `CTP WoW`, có `View/ngày`, có dòng **`Tổng toàn Detail`** ở cuối bảng A & B, và 1 dòng giải thích ký hiệu ngắn ngay đầu Phụ lục (`pp`, `n/m`, ngưỡng tham chiếu `CTR ≥ 2.00%`, `CTP ≥ 10.00%`).
- **Trong bảng KPI & nhãn biểu đồ:** luôn dùng `signed_formatted` có dấu tường minh (ví dụ: `+3.10%`, `-4.20%`, `-1.80pp`).
- **Trong câu văn sau động từ chỉ hướng (`tăng`, `giảm`):** luôn dùng `abs_formatted` (giá trị tuyệt đối) để tránh lỗi lặp dấu.
  - Đúng: `"Tổng click giảm 4.20% so với tuần trước"` hoặc `"Tổng click tăng 3.10%"`.
  - Sai (CẤM): `"Tổng click giảm -4.20%"`.

## 3. Thẻ Bằng chứng (Evidence Tags)
Mọi nhận định phân tích và đề xuất được hệ thống tự động gắn thẻ theo nguồn chứng cứ:
- `[DATA]`: Số liệu đo trực tiếp từ `facts[]` đã qua kiểm định.
- `[GIẢ THUYẾT LAYOUT]`: Diễn giải dựa trên sơ đồ UI đã xác minh (`ui_layout.pc`) hoặc quy tắc `lever_rules`.
- `[CẦN KIỂM CHỨNG]`: Nhận định định tính chưa được neo trực tiếp vào sơ đồ UI hoặc bảng số liệu.
- Trong **Weekly Memo (Executive Surface):** chỉ gắn `[SỐ LIỆU]` ở `Headline` hoặc ý mở đầu chính mỗi Phát hiện (không lặp cơ học ở mọi bullet nối tiếp); giữ `[GIẢ THUYẾT]` cho câu văn 2 vế `**Giả thuyết:** ... **Kiểm chứng:** ...` và `[CẦN XÁC NHẬN]` cho câu hỏi ngoài dữ liệu.

## 4. Ràng buộc Độ bền, Nền nhỏ & Ngữ cảnh trống
- Khi `robust == False`: **CẤM** dùng các từ `"tăng mạnh"`, `"giảm mạnh"`, `"duy nhất"`, `"vững"`, `"áp đảo"`. Bắt buộc nêu rõ ngày đột biến chi phối và mức WoW sau khi loại cặp cùng-thứ đó.
- **Nhãn cột Độ bền rõ chiều ngày & gọn hóa footnote `(*1)`:** luôn ghi rõ hướng biến động (ví dụ: `Bền (giảm 7/7)`, `Bền (giảm 6/7)`); cấm ghi gây hiểu nhầm ngược kiểu `Bền (0/7)` hay `Bền (1/7)`. Các box trượt độ bền chỉ do thiếu số ngày cùng chiều (`3/7` hoặc `4/7`) ghi gọn ngay trong ô (ví dụ: `Chưa bền (giảm 4/7 — do T4)`), không tạo footnote riêng. **Chỉ đánh số `(*1)`, `(*2)`** cho các box cần giải thích đảo dấu / hụt >50% biên độ khi bỏ 1 ngày chi phối (khi đủ `>= 5/7` ngày cùng chiều vẫn giữ từ khóa lý do ngắn ngay trong ô như `Chưa bền — do T5 (*1)` và đặt diễn giải đầy đủ từ `robust_summary_vi` ở ghi chú đánh số dưới bảng).
- Khi box không đủ ngưỡng `eligible_for_wow == False`: hiển thị `n/m` (chữ xám `#6C757D`) ở cả bảng lẫn audit; **cột `Click WoW`, `CTP WoW` và `Đóng góp (pp)` đều nhất quán ghi `n/m` (hoặc `—`)**, không trộn `n/m` với số pp nhỏ như `+0.02pp` hay `-0.01pp`; cấm kéo vào câu insight biến động.
- Nhóm chuyển động rỗng: dùng nguyên văn *"Không có box nào đóng góp biến động vượt ngưỡng ±0.5 điểm phần trăm trong kỳ"*.
- Khi `context/period_notes.md` trống hoặc không tồn tại: hiển thị nguyên văn *"Không có ghi chú nào được cung cấp"*.
- Cấm tuyệt đối cụm `"% người dùng"`, `"người dùng độc nhất"` cạnh KPI cấp box (`user_box_days`).
- Cấm suy diễn vị trí giao diện, funnel drop hoặc dải 3 banner QC cho **Mobile** khi `ui_layout.mob.status == unknown`.

## 5. Vệ sinh bề mặt gửi lãnh đạo (Executive Surface)
- **CẤM** chèn mã truy vết nội bộ (`c-0001`, `c-0016`), `box_id` thô tiếng Anh (`foryou1`, `related_btv`, `cothebanquantam`, ...) hoặc cú pháp/cờ lập trình (`= true/false`, `==`, `[]`, `insufficient_history`, `ui_layout.mob.status`, `is_caution_volume`) lên `memo.md` / `memo.docx` gửi lãnh đạo.
- Trong mục *Câu hỏi cần người trả lời*, chỉ giữ **1–2 câu hỏi xác nhận/quyết định** dành riêng cho Lãnh đạo/Ban Biên tập (hoặc dẫn chiếu siêu gọn tới mã P0), **cấm chép lại nguyên văn các dòng P0** trong Bảng giao việc tuần và không lặp lại dãy `%` chi tiết đã trình bày ở phần phát hiện chính; dẫn chiếu ngắn gọn `(xem Phát hiện X)`.
- Mọi bảng Markdown có cột `CTP WoW` bắt buộc có cột `CTP (%)` tuyệt đối đi kèm; mọi bullet văn xuôi ngoài bảng không được chứa `>= 8` token số.
