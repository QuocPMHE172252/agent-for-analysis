"""Chart generation package (5 PNGs at 200 DPI, Segoe UI, dynamic PeriodLabels)."""

from report_agent.charts.generator import (
    FIG5_SCOPE_FOOTNOTE,
    ChartArtifact,
    ChartGenerationResult,
    generate_all_charts,
    generate_fig1_traffic,
    generate_fig2_detail,
    generate_fig3_share,
    generate_fig4_btv_vs_alg,
    generate_fig5_divergence,
)

__all__ = [
    "ChartArtifact",
    "ChartGenerationResult",
    "FIG5_SCOPE_FOOTNOTE",
    "generate_all_charts",
    "generate_fig1_traffic",
    "generate_fig2_detail",
    "generate_fig3_share",
    "generate_fig4_btv_vs_alg",
    "generate_fig5_divergence",
]
