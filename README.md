# End-to-End Analytics Report Agent (`report-agent`)

Hệ thống đa đầu báo (config-driven qua `knowledge/sites/<site_id>.yaml`, mặc định `thanhnien`) hỗ trợ **2 chế độ đầu ra** trên dữ liệu export từ Metabase (`.xlsx` hoặc `.csv`, PC & Mobile Detail Page):

* **Nhánh 1 — Pipeline báo cáo cố định 14 ngày** (`cli.py` hoặc MCP `generate_report`, căn Thứ 2 – Chủ nhật, Tuần 1 vs Tuần 2):
  1. **Microsoft Word (`report.docx`)** — trình bày theo 5 mục mạch lạc, trang Landscape riêng cho 2 bảng KPI 12 cột, tô màu theo float gốc, thuận tiện đọc duyệt và copy-paste sang Canva.
  2. **PowerPoint 14 slides (`report.pptx`, khổ 16:9)** — xuất song song (mặc định `--format both`), đúng số liệu, không vỡ layout, thuận tiện thử Import PPTX trên Canva.
  3. **5 biểu đồ PNG (`charts/fig1_traffic.png` .. `fig5_divergence.png`, 200 DPI)** — tiêu đề và nhãn trục động theo kỳ.
  4. **Thư mục kiểm toán `audit/`** (`metrics_bundle.json`, `facts.json`, `findings.json`, `data_quality.json`, `run_manifest.json`, `llm_trace.json` khi dùng LLM, và 7 bảng `tables/*.csv`).
* **Nhánh 2 — Analyst Agent & Weekly Memo qua MCP** (`get_schema`, `query_data`, `compare_periods`, `decompose_change`, `calc`, `get_site_context`, `plot_chart`, `save_memo`):
  * Tự điều tra theo `knowledge/analyst_playbook.md` trên kho CSV `data/store/<site_id>/` (DuckDB in-memory chỉ đọc có `sql_guard`).
  * Vẽ biểu đồ động Canva-ready (200 DPI, 5 khuôn), kiểm định 100% số liệu bằng `ToolLedger` + `verify_numbers`.
  * Xuất trọn bộ `memo.md`, `memo.docx`, `charts/`, `audit/tool_ledger.json` và `audit/memo_numbers_check.json`.

> **Muốn chạy bằng AI Agent (không cần mở PowerShell)?** Xem hướng dẫn cài đặt đa nền tảng (Antigravity, Claude Desktop, Cursor, VS Code, Claude Code, n8n...) và **12 kịch bản prompt mẫu** tại [`USER_GUIDE.md`](USER_GUIDE.md).

---

## 1. Yêu cầu Môi trường & Font Hiển thị

* **Python:** `3.11` (quản lý qua `uv` hoặc `.venv` tại thư mục gốc).
* **Font bắt buộc trên Windows / Office:** Hệ thống sử dụng font **`Segoe UI`** làm chuẩn chung cho cả 5 biểu đồ PNG, tài liệu Word (`report.docx`) và 14 slides PowerPoint (`report.pptx`, cấu hình tại `knowledge/slide_spec.yaml`). Để hiển thị khớp từng dòng và không tràn khung khi mở file, máy đọc cần có sẵn font **Segoe UI** (mặc định có sẵn trên Windows 10/11).

Cài đặt dependencies (nếu khởi tạo mới — bao gồm cả `duckdb` phục vụ truy vấn SQL chỉ đọc `query_data` của nhánh Analyst):
```powershell
uv sync
```

---

## 2. Cấu hình `.env` & Chính sách Dữ liệu LLM

Copy `.env.example` thành `.env`:
```powershell
Copy-Item .env.example .env
```

Các biến môi trường trong `.env`:
* `GEMINI_API_KEY`: API key cho Google Gemini (`google-genai`). Bắt buộc khi chạy `cli.py` ở chế độ mặc định (không có `--no-llm`) hoặc MCP `generate_report(use_llm=True)`; **không cần** khi chạy `cli.py --no-llm`, MCP `generate_report` mặc định (`use_llm=False`), hoặc nhánh Analyst Memo (dùng LLM của chính AI Agent kết hợp lõi tính toán Python/DuckDB).
* `GEMINI_MODEL`: Tên model Gemini (mặc định `gemini-2.5-flash`).
* Tùy chọn tinh chỉnh Gemini API: `GEMINI_TIMEOUT_SEC` (mặc định `60`), `GEMINI_MAX_RETRIES` (mặc định `3`), `GEMINI_REQUEST_DELAY_SEC` (mặc định `1.0`), `GEMINI_THINKING_BUDGET` (`0` cho `gemini-2.5-flash`), `GEMINI_MAX_OUTPUT_TOKENS` (`2048`), hoặc `GEMINI_USE_VERTEXAI` / `GOOGLE_CLOUD_PROJECT` / `GOOGLE_CLOUD_LOCATION` / `GEMINI_BASE_URL` cho môi trường doanh nghiệp.
* `DATA_DIR`: Thư mục mặc định tìm cặp file `.xlsx`/`.csv` (mặc định `data/golden`).

**Nguyên tắc bảo mật & chống ảo giác:**
* Chỉ gửi `facts[]` tổng hợp cấp box và metadata UI tĩnh lên Gemini API, **không có PII người dùng**.
* Toàn bộ tính toán số liệu diễn ra 100% trong Python (`src/report_agent/analytics/engine.py`). LLM chỉ xuất `StructuredSlideDraft` (`claims[]` tham chiếu `fact_id` + `free_commentary` không chứa số KPI) và được kiểm tra qua 5 chốt QA (`qa_validator.py`), retry tối đa 2 lần trước khi fallback về bộ mẫu deterministic (`template_fallback.py`).
* Trước khi chạy chế độ Gemini thật trong môi trường nội bộ, cần xác nhận chính sách sử dụng API tier không lưu dữ liệu huấn luyện.

---

## 3. Hướng dẫn Chạy CLI cho Kỳ Mới

### Các tham số chính của `cli.py`

| Tham số | Mô tả |
| :--- | :--- |
| `--site` | Mã site trong `knowledge/sites/<site>.yaml` (mặc định: `thanhnien`). |
| `--data-dir` | Thư mục chứa 2 file export Website Overview & Box Rec Overview (`.xlsx`/`.csv`). Quy ước tự nhận diện: tên file Website phải chứa `website`, tên file Box Rec phải chứa `box_rec` hoặc `box` (không phân biệt hoa/thường); nếu đặt tên khác cần truyền tường minh qua `--web-file` và `--box-file`. |
| `--web-file` / `--box-file` | Truyền trực tiếp đường dẫn file (có thể lặp nhiều lần nếu gộp nhiều file chồng lấn ngày). |
| `--latest` | Tự chọn kỳ 14 ngày Thứ 2 → Chủ nhật mới nhất theo cột `Date` bên trong file (không dựa vào tên file hay đồng hồ máy). |
| `--from YYYY-MM-DD --to YYYY-MM-DD` | Chỉ định tường minh cửa sổ đúng 14 ngày (bắt buộc Thứ 2 → Chủ nhật, đủ cả 14 ngày ở 2 bảng). |
| `--no-llm` | Chạy chế độ deterministic fallback hoàn toàn offline, không gọi Gemini API. |
| `--charts-only` | Chỉ sinh 5 biểu đồ PNG (200 DPI) vào `out/<site>_<YYYYMMDD>_<YYYYMMDD>/charts/` (VD: `out/thanhnien_20261102_20261115/charts/`). |
| `--format` | Định dạng báo cáo đầu ra: `both` (mặc định — xuất cả `.docx` và `.pptx`), `docx`, hoặc `pptx`. |
| `--skip-doc` | Sinh biểu đồ, narrative/QA và thư mục `audit/` (bỏ qua xuất `.docx` và `.pptx`; alias cũ: `--skip-slides`). |
| `--verify-strict` | Nâng cảnh báo ngày cuối W2 nạp dở dang (Gate #6, `< 50%` cùng-thứ W1) thành lỗi `FAIL`. |
| `--legacy-notebook-compat` | In thêm bảng đối soát 1:1 với notebook gốc (`.mean()` Exit/Depth và nhóm ALG `_per` cũ vs định nghĩa sạch). |
| `--dataset-tag` | Nhãn nguồn dữ liệu ghi vào `run_manifest.json`: `REAL` (mặc định) hoặc `SYNTHETIC`. |
| `--period-notes` | Đường dẫn file Markdown ghi chú sự kiện/release kỳ chạy (mặc định `None` — không tự nạp `context/period_notes.md`; nếu `context/period_notes.md` có nội dung mà không truyền `--period-notes`, pipeline chỉ in cảnh báo ra `stderr` và bỏ qua). Phải truyền tường minh `--period-notes <đường_dẫn>` để đưa ghi chú vào báo cáo. |
| `--model` | Ghi đè `GEMINI_MODEL` cho lần chạy hiện tại (VD: `gemini-2.5-flash`, `gemini-2.5-pro`). |
| `--llm-timeout` | Timeout (giây) cho mỗi lời gọi Gemini API. |
| `--llm-delay` | Độ trễ giãn cách (giây) giữa các section khi gọi Gemini API (VD: `8` trên Free Tier). |
| `--thinking-budget` | Ghi đè `GEMINI_THINKING_BUDGET`. |
| `--check-api` | Kiểm tra nhanh kết nối `GEMINI_API_KEY` & model sẵn sàng rồi thoát (không tốn token sinh báo cáo). |
| `--out-dir` | Thư mục gốc lưu output (mặc định: `out`). |

### Các lệnh thường dùng (PowerShell)

**1. Chạy offline (`--no-llm`) trên bộ Golden (xuất song song `report.docx` + `report.pptx`):**
```powershell
.\.venv\Scripts\python.exe cli.py --site thanhnien --latest --no-llm --verify-strict
```

**1b. Chỉ xuất file Word (`--format docx`) cho quy trình đọc duyệt / chuyển Canva:**
```powershell
.\.venv\Scripts\python.exe cli.py --site thanhnien --latest --no-llm --verify-strict --format docx
```

**2. Chạy kỳ mới với ngày chỉ định tường minh và 2 file export riêng:**
```powershell
.\.venv\Scripts\python.exe cli.py --site thanhnien --web-file path\to\website.xlsx --box-file path\to\box_rec.xlsx --from 2026-11-02 --to 2026-11-15 --verify-strict
```

**3. Chạy chế độ Gemini thật (yêu cầu `.env` có `GEMINI_API_KEY`):**
```powershell
.\.venv\Scripts\python.exe cli.py --site thanhnien --from 2026-11-02 --to 2026-11-15 --verify-strict
```

**4. Chỉ xuất 5 biểu đồ + xem bảng đối soát notebook gốc:**
```powershell
.\.venv\Scripts\python.exe cli.py --site thanhnien --latest --charts-only --legacy-notebook-compat
```

**5. Kiểm tra nhanh Gemini API & chạy bake-off trên slice Slide 5–6:**
```powershell
.\.venv\Scripts\python.exe cli.py --check-api
.\.venv\Scripts\python.exe scripts\bakeoff_gemini.py
```

**6. Chạy toàn bộ bộ kiểm thử tự động (`pytest`):**
```powershell
.\.venv\Scripts\python.exe -m pytest tests/ -v
```

---

## 4. Thêm đầu báo mới trong 3 bước (~10 phút)

Kiến trúc multi-site tách riêng toàn bộ logic phân tích khỏi tên box, tiền tố hay cấu trúc UI của từng báo. Để thêm một đầu báo mới (VD: `vnexpress` hoặc `baox`):

1. **Bước 1 — Khảo sát cột & sinh khung YAML tự động (~2 phút):**
   * **Cách A (CLI):** chạy script scaffold từ 2 file export raw (`.xlsx`/`.csv`) — đặt tên file theo chuẩn `website` và `box_rec`/`box` trong `--data-dir`, hoặc truyền trực tiếp `--web-file` và `--box-file`:
     ```powershell
     .\.venv\Scripts\python.exe scripts\scaffold_site_yaml.py --site <site_id> --display-name "<Tên hiển thị>" --data-dir "<thư_mục_excel>"
     ```
     *(Hỗ trợ thêm `--detail-pattern "<regex>"` nếu tiền tố box Detail khác chuẩn `*_detail_*`, và `--overwrite` nếu cần ghi đè file YAML đã tồn tại.)*
   * **Cách B (MCP Agent):** gọi tool `inspect_raw_boxes(data_dir="...")` để lấy danh sách tên box, cột `Domain`, tiền tố đề xuất và kiểm tra trùng lặp, rồi tạo `knowledge/sites/<site_id>.yaml` dựa trên [`knowledge/sites/_template.yaml`](knowledge/sites/_template.yaml).
2. **Bước 2 — Rà soát & tinh chỉnh `knowledge/sites/<site_id>.yaml` (~5 phút):**
   * Kiểm tra tên hiển thị (`display_name`, `short_name`), phân nhóm `group: rec` vs `other_detail`, và gắn `role: related_btv` / `related_alg` nếu đầu báo có cặp box BTV vs ALG (nếu không có, để `role: null` để Slide 11 & Hình 4 tự chuyển sang so sánh Top Box Gợi ý).
   * Giữ `ui_layout.pc.status: unknown` và `ui_layout.mob.status: unknown` nếu chưa có sơ đồ UI xác minh (QA Gate #2 tự động khóa suy diễn tầng/funnel/banner QC).
3. **Bước 3 — Chạy nghiệm thu `--no-llm --verify-strict` (~3 phút):**
   ```powershell
   .\.venv\Scripts\python.exe cli.py --site <site_id> --data-dir "<thư_mục_excel>" --latest --no-llm --verify-strict
   ```
   Kiểm tra `unmapped_detail == 0.0%` khi scaffold chuẩn (Gate #8 ngưỡng cảnh báo `WARN >= 0.5%`, ngưỡng lỗi `FAIL >= 3.0%` View hoặc `2.0%` Click) và không có rò rỉ dữ liệu ngoài kỳ trước khi chạy với Gemini hoặc gọi MCP tool `generate_report(site_id="<site_id>", ...)`.

---

## 5. Chạy bằng AI Agent (MCP Server) — Không cần PowerShell

Dự án được bọc thành **MCP Server** (`src/report_agent/mcp_server.py`) để bất kỳ AI Agent nào hỗ trợ Model Context Protocol (**Antigravity**, Claude Desktop, Cursor, Agent nội bộ) có thể tự kiểm tra dữ liệu, sinh báo cáo và trả lời số liệu trực tiếp bằng ngôn ngữ tự nhiên.

### Cài đặt vào Antigravity (`mcp_config.json`)
1. Xem mẫu chuẩn tại [`mcp_config.example.json`](mcp_config.example.json) trong thư mục gốc.
2. Thêm khối `"thanhnien-report-agent"` vào file cấu hình MCP của Antigravity (`C:\Users\<tên_user>\.gemini\config\mcp_config.json`; đổi đường dẫn repo nếu đặt ngoài `C:\agent-for-analysis-local`):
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
   *(Sau khi chạy `uv sync`, có thể gọi trực tiếp script `.venv\Scripts\report-agent-mcp.exe` tương đương `.\.venv\Scripts\python.exe -m report_agent.mcp_server`.)*

   *Nếu muốn chạy thành dịch vụ dùng chung trong mạng nội bộ qua **Streamable HTTP** (`http://<ip>:8000/mcp`, không dùng `/sse` cũ):*
   ```powershell
   .\.venv\Scripts\python.exe -m report_agent.mcp_server --transport streamable-http --host 127.0.0.1 --port 8000
   ```

### 15 MCP Tools, 2 Resources & 2 Prompts (2 nhánh quy trình)
* **Nhánh 1 — Pipeline báo cáo 14 ngày (7 tools, đọc trực tiếp từ `data_dir` hoặc `web_files` + `box_files`):** `list_sites`, `check_api_health`, `inspect_raw_boxes`, `inspect_data_coverage`, `generate_report` *(mặc định `use_llm=False`, `verify_strict=False`, `output_format="both"`)*, `list_reports` *(chỉ quét kỳ có `audit/run_manifest.json`)*, `query_report_facts`.
* **Nhánh 2 — Analyst Agent & Weekly Memo (8 tools, đọc kho CSV `data/store/<site_id>/` và ghi sổ kiểm toán phiên `ToolLedger`):** `get_schema` *(hỗ trợ `reset_ledger=True` khi bắt đầu phiên/kỳ mới)*, `query_data` *(DuckDB chỉ đọc, `sql_guard`, tối đa 500 dòng, timeout 10s)*, `compare_periods`, `decompose_change`, `calc` *(AST an toàn, cấm `eval`)*, `get_site_context`, `plot_chart` *(5 khuôn biểu đồ động Canva-ready 200 DPI, kiểm tra Zero LLM Math)*, `save_memo` *(lưu `memo.md`, `memo.docx`, tự gom PNG, xuất `tool_ledger.json` & `memo_numbers_check.json`, vòng tự sửa tối đa 2 lần)*.
* **2 Resources:** `report://sites`, `report://runs/{run_id}/manifest` *(áp dụng cho kỳ sinh bởi `generate_report`)*.
* **2 Prompts mẫu:** `weekly_report_workflow` (nhánh 1 — 3 bước), `weekly_analyst_memo` (nhánh 2 — nạp `knowledge/analyst_playbook.md` + site context).

> **Lưu ý nạp dữ liệu vào kho `data/store/<site_id>/` cho Nhánh 2:** Hiện chưa có MCP tool hay lệnh CLI riêng để ingest dữ liệu mới vào kho CSV (đã có sẵn golden `thanhnien` `2026-11-02` → `2026-11-15`); khi có file export kỳ mới, nạp bằng 1 lệnh Python:
> ```powershell
> .\.venv\Scripts\python.exe -c "from report_agent.store import ingest_to_csv; print(ingest_to_csv('thanhnien', data_dir='data/golden'))"
> ```

### 4 câu lệnh chat mẫu trong Antigravity
1. **Kiểm tra dữ liệu trước khi chạy (Nhánh 1):** *"Kiểm tra dữ liệu trong `data/golden` xem đã đủ 14 ngày T2–CN chưa."*
2. **Xuất báo cáo kỳ mới (Nhánh 1):** *"Chạy báo cáo Thanh Niên kỳ mới nhất trong `data/golden`, chỉ xuất Word, ghi chú kỳ này có đổi thuật toán ngày 10/11."*
3. **Hỏi đáp đào sâu (0% bịa số, Nhánh 1):** *"Trong kỳ vừa chạy, tại sao box Tin liên quan BTV trên Mobile lại kéo tụt nhiều vậy?"*
4. **Điều tra & viết Weekly Analyst Memo kèm biểu đồ động (Nhánh 2):** *"Gọi `get_schema(site_id='thanhnien', reset_ledger=True)` và `get_site_context('thanhnien')`, phân rã biến động Mobile tuần 2026-11-02..08 vs 2026-11-09..15, vẽ biểu đồ `waterfall_contrib` bằng `plot_chart` rồi lưu báo cáo Word qua `save_memo`."*

> Xem hướng dẫn cấu hình chi tiết cho **Claude Desktop, Cursor, Windsurf, Gemini CLI, VS Code, Claude Code, n8n / Open WebUI** và **12 kịch bản prompt mẫu** tại [`USER_GUIDE.md`](USER_GUIDE.md).

---

## 6. Cấu trúc Thư mục Dự án & Đầu ra

```text
c:\agent-for-analysis-local/
├── .vscode/mcp.json                  # Cấu hình MCP Server cho VS Code (Copilot Agent Mode)
├── cli.py                            # Entrypoint CLI (Nhánh 1: Pipeline 14 ngày)
├── USER_GUIDE.md                     # Sổ tay người dùng cuối & 12 kịch bản prompt MCP
├── mcp_config.example.json           # Mẫu cấu hình MCP Server (Stdio & Streamable HTTP)
├── pyproject.toml                    # Cấu hình Python 3.11 + dependencies (gồm duckdb)
├── .env.example                      # Mẫu biến môi trường
├── data/
│   ├── golden/                       # Cặp dữ liệu export mẫu (website & box_rec)
│   └── store/<site_id>/              # Kho CSV chuẩn hóa cho Nhánh 2 (box_daily.csv, site_daily.csv)
├── knowledge/
│   ├── sites/
│   │   ├── _template.yaml            # Mẫu chuẩn để onboard đầu báo mới (bị loại khỏi list_sites)
│   │   └── thanhnien.yaml            # Cấu hình site Báo Thanh Niên (Registry, UI PC, levers, regex cấm)
│   ├── site_context/
│   │   └── thanhnien.md              # Ngữ cảnh tĩnh UI/vai trò box cho Analyst Agent
│   ├── analyst_playbook.md           # Playbook điều tra 6 bước & chuẩn memo cho Nhánh 2
│   ├── metric_dictionary.yaml        # Công thức chuẩn & footnote động theo từng site
│   ├── style_guide.md                # Quy ước văn phong & dấu tiếng Việt
│   └── slide_spec.yaml               # Hình học, font, ngân sách ký tự 14 slides (16:9)
├── context/period_notes.md           # Ghi chú kỳ chạy (tùy chọn — cần truyền tường minh qua --period-notes)
├── templates/template.pptx           # Template 16:9 sinh tự động từ slide_spec.yaml
├── src/report_agent/                 # Core package (data, analytics, charts, llm, agents, render, store, toolkit, memo, mcp_server.py)
├── scripts/
│   ├── bakeoff_gemini.py             # Script kiểm thử Structured Output Gemini (hỗ trợ --site, --data-dir)
│   └── scaffold_site_yaml.py         # CLI sinh khung knowledge/sites/<site_id>.yaml từ dữ liệu raw
├── tests/                            # 16 file kiểm thử tự động (173 test cases)
├── out/<site>_<YYYYMMDD>_<YYYYMMDD>/ # Nhánh 1 (cli.py / generate_report), VD: out/thanhnien_20261102_20261115/
│   ├── report.docx                   # Báo cáo Microsoft Word (Landscape hiện 100% số box)
│   ├── report.pptx                   # Báo cáo PowerPoint 14 slides
│   ├── charts/                       # 5 biểu đồ PNG 200 DPI
│   └── audit/
│       ├── metrics_bundle.json       # Toàn bộ KPI, robustness, movers, reconciliation
│       ├── facts.json                # Bảng fact chuẩn có fact_id & cờ eligible
│       ├── findings.json             # Các phát hiện xếp hạng theo salience
│       ├── data_quality.json         # Kết quả 8 chốt Data Quality Gate
│       ├── run_manifest.json         # Hash nguồn, hash cấu hình, overrides, narrative_source
│       ├── llm_trace.json            # Prompt, raw response & kết quả QA (khi chạy Gemini)
│       └── tables/*.csv              # 7 bảng CSV đối soát
└── out/<site>_memo_<YYYYMMDD>_<YYYYMMDD>/ # Nhánh 2 (save_memo), VD: out/thanhnien_memo_20261102_20261115/
    ├── memo.md                       # Weekly Analyst Memo dạng Markdown
    ├── memo.docx                     # Weekly Analyst Memo xuất Word (A4, Segoe UI)
    ├── charts/                       # Các biểu đồ động PNG 200 DPI tự gom từ phiên MCP
    └── audit/
        ├── tool_ledger.json          # Sổ kiểm toán toàn bộ lệnh tool & số liệu phiên
        └── memo_numbers_check.json   # Kết quả verify_numbers đối chiếu số trong memo với ToolLedger
```

---

## 7. Checklist Phase 2 (Mở rộng tiếp theo)

- [x] **Kiến trúc đa đầu báo config-driven:** Hỗ trợ nhiều site qua `knowledge/sites/<site>.yaml`, mẫu `_template.yaml`, `scripts/scaffold_site_yaml.py` và MCP tool `inspect_raw_boxes`.
- [x] **Analyst Agent Toolkit, CSV Store, Biểu đồ động & Weekly Memo:** Bổ sung `store/`, `toolkit/` (+ DuckDB `sql_guard`), `plot_chart`, `memo/verify_numbers.py`, `render/memo_docx.py`, 8 MCP tools (`get_schema`, `query_data`, `compare_periods`, `decompose_change`, `calc`, `get_site_context`, `plot_chart`, `save_memo`) và prompt `weekly_analyst_memo`.
- [ ] **MCP Tool / CLI ingest vào `data/store/`:** Tự động hóa bước `ingest_to_csv` trực tiếp qua MCP/CLI thay vì gọi lệnh Python thủ công.
- [ ] **Kết nối trực tiếp Metabase REST API:** Hoàn thiện `src/report_agent/data/metabase_provider.py` (hiện đang là stub `NotImplementedError`) với `METABASE_URL`, `METABASE_API_KEY` và Card IDs của 2 bảng nguồn.
- [ ] **Mở khóa Sơ đồ UI Mobile:** Bổ sung tài liệu vị trí các box rec trên Mobile Detail Page để cập nhật `ui_layout.mob.status` trong `knowledge/sites/thanhnien.yaml` từ `unknown` sang `verified` (mở khóa đánh giá funnel và vị trí trên Mobile).
- [ ] **Chu kỳ dài hạn & Bộ nhớ đa kỳ:** Hỗ trợ chế độ so sánh `weekly` / `monthly` 90 ngày, chuẩn hóa `source_footer` khỏi `"Metabase Export"` (`HC-10`) và lưu lịch sử đề xuất đa kỳ (`report_memory.json`).
- [ ] **Kiểm tra render ảnh slide tự động / Web UI:** Tích hợp render ảnh kiểm tra tràn chữ tự động và cân nhắc giao diện web đầy đủ nếu có nhu cầu sử dụng nội bộ rộng rãi.
