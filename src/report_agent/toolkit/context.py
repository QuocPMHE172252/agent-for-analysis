"""Static site context loader (markdown override with YAML fallback, zero period figures)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional, Union

from report_agent.data.local_provider import load_site_config
from report_agent.schemas import SiteConfig
from report_agent.toolkit.envelope import (
    ToolLedger,
    ToolResult,
    get_standard_caveats,
    sanitize_json_value,
)

_SITE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_KNOWLEDGE_DIR = Path(__file__).resolve().parents[3] / "knowledge"
_DEFAULT_SITE_CONTEXT_DIR = _KNOWLEDGE_DIR / "site_context"
_DEFAULT_SITES_CONFIG_DIR = _KNOWLEDGE_DIR / "sites"


def _finalize(result: ToolResult, ledger: Optional[ToolLedger]) -> ToolResult:
    if ledger is not None:
        ledger.record(result)
    return result


def _render_yaml_summary_md(cfg: SiteConfig) -> str:
    """Render static site configuration to Vietnamese Markdown without any period figures."""
    lines: list[str] = [
        f"# Ngữ cảnh tĩnh site: {cfg.metadata.site_display_name} (`{cfg.metadata.site_id}`)",
        "",
        f"- **Layout version:** `{cfg.metadata.layout_version}`",
        f"- **Prefix trang detail:** `{cfg.metadata.detail_prefix_label or 'n/a'}`",
        "- *(Tự động tổng hợp từ cấu hình tĩnh YAML vì chưa có file `knowledge/site_context/<site_id>.md`.)*",
        "",
        "## 1. Sơ đồ UI PC",
    ]
    pc = cfg.ui_layout.pc
    if pc.status == "verified":
        lines.append(f"- **Trạng thái:** `verified` (nguồn: `{pc.source_doc or 'n/a'}`)")
        for tier in pc.tiers:
            boxes_str = ", ".join(f"`{b}`" for b in tier.boxes)
            lines.append(
                f"- **Tầng {tier.tier} — {tier.zone}:** {tier.description} Box: {boxes_str}. Định dạng: {tier.format_summary}."
            )
        if pc.ad_band is not None:
            constraint = " (ràng buộc doanh thu — KHÔNG đề xuất xóa/giảm banner)" if pc.ad_band.protected_by_revenue_constraint else ""
            lines.append(
                f"- **Dải banner QC:** {pc.ad_band.banner_count} banner giữa tầng {pc.ad_band.between_tiers}{constraint}: {pc.ad_band.description}"
            )
        for pair in pc.funnel_pairs:
            lines.append(
                f"- **Cặp phễu:** `{pair.upstream_box}` → `{pair.downstream_box}` ({pair.description})"
            )
        for note in pc.conditional_notes:
            lines.append(f"- **Lưu ý hiển thị có điều kiện:** {note}")
    else:
        lines.append(f"- **Trạng thái:** `{pc.status}` — tắt claim về layout/funnel/ad-band trên PC. {pc.notes}")

    lines.extend(["", "## 2. Sơ đồ UI Mobile"])
    mob = cfg.ui_layout.mob
    lines.append(f"- **Trạng thái:** `{mob.status}`")
    if mob.status == "unknown":
        lines.append(
            f"- **Cảnh báo:** {mob.notes or 'Chưa xác minh sơ đồ UI Mobile — KHÔNG kết luận về vị trí/banner/phễu trên Mobile (chỉ nêu dưới dạng câu hỏi).'}"
        )

    lines.extend(["", "## 3. Vai trò các box đã đăng ký"])
    for box in cfg.registry.boxes:
        lines.append(
            f"- **`{box.box_id}`** ({box.display_name}): `source_type={box.source_type}`, "
            f"`group={box.group}`, `exit_semantics={box.exit_semantics}`, "
            f"`allow_partial_days={box.allow_partial_days}`"
        )

    th = cfg.thresholds
    lines.extend(
        [
            "",
            "## 4. Ngưỡng tham khảo tĩnh",
            f"- CTR tốt: `>= {th.ctr_good}%`; CTP tốt: `>= {th.ctp_good}%`; biên sát ngưỡng: `±{th.near_threshold_margin_pct}%`.",
            f"- Ngưỡng tối thiểu tính Depth: `{th.min_clicks_for_depth}` click.",
            f"- Ngưỡng biến động đáng kể (`material_wow_pct`): `{th.material_wow_pct}%`; mover tối thiểu: `{th.mover_min_abs_contrib_pp}pp`.",
            f"- Ngưỡng tối thiểu tính WoW PC: `{th.min_volume_for_wow['pc'].min_click_per_day}` click/ngày (`{th.min_volume_for_wow['pc'].min_click_w1}` click/W1).",
            f"- Ngưỡng tối thiểu tính WoW Mobile: `{th.min_volume_for_wow['mob'].min_click_per_day}` click/ngày (`{th.min_volume_for_wow['mob'].min_click_w1}` click/W1).",
        ]
    )
    return "\n".join(lines) + "\n"


def get_site_context(
    site_id: str,
    *,
    ledger: Optional[ToolLedger] = None,
    site_context_dir: Optional[Union[Path, str]] = None,
    sites_config_dir: Optional[Union[Path, str]] = None,
) -> ToolResult:
    """Return static site context from knowledge/site_context/<site>.md, falling back to YAML summary."""
    call_id = ledger.next_call_id() if ledger is not None else "c-0001"
    clean_site = str(site_id).strip()
    params = {"site_id": clean_site}
    definitions = [
        "Ưu tiên đọc knowledge/site_context/<site_id>.md; nếu chưa có sẽ tổng hợp tĩnh từ knowledge/sites/<site_id>.yaml.",
        "Chỉ chứa thông tin tĩnh (UI, vai trò box, ngưỡng tham khảo), KHÔNG chứa số liệu của kỳ báo cáo nào.",
    ]
    caveats = get_standard_caveats()

    if not _SITE_ID_RE.match(clean_site):
        return _finalize(
            ToolResult(
                status="error",
                call_id=call_id,
                tool="get_site_context",
                params=params,
                error=f"site_id không hợp lệ '{site_id}'. Chỉ chấp nhận chữ thường, số, '-' và '_'.",
                definitions=definitions,
                caveats=caveats,
            ),
            ledger,
        )

    ctx_dir = Path(site_context_dir) if site_context_dir is not None else _DEFAULT_SITE_CONTEXT_DIR
    cfg_dir = Path(sites_config_dir) if sites_config_dir is not None else _DEFAULT_SITES_CONFIG_DIR

    md_path = ctx_dir / f"{clean_site}.md"
    if md_path.exists():
        content = md_path.read_text(encoding="utf-8")
        return _finalize(
            ToolResult(
                status="ok",
                call_id=call_id,
                tool="get_site_context",
                params=params,
                data={
                    "site_id": clean_site,
                    "source": "markdown",
                    "path": str(md_path),
                    "content": content,
                },
                definitions=definitions,
                caveats=caveats,
                row_count=1,
                truncated=False,
            ),
            ledger,
        )

    yaml_path = cfg_dir / f"{clean_site}.yaml"
    if not yaml_path.exists():
        return _finalize(
            ToolResult(
                status="error",
                call_id=call_id,
                tool="get_site_context",
                params=params,
                error=f"Không tìm thấy context markdown '{md_path}' hoặc cấu hình YAML '{yaml_path}'.",
                definitions=definitions,
                caveats=caveats,
            ),
            ledger,
        )

    cfg = load_site_config(yaml_path)
    content = _render_yaml_summary_md(cfg)
    data = sanitize_json_value(
        {
            "site_id": clean_site,
            "source": "yaml_fallback",
            "path": str(yaml_path),
            "content": content,
            "static_config": {
                "site_display_name": cfg.metadata.site_display_name,
                "layout_version": cfg.metadata.layout_version,
                "ui_pc_status": cfg.ui_layout.pc.status,
                "ui_mob_status": cfg.ui_layout.mob.status,
                "box_count": len(cfg.registry.boxes),
            },
        }
    )
    return _finalize(
        ToolResult(
            status="ok",
            call_id=call_id,
            tool="get_site_context",
            params=params,
            data=data,
            definitions=definitions,
            caveats=caveats,
            row_count=1,
            truncated=False,
        ),
        ledger,
    )
