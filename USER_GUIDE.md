# Hướng dẫn Sử dụng & Bộ Mẫu Prompt qua AI Agent (MCP Server)

> **Dành cho:** Người dùng cuối (Analyst, Biên tập, Designer Canva, Quản lý) muốn chạy báo cáo **không cần mở PowerShell** và kỹ sư tích hợp dự án vào các AI Agent (**Antigravity, Claude Desktop, Cursor, VS Code, Gemini CLI, Claude Code, n8n, Open WebUI**).  
> **Hai quy trình song song qua MCP (`thanhnien-report-agent`):**  
> 1. **Nhánh 1 — Báo cáo định kỳ 14 ngày** (`generate_report`): xuất `report.docx` / `report.pptx` + 5 biểu đồ PNG cố định (`charts/fig1..fig5`) + thư mục `audit/`.  
> 2. **Nhánh 2 — Analyst Agent & Weekly Memo** (`get_schema`, `query_data`, `compare_periods`, `decompose_change`, `calc`, `get_site_context`, `plot_chart`, `save_memo`): tự điều tra dữ liệu bằng SQL/so sánh kỳ bất kỳ trên kho CSV `data/store/<site_id>/`, vẽ biểu đồ động Canva-ready và viết Weekly Memo (`memo.md` / `memo.docx`) với kiểm định số liệu `ToolLedger` + `verify_numbers`.  
> **Nguyên tắc an toàn số liệu:** AI Agent **chỉ gọi tool**; 100% phép tính KPI, phân loại tier, truy vấn DuckDB chỉ đọc, vẽ biểu đồ PNG (200 DPI) và xuất `.docx` / `.pptx` vẫn chạy bằng lõi Python đã kiểm định (`Zero LLM Math`).  
> **Hệ thống đa đầu báo:** Hỗ trợ nhiều site qua cấu hình `knowledge/sites/<site_id>.yaml` (mặc định cấu hình sẵn `thanhnien`; giữ tên MCP server `"thanhnien-report-agent"` để ổn định cấu hình kết nối). Cần tra đầy đủ các cờ CLI, cấu trúc `audit/` hoặc kiến trúc kỹ thuật? Xem [`README.md`](README.md).

---

## 1. Chuẩn bị 1 lần duy nhất trên máy chạy project

*(Bỏ qua bước này nếu máy đã cài sẵn `.venv` và `.env`.)*

1. **Đồng bộ môi trường Python 3.11** (cài luôn `duckdb` cho truy vấn SQL chỉ đọc `query_data` của nhánh Analyst):
   ```powershell
   uv sync
   ```
2. **Cấu hình Gemini API (chỉ cần nếu chạy Nhánh 1 với `use_llm=true`):**
   ```powershell
   Copy-Item .env.example .env
   ```
   Mở `.env` và điền `GEMINI_API_KEY=...` (lấy tại AI Studio hoặc cấu hình Vertex AI).
   * Dùng **Free Tier**: đặt `GEMINI_REQUEST_DELAY_SEC=8` và `GEMINI_MAX_RETRIES=5` để tránh lỗi `429` / `503`.
   * Dùng **Paid Tier**: giữ `GEMINI_REQUEST_DELAY_SEC=1.0`.
   * **Không cần API key** nếu bạn chạy Nhánh 1 offline (`use_llm=false` — mặc định của tool `generate_report`), hoặc dùng **Nhánh 2 (Analyst Memo)** vì Nhánh 2 sử dụng trực tiếp LLM của AI Agent đang chat kết hợp lõi Python/DuckDB.
3. ***(Tùy chọn — cho Nhánh 2 Analyst Memo)*** Nạp dữ liệu kỳ mới vào kho CSV `data/store/<site_id>/`:**
   * Bộ golden `thanhnien` (`2026-11-02` → `2026-11-15`) đã được nạp sẵn tại `data/store/thanhnien/`.
   * Hiện chưa có MCP tool hoặc lệnh CLI riêng để nạp dữ liệu mới vào kho CSV; khi có file export kỳ mới (`.xlsx`/`.csv`), chạy 1 lệnh Python:
     ```powershell
     .\.venv\Scripts\python.exe -c "from report_agent.store import ingest_to_csv; print(ingest_to_csv('thanhnien', data_dir='data/golden'))"
     ```

---

## 2. Cách gắn MCP Server vào mọi AI Agent

### Kiểu A — Agent cài cục bộ trên máy tính (`stdio` — cắm vào là chạy)

Hầu hết các AI Agent chạy trên máy Windows đều dùng chung khối cấu hình JSON lấy từ [`mcp_config.example.json`](mcp_config.example.json):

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
> * Nếu bạn đặt repo ở thư mục khác `C:\agent-for-analysis-local`, hãy đổi lại đúng đường dẫn và nhớ viết hai dấu gạch chéo `\\` theo chuẩn JSON Windows.
> * Bạn **không cần** cài công cụ gì thêm cho từng Agent — chỉ cần dán đúng khối JSON vào file cấu hình của Agent bạn dùng trong bảng dưới đây:

| Agent | Đường dẫn file cấu hình / Lệnh cài (Windows) | Ghi chú |
| :--- | :--- | :--- |
| **Google Antigravity** | `C:\Users\<tên_user>\.gemini\config\mcp_config.json` | Kiểm tra trong UI: `... > MCP Servers`. |
| **Claude Desktop** *(dễ nhất cho người không code)* | `%APPDATA%\Claude\claude_desktop_config.json` | Giao diện chat thuần túy, không hiện terminal hay code. |
| **Cursor** | `%USERPROFILE%\.cursor\mcp.json` *(hoặc `.cursor\mcp.json` trong project)* | Hỗ trợ cả global lẫn workspace. |
| **Windsurf** | `%USERPROFILE%\.codeium\windsurf\mcp_config.json` | Dán trực tiếp khối `"mcpServers"`. |
| **Gemini CLI** | `%USERPROFILE%\.gemini\settings.json` | Thêm khóa `"mcpServers"` vào JSON cài đặt. |
| **VS Code (Copilot Agent Mode)** | `.vscode\mcp.json` | **Lưu ý:** đổi khóa gốc `"mcpServers"` thành `"servers"`. |
| **Claude Code** | Chạy 1 lệnh trong terminal:<br>`claude mcp add -e PYTHONPATH=C:\agent-for-analysis-local\src thanhnien-report-agent -- C:\agent-for-analysis-local\.venv\Scripts\python.exe -m report_agent.mcp_server` | Không cần sửa file JSON bằng tay. |

*(Lưu ý: Sau khi chạy `uv sync`, bạn cũng có thể dùng trực tiếp `.venv\Scripts\report-agent-mcp.exe` thay cho `python.exe -m report_agent.mcp_server`.)*

**Sau khi lưu cấu hình:** Khởi động lại Agent (hoặc mở **cuộc trò chuyện mới**) và kiểm tra đã hiện đủ **15 tools** và **2 prompts** (`weekly_report_workflow`, `weekly_analyst_memo`):
* **Nhóm Pipeline 14 ngày (7 tools):** `list_sites`, `check_api_health`, `inspect_raw_boxes`, `inspect_data_coverage`, `generate_report`, `list_reports`, `query_report_facts`.
* **Nhóm Analyst & Weekly Memo (8 tools):** `get_schema`, `query_data`, `compare_periods`, `decompose_change`, `calc`, `get_site_context`, `plot_chart`, `save_memo`.

*(Lưu ý: Nếu bạn đã cài MCP từ bản trước mà chỉ thấy 7 hoặc 14 tools — ví dụ thiếu `plot_chart` — hãy khởi động lại / reload MCP server trên client.)*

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
> * Nếu muốn nối từ **Claude.ai Web** hoặc **ChatGPT Web** ngoài Internet vào máy nội bộ, bắt buộc phải đưa qua **HTTPS** (reverse proxy / Cloudflare Tunnel) và thêm lớp xác thực (Bearer Token / OAuth) trước khi mở cổng.

---

## 3. Bảng tra nhanh 15 Tools, 2 Resources, 2 Prompts & Mã `box_id` / `entity`

### Nhánh 1 — Pipeline báo cáo cố định 14 ngày (Tool 1–7)

| Thành phần | Tên | Khi nào Agent tự dùng |
| :--- | :--- | :--- |
| **Tool 1** | `list_sites` | Xem danh sách site hỗ trợ (`knowledge/sites/*.yaml`, trừ `_template.yaml`), trạng thái UI PC/Mobile và 5 kỳ chạy gần nhất. |
| **Tool 2** | `check_api_health` | Kiểm tra `GEMINI_API_KEY` & model có hoạt động không (0 tốn token viết báo cáo). |
| **Tool 3** | `inspect_raw_boxes` | Khảo sát dữ liệu raw (`.xlsx`/`.csv`): liệt kê toàn bộ tên `Box Name`, cột `Domain`, tiền tố đề xuất để onboard đầu báo mới. |
| **Tool 4** | `inspect_data_coverage` | Soi 2 file Excel/CSV mới: kiểm tra ngày min/max theo cột `Date` và xem đủ **14 ngày T2–CN** chưa. |
| **Tool 5** | `generate_report` | Chạy trọn pipeline cho bất kỳ `site_id` nào: 8 Data Quality Gates → Analytics → 5 PNG → `.docx`/`.pptx` → `audit/`. *(Mặc định: `use_llm=false`, `verify_strict=false`, `output_format="both"`, `latest=None` tự hiểu là `true` nếu không truyền `date_from`/`date_to`.)* |
| **Tool 6** | `list_reports` | Liệt kê tất cả các kỳ báo cáo sinh bởi `generate_report` trong `out/` *(chỉ quét thư mục có `audit/run_manifest.json`, không gồm thư mục memo)*. |
| **Tool 7** | `query_report_facts` | Lọc trực tiếp `facts.json`, `findings.json`, bảng KPI của kỳ sinh bởi `generate_report` để trả lời câu hỏi đào sâu **0% bịa số** *(không đọc thư mục memo)*. |

### Nhánh 2 — Analyst Agent & Weekly Memo (Tool 8–15)

| Thành phần | Tên | Khi nào Agent tự dùng |
| :--- | :--- | :--- |
| **Tool 8** | `get_schema` | Xem schema `box_daily` / `site_daily`, đơn vị, danh sách `box_id`, vùng phủ ngày trong kho CSV `data/store/<site_id>/` và caveats. Hỗ trợ `reset_ledger=true` để dọn sổ kiểm toán & danh sách ảnh của phiên cũ. |
| **Tool 9** | `query_data` | Chạy SQL chỉ đọc (`SELECT` / `WITH ... SELECT`) qua DuckDB in-memory trên `box_daily` và `site_daily` (bảo vệ bởi `sql_guard`, tối đa `500` dòng, timeout `10s`). |
| **Tool 10** | `compare_periods` | So sánh 2 khoảng ngày bất kỳ trên kho dữ liệu (`group_by`: `box`, `device`, `site`); bọc trực tiếp công thức `engine.py` khi so cặp 7 ngày. |
| **Tool 11** | `decompose_change` | Phân rã biến động tổng click Detail theo từng box (`contrib_pp`, `click_per_day_delta`, `leave_one_pair_out`, `days_up/7`). |
| **Tool 12** | `calc` | Tính biểu thức số học phái sinh an toàn bằng AST (`+`, `-`, `*`, `/`, `round`, `abs`; cấm `eval`) và ghi vào `ToolLedger`. |
| **Tool 13** | `get_site_context` | Đọc ngữ cảnh tĩnh của site từ `knowledge/site_context/<site_id>.md` (fallback sang tóm tắt YAML: sơ đồ UI PC, cảnh báo UI Mobile `unknown`, vai trò box, ngưỡng tham khảo). |
| **Tool 14** | `plot_chart` | Vẽ biểu đồ động Canva-ready (200 DPI, `Segoe UI`, 5 khuôn: `line_trend`, `waterfall_contrib`, `grouped_bar`, `horizontal_bar`, `stacked_bar`) từ `source_call_id` hoặc `sql`; kiểm tra Zero LLM Math trên tiêu đề/chú thích và chặn mã nội bộ (`c-000X`, tên tool/bảng). |
| **Tool 15** | `save_memo` | Lưu `memo.md`, tự copy ảnh PNG của phiên vào `run_dir/charts/`, ghi `audit/tool_ledger.json`, chạy `verify_numbers` ghi `audit/memo_numbers_check.json`, xuất `memo.docx` (khi `export_docx=true`) và trả `needs_revision` / `revision_hint` (tự sửa tối đa 2 vòng). |

### 2 Resources & 2 Prompts

| Thành phần | Tên | Mô tả |
| :--- | :--- | :--- |
| **Resources** | `report://sites`, `report://runs/{run_id}/manifest` | Đọc nhanh cấu hình các site hoặc `run_manifest.json` của một kỳ chạy `generate_report` cụ thể (mặc định trong `out/`). |
| **Prompt 1** | `weekly_report_workflow` | Workflow mẫu 3 bước cho Nhánh 1 (`site_id` bất kỳ): kiểm tra ngày → chạy `generate_report` → tóm tắt & trả link file. |
| **Prompt 2** | `weekly_analyst_memo` | Workflow cho Nhánh 2: tự nạp `knowledge/analyst_playbook.md` + site context để Agent điều tra 6 bước bằng toolkit, vẽ biểu đồ động và lưu `memo.md` / `memo.docx`. |

> [!IMPORTANT]
> **2 lưu ý vận hành cốt lõi của Nhánh 2:**
> 1. **Tách biệt nguồn dữ liệu:** Nhánh 1 đọc file raw từ `data_dir` hoặc `web_files` + `box_files`; Nhánh 2 đọc cố định từ kho CSV `data/store/<site_id>/` (hiện chưa có MCP tool/CLI ingest — khi có kỳ mới, nạp bằng lệnh Python `ingest_to_csv(...)` ở Mục 1).
> 2. **Trạng thái phiên `ToolLedger`:** Mọi tool Nhánh 2 ghi số liệu vào một sổ chung trong bộ nhớ tiến trình MCP (và lưu danh sách ảnh PNG đã vẽ trong phiên). Khi bắt đầu kỳ hoặc phiên phân tích mới, luôn gọi **`get_schema(site_id=..., reset_ledger=True)`** để xóa sổ cũ và danh sách ảnh cũ trước khi điều tra.

### Mã `box_id` & `entity` mẫu (áp dụng cho site `thanhnien` — mỗi đầu báo có `box_id` riêng trong `knowledge/sites/<site_id>.yaml`)

| `box_id` trong hệ thống | Tên hiển thị trên báo cáo |
| :--- | :--- |
| `stream` | Đọc thêm (Stream) |
| `foryou2` | Dành cho bạn - bot (ALG) |
| `related_btv` | Tin liên quan (BTV) |
| `cothebanquantam` | Có thể bạn quan tâm (ALG) |
| `foryou1` | Dành cho bạn - top (ALG) |
| `related_alg` | Tin liên quan (ALG) |
| `tindocnhieu` | Tin đọc nhiều (ALG) |
| `dongsukien` | Dòng sự kiện (dongsukien) |
| `boxcate_1_13` | Cụm 13 box chuyên mục (boxcate1–13) |

*9 giá trị `entity` hợp lệ khi lọc `facts`:* `traffic` (traffic nền toàn site), `detail`, `chart3`, `alg_group` (nhóm ALG vs phi thuật toán), `box`, `btv_vs_alg`, `funnel`, `outlier`, `movers`.  
*Lưu ý hành vi tool `query_report_facts`:* tham số `entity` nhận **1 chuỗi đơn** mỗi lần gọi và chỉ lọc mảng `facts` (không lọc `findings` hay `kpi_rows`; đặt `include_kpi_rows=false` nếu chỉ muốn tra facts gọn nhẹ).

---

## 4. Bộ Mẫu Prompt Chạy Project theo Từng Kịch Bản (Copy-Paste)

### Kịch bản 1 — Kiểm tra hệ thống & API key (trước khi chạy kỳ mới)
**Prompt mẫu:**
> *"Dùng MCP `thanhnien-report-agent`, liệt kê các site đang hỗ trợ, 5 kỳ chạy gần nhất và kiểm tra giúp tôi kết nối Gemini API có hoạt động bình thường không."*

* **Tool Agent gọi:** `list_sites` + `check_api_health`.
* **Kết quả nhận được:** Trạng thái `thanhnien` (`ui_pc_status=verified`, `ui_mob_status=unknown`), danh sách kỳ cũ và trạng thái `Gemini API OK` (không tốn token sinh báo cáo).

---

### Kịch bản 2 — Kiểm tra dữ liệu Excel mới trước khi xuất báo cáo
**2A. Khi để 2 file Excel trong 1 thư mục (VD: `data/ky_moi` hoặc `data/golden`):**
*(Lưu ý quy tắc nhận diện tự động: tên file Website bắt buộc chứa từ khóa `website` và tên file Box Rec chứa `box_rec` hoặc `box`, không phân biệt hoa/thường; nếu đặt tên khác, dùng cách 2B truyền thẳng `web_files` + `box_files`.)*
> *"Dùng tool `inspect_data_coverage` kiểm tra thư mục `data/golden` cho site `thanhnien` xem dữ liệu có những ngày nào và đã đủ 14 ngày Thứ 2–Chủ nhật mới nhất chưa."*

**2B. Khi chỉ định thẳng đường dẫn 2 file Excel riêng lẻ:**
> *"Kiểm tra vùng phủ ngày của 2 file sau bằng `inspect_data_coverage`:*
> *- File Website: `C:\Users\<tên_user>\Downloads\website_overview.xlsx`*
> *- File Box Rec: `C:\Users\<tên_user>\Downloads\box_rec_overview.xlsx`"*

* **Kết quả nhận được:** Ngày min/max của từng bảng, số ngày chung và kỳ 14 ngày T2–CN đề xuất (hoặc thông báo rõ nếu thiếu ngày Chủ nhật).

---

### Kịch bản 3 — Quy trình chuẩn hằng tuần (trọn 3 bước tự động)
**Prompt mẫu:**
> *"Thực hiện giúp tôi quy trình báo cáo tuần Báo Thanh Niên từ thư mục `data/golden`:*
> *1) Kiểm tra vùng phủ ngày trước bằng `inspect_data_coverage`.*
> *2) Nếu đủ 14 ngày T2–CN hợp lệ, chạy `generate_report` cho kỳ mới nhất với `output_format="both"`, bật `verify_strict=true` (mặc định của tool là `false`), ghi chú kỳ chạy: `Tuần không có thay đổi layout lớn`. (Lưu ý: mặc định `use_llm=false`; truyền thêm `use_llm=true` nếu muốn Gemini viết nhận định.)*
> *3) Tóm tắt các phát hiện chính theo `executive_highlights`, báo rõ có cảnh báo dữ liệu hoặc mục fallback nào không, và gửi tôi đường dẫn mở file `report.docx`, `report.pptx` và thư mục `charts/`."*

* **Tool Agent gọi:** `inspect_data_coverage` → `generate_report`.

---

### Kịch bản 4 — Chạy nhanh ~3 giây không tốn Gemini API (để duyệt số liệu & bảng)
**Prompt mẫu:**
> *"Chạy nhanh báo cáo Thanh Niên kỳ mới nhất trong `data/golden` ở chế độ offline (`use_llm=false`), chỉ xuất file Word (`output_format="docx"`), lưu vào thư mục riêng `out/preview`. Sau khi xong, gửi đường dẫn `report.docx` và tóm tắt các chỉ số chính."*

* **Lợi ích:** Trả kết quả sau ~3 giây, không tốn quota API, không ghi đè báo cáo chính thức trực tiếp trong `out/` và vẫn nằm trong vùng ignore của `.gitignore`. *(Lưu ý: Nếu dùng `out_dir` khác `"out"`, các câu hỏi `list_reports` / `query_report_facts` sau đó cần truyền kèm đúng `out_dir` này.)*

---

### Kịch bản 5 — Chạy chính thức bằng Gemini API xuất Word cho team Canva
**Prompt mẫu:**
> *"Chạy báo cáo Thanh Niên kỳ mới nhất trong `data/golden` bằng Gemini API (`use_llm=true`), chỉ xuất Word (`output_format="docx"`), bật `verify_strict=true`, gắn ghi chú kỳ chạy: `Ngày 10/11 thử nghiệm vị trí mới ở box Tin liên quan`.*
> *Lưu ý: Chỉ dùng tool của MCP `thanhnien-report-agent`, không mở PowerShell. Sau khi xong hãy báo tỷ lệ `llm_sections_succeeded/total`, tổng token đã dùng, và đường dẫn tới `report.docx` cùng 5 ảnh PNG trong `charts/`."*

* **Lưu ý:** Tham số `period_notes` được MCP Server xử lý qua file tạm và tự dọn dẹp sau khi chạy, **không làm thay đổi** file `context/period_notes.md` gốc. Nếu không truyền `period_notes`, pipeline **bỏ qua** `context/period_notes.md` (chỉ in cảnh báo ra `stderr` nếu file có nội dung) và dùng trạng thái rỗng mặc định; file gốc không bị sửa đổi.

---

### Kịch bản 6 — Tùy chỉnh khoảng ngày cố định, đổi model, chỉnh tốc độ hoặc chỉ xuất biểu đồ
**6A. Chọn khoảng ngày cố định (bắt buộc đúng 14 ngày T2 → CN):**
> *"Chạy `generate_report` cho site `thanhnien` từ `2026-11-02` đến `2026-11-15` từ thư mục `data/golden`, xuất cả Word và PowerPoint."*

**6B. Chỉnh độ trễ hoặc đổi model Gemini:**
> *"Kiểm tra API với model `gemini-2.5-flash` rồi chạy `generate_report` cho kỳ mới nhất trong `data/golden`, đặt `llm_delay_sec=8` (nếu dùng Free Tier) hoặc `llm_delay_sec=1` (nếu dùng Paid Tier), xuất định dạng `docx`."*

**6C. Chỉ xuất 5 biểu đồ PNG (200 DPI) không tạo Word/PPTX:**
> *"Chạy `generate_report` với `charts_only=true` cho dữ liệu trong `data/golden` rồi liệt kê đường dẫn 5 file biểu đồ PNG."*

---

### Kịch bản 7 — Hỏi-đáp kiểm toán & đào sâu số liệu (0% bịa số)
*(Chạy sau khi đã có báo cáo trong `out/` hoặc `out/preview/`.)*

**7A. Hỏi chi tiết về 1 box cụ thể trên PC hoặc Mobile:**
> *"Dùng tool `query_report_facts` lọc `device="mob"` và `box_id="related_btv"` (trong `out_dir="out"`), trình bày rõ View/ngày, Click/ngày, CTR, CTP, đóng góp điểm phần trăm (`contrib_pp`), độ bền `days_up/7` và giải thích nguyên nhân box này kéo tụt hiệu quả Mobile."*

**7B. Kiểm tra bẫy ngày đột biến (`foryou1` Mobile) hoặc `outlier`:**
> *"Dùng `query_report_facts` lọc `device="mob"` và `box_id="foryou1"` (không gộp `entity="outlier"` vào cùng lệnh để giữ cả chỉ số `leave_one_pair_out` thuộc `entity="box"` lẫn bản ghi `outlier`). Cho biết ngày đột biến cụ thể là ngày nào, chiếm bao nhiêu phần trăm, và nếu bỏ cặp ngày đột biến thì biến động thực tế còn bao nhiêu phần trăm? (Nếu cần quét mọi box có ngày đột biến trên toàn kỳ, gọi thêm một lượt riêng `query_report_facts` với `entity="outlier"` và `include_kpi_rows=false`.)"*

**7C. Đối chiếu BTV vs ALG và Funnel PC:**
> *"Gọi `query_report_facts` hai lượt riêng cho `entity="btv_vs_alg"` và `entity="funnel"` (đặt `include_kpi_rows=false`), sau đó so sánh hiệu quả Tin liên quan BTV vs ALG trên cả PC và Mobile, nêu rõ trường hợp nào được phép so sánh `exposure_matched` và trường hợp nào không."*

**7D. Kiểm tra toàn bộ bảng KPI 12 cột và cảnh báo chất lượng dữ liệu:**
> *"Dùng `query_report_facts` lấy toàn bộ `kpi_rows` trên PC (`device="pc"`, `limit=20`) và `quality_warnings`, cho biết có box nào đạt mức Tốt, Cần theo dõi, hoặc cần lưu ý dữ liệu đầu vào không."*

---

### Kịch bản 8 — Xem lại lịch sử & đối chiếu giữa các kỳ đã chạy
**Prompt mẫu:**
> *"Dùng `list_reports` liệt kê tất cả các kỳ báo cáo hiện có trong thư mục `out`. Sau đó dùng `query_report_facts` của kỳ `thanhnien_20261102_20261115` để tóm tắt `baseline_state` và top 3 box biến động mạnh nhất."*

---

### Kịch bản 9 — Quy trình 3 bước thêm một đầu báo mới (~10 phút)

**Cách A — Qua AI Agent (MCP):**
*(Đảm bảo 2 file trong `data/<site_id>` đặt tên có chứa `website` và `box_rec`/`box`, hoặc truyền trực tiếp `web_files` + `box_files`.)*
> *"Tôi có dữ liệu Metabase của đầu báo mới `<site_id>` tại thư mục `data/<site_id>`:*
> *1) Dùng `inspect_raw_boxes(data_dir="data/<site_id>")` để khảo sát `Domain`, `Box Name`, số lượng ngày và tiền tố Detail.*
> *2) Dựa theo `knowledge/sites/_template.yaml`, giúp tôi hoàn thiện file `knowledge/sites/<site_id>.yaml` (đặt `ui_layout.pc.status="unknown"`, gán đúng `group: rec/other_detail` và không chồng lấn regex).*
> *3) Chạy nghiệm thu offline bằng `generate_report(site_id="<site_id>", data_dir="data/<site_id>", latest=True, use_llm=False, verify_strict=True)` rồi gửi kết quả kiểm định."*

**Cách B — Qua PowerShell CLI:**
```powershell
# Bước 1: Sinh khung YAML tự động từ file export raw (dùng --detail-pattern nếu cần, thêm --overwrite nếu ghi đè)
.\.venv\Scripts\python.exe scripts\scaffold_site_yaml.py --site <site_id> --display-name "<Tên hiển thị>" --data-dir "data\<site_id>"

# Bước 2: Mở knowledge/sites/<site_id>.yaml để chỉnh display_name / group (rec vs other_detail) / role (nếu có BTV vs ALG)

# Bước 3: Chạy nghiệm thu offline trước khi chạy Gemini thật
.\.venv\Scripts\python.exe cli.py --site <site_id> --data-dir "data\<site_id>" --latest --no-llm --verify-strict
```

---

### Kịch bản 10 — Điều tra ad-hoc bằng SQL, so sánh 2 khoảng ngày bất kỳ & phân rã nguyên nhân *(Nhánh 2)*
*(Dữ liệu cần có sẵn trong kho CSV `data/store/<site_id>/` — xem Mục 1.)*
**Prompt mẫu:**
> *"Dùng các tool Analyst của MCP `thanhnien-report-agent`:*
> *1) Gọi `get_schema(site_id="thanhnien", reset_ledger=True)` để xem schema và ngày phủ trong kho `data/store/thanhnien/`.*
> *2) Gọi `compare_periods` so sánh `2026-11-02..2026-11-08` với `2026-11-09..2026-11-15` theo `group_by="site"` và `group_by="device"`.*
> *3) Gọi `decompose_change` cho `device="mob"`, sau đó dùng `query_data` xem chuỗi theo từng ngày của box kéo tụt mạnh nhất và quy đổi tác động click/ngày bằng `calc`."*

* **Tool Agent gọi:** `get_schema` → `compare_periods` → `decompose_change` → `query_data` → `calc`.

---

### Kịch bản 11 — Vẽ biểu đồ động Canva-ready cho một phát hiện cụ thể *(Nhánh 2)*
**Prompt mẫu:**
> *"Từ kết quả `decompose_change` trên Mobile vừa chạy (giữ nguyên `source_call_id`), hãy gọi `plot_chart` với `chart_type="waterfall_contrib"`, `y_fields=["click_per_day_delta"]`, `top_n=6`, đặt tiêu đề dạng takeaway ngắn gọn có số liệu khớp hoàn toàn `ToolLedger` (không ghi mã `c-000X` hay tên tool nội bộ vào tiêu đề/chú thích). Trả lại đường dẫn PNG và nguyên văn `markdown_embed`."*

* **Ghi chú:** Hỗ trợ 5 khuôn `line_trend`, `waterfall_contrib`, `grouped_bar`, `horizontal_bar`, `stacked_bar`. Có thể truyền `sql` thay cho `source_call_id` khi cần vẽ chuỗi ngày mới chưa truy vấn trước đó.

---

### Kịch bản 12 — Viết trọn bộ Weekly Analyst Memo có kiểm định số liệu & xuất Word *(Nhánh 2)*
*(Có thể chọn trực tiếp MCP Prompt `weekly_analyst_memo` trên UI Agent hoặc dán prompt dưới đây.)*
**Prompt mẫu:**
> *"Hãy đóng vai Analyst Agent viết **Weekly Analyst Memo** cho site `thanhnien` kỳ `2026-11-02` → `2026-11-15` theo đúng `knowledge/analyst_playbook.md`:*
> *1) Bắt đầu bằng `get_schema(site_id="thanhnien", reset_ledger=True)` và `get_site_context("thanhnien")`.*
> *2) Thực hiện điều tra 6 bước bằng `compare_periods`, `decompose_change`, `query_data` và `calc` (tuyệt đối không tính nhẩm; gắn nhãn `[SỐ LIỆU]`, `[GIẢ THUYẾT]`, `[CẦN XÁC NHẬN]`; để trống mục người phụ trách).*
> *3) Vẽ 2–3 biểu đồ takeaway bằng `plot_chart` (1 biểu đồ = 1 phát hiện chính) và dán nguyên văn `markdown_embed`.*
> *4) Gọi `save_memo(markdown=..., site_id="thanhnien", export_docx=True)`. Nếu `needs_revision=true` (`verify_numbers.unmatched` không rỗng), rà soát/gọi `calc` sửa lại số liệu và gọi `save_memo` lại tối đa 2 vòng. Gửi tôi đường dẫn `memo.md`, `memo.docx`, thư mục `charts/` và `audit/memo_numbers_check.json`."*

* **Lưu ý đầu ra:** Kết quả lưu tại `out/<site>_memo_<YYYYMMDD>_<YYYYMMDD>/` (hoặc `run_id` / `out_dir` bạn chỉ định). `list_reports` và `query_report_facts` không quét thư mục memo này.

---

## 5. 6 Nguyên tắc Vàng để Prompt luôn chạy mượt

1. **Gọi tên server khi dùng nhiều MCP:** Mở đầu bằng *"Dùng MCP `thanhnien-report-agent`..."* để Agent không nhầm sang tool đọc file hay terminal khác.
2. **Khóa chặt Anti-Hallucination:** Thêm câu *"Chỉ dùng số liệu trả về từ tool (`query_report_facts` / `generate_report` cho Nhánh 1; hoặc `ToolLedger` + `calc` + `verify_numbers` cho Nhánh 2), không tự tính nhẩm và không mở PowerShell"* — tránh Agent tự tính tay làm sai công thức trọng số hoặc làm tròn half-even.
3. **Nói rõ 4 thông số khi yêu cầu xuất báo cáo:**
   * **Nguồn dữ liệu:** thư mục (`data_dir`) hoặc 2 file (`web_files` + `box_files`) *(Nhánh 1)*; hoặc khoảng ngày đã nạp trong `data/store/<site_id>/` *(Nhánh 2)*.
   * **Kỳ chạy:** mới nhất (`latest`) hay `YYYY-MM-DD → YYYY-MM-DD`.
   * **Định dạng:** `docx`, `pptx`, hoặc `both` *(Nhánh 1)*; `export_docx=true/false` *(Nhánh 2)*.
   * **Chế độ:** Gemini (`use_llm=true`) hay offline nhanh (`use_llm=false`) *(mặc định của MCP `generate_report` là `false`)*.
4. **Đóng Word/PowerPoint trước khi chạy đè cùng kỳ:** Hoặc yêu cầu lưu sang thư mục khác (`out_dir="out/test"`, và nhớ truyền kèm `out_dir` tương ứng nếu tra cứu lại bằng `list_reports` / `query_report_facts`) để tránh lỗi Windows khóa ghi đè `report.docx` / `memo.docx`.
5. **Luôn soi trước dữ liệu trước khi xuất:** Dùng `inspect_data_coverage` (Nhánh 1) để tránh thiếu ngày Chủ nhật; dùng `get_schema` (Nhánh 2) để xác nhận ngày phủ trong `data/store/`.
6. **Bắt đầu phiên sạch cho Nhánh Analyst Memo:** Luôn gọi `get_schema(site_id=..., reset_ledger=True)` khi chuyển sang kỳ hoặc câu hỏi phân tích mới để tránh số liệu và ảnh PNG của phiên cũ lẫn vào `ToolLedger`.

---

## 6. Xử lý nhanh các Lỗi Thường Gặp khi Chạy qua Agent

| Lỗi / Hiện tượng | Nguyên nhân chính | Cách xử lý / Prompt khắc phục ngay |
| :--- | :--- | :--- |
| **`MISSING_DATES_IN_WINDOW`** hoặc **`NOT_MON_TO_SUN`** | Dữ liệu mới export thiếu ngày hoặc chưa tới Chủ nhật; hoặc ngày chọn tay không căn đúng Thứ 2 → Chủ nhật. | Chạy `inspect_data_coverage` xem `common_days_count` và ngày cuối cùng hợp lệ, sau đó dùng prompt: *"Chạy kỳ 14 ngày T2–CN đầy đủ gần nhất mà dữ liệu đang có."* |
| **Gate #6 báo `FAIL` (`verify_strict=true`)** | Ngày Chủ nhật cuối tuần nạp dở (`< 50%` so với Chủ nhật tuần trước). | Chờ Metabase đồng bộ xong cuối ngày rồi export lại 2 file; hoặc nếu muốn chạy nháp xem trước, nhắc Agent: *"Chạy với `verify_strict=false` và ghi chú ngày cuối chưa đủ dữ liệu."* |
| **`MissingApiKeyError` hoặc `LlmAuthError`** | Chưa tạo `.env`, chưa điền `GEMINI_API_KEY`, hoặc key sai/hết hạn. | Kiểm tra `.env`, chạy lại prompt *"Kiểm tra kết nối bằng `check_api_health`"*, hoặc chạy tạm *"Chạy với `use_llm=false` để xuất báo cáo offline."* |
| **Tool `generate_report` bị timeout khi dùng Gemini Free Tier** | Free Tier dùng `llm_delay_sec=8` (9 section, 8 khoảng nghỉ — tổng ~75–95s), một số client đặt timeout mỗi tool call là 60s. | Chuyển sang Paid Tier và nhắn *"chạy với `llm_delay_sec=1`"*, hoặc chạy *"với `use_llm=false`"* (~3 giây), hoặc tăng `GEMINI_REQUEST_DELAY_SEC` / timeout trong cấu hình MCP client. |
| **Agent trả lời không thấy MCP `thanhnien-report-agent` hoặc thiếu tool mới** | File JSON sai cú pháp (thiếu escape `\\` trên Windows, dư dấu phẩy cuối), hoặc chưa mở **New Conversation** / khởi động lại Agent sau khi lưu file hoặc cập nhật code. | Kiểm tra JSON theo [`mcp_config.example.json`](mcp_config.example.json), reload/khởi động lại Agent và kiểm tra mục `MCP Servers` xem có trạng thái xanh đủ **15 tools** (nếu còn hiện 7 hoặc 14 tools thì reload lại server). |
| **`PermissionError` khi ghi `report.docx` / `report.pptx` / `memo.docx`** | Bạn đang mở sẵn file báo cáo cũ trong Microsoft Word / PowerPoint nên Windows khóa ghi file. | Đóng file Word/PowerPoint đang mở, hoặc yêu cầu Agent: *"Lưu vào `out_dir='out/v2'`"* (và nhớ truyền kèm `out_dir` khi tra cứu lại). |
| **`query_data` báo `SQL bị từ chối bởi sql_guard`** | Câu SQL chứa nhiều câu lệnh (`;`), lệnh ghi/hệ thống (`PRAGMA`, `COPY`, `ATTACH`, `DROP`, `read_csv`, ...), hoặc không bắt đầu bằng `SELECT` / `WITH`. | Viết lại thành đúng 1 câu truy vấn chỉ đọc `SELECT` hoặc `WITH ... SELECT` chỉ tham chiếu bảng `box_daily` và `site_daily`. |
| **Nhánh Analyst (`get_schema` / `query_data` / `compare_periods`) không thấy kỳ mới hoặc báo thiếu file trong `data/store/`** | Dữ liệu mới mới đặt ở `data_dir` chứ chưa nạp vào kho CSV `data/store/<site_id>/`. | Chạy lệnh Python `ingest_to_csv(...)` (xem Mục 1) để nạp dữ liệu vào `data/store/<site_id>/`, sau đó gọi lại `get_schema(site_id=..., reset_ledger=True)`. |
| **`save_memo` trả `needs_revision=true` hoặc `plot_chart` báo lỗi tiêu đề / Zero LLM Math** | Còn con số trong memo/tiêu đề chưa khớp `ToolLedger` (do tính nhẩm), hoặc tiêu đề/chú thích biểu đồ lỡ chứa mã nội bộ (`c-000X`, tên tool/bảng). | Nhắc Agent gọi `calc` cho các số phái sinh, xóa mã nội bộ khỏi tiêu đề/chú thích biểu đồ, sửa lại các token lệch trong `verify_numbers.unmatched` và gọi `save_memo` lại (tối đa 2 vòng). |
