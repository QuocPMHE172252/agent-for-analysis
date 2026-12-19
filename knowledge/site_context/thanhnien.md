# Ngữ cảnh tĩnh site: Báo Thanh Niên (`thanhnien`)

> File này chỉ chứa kiến thức tĩnh về cấu trúc sản phẩm, vai trò box, ràng buộc kinh doanh và định nghĩa/ngưỡng tham khảo. **Không chứa bất kỳ số liệu hay ngày của kỳ báo cáo nào.**

---

## 1. Thông tin chung

- **Mã site (`site_id`):** `thanhnien` (`Báo Thanh Niên`).
- **Tiền tố box trang chi tiết (`detail_pattern`):** `tn_detail_*`.
- **Thiết bị phân tích chuẩn:** `pc` (PC Desktop) và `mob` (Mobile Web).
- **Traffic `others`:** Được giữ trong `site_daily` để audit nhưng tách khỏi KPI chuẩn PC/Mobile.
- **Phân hoạch dữ liệu:** Kho `box_daily` giữ toàn bộ dòng theo khóa `(date, device, box_name_raw)`. Box chưa đăng ký (như `tn_home_*`, `tn_cate_*`, `cross_device_known`, `unmapped_detail`, `non_detail_other`) mang `box_id = "unmapped"` và không bị loại bỏ.

---

## 2. Sơ đồ UI trang Detail trên PC (`status: verified`)

Nguồn xác minh: `Thanh niên PC - Vị trí các Box Rec trên trang detail.pdf`.

| Tầng | Khu vực trên trang | Box | Định dạng hiển thị |
|---|---|---|---|
| **Tầng 1** | Giữa thân bài | `foryou1` | 3 dòng link chữ không ảnh xen giữa đoạn văn |
| **Tầng 2** | Sát kết bài (trước Bình luận) | `related_btv`, `related_alg` | 1 bài đầu có ảnh kèm 2 dòng link chữ nhỏ bên dưới |
| **Tầng 3** | Dưới Bình luận (2 cột ngang) | `foryou2` (trái 2/3), `tindocnhieu` (phải 1/3) | Trái: lưới 6 ảnh; Phải: 5 dòng chữ đánh số |
| **Dải banner QC** | Giữa Tầng 3 và Tầng 4 | *(quảng cáo)* | **3 banner quảng cáo phân cách** |
| **Tầng 4** | Dưới dải 3 banner QC | `cothebanquantam` | Full-width gồm 7 bài có ảnh |
| **Tầng 5** | Cuối trang (2 cột dọc) | `stream` (trái 2/3), `boxcate_1_13` (phải 1/3) | Trái: luồng Đọc thêm; Phải: chuỗi 13 box chuyên mục |

**Ràng buộc & lưu ý quan trọng trên PC:**
- **Ràng buộc doanh thu:** Dải 3 banner QC giữa Tầng 3 và Tầng 4 là nguồn doanh thu quảng cáo — **KHÔNG đề xuất xóa hoặc giảm số lượng banner**.
- **Cặp phễu theo dõi:** `foryou2` (Tầng 3) → `cothebanquantam` (Tầng 4) đi qua dải 3 banner QC. Khi đánh giá mức sụt view giữa hai box này, cần đối chiếu với mức sụt giữa các cặp tầng liền kề khác trên PC trước khi kết luận bất thường.
- **Hiển thị có điều kiện:** `tn_detail_dongsukien` (`dongsukien`) chỉ xuất hiện theo tuyến bài sự kiện, không cố định trên mọi bài detail.

---

## 3. Sơ đồ UI trang Detail trên Mobile (`status: unknown`)

- **CHƯA CÓ** sơ đồ giao diện Mobile được xác minh (`allow_layout_claims = false`, `allow_funnel_claims = false`, `allow_ad_band_claims = false`).
- **Quy tắc bắt buộc:** Tuyệt đối **không** khẳng định về vị trí trên/dưới, thứ tự tầng, phễu rơi giữa các box hay sự hiện diện của dải banner QC trên Mobile. Mọi giả thuyết liên quan đến bố cục Mobile chỉ được phép nêu dưới dạng câu hỏi `[CẦN XÁC NHẬN]`.

---

## 4. Vai trò các box đã đăng ký

| `box_id` | Tên hiển thị | Loại nguồn (`source_type`) | Nhóm | Ngữ nghĩa `exit_semantics` & lưu ý đọc số |
|---|---|---|---|---|
| `stream` | Đọc thêm (Stream) | `stream` | `rec` | `terminal` — luồng đọc cuối trang |
| `foryou2` | Dành cho bạn - bot (ALG) | `alg` | `rec` | `normal` — lưới ảnh cá nhân hóa dưới bình luận (PC) |
| `related_btv` | Tin liên quan (BTV) | `btv` | `rec` | `normal` — box biên tập tay, dùng làm **đối chứng** với `related_alg` |
| `cothebanquantam` | Có thể bạn quan tâm (ALG) | `alg` | `rec` | `normal` — full-width dưới dải 3 banner QC (PC) |
| `foryou1` | Dành cho bạn - top (ALG) | `alg` | `rec` | `retention_proxy` — vai trò **giữ chân** giữa thân bài nên **CTR thấp là bình thường**; ưu tiên theo dõi Exit View |
| `related_alg` | Tin liên quan (ALG) | `alg` | `rec` | `normal` — thuật toán gợi ý tin liên quan, đặt cùng vùng với `related_btv` trên PC |
| `tindocnhieu` | Tin đọc nhiều (ALG) | `alg` | `rec` | `normal` — danh sách chữ đánh số |
| `dongsukien` | Dòng sự kiện | `editorial_event` | `other_detail` | `normal` — hiển thị có điều kiện (`allow_partial_days = true`) |
| `boxcate_1_13` | Cụm 13 box chuyên mục | `category_strip` | `other_detail` | `normal` — gộp 13 box chuyên mục cuối trang |

- **Cross-device đã biết (`cross_device_known`):** Các tên box mang hậu tố thiết bị này nhưng ghi nhận trên thiết bị kia; được tách riêng để tránh làm bẩn nhóm ALG vs phi-thuật toán.

---

## 5. Cách hiểu chỉ số & ngưỡng tham khảo tĩnh

- **`user_views` / `user_clicks` cấp box là `user-box-days`:** Là số người dùng duy nhất theo từng `(ngày, thiết bị, box)`. Khi cộng dồn qua nhiều ngày hoặc nhiều box **không phải** unique users toàn kỳ và không được diễn giải thành `% người dùng độc nhất`.
- **Trọng số tổng hợp:** `Exit View (%)` tính trọng số `Total View`; `Click Depth` tính trọng số `Total Click` trên ngày có click.
- **`User Click Any Rec` (nếu đọc file thô):** Giá trị lặp lại theo `(ngày, thiết bị)` — cấm `sum()` theo box.
- **Ngưỡng tham khảo tĩnh:**
  - CTR đạt chuẩn: `>= 2.0%`; CTP đạt chuẩn: `>= 10.0%`; biên sát ngưỡng: `±3.0%`.
  - Số click tối thiểu để tính `Click Depth`: `30` click (ít hơn trả `n/m`).
  - Ngưỡng tối thiểu đủ điều kiện tính WoW: trung bình `>= 50` click/ngày và tuần nền `>= 350` click (dưới ngưỡng trả `n/m`; dưới `150` click/ngày gắn lưu ý nền nhỏ).
  - Biến động đáng kể (`material_wow_pct`): `>= 5.0%`; mover đóng góp đáng chú ý: `|contrib_pp| >= 0.5pp`.
  - Chênh lệch tiếp cận tối đa để coi là đối chứng công bằng (`exposure_matched`): `<= 10.0%`.
