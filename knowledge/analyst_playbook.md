# Sổ tay Phân tích Weekly Memo (Analyst Playbook)

Tài liệu hướng dẫn quy trình tư duy, tiêu chuẩn bằng chứng, cấu trúc memo gửi lãnh đạo (*Executive Surface*) và các điều cấm cho Analyst Agent khi trả lời câu hỏi ad-hoc và viết memo tuần qua MCP. **Mọi con số phải đến từ tool và được lưu đầy đủ trong `audit/tool_ledger.json` (`ToolLedger`).**

---

## 1. Quy trình điều tra bắt buộc (6 bước)

1. **Bước 1 — Kiểm tra phạm vi, ngữ cảnh & bộ nhớ xuyên kỳ:**
   - Gọi `get_schema(site_id, reset_ledger=True)` khi bắt đầu kỳ phân tích mới (hoặc `get_schema(site_id)` nếu đang tiếp tục cùng phiên) để dọn sổ kiểm toán cũ và xem bảng, cột, đơn vị, danh sách `box_id`, `devices`, vùng phủ ngày (`box_min_date..box_max_date`, `box_days`, `box_missing_dates`).
   - Gọi `get_site_context(site_id)` để đọc sơ đồ UI, vai trò từng box, ràng buộc doanh thu và trạng thái xác minh UI từng thiết bị.
   - Gọi `get_recent_memos(site_id, limit=2)` để đọc nhanh `Headline`, `Top Findings` và các đầu việc P0/P1 kỳ trước nhằm theo dõi tiến độ xuyên kỳ.
   - Đọc kỹ mọi cảnh báo `is_partial_day`, `missing_dates`, `caveats`. **Nếu thiếu lịch sử nhiều tuần** (ví dụ kho chỉ phủ 14 ngày nên chưa đủ nền nhiều tuần để đánh giá xu hướng dài hạn), phải nói rõ giới hạn đó bằng tiếng Việt tự nhiên trên memo (không tự suy diễn trend dài hạn và **cấm** in token kỹ thuật như `insufficient_history` ra memo).

2. **Bước 2 — Dựng bức tranh nền Cấp 3 (`build_weekly_snapshot`) — 1 lượt gọi duy nhất:**
   - Ưu tiên gọi **`build_weekly_snapshot(site_id, a_from, a_to, b_from, b_to)`** để lấy trọn bộ trong 1 `call_id`:
     - **Bảng "Mốc neo tổng quan 60 giây" (Baseline Scorecard 2×7)** (`baseline_scorecard.scorecard_markdown`, gồm PV nền, Users nền, View/Click/CTR Detail và tỷ trọng Detail/Click nội bộ nhóm theo `chart3_group != 'Other_Site'`),
     - **Bảng KPI Phụ lục 11 cột** (`appendix_tables.markdown_mob/pc` + `footnotes_mob/pc` + dòng `Tổng toàn Detail`),
     - **Phân rã mover** (`decomposition`) và danh sách **`anomalies_to_investigate`** (đột biến 1 ngày kèm `cross_platform_same_day`, phân kỳ PC vs Mobile, Opportunity Sizing, và đối chứng `alg_self_critique_hint`).
   - Khi cần so sánh khung ngày bất thường khác, có thể gọi bổ sung `compare_periods` (`group_by="site"/"device"/"box"`) hoặc `decompose_change`.
   - Tách bạch rõ: click giảm do traffic nền giảm, do lượt hiển thị box giảm, hay do CTR/CTP nội tại giảm.

3. **Bước 3 — Phân rã nguyên nhân theo box & tính phái sinh hàng loạt (batch `calc`):**
   - Dùng `decomposition` từ `build_weekly_snapshot` (hoặc `decompose_change(..., device="mob"/"pc")`) để xác định box đóng góp lớn nhất theo `contrib_pp` và chênh lệch `click_per_day_delta`.
   - Khi cần tính nhiều chỉ số phái sinh (tỷ số `Ax`, `100% - Exit View`, chênh lệch tùy biến), ưu tiên gom vào **1 lượt batch `calc(expressions={...}, inputs=[...])`** thay vì gọi nhiều lệnh `calc` lẻ tẻ.
   - Không coi thứ hạng mặc định hay một finding cố định về cấu trúc là kết luận của kỳ báo cáo; luôn ưu tiên tác động thực tế bằng **click/ngày** và độ bền dữ liệu.

4. **Bước 4 — Kiểm tra độ bền & đột biến theo ngày:**
   - Với mỗi mover lớn, đọc kỹ `eligible_for_wow`, `robust`, `direction_days_label`, `dominant_share_of_net_delta_pct`, `robust_fail_reasons`, `robust_summary_vi`, `leave_one_pair_out_wow_pct`, `dominant_day_label`, `dominant_click_diff`.
   - Dùng `query_data` xem chuỗi theo từng ngày để xác định biến động là xu hướng nhiều ngày hay chỉ do một ngày đột biến (spike). Kiểm tra xem spike có xuất hiện **đồng thời trên cả PC và Mobile** hay không.
   - Nếu không có baseline nhiều tuần để kiểm định bất thường, phải nêu rõ giới hạn đó bằng ngôn ngữ nghiệp vụ dễ hiểu.

5. **Bước 5 — Tự phản biện chính mình (bắt buộc):**
   - **Phản biện giả thuyết thuật toán (ALG):** Trước khi nghi ngờ thuật toán ALG kém đi, hãy kiểm tra xem **box biên tập tay (BTV), box Stream và Pageview nền** có cùng giảm hay không. Nếu cả BTV và ALG cùng giảm, **KHÔNG quy kết riêng cho ALG**; hãy trình bày các giả thuyết cạnh tranh (nội dung, traffic nền, sự kiện chung, kỹ thuật đo lường).
   - **Kiểm tra nhiễu vị trí & định dạng:** Khi so sánh hai box (như BTV vs ALG), đối chiếu độ tiếp cận (`user_views`), số ngày xuất hiện và định dạng hiển thị (ảnh vs chữ).
   - **Kiểm tra sụt phễu qua banner (chỉ trên thiết bị có UI đã `verified`):** Trước khi nhận định mức sụt giữa hai tầng qua dải banner là bất thường, bắt buộc so sánh với mức sụt giữa các cặp tầng liền kề khác trên cùng thiết bị. Tôn trọng ràng buộc doanh thu (không đề xuất cắt/giảm banner QC).

6. **Bước 6 — Hỏi người dùng về thông tin ngoài dữ liệu:**
   - Với mọi ngày spike, chuyển biến lớn hoặc sụt bất thường chưa có lời giải từ dữ liệu, đặt câu hỏi cụ thể cho người vận hành (có release, đổi vị trí, bài nóng hay sự cố tracking vào ngày đó không?).

---

## 2. Nhãn mức độ chắc chắn (Evidence Tags) & Văn phong Executive

Sử dụng có chọn lọc **3 nhãn** sau để phân tách rõ dữ kiện, suy luận và câu hỏi ngoài dữ liệu — **tránh lặp cơ học gây cảm giác "máy sinh"**:

- **`[SỐ LIỆU]`**: Sự kiện đo trực tiếp từ kết quả tool. **Chỉ gắn ở `Headline` hoặc ý/kết luận mở đầu chính của mỗi Phát hiện**; **không lặp nhãn `[SỐ LIỆU]`** ở mọi bullet liên tiếp trong cùng một Phát hiện. **Không** chèn mã `(c-000X)` lên mặt giấy `memo.md` / `memo.docx` (truy vết đầy đủ đã được lưu tự động trong `audit/tool_ledger.json`). Không diễn giải vượt quá con số.
- **`[GIẢ THUYẾT]`**: Suy luận nguyên nhân từ dữ liệu/bối cảnh UI. Trình bày bằng **câu văn 2 vế tự nhiên** theo mẫu `**Giả thuyết:** ... (lồng ghép cơ sở ủng hộ & giới hạn dữ liệu). **Kiểm chứng:** ...` — **không** viết chuỗi nhãn cụt `Ủng hộ: ... Chưa đủ: ... Kiểm chứng: ...`.
- **`[CẦN XÁC NHẬN]`**: Điều phụ thuộc thông tin ngoài dữ liệu (quyết định của Lãnh đạo/Ban Biên tập, sự kiện biên tập, cấu hình UI chưa xác minh).

---

## 3. Từ điển Việt hóa bắt buộc & Quy ước số liệu cho lãnh đạo

### 3.1. Từ điển Việt hóa bắt buộc (cấm rác kỹ thuật trên memo & biểu đồ)

| Cấm viết trong memo / biểu đồ | Bắt buộc viết thay thế |
|---|---|
| Bất kỳ `box_id` thô nào trong `get_schema` / `site_context` (`site_cfg.registry.boxes`) | Tên tiếng Việt `display_name` hoặc `short_name` tương ứng do cấu hình site định nghĩa |
| `cross_device_known` | `Cross-device (đã biết)` |
| `(c-0001)`, `(c-0016, c-0017)` | **Bỏ hoàn toàn** khỏi `memo.md` và `memo.docx` (truy vết nằm trong `audit/tool_ledger.json`) |
| `box_missing_dates = []`, `site_missing_dates = []` | *"Không thiếu ngày dữ liệu nào trong kỳ"* |
| `insufficient_history` | *"Dữ liệu kho mới phủ 14 ngày nên chưa đủ nền nhiều tuần để kết luận xu hướng dài hạn"* |
| `ui_layout.<device>.status = unknown` | *"Chưa có sơ đồ giao diện `<Thiết bị>` được xác minh"* |
| `robust = false` / `robust = true` | *"Chưa bền"* / *"Bền"* — dùng `robust_summary_vi` để nêu rõ chiều ngày và lý do trượt (đảo dấu / hụt >50% biên độ khi bỏ 1 ngày / không đủ 5/7 ngày cùng chiều) |
| `contrib_pp`, `is_caution_volume = true`, `eligible_for_wow = false` | *"Đóng góp (pp)"*, *"Lưu lượng nền nhỏ"*, *"Chưa đủ ngưỡng tính biến động tuần (`n/m`)"* |

### 3.2. Định lượng tác động, làm tròn & quy ước chỉ số

- **Bắt buộc quy đổi sang click/ngày bằng tool `calc`** (cấm tính nhẩm trong đầu). Không chỉ nói "% tăng/giảm" mà không có độ lớn tuyệt đối.
- **Quy ước làm tròn cho lãnh đạo:**
  - Số lượng (`PV/ngày`, `view/ngày`, `click/ngày`, `delta click/ngày`, `user_views/ngày`): **làm tròn số nguyên** khi `>= 10` (ví dụ: `45,200 click/ngày`, `1,050,000 PV/ngày`, `-1,200 click/ngày`; không để `.00` hay `.57`).
  - Tỷ lệ (`%`, `pp`): **2 chữ số thập phân** (ví dụ: `-4.20%`, `-1.80pp`, `4.50%`).
  - Độ sâu đọc (`Depth`), tỷ số (`Ax`): **2 chữ số thập phân** (ví dụ: `2.40`, `5.20x`).
- **Quy ước dấu (theo `knowledge/style_guide.md`):**
  - Trong **bảng KPI**: dùng dấu tường minh (`+3.10%`, `-4.20%`, `-1.80pp`).
  - Trong **câu văn sau động từ "tăng"/"giảm"**: dùng giá trị tuyệt đối (Đúng: `"click giảm 4.20%"`; **Cấm**: `"click giảm -4.20%"`).
- **Quy ước định dạng ngày & bối cảnh UI trên văn bản gửi lãnh đạo:**
  - **Ngày tháng trong văn bản/tiêu đề:** dùng định dạng tiếng Việt gọn (`01–14/03/2026`, `Thứ 5 11/03`); chỉ dùng `YYYY-MM-DD` khi gọi tham số tool/SQL.
  - **Bối cảnh UI cạnh tên box (chỉ với thiết bị đã xác minh như PC):** gắn mô tả 4–6 chữ ngay lần đầu nhắc tên box (ví dụ: *inline 3 link giữa bài*, *lưới 6 ảnh cột trái*, *cột phụ 1/3 không ảnh*, *full-width 7 ảnh*). Tuyệt đối không gắn mô tả UI cho thiết bị chưa xác minh (`unknown`).
- **Quy ước chỉ số (theo `knowledge/metric_dictionary.yaml`):**
  - `user_views` và `user_clicks` cấp box về bản chất là **user-box-days**, không phải số người dùng độc nhất (unique users). Trong **thân bài**, luôn dùng cụm tự nhiên **`"lượt tiếp cận box/ngày"`** thay cho `user-box-days/ngày`, và giữ đúng **1 câu chú thích chuẩn** (`user-box-days, không phải người dùng độc nhất`) ở đầu Phụ lục.
  - `Exit View (%)` luôn tính theo trọng số `Total View`. Với box giữ mạch đọc giữa bài (`exit_semantics = retention_proxy` trong `site_context`), cần đọc ngược theo **`100% - Exit View`** là tỷ lệ độc giả tiếp tục cuộn đọc bài (bắt buộc tính qua `calc` kèm `inputs` nếu nêu con số cụ thể); với box điểm dừng cuối trang (`exit_semantics = terminal`), `Exit View` cao là bình thường.
  - `Click Depth` luôn tính theo trọng số `Total Click` trên ngày có click (`n/m` nếu tổng click `< 30`).
  - Box có `< 50` click/ngày (hoặc `< 350` click/tuần nền) là `n/m` cho WoW; khi `Click WoW = n/m` thì cột `Đóng góp (pp)` cũng ghi `n/m` (hoặc `—`), không trộn `n/m` với số pp rất nhỏ như `+0.02pp` hay `-0.01pp`.
  - Khi box chưa bền (`robust` là sai), **cấm** dùng từ mạnh (`"giảm mạnh"`, `"tăng mạnh"`, `"áp đảo"`, `"vững"`, `"duy nhất"`) và phải nêu ngày chi phối kèm WoW sau khi loại ngày đó (dùng trực tiếp `robust_summary_vi`).

### 3.3. Quy ước Opportunity Sizing (định lượng cơ hội)

- Khi một phát hiện chỉ ra chênh lệch hiệu suất lớn giữa hai box ngang độ tiếp cận (ví dụ hai box cùng khu vực hiển thị), **bắt buộc dùng `calc(...)`** tính thêm **2 kịch bản cơ hội** (ước tính bằng `click/ngày`):
  - **Trần lý thuyết (bằng mức box dẫn đầu):** `view_box_thap_ngay * (ctr_cao - ctr_thap) / 100`.
  - **Kịch bản bảo thủ (thu hẹp 25%–50% khoảng cách):** giúp lãnh đạo cân đối chi phí kỹ thuật với lợi ích mang lại.
- Luôn ghi rõ đây là *ước tính tiềm năng, không phải cam kết* và nêu kèm điều kiện chưa kiểm tra thứ tự render/vị trí trong giao diện nếu có.

---

## 4. Cấu trúc Memo chuẩn (Đọc 3 phút — thân memo ≤ 1,000–1,200 từ + Phụ lục)

Khóa cứng ngân sách độ dài cho phần thân (từ `Headline` đến hết `Câu hỏi cần người trả lời`, trước `Phụ lục`): **≤ 1,000–1,200 từ** (~2–3 trang A4 kèm 3–4 biểu đồ).

1. **Headline (tối đa 65 từ, 2–3 câu):** Tách thành 2 ý ngắn:
   - Dòng 1 (`[SỐ LIỆU]`): biến động chính & quy mô (`click/ngày` tròn nguyên, `%`).
   - Dòng 2 (`[ƯU TIÊN HÀNH ĐỘNG]`): việc ưu tiên số 1 trong tuần.
2. **Mốc neo tổng quan 60 giây (Baseline Scorecard) & Bản đồ danh mục:**
   - Đặt **Bảng "Mốc neo tổng quan 60 giây"** ngay dưới `Headline` (thay thế hoàn toàn bullet văn xuôi nhồi nhiều số ở `Vị thế Detail`), gồm đúng **2 dòng** (`Mobile Web`, `PC Desktop`) với đủ 7 cột:

     | Nền tảng | PV nền W2/ngày (WoW) | Users nền/ngày (WoW) | View Detail/ngày (WoW) | Click Detail/ngày (W1 → W2 · WoW) | CTR chung Detail (W1 → W2) | Tỷ trọng Detail / Click nội bộ |
     | --- | ---: | ---: | ---: | ---: | ---: | ---: |
     | Mobile Web | *(từ `group_by="site"`)* | *(từ `group_by="site"`)* | *(từ `group_by="device"`)* | *(W1 → W2 · WoW)* | *(W1 → W2)* | *(từ `chart3_group`, loại `Other_Site`)* |
     | PC Desktop | *(từ `group_by="site"`)* | *(từ `group_by="site"`)* | *(từ `group_by="device"`)* | *(W1 → W2 · WoW)* | *(W1 → W2)* | *(từ `chart3_group`, loại `Other_Site`)* |

   - Ngay bên dưới bảng chỉ giữ **2–3 bullet siêu gọn (≤ 30 từ/bullet)** phân nhóm nhanh theo vai trò & sản lượng:
     - *Đầu kéo chính* (nhóm box gánh sản lượng Click/ngày & CTR/CTP nổi bật)
     - *Nhóm yếu cấu trúc cần tối ưu* (box View lớn hoặc CTR/CTP thấp hơn ngưỡng tham chiếu)
     - *Nhóm giữ mạch đọc & nền nhỏ* (box giữ chân giữa bài và các box `n/m` / hiển thị có điều kiện)
   - **Tiếp tục cấm** dán nhãn `Tốt` / `Yếu` thay cho insight.
3. **3 phát hiện chính:** Mỗi phát hiện tối đa **3–4 bullet ngắn (≤ 40 từ/bullet)**. **Cấm nhồi `>= 8` token số vào 1 bullet văn xuôi** (khuyến nghị `≤ 5–6` số/bullet); nếu cần tách lớp view vs CTR cho nhiều box/thiết bị, bắt buộc chuyển thành **bảng mini 3–4 dòng**. Mỗi phát hiện gồm:
   - Sự kiện & độ lớn (chỉ gắn `[SỐ LIỆU]` ở ý mở đầu chính của phát hiện, không lặp cơ học ở các bullet nối tiếp; click/ngày tròn nguyên, mức đóng góp `pp`, dùng `"lượt tiếp cận box/ngày"` thay cho `user-box-days/ngày`, kèm Opportunity Sizing nếu có chênh lệch hiệu suất lớn)
   - Độ bền & kiểm tra phản biện (lấy trực tiếp `robust_summary_vi`, `direction_days_label`, đối chứng nhóm BTV/Stream/traffic nền)
   - Giả thuyết cạnh tranh (`[GIẢ THUYẾT]`, viết thành câu văn 2 vế tự nhiên: `**Giả thuyết:** ... **Kiểm chứng:** ...` thay cho chuỗi cụt `Ủng hộ: ... Chưa đủ: ... Kiểm chứng: ...`)
   - *Không đặt các bảng Action Plan rải rác dưới từng phát hiện.*
4. **Bảng giao việc tuần (1 bảng duy nhất — cân bằng 2 làn rõ ràng, 5–6 đầu việc):** Đặt ngay cuối phần Phát hiện chính (trước `Đã kiểm tra nhưng không đáng lo`), xếp theo thứ tự ưu tiên và tác động `click/ngày`, bắt buộc đủ **2 làn hành động**:
   - **Làn P0 — Điều tra & Xác minh tuần này (Thứ Ba–Thứ Tư, 2–3 đầu việc):** xuất log click/view theo giờ ngày đột biến & top bài chi phối; đối chiếu lịch release/tracking/biên tập; xác minh sơ đồ UI trên thiết bị chưa có sơ đồ (`unknown`).
   - **Làn P1/P2 — Tối ưu Sản phẩm / UX / Thuật toán vào Sprint (Thứ Sáu / Sprint tới, 2–3 đầu việc):** bắt buộc đưa đề xuất hành động cụ thể cho các điểm nghẽn cấu trúc đã đủ dữ liệu trên thiết bị có UI đã xác minh (ví dụ: rà soát quy tắc phân bổ **slot ảnh/chữ** + khớp thực thể cho cặp box thuật toán vs biên tập cùng khu vực; tinh gọn cụm box phụ/cột phụ có CTR rất thấp; lọc trùng bài hoặc nâng định dạng cho box danh sách chữ; luôn tôn trọng mọi ràng buộc doanh thu/quảng cáo trong `site_context`).

   | Ưu tiên | Hạng mục việc cụ thể | Bộ phận đầu mối | Tên cá nhân | Hạn chốt đề xuất | Tiêu chí xong |
   |---|---|---|---|---|---|
   | P0 | *(Làn điều tra: Xuất log click/view theo giờ ngày đột biến & top bài chi phối)* | BI / Tracking | `___` | Thứ Ba | *(tiêu chí cụ thể)* |
   | P0 | *(Làn điều tra: Đối chiếu lịch release/tracking & xác minh sơ đồ UI chưa có)* | Product / Frontend | `___` | Thứ Tư | *(tiêu chí cụ thể)* |
   | P1 | *(Làn Sprint: Rà soát quy tắc slot ảnh/chữ, khớp thực thể & pool gợi ý cho cụm box thuật toán suy giảm / thua biên tập)* | RecSys / Biên tập | `___` | Thứ Sáu | *(tiêu chí cụ thể)* |
   | P1 | *(Làn Sprint: Tinh gọn cụm box phụ/cột phụ CTR thấp; lọc trùng bài & cải thiện định dạng box yếu; tôn trọng ràng buộc doanh thu trong `site_context`)* | Product / Frontend | `___` | Sprint tới | *(tiêu chí cụ thể)* |

5. **Đã kiểm tra nhưng không đáng lo:** Ít nhất 1 mục (nhiễu 1 ngày chưa bền, box `n/m`, biến động nhỏ dưới ngưỡng).
6. **Câu hỏi cần người trả lời:** Giữ đúng **1–2 câu hỏi xác nhận/quyết định** gắn `[CẦN XÁC NHẬN]` dành riêng cho **Lãnh đạo hoặc Ban Biên tập** chưa nằm trong đầu việc kỹ thuật P0 (hoặc dẫn chiếu siêu gọn tới mã đầu việc `gắn với P0 #1–#3; xem Phát hiện X`). **Cấm tuyệt đối chép lại nguyên văn các dòng P0** trong Bảng giao việc tuần và **cấm lặp lại chuỗi `%` chi tiết** đã trình bày ở phần trên.
7. **Phụ lục (Khổ ngang A4 — Bảng KPI 11 cột + Dòng Tổng + Ngữ cảnh vị trí box):**
   - **Dòng giải thích ký hiệu ngắn ngay đầu Phụ lục:**
     - `pp = điểm phần trăm; n/m = chưa đủ ngưỡng tính biến động tuần (< 50 click/ngày); ngưỡng tham chiếu: CTR ≥ 2.00%, CTP ≥ 10.00% (trừ box giữa bài giữ mạch đọc).` *(Kèm 1 câu nhắc ngắn `User View/Click` cấp box là `user-box-days`, không phải người dùng độc nhất.)*
   - **Khối "Ngữ cảnh vị trí & vai trò box (thiết bị đã xác minh)"** (trích ngắn **4–5 dòng** trực tiếp từ `site_context` của đầu báo đang phân tích, đặt ngay đầu Phụ lục hoặc cuối khối `Mốc neo tổng quan 60 giây`):
     - Nêu rõ box có `exit_semantics = retention_proxy` (nếu có): vai trò **giữ mạch đọc**, CTR thấp là bình thường — diễn giải ngược theo `100% - Exit View` là tỷ lệ độc giả tiếp tục cuộn đọc bài.
     - Nêu rõ các cặp box đối chứng cùng khu vực (`source_type = btv` vs `alg`, định dạng ảnh/chữ) trên thiết bị đã xác minh để làm cơ sở so sánh hiệu suất.
     - Nêu rõ box có `exit_semantics = terminal`: `Exit View` cao là bình thường vì là điểm dừng cuối trang; đồng thời lưu ý nhóm box phụ/cột phụ (như `category_strip`) dễ sinh view thụ động khi cuộn.
     - **Thiết bị chưa xác minh (`unknown`):** ghi rõ *"Chưa có sơ đồ giao diện `<Thiết bị>` được xác minh — không suy diễn vị trí, phễu tầng hay dải banner trên thiết bị này (cập nhật cố định sau khi xác minh)."*
   - **Bảng KPI Phụ lục A (Mobile Web) & Phụ lục B (PC Desktop) — chuẩn 11 cột trên khổ ngang A4 + dòng Tổng:**
     - Cấu trúc cột bắt buộc:
       `Box | View/ngày | Tỷ trọng View (%) | Click/ngày | Click WoW | CTR (%) | CTP (%) | CTP WoW | Exit View (%) | Đóng góp (pp) | Độ bền`
     - Bắt buộc có đủ **`View/ngày`**, **`Tỷ trọng View (%)`** (đọc từ `view_share_pct`), **`CTP (%)` tuyệt đối** đi kèm **`CTP WoW`** (đọc từ `ctp_wow_pct`), và dòng **`Tổng toàn Detail`** ở cuối mỗi bảng A & B.
     - Số lượng làm tròn nguyên, có dấu tường minh cho cột biến động (`Click WoW`, `CTP WoW`, `Đóng góp (pp)`), căn phải toàn bộ cột số.
   - **Nhất quán dòng `n/m`:** khi `Click WoW = n/m` thì cột `CTP WoW` và `Đóng góp (pp)` cũng ghi `n/m` (hoặc `—`), không trộn `n/m` với số pp nhỏ như `+0.02pp` hay `-0.01pp`.
   - **Cột `Độ bền` rút gọn & gọn hóa footnote `(*1)`:**
     - Box bền ghi rõ hướng (vd: `Bền (giảm 6/7)`, `Bền (tăng 5/7)`, cấm `Bền (0/7)`).
     - Các box trượt độ bền **chỉ do thiếu số ngày cùng chiều** (`3/7` hoặc `4/7`) ghi gọn ngay trong ô bảng (vd: `Chưa bền (giảm 4/7 — do T4)` hoặc `Chưa bền (tăng 3/7)`), **không** đánh số footnote riêng.
     - **Chỉ đánh số footnote `(*1)`, `(*2)`** cho các box cần giải thích **đảo dấu** hoặc **hụt >50% biên độ** khi loại 1 ngày chi phối (khi số ngày cùng chiều `>= 5/7`, bắt buộc giữ từ khóa lý do ngắn ngay trong ô như `Chưa bền — do T5 (*1)` hoặc `Chưa bền (tăng 6/7) — do T3 (*2)` để không kích hoạt cảnh báo nhãn độ bền mơ hồ); chi tiết đầy đủ từ `robust_summary_vi` đặt ở ghi chú `(*1)`, `(*2)` ngay dưới bảng.

---

## 5. Danh sách điều cấm

- **CẤM** rải mã `(c-000X)`, `box_id` thô tiếng Anh hoặc cú pháp kỹ thuật (`= true/false`, `==`, `[]`, `insufficient_history`, `ui_layout.mob.status`, `is_caution_volume`) lên `memo.md` / `memo.docx`.
- **CẤM** liệt kê nhãn `Tốt` / `Yếu` / `Đạt ngưỡng` như là "insight".
- **CẤM** lặp lại cùng một ý, chép lại nguyên văn các dòng P0 sang mục `Câu hỏi cần người trả lời`, hoặc lặp lại chuỗi `%` chi tiết ở mục Câu hỏi.
- **CẤM** lặp nhãn `[SỐ LIỆU]` cơ học ở mọi bullet trong cùng 1 Phát hiện, dùng chuỗi cụt `Ủng hộ: ... Chưa đủ: ... Kiểm chứng: ...`, hoặc nhồi `>= 8` token số vào một bullet văn xuôi.
- **CẤM** đề xuất chung chung kiểu `"tiếp tục theo dõi"` mà không có tiêu chí/ngưỡng hành động cụ thể.
- **CẤM** khẳng định nguyên nhân nhân quả khi chưa có bằng chứng đối chứng hoặc chưa loại trừ giả thuyết cạnh tranh.
- **CẤM** nêu nhận định về vị trí hiển thị, phễu tầng hoặc banner QC trên bất kỳ thiết bị nào có `ui_layout.<device>.status == unknown` (cấm xuất chữ `unknown` ra memo gửi lãnh đạo; chỉ được đặt thành câu hỏi xác minh giao diện).
- **CẤM** đề xuất xóa hoặc giảm số lượng dải banner QC trên thiết bị có ràng buộc doanh thu trong `site_context`.
- **CẤM** dùng cụm `user-box-days/ngày` trong thân bài (dùng `"lượt tiếp cận box/ngày"` trong thân bài; chỉ giữ 1 câu chú thích chuẩn `user-box-days, không phải người dùng độc nhất` ở đầu Phụ lục) và **CẤM** gọi `user_views` / `user_clicks` cấp box là `% người dùng` hay `người dùng độc nhất`.
- **CẤM** tự bịa số hoặc tự tính nhẩm ngoài `calc` / `ToolLedger`.

---

## 6. Biểu đồ minh họa trong Memo (3–4 biểu đồ *takeaway*)

1. **Số lượng & vai trò:** Ngân sách mỗi memo là **3–4 biểu đồ** qua `plot_chart(...)` theo nguyên tắc **1 biểu đồ = 1 Phát hiện chính** (hỗ trợ 5 khuôn: `line_trend`, `waterfall_contrib`, `grouped_bar`, `horizontal_bar`, `stacked_bar`). Ngoài 2–3 biểu đồ chính, **cho phép thêm biểu đồ thứ 4** dạng `grouped_bar` **phân kỳ (diverging)** so sánh `Click WoW (%)` giữa **PC và Mobile** cho các box chính khi 2 nền tảng biến động trái chiều rõ rệt.
2. **Gom nhóm cho biểu đồ Waterfall:** Khi `waterfall_contrib` có `>= 8` box, khuyến nghị truyền `top_n=6` để gom các box biến động nhỏ vào cột xám `"Nhóm còn lại"` giúp trục X thoáng rõ.
3. **Tiêu đề kết luận tự nhiên & Zero LLM Math:** `title` phải là câu kết luận *takeaway* (>= 12 ký tự, >= 3 từ) dùng tiếng Việt tự nhiên (ưu tiên `"giảm 4.20% lượng click (-1,200 click/ngày)"` thay vì `"giảm 4.20% click/ngày"`). **Mọi con số xuất hiện trong `title`, `subtitle`, `footnote` và `alt_text` phải đã tồn tại trong `ToolLedger`** — nếu muốn viết tỷ số dạng `Ax`, Opportunity Sizing hoặc hiệu số phái sinh, bắt buộc gọi `calc(...)` trước khi gọi `plot_chart`.
4. **Ẩn mã kỹ thuật nội bộ khỏi sản phẩm gửi lãnh đạo:** **CẤM** truyền `call_id` (`c-000X`), `box_id` thô tiếng Anh hay tên tool/bảng nội bộ (`decompose_change`, `compare_periods`, `query_data`, `box_daily`, `site_daily`) vào `title`, `subtitle`, `footnote` của biểu đồ hoặc caption ảnh.
5. **Chọn nguồn dữ liệu:** Ưu tiên dùng `source_call_id="<source_call_id>"` (tái sử dụng kết quả vừa truy vấn cho `<box_id>`); chỉ truyền `sql` khi cần vẽ chuỗi ngày mới từ `<YYYY-MM-DD>` đến `<YYYY-MM-DD>` chưa truy vấn trước đó.
6. **Chèn ảnh & caption ngắn:** Dán nguyên văn đường dẫn ảnh từ `markdown_embed` do `plot_chart` trả về ngay bên dưới Phát hiện tương ứng (không tự sửa đường dẫn ảnh hoặc tự thêm con số chưa kiểm định). **Caption ảnh** không lặp nguyên văn tiêu đề xanh đậm đã nằm trong ảnh PNG; chỉ viết 1 dòng ghi chú/nguồn ngắn hoặc để alt-text gọn.

---

## 7. Lưu memo & tự kiểm tra số liệu + văn phong

- Sau khi soạn xong bản nháp Markdown, **bắt buộc gọi `save_memo(markdown, site_id=..., run_id=..., export_docx=True)`**.
- `save_memo` chạy Hard Gate (`lint_executive` + `verify_numbers` gồm kiểm tra ngữ nghĩa bảng KPI) trước khi xuất bản. Nếu trả `status == "needs_revision"` (có `verify_numbers.unmatched`, `semantic_mismatches`, hoặc `style_warnings`), bản nháp chỉ lưu vào `audit/draft_vK.md` và **không** xuất `memo.md` / `memo.docx`.
- Hãy rà soát từng lỗi theo `revision_hint`, gọi `calc(inputs=[...])` hoặc tool dữ liệu tương ứng nếu cần, xử lý hết các cảnh báo kỹ thuật/văn phong (mã `c-000X`, `box_id` thô, số lẻ nặng trên số lượng lớn, nhãn độ bền mơ hồ, lặp `%` trong mục Câu hỏi, thiếu cột `CTP (%)` cạnh `CTP WoW`, bullet văn xuôi nhồi `>= 8` token số) và gọi `save_memo` lại (**tối đa 2 vòng tự sửa**).
