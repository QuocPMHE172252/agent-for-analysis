"""Narrative analyst, 5-gate QA validator, and deterministic 14-slide fallback."""

from report_agent.agents.analyst import LLM_TARGET_SECTIONS, NarrativeAnalyst, NarrativeGenerationResult, slice_context_for_section
from report_agent.agents.qa_validator import validate_slide_draft
from report_agent.agents.template_fallback import build_fallback_deck, build_fallback_section

__all__ = [
    "LLM_TARGET_SECTIONS",
    "NarrativeAnalyst",
    "NarrativeGenerationResult",
    "build_fallback_deck",
    "build_fallback_section",
    "slice_context_for_section",
    "validate_slide_draft",
]
