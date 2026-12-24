"""Bounded Level-4 Analyst Agent Runner & CLI (`report-agent-run`) on Level-3 deterministic backbone."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Optional, Sequence, Union
from uuid import uuid4

import matplotlib

matplotlib.use("Agg")

from report_agent.agent.llm_client import (
    BaseLLMClient,
    LLMResponse,
    ToolCallRequest,
    create_llm_client_from_env,
    redact_secrets,
)
from report_agent.agent.state import (
    AgentTurnTrace,
    AnomalyTask,
    HypothesisRecord,
    InvestigationState,
    RunOutcome,
)
from report_agent.data.local_provider import load_site_config
from report_agent.memo import (
    evaluate_and_publish_memo,
    get_recent_memos as toolkit_get_recent_memos,
)
from report_agent.schemas import SiteConfig
from report_agent.session import DEFAULT_SESSION_TTL_SECONDS, SessionManager
from report_agent.store.ingest import ingest_to_csv
from report_agent.toolkit import (
    build_weekly_snapshot as toolkit_build_weekly_snapshot,
    calc as toolkit_calc,
    get_schema as toolkit_get_schema,
    get_site_context as toolkit_get_site_context,
    plot_chart as toolkit_plot_chart,
    query_data as toolkit_query_data,
)

ROOT_DIR = Path(__file__).resolve().parents[3]
_SITE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_RUN_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
_CRITICAL_ANOMALY_CATEGORIES: frozenset[str] = frozenset(
    {"single_day_spike", "platform_divergence"}
)

INVESTIGATION_TOOLS: list[dict[str, Any]] = [
    {
        "name": "query_data",
        "description": (
            "Chạy truy vấn SQL chỉ đọc (SELECT/WITH) qua DuckDB in-memory trên box_daily và site_daily "
            "(mặc định limit=200, tối đa 500 dòng, có sql_guard)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "sql": {"type": "string", "description": "Câu lệnh SQL SELECT/WITH hợp lệ."},
                "limit": {"type": "integer", "description": "Giới hạn số dòng trả về (mặc định 200)."},
            },
            "required": ["sql"],
        },
    },
    {
        "name": "calc",
        "description": (
            "Tính toán 1 biểu thức (`expression`) hoặc batch nhiều biểu thức (`expressions={name: expr}`) "
            "an toàn bằng AST. Bắt buộc truyền `inputs=[call_id, ...]` trỏ nguồn ToolLedger."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "expression": {"type": "string"},
                "expressions": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                },
                "inputs": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "plot_chart",
        "description": (
            "Vẽ biểu đồ Canva-ready (line_trend, waterfall_contrib, grouped_bar, horizontal_bar, stacked_bar). "
            "Bắt buộc truyền ĐÚNG 1 trong 2 (XOR): `source_call_id` (chỉ từ `query_data`, KHÔNG dùng call_id của "
            "`build_weekly_snapshot`) HOẶC `sql` (SELECT/WITH trực tiếp) — KHÔNG bỏ trống cả hai và KHÔNG truyền "
            "đồng thời cả hai. Mọi số trong title/subtitle/footnote phải đã có trong ToolLedger/plotted_data."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "chart_type": {
                    "type": "string",
                    "enum": [
                        "line_trend",
                        "waterfall_contrib",
                        "grouped_bar",
                        "horizontal_bar",
                        "stacked_bar",
                    ],
                },
                "title": {"type": "string"},
                "source_call_id": {"type": "string"},
                "sql": {"type": "string"},
                "x_field": {"type": "string"},
                "y_fields": {"type": "array", "items": {"type": "string"}},
                "series_field": {"type": "string"},
                "split_date": {"type": "string"},
                "highlight_x": {"type": "array", "items": {"type": "string"}},
                "top_n": {"type": "integer"},
                "value_format": {
                    "type": "string",
                    "enum": ["auto", "int", "pct", "pp", "float1", "float2"],
                },
                "subtitle": {"type": "string"},
                "footnote": {"type": "string"},
            },
            "required": ["chart_type", "title"],
        },
    },
    {
        "name": "finish_investigation",
        "description": (
            "Chốt Pha 2 điều tra sau khi đã gọi `query_data` kiểm chứng (không `dismiss` hàng loạt bất thường trọng yếu "
            "khi chưa truy vấn), tạo đủ biểu đồ takeaway tối thiểu qua `plot_chart`, rồi lưu tổng kết điều tra và giả thuyết "
            "để chuyển sang Pha 3 viết memo."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "summary_findings": {"type": "string"},
                "resolved_anomalies": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "anomaly_id": {"type": "string"},
                            "status": {"type": "string", "enum": ["verified", "dismissed"]},
                            "evidence_call_ids": {"type": "array", "items": {"type": "string"}},
                            "notes": {"type": "string"},
                        },
                        "required": ["anomaly_id", "status"],
                    },
                },
                "hypotheses": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "hypothesis_id": {"type": "string"},
                            "statement": {"type": "string"},
                            "supporting_call_ids": {"type": "array", "items": {"type": "string"}},
                            "counter_evidence_call_ids": {"type": "array", "items": {"type": "string"}},
                            "verdict": {
                                "type": "string",
                                "enum": ["open", "supported", "refuted", "needs_human_confirm"],
                            },
                        },
                        "required": ["hypothesis_id", "statement"],
                    },
                },
            },
            "required": ["summary_findings"],
        },
    },
]

SYNTHESIS_TOOLS: list[dict[str, Any]] = [
    INVESTIGATION_TOOLS[1],  # Allow data-backed calc during synthesis/revision if needed
]


def _validate_site_id(site_id: str) -> str:
    clean = str(site_id).strip()
    if not _SITE_ID_RE.match(clean):
        raise ValueError(f"site_id không hợp lệ '{site_id}'.")
    return clean


def _validate_run_id(run_id: str) -> str:
    clean = str(run_id).strip()
    if not _RUN_ID_RE.match(clean):
        raise ValueError(f"run_id không hợp lệ '{run_id}'.")
    return clean


def _resolve_safe_ingest_dir(raw_dir: Union[Path, str], root_dir: Path) -> Path:
    candidate = Path(raw_dir)
    if not candidate.is_absolute():
        candidate = root_dir / candidate
    resolved = candidate.resolve()
    allowed_root = (root_dir / "data").resolve()
    if not resolved.is_relative_to(allowed_root):
        raise ValueError(
            f"ingest_dir bị từ chối vì nằm ngoài thư mục data/ được phép: '{raw_dir}'."
        )
    if not resolved.exists() or not resolved.is_dir():
        raise FileNotFoundError(f"Không tìm thấy thư mục ingest_dir: '{raw_dir}'.")
    return resolved


def _populate_anomalies_queue(snapshot_data: dict[str, Any]) -> list[AnomalyTask]:
    anomalies = snapshot_data.get("anomalies_to_investigate") or {}
    tasks: list[AnomalyTask] = []

    for sp in anomalies.get("single_day_spikes") or []:
        dev = str(sp.get("device", ""))
        bid = str(sp.get("box_id", ""))
        label = str(sp.get("display_label") or bid)
        dom_day = str(sp.get("dominant_day_label") or sp.get("dominant_w2_date") or "")
        cross = " (đồng thời PC & Mobile)" if sp.get("cross_platform_same_day") else ""
        tasks.append(
            AnomalyTask(
                anomaly_id=f"spike_{dev}_{bid}",
                category="single_day_spike",
                summary=f"[{dev.upper()}] {label}: đột biến ngày {dom_day}{cross}.",
            )
        )

    div = anomalies.get("platform_divergence") or {}
    if div.get("detected"):
        tasks.append(
            AnomalyTask(
                anomaly_id="platform_divergence",
                category="platform_divergence",
                summary=str(div.get("summary_vi") or "Phân kỳ ngược chiều giữa PC và Mobile."),
            )
        )

    for opp in (anomalies.get("structural_gaps_and_opportunity_sizing") or [])[:2]:
        dev = str(opp.get("device", ""))
        hi = str(opp.get("leader_label") or opp.get("leader_box_id", ""))
        lo = str(opp.get("laggard_label") or opp.get("laggard_box_id", ""))
        lo_id = str(opp.get("laggard_box_id", ""))
        tasks.append(
            AnomalyTask(
                anomaly_id=f"gap_{dev}_{lo_id}",
                category="structural_gap",
                summary=f"[{dev.upper()}] Chênh lệch CTR lớn giữa {hi} và {lo}.",
            )
        )

    critique = anomalies.get("alg_self_critique_hint") or {}
    for dev, info in critique.items():
        if isinstance(info, dict) and info.get("both_btv_and_alg_down"):
            tasks.append(
                AnomalyTask(
                    anomaly_id=f"alg_critique_{dev}",
                    category="alg_self_critique",
                    summary=str(info.get("hint_vi") or f"[{dev.upper()}] Cả BTV và ALG cùng giảm."),
                )
            )

    return tasks


def _format_period_range_vn(a_from: str, b_to: str) -> str:
    """Format ISO date range (a_from, b_to) as compact Vietnamese range dd/mm–dd/mm/YYYY."""
    m_a = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", str(a_from).strip())
    m_b = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", str(b_to).strip())
    if not m_a or not m_b:
        return f"{a_from}–{b_to}"
    ya, ma, da = m_a.groups()
    yb, mb, db = m_b.groups()
    if ya == yb:
        return f"{da}/{ma}–{db}/{mb}/{yb}"
    return f"{da}/{ma}/{ya}–{db}/{mb}/{yb}"


def _compact_box_kpis(snapshot_data: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Extract concise per-box KPIs (delta click/ngày, CTR/CTP, Exit View, robust_summary_vi) for Phase 3."""
    app = snapshot_data.get("appendix_tables") or {}
    fields = (
        "display_label",
        "source_type",
        "views_per_day",
        "view_share_pct",
        "clicks_per_day",
        "click_per_day_delta",
        "click_wow_pct",
        "ctr_pct",
        "ctp_pct",
        "ctp_wow_pct",
        "exit_view_pct",
        "contrib_pp",
        "eligible_for_wow",
        "robust",
        "robust_summary_vi",
    )
    out: dict[str, list[dict[str, Any]]] = {}
    for dev, key in (("mob", "rows_mob"), ("pc", "rows_pc")):
        rows = app.get(key) or []
        out[dev] = [
            {f: r.get(f) for f in fields if f in r}
            for r in rows
            if isinstance(r, dict)
        ]
    return out


def _extract_min_click_per_day(site_cfg: SiteConfig) -> Union[int, dict[str, int]]:
    min_cpd_by_dev = {
        dev: int(cfg.min_click_per_day)
        for dev, cfg in site_cfg.thresholds.min_volume_for_wow.items()
    }
    unique_vals = sorted(set(min_cpd_by_dev.values()))
    if len(unique_vals) == 1:
        return unique_vals[0]
    if min_cpd_by_dev:
        return min_cpd_by_dev
    return 50


def _build_appendix_block(snapshot_data: dict[str, Any]) -> str:
    app = snapshot_data.get("appendix_tables") or {}
    parts: list[str] = []
    md_mob = str(app.get("markdown_mob") or "").strip()
    fn_mob = [str(f) for f in (app.get("footnotes_mob") or []) if str(f).strip()]
    md_pc = str(app.get("markdown_pc") or "").strip()
    fn_pc = [str(f) for f in (app.get("footnotes_pc") or []) if str(f).strip()]

    if md_mob:
        parts.append("### Phụ lục A — Mobile Web\n\n" + md_mob)
        if fn_mob:
            parts.append("\n".join(fn_mob))
    if md_pc:
        parts.append("### Phụ lục B — PC Desktop\n\n" + md_pc)
        if fn_pc:
            parts.append("\n".join(fn_pc))
    return "\n\n".join(parts)


def assemble_memo_markdown(raw_markdown: str, snapshot_data: dict[str, Any]) -> str:
    """Replace scorecard/appendix placeholders with deterministic Level-3 Markdown tables."""
    scorecard_md = str((snapshot_data.get("baseline_scorecard") or {}).get("scorecard_markdown") or "")
    app = snapshot_data.get("appendix_tables") or {}
    appendix_full = _build_appendix_block(snapshot_data)

    out = raw_markdown
    out = out.replace("{{BASELINE_SCORECARD_TABLE}}", scorecard_md)
    out = out.replace("{{APPENDIX_TABLES}}", appendix_full)
    out = out.replace("{{APPENDIX_MOB_TABLE}}", str(app.get("markdown_mob") or ""))
    out = out.replace("{{APPENDIX_PC_TABLE}}", str(app.get("markdown_pc") or ""))
    return out


def _assistant_msg_dict(resp: LLMResponse) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "role": "assistant",
        "content": resp.content,
        "tool_calls": [tc.model_dump(mode="python") for tc in resp.tool_calls],
    }
    if resp.provider_parts is not None:
        msg["provider_parts"] = resp.provider_parts
    return msg


def _save_agent_trace(state: InvestigationState, dst_path: Path) -> Path:
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    raw_json = json.dumps(state.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n"
    dst_path.write_text(redact_secrets(raw_json), encoding="utf-8")
    return dst_path


class AnalystAgentRunner:
    """Bounded 4-phase Analyst Agent state machine (Prepare -> Investigate -> Synthesize/Verify -> Publish)."""

    def __init__(
        self,
        llm_client: BaseLLMClient,
        *,
        session_manager: Optional[SessionManager] = None,
        store_root: Optional[Union[Path, str]] = None,
        site_config_path: Optional[Union[Path, str]] = None,
        site_context_dir: Optional[Union[Path, str]] = None,
        root_dir: Optional[Union[Path, str]] = None,
    ) -> None:
        self.llm_client = llm_client
        self.root_dir = Path(root_dir) if root_dir is not None else ROOT_DIR
        self.store_root = Path(store_root) if store_root is not None else (self.root_dir / "data" / "store")
        self.site_config_path = Path(site_config_path) if site_config_path is not None else None
        self.site_context_dir = Path(site_context_dir) if site_context_dir is not None else None
        self.session_manager = session_manager or SessionManager(ttl_seconds=DEFAULT_SESSION_TTL_SECONDS)

    def _load_site_cfg(self, clean_site: str) -> SiteConfig:
        cfg_path = (
            self.site_config_path
            if self.site_config_path is not None
            else (self.root_dir / "knowledge" / "sites" / f"{clean_site}.yaml")
        )
        if not cfg_path.exists():
            raise FileNotFoundError(f"Không tìm thấy cấu hình site: '{cfg_path}'.")
        return load_site_config(cfg_path)

    def _add_tokens(self, state: InvestigationState, resp: LLMResponse) -> int:
        p_tok = int(resp.prompt_tokens or 0)
        c_tok = int(resp.completion_tokens or 0)
        tot = p_tok + c_tok
        state.token_usage["prompt_tokens"] += p_tok
        state.token_usage["completion_tokens"] += c_tok
        state.token_usage["total_tokens"] += tot
        return tot

    def _build_investigation_prompts(
        self,
        state: InvestigationState,
        site_cfg: SiteConfig,
        site_ctx_text: str,
        recent_memos: list[dict[str, Any]],
        snapshot_data: dict[str, Any],
    ) -> tuple[str, str]:
        playbook_path = self.root_dir / "knowledge" / "analyst_playbook.md"
        playbook_text = (
            playbook_path.read_text(encoding="utf-8")
            if playbook_path.exists()
            else ""
        )
        chart_target_note = (
            f"tối thiểu {state.min_charts} biểu đồ (khuyến nghị 2–3 biểu đồ)"
            if state.min_charts > 0
            else "mục tiêu tối thiểu 2–3 biểu đồ"
        )
        snap_cid = state.snapshot_call_id or "c-0001"
        system_prompt = (
            f"Bạn là Bounded Analyst Agent (Pha 2 — Điều tra) phụ trách site `{site_cfg.metadata.site_display_name}` "
            f"(`{state.site_id}`) kỳ `{state.a_from}..{state.a_to}` vs `{state.b_from}..{state.b_to}`.\n"
            f"Mục tiêu: dùng tối đa 4 công cụ (`query_data`, `calc`, `plot_chart`, `finish_investigation`) để kiểm chứng "
            f"các bất thường trong `anomalies_queue`, tạo {chart_target_note} takeaway sạch (Zero LLM Math), rồi gọi `finish_investigation`.\n"
            "Quy tắc bắt buộc:\n"
            "- Tuyệt đối không tính nhẩm; mọi số phái sinh phải gọi `calc(inputs=[...])`.\n"
            "- Kỷ luật điều tra & chống `dismiss` hàng loạt: CẤM đánh dấu `dismissed` hàng loạt các bất thường trọng yếu "
            "(`single_day_spike`, `platform_divergence`) khi chưa gọi ít nhất 1 truy vấn `query_data` kiểm tra chuỗi theo ngày trên `box_daily`/`site_daily`. "
            "Mỗi mục trong `resolved_anomalies` cần dẫn `evidence_call_ids` thực tế và lý do ngắn dựa trên dữ liệu.\n"
            "- Hướng dẫn gọi `plot_chart` chuẩn chống lỗi XOR (bắt buộc truyền ĐÚNG 1 trong 2: `source_call_id` HOẶC `sql`; "
            f"**KHÔNG** truyền `source_call_id` của `build_weekly_snapshot` như `{snap_cid}` và **KHÔNG** truyền đồng thời cả `source_call_id` lẫn `sql`):\n"
            "  + Mẫu 1 (2 bước — ưu tiên cho `line_trend` theo ngày làm rõ ngày đột biến + phân kỳ PC/Mobile):\n"
            "    1) `query_data(sql=\"SELECT date, device, SUM(clicks) AS clicks FROM box_daily WHERE is_detail = true GROUP BY date, device ORDER BY date, device\")` -> nhận `call_id`.\n"
            f"    2) `plot_chart(chart_type=\"line_trend\", source_call_id=\"<call_id>\", x_field=\"date\", y_fields=[\"clicks\"], series_field=\"device\", split_date=\"{state.b_from}\", highlight_x=[\"<ngày_đột_biến>\"], title=\"<câu kết luận takeaway >= 12 ký tự>\")`.\n"
            "  + Mẫu 2 (1 bước SQL trực tiếp — cho `horizontal_bar` hoặc `grouped_bar` so sánh biến động box giữa 2 nền tảng / khoảng cách CTR):\n"
            "    `plot_chart(chart_type=\"horizontal_bar\", sql=\"SELECT box_id, SUM(clicks) / NULLIF(SUM(views), 0) * 100.0 AS ctr_pct FROM box_daily WHERE device = 'pc' AND is_detail = true GROUP BY box_id ORDER BY ctr_pct DESC\", x_field=\"box_id\", y_fields=[\"ctr_pct\"], title=\"<câu kết luận takeaway>\")` "
            "hoặc `plot_chart(chart_type=\"grouped_bar\", sql=\"SELECT box_id, device, SUM(clicks) / 14.0 AS clicks_per_day FROM box_daily WHERE is_detail = true GROUP BY box_id, device ORDER BY clicks_per_day DESC\", x_field=\"box_id\", y_fields=[\"clicks_per_day\"], series_field=\"device\", top_n=6, title=\"<câu kết luận takeaway>\")`.\n"
            "  + Ưu tiên tối thiểu 2–3 biểu đồ: (1) 1 `line_trend` theo ngày làm rõ ngày đột biến + phân kỳ PC/Mobile; "
            "(2) 1 `horizontal_bar` hoặc `grouped_bar` so sánh biến động box giữa 2 nền tảng / khoảng cách CTR (có thể thêm 1 `line_trend` cho box đột biến chính).\n"
            "- Nếu `query_data` báo lỗi SQL/truncated hoặc `plot_chart` chặn Zero LLM Math/XOR, hãy đọc lỗi và tự sửa ở lượt kế tiếp.\n"
            "- Không suy diễn vị trí giao diện trên thiết bị có `status == unknown`.\n"
            "- Không đổ lỗi riêng cho ALG khi BTV/Stream/PV nền cùng giảm.\n"
            "- Trong `recent_memos_summary`, KHÔNG coi bản ghi có `is_same_period == true` (hoặc `same_period_previous_run == true`) là tuần trước, "
            "và TUYỆT ĐỐI KHÔNG tự khẳng định P0/P1 kỳ trước đã hoàn tất xác minh khi chưa có bằng chứng tường minh trong dữ liệu/`site_context`.\n\n"
            f"{playbook_text[:2500]}"
        )
        user_payload = {
            "snapshot_call_id": state.snapshot_call_id,
            "coverage_and_warnings": snapshot_data.get("coverage_and_warnings"),
            "baseline_scorecard": snapshot_data.get("baseline_scorecard"),
            "decomposition": snapshot_data.get("decomposition"),
            "anomalies_queue": [a.model_dump(mode="python") for a in state.anomalies_queue],
            "anomalies_detail": snapshot_data.get("anomalies_to_investigate"),
            "recent_memos_summary": recent_memos,
            "ui_status": {
                "pc": site_cfg.ui_layout.pc.status,
                "mob": site_cfg.ui_layout.mob.status,
            },
            "site_context_excerpt": site_ctx_text[:2000],
        }
        user_prompt = (
            "Dữ liệu nền Cấp 3 (`build_weekly_snapshot`) đã sẵn sàng dưới đây. "
            "Hãy điều tra các bất thường trọng yếu, vẽ biểu đồ cần thiết và gọi `finish_investigation` khi đủ bằng chứng:\n\n"
            + json.dumps(user_payload, ensure_ascii=False, indent=2)
        )
        return system_prompt, user_prompt

    def _build_synthesis_prompts(
        self,
        state: InvestigationState,
        site_cfg: SiteConfig,
        snapshot_data: dict[str, Any],
        recent_memos: Optional[list[dict[str, Any]]] = None,
        site_ctx_text: str = "",
    ) -> tuple[str, str]:
        period_vn = _format_period_range_vn(state.a_from, state.b_to)
        ctr_good = float(site_cfg.thresholds.ctr_good)
        ctp_good = float(site_cfg.thresholds.ctp_good)
        min_click_per_day = _extract_min_click_per_day(site_cfg)
        if isinstance(min_click_per_day, dict):
            min_cpd_label = "/".join(
                f"{dev.upper()}: {val}" for dev, val in sorted(min_click_per_day.items())
            )
        else:
            min_cpd_label = str(min_click_per_day)

        _src_type_labels = {
            "btv": "BTV",
            "alg": "ALG",
            "stream": "Luồng đọc tiếp",
            "other": "Khác",
        }
        box_lines = [
            f"- `{b.box_id}` -> {b.short_name or b.display_name} "
            f"(đầy đủ: {b.display_name}; loại nguồn: {_src_type_labels.get(str(b.source_type), str(b.source_type))})"
            for b in site_cfg.registry.boxes
        ]
        box_lines.append("- `cross_device_known` -> Cross-device (đã biết)")

        verified_devs = [
            label
            for label, st in (
                ("PC", site_cfg.ui_layout.pc.status),
                ("Mobile", site_cfg.ui_layout.mob.status),
            )
            if st == "verified"
        ]
        has_verified_ui = bool(verified_devs)
        has_retention_box = any(
            b.exit_semantics == "retention_proxy" for b in site_cfg.registry.boxes
        )
        if has_verified_ui and has_retention_box:
            verified_label = "/".join(verified_devs)
            retention_glossary_suffix = f" (trừ box giữ mạch đọc giữa bài trên {verified_label} đã xác minh)"
            retention_section5_hint = (
                f"box giữ mạch đọc trên {verified_label} đã xác minh — diễn giải tỷ lệ tiếp tục đọc "
                "nếu đã tính qua `calc`/ToolLedger, "
            )
        else:
            retention_glossary_suffix = ""
            retention_section5_hint = ""

        cov_info = snapshot_data.get("coverage_and_warnings") or {}
        cov_missing = list(cov_info.get("missing_dates") or [])
        cov_partial = list(cov_info.get("partial_dates") or [])
        cov_is_partial = bool(cov_info.get("is_partial_day") or cov_partial)
        cov_days = cov_info.get("box_days") or 14

        if cov_missing or cov_is_partial:
            data_issue_parts: list[str] = []
            if cov_missing:
                data_issue_parts.append(f"thiếu dữ liệu ngày {', '.join(str(x) for x in cov_missing)}")
            if cov_is_partial:
                p_lbl = ", ".join(str(x) for x in cov_partial) if cov_partial else "ngày cuối kỳ"
                data_issue_parts.append(
                    f"ngày {p_lbl} có dấu hiệu nạp dở / dữ liệu chưa đầy đủ"
                )
            issue_joined = "; ".join(data_issue_parts)
            coverage_section2_hint = (
                f"cảnh báo rõ bằng tiếng Việt tự nhiên rằng kho dữ liệu mới phủ {cov_days} ngày và đang {issue_joined} "
                "(KHÔNG viết tiếng Anh 'partial day' hay token kỹ thuật `is_partial_day`/`missing_dates`)"
            )
            coverage_section5_hint = (
                f"nêu rõ giới hạn dữ liệu ({issue_joined}; mới phủ {cov_days} ngày) và tạm hoãn kết luận xu hướng giảm sâu "
                "cho đến khi hoàn tất nạp bù dữ liệu đầy đủ"
            )
        else:
            coverage_section2_hint = (
                f"ghi nhận giới hạn nếu kho dữ liệu mới phủ {cov_days} ngày nên chưa đủ nền nhiều tuần"
            )
            coverage_section5_hint = (
                f"ghi nhận phạm vi dữ liệu không thiếu ngày nào trong kỳ nhưng mới phủ {cov_days} ngày"
            )

        system_prompt = (
            f"Bạn là Executive Analyst Agent (Pha 3 — Tổng hợp Memo) cho `{site_cfg.metadata.site_display_name}`.\n"
            "Hãy viết trọn bản Weekly Analyst Memo gửi lãnh đạo bằng Markdown tiếng Việt súc tích, chuẩn đọc 3 phút "
            "(phần thân từ `Headline` đến hết `Câu hỏi cần người trả lời`, trước `## Phụ lục`, tối đa ≤ 1,200 từ).\n\n"
            "### KHUNG CẤU TRÚC EXECUTIVE 7 MỤC BẮT BUỘC (giữ đúng thứ tự & tiêu đề)\n"
            f"0. Tiêu đề chính: `# Weekly Analyst Memo — {site_cfg.metadata.site_display_name} ({period_vn})`\n"
            "1. `## Headline`: Đúng **2 bullet bắt buộc** để hệ thống xuất Callout Box `#F4F7FA` chuẩn:\n"
            "   - `- [SỐ LIỆU] ...` (bức tranh chính & độ lớn `click/ngày` làm tròn số nguyên + `%`, ≤ 35 từ).\n"
            "   - `- [ƯU TIÊN HÀNH ĐỘNG] ...` (hành động ưu tiên số 1 trong tuần, ≤ 30 từ).\n"
            "2. `## Mốc neo tổng quan 60 giây`:\n"
            "   - Đặt nguyên văn placeholder `{{BASELINE_SCORECARD_TABLE}}` ngay dưới tiêu đề để hệ thống chèn bảng Scorecard 2×7 chuẩn.\n"
            "   - Ngay bên dưới bảng viết đúng **2–3 bullet siêu gọn** (≤ 30 từ/bullet): **Đầu kéo**, **Điểm nghẽn cấu trúc**, "
            f"và **Phạm vi dữ liệu** ({coverage_section2_hint}).\n"
            "3. `## Phát hiện chính` gồm đúng **3 tiểu mục**: `### Phát hiện 1: ...`, `### Phát hiện 2: ...`, `### Phát hiện 3: ...`:\n"
            "   - Phân bổ trọng tâm dựa trên bằng chứng thực: (1) Phân kỳ nền tảng / bức tranh tổng & tự phản biện ALG vs BTV/Stream/PV nền "
            "(KHÔNG quy kết riêng cho ALG khi cả BTV và ALG cùng giảm); (2) Đột biến đơn ngày (dùng leave-one-out từ `robust_summary_vi`) "
            "/ box kéo mạnh nhất theo `click_per_day_delta` & `contrib_pp`; (3) Cơ hội cấu trúc & Opportunity Sizing (kịch bản bảo thủ 25%–50% "
            "và trần lý thuyết từ `anomalies_detail`, ghi rõ là ước tính tiềm năng, không phải cam kết) trên thiết bị có UI đã xác minh.\n"
            "   - Mỗi phát hiện tối đa 3–4 bullet ngắn (≤ 40 từ/bullet; CẤM nhồi `>= 8` con số vào 1 bullet văn xuôi).\n"
            "   - Mỗi phát hiện mở đầu bằng `[SỐ LIỆU]` (chỉ gắn ở ý mở đầu chính của từng phát hiện, không lặp cơ học ở các bullet nối tiếp).\n"
            "   - Chèn trực tiếp nguyên văn `markdown_embed` từ `charts_created` trên một dòng riêng biệt (KHÔNG thêm dấu `- ` đầu dòng) vào đúng phát hiện tương ứng, kèm 1 dòng chú thích ngắn in nghiêng "
            "(không lặp nguyên văn tiêu đề xanh đã nằm trong ảnh PNG).\n"
            "   - Kết thúc mỗi phát hiện bằng câu văn 2 vế tự nhiên: `**Giả thuyết:** ... **Kiểm chứng:** ...` "
            "(cấm dùng chuỗi cụt `Ủng hộ: ... Chưa đủ: ... Kiểm chứng: ...`).\n"
            "4. `## Bảng giao việc tuần`:\n"
            "   - Đúng **1 bảng duy nhất gồm 6 cột**:\n"
            "     `| Ưu tiên | Hạng mục việc cụ thể | Bộ phận đầu mối | Tên cá nhân | Hạn chốt đề xuất | Tiêu chí xong |`\n"
            "   - Gồm **5–6 dòng** cân bằng **2 làn rõ ràng**:\n"
            "     - **Làn P0 (Điều tra & Xác minh tuần này — Thứ Ba–Thứ Tư, 2–3 dòng):** xuất log click/view theo giờ ngày đột biến & top bài chi phối "
            "(`BI / Tracking`, kèm nạp bù ngày thiếu/nạp dở nếu có); đối chiếu lịch release/tracking/biên tập & xác minh sơ đồ UI trên thiết bị chưa xác minh (`Product / Frontend`).\n"
            "     - **Làn P1/P2 (Tối ưu Sản phẩm / UX / Thuật toán vào Sprint — Thứ Sáu / Sprint tới, 2–3 dòng):** đề xuất cụ thể cho điểm nghẽn cấu trúc "
            "trên thiết bị đã xác minh UI (`RecSys / Biên tập`, `Product / Frontend`), luôn tôn trọng mọi ràng buộc doanh thu/quảng cáo trong `site_context` "
            "(cấm đề xuất xóa/giảm banner QC).\n"
            f"5. `## Đã kiểm tra nhưng không đáng lo`: **2–3 bullet ngắn** (box lưu lượng nền nhỏ `n/m`, {retention_section5_hint}"
            f"biến động nhỏ chưa bền, và {coverage_section5_hint}).\n"
            "6. `## Câu hỏi cần người trả lời`: Đúng **1–2 câu hỏi** gắn `[CẦN XÁC NHẬN]` dành riêng cho Lãnh đạo / Ban Biên tập "
            "(CẤM chép lại nguyên văn các dòng P0 trong Bảng giao việc tuần; CẤM nhồi `>= 3` con số `%` trong mục Câu hỏi).\n"
            "7. `## Phụ lục`:\n"
            "   - Dòng giải thích ký hiệu chuẩn khớp cấu hình site: "
            f"`pp = điểm phần trăm; n/m = chưa đủ ngưỡng tính biến động tuần (< {min_cpd_label} click/ngày); "
            f"ngưỡng tham chiếu: CTR ≥ {ctr_good:.2f}%, CTP ≥ {ctp_good:.2f}%{retention_glossary_suffix}. "
            "User View/Click cấp box là user-box-days, không phải người dùng độc nhất.`\n"
            "   - Khối `### Ngữ cảnh vị trí & vai trò box` (**4–5 dòng** trích ngắn từ `site_context_excerpt`): tách rõ thiết bị đã xác minh "
            "(vai trò box giữ mạch đọc, cặp đối chứng BTV/ALG, box điểm dừng cuối trang, ràng buộc banner QC) vs thiết bị chưa xác minh "
            "(ghi rõ chưa có sơ đồ giao diện được xác minh, không suy diễn vị trí, phễu hay banner trên thiết bị đó).\n"
            "   - Đặt nguyên văn placeholder `{{APPENDIX_TABLES}}` ở cuối `## Phụ lục` để hệ thống chèn trọn bảng KPI 11 cột Mobile/PC + footnotes chuẩn.\n\n"
            "### QUY TẮC VỆ SINH BỀ MẶT & KỶ LUẬT BẰNG CHỨNG\n"
            "- Tuyệt đối KHÔNG tự bịa số hoặc tính nhẩm ngoài `ToolLedger` (nếu cần số phái sinh mới, hãy gọi `calc(inputs=[...])`).\n"
            "- Số lượng `>= 10` làm tròn số nguyên (vd: `1,606 click/ngày`); tỷ lệ `%`, `pp`, tỷ số `x` giữ 2 chữ số thập phân. "
            "Sau động từ 'tăng'/'giảm' dùng số dương (Đúng: `giảm 5.60%`; Cấm: `giảm -5.60%`).\n"
            "- Trong thân bài dùng cụm `\"lượt tiếp cận box/ngày\"` thay cho `user-box-days/ngày`; chỉ giữ đúng 1 câu giải thích `user-box-days, không phải người dùng độc nhất` ở đầu Phụ lục.\n"
            "- CẤM in mã `(c-000X)`, `box_id` thô tiếng Anh, hoặc cú pháp/token kỹ thuật (`= true/false`, `==`, `[]`, `is_partial_day`, `insufficient_history`, "
            "`unknown`, `single_day_spike`, `robust_fail`, `platform_divergence`, `structural_gap`, `alg_self_critique`, `retention_proxy`, `contrib_pp`, "
            "`eligible_for_wow`, `leave_one_pair_out`, `is_caution_volume`) lên memo.\n"
            f"- Trạng thái xác minh UI: PC=`{site_cfg.ui_layout.pc.status}`, Mobile=`{site_cfg.ui_layout.mob.status}` "
            "(TUYỆT ĐỐI không suy diễn vị trí hiển thị, phễu tầng hay banner QC trên thiết bị chưa xác minh).\n"
            "- Kỷ luật đối chiếu trí nhớ xuyên kỳ (`recent_memos_summary`):\n"
            "  + Chỉ xem các bản ghi có `is_same_period == false` (khác khoảng ngày hiện tại) là memo kỳ trước/tuần trước để đối chiếu tiến độ P0/P1. "
            "Mọi bản ghi có `is_same_period == true` (hoặc `same_period_previous_run == true`) là bản chạy trước của **CHÍNH KỲ HIỆN TẠI** — "
            "TUYỆT ĐỐI KHÔNG gọi là 'tuần trước/kỳ trước' và KHÔNG đối chiếu như thể đã qua 1 tuần.\n"
            "  + TUYỆT ĐỐI KHÔNG tự khẳng định một đầu việc P0/P1 kỳ trước là 'đã hoàn tất xác minh', 'đã hoàn tất' hay 'đã xong' "
            "nếu không có xác nhận tường minh trong dữ liệu hiện tại hoặc `site_context_excerpt` "
            "(ví dụ: khi `ui_status.mob == 'unknown'`, cấm viết đã xác minh UI Mobile). "
            "Khi chưa có bằng chứng hoàn tất tường minh, chỉ ghi nhận trạng thái 'đang mở / cần tiếp tục theo dõi'.\n"
            "- Ánh xạ tên box bắt buộc:\n" + "\n".join(box_lines)
        )
        raw_anomalies = snapshot_data.get("anomalies_to_investigate")
        anomalies_for_prompt: Any = raw_anomalies
        if isinstance(raw_anomalies, dict):
            anomalies_for_prompt = dict(raw_anomalies)
            raw_opps = raw_anomalies.get("structural_gaps_and_opportunity_sizing")
            if isinstance(raw_opps, list):
                cleaned_opps: list[dict[str, Any]] = []
                for opp in raw_opps:
                    if not isinstance(opp, dict):
                        continue
                    item = dict(opp)
                    for k_cpd in (
                        "theoretical_ceiling_clicks_per_day",
                        "conservative_25_clicks_per_day",
                        "conservative_50_clicks_per_day",
                    ):
                        if isinstance(item.get(k_cpd), (int, float)):
                            item[k_cpd] = int(round(float(item[k_cpd])))
                    for k_pct in (
                        "leader_ctr_pct",
                        "laggard_ctr_pct",
                        "ctr_ratio",
                        "ctr_gap_pp",
                        "exposure_diff_pct",
                    ):
                        if isinstance(item.get(k_pct), (int, float)):
                            item[k_pct] = round(float(item[k_pct]), 2)
                    cleaned_opps.append(item)
                anomalies_for_prompt["structural_gaps_and_opportunity_sizing"] = cleaned_opps

        user_payload = {
            "site_display_name": site_cfg.metadata.site_display_name,
            "period": {
                "a_from": state.a_from,
                "a_to": state.a_to,
                "b_from": state.b_from,
                "b_to": state.b_to,
                "display_range_vn": period_vn,
            },
            "coverage_and_warnings": snapshot_data.get("coverage_and_warnings"),
            "baseline_scorecard": (snapshot_data.get("baseline_scorecard") or {}).get("rows"),
            "decomposition": snapshot_data.get("decomposition"),
            "box_kpis": _compact_box_kpis(snapshot_data),
            "anomalies_detail": anomalies_for_prompt,
            "ui_status": {
                "pc": site_cfg.ui_layout.pc.status,
                "mob": site_cfg.ui_layout.mob.status,
            },
            "thresholds": {
                "ctr_good": ctr_good,
                "ctp_good": ctp_good,
                "min_click_per_day": min_click_per_day,
            },
            "site_context_excerpt": site_ctx_text[:1800],
            "investigation_summary": state.investigation_summary,
            "anomalies_queue": [a.model_dump(mode="python") for a in state.anomalies_queue],
            "hypotheses": [h.model_dump(mode="python") for h in state.hypotheses],
            "charts_created": state.charts_created,
            "recent_memos_summary": list(recent_memos or []),
            "snapshot_call_id": state.snapshot_call_id,
        }
        user_prompt = (
            "Hãy soạn trọn bản Weekly Analyst Memo hoàn chỉnh theo đúng khung Executive 7 mục bắt buộc "
            "(dùng `{{BASELINE_SCORECARD_TABLE}}` và `{{APPENDIX_TABLES}}`, chèn đủ `markdown_embed` từ `charts_created`) "
            "từ dữ liệu nền và kết quả điều tra dưới đây. Nếu `recent_memos_summary` có dữ liệu kỳ trước khác kỳ hiện tại "
            "(`is_same_period` là `false`), hãy đối chiếu các đầu việc P0/P1 kỳ trước một cách trung thực "
            "(chỉ ghi nhận 'đang mở / cần tiếp tục theo dõi' trừ khi có bằng chứng hoàn tất tường minh trong dữ liệu/`site_context`; "
            "không coi bản ghi `is_same_period == true` là kỳ tuần trước):\n\n"
            + json.dumps(user_payload, ensure_ascii=False, indent=2)
        )
        return system_prompt, user_prompt

    def _execute_investigation_tool(
        self,
        tc: ToolCallRequest,
        state: InvestigationState,
        session: Any,
        clean_site: str,
        clean_run_id: str,
        out_base: Path,
        reminded_pending: bool,
        reminded_charts: bool = False,
    ) -> tuple[dict[str, Any], bool, bool, bool, Optional[str], str, Optional[str]]:
        """Execute one Phase 2 tool call.

        Returns: (observation_dict, finished_phase2, updated_reminded_pending, updated_reminded_charts, ledger_call_id, status, error_summary)
        """
        if tc.raw_arguments_error is not None:
            safe_raw_err = redact_secrets(tc.raw_arguments_error)
            err_msg = (
                f"Tham số JSON của tool '{tc.name}' không hợp lệ: {safe_raw_err}. "
                "Hãy gọi lại với JSON hợp lệ."
            )
            return (
                {"status": "error", "error": err_msg},
                False,
                reminded_pending,
                reminded_charts,
                None,
                "error",
                err_msg,
            )

        try:
            args = dict(tc.arguments or {})
            name = tc.name

            if name == "query_data":
                raw_sql = args.get("sql")
                if raw_sql is None or not isinstance(raw_sql, str):
                    raise TypeError("Tham số 'sql' của query_data phải là chuỗi (str).")
                raw_limit = args.get("limit", 200)
                if isinstance(raw_limit, bool):
                    raise TypeError("Tham số 'limit' của query_data phải là số nguyên (int).")
                limit = int(raw_limit)
                with session.lock:
                    res = toolkit_query_data(
                        clean_site,
                        raw_sql,
                        limit=limit,
                        ledger=session.ledger,
                        store_root=self.store_root,
                    )
                obs = res.model_dump(mode="json")
                err = res.error if res.status == "error" else ("truncated=True" if res.truncated else None)
                return obs, False, reminded_pending, reminded_charts, res.call_id, res.status, err

            if name == "calc":
                raw_expressions = args.get("expressions")
                if raw_expressions is not None and not isinstance(raw_expressions, dict):
                    raise TypeError("Tham số 'expressions' của calc phải là dict {tên: biểu_thức}.")
                raw_inputs = args.get("inputs")
                if raw_inputs is not None and not isinstance(raw_inputs, list):
                    raise TypeError("Tham số 'inputs' của calc phải là danh sách call_id (list[str]).")
                with session.lock:
                    res = toolkit_calc(
                        expression=args.get("expression"),
                        inputs=raw_inputs,
                        expressions=raw_expressions,
                        ledger=session.ledger,
                    )
                obs = res.model_dump(mode="json")
                if res.status == "ok" and isinstance(res.data, dict) and res.data.get("origin") in {"constant_only", "mixed"}:
                    obs["warning"] = (
                        "Có biểu thức bị gắn origin='constant_only' và sẽ KHÔNG được verify_numbers() chấp nhận; "
                        "hãy truyền `inputs=[call_id]` khớp đúng số từ ToolLedger."
                    )
                err = res.error if res.status == "error" else None
                return obs, False, reminded_pending, reminded_charts, res.call_id, res.status, err

            if name == "plot_chart":
                raw_top_n = args.get("top_n")
                if raw_top_n is not None:
                    if isinstance(raw_top_n, bool):
                        raise TypeError("Tham số 'top_n' của plot_chart phải là số nguyên (int).")
                    raw_top_n = int(raw_top_n)
                raw_y_fields = args.get("y_fields")
                if raw_y_fields is not None and not isinstance(raw_y_fields, list):
                    raise TypeError("Tham số 'y_fields' của plot_chart phải là danh sách chuỗi (list[str]).")
                raw_highlight_x = args.get("highlight_x")
                if raw_highlight_x is not None and not isinstance(raw_highlight_x, list):
                    raise TypeError("Tham số 'highlight_x' của plot_chart phải là danh sách chuỗi (list[str]).")
                with session.lock:
                    res = toolkit_plot_chart(
                        chart_type=args.get("chart_type"),  # type: ignore[arg-type]
                        title=str(args.get("title") or ""),
                        site_id=clean_site,
                        source_call_id=args.get("source_call_id"),
                        sql=args.get("sql"),
                        x_field=args.get("x_field"),
                        y_fields=raw_y_fields,
                        series_field=args.get("series_field"),
                        split_date=args.get("split_date"),
                        highlight_x=raw_highlight_x,
                        top_n=raw_top_n,
                        value_format=args.get("value_format", "auto"),
                        subtitle=args.get("subtitle"),
                        footnote=args.get("footnote"),
                        run_id=clean_run_id,
                        out_dir=str(out_base),
                        ledger=session.ledger,
                        store_root=self.store_root,
                        site_config_path=self.site_config_path,
                    )
                    if res.status == "ok" and isinstance(res.data, dict):
                        raw_path = res.data.get("chart_path")
                        rel_path = res.data.get("relative_path")
                        if raw_path:
                            cpath = Path(str(raw_path))
                            if rel_path:
                                session.chart_paths[str(rel_path).replace("\\", "/")] = cpath
                            session.chart_paths[cpath.name] = cpath
                        state.charts_created.append(
                            {
                                "call_id": res.call_id,
                                "chart_type": str(args.get("chart_type") or ""),
                                "title": str(args.get("title") or ""),
                                "markdown_embed": str(res.data.get("markdown_embed") or ""),
                                "chart_path": str(raw_path or ""),
                            }
                        )
                obs = res.model_dump(mode="json")
                err = res.error if res.status == "error" else None
                return obs, False, reminded_pending, reminded_charts, res.call_id, res.status, err

            if name == "finish_investigation":
                summary_findings = str(args.get("summary_findings") or "").strip()
                resolved_items = args.get("resolved_anomalies") or []
                if isinstance(resolved_items, list):
                    queue_by_id = {a.anomaly_id: a for a in state.anomalies_queue}
                    for item in resolved_items:
                        if not isinstance(item, dict):
                            continue
                        aid = str(item.get("anomaly_id") or "").strip()
                        st_val = str(item.get("status") or "verified").strip()
                        if st_val not in {"verified", "dismissed"}:
                            st_val = "verified"
                        ev_ids = [str(x) for x in (item.get("evidence_call_ids") or [])]
                        notes = str(item.get("notes") or "")
                        if aid in queue_by_id:
                            queue_by_id[aid].status = st_val  # type: ignore[assignment]
                            if ev_ids:
                                queue_by_id[aid].evidence_call_ids = ev_ids
                            if notes:
                                queue_by_id[aid].notes = notes
                        elif aid:
                            state.anomalies_queue.append(
                                AnomalyTask(
                                    anomaly_id=aid,
                                    category="ad_hoc",
                                    summary=notes or aid,
                                    status=st_val  # type: ignore[assignment]
                                    if st_val in {"verified", "dismissed"}
                                    else "verified",
                                    evidence_call_ids=ev_ids,
                                    notes=notes,
                                )
                            )

                hyp_items = args.get("hypotheses") or []
                if isinstance(hyp_items, list):
                    existing_h = {h.hypothesis_id: h for h in state.hypotheses}
                    for h in hyp_items:
                        if not isinstance(h, dict):
                            continue
                        hid = str(h.get("hypothesis_id") or f"h-{len(state.hypotheses) + 1}").strip()
                        stmt = str(h.get("statement") or "").strip()
                        if not stmt:
                            continue
                        verdict = str(h.get("verdict") or "open").strip()
                        if verdict not in {"open", "supported", "refuted", "needs_human_confirm"}:
                            verdict = "open"
                        rec = HypothesisRecord(
                            hypothesis_id=hid,
                            statement=stmt,
                            supporting_call_ids=[str(x) for x in (h.get("supporting_call_ids") or [])],
                            counter_evidence_call_ids=[str(x) for x in (h.get("counter_evidence_call_ids") or [])],
                            verdict=verdict,  # type: ignore[arg-type]
                        )
                        if hid in existing_h:
                            idx = state.hypotheses.index(existing_h[hid])
                            state.hypotheses[idx] = rec
                        else:
                            state.hypotheses.append(rec)
                            existing_h[hid] = rec

                # Remind once if critical anomalies are still pending and budget permits
                pending_critical = [
                    a.anomaly_id
                    for a in state.anomalies_queue
                    if a.status == "pending" and a.category in _CRITICAL_ANOMALY_CATEGORIES
                ]
                if pending_critical and not reminded_pending and state.turn_count < state.max_turns - 1:
                    charts_note = (
                        f" Lưu ý bạn cũng mới có {len(state.charts_created)}/{state.min_charts} biểu đồ bắt buộc — "
                        "hãy kết hợp chạy `query_data` + `plot_chart` trước khi chốt."
                        if len(state.charts_created) < state.min_charts
                        else ""
                    )
                    return (
                        {
                            "status": "pending_anomalies",
                            "pending_anomaly_ids": pending_critical,
                            "message": (
                                f"Vẫn còn bất thường trọng yếu chưa xử lý: {pending_critical}. "
                                "Hãy kiểm tra thêm bằng `query_data` hoặc đánh dấu rõ `verified`/`dismissed` kèm bằng chứng rồi gọi `finish_investigation` lại."
                                f"{charts_note}"
                            ),
                        },
                        False,
                        True,
                        reminded_charts,
                        None,
                        "needs_confirmation",
                        f"pending_critical={pending_critical}",
                    )

                # Remind once (independently of reminded_pending) if fewer than min_charts charts have been created
                if (
                    len(state.charts_created) < state.min_charts
                    and not reminded_charts
                    and state.turn_count < state.max_turns - 1
                ):
                    missing_count = state.min_charts - len(state.charts_created)
                    critical_tasks = [
                        a
                        for a in state.anomalies_queue
                        if a.category in _CRITICAL_ANOMALY_CATEGORIES
                    ]
                    has_query_ok = any(
                        t.phase == "investigate"
                        and t.tool_name == "query_data"
                        and t.status == "ok"
                        for t in state.traces
                    )
                    unqueried_mass_dismiss = (
                        bool(critical_tasks)
                        and all(a.status == "dismissed" for a in critical_tasks)
                        and not has_query_ok
                    )
                    dismiss_warning = (
                        " Đồng thời bạn đang đánh dấu `dismissed` toàn bộ bất thường trọng yếu khi chưa chạy `query_data` kiểm tra chuỗi ngày — "
                        "hãy truy vấn `box_daily` bằng `query_data` để kiểm chứng trước."
                        if unqueried_mass_dismiss
                        else ""
                    )
                    return (
                        {
                            "status": "needs_more_charts",
                            "charts_created_count": len(state.charts_created),
                            "min_charts": state.min_charts,
                            "missing_charts_count": missing_count,
                            "unqueried_mass_dismiss": unqueried_mass_dismiss,
                            "message": (
                                f"Hiện mới tạo {len(state.charts_created)}/{state.min_charts} biểu đồ bắt buộc.{dismiss_warning} "
                                f"Hãy gọi `query_data` + `plot_chart` (hoặc `plot_chart(sql=...)` trực tiếp) để tạo thêm ít nhất {missing_count} biểu đồ takeaway "
                                "(lưu ý quy tắc XOR: chỉ truyền `source_call_id` từ `query_data` HOẶC `sql`, KHÔNG truyền `source_call_id` của `build_weekly_snapshot` "
                                "và KHÔNG truyền đồng thời cả hai), sau đó gọi `finish_investigation` lại."
                            ),
                        },
                        False,
                        reminded_pending,
                        True,
                        None,
                        "needs_confirmation",
                        f"charts_created={len(state.charts_created)} < min_charts={state.min_charts}",
                    )

                state.investigation_summary = summary_findings or "Hoàn tất điều tra Pha 2."
                return (
                    {"status": "ok", "message": "Đã chốt kết quả điều tra Pha 2."},
                    True,
                    reminded_pending,
                    reminded_charts,
                    None,
                    "ok",
                    None,
                )

            return (
                {"status": "error", "error": f"Tool không được hỗ trợ trong Pha 2: '{name}'."},
                False,
                reminded_pending,
                reminded_charts,
                None,
                "error",
                f"Unsupported tool: {name}",
            )
        except (TypeError, ValueError, KeyError, RuntimeError) as exc:
            safe_err = redact_secrets(str(exc))
            return (
                {"status": "error", "error": safe_err},
                False,
                reminded_pending,
                reminded_charts,
                None,
                "error",
                safe_err,
            )

    def run(
        self,
        site_id: str,
        a_from: str,
        a_to: str,
        b_from: str,
        b_to: str,
        *,
        run_id: Optional[str] = None,
        out_dir: Union[Path, str] = "out",
        max_turns: int = 8,
        max_revisions: int = 2,
        token_budget: int = 120_000,
        min_charts: int = 0,
        ingest_dir: Optional[Union[Path, str]] = None,
        export_docx: bool = True,
        session_id: Optional[str] = None,
        exclude_same_period: bool = False,
        require_executive_structure: bool = True,
        transform_spec: Optional[Union[Path, str]] = None,
    ) -> RunOutcome:
        """Execute full 4-phase bounded agent pipeline and return RunOutcome."""
        clean_site = ""
        clean_run_id = ""
        sid = session_id.strip() if (session_id and session_id.strip()) else f"agent-{uuid4().hex[:8]}"

        try:
            clean_site = _validate_site_id(site_id)
            default_run_id = f"{clean_site}_memo_{a_from.replace('-', '')}_{b_to.replace('-', '')}"
            clean_run_id = _validate_run_id(run_id) if (run_id and run_id.strip()) else _validate_run_id(default_run_id)
            site_cfg = self._load_site_cfg(clean_site)

            out_base = Path(out_dir)
            if not out_base.is_absolute():
                out_base = self.root_dir / out_base
            run_dir = out_base / clean_run_id
            audit_dir = run_dir / "audit"
            audit_dir.mkdir(parents=True, exist_ok=True)

            # Pha 0: Optional safe ingest + isolated session reset
            if ingest_dir is not None or transform_spec is not None:
                t0 = time.perf_counter()
                safe_dir = (
                    _resolve_safe_ingest_dir(ingest_dir, self.root_dir)
                    if ingest_dir is not None
                    else None
                )
                spec_path: Optional[Path] = None
                if transform_spec is not None:
                    spec_path = Path(transform_spec)
                    if not spec_path.is_absolute():
                        spec_path = self.root_dir / spec_path
                    if not spec_path.is_file():
                        raise FileNotFoundError(f"Không tìm thấy RawTransformSpec: '{transform_spec}'.")
                ingest_to_csv(
                    clean_site,
                    data_dir=safe_dir,
                    store_root=self.store_root,
                    site_config=site_cfg,
                    allowed_data_root=self.root_dir / "data",
                    transform_spec=spec_path,
                )
                ingest_ms = (time.perf_counter() - t0) * 1000.0
            else:
                ingest_ms = None

            session = self.session_manager.reset(sid)
            state = InvestigationState(
                session_id=sid,
                site_id=clean_site,
                run_id=clean_run_id,
                a_from=a_from,
                a_to=a_to,
                b_from=b_from,
                b_to=b_to,
                phase="prepare",
                max_turns=max(1, int(max_turns)),
                min_charts=max(0, int(min_charts)),
                max_revisions=max(0, int(max_revisions)),
                token_budget=max(1000, int(token_budget)),
            )
            if ingest_ms is not None:
                state.traces.append(
                    AgentTurnTrace(
                        phase="prepare",
                        turn_index=0,
                        tool_name="ingest_data",
                        status="ok",
                        duration_ms=round(ingest_ms, 2),
                    )
                )

            # Pha 1: Deterministic preparation (0 LLM tokens)
            t_prep = time.perf_counter()
            schema_res = toolkit_get_schema(
                clean_site,
                ledger=None,
                store_root=self.store_root,
                site_config_path=self.site_config_path,
            )
            ctx_res = toolkit_get_site_context(
                clean_site,
                ledger=None,
                site_context_dir=self.site_context_dir,
                sites_config_dir=(
                    self.site_config_path.parent if self.site_config_path is not None else None
                ),
            )
            current_period = {
                "a_from": a_from,
                "a_to": a_to,
                "b_from": b_from,
                "b_to": b_to,
            }
            recent_res = toolkit_get_recent_memos(
                clean_site,
                limit=2,
                out_dir=out_base,
                ledger=None,
                exclude_run_id=clean_run_id,
                current_period=current_period,
                exclude_same_period=exclude_same_period,
            )
            with session.lock:
                snap_res = toolkit_build_weekly_snapshot(
                    clean_site,
                    a_from,
                    a_to,
                    b_from,
                    b_to,
                    ledger=session.ledger,
                    store_root=self.store_root,
                    site_config_path=self.site_config_path,
                )
            prep_ms = (time.perf_counter() - t_prep) * 1000.0
            if snap_res.status != "ok" or not isinstance(snap_res.data, dict):
                raise RuntimeError(f"build_weekly_snapshot thất bại: {snap_res.error}")

            state.snapshot_call_id = snap_res.call_id
            state.anomalies_queue = _populate_anomalies_queue(snap_res.data)
            state.traces.append(
                AgentTurnTrace(
                    phase="prepare",
                    turn_index=0,
                    tool_name="build_weekly_snapshot",
                    ledger_call_id=snap_res.call_id,
                    status="ok",
                    duration_ms=round(prep_ms, 2),
                )
            )
            session.plan_state["phase"] = "prepare"
            session.plan_state["snapshot_call_id"] = snap_res.call_id

            site_ctx_text = (
                str(ctx_res.data.get("content") or "")
                if (ctx_res.status == "ok" and isinstance(ctx_res.data, dict))
                else ""
            )
            recent_memos = (
                list(recent_res.data.get("memos") or [])
                if (recent_res.status == "ok" and isinstance(recent_res.data, dict))
                else []
            )
            _ = schema_res  # Verified available in Pha 1

            # Pha 2: Bounded Investigation Loop
            state.phase = "investigate"
            session.plan_state["phase"] = "investigate"
            inv_sys, inv_user = self._build_investigation_prompts(
                state,
                site_cfg,
                site_ctx_text,
                recent_memos,
                snap_res.data,
            )
            inv_messages: list[dict[str, Any]] = [{"role": "user", "content": inv_user}]
            reminded_pending = False
            reminded_charts = False

            while (
                state.turn_count < state.max_turns
                and state.token_usage["total_tokens"] < state.token_budget
            ):
                t_turn = time.perf_counter()
                resp = self.llm_client.chat_with_tools(
                    inv_messages,
                    INVESTIGATION_TOOLS,
                    system_prompt=inv_sys,
                )
                turn_ms = (time.perf_counter() - t_turn) * 1000.0
                turn_tokens = self._add_tokens(state, resp)
                state.turn_count += 1
                inv_messages.append(_assistant_msg_dict(resp))

                if not resp.tool_calls:
                    pending_critical = [
                        a.anomaly_id
                        for a in state.anomalies_queue
                        if a.status == "pending" and a.category in _CRITICAL_ANOMALY_CATEGORIES
                    ]
                    is_empty_text = not resp.content.strip()
                    if (
                        (is_empty_text or pending_critical)
                        and not reminded_pending
                        and state.turn_count < state.max_turns - 1
                    ):
                        reminded_pending = True
                        reasons: list[str] = []
                        if is_empty_text:
                            reasons.append("phản hồi trước đó rỗng và không gọi công cụ nào")
                        if pending_critical:
                            reasons.append(f"còn bất thường trọng yếu chưa xử lý: {pending_critical}")
                        err_sum = "; ".join(reasons)
                        state.traces.append(
                            AgentTurnTrace(
                                phase="investigate",
                                turn_index=state.turn_count,
                                tool_name=None,
                                status="needs_confirmation",
                                error_summary=err_sum,
                                tokens=turn_tokens,
                                duration_ms=round(turn_ms, 2),
                            )
                        )
                        pending_note = (
                            f" Các bất thường trọng yếu đang chờ xử lý: {pending_critical}."
                            if pending_critical
                            else ""
                        )
                        charts_note = (
                            f" Hiện cũng mới tạo {len(state.charts_created)}/{state.min_charts} biểu đồ bắt buộc."
                            if len(state.charts_created) < state.min_charts
                            else ""
                        )
                        inv_messages.append(
                            {
                                "role": "user",
                                "content": (
                                    f"Pha 2 điều tra chưa được chốt rõ ràng vì {err_sum}.{pending_note}{charts_note} "
                                    "Hãy gọi công cụ (`query_data`, `calc`, `plot_chart`) để kiểm chứng "
                                    "hoặc gọi `finish_investigation` kèm trạng thái xử lý (`verified`/`dismissed`) "
                                    "để hoàn tất Pha 2."
                                ),
                            }
                        )
                        continue

                    if (
                        len(state.charts_created) < state.min_charts
                        and not reminded_charts
                        and state.turn_count < state.max_turns - 1
                    ):
                        reminded_charts = True
                        missing_count = state.min_charts - len(state.charts_created)
                        err_sum = f"charts_created={len(state.charts_created)} < min_charts={state.min_charts}"
                        state.traces.append(
                            AgentTurnTrace(
                                phase="investigate",
                                turn_index=state.turn_count,
                                tool_name=None,
                                status="needs_confirmation",
                                error_summary=err_sum,
                                tokens=turn_tokens,
                                duration_ms=round(turn_ms, 2),
                            )
                        )
                        inv_messages.append(
                            {
                                "role": "user",
                                "content": (
                                    f"Pha 2 chưa đủ biểu đồ bắt buộc (hiện có {len(state.charts_created)}/{state.min_charts}). "
                                    f"Hãy gọi `query_data` + `plot_chart` (hoặc `plot_chart(sql=...)` trực tiếp) để tạo thêm ít nhất {missing_count} biểu đồ takeaway "
                                    "(chỉ truyền `source_call_id` từ `query_data` HOẶC `sql`, không truyền cả hai), rồi gọi `finish_investigation`."
                                ),
                            }
                        )
                        continue

                    state.traces.append(
                        AgentTurnTrace(
                            phase="investigate",
                            turn_index=state.turn_count,
                            tool_name=None,
                            status="ok",
                            tokens=turn_tokens,
                            duration_ms=round(turn_ms, 2),
                        )
                    )
                    if resp.content.strip() and not state.investigation_summary:
                        state.investigation_summary = resp.content.strip()
                    break

                finished_phase2 = False
                for idx, tc in enumerate(resp.tool_calls):
                    t_tool = time.perf_counter()
                    obs, done_flag, reminded_pending, reminded_charts, ledger_cid, st_val, err_sum = (
                        self._execute_investigation_tool(
                            tc,
                            state,
                            session,
                            clean_site,
                            clean_run_id,
                            out_base,
                            reminded_pending,
                            reminded_charts,
                        )
                    )
                    tool_ms = (time.perf_counter() - t_tool) * 1000.0
                    state.traces.append(
                        AgentTurnTrace(
                            phase="investigate",
                            turn_index=state.turn_count,
                            tool_name=tc.name,
                            tool_call_id=tc.id,
                            ledger_call_id=ledger_cid,
                            status=st_val,
                            error_summary=redact_secrets(err_sum) if err_sum else None,
                            tokens=turn_tokens if idx == 0 else 0,
                            duration_ms=round(turn_ms + tool_ms if idx == 0 else tool_ms, 2),
                        )
                    )
                    inv_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "content": json.dumps(obs, ensure_ascii=False),
                        }
                    )
                    if done_flag:
                        finished_phase2 = True

                if finished_phase2:
                    break

            # Pha 3: Executive Synthesis & Hard-Gate Self-Repair Loop
            state.phase = "synthesize"
            session.plan_state["phase"] = "synthesize"
            synth_sys, synth_user = self._build_synthesis_prompts(
                state,
                site_cfg,
                snap_res.data,
                recent_memos,
                site_ctx_text=site_ctx_text,
            )
            synth_messages: list[dict[str, Any]] = [{"role": "user", "content": synth_user}]
            draft_paths: list[str] = []

            ledger_path = audit_dir / "tool_ledger.json"
            trace_path = audit_dir / "agent_trace.json"

            for attempt_idx in range(state.max_revisions + 1):
                if state.token_usage["total_tokens"] >= state.token_budget:
                    break

                state.phase = "synthesize"
                draft_text = ""
                for _helper_step in range(3):
                    t_syn = time.perf_counter()
                    resp = self.llm_client.chat_with_tools(
                        synth_messages,
                        SYNTHESIS_TOOLS,
                        system_prompt=synth_sys,
                    )
                    syn_ms = (time.perf_counter() - t_syn) * 1000.0
                    syn_tokens = self._add_tokens(state, resp)
                    synth_messages.append(_assistant_msg_dict(resp))

                    if resp.tool_calls:
                        for idx, tc in enumerate(resp.tool_calls):
                            if tc.raw_arguments_error is not None:
                                safe_raw_err = redact_secrets(tc.raw_arguments_error)
                                err_s = (
                                    f"Tham số JSON của tool '{tc.name}' không hợp lệ: {safe_raw_err}. "
                                    "Hãy gọi lại với JSON hợp lệ."
                                )
                                obs = {"status": "error", "error": err_s}
                                l_cid = None
                                st_v = "error"
                            elif tc.name == "calc":
                                try:
                                    args = dict(tc.arguments or {})
                                    raw_expressions = args.get("expressions")
                                    if raw_expressions is not None and not isinstance(raw_expressions, dict):
                                        raise TypeError(
                                            "Tham số 'expressions' của calc phải là dict {tên: biểu_thức}."
                                        )
                                    raw_inputs = args.get("inputs")
                                    if raw_inputs is not None and not isinstance(raw_inputs, list):
                                        raise TypeError(
                                            "Tham số 'inputs' của calc phải là danh sách call_id (list[str])."
                                        )
                                    with session.lock:
                                        c_res = toolkit_calc(
                                            expression=args.get("expression"),
                                            inputs=raw_inputs,
                                            expressions=raw_expressions,
                                            ledger=session.ledger,
                                        )
                                    obs = c_res.model_dump(mode="json")
                                    if (
                                        c_res.status == "ok"
                                        and isinstance(c_res.data, dict)
                                        and c_res.data.get("origin") in {"constant_only", "mixed"}
                                    ):
                                        obs["warning"] = (
                                            "Có biểu thức bị gắn origin='constant_only' và sẽ KHÔNG được verify_numbers() chấp nhận; "
                                            "hãy truyền `inputs=[call_id]` khớp đúng số từ ToolLedger."
                                        )
                                    l_cid = c_res.call_id
                                    st_v = c_res.status
                                    err_s = c_res.error
                                except (TypeError, ValueError, KeyError, RuntimeError) as exc:
                                    err_s = redact_secrets(str(exc))
                                    obs = {"status": "error", "error": err_s}
                                    l_cid = None
                                    st_v = "error"
                            else:
                                obs = {"status": "error", "error": f"Chỉ hỗ trợ `calc` trong Pha 3, không hỗ trợ '{tc.name}'."}
                                l_cid = None
                                st_v = "error"
                                err_s = obs["error"]
                            state.traces.append(
                                AgentTurnTrace(
                                    phase="synthesize",
                                    turn_index=attempt_idx + 1,
                                    tool_name=tc.name,
                                    tool_call_id=tc.id,
                                    ledger_call_id=l_cid,
                                    status=st_v,
                                    error_summary=redact_secrets(err_s) if err_s else None,
                                    tokens=syn_tokens if idx == 0 else 0,
                                    duration_ms=round(syn_ms, 2) if idx == 0 else 0.0,
                                )
                            )
                            synth_messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": tc.id,
                                    "name": tc.name,
                                    "content": json.dumps(obs, ensure_ascii=False),
                                }
                            )
                        continue

                    state.traces.append(
                        AgentTurnTrace(
                            phase="synthesize",
                            turn_index=attempt_idx + 1,
                            tool_name=None,
                            status="ok",
                            tokens=syn_tokens,
                            duration_ms=round(syn_ms, 2),
                        )
                    )
                    draft_text = resp.content.strip()
                    break

                # If all helper calc steps were consumed (or model returned empty text),
                # perform one final tool-free turn so the LLM emits the full revised Markdown.
                if not draft_text and state.token_usage["total_tokens"] < state.token_budget:
                    synth_messages.append(
                        {
                            "role": "user",
                            "content": (
                                "Đã hoàn tất các bước gọi `calc` hỗ trợ trong Pha 3. "
                                "KHÔNG gọi thêm tool; hãy xuất ngay toàn văn Weekly Analyst Memo "
                                "dạng Markdown đầy đủ (giữ nguyên các placeholder bảng bắt buộc)."
                            ),
                        }
                    )
                    t_syn = time.perf_counter()
                    resp = self.llm_client.chat_with_tools(
                        synth_messages,
                        [],
                        system_prompt=synth_sys,
                    )
                    syn_ms = (time.perf_counter() - t_syn) * 1000.0
                    syn_tokens = self._add_tokens(state, resp)
                    synth_messages.append(_assistant_msg_dict(resp))
                    state.traces.append(
                        AgentTurnTrace(
                            phase="synthesize",
                            turn_index=attempt_idx + 1,
                            tool_name=None,
                            status="ok",
                            tokens=syn_tokens,
                            duration_ms=round(syn_ms, 2),
                        )
                    )
                    draft_text = resp.content.strip()

                candidate_md = assemble_memo_markdown(draft_text, snap_res.data)

                # Hard Gate verification & publication via shared publish module
                state.phase = "verify"
                t_ver = time.perf_counter()
                draft_num = attempt_idx + 1
                with session.lock:
                    pub_res = evaluate_and_publish_memo(
                        candidate_md,
                        site_id=clean_site,
                        run_id=clean_run_id,
                        run_dir=run_dir,
                        ledger=session.ledger,
                        site_cfg=site_cfg,
                        chart_map=dict(session.chart_paths),
                        attempt=draft_num,
                        max_attempts=state.max_revisions,
                        export_docx=export_docx,
                        force_export=False,
                        root_dir=self.root_dir,
                        period=current_period,
                        require_executive_structure=require_executive_structure,
                    )
                ver_ms = (time.perf_counter() - t_ver) * 1000.0

                if pub_res["status"] == "ok":
                    state.traces.append(
                        AgentTurnTrace(
                            phase="verify",
                            turn_index=draft_num,
                            tool_name="save_memo_gate",
                            status="ok",
                            duration_ms=round(ver_ms, 2),
                        )
                    )
                    state.phase = "published"
                    session.plan_state["phase"] = "published"
                    _save_agent_trace(state, trace_path)
                    return RunOutcome(
                        status="published",
                        exit_code=0,
                        site_id=clean_site,
                        run_id=clean_run_id,
                        session_id=sid,
                        memo_md_path=pub_res["memo_md_path"],
                        memo_docx_path=pub_res["memo_docx_path"],
                        agent_trace_path=str(trace_path),
                        run_summary_path=pub_res["run_summary_path"],
                        tool_ledger_path=pub_res["tool_ledger_path"],
                        draft_paths=draft_paths,
                        state=state,
                    )

                # Hard Gate FAILED -> draft_v{k}.md only, never memo.md / memo.docx
                if pub_res.get("draft_md_path"):
                    draft_paths.append(str(pub_res["draft_md_path"]))
                check_report = pub_res["verify_numbers"]
                style_warnings = pub_res["style_warnings"]

                err_summary = (
                    f"unmatched={len(check_report.get('unmatched') or [])}, "
                    f"semantic={len(check_report.get('semantic_mismatches') or [])}, "
                    f"style={len(style_warnings)}"
                )
                state.traces.append(
                    AgentTurnTrace(
                        phase="verify",
                        turn_index=draft_num,
                        tool_name="save_memo_gate",
                        status="needs_revision",
                        error_summary=err_summary,
                        duration_ms=round(ver_ms, 2),
                    )
                )

                if pub_res["status"] == "needs_revision" and state.revision_count < state.max_revisions:
                    state.revision_count += 1
                    feedback = {
                        "status": "needs_revision",
                        "attempt": draft_num,
                        "max_revisions": state.max_revisions,
                        "unmatched_numbers": check_report.get("unmatched") or [],
                        "semantic_mismatches": check_report.get("semantic_mismatches") or [],
                        "style_warnings": style_warnings,
                        "revision_hint": pub_res["revision_hint"],
                        "instruction": (
                            "Bản nháp bị chặn bởi Hard Gate (chưa xuất memo.docx). "
                            "Hãy sửa triệt để toàn bộ số sai/sai ngữ nghĩa bảng và cảnh báo lint trên "
                            "(bao gồm bổ sung đầy đủ các mục cấu trúc Executive bị thiếu và loại bỏ mọi token kỹ thuật nếu có). "
                            "Có thể gọi `calc(inputs=[...])` nếu thiếu phép tính phái sinh hợp lệ (CẤM gọi `calc` hằng số giả `constant_only`). "
                            "Trả về toàn văn Markdown đã sửa."
                        ),
                    }
                    synth_messages.append(
                        {
                            "role": "user",
                            "content": json.dumps(feedback, ensure_ascii=False, indent=2),
                        }
                    )
                else:
                    break

            # Exhausted revisions -> Escalate cleanly to needs_human_review (NO memo.md / memo.docx)
            state.phase = "needs_human_review"
            session.plan_state["phase"] = "needs_human_review"
            _save_agent_trace(state, trace_path)
            return RunOutcome(
                status="needs_human_review",
                exit_code=2,
                site_id=clean_site,
                run_id=clean_run_id,
                session_id=sid,
                memo_md_path=None,
                memo_docx_path=None,
                agent_trace_path=str(trace_path),
                run_summary_path=None,
                tool_ledger_path=str(ledger_path) if ledger_path.exists() else None,
                draft_paths=draft_paths,
                state=state,
            )

        except Exception as exc:
            safe_err = redact_secrets(str(exc))
            return RunOutcome(
                status="error",
                exit_code=1,
                site_id=clean_site or str(site_id),
                run_id=clean_run_id or str(run_id or ""),
                session_id=sid,
                error=safe_err,
            )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="report-agent-run",
        description="Chạy Bounded Analyst Agent Cấp 4 độc lập (không cần IDE/MCP Host).",
    )
    parser.add_argument("--site", required=True, help="Mã site (vd: thanhnien).")
    parser.add_argument("--a-from", required=True, help="Ngày bắt đầu kỳ A (YYYY-MM-DD).")
    parser.add_argument("--a-to", required=True, help="Ngày kết thúc kỳ A (YYYY-MM-DD).")
    parser.add_argument("--b-from", required=True, help="Ngày bắt đầu kỳ B (YYYY-MM-DD).")
    parser.add_argument("--b-to", required=True, help="Ngày kết thúc kỳ B (YYYY-MM-DD).")
    parser.add_argument("--run-id", default=None, help="Tên thư mục kỳ chạy tùy chọn.")
    parser.add_argument("--out-dir", default="out", help="Thư mục đầu ra (mặc định: out).")
    parser.add_argument("--max-turns", type=int, default=8, help="Số lượt điều tra tối đa Pha 2 (mặc định: 8).")
    parser.add_argument("--max-revisions", type=int, default=2, help="Số vòng tự sửa tối đa Pha 3 (mặc định: 2).")
    parser.add_argument(
        "--token-budget",
        type=int,
        default=250_000,
        help="Ngân sách token tối đa (mặc định CLI: 250000).",
    )
    parser.add_argument(
        "--min-charts",
        type=int,
        default=2,
        help="Số biểu đồ tối thiểu cần tạo ở Pha 2 trước khi chốt điều tra (mặc định CLI: 2; đặt 0 để tắt).",
    )
    parser.add_argument("--ingest-dir", default=None, help="Thư mục dữ liệu thô trong data/ để nạp trước khi chạy.")
    parser.add_argument(
        "--transform",
        default=None,
        help="Đường dẫn YAML RawTransformSpec để chuẩn hóa file thô trước khi chạy (mặc định tự dùng knowledge/transforms/<site>.yaml nếu có và có --ingest-dir).",
    )
    parser.add_argument("--no-docx", action="store_true", help="Chỉ xuất memo.md, không render memo.docx.")
    parser.add_argument(
        "--include-same-period",
        action="store_true",
        help="Giữ lại các bản memo cùng khoảng ngày trong recent_memos (mặc định CLI lọc bỏ bản trùng kỳ).",
    )
    return parser


def main(
    argv: Optional[Sequence[str]] = None,
    *,
    llm_client: Optional[BaseLLMClient] = None,
) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        client = llm_client if llm_client is not None else create_llm_client_from_env()
        runner = AnalystAgentRunner(client)
        outcome = runner.run(
            site_id=args.site,
            a_from=args.a_from,
            a_to=args.a_to,
            b_from=args.b_from,
            b_to=args.b_to,
            run_id=args.run_id,
            out_dir=args.out_dir,
            max_turns=args.max_turns,
            max_revisions=args.max_revisions,
            token_budget=args.token_budget,
            min_charts=args.min_charts,
            ingest_dir=args.ingest_dir,
            transform_spec=args.transform,
            export_docx=not bool(args.no_docx),
            exclude_same_period=not bool(args.include_same_period),
        )
    except Exception as exc:
        err_payload = {"status": "error", "exit_code": 1, "error": redact_secrets(str(exc))}
        print(json.dumps(err_payload, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1

    summary = outcome.model_dump(mode="json", exclude={"state"})
    print(redact_secrets(json.dumps(summary, ensure_ascii=False, indent=2)))
    return int(outcome.exit_code)


if __name__ == "__main__":
    raise SystemExit(main())
