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

    # Verify save_memo writes audit/memo_style_check.json, returns style_warnings/needs_style_polish,
    # and exports memo.docx with strip_audit_refs=True
    mcp_server.reset_session_ledger(session_id="pytest-style-lint-session")
    r_calc = mcp_server.calc(expression="43501")
    assert r_calc["status"] == "ok"

    dirty_memo = (
        "# Weekly Memo\n"
        f"- Dữ liệu đạt 43,501 click/ngày ({r_calc['call_id']}), box foryou2.\n"
    )
    res_dirty = mcp_server.save_memo(
        markdown=dirty_memo,
        site_id="thanhnien",
        run_id="memo_style_dirty",
        export_docx=True,
        out_dir=str(tmp_path),
    )
    assert res_dirty["status"] == "ok"
    assert res_dirty["verify_numbers"]["ok"] is True
    assert res_dirty["needs_revision"] is False
    assert res_dirty["needs_style_polish"] is True
    assert len(res_dirty["style_warnings"]) >= 2
    style_path = Path(res_dirty["memo_style_check_path"])
    assert style_path.exists()
    style_json = json.loads(style_path.read_text(encoding="utf-8"))
    assert style_json["ok"] is False
    dirty_doc_text = "\n".join(p.text for p in Document(res_dirty["memo_docx_path"]).paragraphs)
    assert r_calc["call_id"] not in dirty_doc_text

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
    )
    assert res_clean["status"] == "ok"
    assert res_clean["needs_style_polish"] is False
    assert res_clean["style_warnings"] == []
    assert json.loads(Path(res_clean["memo_style_check_path"]).read_text(encoding="utf-8"))["ok"] is True


def test_mcp_save_memo_and_weekly_analyst_memo_prompt(tmp_path: Path):
    mcp_server.reset_session_ledger(session_id="pytest-memo-session")

    # Seed ledger with a real calc result
    r_calc = mcp_server.calc(expression="round((27099.57 - 28705.71) / 7, 2)")
    assert r_calc["status"] == "ok"

    # 1. Memo with matching number -> ok, needs_revision=False, all artifacts created
    ok_md = (
        "# Weekly Memo\n"
        f"- Click Mobile thay đổi -229.45 click/ngày ({r_calc['call_id']}).\n"
    )
    res_ok = mcp_server.save_memo(
        markdown=ok_md,
        site_id="thanhnien",
        run_id="thanhnien_memo_test_ok",
        export_docx=True,
        out_dir=str(tmp_path),
    )
    assert res_ok["status"] == "ok"
    assert res_ok["needs_revision"] is False
    assert res_ok["verify_numbers"]["ok"] is True
    assert Path(res_ok["memo_md_path"]).exists()
    assert Path(res_ok["memo_docx_path"]).exists()
    assert Path(res_ok["tool_ledger_path"]).exists()
    assert Path(res_ok["memo_numbers_check_path"]).exists()

    # Check memo_numbers_check.json contents
    chk = json.loads(Path(res_ok["memo_numbers_check_path"]).read_text(encoding="utf-8"))
    assert chk["ok"] is True

    # 2. Memo with fabricated number -> needs_revision=True with unmatched list
    bad_md = "# Weekly Memo\n- Click tăng ảo 77.77%.\n"
    res_bad = mcp_server.save_memo(
        markdown=bad_md,
        site_id="thanhnien",
        run_id="thanhnien_memo_test_bad",
        export_docx=False,
        out_dir=str(tmp_path),
    )
    assert res_bad["status"] == "ok"
    assert res_bad["memo_docx_path"] is None
    assert res_bad["needs_revision"] is True
    assert [u["token"] for u in res_bad["verify_numbers"]["unmatched"]] == ["77.77%"]

    # 3. Path traversal blocked
    assert mcp_server.save_memo(markdown=ok_md, site_id="../evil", out_dir=str(tmp_path))["status"] == "error"
    assert mcp_server.save_memo(markdown=ok_md, run_id="../evil", out_dir=str(tmp_path))["status"] == "error"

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
