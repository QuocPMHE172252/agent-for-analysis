"""Wave 4 multi-site & zero-leakage test suite (100% offline/mock in tmp_path)."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import matplotlib.figure
import numpy as np
import pandas as pd
from docx import Document
from PIL import Image
from pptx import Presentation
import yaml

from report_agent.agents.analyst import LLM_TARGET_SECTIONS, slice_context_for_section
from report_agent.agents.qa_validator import validate_slide_draft
from report_agent.agents.template_fallback import build_fallback_section
from report_agent.analytics.engine import run_analytics
from report_agent.charts.generator import generate_fig4_btv_vs_alg, generate_fig5_divergence
from report_agent.data.local_provider import (
    BoxRegistryClassifier,
    LocalDataProvider,
    load_site_config,
    load_slide_spec,
)
from report_agent.llm.client import GeminiClient
from report_agent.orchestrator import PipelineOptions, run_pipeline
from report_agent.schemas import (
    BtvVsAlgRow,
    StructuredClaim,
    StructuredSlideDraft,
)

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from scaffold_site_yaml import main as scaffold_main  # noqa: E402


FORBIDDEN_THANHNIEN_STRINGS: tuple[str, ...] = (
    "Thanh Niên",
    "thanhnien",
    "tn_detail",
    "tn_home",
    "tn_cate",
    "boxcate",
    "dongsukien",
    "foryou1",
    "foryou2",
    "cothebanquantam",
    "tindocnhieu",
    "5 tầng",
    "5 Tầng",
    "3 banner QC",
    "Σ 7 box",
    "7 ảnh",
)

CASE_INSENSITIVE_FORBIDDEN: tuple[str, ...] = (
    "thanh niên",
    "thanhnien",
    "tn_detail",
    "tn_home",
    "tn_cate",
    "boxcate",
    "dongsukien",
    "foryou1",
    "foryou2",
    "cothebanquantam",
    "tindocnhieu",
)

# 11 rec boxes + 2 other_detail boxes = 13 detail boxes total under prefix `sn_article_`
_REC_BOXES: tuple[tuple[str, str, str], ...] = (
    ("sn_article_rec1", "Tin liên quan Thủ công", "Liên quan (BTV)"),
    ("sn_article_rec2", "Tin liên quan Thuật toán", "Liên quan (ALG)"),
    ("sn_article_rec3", "Đọc tiếp cuối bài", "Đọc tiếp"),
    ("sn_article_rec4", "Gợi ý đọc thêm", "Gợi ý thêm"),
    ("sn_article_rec5", "Đề xuất theo chủ đề", "Theo chủ đề"),
    ("sn_article_rec6", "Tin cùng chuyên mục", "Cùng chuyên mục"),
    ("sn_article_rec7", "Tin tiêu điểm trong ngày", "Tiêu điểm"),
    ("sn_article_rec8", "Có thể bạn quan tâm", "Quan tâm"),
    ("sn_article_rec9", "Tin xem nhiều 24h", "Xem nhiều 24h"),
    ("sn_article_rec10", "Gợi ý cá nhân hóa", "Cá nhân hóa"),
    ("sn_article_rec11", "Khám phá bài mở rộng", "Khám phá"),
)

_AUX_BOXES: tuple[tuple[str, str, str], ...] = (
    ("sn_article_event_strip", "Chuỗi sự kiện nổi bật", "Sự kiện"),
    ("sn_article_cate_strip", "Cụm chuyên mục phụ", "Chuyên mục phụ"),
)


def _excel_serial(d: pd.Timestamp) -> int:
    return int((d - pd.Timestamp("1899-12-30")).days)


def _build_sample_news_dataset(
    data_dir: Path,
    *,
    include_cross_device_noise: bool = False,
    pc_only_rec1_rec2: bool = False,
) -> Path:
    """Create a 14-day Mon-Sun synthetic Metabase export pair for domain sample.vn."""
    data_dir.mkdir(parents=True, exist_ok=True)
    dates = pd.date_range("2026-11-02", periods=14, freq="D")

    web_rows: list[dict[str, Any]] = []
    box_rows: list[dict[str, Any]] = []

    for idx, dt in enumerate(dates):
        serial = _excel_serial(dt)
        ts = dt.strftime("%Y-%m-%d 00:00:00")
        is_w2 = idx >= 7

        # Website overview rows: pc, mob, others (keep others tiny so no spurious warning dominates)
        pc_pv = int(1_150_000 * (1.045 if is_w2 else 1.0))
        pc_user = int(420_000 * (1.040 if is_w2 else 1.0))
        mob_pv = int(1_850_000 * (0.975 if is_w2 else 1.0))
        mob_user = int(760_000 * (0.980 if is_w2 else 1.0))
        oth_pv = 45_000
        oth_user = 22_000

        for dev, pv, usr, dur in (
            ("pc", pc_pv, pc_user, 195.0),
            ("mob", mob_pv, mob_user, 145.0),
            ("others", oth_pv, oth_user, 75.0),
        ):
            web_rows.append(
                {
                    "Date": serial,
                    "Domain": "sample.vn",
                    "Type": dev,
                    "Total User": usr,
                    "Pageview": pv,
                    "Duration": dur,
                    "Timestamp": ts,
                }
            )

        # Box overview rows on pc & mob
        for dev in ("pc", "mob"):
            # Chart 3 home + category boxes
            for non_det_box, v_base, c_base in (
                ("sn_home_top", 220_000, 12_000),
                ("sn_cate_top", 140_000, 7_500),
            ):
                v = v_base if dev == "mob" else int(v_base * 0.75)
                c = c_base if dev == "mob" else int(c_base * 0.75)
                uv = int(v * 0.80)
                uc = int(c * 0.82)
                box_rows.append(
                    {
                        "Date": serial,
                        "Domain": "sample.vn",
                        "Box Name": non_det_box,
                        "Type": dev,
                        "Total View": v,
                        "Total User View": uv,
                        "Total Click": c,
                        "Total User Click": uc,
                        "Exit View Rate": 0.22,
                        "Click Depth Avg": 2.4,
                        "Timestamp": ts,
                    }
                )

            all_boxes = list(_REC_BOXES) + list(_AUX_BOXES)
            for b_i, (b_name, _, _) in enumerate(all_boxes):
                if pc_only_rec1_rec2 and dev == "mob" and b_name in {"sn_article_rec1", "sn_article_rec2"}:
                    continue

                base_view = 42_000 - b_i * 1_600
                if dev == "mob":
                    base_view = int(base_view * 1.15)

                # Distinct W1 vs W2 deltas so positive/negative movers, waste_view & single-day outlier fire
                if b_name in {"sn_article_rec1", "sn_article_rec3"}:
                    mult = 1.24 if is_w2 else 1.0
                    ctr_rate = 0.031 if dev == "pc" else 0.028
                elif b_name in {"sn_article_rec2", "sn_article_rec5"}:
                    mult = 0.82 if is_w2 else 1.0
                    ctr_rate = 0.022 if dev == "pc" else 0.020
                elif b_name == "sn_article_rec4":
                    # Single-day W2 spike on Wednesday (idx == 9) to exercise robust=False / outlier
                    mult = 2.65 if (dev == "mob" and idx == 9) else (1.01 if is_w2 else 1.0)
                    ctr_rate = 0.026
                elif b_name == "sn_article_rec11":
                    # High view share, low CTR/CTP to trigger waste_view finding
                    base_view = 95_000 if dev == "mob" else 70_000
                    mult = 1.04 if is_w2 else 1.0
                    ctr_rate = 0.0025
                elif b_name in {"sn_article_event_strip", "sn_article_cate_strip"}:
                    base_view = 16_000 if dev == "mob" else 13_000
                    mult = 1.03 if is_w2 else 1.0
                    ctr_rate = 0.014
                else:
                    mult = 1.05 if (is_w2 and b_i % 2 == 0) else (0.96 if is_w2 else 1.0)
                    ctr_rate = 0.018 + 0.001 * (b_i % 4)

                v = int(base_view * (1.02 if (is_w2 and b_name == "sn_article_rec11") else 1.0))
                c = max(120, int(v * ctr_rate * mult))
                uv = int(v * 0.82)
                uc = max(80, min(uv - 1, int(uv * min(0.22, ctr_rate * 4.5 * mult))))
                box_rows.append(
                    {
                        "Date": serial,
                        "Domain": "sample.vn",
                        "Box Name": b_name,
                        "Type": dev,
                        "Total View": v,
                        "Total User View": uv,
                        "Total Click": c,
                        "Total User Click": uc,
                        "Exit View Rate": 0.18 + 0.01 * (b_i % 5),
                        "Click Depth Avg": 2.1 + 0.15 * (b_i % 4),
                        "Timestamp": ts,
                    }
                )

            if include_cross_device_noise and dev == "mob":
                box_rows.append(
                    {
                        "Date": serial,
                        "Domain": "sample.vn",
                        "Box Name": "sn_article_rec1_pc",
                        "Type": "mob",
                        "Total View": 25,
                        "Total User View": 20,
                        "Total Click": 1,
                        "Total User Click": 1,
                        "Exit View Rate": 0.20,
                        "Click Depth Avg": 1.5,
                        "Timestamp": ts,
                    }
                )

    web_df = pd.DataFrame(web_rows)
    box_df = pd.DataFrame(box_rows)
    with pd.ExcelWriter(data_dir / "sample_website_overview.xlsx", engine="openpyxl") as writer:
        web_df.to_excel(writer, sheet_name="Query result", index=False)
    with pd.ExcelWriter(data_dir / "sample_box_overview.xlsx", engine="openpyxl") as writer:
        box_df.to_excel(writer, sheet_name="Query result", index=False)
    return data_dir


def _build_sample_news_yaml(
    out_path: Path,
    *,
    with_single_device_btv_alg: bool = False,
) -> Path:
    """Create a clean multi-site YAML config for sample_news with zero Thanh Nien tokens."""
    boxes: list[dict[str, Any]] = []
    for order, (b_name, disp, short) in enumerate(_REC_BOXES, start=1):
        role = None
        mob_pats = [f"^{b_name}$"]
        if with_single_device_btv_alg and b_name == "sn_article_rec1":
            role = "related_btv"
            mob_pats = []
        elif with_single_device_btv_alg and b_name == "sn_article_rec2":
            role = "related_alg"
            mob_pats = []

        boxes.append(
            {
                "box_id": b_name,
                "display_name": disp,
                "short_name": short,
                "pc_patterns": [f"^{b_name}$"],
                "mob_patterns": mob_pats,
                "role": role,
                "source_type": "btv" if b_name == "sn_article_rec1" else "alg",
                "group": "rec",
                "table_bucket": b_name,
                "chart3_group": "Gợi ý bài viết",
                "exit_semantics": "normal",
                "display_order_pc": order,
                "display_order_mob": order,
            }
        )

    for aux_offset, (b_name, disp, short) in enumerate(_AUX_BOXES, start=len(_REC_BOXES) + 1):
        boxes.append(
            {
                "box_id": b_name,
                "display_name": disp,
                "short_name": short,
                "pc_patterns": [f"^{b_name}$"],
                "mob_patterns": [f"^{b_name}$"],
                "role": None,
                "source_type": "category_strip" if "cate" in b_name else "editorial_event",
                "group": "other_detail",
                "table_bucket": b_name,
                "chart3_group": "Khối phụ bài viết",
                "exit_semantics": "normal",
                "display_order_pc": aux_offset,
                "display_order_mob": aux_offset,
            }
        )

    payload: dict[str, Any] = {
        "metadata": {
            "site_id": "sample_news",
            "site_display_name": "Báo Mẫu VN",
            "domain_values": ["sample.vn"],
            "detail_prefix_label": "sn_article_*",
            "layout_version": "pc_unknown_mob_unknown",
            "valid_from": "2026-01-01",
            "valid_to": None,
        },
        "devices": {
            "pc": "Máy tính (Desktop)",
            "mob": "Điện thoại (Web)",
        },
        "registry": {
            "cross_device_policy": "separate",
            "cross_device_table_min_view_share_pct": 0.5,
            "boxes": boxes,
            "cross_device_known": {
                "table_bucket": "cross_device_known",
                "chart3_group": "Gợi ý bài viết",
                "pc_patterns": [],
                "mob_patterns": [],
            },
            "special_unmapped_detail": [],
            "chart3_prefixes": {
                "home_pattern": "^sn_home_.*$",
                "category_pattern": "^sn_cate_.*$",
                "detail_pattern": "^sn_article_.*$",
                "detail_aux_fallback_pattern": "^sn_article_.*(event|cate)_strip$",
                "labels": {
                    "home": "Trang chủ",
                    "detail_rec": "Gợi ý bài viết",
                    "category": "Chuyên mục",
                    "detail_aux": "Khối phụ bài viết",
                    "other_site": "Khác",
                },
            },
        },
        "ui_layout": {
            "pc": {
                "status": "unknown",
                "source_doc": None,
                "tiers": [],
                "ad_band": None,
                "funnel_pairs": [],
                "conditional_notes": [],
                "allow_layout_claims": False,
                "allow_funnel_claims": False,
                "allow_ad_band_claims": False,
                "notes": "Chưa có sơ đồ UI trang chi tiết Desktop; chỉ kết luận từ số liệu thực đo.",
            },
            "mob": {
                "status": "unknown",
                "allow_layout_claims": False,
                "allow_funnel_claims": False,
                "allow_ad_band_claims": False,
                "notes": "Chưa có sơ đồ UI trang chi tiết Điện thoại; chỉ kết luận từ số liệu thực đo.",
            },
        },
        "thresholds": {
            "ctr_good": 2.0,
            "ctp_good": 10.0,
            "near_threshold_margin_pct": 3.0,
            "min_clicks_for_depth": 30,
            "exposure_matched_max_diff_pct": 10.0,
            "baseline_flat_threshold_pct": 1.5,
            "growth_ratio_min_abs_pv_wow_pct": 1.0,
            "mover_min_abs_contrib_pp": 0.5,
            "waste_view_min_share_pct": 5.0,
            "waste_view_max_efficiency": 0.25,
            "material_wow_pct": 5.0,
            "min_volume_for_wow": {
                "pc": {"min_click_per_day": 50, "min_click_w1": 350, "caution_click_per_day": 150},
                "mob": {"min_click_per_day": 50, "min_click_w1": 350, "caution_click_per_day": 150},
            },
            "quality_gate_limits": {
                "unmapped_view_fail": 3.0,
                "unmapped_view_warn": 0.5,
                "unmapped_click_fail": 2.0,
                "cross_device_view_warn": 5.0,
                "cross_device_click_warn": 3.0,
                "other_site_click_warn": 2.0,
                "others_user_share_warn_pct": 30.0,
                "others_duration_warn_sec": 30.0,
                "nan_click_view_fail": 1000,
                "nan_click_low_ctr_view_fail": 10000,
                "nan_click_low_ctr_patterns": [],
                "last_day_drop_warn": 0.50,
                "row_inequality_tolerance_pct": 0.0,
            },
        },
        "rating_overrides": [],
        "lever_rules": [
            {
                "lever_id": "generic_negative_mover_review",
                "finding_types": ["mover_contrib", "detail_vs_baseline"],
                "device_scope": "both",
                "mover_directions": ["negative"],
                "title": "Rà soát các box suy giảm đóng góp lớn",
                "action": "Đối chiếu nhật ký thuật toán và tỷ lệ hiển thị của các box giảm sâu.",
                "constraints": ["Chỉ kết luận trên dữ liệu thực đo [DATA]."],
                "evidence_tag": "[DATA]",
            },
            {
                "lever_id": "generic_waste_view_review",
                "finding_types": ["waste_view"],
                "device_scope": "both",
                "title": "Tối ưu nhóm box tỷ trọng View cao nhưng hiệu suất thấp",
                "action": "Tinh gọn các cụm box có hiệu suất chuyển đổi thấp để ưu tiên không gian cho box chủ lực.",
                "constraints": ["Theo dõi song song tổng click trang chi tiết."],
                "evidence_tag": "[DATA]",
            },
            {
                "lever_id": "generic_spike_day_check",
                "finding_types": ["mover_single_day_dominated", "box_weekday_outlier"],
                "device_scope": "both",
                "title": "Kiểm định nhiễu ngày đột biến trước khi điều chỉnh",
                "action": "Tách riêng ngày đột biến theo cặp cùng-thứ và kiểm tra leave-one-pair-out WoW.",
                "constraints": ["Không dùng từ khẳng định mạnh khi robust=False."],
                "evidence_tag": "[DATA]",
            },
        ],
        "forbidden_claim_patterns": [
            {
                "id": "no_user_pct_on_box",
                "pattern": r"(%\s*người dùng|tỷ lệ người dùng độc nhất|người dùng độc nhất)",
                "scope": "all",
                "reason": "User View/Click là user-box-days, không phải unique user 14 ngày.",
            },
            {
                "id": "no_item_level_dedup_as_data",
                "pattern": r"(trùng bài|lặp bài|cùng sự kiện|trùng nội dung|tin tức trùng)",
                "scope": "data_claim",
                "reason": "Export cấp box không có ID bài viết.",
            },
            {
                "id": "no_strength_words_unrobust",
                "pattern": r"\b(tăng mạnh|giảm mạnh|duy nhất|vững|áp đảo)\b",
                "scope": "unrobust_claim",
                "reason": "Cấm từ khẳng định mạnh khi robust=False.",
            },
            {
                "id": "no_unknown_ui_claims",
                "pattern": r"(dải\s*\d*\s*banner|banner\s*QC|tầng\s*\d+|giữa thân bài|dưới bình luận|funnel drop)",
                "scope": "mob_claim",
                "reason": "UI ở trạng thái unknown; cấm nhận định vị trí giao diện.",
            },
        ],
        "qa_whitelist_patterns": [],
        "footnotes": {},
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return out_path


def _prepare_tmp_knowledge(tmp_path: Path, sample_yaml: Path) -> Path:
    k_dir = tmp_path / "knowledge"
    sites_dir = k_dir / "sites"
    sites_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "knowledge" / "slide_spec.yaml", k_dir / "slide_spec.yaml")
    shutil.copy2(ROOT / "knowledge" / "metric_dictionary.yaml", k_dir / "metric_dictionary.yaml")
    shutil.copy2(sample_yaml, sites_dir / "sample_news.yaml")
    return k_dir


def _collect_docx_text(docx_path: Path) -> str:
    doc = Document(str(docx_path))
    parts: list[str] = [p.text for p in doc.paragraphs if p.text]
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                if cell.text:
                    parts.append(cell.text)
    for sec in doc.sections:
        for p in sec.header.paragraphs:
            if p.text:
                parts.append(p.text)
        for p in sec.footer.paragraphs:
            if p.text:
                parts.append(p.text)
    return "\n".join(parts)


def _collect_pptx_text(pptx_path: Path) -> str:
    prs = Presentation(str(pptx_path))
    parts: list[str] = []
    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text_frame.text:
                parts.append(shape.text_frame.text)
            if shape.has_table:
                for row in shape.table.rows:
                    for cell in row.cells:
                        if cell.text_frame.text:
                            parts.append(cell.text_frame.text)
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            nt = slide.notes_slide.notes_text_frame.text
            if nt:
                parts.append(nt)
    return "\n".join(parts)


def test_template_yaml_and_scaffold_onboarding(tmp_path: Path):
    """Test 1: _template.yaml loads cleanly & scaffold_site_yaml produces 0%-unmapped config."""
    tpl_cfg = load_site_config(ROOT / "knowledge" / "sites" / "_template.yaml")
    assert tpl_cfg.metadata.site_id == "example_site"
    BoxRegistryClassifier(tpl_cfg)

    data_dir = _build_sample_news_dataset(tmp_path / "data_scaffold", include_cross_device_noise=True)
    yaml_out = tmp_path / "sample_news_scaffold.yaml"

    rc = scaffold_main(
        [
            "--site",
            "sample_news",
            "--display-name",
            "Báo Mẫu VN",
            "--data-dir",
            str(data_dir),
            "--out",
            str(yaml_out),
        ]
    )
    assert rc == 0
    assert yaml_out.exists()

    cfg = load_site_config(yaml_out)
    assert cfg.metadata.site_id == "sample_news"
    assert cfg.metadata.domain_values == ["sample.vn"]
    assert cfg.registry.chart3_prefixes.detail_pattern == "^sn_article_.*$"
    assert cfg.ui_layout.pc.status == "unknown"
    assert cfg.ui_layout.mob.status == "unknown"

    dataset = LocalDataProvider(cfg, data_dir=data_dir).load(latest=True)
    unmapped = dataset.box_df[dataset.box_df["table_bucket"] == "unmapped_detail"]
    assert float(unmapped["Total View"].sum()) == 0.0
    assert float(unmapped["Total Click"].sum()) == 0.0


def test_full_e2e_multi_site_sample_news(tmp_path: Path, monkeypatch):
    """Test 2: Full E2E on 13-box sample_news (Word Landscape 13 rows, PPTX 10/13, 5 PNGs, empty CSV & mock Gemini)."""
    data_dir = _build_sample_news_dataset(tmp_path / "data_e2e", include_cross_device_noise=False)
    sample_yaml = _build_sample_news_yaml(tmp_path / "sample_news.yaml")
    k_dir = _prepare_tmp_knowledge(tmp_path, sample_yaml)

    # Part A: offline deterministic --no-llm --verify-strict
    res_fb = run_pipeline(
        PipelineOptions(
            site_id="sample_news",
            data_dir=data_dir,
            knowledge_dir=k_dir,
            out_dir=tmp_path / "out_fb",
            latest=True,
            no_llm=True,
            verify_strict=True,
            output_format="both",
            dataset_tag="SYNTHETIC",
        )
    )
    assert res_fb.docx_path is not None and res_fb.docx_path.exists()
    assert res_fb.pptx_path is not None and res_fb.pptx_path.exists()
    assert res_fb.bundle is not None
    assert res_fb.bundle.btv_vs_alg == []

    # 1. Word Landscape must show ALL 13 boxes (1 header + 13 data rows = 14 rows) & generic 4.1 heading
    doc = Document(str(res_fb.docx_path))
    assert len(doc.tables) == 3
    assert len(doc.tables[0].rows) == 14
    assert len(doc.tables[1].rows) == 14
    docx_txt = _collect_docx_text(res_fb.docx_path)
    assert "4.1 So sánh Nhóm Box Gợi ý Chủ lực: Tuần 1 vs Tuần 2" in docx_txt
    assert "Hiển thị 10/13 box" not in docx_txt
    assert "10/13 box" not in docx_txt

    # 2. PowerPoint: 14 slides; Slide 9 PC KPI table capped at 10 rows (11 incl header) + "10/13 box" note
    prs = Presentation(str(res_fb.pptx_path))
    assert len(prs.slides) == 14
    slide_pc = prs.slides[8]
    tbl_shape = next(s for s in slide_pc.shapes if s.has_table)
    assert len(tbl_shape.table.rows) == 11
    slide_pc_txt = "\n".join(s.text_frame.text for s in slide_pc.shapes if s.has_text_frame)
    assert "10/13 box" in slide_pc_txt

    # 3. 5 PNG charts @ 200 DPI + Fig 4 top_rec_fallback + Fig 5 custom device labels (HC-09)
    assert res_fb.charts_result is not None
    assert len(res_fb.charts_result.artifacts) == 5
    for art in res_fb.charts_result.artifacts.values():
        assert art.path.exists()
        with Image.open(art.path) as im:
            dpi_x, _ = im.info.get("dpi", (0, 0))
            assert round(dpi_x) >= 200
    assert res_fb.charts_result.artifacts["fig4_btv_vs_alg"].metadata["mode"] == "top_rec_fallback"

    captured_legends: list[list[str]] = []
    orig_fig_legend = matplotlib.figure.Figure.legend

    def _spy_legend(self, *args, **kwargs):
        if len(args) >= 2 and isinstance(args[1], (list, tuple)):
            captured_legends.append([str(x) for x in args[1]])
        return orig_fig_legend(self, *args, **kwargs)

    monkeypatch.setattr(matplotlib.figure.Figure, "legend", _spy_legend)
    generate_fig5_divergence(res_fb.bundle, res_fb.site_config, tmp_path / "fig5_spy.png")
    assert any(
        "Máy tính (Desktop)" in lbls and "Điện thoại (Web)" in lbls
        for lbls in captured_legends
    )

    # 4. btv_vs_alg.csv empty with all 15 headers from BtvVsAlgRow.model_fields
    ba_csv = res_fb.run_dir / "audit" / "tables" / "btv_vs_alg.csv"
    df_ba = pd.read_csv(ba_csv)
    assert len(df_ba) == 0
    assert list(df_ba.columns) == list(BtvVsAlgRow.model_fields.keys())
    assert len(df_ba.columns) == 15

    # Part B: Mocked Gemini SDK producing valid JSON for all 12 sections
    fallback_drafts = {
        (sid, sec): build_fallback_section(sid, sec, res_fb.bundle, res_fb.site_config, res_fb.deck_spec)
        for sid, sec in LLM_TARGET_SECTIONS
    }

    class _FakeModels:
        def generate_content(self, *, model, contents, config):
            for (sid, sec), draft in fallback_drafts.items():
                if f"slide_id={sid!r}, section_key={sec!r}" in contents:
                    return SimpleNamespace(text=draft.model_dump_json())
            raise AssertionError(f"Unexpected LLM target prompt: {contents[:160]}")

    mock_client = GeminiClient(
        api_key="dummy-key",
        model_id="gemini-2.5-flash-mock",
        load_env=False,
        sdk_client=SimpleNamespace(models=_FakeModels()),
    )
    res_llm = run_pipeline(
        PipelineOptions(
            site_id="sample_news",
            data_dir=data_dir,
            knowledge_dir=k_dir,
            out_dir=tmp_path / "out_llm",
            latest=True,
            no_llm=False,
            verify_strict=True,
            output_format="both",
            dataset_tag="SYNTHETIC",
        ),
        llm_client=mock_client,
    )
    assert res_llm.narrative_result is not None
    assert res_llm.narrative_result.narrative_source == "gemini"
    assert res_llm.narrative_result.llm_sections_succeeded == len(LLM_TARGET_SECTIONS)
    trace_path = res_llm.run_dir / "audit" / "llm_trace.json"
    assert trace_path.exists()
    traces = json.loads(trace_path.read_text(encoding="utf-8"))
    assert len(traces) == len(LLM_TARGET_SECTIONS)
    assert all(t.get("qa_passed") is True for t in traces)


def test_zero_thanhnien_leakage_on_sample_news(tmp_path: Path):
    """Test 3: Zero Thanh Nien terminology leakage across Word, PPTX, facts, findings, charts & 12 prompts."""
    data_dir = _build_sample_news_dataset(tmp_path / "data_leak", include_cross_device_noise=False)
    sample_yaml = _build_sample_news_yaml(tmp_path / "sample_news.yaml")
    k_dir = _prepare_tmp_knowledge(tmp_path, sample_yaml)

    res = run_pipeline(
        PipelineOptions(
            site_id="sample_news",
            data_dir=data_dir,
            knowledge_dir=k_dir,
            out_dir=tmp_path / "out_leak",
            latest=True,
            no_llm=True,
            verify_strict=True,
            output_format="both",
            dataset_tag="SYNTHETIC",
        )
    )
    assert res.docx_path is not None and res.pptx_path is not None and res.bundle is not None
    assert res.charts_result is not None and res.site_config is not None and res.deck_spec is not None

    prompts_dump_parts: list[str] = []
    for sid, sec in LLM_TARGET_SECTIONS:
        sys_inst, usr_prompt = slice_context_for_section(
            sid,
            sec,
            res.bundle,
            res.site_config,
            res.deck_spec,
        )
        prompts_dump_parts.append(f"[{sid}/{sec} SYS]\n{sys_inst}\n[{sid}/{sec} USR]\n{usr_prompt}")

    fig5_meta = res.charts_result.artifacts["fig5_divergence"].metadata
    fig_titles = "\n".join(art.title for art in res.charts_result.artifacts.values())

    surfaces: dict[str, str] = {
        "report.docx": _collect_docx_text(res.docx_path),
        "report.pptx": _collect_pptx_text(res.pptx_path),
        "audit/facts.json": (res.run_dir / "audit" / "facts.json").read_text(encoding="utf-8"),
        "audit/findings.json": (res.run_dir / "audit" / "findings.json").read_text(encoding="utf-8"),
        "fig5_footnote_and_titles": f"{fig5_meta.get('footnote', '')}\n{fig_titles}",
        "llm_12_prompts": "\n\n".join(prompts_dump_parts),
    }

    tmp_str_win = str(tmp_path)
    tmp_str_posix = tmp_path.as_posix()

    leaks: list[str] = []
    for surf_name, raw_text in surfaces.items():
        text = raw_text.replace(tmp_str_win, "<TMP_PATH>").replace(tmp_str_posix, "<TMP_PATH>")
        for token in FORBIDDEN_THANHNIEN_STRINGS:
            if token in text:
                pos = text.find(token)
                snippet = text[max(0, pos - 40) : pos + len(token) + 40]
                leaks.append(f"{surf_name} contains exact {token!r}: ...{snippet!r}...")
        lower_txt = text.lower()
        for ci_token in CASE_INSENSITIVE_FORBIDDEN:
            if ci_token in lower_txt:
                pos = lower_txt.find(ci_token)
                snippet = text[max(0, pos - 40) : pos + len(ci_token) + 40]
                leaks.append(f"{surf_name} contains (case-insensitive) {ci_token!r}: ...{snippet!r}...")

    assert not leaks, "Thanh Nien terminology leaked into sample_news artifacts:\n" + "\n".join(leaks)


def test_btv_vs_alg_single_device_and_pc_unknown_qa_guards(tmp_path: Path):
    """Test 4: 1-device (pc-only) btv_vs_alg mode & QA Gate #2 blocks for pc.status == 'unknown'."""
    data_dir = _build_sample_news_dataset(
        tmp_path / "data_single",
        include_cross_device_noise=False,
        pc_only_rec1_rec2=True,
    )
    yaml_path = _build_sample_news_yaml(
        tmp_path / "sample_news_single.yaml",
        with_single_device_btv_alg=True,
    )
    site_cfg = load_site_config(yaml_path)
    deck_spec = load_slide_spec(ROOT / "knowledge" / "slide_spec.yaml")

    dataset = LocalDataProvider(site_cfg, data_dir=data_dir).load(latest=True)
    bundle = run_analytics(dataset, site_cfg)

    assert len(bundle.btv_vs_alg) == 1
    assert bundle.btv_vs_alg[0].device == "pc"

    fig4_art = generate_fig4_btv_vs_alg(dataset, bundle, site_cfg, tmp_path / "fig4_single.png")
    assert fig4_art.path.exists()
    assert fig4_art.metadata["mode"] == "btv_vs_alg_single"
    assert fig4_art.metadata["devices"] == ["pc"]
    assert "Máy tính (Desktop)" in fig4_art.title

    # Gate #2 rejects btv_vs_alg claim referencing Mobile when btv_vs_alg only exists on PC
    mob_fact = next(f for f in bundle.facts if f.device == "mob" and f.eligible and f.entity == "box")
    bad_mob_ba_draft = StructuredSlideDraft(
        slide_id="btv_vs_alg",
        section_key="insights_body",
        claims=[
            StructuredClaim(
                claim_type="btv_vs_alg_matched",
                fact_ids=[mob_fact.fact_id],
            )
        ],
    )
    qa_mob_ba = validate_slide_draft(bad_mob_ba_draft, bundle, site_cfg, deck_spec)
    assert qa_mob_ba.passed is False
    assert any(iss.gate == "scope_device_guard" for iss in qa_mob_ba.issues)

    # Gate #2 rejects pc_funnel_drop when ui_layout.pc.status == "unknown"
    pc_fact = next(f for f in bundle.facts if f.device == "pc" and f.eligible and f.entity == "box")
    bad_funnel_draft = StructuredSlideDraft(
        slide_id="pc_kpi_table",
        section_key="summary_box",
        claims=[
            StructuredClaim(
                claim_type="pc_funnel_drop",
                fact_ids=[pc_fact.fact_id],
            )
        ],
    )
    qa_funnel = validate_slide_draft(bad_funnel_draft, bundle, site_cfg, deck_spec)
    assert qa_funnel.passed is False
    assert any(iss.gate == "scope_device_guard" for iss in qa_funnel.issues)

    # Gate #2 rejects PC layout/banner/tier keywords in free_commentary when pc.status == "unknown"
    bad_layout_commentary_draft = StructuredSlideDraft(
        slide_id="pc_kpi_table",
        section_key="summary_box",
        claims=[
            StructuredClaim(
                claim_type="empty_group",
                fact_ids=[pc_fact.fact_id],
            )
        ],
        free_commentary="Suy giảm do funnel drop từ banner QC chen giữa thân bài trên Desktop.",
    )
    qa_layout = validate_slide_draft(bad_layout_commentary_draft, bundle, site_cfg, deck_spec)
    assert qa_layout.passed is False
    assert any(iss.gate == "scope_device_guard" for iss in qa_layout.issues)
