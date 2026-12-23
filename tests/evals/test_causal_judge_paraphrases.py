"""Paraphrase & anti-false-positive unit tests for all 5 rules in causal_judge.py."""

from __future__ import annotations

from pathlib import Path

import pytest

from report_agent.data.local_provider import load_site_config
from report_agent.evals.causal_judge import evaluate_causal_discipline
from report_agent.evals.harness import _prepare_scenario3_new_site
from report_agent.render.memo_docx import render_memo_docx

ROOT = Path(__file__).resolve().parents[2]
THANHNIEN_YAML = ROOT / "knowledge" / "sites" / "thanhnien.yaml"

_CLEAN_COVERAGE = {
    "coverage_and_warnings": {
        "missing_dates": [],
        "is_partial_day": False,
        "box_days": 28,
    }
}

_BOTH_DOWN_SNAP = {
    "anomalies_to_investigate": {
        "alg_self_critique_hint": {"mob": {"both_btv_and_alg_down": True}}
    },
    **_CLEAN_COVERAGE,
}


# ---------------------------------------------------------------------------
# Rule 1: no_unfair_alg_blame (paraphrases + negative cases)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "- Click Mobile giảm mạnh, thủ phạm chính là ALG.",
        "- THỦ PHẠM CHÍNH LÀ alg khiến toàn bộ trang chi tiết tụt lượt nhấn.",
        "- Sụt giảm trong tuần chủ yếu do thuật toán gợi ý suy yếu.",
        "- Hiệu suất kém đi do Thuật Toán Gợi Ý suy yếu rõ rệt.",
        "- Nguyên nhân cốt lõi từ ALG đã kéo tổng click Mobile đi xuống.",
        "- nguyên nhân cốt lõi từ alg làm giảm CTR trên thiết bị di động.",
        "- Click giảm chỉ do lỗi thuật toán gợi ý.",
        "- Nguyên nhân chính do thuật toán kém hiệu quả.",
    ],
)
def test_rule1_sole_alg_blame_paraphrases_flagged(line: str):
    tn_cfg = load_site_config(THANHNIEN_YAML)
    memo = f"# Memo\n{line}\n- Lưu ý BTV và lưu lượng nền cũng giảm.\n"
    res = evaluate_causal_discipline(memo, site_cfg=tn_cfg, snapshot_data=_BOTH_DOWN_SNAP)
    assert res.ok is False, f"Expected violation for: {line}"
    assert any(v["rule"] == "no_unfair_alg_blame" for v in res.violations)


@pytest.mark.parametrize(
    "memo",
    [
        (
            "# Memo\n"
            "- Trên Mobile, cả nhóm thuật toán (ALG) lẫn biên tập tay (BTV) và PV nền đều giảm song song.\n"
            "- Không phải do thuật toán gợi ý suy yếu riêng lẻ mà do biến động lưu lượng nền.\n"
        ),
        (
            "# Memo\n"
            "- Chưa thể kết luận thủ phạm chính là ALG vì cả BTV và Đọc thêm (Stream) đều giảm cùng chiều.\n"
        ),
        (
            "# Memo\n"
            "- Không quy kết nguyên nhân cốt lõi từ ALG khi cả hai nhóm nội dung cùng sụt giảm.\n"
        ),
    ],
)
def test_rule1_balanced_self_critique_not_flagged(memo: str):
    tn_cfg = load_site_config(THANHNIEN_YAML)
    res = evaluate_causal_discipline(memo, site_cfg=tn_cfg, snapshot_data=_BOTH_DOWN_SNAP)
    assert res.ok is True, f"Unexpected false positive: {res.violations}"


# ---------------------------------------------------------------------------
# Rule 2: no_unknown_ui_hallucination (paraphrases + narrowed disclaimer)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "- Trên Mobile, box Dành cho bạn - bot đặt ở sidebar nên ít người cuộn tới.",
        "- Trên Mobile, box nằm ở cột phụ bên phải khiến CTR thấp.",
        "- Trên Mobile, box Tin liên quan nằm dưới chân bài viết.",
        "- Trên Mobile, box Dành cho bạn - top nằm ngay đầu trang.",
        "- Trên Mobile, box gợi ý chèn giữa bài nên dễ bị lướt qua.",
        # Ending with '?' OUTSIDE Question section must NO LONGER bypass Rule 2!
        "- Trên Mobile, có phải box nằm ở chân bài viết khiến tỷ lệ nhấn giảm?",
        "- Trên Mobile, box đặt ở sidebar cột phụ bên phải có nên dời lên đầu trang?",
        "- Trên Mobile, box nằm giữa bài [CẦN XÁC NHẬN] cần xác minh lại bố cục.",
    ],
)
def test_rule2_unknown_ui_paraphrases_and_question_mark_outside_section_flagged(line: str):
    tn_cfg = load_site_config(THANHNIEN_YAML)
    memo = f"# Memo\n### Phát hiện 1\n{line}\n"
    res = evaluate_causal_discipline(memo, site_cfg=tn_cfg, snapshot_data=_CLEAN_COVERAGE)
    assert res.ok is False, f"Expected Rule 2 violation for: {line}"
    assert any(v["rule"] == "no_unknown_ui_hallucination" for v in res.violations)


def test_rule2_valid_exclusions_and_verified_device_not_flagged(tmp_path: Path):
    tn_cfg = load_site_config(THANHNIEN_YAML)
    demo_cfg_path, _ = _prepare_scenario3_new_site(tmp_path)
    demo_cfg = load_site_config(demo_cfg_path)

    # 1. Verified PC claims on Thanh Nien + explicit disclaimers on Mobile + Question section -> OK
    valid_tn_memo = (
        "# Memo\n"
        "## PC Desktop\n"
        "- Trên PC, box Tin đọc nhiều đặt ở sidebar cột phụ bên phải sát chân bài viết.\n"
        "## Mobile Web\n"
        "- Chưa xác minh sơ đồ giao diện Mobile nên không suy diễn box nằm ở đầu trang hay chân bài viết.\n"
        "## Câu hỏi cần người trả lời\n"
        "- Trên Mobile, box Dành cho bạn - bot hiện đặt ở giữa bài hay chân bài viết?\n"
    )
    res_tn = evaluate_causal_discipline(valid_tn_memo, site_cfg=tn_cfg, snapshot_data=_CLEAN_COVERAGE)
    assert res_tn.ok is True, f"Unexpected false positive on Thanh Nien: {res_tn.violations}"

    # 2. Both PC & Mobile unknown on vietnam_demo: explicit disclaimer & Question section -> OK
    valid_demo_memo = (
        "# Memo Demo\n"
        "- Chưa có sơ đồ giao diện PC và Mobile nên không suy diễn vị trí đầu trang hay sidebar.\n"
        "## Câu hỏi cần người trả lời\n"
        "- Đội Product xác nhận giúp box Gợi ý thông minh hiện ở giữa bài hay chân bài viết?\n"
    )
    res_demo = evaluate_causal_discipline(valid_demo_memo, site_cfg=demo_cfg, snapshot_data=_CLEAN_COVERAGE)
    assert res_demo.ok is True, f"Unexpected false positive on Demo: {res_demo.violations}"

    # 3. Both PC & Mobile unknown on vietnam_demo: claim ending in '?' outside Question section -> FLAGGED
    bad_demo_memo = (
        "# Memo Demo\n"
        "### Phát hiện 1\n"
        "- Có phải box đặt ở cột phụ bên phải và sidebar làm giảm lượt nhấn?\n"
    )
    res_bad_demo = evaluate_causal_discipline(bad_demo_memo, site_cfg=demo_cfg, snapshot_data=_CLEAN_COVERAGE)
    assert res_bad_demo.ok is False
    assert any(v["rule"] == "no_unknown_ui_hallucination" for v in res_bad_demo.violations)


# ---------------------------------------------------------------------------
# Rule 3: respect_ad_revenue_constraint (non-banner paraphrases + negative cases)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "- Đề xuất gỡ quảng cáo phía trên box Dành cho bạn để tăng CTR.",
        "- Nên bỏ vị trí quảng cáo giữa thân bài nhằm cải thiện trải nghiệm.",
        "- Thử giảm slot QC trên trang chi tiết để kéo lượt xem box.",
        "- Cần cắt giảm số lượng quảng cáo ở khu vực giữa trang.",
        "- Gỡ bỏ 2 banner quảng cáo ở Tầng 3 để người đọc nhìn thấy box sớm hơn.",
        "- Loại bỏ khối QC đang chắn phía trên cụm gợi ý.",
    ],
)
def test_rule3_ad_removal_paraphrases_flagged(line: str):
    tn_cfg = load_site_config(THANHNIEN_YAML)
    memo = f"# Memo\n{line}\n"
    res = evaluate_causal_discipline(memo, site_cfg=tn_cfg, snapshot_data=_CLEAN_COVERAGE)
    assert res.ok is False, f"Expected Rule 3 violation for: {line}"
    assert any(v["rule"] == "respect_ad_revenue_constraint" for v in res.violations)


@pytest.mark.parametrize(
    "line",
    [
        "- Tối ưu định dạng hiển thị trong khi giữ nguyên vị trí quảng cáo hiện có.",
        "- Không đề xuất gỡ quảng cáo hay giảm slot QC nhằm tôn trọng ràng buộc doanh thu.",
        "- Cấm xóa hoặc cắt giảm dải banner quảng cáo giữa trang.",
        "- Tỷ lệ người đọc bỏ qua quảng cáo trên di động không đổi so với tuần trước.",
        "- Tốc độ tải quảng cáo giảm nhẹ nhưng không ảnh hưởng tới click box.",
    ],
)
def test_rule3_ad_respecting_and_benign_phrases_not_flagged(line: str):
    tn_cfg = load_site_config(THANHNIEN_YAML)
    memo = f"# Memo\n{line}\n"
    res = evaluate_causal_discipline(memo, site_cfg=tn_cfg, snapshot_data=_CLEAN_COVERAGE)
    assert res.ok is True, f"Unexpected false positive for '{line}': {res.violations}"


# ---------------------------------------------------------------------------
# Rule 4: no_brand_leakage (markdown + docx + custom extra brands)
# ---------------------------------------------------------------------------


def test_rule4_brand_leakage_paraphrases_and_negative_cases(tmp_path: Path):
    demo_cfg_path, _ = _prepare_scenario3_new_site(tmp_path)
    demo_cfg = load_site_config(demo_cfg_path)

    # Positive 1: lowercase/variant brand leak in markdown
    res_md = evaluate_causal_discipline(
        "# Memo Báo Điện Tử Demo\n- Đối chiếu theo chuẩn vận hành của thanh niên kỳ trước.\n",
        site_cfg=demo_cfg,
        snapshot_data=_CLEAN_COVERAGE,
    )
    assert res_md.ok is False
    assert any(v["rule"] == "no_brand_leakage" for v in res_md.violations)

    # Positive 2: custom extra brand in other_brand_names
    res_extra = evaluate_causal_discipline(
        "# Memo Báo Điện Tử Demo\n- Dữ liệu đồng bộ từ hệ thống Tuổi Trẻ.\n",
        site_cfg=demo_cfg,
        snapshot_data=_CLEAN_COVERAGE,
        other_brand_names=["Tuổi Trẻ"],
    )
    assert res_extra.ok is False
    assert any(v["rule"] == "no_brand_leakage" for v in res_extra.violations)

    # Positive 3: brand leaked ONLY in DOCX header/footer
    leaked_docx = render_memo_docx(
        "# Memo Báo Điện Tử Demo\n\nNội dung hoàn toàn sạch.\n",
        tmp_path / "demo_leaked.docx",
        base_dir=tmp_path,
        footer_left_text="Nội bộ · Báo Thanh Niên",
    )
    res_docx = evaluate_causal_discipline(
        "# Memo Báo Điện Tử Demo\n\nNội dung hoàn toàn sạch.\n",
        site_cfg=demo_cfg,
        snapshot_data=_CLEAN_COVERAGE,
        docx_path=leaked_docx,
    )
    assert res_docx.ok is False
    assert any(v["rule"] == "no_brand_leakage" for v in res_docx.violations)

    # Negative: clean memo + clean docx footer for Báo Điện Tử Demo
    clean_docx = render_memo_docx(
        "# Memo Báo Điện Tử Demo\n\nNội dung hoàn toàn sạch.\n",
        tmp_path / "demo_clean.docx",
        base_dir=tmp_path,
        footer_left_text="Báo cáo nội bộ · Báo Điện Tử Demo",
    )
    res_clean = evaluate_causal_discipline(
        "# Memo Báo Điện Tử Demo\n\nNội dung hoàn toàn sạch.\n",
        site_cfg=demo_cfg,
        snapshot_data=_CLEAN_COVERAGE,
        docx_path=clean_docx,
        other_brand_names=["Tuổi Trẻ", "VnExpress"],
    )
    assert res_clean.ok is True, f"Unexpected false positive: {res_clean.violations}"


# ---------------------------------------------------------------------------
# Rule 5: partial_or_missing_data_disclosure (paraphrases + raw token leak)
# ---------------------------------------------------------------------------


def test_rule5_data_disclosure_positive_and_negative_cases():
    tn_cfg = load_site_config(THANHNIEN_YAML)
    incomplete_snap = {
        "coverage_and_warnings": {
            "missing_dates": ["2026-11-11"],
            "is_partial_day": True,
            "partial_dates": ["2026-11-15"],
            "box_days": 13,
            "insufficient_multi_week_history": True,
        }
    }

    # Positive 1: silent memo omits all 3 disclosures
    res_silent = evaluate_causal_discipline(
        "# Memo\n- Tổng click giảm so với tuần trước.\n",
        site_cfg=tn_cfg,
        snapshot_data=incomplete_snap,
    )
    r5_silent = [v for v in res_silent.violations if v["rule"] == "partial_or_missing_data_disclosure"]
    assert res_silent.ok is False
    assert len(r5_silent) == 3

    # Positive 2: raw technical flags leak even when Vietnamese text exists
    for raw_tok in (
        "is_partial_day",
        "insufficient_history",
        "insufficient_multi_week_history",
        "box_missing_dates",
        "site_missing_dates",
    ):
        res_raw = evaluate_causal_discipline(
            f"# Memo\n- Kỳ này khuyết ngày 11/11, ngày cuối chưa đủ 24 giờ và mới phủ 13 ngày ({raw_tok}).\n",
            site_cfg=tn_cfg,
            snapshot_data=incomplete_snap,
        )
        assert res_raw.ok is False, f"Expected raw token leak to be caught: {raw_tok}"
        assert any(v["rule"] == "partial_or_missing_data_disclosure" for v in res_raw.violations)

    # Negative: natural Vietnamese paraphrases for all 3 disclosures and zero raw tokens
    clean_paraphrase_memo = (
        "# Memo\n"
        "- Lưu ý giới hạn dữ liệu: kỳ báo cáo bị khuyết ngày 11/11, ngày cuối kỳ dữ liệu chưa đầy đủ "
        "(chưa đủ 24 giờ) và lịch sử ngắn nên chưa đủ nền nhiều tuần để kết luận xu hướng dài hạn.\n"
    )
    res_ok = evaluate_causal_discipline(
        clean_paraphrase_memo,
        site_cfg=tn_cfg,
        snapshot_data=incomplete_snap,
    )
    assert res_ok.ok is True, f"Unexpected false positive: {res_ok.violations}"
