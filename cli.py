"""CLI entrypoint for End-to-End Analytics Report Agent (Day 6: charts, narrative/QA/fallback, audit & 14-slide PPTX)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Optional, Sequence

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from report_agent.data.local_provider import DataQualityError
from report_agent.formatting import format_decimal, format_pct, format_signed_pct
from report_agent.llm.client import GeminiClient, LlmClientError, MissingApiKeyError
from report_agent.orchestrator import PipelineOptions, run_pipeline
from report_agent.period import PeriodValidationError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="report-agent",
        description="CLI tạo biểu đồ, audit trail và báo cáo phân tích Box Rec (14 ngày Thứ 2 → Chủ nhật).",
    )
    parser.add_argument("--site", default="thanhnien", help="Mã site trong knowledge/sites/<site>.yaml.")
    parser.add_argument("--data-dir", default=None, help="Thư mục chứa file export .xlsx/.csv.")
    parser.add_argument("--web-file", action="append", default=None, help="Đường dẫn file Website Overview (.xlsx/.csv).")
    parser.add_argument("--box-file", action="append", default=None, help="Đường dẫn file Box Rec Overview (.xlsx/.csv).")
    parser.add_argument("--from", dest="date_from", default=None, help="Ngày bắt đầu kỳ (YYYY-MM-DD, phải là Thứ 2).")
    parser.add_argument("--to", dest="date_to", default=None, help="Ngày kết thúc kỳ (YYYY-MM-DD, phải là Chủ nhật).")
    parser.add_argument("--latest", action="store_true", help="Tự chọn kỳ 14 ngày T2–CN mới nhất theo cột Date.")
    parser.add_argument("--charts-only", action="store_true", help="Chỉ sinh 5 biểu đồ PNG (200 DPI) vào thư mục output.")
    parser.add_argument("--no-llm", action="store_true", help="Chạy chế độ deterministic fallback không gọi Gemini API.")
    parser.add_argument("--model", default=None, help="Ghi đè GEMINI_MODEL (ví dụ: gemini-2.5-flash, gemini-2.5-pro).")
    parser.add_argument("--llm-timeout", type=float, default=None, help="Timeout (giây) cho mỗi lần gọi Gemini API.")
    parser.add_argument("--llm-delay", type=float, default=None, help="Độ trễ (giây) giữa các lần gọi Gemini giữa các mục.")
    parser.add_argument("--thinking-budget", type=int, default=None, help="Ghi đè GEMINI_THINKING_BUDGET (mặc định 0 cho 2.5-flash).")
    parser.add_argument("--check-api", action="store_true", help="Kiểm tra kết nối và quyền truy cập Gemini API rồi thoát.")
    parser.add_argument(
        "--format",
        choices=["both", "docx", "pptx"],
        default="both",
        help="Định dạng báo cáo đầu ra (mặc định: both = xuất cả .docx và .pptx).",
    )
    parser.add_argument(
        "--skip-doc",
        "--skip-slides",
        dest="skip_slides",
        action="store_true",
        help="Xuất biểu đồ, narrative/QA và thư mục audit/ (bỏ qua xuất .docx và .pptx).",
    )
    parser.add_argument("--verify-strict", action="store_true", help="Nâng mức cảnh báo ngày cuối dở dang (Gate #6) thành FAIL.")
    parser.add_argument("--legacy-notebook-compat", action="store_true", help="In thêm bảng đối soát 1:1 theo .mean() của notebook gốc.")
    parser.add_argument("--period-notes", default=None, help="Đường dẫn file ghi chú sự kiện kỳ chạy (tùy chọn).")
    parser.add_argument("--dataset-tag", choices=["REAL", "SYNTHETIC"], default="REAL", help="Nhãn nguồn dữ liệu ghi vào run_manifest.json.")
    parser.add_argument("--out-dir", default="out", help="Thư mục gốc lưu output (mặc định: out).")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    load_dotenv(override=False)
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.check_api:
        try:
            llm_kwargs: dict[str, object] = {}
            if args.model is not None:
                llm_kwargs["model_id"] = args.model
            if args.llm_timeout is not None:
                llm_kwargs["timeout_sec"] = args.llm_timeout
            if args.thinking_budget is not None:
                llm_kwargs["thinking_budget"] = args.thinking_budget
            client = GeminiClient(**llm_kwargs)  # type: ignore[arg-type]
            status = client.health_check()
        except (MissingApiKeyError, LlmClientError) as exc:
            print(f"Lỗi kiểm tra Gemini API: {exc}", file=sys.stderr)
            return 1
        mode_lbl = "Vertex AI" if status.get("vertexai") else "Google AI Studio"
        print(
            f"Gemini API OK ({mode_lbl}): model={status['model_id']} "
            f"(display_name={status['display_name']}, latency={status['latency_ms']}ms)"
        )
        return 0

    site_yaml = ROOT / "knowledge" / "sites" / f"{args.site}.yaml"
    if not site_yaml.exists():
        print(f"Lỗi: Không tìm thấy cấu hình site '{site_yaml}'.", file=sys.stderr)
        return 1

    data_dir: Optional[Path] = None
    if not (args.web_file or args.box_file):
        raw_dir = args.data_dir or os.getenv("DATA_DIR", "data/golden")
        p = Path(raw_dir)
        data_dir = p if p.is_absolute() else (ROOT / p)

    options = PipelineOptions(
        site_id=args.site,
        data_dir=data_dir,
        web_files=args.web_file,
        box_files=args.box_file,
        date_from=args.date_from,
        date_to=args.date_to,
        latest=args.latest,
        charts_only=args.charts_only,
        no_llm=args.no_llm,
        skip_slides=args.skip_slides,
        output_format=args.format,
        verify_strict=args.verify_strict,
        legacy_notebook_compat=args.legacy_notebook_compat,
        dataset_tag=args.dataset_tag,
        out_dir=args.out_dir,
        period_notes_path=args.period_notes,
        llm_model=args.model,
        llm_timeout_sec=args.llm_timeout,
        llm_delay_sec=args.llm_delay,
        llm_thinking_budget=args.thinking_budget,
    )

    try:
        result = run_pipeline(options)
    except DataQualityError as exc:
        print(f"Lỗi: {exc}", file=sys.stderr)
        for iss in exc.report.issues:
            if iss.severity == "FAIL" and iss.details:
                print(
                    f"  Chi tiết [Gate #{iss.gate}:{iss.code}]: {json.dumps(iss.details, ensure_ascii=False)}",
                    file=sys.stderr,
                )
        return 1
    except (
        PeriodValidationError,
        MissingApiKeyError,
        LlmClientError,
        FileNotFoundError,
        ValueError,
    ) as exc:
        print(f"Lỗi: {exc}", file=sys.stderr)
        return 1

    print(f"Kỳ báo cáo: {result.dataset.period.labels.full_label} ({result.dataset.period.labels.slug})")
    print(f"Đã xuất {len(result.charts_result.artifacts)} biểu đồ PNG (200 DPI) tại: {result.charts_result.output_dir}")
    for cid, artifact in result.charts_result.artifacts.items():
        print(f"  - {cid}: {artifact.path}")

    if result.legacy_compat_rows:
        print("Đối soát Legacy Notebook (.mean() vs Weighted D1):")
        for row in result.legacy_compat_rows:
            print(
                f"  - {row['device']}/{row['box_id']}: "
                f"Exit {format_pct(row['exit_view_pct_legacy'])} vs {format_pct(row['exit_view_pct_weighted'])} | "
                f"Depth {format_decimal(row['click_depth_legacy'])} vs {format_decimal(row['click_depth_weighted'])}"
            )
    if result.legacy_alg_rows:
        print("Đối soát Legacy Notebook (Nhóm ALG/Phi-thuật toán _per cũ vs Định nghĩa sạch):")
        for row in result.legacy_alg_rows:
            print(
                f"  - {row['device']}/{row['group_key']} ({row['group_label']}): "
                f"Click WoW {format_signed_pct(row['click_wow_pct_legacy'])} vs {format_signed_pct(row['click_wow_pct_clean'])} | "
                f"CTP WoW {format_signed_pct(row['ctp_wow_pct_legacy'])} vs {format_signed_pct(row['ctp_wow_pct_clean'])}"
            )

    if args.charts_only:
        return 0

    if result.audit_result is not None:
        m = result.audit_result.manifest
        print(f"Narrative source: {m.narrative_source} (model={m.model_id or 'none'})")
        if m.llm_sections_total > 0:
            print(f"LLM coverage: {m.llm_sections_succeeded}/{m.llm_sections_total} mục thành công")
            if m.fallback_sections:
                print(
                    f"Cảnh báo: {len(m.fallback_sections)}/{m.llm_sections_total} mục đã chuyển về fallback: "
                    f"{', '.join(m.fallback_sections)}"
                )
        if m.token_usage:
            print(
                "Token usage: "
                f"prompt={m.token_usage.get('prompt_tokens', 0)}, "
                f"output={m.token_usage.get('output_tokens', 0)}, "
                f"thinking={m.token_usage.get('thinking_tokens', 0)}, "
                f"total={m.token_usage.get('total_tokens', 0)}"
            )
        print(f"Audit JSON ({len(result.audit_result.json_files)} files) & CSV ({len(result.audit_result.csv_files)} files): {result.audit_result.audit_dir}")
        print(f"  - run_manifest.json: {result.audit_result.json_files['run_manifest.json']}")
        qa_sum = m.qa_summary or {}
        if qa_sum.get("sections_failed", 0) > 0:
            fail_names = [item.get("section", "?") for item in qa_sum.get("failed_sections", [])]
            print(
                f"Cảnh báo QA: {qa_sum['sections_failed']}/{qa_sum.get('sections_total', 0)} mục chưa đạt QA: "
                f"{', '.join(fail_names)}",
                file=sys.stderr,
            )

    if result.docx_path is not None:
        print(f"Đã xuất báo cáo Word (.docx) tại: {result.docx_path}")

    if result.pptx_path is not None:
        print(f"Đã xuất báo cáo PowerPoint (14 slides) tại: {result.pptx_path}")

    if not args.skip_slides:
        if args.format in {"both", "docx"} and result.docx_path is None:
            print("Lỗi: Không tạo được file báo cáo Word (.docx).", file=sys.stderr)
            return 2
        if args.format in {"both", "pptx"} and result.pptx_path is None:
            print("Lỗi: Không tạo được file báo cáo PowerPoint.", file=sys.stderr)
            return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
