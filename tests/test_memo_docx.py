"""Unit tests for render.memo_docx, knowledge files, MCP save_memo, and weekly_analyst_memo prompt."""

from __future__ import annotations

import json
from pathlib import Path

from docx import Document
from PIL import Image

from report_agent import mcp_server
from report_agent.render.memo_docx import render_memo_docx

ROOT = Path(__file__).resolve().parents[1]
PLAYBOOK_MD = ROOT / "knowledge" / "analyst_playbook.md"
THANHNIEN_CTX_MD = ROOT / "knowledge" / "site_context" / "thanhnien.md"


def test_render_memo_docx_headings_tables_bullets_font_and_image(tmp_path: Path):
    # Create a tiny valid PNG inside tmp_path/charts/
    charts_dir = tmp_path / "charts"
    charts_dir.mkdir(parents=True)
    png_path = charts_dir / "fig_test.png"
    Image.new("RGB", (400, 200), color=(31, 78, 121)).save(png_path)

    memo_md = (
        "# Weekly Analyst Memo\n\n"
        "## Headline\n"
        "Tổng click Mobile **giảm 5.60%** so với tuần trước (c-0001).\n\n"
        "### Phát hiện 1\n"
        "- **Mức độ:** `[SỐ LIỆU]`\n"
        "- **Người phụ trách:** ___\n\n"
        "1. Bước một kiểm tra log\n"
        "2. Bước hai đối chứng BTV\n\n"
        "| Box | Click/ngày | WoW |\n"
        "| --- | ---: | ---: |\n"
        "| foryou2 | 5,230 | -14.88% |\n"
        "| related_btv | 5,057 | -8.30% |\n\n"
        "![Biểu đồ minh họa](charts/fig_test.png)\n\n"
        "> Lưu ý: user_views là user-box-days.\n"
    )
    out_docx = tmp_path / "memo.docx"
    saved = render_memo_docx(memo_md, out_docx, base_dir=tmp_path)
    assert saved.exists()

    doc = Document(str(saved))
    assert doc.styles["Normal"].font.name == "Segoe UI"
    assert doc.styles["Heading 1"].font.name == "Segoe UI"
    assert doc.styles["Heading 2"].font.name == "Segoe UI"
    assert doc.styles["Heading 3"].font.name == "Segoe UI"
    assert abs(doc.sections[0].page_width.inches - 8.27) < 0.02
    assert abs(doc.sections[0].page_height.inches - 11.69) < 0.02

    h1 = [p.text for p in doc.paragraphs if p.style.name == "Heading 1"]
    h2 = [p.text for p in doc.paragraphs if p.style.name == "Heading 2"]
    h3 = [p.text for p in doc.paragraphs if p.style.name == "Heading 3"]
    bullets = [p.text for p in doc.paragraphs if p.style.name == "List Bullet"]
    ordered = [p.text for p in doc.paragraphs if p.style.name == "List Number"]

    assert h1 == ["Weekly Analyst Memo"]
    assert h2 == ["Headline"]
    assert h3 == ["Phát hiện 1"]
    assert len(bullets) == 2
    assert len(ordered) == 2
    assert len(doc.tables) == 1
    assert len(doc.tables[0].rows) == 3
    assert doc.tables[0].rows[0].cells[0].text == "Box"
    assert doc.tables[0].rows[1].cells[2].text == "-14.88%"
    assert len(doc.inline_shapes) == 1


def test_knowledge_playbook_and_thanhnien_context_contracts():
    assert PLAYBOOK_MD.exists()
    pb = PLAYBOOK_MD.read_text(encoding="utf-8")
    for required in (
        "[SỐ LIỆU]",
        "[GIẢ THUYẾT]",
        "[CẦN XÁC NHẬN]",
        "click/ngày",
        "calc",
        "Tự phản biện",
        "save_memo",
        "user-box-days",
        "unknown",
        "Headline",
        "Đã kiểm tra nhưng không đáng lo",
        "Câu hỏi cần người trả lời",
    ):
        assert required in pb

    assert THANHNIEN_CTX_MD.exists()
    ctx = THANHNIEN_CTX_MD.read_text(encoding="utf-8")
    for required in (
        "Tầng 1",
        "Tầng 5",
        "3 banner",
        "KHÔNG đề xuất xóa hoặc giảm",
        "unknown",
        "foryou1",
        "retention_proxy",
        "dongsukien",
        "user-box-days",
    ):
        assert required in ctx

    # ZERO golden period dates or measured numbers allowed in site_context markdown
    for forbidden in (
        "2026-11-02",
        "2026-11-15",
        "02/11",
        "15/11",
        "46328",
        "606716",
        "146090",
        "-14.88",
        "-8.30",
        "-5.60",
        "+3.77",
        "-2.93",
        "-1.53",
    ):
        assert forbidden not in ctx
        assert forbidden not in pb

    # WS4 Executive guidelines present in analyst_playbook.md
    for ws4_token in (
        "BI / Tracking",
        "Product / Frontend",
        "RecSys / Biên tập",
        "robust_summary_vi",
        "top_n=6",
        "Opportunity Sizing",
    ):
        assert ws4_token in pb


def test_render_memo_docx_strip_audit_refs_and_save_memo_style_lint(tmp_path: Path):
    charts_dir = tmp_path / "charts"
    charts_dir.mkdir(parents=True)
    png_path = charts_dir / "c0053_demo.png"
    Image.new("RGB", (400, 200), color=(31, 78, 121)).save(png_path)

    raw_md = (
        "# Weekly Analyst Memo\n\n"
        "Tổng click Mobile giảm 5.60% (c-0001) so với tuần trước (c-0016, c-0017).\n\n"
        "- Ý cấp 1 đã kiểm tra (c-0002).\n"
        "  - Ý cấp 2 giữ thụt lề (xem Phát hiện 1, c-0003).\n\n"
        "| Box | Click/ngày |\n"
        "| --- | ---: |\n"
        "| Dành cho bạn - bot (c-0004) | 5,230 |\n\n"
        "![Biểu đồ sạch (c-0005)](charts/c0053_demo.png)\n"
    )

    docx_keep = render_memo_docx(
        raw_md, tmp_path / "keep.docx", base_dir=tmp_path, strip_audit_refs=False
    )
    doc_keep = Document(str(docx_keep))
    text_keep = "\n".join(p.text for p in doc_keep.paragraphs)
    assert "(c-0001)" in text_keep
    assert "(c-0016, c-0017)" in text_keep

    docx_clean = render_memo_docx(
        raw_md, tmp_path / "clean.docx", base_dir=tmp_path, strip_audit_refs=True
    )
    doc_clean = Document(str(docx_clean))
    all_clean_parts = [p.text for p in doc_clean.paragraphs]
    for tbl in doc_clean.tables:
        for row in tbl.rows:
            all_clean_parts.extend(cell.text for cell in row.cells)
    text_clean = "\n".join(all_clean_parts)
    assert "c-000" not in text_clean.lower()
    assert "c-001" not in text_clean.lower()
    assert " ," not in text_clean
    assert " ." not in text_clean
    assert "()" not in text_clean
    assert len(doc_clean.inline_shapes) == 1
    assert any(p.style.name == "List Bullet 2" for p in doc_clean.paragraphs)

    # Verify save_memo Hard Gate: dirty memo blocked when force_export=False (draft_v1.md only),
    # allowed with UNVERIFIED_DRAFT flag when force_export=True (strip_audit_refs=True on .docx),
    # and clean memo passes with VERIFIED flag.
    mcp_server.reset_session_ledger(session_id="pytest-style-lint-session")
    q_seed = mcp_server.query_data(
        site_id="thanhnien",
        sql="SELECT 43501 AS clicks_per_day",
        session_id="pytest-style-lint-session",
    )
    assert q_seed["status"] == "ok"

    dirty_memo = (
        "# Weekly Memo\n"
        f"- Dữ liệu đạt 43,501 click/ngày ({q_seed['call_id']}), box foryou2.\n"
    )
    res_dirty = mcp_server.save_memo(
        markdown=dirty_memo,
        site_id="thanhnien",
        run_id="memo_style_dirty",
        export_docx=True,
        out_dir=str(tmp_path),
        session_id="pytest-style-lint-session",
    )
    assert res_dirty["status"] == "needs_revision"
    assert res_dirty["attempt"] == 1
    assert res_dirty["memo_md_path"] is None
    assert res_dirty["memo_docx_path"] is None
    assert Path(res_dirty["draft_md_path"]).name == "draft_v1.md"
    assert Path(res_dirty["draft_md_path"]).exists()
    assert not (tmp_path / "memo_style_dirty" / "memo.docx").exists()
    assert res_dirty["verify_numbers"]["ok"] is True
    assert res_dirty["needs_revision"] is False
    assert res_dirty["needs_style_polish"] is True
    assert len(res_dirty["style_warnings"]) >= 2
    style_path = Path(res_dirty["memo_style_check_path"])
    assert style_path.exists()
    style_json = json.loads(style_path.read_text(encoding="utf-8"))
    assert style_json["ok"] is False

    # Force export still allows testing strip_audit_refs=True on .docx, marked UNVERIFIED_DRAFT
    res_forced = mcp_server.save_memo(
        markdown=dirty_memo,
        site_id="thanhnien",
        run_id="memo_style_dirty",
        export_docx=True,
        out_dir=str(tmp_path),
        force_export=True,
        session_id="pytest-style-lint-session",
    )
    assert res_forced["status"] == "ok"
    assert res_forced["export_quality_flag"] == "UNVERIFIED_DRAFT"
    pub_forced = json.loads(Path(res_forced["publication_status_path"]).read_text(encoding="utf-8"))
    assert pub_forced["status"] == "UNVERIFIED_DRAFT"
    dirty_doc_text = "\n".join(p.text for p in Document(res_forced["memo_docx_path"]).paragraphs)
    assert q_seed["call_id"] not in dirty_doc_text

    clean_memo = (
        "# Weekly Memo\n"
        "- Tổng click Mobile đạt 43,501 click/ngày.\n"
    )
    res_clean = mcp_server.save_memo(
        markdown=clean_memo,
        site_id="thanhnien",
        run_id="memo_style_clean",
        export_docx=True,
        out_dir=str(tmp_path),
        session_id="pytest-style-lint-session",
    )
    assert res_clean["status"] == "ok"
    assert res_clean["export_quality_flag"] == "VERIFIED"
    assert res_clean["needs_style_polish"] is False
    assert res_clean["style_warnings"] == []
    assert json.loads(Path(res_clean["memo_style_check_path"]).read_text(encoding="utf-8"))["ok"] is True
    pub_clean = json.loads(Path(res_clean["publication_status_path"]).read_text(encoding="utf-8"))
    assert pub_clean["status"] == "VERIFIED"


def test_mcp_save_memo_and_weekly_analyst_memo_prompt(tmp_path: Path):
    mcp_server.reset_session_ledger(session_id="pytest-memo-session")

    # Seed ledger with a real query result and a data-backed derived calc result
    q_seed = mcp_server.query_data(
        site_id="thanhnien",
        sql="SELECT 27099.57 AS clicks_w2, 28705.71 AS clicks_w1",
        session_id="pytest-memo-session",
    )
    assert q_seed["status"] == "ok"
    r_calc = mcp_server.calc(
        expression="round((27099.57 - 28705.71) / 7, 2)",
        inputs=[q_seed["call_id"]],
        session_id="pytest-memo-session",
    )
    assert r_calc["status"] == "ok"
    assert r_calc["data"]["origin"] == "derived_from_ledger"

    # 1. Clean memo with matching number -> ok, needs_revision=False, all artifacts created
    ok_md = (
        "# Weekly Memo\n"
        "- Click Mobile thay đổi -229.45 click/ngày.\n"
    )
    res_ok = mcp_server.save_memo(
        markdown=ok_md,
        site_id="thanhnien",
        run_id="thanhnien_memo_test_ok",
        export_docx=True,
        out_dir=str(tmp_path),
        session_id="pytest-memo-session",
    )
    assert res_ok["status"] == "ok"
    assert res_ok["export_quality_flag"] == "VERIFIED"
    assert res_ok["needs_revision"] is False
    assert res_ok["verify_numbers"]["ok"] is True
    assert Path(res_ok["memo_md_path"]).exists()
    assert Path(res_ok["memo_docx_path"]).exists()
    assert Path(res_ok["tool_ledger_path"]).exists()
    assert Path(res_ok["memo_numbers_check_path"]).exists()

    # Check memo_numbers_check.json contents
    chk = json.loads(Path(res_ok["memo_numbers_check_path"]).read_text(encoding="utf-8"))
    assert chk["ok"] is True

    # 2. Memo with fabricated number -> Hard Gate rejects with status="needs_revision" and draft_v1.md
    bad_md = "# Weekly Memo\n- Click tăng ảo 77.77%.\n"
    res_bad = mcp_server.save_memo(
        markdown=bad_md,
        site_id="thanhnien",
        run_id="thanhnien_memo_test_bad",
        export_docx=True,
        out_dir=str(tmp_path),
        session_id="pytest-memo-session",
    )
    assert res_bad["status"] == "needs_revision"
    assert res_bad["memo_md_path"] is None
    assert res_bad["memo_docx_path"] is None
    assert Path(res_bad["draft_md_path"]).exists()
    assert not (tmp_path / "thanhnien_memo_test_bad" / "memo.docx").exists()
    assert res_bad["needs_revision"] is True
    assert [u["token"] for u in res_bad["verify_numbers"]["unmatched"]] == ["77.77%"]

    # 3. Path traversal blocked
    assert mcp_server.save_memo(markdown=ok_md, site_id="../evil", out_dir=str(tmp_path))["status"] == "error"
    assert (
        mcp_server.save_memo(markdown=ok_md, site_id="thanhnien", run_id="../evil", out_dir=str(tmp_path))["status"]
        == "error"
    )

    # 4. Prompt loads both playbook and site context
    prompt_txt = mcp_server.weekly_analyst_memo(
        site_id="thanhnien", date_from="2026-11-02", date_to="2026-11-15"
    )
    assert "Analyst Playbook" in prompt_txt
    assert "save_memo" in prompt_txt
    assert "2026-11-02" in prompt_txt
    assert "2026-11-15" in prompt_txt
    assert "retention_proxy" in prompt_txt


def test_render_memo_docx_image_security_aspect_keep_with_next_nested_inline_and_bullets(tmp_path: Path):
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    run_dir = tmp_path / "out" / "memo_run"
    charts_dir = run_dir / "charts"
    charts_dir.mkdir(parents=True)

    # 1. Valid wide image relative to base_dir
    wide_png = charts_dir / "wide.png"
    Image.new("RGB", (800, 400), color=(11, 61, 145)).save(wide_png)

    # 2. Valid tall portrait image (400x1200) -> height clamped to <= 6.8" (width <= 2.27")
    tall_png = charts_dir / "tall.png"
    Image.new("RGB", (400, 1200), color=(217, 95, 2)).save(tall_png)

    # 3. Valid image under root_dir/out/other_run/charts/
    other_charts = tmp_path / "out" / "other_run" / "charts"
    other_charts.mkdir(parents=True)
    other_png = other_charts / "shared.png"
    Image.new("RGB", (600, 300), color=(30, 126, 52)).save(other_png)

    # 4. Forbidden image outside allowed roots (both traversal and outside absolute path)
    outside_dir = tmp_path / "outside_secret"
    outside_dir.mkdir()
    secret_png = outside_dir / "secret.png"
    Image.new("RGB", (200, 200), color=(192, 0, 0)).save(secret_png)

    memo_md = (
        "# Kiểm tra render Memo DOCX\n\n"
        "Đoạn có **`[SỐ LIỆU]`**, **`robust == False`**, *Ghi chú: `user_views` là user-box-days.* và *`user_clicks`*.\n\n"
        "- Cấp 1 với **`[GIẢ THUYẾT]`**\n"
        "  - Cấp 2 kiểm tra độ thụt\n"
        "    - Cấp 3 chi tiết con\n\n"
        "![Ảnh ngang chuẩn](charts/wide.png)\n\n"
        "![Ảnh dọc giới hạn chiều cao](charts/tall.png)\n\n"
        "![Ảnh từ root_dir out](<out/other_run/charts/shared.png> \"title\")\n\n"
        "![Chặn traversal](../../outside_secret/secret.png)\n\n"
        f"![Chặn absolute ngoài root]({secret_png.as_posix()})\n"
    )
    out_docx = run_dir / "memo.docx"
    saved = render_memo_docx(memo_md, out_docx, base_dir=run_dir, root_dir=tmp_path)
    assert saved.exists()

    doc = Document(str(saved))

    # Only the 3 allowed images should be embedded
    assert len(doc.inline_shapes) == 3
    tall_shape = doc.inline_shapes[1]
    assert tall_shape.height.inches <= 6.81
    assert tall_shape.width.inches <= 2.30

    # Image paragraphs centered and keep_with_next=True; captions centered
    img_paras = [p for p in doc.paragraphs if p._element.xpath(".//w:drawing")]
    assert len(img_paras) == 3
    for p in img_paras:
        assert p.alignment == WD_ALIGN_PARAGRAPH.CENTER
        assert p.paragraph_format.keep_with_next is True

    cap_paras = [p for p in doc.paragraphs if p.text.startswith("Ảnh ")]
    assert len(cap_paras) == 3
    for p in cap_paras:
        assert p.alignment == WD_ALIGN_PARAGRAPH.CENTER

    # Blocked images emit missing placeholders
    all_text = "\n".join(p.text for p in doc.paragraphs)
    assert all_text.count("[Không tìm thấy ảnh:") == 2

    # Zero literal backticks left inside rendered paragraphs
    assert "`" not in all_text
    assert "[SỐ LIỆU]" in all_text
    assert "robust == False" in all_text
    assert "user_views" in all_text
    assert "user_clicks" in all_text

    # 3-level bullets map properly with Segoe UI font
    b1 = [p for p in doc.paragraphs if p.style.name == "List Bullet"]
    b2 = [p for p in doc.paragraphs if p.style.name == "List Bullet 2"]
    b3 = [p for p in doc.paragraphs if p.style.name == "List Bullet 3"]
    assert len(b1) == 1
    assert len(b2) == 1
    assert len(b3) == 1
    for st_name in ("List Bullet", "List Bullet 2", "List Bullet 3", "List Number"):
        if st_name in doc.styles:
            assert doc.styles[st_name].font.name == "Segoe UI"


def test_strip_audit_refs_preserves_negative_signs_in_parens(tmp_path: Path):
    memo_md = (
        "# Headline\n\n"
        "Tổng click giảm (-1,606 click/ngày) và (-2.59%) so với tuần trước.\n\n"
        "Biến động lớn (-1,606 click/ngày) đã xác minh (c-0001) và (-2.59%) ổn định (c-0016, c-0017).\n\n"
        "Kiểm tra (-4.20%, c-0002) và (-100 click/ngày; c-0003) giữ nguyên dấu âm.\n"
    )
    out_docx = render_memo_docx(memo_md, tmp_path / "neg.docx", base_dir=tmp_path, strip_audit_refs=True)
    doc = Document(str(out_docx))
    all_text = "\n".join(p.text for p in doc.paragraphs)

    assert "(-1,606 click/ngày)" in all_text
    assert all_text.count("(-1,606 click/ngày)") == 2
    assert "(-2.59%)" in all_text
    assert all_text.count("(-2.59%)") == 2
    assert "(-4.20%)" in all_text
    assert "(-100 click/ngày)" in all_text
    assert "c-000" not in all_text.lower()
    assert "c-001" not in all_text.lower()


def test_render_heading4_and_outer_italic_with_nested_bold_and_code(tmp_path: Path):
    memo_md = (
        "# Tiêu đề\n\n"
        "#### Action Plan\n\n"
        "*Lưu ý: cột `User View` theo **user-box-days**.*\n\n"
        "Kiểm tra cụm rời *một* và *hai* không bị gộp.\n"
    )
    out_docx = render_memo_docx(memo_md, tmp_path / "fmt.docx", base_dir=tmp_path)
    doc = Document(str(out_docx))

    h4_paras = [p for p in doc.paragraphs if p.text == "Action Plan"]
    assert len(h4_paras) == 1
    assert "####" not in "\n".join(p.text for p in doc.paragraphs)
    assert h4_paras[0].paragraph_format.keep_with_next is True
    assert all(r.bold is True for r in h4_paras[0].runs if r.text.strip())

    note_p = next(p for p in doc.paragraphs if "Lưu ý: cột" in p.text)
    assert "*" not in note_p.text
    assert "`" not in note_p.text
    non_empty_runs = [r for r in note_p.runs if r.text]
    assert non_empty_runs
    assert all(r.italic is True for r in non_empty_runs)
    bold_runs = [r for r in non_empty_runs if r.bold is True]
    assert any("user-box-days" in r.text for r in bold_runs)

    sep_p = next(p for p in doc.paragraphs if "Kiểm tra cụm rời" in p.text)
    assert "*" not in sep_p.text
    plain_and = [r for r in sep_p.runs if "và" in r.text]
    assert plain_and and all(not r.italic for r in plain_and)
    italic_words = [r.text.strip() for r in sep_p.runs if r.italic is True and r.text.strip()]
    assert "một" in italic_words and "hai" in italic_words


def test_appendix_landscape_hr_border_widths_alignment_and_signal_colors(tmp_path: Path):
    from docx.enum.section import WD_ORIENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    from docx.shared import RGBColor

    memo_md = (
        "# Weekly Analyst Memo\n\n"
        "Nội dung chính trên khổ dọc.\n\n"
        "---\n\n"
        "| Ưu tiên | Hạng mục việc cụ thể | Bộ phận đầu mối | Tên cá nhân | Hạn chốt đề xuất | Tiêu chí xong |\n"
        "| :---: | :--- | :--- | :---: | :---: | :--- |\n"
        "| P0 | Xuất log click/view theo giờ và kiểm tra các bài nóng | BI / Tracking | `___` | Thứ Ba | Có bảng đối chiếu theo giờ |\n\n"
        "## Phụ lục\n\n"
        "| Box | Tỷ trọng View (%) | View/ngày | User View/ngày | Click/ngày | CTR | Click WoW | CTP | CTP WoW | Đóng góp (pp) | Độ bền |\n"
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |\n"
        "| Dành cho bạn - bot | 12.50% | 250,000 | 50,000 | 5,000 | 2.00% | -14.88% | 6.50% | +4.09% | -2.93pp | Bền (giảm 6/7) |\n"
        "| Cụm 13 box chuyên mục | 0.50% | 10,000 | 2,000 | 20 | 0.20% | n/m | 1.00% | n/m | n/m | Chưa đủ ngưỡng |\n"
    )
    out_docx = render_memo_docx(memo_md, tmp_path / "landscape.docx", base_dir=tmp_path)
    doc = Document(str(out_docx))

    # 1. Portrait main section + Landscape appendix section
    assert len(doc.sections) == 2
    assert doc.sections[0].orientation == WD_ORIENT.PORTRAIT
    assert abs(doc.sections[0].page_width.inches - 8.27) < 0.05
    assert doc.sections[1].orientation == WD_ORIENT.LANDSCAPE
    assert doc.sections[1].page_width.inches > 11.5
    assert abs(doc.sections[1].page_height.inches - 8.27) < 0.05
    assert abs(doc.sections[1].left_margin.inches - 0.60) < 0.02
    assert abs(doc.sections[1].top_margin.inches - 0.55) < 0.02

    # 2. XML bottom border HR instead of box-drawing "─"
    assert "─" not in "\n".join(p.text for p in doc.paragraphs)
    hr_borders = [
        p._p.find(qn("w:pPr")).find(qn("w:pBdr")).find(qn("w:bottom"))
        for p in doc.paragraphs
        if p._p.find(qn("w:pPr")) is not None
        and p._p.find(qn("w:pPr")).find(qn("w:pBdr")) is not None
        and p._p.find(qn("w:pPr")).find(qn("w:pBdr")).find(qn("w:bottom")) is not None
    ]
    assert len(hr_borders) == 1
    assert hr_borders[0].get(qn("w:sz")) == "4"
    assert hr_borders[0].get(qn("w:color")) == "D0D7DE"

    # 3. Fixed column widths on both Action Plan & Appendix tables
    action_tbl, app_tbl = doc.tables[0], doc.tables[1]
    assert action_tbl.autofit is False
    assert app_tbl.autofit is False
    assert action_tbl.columns[1].width > action_tbl.columns[3].width
    assert action_tbl.rows[0].cells[0].paragraphs[0].alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert app_tbl.columns[0].width > app_tbl.columns[2].width
    assert app_tbl.columns[10].width > app_tbl.columns[2].width

    # 4. Alignments & signal colors
    assert app_tbl.rows[0].cells[6].paragraphs[0].alignment == WD_ALIGN_PARAGRAPH.RIGHT
    assert app_tbl.rows[1].cells[6].paragraphs[0].alignment == WD_ALIGN_PARAGRAPH.RIGHT
    assert app_tbl.rows[1].cells[6].paragraphs[0].runs[0].font.color.rgb == RGBColor(0xC0, 0x39, 0x2B)
    assert app_tbl.rows[1].cells[8].paragraphs[0].runs[0].font.color.rgb == RGBColor(0x1E, 0x7E, 0x34)
    assert app_tbl.rows[1].cells[9].paragraphs[0].runs[0].font.color.rgb == RGBColor(0xC0, 0x39, 0x2B)
    assert app_tbl.rows[2].cells[6].paragraphs[0].runs[0].font.color.rgb == RGBColor(0x6C, 0x75, 0x7D)
    assert app_tbl.rows[2].cells[8].paragraphs[0].runs[0].font.color.rgb == RGBColor(0x6C, 0x75, 0x7D)
    assert app_tbl.rows[2].cells[9].paragraphs[0].runs[0].font.color.rgb == RGBColor(0x6C, 0x75, 0x7D)


def test_compact_robust_label_lint_and_prompt_sync():
    from report_agent.data.local_provider import load_site_config
    from report_agent.memo import lint_executive

    site_cfg = load_site_config(ROOT / "knowledge" / "sites" / "thanhnien.yaml")
    md = (
        "## Phụ lục\n"
        "| Box | Độ bền |\n"
        "| :--- | :--- |\n"
        "| Dành cho bạn - top | Chưa bền — do T5 (*1) |\n"
        "| Tin khác | Chưa bền (tăng 6/7) — do T3 (*2) |\n"
    )
    rep = lint_executive(md, site_cfg=site_cfg)
    assert rep["ok"] is True
    assert rep["warnings"] == []

    prompt_txt = mcp_server.weekly_analyst_memo(site_id="thanhnien")
    assert "chart3_group" in prompt_txt
    assert "view_share_pct" in prompt_txt
    assert "1,200 từ" in prompt_txt
    # WS3 contract: 2-lane action plan, anti-duplication, executive tone
    assert "Làn P0" in prompt_txt
    assert "Làn P1/P2" in prompt_txt
    assert "lượt tiếp cận box/ngày" in prompt_txt
    assert "**Giả thuyết:**" in prompt_txt
    assert "cấm chép lại nguyên văn các dòng p0" in prompt_txt.lower()

    style_txt = (ROOT / "knowledge" / "style_guide.md").read_text(encoding="utf-8")
    assert "lượt tiếp cận box/ngày" in style_txt
    assert "Làn P0" in style_txt
    assert "Làn P1/P2" in style_txt
    for forbidden in ("2026-11-02", "2026-11-15", "02/11", "15/11", "-14.88", "-5.60", "+3.77"):
        assert forbidden not in style_txt


def test_memo_docx_v4_header_footer_callout_footnote_total_row_and_11col_fixed(tmp_path: Path):
    """WS4 regression test: Header/Footer PAGE & NUMPAGES on Portrait+Landscape,
    8.5pt #555555 footnotes, #F4F7FA Headline Callout, bold Total row, and fixed 11-col Appendix."""
    from docx.enum.section import WD_ORIENT
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    memo_md = (
        "# Weekly Analyst Memo — Báo Thanh Niên\n\n"
        "## Headline\n"
        "- `[SỐ LIỆU]` Tổng click Mobile giảm 5.60% (-1,606 click/ngày).\n"
        "- `[ƯU TIÊN HÀNH ĐỘNG]` Xuất log theo giờ ngày Thứ 5 trong sáng Thứ Ba.\n\n"
        "## Bối cảnh nhanh\n"
        "Nội dung thân bài ngắn gọn trên khổ dọc.\n\n"
        "## Phụ lục\n\n"
        "| Box | View/ngày | Tỷ trọng View (%) | Click/ngày | Click WoW | CTR (%) | CTP (%) | CTP WoW | Exit View (%) | Đóng góp (pp) | Độ bền |\n"
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :--- |\n"
        "| Dành cho bạn - bot | 250,000 | 18.50% | 5,000 | -14.88% | 2.00% | 6.50% | +4.09% | 14.20% | -2.93pp | Bền (giảm 6/7) |\n"
        "| Tin liên quan (ALG) | 120,000 | 8.90% | 1,200 | -3.20% | 1.00% | 4.50% | -1.10% | 22.00% | -0.45pp | Chưa bền — do T5 (*1) |\n"
        "| Tổng toàn Detail | 1,350,000 | 100.00% | 27,100 | -5.60% | 2.01% | 11.20% | -1.80% | 18.40% | -5.60pp | Toàn bộ box Detail |\n\n"
        "(*1) Dành cho bạn - top đảo chiều khi bỏ ngày Thứ 5.\n"
    )
    out_docx = render_memo_docx(memo_md, tmp_path / "memo_v4.docx", base_dir=tmp_path)
    doc = Document(str(out_docx))

    # 1. Header & Footer with PAGE / NUMPAGES on BOTH Section 0 (Portrait) and Section 1 (Landscape)
    assert len(doc.sections) == 2
    assert doc.sections[0].orientation == WD_ORIENT.PORTRAIT
    assert doc.sections[1].orientation == WD_ORIENT.LANDSCAPE
    assert doc.sections[1].header.is_linked_to_previous is False
    assert doc.sections[1].footer.is_linked_to_previous is False

    for sec in (doc.sections[0], doc.sections[1]):
        header_text = "\n".join(p.text for p in sec.header.paragraphs)
        assert "Weekly Analyst Memo" in header_text
        footer_xml = sec.footer._element.xml
        assert "Trang " in footer_xml
        fld_instrs = [
            el.get(qn("w:instr")).strip()
            for el in sec.footer._element.xpath(".//w:fldSimple")
            if el.get(qn("w:instr"))
        ]
        assert "PAGE" in fld_instrs
        assert "NUMPAGES" in fld_instrs

    # 2. Headline Callout Box shading #F4F7FA
    callout_tbl = doc.tables[0]
    assert len(callout_tbl.columns) == 1
    callout_shd = callout_tbl.rows[0].cells[0]._tc.xpath(".//w:shd")
    assert callout_shd
    assert callout_shd[0].get(qn("w:fill")) == "F4F7FA"
    callout_text = "\n".join(p.text for p in callout_tbl.rows[0].cells[0].paragraphs)
    assert "Tổng click Mobile giảm 5.60%" in callout_text

    # 3. 11-column Appendix table on Landscape with fixed layout & bold Total row
    app_tbl = doc.tables[1]
    assert len(app_tbl.columns) == 11
    assert app_tbl.autofit is False
    tbl_layout = app_tbl._tbl.tblPr.find(qn("w:tblLayout"))
    assert tbl_layout is not None
    assert tbl_layout.get(qn("w:type")) == "fixed"

    total_row = app_tbl.rows[-1]
    assert total_row.cells[0].text == "Tổng toàn Detail"
    for cell in total_row.cells:
        non_empty_runs = [r for r in cell.paragraphs[0].runs if r.text.strip()]
        assert non_empty_runs
        assert all(r.bold is True for r in non_empty_runs)
        shd = cell._tc.xpath(".//w:shd")
        assert shd and shd[0].get(qn("w:fill")) == "EBF1F6"

    # 4. Footnote (*1) rendered at 8.5pt in #555555
    fn_para = next(p for p in doc.paragraphs if p.text.startswith("(*1)"))
    fn_runs = [r for r in fn_para.runs if r.text.strip()]
    assert fn_runs
    for r in fn_runs:
        assert r.font.size == Pt(8.5)
        assert r.font.color.rgb == RGBColor(0x55, 0x55, 0x55)


def test_memo_docx_embeds_bullet_prefixed_chart_markdown(tmp_path: Path):
    """Bullet-prefixed Markdown image lines (e.g. `- ![alt](charts/x.png)`) must still embed as inline_shapes."""
    from PIL import Image

    charts_dir = tmp_path / "charts"
    charts_dir.mkdir(parents=True, exist_ok=True)
    img_path = charts_dir / "c0004_line_trend.png"
    Image.new("RGB", (320, 180), color=(15, 61, 110)).save(img_path)

    memo_md = (
        "# Weekly Analyst Memo — Báo Thanh Niên\n\n"
        "### Phát hiện 1: Phân kỳ nền tảng\n"
        "- [SỐ LIỆU] Mobile giảm 5.60%, PC tăng 3.77%.\n"
        "- ![Biểu đồ phân kỳ (c-0004)](charts/c0004_line_trend.png)\n"
    )
    out_docx = render_memo_docx(
        memo_md,
        tmp_path / "bullet_img.docx",
        base_dir=tmp_path,
        strip_audit_refs=True,
    )
    doc = Document(str(out_docx))
    assert len(doc.inline_shapes) == 1
    full_text = "\n".join(p.text for p in doc.paragraphs)
    assert "charts/c0004_line_trend.png" not in full_text
    assert "c-0004" not in full_text
    assert "Biểu đồ phân kỳ" in full_text


