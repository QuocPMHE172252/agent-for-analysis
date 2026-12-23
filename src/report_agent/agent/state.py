"""Pydantic v2 working memory, trace, and outcome models for the Bounded Analyst Agent."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class AnomalyTask(BaseModel):
    """Single anomaly detected in Phase 1 snapshot awaiting verification in Phase 2."""

    model_config = ConfigDict(extra="forbid")

    anomaly_id: str
    category: str
    summary: str
    status: Literal["pending", "verified", "dismissed"] = "pending"
    evidence_call_ids: list[str] = Field(default_factory=list)
    notes: str = ""


class HypothesisRecord(BaseModel):
    """Structured causal hypothesis with supporting and counter-evidence call IDs."""

    model_config = ConfigDict(extra="forbid")

    hypothesis_id: str
    statement: str
    supporting_call_ids: list[str] = Field(default_factory=list)
    counter_evidence_call_ids: list[str] = Field(default_factory=list)
    verdict: Literal["open", "supported", "refuted", "needs_human_confirm"] = "open"


class AgentTurnTrace(BaseModel):
    """Audit trace record for a single agent phase/turn/tool invocation."""

    model_config = ConfigDict(extra="forbid")

    phase: str
    turn_index: int
    tool_name: Optional[str] = None
    tool_call_id: Optional[str] = None
    ledger_call_id: Optional[str] = None
    status: str = "ok"
    error_summary: Optional[str] = None
    tokens: int = 0
    duration_ms: float = 0.0


class InvestigationState(BaseModel):
    """Persistent working memory & bounded state machine context for an agent run."""

    model_config = ConfigDict(extra="forbid")

    session_id: str
    site_id: str
    run_id: str
    a_from: str
    a_to: str
    b_from: str
    b_to: str
    phase: Literal[
        "prepare",
        "investigate",
        "synthesize",
        "verify",
        "published",
        "needs_human_review",
    ] = "prepare"
    snapshot_call_id: Optional[str] = None
    anomalies_queue: list[AnomalyTask] = Field(default_factory=list)
    hypotheses: list[HypothesisRecord] = Field(default_factory=list)
    charts_created: list[dict[str, str]] = Field(default_factory=list)
    investigation_summary: Optional[str] = None
    turn_count: int = 0
    max_turns: int = 8
    min_charts: int = 0
    revision_count: int = 0
    max_revisions: int = 2
    token_usage: dict[str, int] = Field(
        default_factory=lambda: {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
    )
    token_budget: int = 120_000
    traces: list[AgentTurnTrace] = Field(default_factory=list)


class RunOutcome(BaseModel):
    """Final outcome returned by AnalystAgentRunner.run()."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["published", "needs_human_review", "error"]
    exit_code: int
    site_id: str
    run_id: str
    session_id: str
    memo_md_path: Optional[str] = None
    memo_docx_path: Optional[str] = None
    agent_trace_path: Optional[str] = None
    run_summary_path: Optional[str] = None
    tool_ledger_path: Optional[str] = None
    draft_paths: list[str] = Field(default_factory=list)
    error: Optional[str] = None
    state: Optional[InvestigationState] = None
