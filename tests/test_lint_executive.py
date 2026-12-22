"""Unit tests for memo.lint_executive (WS2 executive surface linter)."""

from __future__ import annotations

import json
from pathlib import Path

from report_agent.data.local_provider import load_site_config
from report_agent.memo import lint_executive

ROOT = Path(__file__).resolve().parents[1]
SITE_CFG = load_site_config(ROOT / "knowledge" / "sites" / "thanhnien.yaml")


def test_lint_executive_catches_all_six_rules(tmp_path: Path):
    dirty_md = (
        "# Weekly Analyst Memo\n\n"
        "- Tổng click giảm 5.60% (c-0001, c-0016).\n"
        "- Box foryou2 và related_btv kéo giảm, cùng `stream` và cross_device_known.\n"
        "- Cờ kỹ thuật: insufficient_history, ui_layout.mob.status = unknown, is_caution_volume = true, "
        "eligible_for_wow == false, box_missing_dates = [], contrib_pp, leave_one_pair_out, days_up, "
        "retention_proxy, exposure_matched.\n"
        "- Lưu lượng 43,500.57 click/ngày, 1,011,719.00 PV/ngày, chênh lệch -1,606.14.\n"
        "| Box | Độ bền |\n"
        "| --- | --- |\n"
        "| Tin liên quan (ALG) | Bền (0/7) |\n"
        "| Tin đọc nhiều | Bền (1/7) |\n"
        "| Khối khác | Bền (2/7) |\n"
        "| Dành cho bạn - top | Không bền (6/7) |\n\n"
        "## 3. Câu hỏi cần người trả lời\n"
        "- [CẦN XÁC NHẬN] Vì sao box tăng 83.23%, 37.02% và 33.99% trong tuần?\n"
    )
    out_file = tmp_path / "memo_style_check.json"
    rep = lint_executive(dirty_md, site_cfg=SITE_CFG, output_path=out_file)

    assert rep["ok"] is False
    assert rep["warning_count"] == len(rep["warnings"])
    rules_hit = set(rep["summary_by_rule"].keys())
    assert rules_hit == {
        "raw_call_id",
        "raw_box_id",
        "code_syntax_jargon",
        "heavy_decimals_on_counts",
        "ambiguous_robust_label",
        "repeated_pct_in_questions",
    }

    matches_by_rule: dict[str, list[str]] = {}
    for w in rep["warnings"]:
        matches_by_rule.setdefault(w["rule"], []).append(w["match"])

    assert "c-0001" in matches_by_rule["raw_call_id"]
    assert "c-0016" in matches_by_rule["raw_call_id"]
    assert "foryou2" in matches_by_rule["raw_box_id"]
    assert "related_btv" in matches_by_rule["raw_box_id"]
    assert "stream" in matches_by_rule["raw_box_id"]
    assert "cross_device_known" in matches_by_rule["raw_box_id"]
    assert "43,500.57" in matches_by_rule["heavy_decimals_on_counts"]
    assert "1,011,719.00" in matches_by_rule["heavy_decimals_on_counts"]
    assert "-1,606.14" in matches_by_rule["heavy_decimals_on_counts"]
    assert "Bền (0/7)" in matches_by_rule["ambiguous_robust_label"]
    assert "Bền (1/7)" in matches_by_rule["ambiguous_robust_label"]
    assert "Bền (2/7)" in matches_by_rule["ambiguous_robust_label"]
    assert "Không bền (6/7)" in matches_by_rule["ambiguous_robust_label"]

    assert out_file.exists()
    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["ok"] is False
    assert saved["warning_count"] == rep["warning_count"]


def test_lint_executive_passes_clean_memo_and_ignores_false_positives():
    clean_md = (
        "# Weekly Analyst Memo\n\n"
        "## Headline\n"
        "- `[SỐ LIỆU]` Tổng click Mobile đạt 43,501 click/ngày trên nền 1,011,719 PV/ngày, "
        "giảm 5.60% (`-1,606` click/ngày).\n"
        "- Đọc thêm (Stream) ổn định, CTR đạt 4.74%, Depth 2.63, tỷ số 5.78x, chênh lệch -2.93pp.\n"
        "- Không thiếu ngày dữ liệu nào trong kỳ; chưa có sơ đồ giao diện Mobile được xác minh.\n\n"
        "![Biểu đồ phân rã](charts/c0053_waterfall_contrib.png)\n\n"
        "```text\n"
        "foryou2 = true (c-0001) 43,500.57\n"
        "```\n\n"
        "## Phụ lục\n"
        "| Box | Độ bền |\n"
        "| --- | --- |\n"
        "| Tin liên quan (ALG) | Bền (giảm 7/7 ngày) |\n"
        "| Dành cho bạn - bot | Bền (giảm 6/7 ngày) |\n"
        "| Dành cho bạn - top (PC) | Chưa bền — bỏ Thứ 5 còn +13.65% (< 50% mức +28.25%) |\n"
        "| Hạng mục khác | Không bền (tăng 6/7 ngày) nhưng bỏ Thứ 5 hụt >50% biên độ |\n\n"
        "## 3. Câu hỏi cần người trả lời\n"
        "- `[CẦN XÁC NHẬN]` Ngày Thứ 5 có release hay bài nóng đẩy tăng đột biến (xem Phát hiện 2)?\n"
        "- Biên độ chênh lệch dưới 5.00% và 2.00% có nằm trong sai số tracking không?\n"
    )
    rep = lint_executive(clean_md, site_cfg=SITE_CFG)
    assert rep["ok"] is True, rep["warnings"]
    assert rep["warning_count"] == 0
    assert rep["warnings"] == []
    assert rep["summary_by_rule"] == {}


def test_lint_executive_missing_ctp_abs_column():
    bad_md = (
        "## Phụ lục\n"
        "| Box | View/ngày | Click/ngày | Click WoW | CTR (%) | CTP WoW | Độ bền |\n"
        "| --- | ---: | ---: | ---: | ---: | ---: | --- |\n"
        "| Đọc thêm (Stream) | 100,000 | 3,000 | -4.00% | 3.00% | -5.00% | Bền (giảm 6/7) |\n\n"
        "| **Box** | **Click/ngày** | **`CTP WoW (%)`** |\n"
        "| :--- | ---: | ---: |\n"
        "| Tin đọc nhiều | 1,200 | -8.00% |\n"
    )
    rep_bad = lint_executive(bad_md, site_cfg=SITE_CFG)
    assert rep_bad["ok"] is False
    assert rep_bad["summary_by_rule"] == {"missing_ctp_abs_column": 2}
    assert [w["match"] for w in rep_bad["warnings"]] == ["CTP WoW", "CTP WoW (%)"]

    good_md = (
        "## Phụ lục\n"
        "| Box | View/ngày | Click/ngày | Click WoW | CTR (%) | CTP (%) | CTP WoW | Độ bền |\n"
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |\n"
        "| Đọc thêm (Stream) | 100,000 | 3,000 | -4.00% | 3.00% | 12.50% | -5.00% | Bền (giảm 6/7) |\n\n"
        "| Box | Click/ngày | CTP | CTP WoW |\n"
        "| --- | ---: | ---: | ---: |\n"
        "| Tin đọc nhiều | 1,200 | 8.20% | -8.00% |\n\n"
        "| Box | View WoW | CTR (%) |\n"
        "| --- | ---: | ---: |\n"
        "| Dòng sự kiện | -2.00% | 1.50% |\n"
    )
    rep_good = lint_executive(good_md, site_cfg=SITE_CFG)
    assert rep_good["ok"] is True, rep_good["warnings"]
    assert rep_good["warnings"] == []


def test_lint_executive_dense_numbers_in_bullet():
    bad_md = (
        "## Bối cảnh nhanh\n"
        "- **Vị thế Detail:** Chiếm 32.97% click nội bộ Mobile (Box rec 32.47%, Box phụ 0.50%; "
        "Home 59.21%, Category 7.82%) và 25.50% PC (Box rec 25.14%, Box phụ 0.36%; Home 60.59%, "
        "Category 13.91%). Mobile gấp 1.85x PC (27,903 so với 15,073 click/ngày); PV nền tuần 2 "
        "đạt 1,392,953 PV/ngày (Mobile giảm 2.59%, PC tăng 0.07%).\n"
        "1. Đúng ngưỡng cảnh báo gồm 10, 20, 30, 40, 50, 60, 70 và 80 click/ngày.\n"
    )
    rep_bad = lint_executive(bad_md, site_cfg=SITE_CFG)
    assert rep_bad["ok"] is False
    assert rep_bad["summary_by_rule"] == {"dense_numbers_in_bullet": 2}
    assert rep_bad["warnings"][0]["match"].startswith("16 token số")
    assert rep_bad["warnings"][1]["match"].startswith("8 token số")

    good_md = (
        "## Phát hiện\n"
        "- Ngày 12/11 (Thứ 5, Tuần 2, xem Phát hiện 1, gắn P0 #1–#3 (*1)), box tăng 11.52% "
        "(+472 click/ngày) nhưng chưa bền (tăng 3/7 ngày, bỏ Thứ 5 đảo -4.14%); "
        "đạt 5,146 → 9,429 (+83.23%) dù PV giảm 9.97% (boxcate1–13 ổn định).\n"
        "1. Danh sách có số thứ tự nhưng chỉ gồm 10, 20, 30, 40, 50, 60 và 70 click/ngày.\n\n"
        "| Box | C1 | C2 | C3 | C4 | C5 | C6 | C7 | C8 | C9 |\n"
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |\n"
        "| Bảng nhiều số ngoài rule bullet | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 |\n"
    )
    rep_good = lint_executive(good_md, site_cfg=SITE_CFG)
    assert rep_good["ok"] is True, rep_good["warnings"]
    assert rep_good["warnings"] == []
