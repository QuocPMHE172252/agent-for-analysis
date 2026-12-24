# Bounded Analyst Agent & Dynamic Charts MCP Server (`report-agent`)

Hệ thống phân tích dữ liệu đa đầu báo (config-driven qua `knowledge/sites/<site_id>.yaml`, mặc định cấu hình sẵn `thanhnien`) theo kiến trúc lai **Xương sống Deterministic Cấp 3 (`build_weekly_snapshot`) + Bounded Investigation Agent Cấp 4 (`AnalystAgentRunner`)**, vận hành song song trên 2 chế độ:
1. **Chế độ Headless / Cron / Scheduled CLI (`report-agent-run`)**: chạy tự chủ 4 pha (`Prepare → Investigate → Synthesize/Verify → Publish`) không cần mở IDE hay MCP Host.
2. **Chế độ Interactive Ad-hoc MCP Server (`report-agent-mcp`)**: gồm **15 MCP tools** (kèm luồng chuẩn hóa file thô bằng `RawTransformSpec`), cô lập phiên đa người dùng (`session_id` + TTL 2 giờ) cho cả `stdio` lẫn `streamable-http`.

**Đầu ra chuẩn cho mỗi kỳ phân tích (`out/<site>_memo_<YYYYMMDD>_<YYYYMMDD>/`):**
1. **Markdown Memo (`memo.md`)** — cấu trúc chuẩn Executive Surface (Headline, Bảng Mốc neo tổng quan 60 giây 2×7, 3 phát hiện chính kèm `[SỐ LIỆU]` / `[GIẢ THUYẾT]` / `[CẦN XÁC NHẬN]`, Opportunity Sizing, Bảng giao việc 2 làn P0 & P1/P2, Đã kiểm tra nhưng không đáng lo, Câu hỏi cần xác nhận, Phụ lục bảng KPI 11 cột + dòng Tổng).
2. **Microsoft Word (`memo.docx`)** — khổ dọc A4 + Phụ lục khổ ngang A4, font `Segoe UI`, footer động theo `site_display_name`, tự động nhúng biểu đồ và làm sạch mã tham chiếu nội bộ (`strip_audit_refs=True`).
3. **Biểu đồ động PNG (`charts/*.png`, 200 DPI)** — 5 khuôn khai báo (`line_trend`, `waterfall_contrib`, `grouped_bar`, `horizontal_bar`, `stacked_bar`), kiểm tra Zero LLM Math trên tiêu đề/chú thích, legend động, nhãn nền `t-7`, tự Việt hóa `box_id` thô.
4. **Thư mục kiểm toán (`audit/`):**
   * `tool_ledger.json` — sổ kiểm toán nén gọn toàn bộ lệnh tool và số liệu gốc của phiên (`ToolLedger`, `< 400 KB`).
   * `memo_numbers_check.json` — kết quả `verify_numbers` (100% số khớp `ToolLedger`, chặn `calc` hằng số giả `constant_only`, whitelist ngưỡng tĩnh `site_cfg.thresholds`, kiểm tra ngữ nghĩa bảng Phụ lục `verify_table_rows` và Scorecard 2×7 `verify_scorecard_rows`).
   * `memo_style_check.json` — kết quả `lint_executive` kiểm tra 8 quy tắc vệ sinh bề mặt gửi lãnh đạo (+ quy tắc thứ 9 `missing_executive_sections` kiểm tra khung Executive trong `report-agent-run`).
   * `publication_status.json` — trạng thái xuất bản (`VERIFIED` hoặc `UNVERIFIED_DRAFT` khi ép xuất bằng `force_export=True`).
   * `run_summary.json` — bộ nhớ xuyên kỳ (Headline, Top Findings, P0/P1/P2 Action Plan, Câu hỏi mở) phục vụ `get_recent_memos`.
   * `agent_trace.json` — nhật ký vòng lặp điều tra, tự sửa lỗi và sử dụng token (che sạch API key) khi chạy qua `report-agent-run`.

> **Muốn dùng ngay qua AI Agent?** Xem hướng dẫn cấu hình đa nền tảng (Antigravity, Claude Desktop, Cursor, VS Code, Gemini CLI, Claude Code, n8n, Open WebUI...), chạy headless CLI và **9 kịch bản prompt mẫu** tại [`USER_GUIDE.md`](USER_GUIDE.md).

---

## 1. Yêu cầu Môi trường & Font Hiển thị

* **Python:** `3.11` (`>=3.11,<3.12`), quản lý qua `uv` hoặc `.venv` tại thư mục gốc.
* **Dependencies cốt lõi (MCP nhẹ):** `pandas`, `numpy`, `openpyxl`, `pydantic`, `pyyaml`, `matplotlib`, `pillow`, `python-docx`, `mcp`, `duckdb`.
* **Optional dependencies (Headless Agent CLI `[agent]`):** `openai>=1.50`, `anthropic>=0.40`, `google-genai>=1.0` (tải lười khi dùng `report-agent-run`; có sẵn fallback `urllib.request` cho OpenAI-compatible).
* **Font bắt buộc trên Windows / Office:** Hệ thống dùng font **`Segoe UI`** cho toàn bộ biểu đồ PNG (`plot_chart`) và tài liệu Word (`memo.docx`, A4). Máy đọc cần có sẵn **Segoe UI** (mặc định có trên Windows 10/11) để hiển thị sắc nét và không vỡ bố cục.

Cài đặt môi trường:
```powershell
# Chỉ cài lõi MCP (nhẹ, không cần LLM SDK):
uv sync

# Cài thêm nhóm optional [agent] để chạy Headless CLI (report-agent-run):
uv sync --extra agent
```

---

## 2. Nạp dữ liệu vào kho CSV & Nguyên tắc Kiểm soát Chất lượng

### Nạp dữ liệu kỳ mới vào `data/store/<site_id>/`
* Kho dữ liệu `data/store/<site_id>/` gồm 2 file chuẩn hóa: `box_daily.csv` và `site_daily.csv`.
* Bộ dữ liệu mẫu **golden** của `thanhnien` (`2026-11-02` → `2026-11-15`) đã được nạp sẵn tại `data/store/thanhnien/`.
* Khi có file export Metabase kỳ mới (`.xlsx` hoặc `.csv`, đặt tên chứa `website` và `box_rec`/`box` trong thư mục con của `data/`), có thể nạp trực tiếp qua MCP tool **`ingest_data(site_id=..., data_dir="data/...")`**, truyền `--ingest-dir data/...` cho `report-agent-run`, hoặc chạy Python (`store/ingest.py` tự kiểm tra `site_id` và khóa đường dẫn trong `data/` ở cả tầng lõi lẫn tầng MCP):
  ```powershell
  .\.venv\Scripts\python.exe -c "from report_agent.store import ingest_to_csv; print(ingest_to_csv('thanhnien', data_dir='data/golden'))"
  ```

### Nguyên tắc Zero LLM Math, Hard Gate & Quản lý API Key
* **Không lưu API key trong repo:**
  * Ở **chế độ MCP Server (`report-agent-mcp`)**, toàn bộ suy luận do LLM của AI Agent Host đang kết nối đảm nhiệm — không cần cấu hình API key riêng.
  * Ở **chế độ Headless CLI (`report-agent-run`) & Live Eval (`--live-llm`)**, API key được truyền qua biến môi trường (`REPORT_AGENT_API_KEY` hoặc fallback `GEMINI_API_KEY` / `OPENAI_API_KEY` / `ANTHROPIC_API_KEY`) và luôn được che kín (`redact_secrets`) khỏi log/trace.
  * 100% phép tính số học, truy vấn SQL, phân rã biến động, vẽ biểu đồ và kiểm định đều chạy bằng lõi Python / DuckDB.
* **An toàn truy vấn (`sql_guard`):** `query_data` chỉ chấp nhận duy nhất 1 câu `SELECT` / `WITH ... SELECT` trên hai bảng in-memory `box_daily` và `site_daily` (giới hạn mặc định 500 dòng).
* **Không tính nhẩm (`ToolLedger` + `calc`):** Mọi số liệu gốc và số phái sinh (bao gồm Opportunity Sizing, tỷ số `Ax`, phần trăm thay đổi) phải đi qua tool và được ghi vào `ToolLedger`.
* **Hard Gate xuất bản dùng chung (`memo/publish.py`):** Cả `save_memo` (MCP) lẫn `AnalystAgentRunner` (CLI) đi qua cùng 1 cổng chặn cứng trước khi xuất `memo.md` / `memo.docx`:
  * `verify_numbers`: quét toàn bộ token số trong bản nháp đối chiếu `ToolLedger`, kèm `verify_table_rows` (Phụ lục 11 cột) và `verify_scorecard_rows` (Scorecard 2×7) — bắt buộc **`ok == true` (100.00%, 0 semantic mismatches)**.
  * `lint_executive`: kiểm tra **8 quy tắc cốt lõi** vệ sinh bề mặt gửi lãnh đạo (`raw_call_id`, `raw_box_id`, `code_syntax_jargon`, `heavy_decimals_on_counts`, `ambiguous_robust_label`, `repeated_pct_in_questions`, `missing_ctp_abs_column`, `dense_numbers_in_bullet`) cùng quy tắc thứ 9 tùy chọn (`missing_executive_sections`, bật mặc định trong `report-agent-run`) — bắt buộc **`style_warnings == []`**.
  * Nếu chưa đạt (và `force_export=False`), hệ thống chỉ lưu `audit/draft_vK.md` và trả `needs_revision` / `needs_human_review`, **không xuất `memo.docx`**.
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

**3. Chạy Headless Bounded Agent (CLI / Cron — không cần IDE/MCP Host):**
```powershell
# Ví dụ với Gemini (hoặc "openai" + "gpt-4o-mini", hoặc "anthropic" + "claude-sonnet-4-20250514"):
$env:REPORT_AGENT_PROVIDER = "gemini"
$env:REPORT_AGENT_MODEL    = "gemini-3.1-flash-lite"   # hoặc "gemini-2.5-flash"
$env:REPORT_AGENT_API_KEY  = "<your-api-key>"

.\.venv\Scripts\python.exe -m report_agent.agent.runner `
  --site thanhnien --a-from 2026-11-02 --a-to 2026-11-08 --b-from 2026-11-09 --b-to 2026-11-15
# Hoặc dùng console script sau khi uv sync --extra agent:
.\.venv\Scripts\report-agent-run.exe --site thanhnien --a-from 2026-11-02 --a-to 2026-11-08 --b-from 2026-11-09 --b-to 2026-11-15
```
*(Các cờ tùy chọn: `--run-id`, `--out-dir`, `--ingest-dir data/...`, `--transform knowledge/transforms/<site>.yaml`, `--max-turns` [mặc định 8], `--max-revisions` [mặc định 2], `--token-budget` [mặc định CLI `250000`], `--min-charts` [mặc định CLI `2`; đặt `0` để tắt], `--include-same-period` [mặc định CLI lọc bỏ bản memo trùng khoảng ngày], `--no-docx`. Adapter LLM tự động retry có backoff tối đa 3 lần khi gặp lỗi tạm thời `429`/`503`/`529`. Exit code: `0` = xuất bản `VERIFIED`, `2` = dừng an toàn ở `needs_human_review` và không xuất `.docx`, `1` = lỗi cấu hình/dữ liệu/API.)*

**4. Khởi chạy Interactive MCP Server (`stdio` & `streamable-http` đa phiên an toàn):**
```powershell
# Chế độ stdio (mặc định — tương thích Antigravity, Claude Desktop, Cursor, VS Code...):
.\.venv\Scripts\python.exe -m report_agent.mcp_server
# Hoặc dùng console script sau khi uv sync:
.\.venv\Scripts\report-agent-mcp.exe

# Chế độ Streamable HTTP dùng chung nội bộ (cô lập hoàn toàn theo session_id + TTL 2 giờ):
.\.venv\Scripts\python.exe -m report_agent.mcp_server --transport streamable-http --host 127.0.0.1 --port 8000
```
*(Lưu ý: ở chế độ `streamable-http`, client **bắt buộc** truyền tham số `session_id` hoặc header `Mcp-Session-Id` — server không fallback về session `"default"` dùng chung để tránh rò rỉ trạng thái giữa các người dùng.)*

**5. Sinh khung cấu hình YAML cho đầu báo mới:**
```powershell
.\.venv\Scripts\python.exe scripts\scaffold_site_yaml.py --site <site_id> --display-name "<Tên hiển thị>" --data-dir "<thư_mục_excel>"
```

**6. Chạy bộ kiểm thử tự động & Eval Harness (Offline & Live LLM):**
```powershell
# Chạy toàn bộ unit tests + integration tests + Eval Suite:
.\.venv\Scripts\python.exe -m pytest -q

# Chạy riêng bộ Eval Suite 3 kịch bản chuẩn (CI Gates):
.\.venv\Scripts\python.exe -m pytest tests/evals/ -v

# Xuất eval_report.json (chế độ offline reference hoặc kèm --live-llm với API key thật; mặc định --token-budget 250000):
.\.venv\Scripts\python.exe -m report_agent.evals.harness --out out/eval_workspace/eval_report.json
.\.venv\Scripts\python.exe -m report_agent.evals.harness --live-llm --out out/eval_workspace/eval_report_live.json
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

### Chuẩn hóa file export thô lệch chuẩn bằng prompt (`RawTransformSpec`)
Với đầu báo có tên cột/`Type`/đơn vị khác chuẩn: dùng prompt MCP `transform_raw_data` → `inspect_raw_files` → `preview_raw_transform` → `apply_raw_transform` (lưu `knowledge/transforms/<site_id>.yaml`, tùy chọn scaffold `knowledge/sites/<site_id>.yaml`). Các tuần sau chỉ cần `ingest_data(site_id, data_dir=...)` — recipe tự áp dụng, 0 token LLM; `data_dir` / `web_files` / `box_files` truyền vào sẽ thay thế đường dẫn trong recipe. CLI: `scaffold_site_yaml.py --transform <yaml>`, `report-agent-run --transform <yaml>`.

---

## 5. MCP Server (`report-agent`)

### Cài đặt nhanh vào Antigravity (`mcp_config.json`)
Xem mẫu chuẩn tại [`mcp_config.example.json`](mcp_config.example.json), sau đó thêm khối `"report-agent"` vào `C:\Users\<tên_user>\.gemini\config\mcp_config.json` (đổi đường dẫn nếu repo không đặt tại `C:\agent-for-analysis-local`):

```json
{
  "mcpServers": {
    "report-agent": {
      "command": "C:\\agent-for-analysis-local\\.venv\\Scripts\\python.exe",
      "args": ["-m", "report_agent.mcp_server"],
      "env": {
        "PYTHONPATH": "C:\\agent-for-analysis-local\\src"
      }
    }
  }
}
```

> **Lưu ý đa đầu báo (`site_id`):** Các MCP tool không hardcode mặc định `"thanhnien"`; luôn truyền rõ `site_id` (xem qua `list_sites`), hoặc cấu hình biến môi trường `REPORT_AGENT_DEFAULT_SITE` nếu muốn đặt site mặc định có kiểm soát.

### 15 MCP Tools, 1 Resource & 2 Prompts

| Loại | Tên | Vai trò chính |
| :--- | :--- | :--- |
| **Tool 1** | `list_sites` | Liệt kê các site cấu hình trong `knowledge/sites/*.yaml` (trừ `_template.yaml`), trạng thái UI PC/Mobile và 5 kỳ memo gần nhất. |
| **Tool 2** | `get_schema` | Trả schema `box_daily` / `site_daily`, đơn vị, `box_id`, vùng phủ ngày và caveats. Hỗ trợ `reset_ledger=true` & `session_id` cô lập theo phiên. |
| **Tool 3** | `get_site_context` | Trả ngữ cảnh tĩnh của site từ `knowledge/site_context/<site_id>.md` (hoặc tổng hợp từ YAML). |
| **Tool 4** | `build_weekly_snapshot` | **Xương sống Cấp 3 (1 `call_id`):** tính trọn bộ Scorecard 2×7, bảng Phụ lục 11 cột (Mob/PC + Tổng + footnotes), phân rã mover và `anomalies_to_investigate` (spike đơn ngày, phân kỳ PC/Mob, Opportunity Sizing, đối chứng ALG/BTV). |
| **Tool 5** | `query_data` | Chạy SQL chỉ đọc (`SELECT` / `WITH`) qua DuckDB in-memory trên `box_daily` và `site_daily` (có `sql_guard`, tối đa 500 dòng). |
| **Tool 6** | `compare_periods` | So sánh 2 khoảng ngày bất kỳ (`group_by`: `box`, `device`, `site`); trả delta, `%`, `pp`, `eligible_for_wow` và cờ `robust`. |
| **Tool 7** | `decompose_change` | Phân rã biến động tổng click Detail theo từng box (`contrib_pp`, `click_per_day_delta`, `leave_one_pair_out_wow_pct`, `direction_days_label`, `robust_summary_vi`). |
| **Tool 8** | `calc` | Tính 1 biểu thức (`expression`) hoặc batch nhiều biểu thức (`expressions={name: expr}`) an toàn bằng AST; phân loại nguồn `derived_from_ledger` vs `constant_only` chống bơm số giả. |
| **Tool 9** | `plot_chart` | Vẽ biểu đồ động Canva-ready (200 DPI, `Segoe UI`, 5 khuôn), kiểm tra Zero LLM Math, tự Việt hóa `box_id` và ghi `plotted_data` vào `ToolLedger`. |
| **Tool 10** | `save_memo` | **Hard Gate xuất bản:** chạy `verify_numbers` (gồm `verify_table_rows` & threshold whitelist) + `lint_executive` trước khi ghi `memo.md`/`memo.docx`. Nếu fail (`force_export=False`) chỉ lưu `audit/draft_vK.md` và trả `needs_revision`/`needs_human_review`; nếu pass xuất `.docx` + `audit/publication_status.json` + `audit/run_summary.json`. |
| **Tool 11** | `ingest_data` | Nạp dữ liệu thô (Excel/CSV Metabase) vào `data/store/<site_id>/` (idempotent, khóa an toàn đường dẫn bên trong `data/`). |
| **Tool 12** | `get_recent_memos` | Bộ nhớ xuyên kỳ: đọc tối đa `limit` kỳ memo gần nhất của đúng `site_id` từ `audit/run_summary.json` (fallback từ `memo.md`) để theo dõi P0/P1 tuần trước. |
| **Tool 13** | `inspect_raw_files` | Khảo sát file `.xlsx`/`.csv` thô trong `data/` không cần schema chuẩn (cột, kiểu, distinct values, min/max, 5 dòng mẫu). |
| **Tool 14** | `preview_raw_transform` | Dry-run `RawTransformSpec` (AST-to-SQL an toàn + DuckDB), hậu điều kiện và đối soát trước/sau. |
| **Tool 15** | `apply_raw_transform` | Lưu recipe `knowledge/transforms/<site_id>.yaml`, tùy chọn scaffold site mới và nạp vào `data/store/<site_id>/`. |
| **Resource** | `report://sites` | Trả JSON danh sách site và 5 kỳ memo gần nhất. |
| **Prompt** | `transform_raw_data` | Quy trình 4 bước inspect → spec → preview → apply cho file export thô lệch chuẩn. |
| **Prompt** | `weekly_analyst_memo` | Nạp `knowledge/analyst_playbook.md` + bảng ánh xạ `box_id` sinh động từ YAML + site context. |

### 4 câu lệnh chat mẫu trong AI Agent
1. **Kiểm tra phạm vi & lịch sử memo:** *"Gọi `list_sites`, `get_schema(site_id='thanhnien', reset_ledger=True)` và `get_site_context(site_id='thanhnien')` để kiểm tra vùng phủ ngày và trạng thái giao diện PC/Mobile."*
2. **So sánh tổng thể & phân rã biến động:** *"Với `site_id='thanhnien'`, gọi `compare_periods` (`site`, `device`) và `decompose_change` trên cả Mobile lẫn PC so sánh Tuần 2 (`2026-11-09..2026-11-15`) với Tuần 1 (`2026-11-02..2026-11-08`)."*
3. **Truy vấn SQL & vẽ biểu đồ động:** *"Dùng `query_data(site_id='thanhnien', ...)` kiểm tra chuỗi click theo ngày của box `Dành cho bạn - top` từ `2026-11-02` đến `2026-11-15`, sau đó vẽ biểu đồ `line_trend` đánh dấu ngày `2026-11-12` (chia tuần tại `2026-11-09`) bằng `plot_chart(site_id='thanhnien', ...)`."*
4. **Viết trọn bộ Weekly Analyst Memo:** *"Dùng prompt MCP `weekly_analyst_memo(site_id='thanhnien', date_from='2026-11-02', date_to='2026-11-15')`: gọi `get_schema(site_id='thanhnien', reset_ledger=True)`, `get_site_context`, `get_recent_memos` và **`build_weekly_snapshot`** trước, sau đó đào sâu bất thường bằng `query_data`/`calc`, vẽ 3–4 biểu đồ takeaway bằng `plot_chart`, lưu bằng `save_memo(site_id='thanhnien', ..., export_docx=True)` và tự sửa tối đa 2 vòng tới khi `status == 'ok'` (`VERIFIED`)."*

---

## 6. Cấu trúc Thư mục Dự án & Đầu ra

```text
c:\agent-for-analysis-local/
├── .vscode/mcp.json                  # Cấu hình MCP Server cho VS Code (Copilot Agent Mode)
├── mcp_config.example.json           # Mẫu cấu hình MCP Server (Stdio & Streamable HTTP)
├── pyproject.toml                    # Cấu hình Python 3.11, dependencies & scripts report-agent-mcp, report-agent-run
├── README.md                         # Tổng quan kỹ thuật dự án
├── USER_GUIDE.md                     # Hướng dẫn gắn MCP đa nền tảng & 9 kịch bản prompt mẫu
├── data/
│   ├── golden/                       # Cặp file export Metabase mẫu (website & box_rec)
│   └── store/<site_id>/              # Kho CSV chuẩn hóa (box_daily.csv, site_daily.csv)
├── docs/                             # Tài liệu thiết kế & kế hoạch kỹ thuật nội bộ
├── knowledge/
│   ├── sites/
│   │   ├── _template.yaml            # Mẫu chuẩn onboard đầu báo mới (bị loại khỏi list_sites)
│   │   └── thanhnien.yaml            # Cấu hình site Báo Thanh Niên (Registry, UI PC, ngưỡng)
│   ├── transforms/
│   │   └── _template.yaml            # Mẫu recipe RawTransformSpec (mỗi báo: <site_id>.yaml)
│   ├── site_context/
│   │   └── thanhnien.md              # Ngữ cảnh tĩnh UI/vai trò box cho Analyst Agent
│   ├── analyst_playbook.md           # Playbook điều tra 6 bước & chuẩn Executive Surface
│   ├── metric_dictionary.yaml        # Công thức chuẩn & quy tắc độ bền 3 điều kiện
│   ├── style_guide.md                # Quy ước văn phong, dấu & làm tròn tiếng Việt
│   └── slide_spec.yaml               # Bảng màu & thông số hiển thị biểu đồ
├── scripts/
│   └── scaffold_site_yaml.py         # CLI sinh khung knowledge/sites/<site_id>.yaml từ file raw
├── src/report_agent/
│   ├── agent/                        # llm_client.py (3 adapters + retry 429/503), state.py, runner.py (Bounded Level-4 Runtime & CLI)
│   ├── analytics/                    # metrics_core.py (active KPI math) + engine.py (legacy compatibility)
│   ├── data/                         # base.py, local_provider.py (đọc Excel/CSV, phân loại box), raw_inspector.py (inspect file thô)
│   ├── evals/                        # causal_judge.py (5 luật nhân quả + paraphrase tiếng Việt) + harness.py (3 kịch bản Eval)
│   ├── memo/                         # publish.py (Single Source of Truth Hard Gate), verify_numbers.py (+ verify_table_rows & verify_scorecard_rows), lint_executive.py (8 luật + kiểm tra khung Executive), run_summary.py
│   ├── render/                       # memo_docx.py (xuất memo.docx A4 dọc/ngang, footer đa site)
│   ├── store/                        # schema.py, ingest.py, repository.py (CSV store), transform_schemas.py, transform.py (RawTransformSpec engine), scaffold.py
│   ├── toolkit/                      # envelope.py, sql_guard.py, query.py, compare.py, calc.py, snapshot.py, context.py, charts.py
│   ├── session.py                    # SessionManager & SessionState thread-safe theo session_id + TTL 2 giờ
│   ├── formatting.py                 # Quy ước format & làm tròn half-even
│   ├── period.py                     # Xử lý cửa sổ ngày & nhãn thứ tiếng Việt
│   ├── schemas.py                    # Pydantic schema cho SiteConfig & dữ liệu
│   └── mcp_server.py                 # MCP Server (15 tools, 1 resource, 2 prompts)
├── tests/                            # Unit tests, Phase 1–3 hardening/runtime tests & tests/evals/
└── out/<site>_memo_<YYYYMMDD>_<YYYYMMDD>/
    ├── memo.md                       # Weekly Analyst Memo dạng Markdown
    ├── memo.docx                     # Weekly Analyst Memo xuất Word (A4, Segoe UI)
    ├── charts/                       # Các biểu đồ động PNG 200 DPI tự gom từ phiên
    └── audit/
        ├── tool_ledger.json          # Sổ kiểm toán gọn (< 400 KB) toàn bộ lệnh tool & số liệu phiên
        ├── memo_numbers_check.json   # Kết quả verify_numbers + semantic_mismatches (100.00%)
        ├── memo_style_check.json     # Kết quả lint_executive (warnings: [])
        ├── publication_status.json   # VERIFIED / UNVERIFIED_DRAFT
        ├── run_summary.json          # Bộ nhớ xuyên kỳ (Headline, Findings, P0/P1/P2)
        └── agent_trace.json          # Nhật ký vòng lặp & token của report-agent-run (che sạch API key)
```

---

## 7. Checklist Nâng cấp Kiến trúc (Cấp 4 trên Xương Sống Cấp 3)

- [x] **Phase 1 — Hardening & Multi-Site:** Cô lập `SessionManager` (`session_id` + TTL 2h), Hard Gate `save_memo` (`draft_vK.md`, `needs_revision`/`needs_human_review`, `UNVERIFIED_DRAFT`), chống reward hacking trong `calc()`, whitelist ngưỡng tĩnh + kiểm tra ngữ nghĩa bảng `verify_table_rows()`, gỡ hoàn toàn hardcode Báo Thanh Niên.
- [x] **Phase 2 — Xương sống Cấp 3 & Data Lifecycle:** `build_weekly_snapshot` (1 `call_id`), batch `calc()`, cắt spam `caveats` & nén `tool_ledger.json` (< 400 KB), tách `analytics/metrics_core.py`, expose `ingest_data` an toàn trong `data/`, bộ nhớ xuyên kỳ `run_summary.json` + `get_recent_memos`.
- [x] **Phase 3 — Bounded Agent Runtime Cấp 4:** `agent/llm_client.py` (OpenAI/Gemini/Anthropic/Mock lazy-import + secret redaction), `agent/state.py`, `agent/runner.py` 4 pha + CLI `report-agent-run`.
- [x] **Phase 4 — Eval Harness & Production Readiness:** `evals/causal_judge.py` (5 luật nhân quả/kỷ luật nghiệp vụ), `evals/harness.py` (3 kịch bản Golden + Synthetic + New Site unknown UI), CI Gate `tests/evals/test_agent_eval_suite.py` & xuất `eval_report.json`.
- [x] **Phase 5 — True Agent Gap Fixes (Bước 1–5) & Live API Verification:** Vá wire-protocol multi-tool + tự retry `429/503` cho cả 3 LLM adapters (`llm_client.py`), bọc lỗi runtime + nối Cross-week Memory & tool-free finalization cho Pha 3 (`runner.py`), khóa cô lập session `streamable-http` & phòng thủ path traversal 2 lớp (`store/ingest.py`), hợp nhất Hard Gate dùng chung `memo/publish.py` + `verify_scorecard_rows`, gỡ hardcode `thanhnien` trong MCP (`FastMCP("report-agent")` + `REPORT_AGENT_DEFAULT_SITE`), gia cố `causal_judge.py` (+ test paraphrase) và nghiệm thu **`3/3` kịch bản `--live-llm` PASS 100%**.
- [ ] **Mở khóa Sơ đồ UI Mobile:** Bổ sung tài liệu vị trí các box rec trên Mobile Detail Page để cập nhật `ui_layout.mob.status` trong `knowledge/sites/thanhnien.yaml` từ `unknown` sang `verified`.
