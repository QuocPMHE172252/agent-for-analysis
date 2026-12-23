# Hướng dẫn Sử dụng & Bộ Mẫu Prompt qua AI Agent (MCP Server)

> **Dành cho:** Người dùng cuối (Analyst, Biên tập, Designer Canva, Quản lý) muốn điều tra số liệu và xuất **Weekly Analyst Memo** không cần mở PowerShell, và kỹ sư tích hợp dự án vào các AI Agent (**Antigravity, Claude Desktop, Cursor, VS Code, Gemini CLI, Claude Code, n8n, Open WebUI**).  
> **Kiến trúc hiện tại (Hybrid Cấp 3 + Cấp 4):** Vận hành song song 2 chế độ trên cùng 1 lõi kiểm toán:
> 1. **Chế độ Interactive Ad-hoc (MCP Server `thanhnien-report-agent`):** **12 tools, 1 resource và 1 prompt**, cô lập phiên đa người dùng (`session_id` + TTL 2 giờ) cho cả `stdio` lẫn `streamable-http`.
> 2. **Chế độ Headless / Cron / Scheduled CLI (`report-agent-run`):** Bounded Analyst Agent tự chạy 4 pha (`Prepare → Investigate → Synthesize/Verify → Publish`) không cần IDE/MCP Host.
> **Nguyên tắc an toàn số liệu (`Zero LLM Math` & Hard Gate):** 100% phép tính KPI, phân rã biến động, truy vấn DuckDB chỉ đọc (`sql_guard`), vẽ biểu đồ PNG và kiểm định (`ToolLedger`, `verify_numbers` + `verify_table_rows`, `lint_executive`, `causal_judge`) đều chạy bằng lõi Python. `save_memo` chặn cứng không xuất `memo.docx` nếu còn số sai hoặc lỗi lint (trừ khi truyền `force_export=True`, gắn cờ `UNVERIFIED_DRAFT`).  
> **Hệ thống đa đầu báo:** Hỗ trợ nhiều site qua `knowledge/sites/<site_id>.yaml` (mặc định cấu hình sẵn `thanhnien`; giữ tên server `"thanhnien-report-agent"` để ổn định kết nối). Xem tổng quan kỹ thuật & cấu trúc mã nguồn tại [`README.md`](README.md).

---

## 1. Chuẩn bị 1 lần duy nhất trên máy chạy project

*(Không cần cấu hình `.env` hay `GEMINI_API_KEY` — hệ thống chạy trực tiếp bằng LLM của AI Agent bạn đang dùng.)*

1. **Đồng bộ môi trường Python 3.11** (cài luôn `duckdb`, `mcp`, `matplotlib`, `python-docx`...):
   ```powershell
   # Chế độ MCP chuẩn:
   uv sync
   # Hoặc cài thêm optional [agent] nếu chạy Headless CLI (report-agent-run):
   uv sync --extra agent
   ```
2. **Nạp dữ liệu kỳ mới vào kho CSV `data/store/<site_id>/`:**
   * Bộ dữ liệu mẫu golden `thanhnien` (`2026-11-02` → `2026-11-15`) đã được nạp sẵn tại `data/store/thanhnien/`.
   * Khi có file export Metabase mới (đặt trong thư mục con của `data/`), gọi trực tiếp MCP tool **`ingest_data(site_id='thanhnien', data_dir='data/...')`**, truyền `--ingest-dir data/...` cho `report-agent-run`, hoặc chạy Python:
     ```powershell
     .\.venv\Scripts\python.exe -c "from report_agent.store import ingest_to_csv; print(ingest_to_csv('thanhnien', data_dir='data/golden'))"
     ```

### Chạy tự động Headless / Cron (`report-agent-run`) & Chạy Eval Suite

Nếu muốn lập lịch chạy tuần tự động không cần mở IDE/Chat:
```powershell
$env:REPORT_AGENT_PROVIDER = "openai"   # hoặc "gemini" | "anthropic"
$env:REPORT_AGENT_MODEL    = "gpt-4o-mini"
$env:REPORT_AGENT_API_KEY  = "<your-api-key>"

.\.venv\Scripts\python.exe -m report_agent.agent.runner `
  --site thanhnien --a-from 2026-11-02 --a-to 2026-11-08 --b-from 2026-11-09 --b-to 2026-11-15
```
Kiểm định chất lượng hồi quy (Eval Suite 3 kịch bản chuẩn):
```powershell
# Chạy offline trong CI/pytest:
.\.venv\Scripts\python.exe -m pytest tests/evals/ -v

# Chạy Eval với model thật (--live-llm) và xuất eval_report.json:
.\.venv\Scripts\python.exe -m report_agent.evals.harness --live-llm --out out/eval_workspace/eval_report_live.json
```

---

## 2. Cách gắn MCP Server vào mọi AI Agent

### Kiểu A — Agent cài cục bộ trên máy tính (`stdio` — cắm vào là chạy)

Hầu hết các AI Agent chạy trên máy Windows dùng chung khối cấu hình JSON lấy từ [`mcp_config.example.json`](mcp_config.example.json):

```json
{
  "mcpServers": {
    "thanhnien-report-agent": {
      "command": "C:\\agent-for-analysis-local\\.venv\\Scripts\\python.exe",
      "args": [
        "-m",
        "report_agent.mcp_server"
      ],
      "env": {
        "PYTHONPATH": "C:\\agent-for-analysis-local\\src"
      }
    }
  }
}
```

> [!NOTE]
> * Nếu đặt repo ở thư mục khác `C:\agent-for-analysis-local`, hãy đổi lại đúng đường dẫn và viết hai dấu gạch chéo `\\` theo chuẩn JSON Windows.
> * Bạn **không cần** cài công cụ riêng cho từng Agent — chỉ cần dán đúng khối JSON vào file cấu hình tương ứng trong bảng dưới đây:

| Agent | Đường dẫn file cấu hình / Lệnh cài (Windows) | Ghi chú |
| :--- | :--- | :--- |
| **Google Antigravity** | `C:\Users\<tên_user>\.gemini\config\mcp_config.json` | Kiểm tra trong UI: `... > MCP Servers`. |
| **Claude Desktop** *(dễ nhất cho người không code)* | `%APPDATA%\Claude\claude_desktop_config.json` | Giao diện chat thuần túy, không hiện terminal hay code. |
| **Cursor** | `%USERPROFILE%\.cursor\mcp.json` *(hoặc `.cursor\mcp.json` trong project)* | Hỗ trợ cả global lẫn workspace. |
| **Windsurf** | `%USERPROFILE%\.codeium\windsurf\mcp_config.json` | Dán trực tiếp khối `"mcpServers"`. |
| **Gemini CLI** | `%USERPROFILE%\.gemini\settings.json` | Thêm khóa `"mcpServers"` vào JSON cài đặt. |
| **VS Code (Copilot Agent Mode)** | `.vscode\mcp.json` | **Lưu ý:** đổi khóa gốc `"mcpServers"` thành `"servers"`. |
| **Claude Code** | Chạy 1 lệnh trong terminal:<br>`claude mcp add -e PYTHONPATH=C:\agent-for-analysis-local\src thanhnien-report-agent -- C:\agent-for-analysis-local\.venv\Scripts\python.exe -m report_agent.mcp_server` | Không cần sửa file JSON bằng tay. |

*(Sau khi chạy `uv sync`, bạn cũng có thể dùng trực tiếp `.venv\Scripts\report-agent-mcp.exe` thay cho `python.exe -m report_agent.mcp_server`.)*

**Sau khi lưu cấu hình:** Khởi động lại Agent (hoặc mở **cuộc trò chuyện mới**) và kiểm tra đã hiện đủ **12 tools**, **1 resource** (`report://sites`) và **1 prompt** (`weekly_analyst_memo`):
* **Danh sách 12 tools:** `list_sites`, `get_schema`, `get_site_context`, `build_weekly_snapshot`, `query_data`, `compare_periods`, `decompose_change`, `calc`, `plot_chart`, `save_memo`, `ingest_data`, `get_recent_memos`.

*(Nếu bạn từng cài bản cũ và chỉ thấy 9 tools, hãy reload / khởi động lại MCP server trên client.)*

---

### Kiểu B — Agent nền web hoặc Workflow nội bộ (**n8n, Open WebUI, Dify, Flowise**)

1. **Khởi chạy server ở chế độ Streamable HTTP** trên máy chủ chứa project:
   ```powershell
   # Chỉ dùng nội bộ trên chính máy đó:
   .\.venv\Scripts\python.exe -m report_agent.mcp_server --transport streamable-http --host 127.0.0.1 --port 8000

   # Cho phép máy khác trong mạng LAN công ty gọi vào:
   .\.venv\Scripts\python.exe -m report_agent.mcp_server --transport streamable-http --host 0.0.0.0 --port 8000
   ```
2. **Nối vào nền tảng Agent:**
   * **n8n:** Thêm node **MCP Client Tool** → Transport: `HTTP Streamable` → Endpoint URL: `http://127.0.0.1:8000/mcp` (hoặc IP LAN của máy chủ).
   * **Open WebUI / Dify / Flowise:** Thêm Tool Server kiểu **MCP (Streamable HTTP)** trỏ về `http://<ip>:8000/mcp`.

> [!WARNING]
> * Luôn dùng đường dẫn **`/mcp`** (Streamable HTTP), **không dùng `/sse`** cũ.
> * Nếu nối từ **Claude.ai Web** hoặc **ChatGPT Web** ngoài Internet vào máy nội bộ, bắt buộc đưa qua **HTTPS** (reverse proxy / Cloudflare Tunnel) và thêm lớp xác thực (Bearer Token / OAuth) trước khi mở cổng.

---

## 3. Bảng tra nhanh 12 Tools, 1 Resource, 1 Prompt & Tên Việt hóa `box_id`

### 12 MCP Tools

| STT | Tên tool | Khi nào Agent sử dụng |
| :--- | :--- | :--- |
| **1** | `list_sites` | Liệt kê các site đã cấu hình (`knowledge/sites/*.yaml`, trừ `_template.yaml`), trạng thái UI PC/Mobile và **5 kỳ memo gần nhất**. |
| **2** | `get_schema` | Xem schema `box_daily` / `site_daily`, đơn vị, `box_id`, vùng phủ ngày và caveats. Hỗ trợ `reset_ledger=true` & `session_id` cô lập theo từng phiên. |
| **3** | `get_site_context` | Đọc ngữ cảnh tĩnh của site từ `knowledge/site_context/<site_id>.md` (hoặc fallback từ YAML). |
| **4** | `build_weekly_snapshot` | **Ưu tiên gọi đầu tiên (1 `call_id`):** tính trọn bộ Scorecard 2×7, bảng Phụ lục 11 cột (Mob/PC + Tổng + footnotes), phân rã mover và `anomalies_to_investigate`. |
| **5** | `query_data` | Chạy SQL chỉ đọc (`SELECT` / `WITH ... SELECT`) qua DuckDB in-memory trên `box_daily` và `site_daily` (bảo vệ bởi `sql_guard`, tối đa `500` dòng). |
| **6** | `compare_periods` | So sánh 2 khoảng ngày bất kỳ (`group_by`: `box`, `device`, `site`); trả delta, `%`, `pp`, `eligible_for_wow` và cờ `robust`. |
| **7** | `decompose_change` | Phân rã biến động tổng click Detail theo từng box (`contrib_pp`, `click_per_day_delta`, `leave_one_pair_out_wow_pct`, `direction_days_label`, `robust_summary_vi`). |
| **8** | `calc` | Tính 1 biểu thức (`expression`) hoặc batch nhiều biểu thức (`expressions={name: expr}`) an toàn bằng AST kèm `inputs=[call_id, ...]` chống bơm hằng số giả (`constant_only`). |
| **9** | `plot_chart` | Vẽ biểu đồ động Canva-ready (200 DPI, `Segoe UI`, 5 khuôn) từ `source_call_id` hoặc `sql`, kiểm tra Zero LLM Math và ghi `plotted_data` vào `ToolLedger`. |
| **10** | `save_memo` | **Hard Gate xuất bản:** chạy `verify_numbers` (kèm `verify_table_rows`) và `lint_executive` trước khi xuất `memo.md`/`memo.docx`. Nếu fail (`force_export=false`), chỉ lưu `audit/draft_vK.md` và trả `needs_revision`/`needs_human_review`; nếu pass, xuất `.docx` + `audit/publication_status.json` + `audit/run_summary.json`. |
| **11** | `ingest_data` | Nạp dữ liệu thô (Excel/CSV Metabase) vào `data/store/<site_id>/` trực tiếp qua MCP (idempotent, chỉ cho phép đường dẫn trong `data/`). |
| **12** | `get_recent_memos` | Đọc bộ nhớ xuyên kỳ (`audit/run_summary.json` hoặc fallback từ `memo.md`) của 1–2 kỳ memo trước để đối chiếu tiến độ P0/P1. |

### 1 Resource & 1 Prompt

| Thành phần | Tên | Mô tả |
| :--- | :--- | :--- |
| **Resource** | `report://sites` | JSON danh sách site hỗ trợ và 5 kỳ memo gần nhất. |
| **Prompt** | `weekly_analyst_memo` | Tự nạp `knowledge/analyst_playbook.md` + site context để Agent điều tra 6 bước, tính Opportunity Sizing bằng `calc`, vẽ 2–3 biểu đồ động và lưu `memo.md` / `memo.docx`. |

> [!IMPORTANT]
> **Trạng thái phiên `ToolLedger`:** Mọi tool ghi số liệu và danh sách ảnh PNG vào sổ chung trong tiến trình MCP. Mỗi khi chuyển sang kỳ hoặc câu hỏi phân tích mới, hãy yêu cầu Agent gọi **`get_schema(site_id=..., reset_ledger=True)`** đầu tiên để tránh lẫn số liệu hoặc ảnh của phiên cũ.

### Từ điển Việt hóa `box_id` (site `thanhnien`)

Khi viết memo và vẽ biểu đồ gửi lãnh đạo (**Executive Surface**), **cấm** để mã `box_id` thô tiếng Anh — bắt buộc dùng tên hiển thị tiếng Việt tương ứng:

| `box_id` trong dữ liệu / SQL | Tên tiếng Việt bắt buộc trên memo & biểu đồ |
| :--- | :--- |
| `stream` | Đọc thêm (Stream) |
| `foryou2` | Dành cho bạn - bot |
| `related_btv` | Tin liên quan (BTV) |
| `cothebanquantam` | Có thể bạn quan tâm |
| `foryou1` | Dành cho bạn - top |
| `related_alg` | Tin liên quan (ALG) |
| `tindocnhieu` | Tin đọc nhiều |
| `dongsukien` | Dòng sự kiện |
| `boxcate_1_13` | Cụm 13 box chuyên mục |
| `cross_device_known` | Cross-device (đã biết) |

---

## 4. Bộ 8 Kịch bản Prompt Mẫu Thực chiến (Copy-Paste)

### Kịch bản 1 — Kiểm tra danh sách site, vùng phủ dữ liệu & 5 kỳ memo gần nhất
**Prompt mẫu:**
> *"Dùng MCP `thanhnien-report-agent`, gọi `list_sites` để xem các site đang hỗ trợ và 5 kỳ memo gần nhất (kèm trạng thái kiểm định số liệu & văn phong). Sau đó gọi `get_schema(site_id='thanhnien', reset_ledger=True)` và `get_site_context('thanhnien')` để cho biết kho dữ liệu đang phủ những ngày nào và giao diện PC/Mobile cái nào đã xác minh."*

* **Tool Agent gọi:** `list_sites` → `get_schema` → `get_site_context`.

---

### Kịch bản 2 — So sánh bức tranh tổng (Traffic nền vs Hiệu quả Detail)
**Prompt mẫu:**
> *"Dùng MCP `thanhnien-report-agent`, gọi `get_schema(site_id='thanhnien', reset_ledger=True)` rồi gọi `compare_periods` so sánh Tuần 2 (`2026-11-09..2026-11-15`) với Tuần 1 (`2026-11-02..2026-11-08`) theo `group_by='site'` và `group_by='device'`. Tách bạch rõ click thay đổi do traffic nền, do lượt hiển thị box hay do CTR nội tại (tính tỷ số bằng `calc`, không tính nhẩm)."*

* **Tool Agent gọi:** `get_schema` → `compare_periods` (`site`, `device`) → `calc`.

---

### Kịch bản 3 — Phân rã nguyên nhân theo box & kiểm tra độ bền
**Prompt mẫu:**
> *"Gọi `decompose_change` cho cả `device='mob'` và `device='pc'` (so sánh `2026-11-09..2026-11-15` với `2026-11-02..2026-11-08`). Liệt kê top box tăng/giảm theo đóng góp điểm phần trăm (`pp`) và `click/ngày` làm tròn số nguyên, kèm đúng lời giải thích độ bền từ `robust_summary_vi`."*

* **Tool Agent gọi:** `decompose_change` (`mob`, `pc`).

---

### Kịch bản 4 — Truy vấn SQL ad-hoc kiểm tra đột biến theo từng ngày
**Prompt mẫu:**
> *"Dùng `query_data` truy vấn chuỗi lượt click và lượt hiển thị theo từng ngày (`2026-11-02` → `2026-11-15`) trên cả PC và Mobile của `Dành cho bạn - top` và `Có thể bạn quan tâm`. Kiểm tra xem ngày `2026-11-12` có phải đột biến đồng thời trên cả hai thiết bị hay không, rồi dùng `calc` tính mức tăng % so với Thứ 5 tuần trước (`2026-11-05`)."*

* **Tool Agent gọi:** `query_data` → `calc`.

---

### Kịch bản 5 — So sánh hiệu suất cặp box & tính Opportunity Sizing
**Prompt mẫu:**
> *"Gọi `compare_periods` với `group_by='box'` cho `device='pc'` và `device='mob'` kỳ `2026-11-02..2026-11-15`. So sánh cặp `Tin liên quan (BTV)` và `Tin liên quan (ALG)` về lượt hiển thị, `user_views` (ghi rõ đơn vị `user-box-days`), CTR và CTP. Dùng `calc` tính tỷ số CTR (`Ax`) và 2 kịch bản cơ hội tiềm năng (trần lý thuyết và bảo thủ 25%–50% khoảng cách) trên PC (cùng Tầng 2 đã xác minh)."*

* **Tool Agent gọi:** `compare_periods` (`box`) → `calc`.

---

### Kịch bản 6 — Vẽ biểu đồ động Canva-ready & kiểm tra ảnh PNG
**Prompt mẫu:**
> *"Từ kết quả `decompose_change` Mobile vừa chạy (giữ nguyên `source_call_id`), gọi `plot_chart` với `chart_type='waterfall_contrib'`, `top_n=6`, tiêu đề takeaway bằng tiếng Việt tự nhiên có số khớp `ToolLedger` (không chèn mã `c-000X`, `box_id` thô hay tên tool/bảng). Sau đó mở file PNG trả về để kiểm tra chữ không chồng lấn rồi gửi tôi đường dẫn ảnh và `markdown_embed`."*

* **Ghi chú:** Hỗ trợ 5 khuôn `line_trend`, `waterfall_contrib`, `grouped_bar`, `horizontal_bar`, `stacked_bar`. Khi dùng `line_trend` kèm `split_date` và `highlight_x`, biểu đồ tự động gắn nhãn mốc nền cùng thứ tuần trước (`t-7`) bằng chữ xám trung tính.

---

### Kịch bản 7 — Viết trọn bộ Weekly Analyst Memo chuẩn lãnh đạo *(khuyến nghị)*
*(Có thể chọn trực tiếp MCP Prompt `weekly_analyst_memo` trên UI Agent hoặc copy nguyên văn mẫu dưới đây.)*

**Prompt mẫu:**
> *"Hãy dùng prompt MCP `weekly_analyst_memo` (hoặc đọc `knowledge/analyst_playbook.md`) để viết **Weekly Analyst Memo** cho site `thanhnien`, kỳ `2026-11-02 → 2026-11-15` (so sánh Tuần 2 `2026-11-09..2026-11-15` với Tuần 1 `2026-11-02..2026-11-08`).*
>
> *Yêu cầu bắt buộc:*
> *1. Bắt đầu bằng `get_schema(site_id='thanhnien', reset_ledger=True)` và `get_site_context('thanhnien')`.*
> *2. Điều tra đủ 6 bước bằng các tool MCP, tính Opportunity Sizing bằng `calc`, và vẽ 2–3 biểu đồ takeaway bằng `plot_chart` (mở xem ảnh PNG kiểm tra trước khi chốt).*
> *3. Lưu bằng `save_memo(..., export_docx=True)` và tự sửa tối đa 2 vòng tới khi `verify_numbers.ok == true` (100%) và `style_warnings == []`.*
> *4. Trả lại link `memo.md`, `memo.docx`, các biểu đồ PNG và tóm tắt Headline."*

* **Đầu ra:** Lưu tại `out/thanhnien_memo_20261102_20261115/` (hoặc `run_id` / `out_dir` bạn chỉ định).

---

### Kịch bản 8 — Quy trình 3 bước thêm đầu báo mới
1. **Chạy PowerShell tạo khung cấu hình YAML từ 2 file export raw:**
   ```powershell
   .\.venv\Scripts\python.exe scripts\scaffold_site_yaml.py --site <site_id> --display-name "<Tên hiển thị>" --data-dir "data\<site_id>"
   ```
2. **Rà soát file `knowledge/sites/<site_id>.yaml`** (tên tiếng Việt `display_name`/`short_name`, nhóm `rec` vs `other_detail`, `role: related_btv`/`related_alg` nếu có; giữ `ui_layout.*.status: unknown` nếu chưa có sơ đồ UI xác minh) và tùy chọn viết thêm `knowledge/site_context/<site_id>.md`.
3. **Nạp dữ liệu vào kho CSV & nghiệm thu qua AI Agent:**
   ```powershell
   .\.venv\Scripts\python.exe -c "from report_agent.store import ingest_to_csv; print(ingest_to_csv('<site_id>', data_dir='data/<site_id>'))"
   ```
   Sau đó nhắn Agent: *"Gọi `list_sites`, `get_schema(site_id='<site_id>', reset_ledger=True)` và `get_site_context('<site_id>')` để xác nhận đầu báo mới đã sẵn sàng."*

---

## 5. 6 Nguyên tắc Vàng để Prompt luôn chạy mượt

1. **Gọi đúng tên MCP server:** Mở đầu bằng *"Dùng MCP `thanhnien-report-agent`..."* để Agent không nhầm sang tool đọc file hay terminal khác.
2. **Khóa chặt `Zero LLM Math`:** Luôn yêu cầu *"Mọi số phái sinh phải tính qua `calc` và nằm trong `ToolLedger`, không tính nhẩm"* để tránh sai công thức trọng số hoặc làm tròn.
3. **Luôn mở phiên sạch:** Bắt đầu mọi kỳ hoặc câu hỏi phân tích mới bằng `get_schema(site_id=..., reset_ledger=True)` để xóa sổ kiểm toán và danh sách ảnh của phiên trước.
4. **Đảm bảo dữ liệu đã nạp vào `data/store/<site_id>/`:** Mọi tool đều đọc từ kho CSV chuẩn hóa; nếu mới tải file Excel về máy, nhớ chạy `ingest_to_csv(...)` (Mục 1) trước khi hỏi Agent.
5. **Đóng `memo.docx` trước khi ghi đè cùng kỳ:** Hoặc yêu cầu lưu sang thư mục khác (`out_dir="out/v2"`) để tránh lỗi Windows khóa file khi đang mở Microsoft Word.
6. **Chốt đủ 3 điều kiện chất lượng trước khi gửi lãnh đạo:** (i) Mở xem trực quan các file PNG do `plot_chart` tạo, (ii) `verify_numbers.ok == true` (`100.00%`), và (iii) `style_warnings == []` (sạch lỗi văn phong & rác kỹ thuật).

---

## 6. Xử lý nhanh các Lỗi Thường Gặp

| Lỗi / Hiện tượng | Nguyên nhân chính | Cách xử lý / Prompt khắc phục ngay |
| :--- | :--- | :--- |
| **Agent không thấy MCP `thanhnien-report-agent` hoặc thiếu tool (khác 9 tools)** | File JSON sai cú pháp (thiếu escape `\\`, dư dấu phẩy cuối), hoặc chưa khởi động lại Agent / mở cuộc trò chuyện mới sau khi sửa cấu hình. | Kiểm tra JSON theo [`mcp_config.example.json`](mcp_config.example.json), reload/khởi động lại Agent và kiểm tra mục `MCP Servers` hiện xanh đủ **9 tools**. |
| **`get_schema` / `query_data` không thấy kỳ mới hoặc báo thiếu dữ liệu** | File export mới chưa được nạp vào kho CSV `data/store/<site_id>/`. | Chạy lệnh Python `ingest_to_csv(...)` (Mục 1), sau đó gọi lại `get_schema(site_id=..., reset_ledger=True)`. |
| **`query_data` báo SQL bị từ chối bởi `sql_guard`** | Câu SQL có nhiều lệnh (`;`), chứa lệnh ghi/hệ thống (`PRAGMA`, `COPY`, `ATTACH`, `DROP`, `read_csv`...), hoặc không bắt đầu bằng `SELECT` / `WITH`. | Viết lại thành đúng 1 câu truy vấn chỉ đọc `SELECT` hoặc `WITH ... SELECT` chỉ tham chiếu `box_daily` và `site_daily`. |
| **`PermissionError` khi ghi `memo.docx`** | File `memo.docx` cũ đang mở trong Microsoft Word nên Windows khóa ghi đè. | Đóng file Word đang mở, hoặc yêu cầu Agent lưu sang `out_dir="out/v2"`. |
| **`save_memo` trả `needs_revision=true` hoặc `plot_chart` báo lỗi tiêu đề / Zero LLM Math** | Còn con số trong memo hoặc tiêu đề biểu đồ chưa khớp `ToolLedger` (do tính nhẩm), hoặc `title` quá ngắn (`< 12` ký tự / `< 3` từ), hoặc chứa mã nội bộ (`c-000X`, tên tool/bảng). | Nhắc Agent gọi `calc` cho từng token lệch trong `verify_numbers.unmatched`, viết lại tiêu đề biểu đồ tự nhiên sạch mã nội bộ, rồi gọi `save_memo` lại (tối đa 2 vòng). |
| **`save_memo` trả `needs_style_polish=true` (`style_warnings` không rỗng)** | `lint_executive` phát hiện 1 trong 6 lỗi bề mặt gửi lãnh đạo: còn mã `c-000X`, còn `box_id` thô tiếng Anh, cú pháp/cờ kỹ thuật (`= true/false`, `insufficient_history`, `contrib_pp`...), số lượng lớn còn phần thập phân (`.00`/`.57`), nhãn độ bền mơ hồ (`Bền (0/7)`), hoặc lặp `>= 3` số `%` trong mục Câu hỏi. | Nhắc Agent đọc từng mục trong `style_warnings`, sửa lại đúng chuẩn tiếng Việt ở `knowledge/analyst_playbook.md` (dùng `robust_summary_vi`, làm tròn số nguyên cho số lượng `>= 10`, bỏ `%` lặp ở mục Câu hỏi), rồi gọi `save_memo` lại tới khi `style_warnings == []`. |
