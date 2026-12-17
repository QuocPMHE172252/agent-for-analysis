"""30-minute Gemini Structured Output bake-off on a real golden facts[] slice."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from report_agent.analytics.engine import run_analytics
from report_agent.data.local_provider import LocalDataProvider, load_site_config
from report_agent.llm.client import GeminiClient, LlmClientError, MissingApiKeyError
from report_agent.render.claim_renderer import SUPPORTED_CLAIM_TYPES
from report_agent.schemas import Fact, MetricsBundle, SiteConfig, StructuredSlideDraft

_STATIC_WHITELIST_PATTERNS: tuple[str, ...] = (
    r"\b\d{1,2}/\d{1,2}(?:/\d{4})?\b",
    r"\bHình\s*[1-5]\b",
    r"\b100%",
    r"\b2\s*tuần\b",
    r"\b14\s*ngày\b",
)


def build_bakeoff_slice(
    bundle: MetricsBundle,
    site_config: SiteConfig,
) -> tuple[str, str, dict[str, Fact]]:
    """Build a focused Slide 5-6 facts[] slice prompt for Gemini structured output bake-off."""
    facts_map = {f.fact_id: f for f in bundle.facts}
    slice_facts = [
        f
        for f in bundle.facts
        if (f.fact_id.startswith("traffic.") or f.fact_id.startswith("detail.")) and f.eligible
    ]
    fact_lines = [
        f"- {f.fact_id} | device={f.device} | period={f.period} | metric={f.metric} | "
        f"direction={f.direction} | formatted={f.formatted}"
        for f in slice_facts
    ]

    system_instruction = (
        "Bạn là chuyên viên phân tích số liệu cho báo cáo PowerPoint nội bộ. "
        "CHỈ được trả về JSON hợp lệ theo schema StructuredSlideDraft. "
        "Mọi số liệu KPI phải tham chiếu bằng fact_id trong claims[]; TUYỆT ĐỐI KHÔNG tự viết chữ số KPI "
        "trong free_commentary."
    )

    prompt = (
        f"Site: {site_config.metadata.site_display_name} ({bundle.period.labels.full_label})\n"
        f"Baseline state: {json.dumps(bundle.baseline_state, ensure_ascii=False)}\n\n"
        "Hãy tạo StructuredSlideDraft với slide_id='slide_5_6_bakeoff', section_key='insights_body' "
        "chọn 3-4 claims[] giải thích tương quan Traffic nền toàn site vs Hiệu quả Detail Page.\n"
        "Các claim_type hợp lệ: traffic_baseline, detail_vs_baseline.\n"
        "Danh sách facts[] hợp lệ (eligible=True):\n"
        + "\n".join(fact_lines)
        + "\n\nYêu cầu bắt buộc:\n"
        "1. Chỉ dùng fact_id có trong danh sách trên.\n"
        "2. Không chọn fact có period='w2' nếu không cần thiết cho so sánh tổng.\n"
        "3. free_commentary tối đa 1 câu ngắn diễn giải hành động/ngữ cảnh và KHÔNG chứa bất kỳ chữ số nào."
    )
    return system_instruction, prompt, facts_map


def evaluate_bakeoff_draft(
    draft: StructuredSlideDraft,
    facts_map: dict[str, Fact],
    site_config: Optional[SiteConfig] = None,
) -> dict[str, Any]:
    """Validate fact_id integrity, eligibility, and zero unanchored KPI numbers in free_commentary."""
    invalid_claim_types: list[str] = []
    invalid_fact_ids: list[str] = []
    ineligible_fact_ids: list[str] = []

    for claim in draft.claims:
        if claim.claim_type not in SUPPORTED_CLAIM_TYPES or claim.claim_type == "static_note":
            invalid_claim_types.append(claim.claim_type)
        for fid in claim.fact_ids:
            fact = facts_map.get(fid)
            if fact is None:
                invalid_fact_ids.append(fid)
            elif not fact.eligible:
                ineligible_fact_ids.append(fid)

    whitelist_patterns = list(_STATIC_WHITELIST_PATTERNS)
    if site_config is not None:
        whitelist_patterns.extend(site_config.qa_whitelist_patterns)

    unanchored_numbers: list[str] = []
    if draft.free_commentary:
        cleaned = draft.free_commentary
        for pat in whitelist_patterns:
            cleaned = re.sub(pat, " ", cleaned, flags=re.IGNORECASE)
        unanchored_numbers = re.findall(r"\d+(?:[.,]\d+)?%?", cleaned)

    passed = (
        len(draft.claims) > 0
        and not invalid_claim_types
        and not invalid_fact_ids
        and not ineligible_fact_ids
        and not unanchored_numbers
    )
    return {
        "passed": passed,
        "claim_count": len(draft.claims),
        "invalid_claim_types": invalid_claim_types,
        "invalid_fact_ids": invalid_fact_ids,
        "ineligible_fact_ids": ineligible_fact_ids,
        "unanchored_numbers": unanchored_numbers,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Gemini Structured Output bake-off on site facts slice.")
    parser.add_argument("--site", default="thanhnien", help="Mã site trong knowledge/sites/<site>.yaml.")
    parser.add_argument("--data-dir", default=None, help="Thư mục dữ liệu đầu vào (mặc định: data/golden).")
    parser.add_argument("--model", default=None, help="Ghi đè GEMINI_MODEL cho lần bake-off này.")
    parser.add_argument("--thinking-budget", type=int, default=None, help="Ghi đè GEMINI_THINKING_BUDGET.")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    site_cfg = load_site_config(ROOT / "knowledge" / "sites" / f"{args.site}.yaml")
    data_dir = Path(args.data_dir) if args.data_dir else (ROOT / "data" / "golden")
    dataset = LocalDataProvider(site_cfg, data_dir=data_dir).load(latest=True)
    bundle = run_analytics(dataset, site_cfg)
    system_instruction, prompt, facts_map = build_bakeoff_slice(bundle, site_cfg)

    try:
        llm_kwargs: dict[str, Any] = {"temperature": 0.0}
        if args.model is not None:
            llm_kwargs["model_id"] = args.model
        if args.thinking_budget is not None:
            llm_kwargs["thinking_budget"] = args.thinking_budget
        client = GeminiClient(**llm_kwargs)
    except MissingApiKeyError as exc:
        print(f"[SKIPPED BAKE-OFF] {exc}")
        print("Hướng dẫn: copy `.env.example` thành `.env`, điền GEMINI_API_KEY và GEMINI_MODEL rồi chạy lại:")
        print("  .\\.venv\\Scripts\\python.exe scripts/bakeoff_gemini.py")
        return 0

    try:
        result = client.generate_structured(
            prompt,
            StructuredSlideDraft,
            system_instruction=system_instruction,
            temperature=0.0,
        )
    except LlmClientError as exc:
        print(f"[BAKE-OFF ERROR] {exc}", file=sys.stderr)
        return 1

    evaluation = evaluate_bakeoff_draft(result.parsed, facts_map, site_config=site_cfg)
    print(f"model_id: {result.trace.model_id}")
    print(f"temperature: {result.trace.temperature}")
    print(f"latency_ms: {result.trace.latency_ms:.1f}")
    print(f"finish_reason: {result.trace.finish_reason or 'n/a'}")
    if result.trace.total_tokens is not None:
        print(
            "token_usage: "
            f"prompt={result.trace.prompt_tokens}, "
            f"output={result.trace.output_tokens}, "
            f"thinking={result.trace.thinking_tokens}, "
            f"total={result.trace.total_tokens}"
        )
    print("StructuredSlideDraft JSON:")
    print(result.parsed.model_dump_json(indent=2))
    print("Evaluation:", json.dumps(evaluation, ensure_ascii=False, indent=2))
    return 0 if evaluation["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
