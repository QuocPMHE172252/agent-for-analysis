# Weekly Analyst Memo & Dynamic Charts MCP Server (`report-agent`)

Hệ thống phân tích dữ liệu đa đầu báo (config-driven qua `knowledge/sites/<site_id>.yaml`, mặc định cấu hình sẵn `thanhnien`) đóng gói thành **MCP Server (`thanhnien-report-agent`)**, giúp AI Agent tự điều tra dữ liệu từ kho CSV chuẩn hóa (`data/store/<site_id>/`, truy vấn DuckDB in-memory chỉ đọc), vẽ biểu đồ động Canva-ready và xuất trọn bộ **Weekly Analyst Memo** gửi lãnh đạo.

**Đầu ra chuẩn cho mỗi kỳ phân tích (`out/<site>_memo_<YYYYMMDD>_<YYYYMMDD>/`):**
1. **Markdown Memo (`memo.md`)** — cấu trúc chuẩn Executive Surface (Headline, 3 phát hiện chính kèm `[SỐ LIỆU]` / `[GIẢ THUYẾT]` / `[CẦN XÁC NHẬN]`, Opportunity Sizing, Action Plan phân vai, Đã kiểm tra nhưng không đáng lo, Câu hỏi cần xác nhận, Phụ lục bảng KPI rút gọn).
2. **Microsoft Word (`memo.docx`)** — khổ A4, font `Segoe UI`, tự động nhúng biểu đồ và làm sạch mã tham chiếu nội bộ (`strip_audit_refs=True`).
3. **Biểu đồ động PNG (`charts/*.png`, 200 DPI)** — 5 khuôn khai báo (`line_trend`, `waterfall_contrib`, `grouped_bar`, `horizontal_bar`, `stacked_bar`), kiểm tra Zero LLM Math trên tiêu đề/chú thích, legend động, nhãn nền `t-7`, tự Việt hóa `box_id` thô.
4. **Thư mục kiểm toán (`audit/`):**
   * `tool_ledger.json` — sổ kiểm toán toàn bộ lệnh MCP và giá trị số gốc của phiên (`ToolLedger`).
   * `memo_numbers_check.json` — kết quả `verify_numbers` đối chiếu 100% token số trong memo với `ToolLedger`.
   * `memo_style_check.json` — kết quả `lint_executive` kiểm tra 6 quy tắc vệ sinh bề mặt gửi lãnh đạo (`raw_call_id`, `raw_box_id`, `code_syntax_jargon`, `heavy_decimals_on_counts`, `ambiguous_robust_label`, `repeated_pct_in_questions`).

> **Muốn dùng ngay qua AI Agent?** Xem hướng dẫn cấu hình đa nền tảng (Antigravity, Claude Desktop, Cursor, VS Code, Gemini CLI, Claude Code, n8n, Open WebUI...) và **8 kịch bản prompt mẫu** tại [`USER_GUIDE.md`](USER_GUIDE.md).

---

## 1. Yêu cầu Môi trường & Font Hiển thị

* **Python:** `3.11` (`>=3.11,<3.12`), quản lý qua `uv` hoặc `.venv` tại thư mục gốc.
* **Dependencies chính:** `pandas`, `numpy`, `openpyxl`, `pydantic`, `pyyaml`, `matplotlib`, `pillow`, `python-docx`, `mcp`, `duckdb` (không còn phụ thuộc Gemini API hay `.env`).
* **Font bắt buộc trên Windows / Office:** Hệ thống dùng font **`Segoe UI`** cho toàn bộ biểu đồ PNG (`plot_chart`) và tài liệu Word (`memo.docx`, A4). Máy đọc cần có sẵn **Segoe UI** (mặc định có trên Windows 10/11) để hiển thị sắc nét và không vỡ bố cục.

Cài đặt môi trường:
```powershell
uv sync
```

---

## 2. Nạp dữ liệu vào kho CSV & Nguyên tắc Kiểm soát Chất lượng

### Nạp dữ liệu kỳ mới vào `data/store/<site_id>/`
* Kho dữ liệu `data/store/<site_id>/` gồm 2 file chuẩn hóa: `box_daily.csv` và `site_daily.csv`.
* Bộ dữ liệu mẫu **golden** của `thanhnien` (`2026-11-02` → `2026-11-15`) đã được nạp sẵn tại `data/store/thanhnien/`.
* Hiện chưa có MCP tool hay lệnh CLI riêng để nạp dữ liệu; khi có file export Metabase kỳ mới (`.xlsx` hoặc `.csv`, đặt tên chứa `website` và `box_rec`/`box` trong thư mục nguồn), nạp bằng 1 lệnh Python:
  ```powershell
  .\.venv\Scripts\python.exe -c "from report_agent.store import ingest_to_csv; print(ingest_to_csv('thanhnien', data_dir='data/golden'))"
  ```

### Nguyên tắc Zero LLM Math & Executive Polish
* **Không cần API key trong repo:** Toàn bộ suy luận do LLM của AI Agent đang kết nối đảm nhiệm; 100% phép tính số học, truy vấn SQL, phân rã biến động, vẽ biểu đồ và kiểm định đều chạy bằng lõi Python / DuckDB.
* **An toàn truy vấn (`sql_guard`):** `query_data` chỉ chấp nhận duy nhất 1 câu `SELECT` / `WITH ... SELECT` trên hai bảng in-memory `box_daily` và `site_daily` (giới hạn mặc định 500 dòng).
* **Không tính nhẩm (`ToolLedger` + `calc`):** Mọi số liệu gốc và số phái sinh (bao gồm Opportunity Sizing, tỷ số `Ax`, phần trăm thay đổi) phải đi qua tool và được ghi vào `ToolLedger`.
* **Hai lớp kiểm định tự động trước khi xuất bản:**
  * `verify_numbers`: quét toàn bộ token số trong `memo.md` đối chiếu `ToolLedger`, mục tiêu **`ok == true` (100.00%)**.
  * `lint_executive`: chặn rác kỹ thuật (`c-000X`, `box_id` thô tiếng Anh, cờ lập trình, số lẻ nặng trên số lượng lớn, nhãn độ bền mơ hồ, lặp chuỗi `%` trong mục Câu hỏi), mục tiêu **`style_warnings == []`**.
  * `render_memo_docx(..., strip_audit_refs=True)`: lớp bảo hiểm thứ hai tự động lược bỏ `(c-000X)` khi xuất `memo.docx`.

---

## 3. Các lệnh Vận hành Thường dùng (PowerShell)

**1. Đồng bộ môi trường Python 3.11 & dependencies:**
```powershell
uv sync
```

**2. Nạp dữ liệu export Metabase vào kho CSV `data/store/<site_id>/`:**
```powershell
.\.venv\Scripts\python.exe -c "from report_agent.store import ingest_to_csv; print(ingest_to_csv('thanhnien', data_dir='data/golden'))"
```

**3. Khởi chạy MCP Server thủ công:**
```powershell
# Chế độ stdio (mặc định — tương thích Antigravity, Claude Desktop, Cursor, VS Code...):
.\.venv\Scripts\python.exe -m report_agent.mcp_server
# Hoặc dùng console script sau khi uv sync:
.\.venv\Scripts\report-agent-mcp.exe

# Chế độ Streamable HTTP dùng chung nội bộ (endpoint /mcp, KHÔNG dùng /sse):
.\.venv\Scripts\python.exe -m report_agent.mcp_server --transport streamable-http --host 127.0.0.1 --port 8000
```

**4. Sinh khung cấu hình YAML cho đầu báo mới:**
```powershell
.\.venv\Scripts\python.exe scripts\scaffold_site_yaml.py --site <site_id> --display-name "<Tên hiển thị>" --data-dir "<thư_mục_excel>"
```

**5. Chạy toàn bộ bộ kiểm thử tự động (`pytest`):**
```powershell
.\.venv\Scripts\python.exe -m pytest tests/ -v
```

---

## 4. Thêm đầu báo mới trong 3 bước

Kiến trúc multi-site tách riêng toàn bộ logic phân tích khỏi tên box, tiền tố hay cấu trúc UI của từng đầu báo. Để thêm một site mới (ví dụ: `baox`):

1. **Bước 1 — Sinh khung YAML từ dữ liệu raw:**
   ```powershell
   .\.venv\Scripts\python.exe scripts\scaffold_site_yaml.py --site <site_id> --display-name "<Tên hiển thị>" --data-dir "<thư_mục_excel>"
   ```
   *(Hỗ trợ `--web-file` / `--box-file` nếu tên file khác quy ước `website` / `box_rec`, `--detail-pattern "<regex>"` nếu tiền tố box Detail khác `*_detail_*`, và `--overwrite` khi cần ghi đè.)*
   Tùy chọn: tạo thêm `knowledge/site_context/<site_id>.md` mô tả ngữ cảnh tĩnh (sơ đồ UI, vai trò box, ràng buộc kinh doanh); nếu chưa có, `get_site_context` tự fallback tổng hợp tĩnh từ YAML.

2. **Bước 2 — Rà soát & tinh chỉnh `knowledge/sites/<site_id>.yaml`:**
   * Kiểm tra `display_name`, `short_name` tiếng Việt, phân nhóm `group: rec` vs `other_detail`, và gắn `role: related_btv` / `related_alg` nếu site có cặp box đối chứng BTV vs ALG.
   * Giữ `ui_layout.pc.status: unknown` và `ui_layout.mob.status: unknown` nếu chưa có tài liệu sơ đồ UI xác minh (Playbook cấm suy diễn vị trí tầng/phễu/banner QC trên thiết bị chưa xác minh).

3. **Bước 3 — Nạp dữ liệu & nghiệm thu qua MCP:**
   ```powershell
   .\.venv\Scripts\python.exe -c "from report_agent.store import ingest_to_csv; print(ingest_to_csv('<site_id>', data_dir='<thư_mục_excel>'))"
   ```
   Sau đó gọi lần lượt `list_sites()`, `get_schema(site_id='<site_id>', reset_ledger=True)` và `get_site_context('<site_id>')` qua AI Agent để xác nhận vùng phủ ngày, danh sách `box_id` và trạng thái UI.

---

## 5. MCP Server (`thanhnien-report-agent`)

### Cài đặt nhanh vào Antigravity (`mcp_config.json`)
Xem mẫu chuẩn tại [`mcp_config.example.json`](mcp_config.example.json), sau đó thêm khối `"thanhnien-report-agent"` vào `C:\Users\<tên_user>\.gemini\config\mcp_config.json` (đổi đường dẫn nếu repo không đặt tại `C:\agent-for-analysis-local`):

```json
{
  "mcpServers": {
    "thanhnien-report-agent": {
      "command": "C:\\agent-for-analysis-local\\.venv\\Scripts\\python.exe",
      "args": ["-m", "report_agent.mcp_server"],
      "env": {
        "PYTHONPATH": "C:\\agent-for-analysis-local\\src"
      }
    }
  }
}
```

### 9 MCP Tools, 1 Resource & 1 Prompt

| Loại | Tên | Vai trò chính |
| :--- | :--- | :--- |
| **Tool 1** | `list_sites` | Liệt kê các site cấu hình trong `knowledge/sites/*.yaml` (trừ `_template.yaml`), trạng thái UI PC/Mobile và 5 kỳ memo gần nhất (kèm `numbers_ok`, `match_rate_pct`, `style_ok`, `style_warning_count`). |
| **Tool 2** | `get_schema` | Trả schema `box_daily` / `site_daily`, mô tả cột, đơn vị, danh sách `box_id`, vùng phủ ngày và caveats. Hỗ trợ `reset_ledger=true` khi bắt đầu phiên/kỳ phân tích mới. |
| **Tool 3** | `get_site_context` | Trả ngữ cảnh tĩnh của site từ `knowledge/site_context/<site_id>.md` (hoặc tổng hợp từ YAML): sơ đồ UI PC, cảnh báo UI Mobile `unknown`, vai trò box, ngưỡng tham khảo. |
| **Tool 4** | `query_data` | Chạy SQL chỉ đọc (`SELECT` / `WITH`) qua DuckDB in-memory trên `box_daily` và `site_daily` (có `sql_guard`, mặc định giới hạn 500 dòng). |
| **Tool 5** | `compare_periods` | So sánh 2 khoảng ngày bất kỳ (`group_by`: `box`, `device`, `site`); trả delta, `%`, `pp`, `eligible_for_wow` và cờ `robust` khi so cặp 7 ngày. |
| **Tool 6** | `decompose_change` | Phân rã biến động tổng click Detail theo từng box (`contrib_pp`, `click_per_day_delta`, `leave_one_pair_out_wow_pct`, `direction_days_label`, `dominant_share_of_net_delta_pct`, `robust_fail_reasons`, `robust_summary_vi`). |
| **Tool 7** | `calc` | Tính biểu thức số học phái sinh an toàn bằng AST (`+`, `-`, `*`, `/`, `round`, `abs`; cấm `eval`) và ghi vào `ToolLedger`. |
| **Tool 8** | `plot_chart` | Vẽ biểu đồ động Canva-ready (200 DPI, `Segoe UI`, 5 khuôn: `line_trend`, `waterfall_contrib`, `grouped_bar`, `horizontal_bar`, `stacked_bar`), kiểm tra Zero LLM Math, legend động, tự gắn nhãn nền `t-7`, định dạng số nguyên cho delta click/view, tự Việt hóa `box_id` thô và ghi `plotted_data` vào `ToolLedger`. |
| **Tool 9** | `save_memo` | Lưu `memo.md`, tự gom ảnh PNG phiên vào `charts/`, ghi `audit/tool_ledger.json`, chạy `verify_numbers` (`audit/memo_numbers_check.json`) và `lint_executive` (`audit/memo_style_check.json`), xuất `memo.docx` (`strip_audit_refs=True`), hỗ trợ vòng tự sửa tối đa 2 lần. |
| **Resource** | `report://sites` | Trả JSON danh sách site và 5 kỳ memo gần nhất. |
| **Prompt** | `weekly_analyst_memo` | Nạp `knowledge/analyst_playbook.md` + ngữ cảnh tĩnh của site để AI Agent điều tra 6 bước, vẽ biểu đồ và lưu `memo.md` / `memo.docx`. |

### 4 câu lệnh chat mẫu trong AI Agent
1. **Kiểm tra phạm vi & lịch sử memo:** *"Gọi `list_sites`, `get_schema(site_id='thanhnien', reset_ledger=True)` và `get_site_context('thanhnien')` để kiểm tra vùng phủ ngày và trạng thái giao diện PC/Mobile."*
2. **So sánh tổng thể & phân rã biến động:** *"So sánh Tuần 2 (`2026-11-09..2026-11-15`) với Tuần 1 (`2026-11-02..2026-11-08`) bằng `compare_periods` (`site`, `device`) và `decompose_change` trên cả Mobile lẫn PC."*
3. **Truy vấn SQL & vẽ biểu đồ động:** *"Dùng `query_data` kiểm tra chuỗi click theo ngày của box `Dành cho bạn - top` từ `2026-11-02` đến `2026-11-15`, sau đó vẽ biểu đồ `line_trend` đánh dấu ngày `2026-11-12` (chia tuần tại `2026-11-09`) bằng `plot_chart`."*
4. **Viết trọn bộ Weekly Analyst Memo:** *"Dùng prompt MCP `weekly_analyst_memo` viết Weekly Analyst Memo cho site `thanhnien` kỳ `2026-11-02 → 2026-11-15`, vẽ 2–3 biểu đồ takeaway, lưu bằng `save_memo(..., export_docx=True)` và tự sửa tới khi `verify_numbers.ok == true` và `style_warnings == []`."*

---

## 6. Cấu trúc Thư mục Dự án & Đầu ra

```text
c:\agent-for-analysis-local/
├── .vscode/mcp.json                  # Cấu hình MCP Server cho VS Code (Copilot Agent Mode)
├── mcp_config.example.json           # Mẫu cấu hình MCP Server (Stdio & Streamable HTTP)
├── pyproject.toml                    # Cấu hình Python 3.11, dependencies & script report-agent-mcp
├── README.md                         # Tổng quan kỹ thuật dự án
├── USER_GUIDE.md                     # Hướng dẫn gắn MCP đa nền tảng & 8 kịch bản prompt mẫu
├── data/
│   ├── golden/                       # Cặp file export Metabase mẫu (website & box_rec)
│   └── store/<site_id>/              # Kho CSV chuẩn hóa (box_daily.csv, site_daily.csv)
├── docs/                             # Tài liệu thiết kế & kế hoạch kỹ thuật nội bộ
├── knowledge/
│   ├── sites/
│   │   ├── _template.yaml            # Mẫu chuẩn onboard đầu báo mới (bị loại khỏi list_sites)
│   │   └── thanhnien.yaml            # Cấu hình site Báo Thanh Niên (Registry, UI PC, ngưỡng)
│   ├── site_context/
│   │   └── thanhnien.md              # Ngữ cảnh tĩnh UI/vai trò box cho Analyst Agent
│   ├── analyst_playbook.md           # Playbook điều tra 6 bước & chuẩn Executive Surface
│   ├── metric_dictionary.yaml        # Công thức chuẩn & quy tắc độ bền 3 điều kiện
│   ├── style_guide.md                # Quy ước văn phong, dấu & làm tròn tiếng Việt
│   └── slide_spec.yaml               # Bảng màu & thông số hiển thị biểu đồ
├── scripts/
│   └── scaffold_site_yaml.py         # CLI sinh khung knowledge/sites/<site_id>.yaml từ file raw
├── src/report_agent/
│   ├── analytics/                    # engine.py (KPI, robustness, movers, waterfall)
│   ├── data/                         # base.py, local_provider.py (đọc Excel/CSV, phân loại box)
│   ├── memo/                         # verify_numbers.py, lint_executive.py
│   ├── render/                       # memo_docx.py (xuất memo.docx A4, strip_audit_refs)
│   ├── store/                        # schema.py, ingest.py, repository.py (CSV store)
│   ├── toolkit/                      # envelope.py, sql_guard.py, query.py, compare.py, calc.py, context.py, charts.py
│   ├── formatting.py                 # Quy ước format & làm tròn half-even
│   ├── period.py                     # Xử lý cửa sổ ngày & nhãn thứ tiếng Việt
│   ├── schemas.py                    # Pydantic schema cho SiteConfig & dữ liệu
│   └── mcp_server.py                 # MCP Server (9 tools, 1 resource, 1 prompt)
├── tests/                            # 9 file kiểm thử tự động (119 test cases)
└── out/<site>_memo_<YYYYMMDD>_<YYYYMMDD>/
    ├── memo.md                       # Weekly Analyst Memo dạng Markdown
    ├── memo.docx                     # Weekly Analyst Memo xuất Word (A4, Segoe UI)
    ├── charts/                       # Các biểu đồ động PNG 200 DPI tự gom từ phiên MCP
    └── audit/
        ├── tool_ledger.json          # Sổ kiểm toán toàn bộ lệnh tool & số liệu phiên
        ├── memo_numbers_check.json   # Kết quả verify_numbers (mục tiêu 100.00%)
        └── memo_style_check.json     # Kết quả lint_executive (mục tiêu warnings: [])
```

---

## 7. Checklist Mở rộng tiếp theo

- [x] **Kiến trúc đa đầu báo config-driven:** Hỗ trợ nhiều site qua `knowledge/sites/<site>.yaml`, mẫu `_template.yaml` và `scripts/scaffold_site_yaml.py`.
- [x] **Analyst Agent Toolkit, CSV Store, Biểu đồ động & Weekly Memo:** `store/`, `toolkit/` (+ DuckDB `sql_guard`), `plot_chart`, `verify_numbers`, `memo_docx`, 9 MCP tools và prompt `weekly_analyst_memo`.
- [x] **Executive Polish:** `lint_executive.py` (6 rules + `memo_style_check.json`), độ bền tự giải thích (`direction_days_label`, `robust_summary_vi`), Opportunity Sizing bằng `calc`, legend động + nhãn nền `t-7` + tự Việt hóa `box_id` + số nguyên cho delta trên `plot_chart`, và `strip_audit_refs=True` khi xuất `memo.docx`.
- [ ] **MCP Tool / CLI ingest vào `data/store/`:** Tự động hóa bước `ingest_to_csv` trực tiếp qua MCP/CLI thay vì gọi lệnh Python thủ công.
- [ ] **Mở khóa Sơ đồ UI Mobile:** Bổ sung tài liệu vị trí các box rec trên Mobile Detail Page để cập nhật `ui_layout.mob.status` trong `knowledge/sites/thanhnien.yaml` từ `unknown` sang `verified`.
- [ ] **Chu kỳ dài hạn & Bộ nhớ đa kỳ:** Hỗ trợ nền lịch sử nhiều tuần / tháng để phát hiện bất thường và lưu lịch sử hành động/đề xuất qua nhiều kỳ memo.
