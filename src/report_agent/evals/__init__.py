"""Automated evaluation harness and deterministic causal-discipline judge for report-agent."""

from report_agent.evals.causal_judge import CausalEvalResult, evaluate_causal_discipline
from report_agent.evals.harness import run_eval_suite

__all__ = [
    "CausalEvalResult",
    "evaluate_causal_discipline",
    "run_eval_suite",
]
