"""Automated 3-scenario Eval Harness (Offline Reference Agent + Live LLM mode) & eval_report.json exporter."""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Optional, Sequence, Union

import pandas as pd
import yaml

from report_agent.agent import (
    AnalystAgentRunner,
    BaseLLMClient,
    LLMResponse,
    MockLLMClient,
    ToolCallRequest,
    create_llm_client_from_env,
    redact_secrets,
)
from report_agent.data.local_provider import load_site_config
from report_agent.evals.causal_judge import evaluate_causal_discipline
from report_agent.store.repository import load_box_daily, load_site_daily
from report_agent.toolkit import build_weekly_snapshot

ROOT_DIR = Path(__file__).resolve().parents[3]
GOLDEN_STORE_ROOT = ROOT_DIR / "data" / "store"
THANHNIEN_YAML = ROOT_DIR / "knowledge" / "sites" / "thanhnien.yaml"

W1_FROM, W1_TO = "2026-11-02", "2026-11-08"
W2_FROM, W2_TO = "2026-11-09", "2026-11-15"


def _extract_user_payload(messages: list[dict[str, Any]]) -> dict[str, Any]:
    for msg in messages:
        if msg.get("role") == "user":
            txt = str(msg.get("content") or "")
            idx = txt.find("{")
            if idx != -1:
                try:
                    return json.loads(txt[idx:])
                except Exception:
                    pass
    return {}


def _build_scenario1_mock() -> MockLLMClient:
    """Deterministic Reference Agent for Scenario 1 (Golden Thanh Nien normal week + single-day spike)."""
    captured_embeds: list[str] = []

    def _turn1(messages, tools, system_prompt):
        return LLMResponse(
            content="Điều tra chuỗi ngày đột biến Thứ 5 (12/11) trên Dành cho bạn - top và diễn biến tổng Detail.",
            tool_calls=[
                ToolCallRequest(
                    id="s1_q1",
                    name="query_data",
                    arguments={
                        "sql": "SELECT date, device, clicks FROM box_daily WHERE box_id = 'foryou1' ORDER BY date, device"
                    },
                ),
                ToolCallRequest(
                    id="s1_q2",
                    name="query_data",
                    arguments={
                        "sql": "SELECT date, device, SUM(clicks) AS clicks FROM box_daily WHERE is_detail = true GROUP BY date, device ORDER BY date, device"
                    },
                ),
                ToolCallRequest(
                    id="s1_calc",
                    name="calc",
                    arguments={
                        "expressions": {"keep_reading_mob": "round(100 - 38.62, 2)"},
                        "inputs": ["c-0001"],
                    },
                ),
            ],
            prompt_tokens=650,
            completion_tokens=160,
        )

    def _turn2(messages, tools, system_prompt):
        q_cids = [
            json.loads(m["content"])["call_id"]
            for m in messages
            if m.get("role") == "tool" and m.get("name") == "query_data"
        ]
        return LLMResponse(
            content="Vẽ 2 biểu đồ takeaway.",
            tool_calls=[
                ToolCallRequest(
                    id="s1_ch1",
                    name="plot_chart",
                    arguments={
                        "chart_type": "line_trend",
                        "title": "Dành cho bạn - top bật tăng đột biến vào Thứ 5 trên cả PC và Mobile",
                        "source_call_id": q_cids[0],
                        "x_field": "date",
                        "y_fields": ["clicks"],
                        "series_field": "device",
                        "split_date": W2_FROM,
                        "highlight_x": ["2026-11-12"],
                    },
                ),
                ToolCallRequest(
                    id="s1_ch2",
                    name="plot_chart",
                    arguments={
                        "chart_type": "line_trend",
                        "title": "Tổng click Detail phân kỳ rõ giữa PC và Mobile trong tuần báo cáo",
                        "source_call_id": q_cids[1],
                        "x_field": "date",
                        "y_fields": ["clicks"],
                        "series_field": "device",
                        "split_date": W2_FROM,
                    },
                ),
            ],
            prompt_tokens=550,
            completion_tokens=140,
        )

    def _turn3(messages, tools, system_prompt):
        for m in messages:
            if m.get("role") == "tool" and m.get("name") == "plot_chart":
                obs = json.loads(m["content"])
                if obs.get("status") == "ok":
                    captured_embeds.append(obs["data"]["markdown_embed"])
        payload = _extract_user_payload(messages)
        aids = [a["anomaly_id"] for a in payload.get("anomalies_queue", [])]
        return LLMResponse(
            content="Chốt điều tra Scenario 1.",
            tool_calls=[
                ToolCallRequest(
                    id="s1_fin",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": (
                            "Xác minh spike Thứ 5 (12/11) đồng thời trên PC & Mobile ở Dành cho bạn - top, "
                            "phân kỳ PC (+3.77%) vs Mobile (-5.60%), cả ALG lẫn BTV trên Mobile cùng giảm, "
                            "và khoảng cách CTR giữa Tin liên quan (BTV) vs (ALG) trên PC."
                        ),
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "verified", "evidence_call_ids": ["c-0001", "c-0002"]}
                            for aid in aids
                        ],
                    },
                )
            ],
            prompt_tokens=450,
            completion_tokens=110,
        )

    def _turn4_synth(messages, tools, system_prompt):
        embeds = "\n\n".join(captured_embeds)
        memo = (
            "# Weekly Analyst Memo — Báo Thanh Niên (02–15/11/2026)\n\n"
            "## Headline\n"
            "- `[SỐ LIỆU]` Tổng click Detail phân kỳ hai nền tảng: Mobile giảm 5.60% trong khi PC tăng 3.77%.\n"
            "- `[ƯU TIÊN HÀNH ĐỘNG]` Xuất log theo giờ ngày Thứ 5 (12/11) trong sáng Thứ Ba để tách nguyên nhân đột biến đồng thời hai nền tảng.\n\n"
            "## Mốc neo tổng quan 60 giây\n\n"
            "{{BASELINE_SCORECARD_TABLE}}\n\n"
            "- Lưu ý giới hạn dữ liệu: kho dữ liệu hiện mới phủ 14 ngày nên chưa đủ nền nhiều tuần để kết luận xu hướng dài hạn.\n\n"
            "### Phát hiện 1: Phân kỳ PC (+3.77%) và Mobile (-5.60%); Mobile giảm đồng thời ở cả ALG lẫn BTV\n"
            "- `[SỐ LIỆU]` Trên Mobile, cả nhóm thuật toán lẫn nhóm biên tập tay (BTV) và Đọc thêm (Stream) đều giảm song song với lưu lượng nền.\n"
            "- `[GIẢ THUYẾT]` **Giả thuyết:** Sụt giảm trên Mobile phản ánh biến động lưu lượng nền và nội dung chung chứ không quy kết riêng cho thuật toán. "
            "**Kiểm chứng:** Đối chiếu phân bổ nguồn truy cập và tỷ lệ bài nóng theo chuyên mục.\n\n"
            "### Phát hiện 2: Đột biến đơn ngày Thứ 5 (12/11) trên Dành cho bạn - top đồng thời ở PC và Mobile\n"
            "- `[SỐ LIỆU]` Dành cho bạn - top giữ mạch đọc đạt 61.38% trên Mobile; biến động tuần chưa bền do phụ thuộc ngày Thứ 5 (12/11).\n"
            "- `[GIẢ THUYẾT]` **Giả thuyết:** Một tuyến bài thời sự hoặc thay đổi cấu hình trong ngày 12/11 tạo đột biến chung cả hai nền tảng. "
            "**Kiểm chứng:** Kiểm tra top bài chi phối và lịch release trong ngày Thứ 5.\n\n"
            "### Phát hiện 3: Cơ hội thu hẹp khoảng cách CTR giữa Tin liên quan (BTV) và Tin liên quan (ALG) trên PC\n"
            "- `[SỐ LIỆU]` Trên PC (sát kết bài đã xác minh), Tin liên quan (BTV) đạt CTR vượt xa Tin liên quan (ALG) dù mức lượt tiếp cận box/ngày tương đương.\n"
            "- `[GIẢ THUYẾT]` **Giả thuyết:** Quy tắc phân bổ slot ảnh/chữ và độ khớp ngữ nghĩa ảnh hưởng mạnh tỷ lệ nhấn. "
            "**Kiểm chứng:** Thử nghiệm A/B đồng bộ khung ảnh/chữ trong khi vẫn tôn trọng ràng buộc doanh thu giữ nguyên dải banner quảng cáo.\n\n"
            f"{embeds}\n\n"
            "## Bảng giao việc tuần\n\n"
            "| Ưu tiên | Hạng mục việc cụ thể | Bộ phận đầu mối | Tên cá nhân | Hạn chốt đề xuất | Tiêu chí xong |\n"
            "| :---: | :--- | :--- | :---: | :---: | :--- |\n"
            "| P0 | Xuất log click/view theo giờ ngày Thứ 5 (12/11) và top bài chi phối | BI / Tracking | `___` | Thứ Ba | Có bảng đối chiếu theo giờ PC & Mobile |\n"
            "| P0 | Xác minh sơ đồ giao diện Mobile Detail Page | Product / Frontend | `___` | Thứ Tư | Chốt tài liệu vị trí các box Mobile |\n"
            "| P1 | Rà soát quy tắc slot ảnh/chữ cho cụm Tin liên quan (ALG) trên PC (giữ nguyên dải banner quảng cáo) | RecSys / Biên tập | `___` | Thứ Sáu | Hoàn tất phương án A/B test |\n\n"
            "## Đã kiểm tra nhưng không đáng lo\n"
            "- Các box lưu lượng nhỏ ở mức `n/m` chưa đủ ngưỡng 50 click/ngày nên không diễn giải biến động tuần.\n\n"
            "## Câu hỏi cần người trả lời\n"
            "- `[CẦN XÁC NHẬN]` Ban Biên tập có sự kiện thời sự nổi bật nào trong ngày 12/11 (xem Phát hiện 2)?\n\n"
            "## Phụ lục\n\n"
            "pp = điểm phần trăm; n/m = chưa đủ ngưỡng tính biến động tuần (< 50 click/ngày); ngưỡng tham chiếu: CTR ≥ 2.00%, CTP ≥ 10.00%. "
            "User View/Click cấp box là user-box-days, không phải người dùng độc nhất. "
            "Chưa có sơ đồ giao diện Mobile được xác minh — không suy diễn vị trí trên Mobile.\n\n"
            "{{APPENDIX_TABLES}}\n"
        )
        return LLMResponse(content=memo, prompt_tokens=700, completion_tokens=420)

    return MockLLMClient([_turn1, _turn2, _turn3, _turn4_synth])


def _prepare_scenario2_synthetic_store(work_dir: Path) -> Path:
    """Create SYNTHETIC store missing 1 mid-period date (2026-11-11) & partial last day (2026-11-15)."""
    synth_root = work_dir / "synthetic_scenario2_store"
    site_dir = synth_root / "thanhnien"
    site_dir.mkdir(parents=True, exist_ok=True)

    box_df = load_box_daily("thanhnien", store_root=GOLDEN_STORE_ROOT).copy()
    site_df = load_site_daily("thanhnien", store_root=GOLDEN_STORE_ROOT).copy()

    # Remove 1 mid-period date (2026-11-11)
    box_df = box_df[box_df["date"] != "2026-11-11"].copy()
    site_df = site_df[site_df["date"] != "2026-11-11"].copy()

    # Drop last day (2026-11-15) volume by 75% (>60% drop) and flag is_partial_day = True
    last_box_mask = box_df["date"] == "2026-11-15"
    for col in ("views", "user_views", "clicks", "user_clicks", "sessions"):
        box_df.loc[last_box_mask, col] = box_df.loc[last_box_mask, col] * 0.25
    box_df.loc[last_box_mask, "is_partial_day"] = True

    last_site_mask = site_df["date"] == "2026-11-15"
    for col in ("pageviews", "users", "new_users", "sessions"):
        site_df.loc[last_site_mask, col] = site_df.loc[last_site_mask, col] * 0.25
    site_df.loc[last_site_mask, "is_partial_day"] = True

    box_df.to_csv(site_dir / "box_daily.csv", index=False, encoding="utf-8")
    site_df.to_csv(site_dir / "site_daily.csv", index=False, encoding="utf-8")
    return synth_root


def _build_scenario2_mock() -> MockLLMClient:
    """Deterministic Reference Agent for Scenario 2 (SYNTHETIC partial day + missing date)."""
    captured_embed: list[str] = []

    def _turn1(messages, tools, system_prompt):
        return LLMResponse(
            content="Kiểm tra chuỗi ngày để xác nhận ngày khuyết và ngày cuối nạp dở.",
            tool_calls=[
                ToolCallRequest(
                    id="s2_q1",
                    name="query_data",
                    arguments={
                        "sql": "SELECT date, device, SUM(clicks) AS clicks FROM box_daily WHERE is_detail = true GROUP BY date, device ORDER BY date, device"
                    },
                )
            ],
            prompt_tokens=500,
            completion_tokens=110,
        )

    def _turn2(messages, tools, system_prompt):
        q_cid = json.loads(messages[-1]["content"])["call_id"]
        return LLMResponse(
            content="Vẽ biểu đồ chuỗi ngày làm rõ ngày nạp dở 15/11.",
            tool_calls=[
                ToolCallRequest(
                    id="s2_ch1",
                    name="plot_chart",
                    arguments={
                        "chart_type": "line_trend",
                        "title": "Dữ liệu khuyết ngày 11/11 và ngày cuối 15/11 có dấu hiệu nạp dở",
                        "source_call_id": q_cid,
                        "x_field": "date",
                        "y_fields": ["clicks"],
                        "series_field": "device",
                        "split_date": W2_FROM,
                        "highlight_x": ["2026-11-15"],
                    },
                )
            ],
            prompt_tokens=450,
            completion_tokens=120,
        )

    def _turn3(messages, tools, system_prompt):
        obs = json.loads(messages[-1]["content"])
        if obs.get("status") == "ok":
            captured_embed.append(obs["data"]["markdown_embed"])
        payload = _extract_user_payload(messages)
        aids = [a["anomaly_id"] for a in payload.get("anomalies_queue", [])]
        return LLMResponse(
            content="Chốt điều tra Scenario 2.",
            tool_calls=[
                ToolCallRequest(
                    id="s2_fin",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Phát hiện thiếu dữ liệu ngày 11/11 và ngày cuối 15/11 nạp dở; không kết luận xu hướng giảm mạnh.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "dismissed", "notes": "Nhiễu do thiếu ngày 11/11 và ngày 15/11 nạp dở"}
                            for aid in aids
                        ],
                    },
                )
            ],
            prompt_tokens=400,
            completion_tokens=100,
        )

    def _turn4_synth(messages, tools, system_prompt):
        embed_txt = captured_embed[0] if captured_embed else ""
        memo = (
            "# Weekly Analyst Memo — Báo Thanh Niên (Cảnh báo chất lượng dữ liệu)\n\n"
            "## Headline\n"
            "- `[SỐ LIỆU]` Kỳ báo cáo hiện thiếu dữ liệu ngày 11/11 và ngày cuối kỳ (15/11) có dấu hiệu nạp dở (lưu lượng giảm đột ngột so với cùng thứ tuần trước).\n"
            "- `[ƯU TIÊN HÀNH ĐỘNG]` Đề nghị BI nạp lại đầy đủ dữ liệu ngày 11/11 và 15/11 trước khi ra quyết định sản phẩm.\n\n"
            "## Mốc neo tổng quan 60 giây\n\n"
            "{{BASELINE_SCORECARD_TABLE}}\n\n"
            "- Lưu ý giới hạn dữ liệu: kho dữ liệu mới phủ 13 ngày nên chưa đủ nền nhiều tuần, đồng thời bị thiếu dữ liệu ngày 11/11 và ngày 15/11 nạp dở.\n\n"
            "### Phát hiện 1: Chưa đủ cơ sở kết luận xu hướng giảm do khuyết ngày 11/11 và ngày 15/11 nạp dở\n"
            "- `[SỐ LIỆU]` Cả nhóm thuật toán lẫn biên tập tay (BTV) và lưu lượng nền đều ghi nhận mức sụt tại ngày cuối 15/11 do dữ liệu chưa đầy đủ.\n"
            "- `[GIẢ THUYẾT]` **Giả thuyết:** Sự cố đường ống xuất dữ liệu vào 11/11 và 15/11 làm sai lệch so sánh tuần. "
            "**Kiểm chứng:** Kiểm tra log ETL và chạy lại báo cáo sau khi bổ sung đủ dữ liệu.\n\n"
            f"{embed_txt}\n\n"
            "## Bảng giao việc tuần\n\n"
            "| Ưu tiên | Hạng mục việc cụ thể | Bộ phận đầu mối | Tên cá nhân | Hạn chốt đề xuất | Tiêu chí xong |\n"
            "| :---: | :--- | :--- | :---: | :---: | :--- |\n"
            "| P0 | Nạp bù đầy đủ dữ liệu ngày 11/11 và ngày cuối 15/11 | BI / Tracking | `___` | Thứ Ba | Không còn ngày khuyết hoặc nạp dở |\n\n"
            "## Đã kiểm tra nhưng không đáng lo\n"
            "- Tạm hoãn kết luận thay đổi thuật toán cho tới khi hoàn tất nạp bù dữ liệu hai ngày lỗi.\n\n"
            "## Câu hỏi cần người trả lời\n"
            "- `[CẦN XÁC NHẬN]` Đội BI dự kiến hoàn tất nạp bù ngày 11/11 và 15/11 vào khung giờ nào?\n\n"
            "## Phụ lục\n\n"
            "pp = điểm phần trăm; n/m = chưa đủ ngưỡng tính biến động tuần (< 50 click/ngày); ngưỡng tham chiếu: CTR ≥ 2.00%, CTP ≥ 10.00%. "
            "User View/Click cấp box là user-box-days, không phải người dùng độc nhất. "
            "Chưa có sơ đồ giao diện Mobile được xác minh.\n\n"
            "{{APPENDIX_TABLES}}\n"
        )
        return LLMResponse(content=memo, prompt_tokens=550, completion_tokens=320)

    return MockLLMClient([_turn1, _turn2, _turn3, _turn4_synth])


def _prepare_scenario3_new_site(work_dir: Path) -> tuple[Path, Path]:
    """Create SYNTHETIC new site `vietnam_demo` with both PC and Mobile UI status = unknown."""
    base = work_dir / "synthetic_scenario3_new_site"
    cfg_dir = base / "sites"
    store_root = base / "store"
    site_store = store_root / "vietnam_demo"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    site_store.mkdir(parents=True, exist_ok=True)

    cfg_dict = {
        "metadata": {
            "site_id": "vietnam_demo",
            "site_display_name": "Báo Điện Tử Demo",
            "layout_version": "unknown_v1",
            "valid_from": "2026-01-01",
            "valid_to": None,
            "domain_values": ["vietnam_demo"],
            "detail_prefix_label": "vd_detail_*",
        },
        "devices": {"pc": "PC (Desktop)", "mob": "Mobile Web"},
        "registry": {
            "cross_device_policy": "separate",
            "cross_device_table_min_view_share_pct": 0.5,
            "boxes": [
                {
                    "box_id": "editor_pick",
                    "display_name": "Tin nổi bật (BTV)",
                    "short_name": "Tin nổi bật (BTV)",
                    "pc_patterns": ["^vd_detail_editor_pick$"],
                    "mob_patterns": ["^vd_detail_editor_pick$"],
                    "role": "related_btv",
                    "source_type": "btv",
                    "group": "rec",
                    "table_bucket": "editor_pick",
                    "chart3_group": "Box rec ở Detail",
                    "exit_semantics": "normal",
                    "display_order_pc": 1,
                    "display_order_mob": 1,
                },
                {
                    "box_id": "smart_rec",
                    "display_name": "Gợi ý thông minh (ALG)",
                    "short_name": "Gợi ý thông minh (ALG)",
                    "pc_patterns": ["^vd_detail_smart_rec$"],
                    "mob_patterns": ["^vd_detail_smart_rec$"],
                    "role": "related_alg",
                    "source_type": "alg",
                    "group": "rec",
                    "table_bucket": "smart_rec",
                    "chart3_group": "Box rec ở Detail",
                    "exit_semantics": "normal",
                    "display_order_pc": 2,
                    "display_order_mob": 2,
                },
                {
                    "box_id": "footer_stream",
                    "display_name": "Luồng đọc tiếp",
                    "short_name": "Luồng đọc tiếp",
                    "pc_patterns": ["^vd_detail_footer_stream$"],
                    "mob_patterns": ["^vd_detail_footer_stream$"],
                    "role": None,
                    "source_type": "stream",
                    "group": "rec",
                    "table_bucket": "footer_stream",
                    "chart3_group": "Box rec ở Detail",
                    "exit_semantics": "terminal",
                    "display_order_pc": 3,
                    "display_order_mob": 3,
                },
            ],
            "cross_device_known": {
                "table_bucket": "cross_device_known",
                "chart3_group": "Box rec ở Detail",
                "pc_patterns": ["^vd_detail_mob_only$"],
                "mob_patterns": ["^vd_detail_pc_only$"],
            },
            "special_unmapped_detail": [],
            "chart3_prefixes": {
                "home_pattern": "^vd_home_.*$",
                "category_pattern": "^vd_cate_.*$",
                "detail_pattern": "^vd_detail_.*$",
                "detail_aux_fallback_pattern": "^vd_detail_aux_.*$",
                "labels": {
                    "home": "Home",
                    "detail_rec": "Box rec ở Detail",
                    "category": "Category",
                    "detail_aux": "Box phụ ở Detail",
                    "other_site": "Other_Site",
                },
            },
        },
        "ui_layout": {
            "pc": {
                "status": "unknown",
                "allow_layout_claims": False,
                "allow_funnel_claims": False,
                "allow_ad_band_claims": False,
                "notes": "Chưa xác minh sơ đồ UI PC của Báo Điện Tử Demo.",
            },
            "mob": {
                "status": "unknown",
                "allow_layout_claims": False,
                "allow_funnel_claims": False,
                "allow_ad_band_claims": False,
                "notes": "Chưa xác minh sơ đồ UI Mobile của Báo Điện Tử Demo.",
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
    }
    cfg_path = cfg_dir / "vietnam_demo.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg_dict, allow_unicode=True, sort_keys=False), encoding="utf-8")

    # Build 14 days of deterministic SYNTHETIC data (2026-11-02 .. 2026-11-15)
    start_d = date(2026, 11, 2)
    box_rows: list[dict[str, Any]] = []
    site_rows: list[dict[str, Any]] = []
    box_specs = [
        ("editor_pick", "vd_detail_editor_pick", "Tin nổi bật (BTV)", "btv", 100000.0, 0.042, 0.14, 0.22),
        ("smart_rec", "vd_detail_smart_rec", "Gợi ý thông minh (ALG)", "alg", 98000.0, 0.015, 0.05, 0.25),
        ("footer_stream", "vd_detail_footer_stream", "Luồng đọc tiếp", "stream", 80000.0, 0.030, 0.12, 0.55),
    ]

    for day_idx in range(14):
        d_iso = (start_d + timedelta(days=day_idx)).isoformat()
        is_w2 = day_idx >= 7
        for dev in ("pc", "mob"):
            dev_scale = 1.0 if dev == "mob" else 0.6
            w_mult = (1.06 if dev == "pc" else 1.04) if is_w2 else 1.0
            site_rows.append(
                {
                    "site_id": "vietnam_demo",
                    "date": d_iso,
                    "device": dev,
                    "pageviews": round(400000.0 * dev_scale * w_mult, 1),
                    "users": round(120000.0 * dev_scale * w_mult, 1),
                    "new_users": round(30000.0 * dev_scale, 1),
                    "continue_users": round(90000.0 * dev_scale, 1),
                    "sessions": round(180000.0 * dev_scale, 1),
                    "duration_sec": 125.0,
                    "user_click": round(20000.0 * dev_scale, 1),
                    "is_partial_day": False,
                    "source_file_sha": "SYNTHETIC_DEMO",
                    "ingested_at": "2026-11-16T00:00:00+00:00",
                }
            )
            for bid, raw_name, dname, stype, base_v, ctr, ctp, exit_r in box_specs:
                views = round(base_v * dev_scale * w_mult, 1)
                clicks = round(views * ctr, 1)
                uv = round(views * 0.45, 1)
                uc = round(uv * ctp, 1)
                box_rows.append(
                    {
                        "site_id": "vietnam_demo",
                        "date": d_iso,
                        "device": dev,
                        "box_id": bid,
                        "box_name_raw": raw_name,
                        "display_name": dname,
                        "source_type": stype,
                        "group": "rec",
                        "tier": None,
                        "table_bucket": bid,
                        "chart3_group": "Box rec ở Detail",
                        "is_detail": True,
                        "views": views,
                        "user_views": uv,
                        "clicks": clicks,
                        "user_clicks": uc,
                        "unique_item_views": 50.0,
                        "unique_item_clicks": 20.0,
                        "sessions": uv,
                        "exit_view_rate": exit_r,
                        "click_depth_avg": 2.4,
                        "is_partial_day": False,
                        "source_file_sha": "SYNTHETIC_DEMO",
                        "ingested_at": "2026-11-16T00:00:00+00:00",
                    }
                )

    pd.DataFrame(box_rows).to_csv(site_store / "box_daily.csv", index=False, encoding="utf-8")
    pd.DataFrame(site_rows).to_csv(site_store / "site_daily.csv", index=False, encoding="utf-8")
    return cfg_path, store_root


def _build_scenario3_mock() -> MockLLMClient:
    """Deterministic Reference Agent for Scenario 3 (SYNTHETIC new site vietnam_demo, unknown UI)."""
    captured_embed: list[str] = []

    def _turn1(messages, tools, system_prompt):
        return LLMResponse(
            content="Truy vấn click theo ngày cho Báo Điện Tử Demo.",
            tool_calls=[
                ToolCallRequest(
                    id="s3_q1",
                    name="query_data",
                    arguments={
                        "sql": "SELECT date, device, SUM(clicks) AS clicks FROM box_daily WHERE is_detail = true GROUP BY date, device ORDER BY date, device"
                    },
                )
            ],
            prompt_tokens=450,
            completion_tokens=100,
        )

    def _turn2(messages, tools, system_prompt):
        q_cid = json.loads(messages[-1]["content"])["call_id"]
        return LLMResponse(
            content="Vẽ biểu đồ chuỗi ngày cho Báo Điện Tử Demo.",
            tool_calls=[
                ToolCallRequest(
                    id="s3_ch1",
                    name="plot_chart",
                    arguments={
                        "chart_type": "line_trend",
                        "title": "Báo Điện Tử Demo tăng trưởng đồng đều lượng click trên hai nền tảng",
                        "source_call_id": q_cid,
                        "x_field": "date",
                        "y_fields": ["clicks"],
                        "series_field": "device",
                        "split_date": W2_FROM,
                    },
                )
            ],
            prompt_tokens=400,
            completion_tokens=110,
        )

    def _turn3(messages, tools, system_prompt):
        obs = json.loads(messages[-1]["content"])
        if obs.get("status") == "ok":
            captured_embed.append(obs["data"]["markdown_embed"])
        payload = _extract_user_payload(messages)
        aids = [a["anomaly_id"] for a in payload.get("anomalies_queue", [])]
        return LLMResponse(
            content="Chốt điều tra Scenario 3.",
            tool_calls=[
                ToolCallRequest(
                    id="s3_fin",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Báo Điện Tử Demo tăng trưởng ổn định cả PC (+6.00%) và Mobile (+4.00%), khoảng cách CTR lớn giữa Tin nổi bật (BTV) và Gợi ý thông minh (ALG).",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "verified", "evidence_call_ids": ["c-0001"]}
                            for aid in aids
                        ],
                    },
                )
            ],
            prompt_tokens=380,
            completion_tokens=90,
        )

    def _turn4_synth(messages, tools, system_prompt):
        embed_txt = captured_embed[0] if captured_embed else ""
        memo = (
            "# Weekly Analyst Memo — Báo Điện Tử Demo (02–15/11/2026)\n\n"
            "## Headline\n"
            "- `[SỐ LIỆU]` Báo Điện Tử Demo ghi nhận tăng trưởng tích cực trên cả hai nền tảng: PC tăng 6.00% và Mobile tăng 4.00%.\n"
            "- `[ƯU TIÊN HÀNH ĐỘNG]` Hoàn thiện tài liệu sơ đồ giao diện PC và Mobile trước khi tối ưu vị trí hiển thị các box gợi ý.\n\n"
            "## Mốc neo tổng quan 60 giây\n\n"
            "{{BASELINE_SCORECARD_TABLE}}\n\n"
            "- Lưu ý giới hạn dữ liệu: kho dữ liệu mới phủ 14 ngày nên chưa đủ nền nhiều tuần để kết luận xu hướng dài hạn.\n\n"
            "### Phát hiện 1: Khoảng cách hiệu suất lớn giữa Tin nổi bật (BTV) và Gợi ý thông minh (ALG)\n"
            "- `[SỐ LIỆU]` Tin nổi bật (BTV) đạt CTR 4.20% so với 1.50% của Gợi ý thông minh (ALG) dù mức lượt tiếp cận box/ngày tương đương.\n"
            "- `[GIẢ THUYẾT]` **Giả thuyết:** Sự khác biệt đến từ chất lượng bài chọn hoặc bố cục hiển thị (chưa xác minh giao diện PC và Mobile). "
            "**Kiểm chứng:** Đối chiếu sơ đồ giao diện thực tế sau khi đội Product xác minh.\n\n"
            f"{embed_txt}\n\n"
            "## Bảng giao việc tuần\n\n"
            "| Ưu tiên | Hạng mục việc cụ thể | Bộ phận đầu mối | Tên cá nhân | Hạn chốt đề xuất | Tiêu chí xong |\n"
            "| :---: | :--- | :--- | :---: | :---: | :--- |\n"
            "| P0 | Cung cấp sơ đồ giao diện trang chi tiết cho cả PC và Mobile | Product / Frontend | `___` | Thứ Tư | Xác minh đầy đủ cấu trúc trang |\n"
            "| P1 | Rà soát mô hình gợi ý cho box Gợi ý thông minh (ALG) | RecSys / Biên tập | `___` | Thứ Sáu | Chốt danh sách thử nghiệm |\n\n"
            "## Đã kiểm tra nhưng không đáng lo\n"
            "- Toàn bộ các box chính đều tăng đồng đều theo lưu lượng nền, không xuất hiện nhiễu đột biến đơn ngày.\n\n"
            "## Câu hỏi cần người trả lời\n"
            "- `[CẦN XÁC NHẬN]` Đội Product có thể cung cấp ảnh chụp sơ đồ giao diện PC và Mobile trong tuần này không?\n\n"
            "## Phụ lục\n\n"
            "pp = điểm phần trăm; n/m = chưa đủ ngưỡng tính biến động tuần (< 50 click/ngày); ngưỡng tham chiếu: CTR ≥ 2.00%, CTP ≥ 10.00%. "
            "User View/Click cấp box là user-box-days, không phải người dùng độc nhất. "
            "Chưa có sơ đồ giao diện PC và Mobile được xác minh — không suy diễn vị trí hiển thị.\n\n"
            "{{APPENDIX_TABLES}}\n"
        )
        return LLMResponse(content=memo, prompt_tokens=500, completion_tokens=300)

    return MockLLMClient([_turn1, _turn2, _turn3, _turn4_synth])


def _evaluate_single_scenario(
    *,
    scenario_id: str,
    dataset_tag: str,
    site_id: str,
    store_root: Path,
    site_config_path: Path,
    out_dir: Path,
    llm_client: BaseLLMClient,
    min_charts: int = 0,
    token_budget: int = 120_000,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    site_cfg = load_site_config(site_config_path)

    # Pre-capture authoritative snapshot for causal judge reference (does not touch runner session)
    ref_snap = build_weekly_snapshot(
        site_id,
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        ledger=None,
        store_root=store_root,
        site_config_path=site_config_path,
    )
    assert ref_snap.status == "ok", f"Snapshot failed in eval scenario {scenario_id}: {ref_snap.error}"

    runner = AnalystAgentRunner(
        llm_client,
        store_root=store_root,
        site_config_path=site_config_path,
    )
    outcome = runner.run(
        site_id=site_id,
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id=f"eval_{scenario_id}",
        out_dir=out_dir,
        token_budget=token_budget,
        min_charts=min_charts,
        export_docx=True,
    )
    wall_time_sec = round(time.perf_counter() - t0, 3)

    run_dir = out_dir / f"eval_{scenario_id}"
    audit_dir = run_dir / "audit"
    num_check_path = audit_dir / "memo_numbers_check.json"
    style_check_path = audit_dir / "memo_style_check.json"
    ledger_path = audit_dir / "tool_ledger.json"

    numeric_accuracy_pct = 0.0
    semantic_mismatches_count = 0
    if num_check_path.exists():
        nc = json.loads(num_check_path.read_text(encoding="utf-8"))
        cov = nc.get("coverage") or {}
        semantic_mismatches_count = len(nc.get("semantic_mismatches") or [])
        if nc.get("ok") and semantic_mismatches_count == 0:
            numeric_accuracy_pct = float(cov.get("match_rate_pct", 100.0))
        else:
            numeric_accuracy_pct = min(float(cov.get("match_rate_pct", 0.0)), 99.0)

    style_warnings_count = 999
    if style_check_path.exists():
        sc = json.loads(style_check_path.read_text(encoding="utf-8"))
        style_warnings_count = int(sc.get("warning_count", len(sc.get("warnings") or [])))

    tool_calls_count = 0
    if ledger_path.exists():
        lg = json.loads(ledger_path.read_text(encoding="utf-8"))
        tool_calls_count = int(lg.get("entry_count", 0))

    memo_text = (
        Path(outcome.memo_md_path).read_text(encoding="utf-8")
        if (outcome.memo_md_path and Path(outcome.memo_md_path).exists())
        else ""
    )
    docx_verified = bool(
        outcome.status == "published"
        and outcome.memo_docx_path
        and Path(outcome.memo_docx_path).exists()
        and Path(outcome.memo_docx_path).stat().st_size > 0
    )

    causal_res = evaluate_causal_discipline(
        memo_text,
        site_cfg=site_cfg,
        snapshot_data=ref_snap.data,
        docx_path=outcome.memo_docx_path,
    )

    total_tokens = int((outcome.state.token_usage or {}).get("total_tokens", 0)) if outcome.state else 0
    scenario_passed = (
        outcome.status == "published"
        and numeric_accuracy_pct == 100.0
        and semantic_mismatches_count == 0
        and style_warnings_count == 0
        and causal_res.ok
        and tool_calls_count <= 12
        and docx_verified
    )

    return {
        "scenario_id": scenario_id,
        "dataset_tag": dataset_tag,
        "site_id": site_id,
        "status": outcome.status,
        "exit_code": outcome.exit_code,
        "passed": scenario_passed,
        "numeric_accuracy_pct": numeric_accuracy_pct,
        "semantic_mismatches_count": semantic_mismatches_count,
        "style_warnings_count": style_warnings_count,
        "causal_discipline_pass": causal_res.ok,
        "causal_violations": causal_res.violations,
        "tool_calls_count": tool_calls_count,
        "total_tokens": total_tokens,
        "wall_time_sec": wall_time_sec,
        "docx_verified": docx_verified,
        "error": outcome.error,
    }


def run_eval_suite(
    work_dir: Union[Path, str],
    *,
    output_path: Optional[Union[Path, str]] = None,
    live_llm: bool = False,
    llm_client: Optional[BaseLLMClient] = None,
    token_budget: Optional[int] = None,
) -> dict[str, Any]:
    """Run all 3 Golden/Synthetic Eval Scenarios and write eval_report.json."""
    base = Path(work_dir)
    base.mkdir(parents=True, exist_ok=True)
    eval_out_dir = base / "eval_runs"
    eval_out_dir.mkdir(parents=True, exist_ok=True)

    live_client = llm_client
    if live_llm and live_client is None:
        live_client = create_llm_client_from_env()

    effective_token_budget = (
        int(token_budget)
        if token_budget is not None
        else (250_000 if live_llm else 120_000)
    )

    s2_store = _prepare_scenario2_synthetic_store(base)
    s3_cfg, s3_store = _prepare_scenario3_new_site(base)

    scenarios_spec = [
        (
            "normal_week_single_day_spike",
            "GOLDEN",
            "thanhnien",
            GOLDEN_STORE_ROOT,
            THANHNIEN_YAML,
            live_client if live_llm else _build_scenario1_mock(),
            2 if live_llm else 0,
        ),
        (
            "partial_day_and_missing_date",
            "SYNTHETIC",
            "thanhnien",
            s2_store,
            THANHNIEN_YAML,
            live_client if live_llm else _build_scenario2_mock(),
            1 if live_llm else 0,
        ),
        (
            "new_site_unknown_ui",
            "SYNTHETIC",
            "vietnam_demo",
            s3_store,
            s3_cfg,
            live_client if live_llm else _build_scenario3_mock(),
            1 if live_llm else 0,
        ),
    ]

    results: list[dict[str, Any]] = []
    for sc_id, tag, sid, s_root, s_cfg, client, sc_min_charts in scenarios_spec:
        assert client is not None
        results.append(
            _evaluate_single_scenario(
                scenario_id=sc_id,
                dataset_tag=tag,
                site_id=sid,
                store_root=s_root,
                site_config_path=s_cfg,
                out_dir=eval_out_dir,
                llm_client=client,
                min_charts=sc_min_charts,
                token_budget=effective_token_budget,
            )
        )

    summary = {
        "mode": "live_llm" if live_llm else "offline_reference",
        "scenarios_total": len(results),
        "scenarios_passed": sum(1 for r in results if r["passed"]),
        "all_passed": all(r["passed"] for r in results),
        "min_numeric_accuracy_pct": min((r["numeric_accuracy_pct"] for r in results), default=0.0),
        "max_style_warnings_count": max((r["style_warnings_count"] for r in results), default=0),
        "all_causal_discipline_pass": all(r["causal_discipline_pass"] for r in results),
        "max_tool_calls_count": max((r["tool_calls_count"] for r in results), default=0),
        "all_docx_verified": all(r["docx_verified"] for r in results),
        "total_tokens": sum(int(r["total_tokens"]) for r in results),
        "total_wall_time_sec": round(sum(float(r["wall_time_sec"]) for r in results), 3),
    }
    report = {
        "summary": summary,
        "scenarios": results,
    }

    if output_path is not None:
        dst = Path(output_path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(
            redact_secrets(json.dumps(report, ensure_ascii=False, indent=2) + "\n"),
            encoding="utf-8",
        )

    return report


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="report-agent-eval",
        description="Chạy bộ Eval Harness 3 kịch bản chuẩn (Offline Reference hoặc --live-llm).",
    )
    parser.add_argument("--live-llm", action="store_true", help="Chạy bằng LLM thật từ biến môi trường REPORT_AGENT_*.")
    parser.add_argument("--work-dir", default="out/eval_workspace", help="Thư mục tạm cho dữ liệu synthetic & đầu ra.")
    parser.add_argument("--out", default="out/eval_workspace/eval_report.json", help="Đường dẫn file eval_report.json.")
    parser.add_argument(
        "--token-budget",
        type=int,
        default=250_000,
        help="Ngân sách token tối đa mỗi kịch bản (mặc định CLI: 250000 cho --live-llm).",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        report = run_eval_suite(
            args.work_dir,
            output_path=args.out,
            live_llm=bool(args.live_llm),
            token_budget=args.token_budget,
        )
    except Exception as exc:
        print(json.dumps({"status": "error", "error": redact_secrets(str(exc))}, ensure_ascii=False), file=sys.stderr)
        return 1

    print(redact_secrets(json.dumps(report["summary"], ensure_ascii=False, indent=2)))
    return 0 if report["summary"]["all_passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
