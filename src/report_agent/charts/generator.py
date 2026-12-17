"""Deterministic Matplotlib chart generator (5 PNGs, 200 DPI, Segoe UI, dynamic PeriodLabels)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Union

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter
import numpy as np
import pandas as pd

from report_agent.data.base import LoadedDataset
from report_agent.data.local_provider import build_detail_mask
from report_agent.formatting import (
    format_int,
    format_pct,
    format_ratio_x,
    format_signed_pct,
    resolve_pc_mob_phase,
    safe_div,
    to_py_float,
)
from report_agent.period import WEEKDAY_SHORT_VI
from report_agent.schemas import MetricsBundle, PeriodWindow, SiteConfig

FIG5_SCOPE_FOOTNOTE = (
    "Phạm vi: 7 box gợi ý chính; loại trừ Dòng sự kiện và cụm 13 box chuyên mục (boxcate1–13) "
    "do nhóm phụ/nền nhỏ."
)

_DPI = 200
_BLUE_PC = "#1f77b4"
_ORANGE_MOB = "#ff7f0e"
_ORANGE_ACCENT = "#D95F02"
_NAVY = "#0B3D91"
_LIGHT_BLUE = "#93C5FD"
_W1_BAR_BLUE = "#60A5FA"
_RED_SPLIT = "#C00000"
_W2_SHADE = "#FEF3C7"
_SLATE_TEXT = "#1F2937"
_MUTED_TEXT = "#6C757D"
_GRID_COLOR = "#E2E8F0"


@dataclass
class ChartArtifact:
    """Metadata and path for a generated PNG chart."""

    chart_id: str
    path: Path
    title: str
    dpi: int
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ChartGenerationResult:
    """Container of all 5 generated PNG artifacts for a report run."""

    output_dir: Path
    artifacts: dict[str, ChartArtifact]


def _configure_style() -> None:
    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": ["Segoe UI", "DejaVu Sans"],
            "axes.unicode_minus": False,
            "figure.dpi": _DPI,
            "savefig.dpi": _DPI,
            "figure.facecolor": "white",
            "axes.facecolor": "white",
            "axes.edgecolor": "#CBD5E1",
            "axes.labelcolor": _SLATE_TEXT,
            "xtick.color": _SLATE_TEXT,
            "ytick.color": _SLATE_TEXT,
            "text.color": _SLATE_TEXT,
            "grid.color": _GRID_COLOR,
            "grid.linestyle": "--",
            "grid.linewidth": 0.6,
        }
    )


def _date_tick_labels(period: PeriodWindow) -> tuple[list[date], list[str]]:
    days = [period.start_date + timedelta(days=i) for i in range(14)]
    labels = [f"{WEEKDAY_SHORT_VI[d.weekday()]}\n{d:%d/%m}" for d in days]
    return days, labels


def _thousands_formatter() -> FuncFormatter:
    return FuncFormatter(lambda x, _: f"{int(round(x)):,}")


def _save_figure(fig: plt.Figure, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=_DPI, facecolor="white")
    plt.close(fig)


# ---------------------------------------------------------------------------
# Fig 1: Site Baseline Traffic (PC & Mobile)
# ---------------------------------------------------------------------------


def generate_fig1_traffic(
    dataset: LoadedDataset,
    bundle: MetricsBundle,
    site_config: SiteConfig,
    out_path: Path,
) -> ChartArtifact:
    """Generate Fig 1: Daily Pageviews & Total Users for PC and Mobile."""
    _configure_style()
    days, tick_labels = _date_tick_labels(bundle.period)
    x = np.arange(len(days))
    tr_map = {r.device: r for r in bundle.traffic_summary}

    fig, axes = plt.subplots(2, 1, figsize=(10.0, 6.88), sharex=True)
    fig.subplots_adjust(left=0.095, right=0.895, top=0.80, bottom=0.09, hspace=0.38)

    suptitle = (
        f"Tổng quan Traffic nền toàn Site — {site_config.metadata.site_display_name} "
        f"({bundle.period.labels.full_label})"
    )
    fig.suptitle(suptitle, fontsize=13.0, fontweight="bold", color=_NAVY, y=0.965)

    legend_handles = None
    legend_labels = None

    for idx, dev in enumerate(("pc", "mob")):
        ax1 = axes[idx]
        dev_name = site_config.devices.get(dev, dev.upper())
        tr = tr_map[dev]
        wdev = dataset.web_df[dataset.web_df["Type"] == dev].set_index("date_dt")
        pvs = [float(wdev.loc[d, "Pageview"]) if d in wdev.index else 0.0 for d in days]
        users = [float(wdev.loc[d, "Total User"]) if d in wdev.index else 0.0 for d in days]

        ax1.axvspan(6.5, 13.5, color=_W2_SHADE, alpha=0.35, zorder=0)
        ax1.axvline(6.5, color=_RED_SPLIT, linestyle="--", linewidth=1.3, zorder=2)

        l1 = ax1.plot(
            x, pvs, color=_BLUE_PC, marker="o", linewidth=2.2, markersize=5, label="Pageviews (trục trái)", zorder=4
        )
        ax1.set_ylabel("Pageviews", color=_BLUE_PC, fontsize=9.5, fontweight="bold")
        ax1.yaxis.set_major_formatter(_thousands_formatter())
        ax1.tick_params(axis="y", colors=_BLUE_PC, labelsize=8.5)
        ax1.grid(True, axis="y", alpha=0.6)
        ax1.spines["top"].set_visible(False)

        pv_min, pv_max = min(pvs), max(pvs)
        pv_span = max(pv_max - pv_min, pv_max * 0.15, 1.0)
        ax1.set_ylim(max(0.0, pv_min - pv_span * 0.30), pv_max + pv_span * 0.44)

        # Annotate Peak & Trough on Pageviews with edge-aware horizontal alignment
        peak_i = int(np.argmax(pvs))
        trough_i = int(np.argmin(pvs))
        for pt_i, prefix, y_off, va in (
            (peak_i, "Đỉnh", 8, "bottom"),
            (trough_i, "Đáy", -12, "top"),
        ):
            if prefix == "Đáy" and trough_i == peak_i:
                continue
            ha = "left" if pt_i <= 1 else ("right" if pt_i >= 12 else "center")
            ax1.annotate(
                f"{prefix}: {format_int(pvs[pt_i])}",
                xy=(x[pt_i], pvs[pt_i]),
                xytext=(0, y_off),
                textcoords="offset points",
                ha=ha,
                va=va,
                fontsize=8.0,
                fontweight="bold",
                color=_BLUE_PC,
                bbox={"boxstyle": "round,pad=0.15", "facecolor": "white", "edgecolor": "none", "alpha": 0.8},
            )

        ax2 = ax1.twinx()
        l2 = ax2.plot(
            x,
            users,
            color=_ORANGE_MOB,
            linestyle="--",
            marker="s",
            linewidth=2.0,
            markersize=4.5,
            label="Total Users (trục phải)",
            zorder=3,
        )
        ax2.set_ylabel("Total Users (user-days)", color=_ORANGE_ACCENT, fontsize=9.5, fontweight="bold")
        ax2.yaxis.set_major_formatter(_thousands_formatter())
        ax2.tick_params(axis="y", colors=_ORANGE_ACCENT, labelsize=8.5)
        ax2.spines["top"].set_visible(False)
        u_min, u_max = min(users), max(users)
        u_span = max(u_max - u_min, u_max * 0.15, 1.0)
        ax2.set_ylim(max(0.0, u_min - u_span * 0.30), u_max + u_span * 0.45)

        # Week labels at top of subplot
        y_top = ax1.get_ylim()[1]
        y_bot = ax1.get_ylim()[0]
        y_lbl = y_bot + (y_top - y_bot) * 0.95
        ax1.text(3.0, y_lbl, bundle.period.labels.w1_label, ha="center", va="top", fontsize=8.5, color=_MUTED_TEXT, fontweight="bold")
        ax1.text(10.0, y_lbl, bundle.period.labels.w2_label, ha="center", va="top", fontsize=8.5, color=_RED_SPLIT, fontweight="bold")

        sub_title = (
            f"{dev_name} — PV/Ngày: {format_int(tr.pv_per_day_w1)} → {format_int(tr.pv_per_day_w2)} "
            f"({format_signed_pct(tr.pv_wow_pct)}) | User WoW: {format_signed_pct(tr.user_wow_pct)}"
        )
        ax1.set_title(sub_title, fontsize=10.2, fontweight="bold", loc="left", pad=8)

        if legend_handles is None:
            lines = l1 + l2
            legend_handles = lines
            legend_labels = [ln.get_label() for ln in lines]

    if legend_handles and legend_labels:
        fig.legend(
            legend_handles,
            legend_labels,
            loc="upper center",
            bbox_to_anchor=(0.5, 0.915),
            ncol=2,
            fontsize=8.8,
            frameon=True,
            facecolor="white",
        )

    axes[1].set_xticks(x)
    axes[1].set_xticklabels(tick_labels, fontsize=8.0)
    axes[0].set_xlim(-0.55, 13.55)

    _save_figure(fig, out_path)
    return ChartArtifact(
        chart_id="fig1_traffic",
        path=out_path,
        title=suptitle,
        dpi=_DPI,
        metadata={"period_label": bundle.period.labels.full_label},
    )


# ---------------------------------------------------------------------------
# Fig 2: Detail Page Overview (2x2 Grid)
# ---------------------------------------------------------------------------


def generate_fig2_detail(
    dataset: LoadedDataset,
    bundle: MetricsBundle,
    site_config: SiteConfig,
    out_path: Path,
) -> ChartArtifact:
    """Generate Fig 2: 2x2 Detail Page Views/Clicks and CTR (%) with W1 vs W2 means."""
    _configure_style()
    days, tick_labels = _date_tick_labels(bundle.period)
    x = np.arange(len(days))
    det_map = {r.device: r for r in bundle.detail_overview}
    det_df = dataset.box_df[build_detail_mask(dataset.box_df, site_config)]

    fig, axes = plt.subplots(2, 2, figsize=(11.2, 7.12), sharex=True)
    fig.subplots_adjust(left=0.065, right=0.95, top=0.86, bottom=0.10, hspace=0.38, wspace=0.30)

    suptitle = f"Tổng quan Hiệu quả Toàn Detail Page ({bundle.period.labels.full_label})"
    fig.suptitle(suptitle, fontsize=13.0, fontweight="bold", color=_NAVY, y=0.965)

    for row_idx, dev in enumerate(("pc", "mob")):
        dev_name = site_config.devices.get(dev, dev.upper())
        det_kpi = det_map[dev]
        sub = det_df[det_df["Type"] == dev].groupby("date_dt")[["Total View", "Total Click"]].sum()

        views_k = [float(sub.loc[d, "Total View"]) / 1000.0 if d in sub.index else 0.0 for d in days]
        clicks = [float(sub.loc[d, "Total Click"]) if d in sub.index else 0.0 for d in days]
        ctrs = [(safe_div(c, vk * 1000.0, scale=100.0) or 0.0) for c, vk in zip(clicks, views_k)]

        # Left column: Bar View (Nghin) + Line Click
        ax_l = axes[row_idx, 0]
        bars = ax_l.bar(x, views_k, width=0.62, color=_LIGHT_BLUE, alpha=0.88, label="Total View (Nghìn)", zorder=2)
        ax_l.axvline(6.5, color=_RED_SPLIT, linestyle="--", linewidth=1.2, zorder=3)
        ax_l.set_ylabel("Total View (Nghìn)", color="#1D4ED8", fontsize=8.8, fontweight="bold")
        ax_l.yaxis.set_major_formatter(_thousands_formatter())
        ax_l.tick_params(axis="y", colors="#1D4ED8", labelsize=8.0)
        ax_l.grid(True, axis="y", alpha=0.5)
        ax_l.spines["top"].set_visible(False)
        ax_l.set_ylim(0.0, max(views_k) * 1.28 if max(views_k) > 0 else 1.0)

        ax_l2 = ax_l.twinx()
        line_c = ax_l2.plot(
            x, clicks, color=_ORANGE_ACCENT, marker="o", linewidth=2.1, markersize=4.5, label="Total Click", zorder=4
        )
        ax_l2.set_ylabel("Total Click", color=_ORANGE_ACCENT, fontsize=8.8, fontweight="bold")
        ax_l2.yaxis.set_major_formatter(_thousands_formatter())
        ax_l2.tick_params(axis="y", colors=_ORANGE_ACCENT, labelsize=8.0)
        ax_l2.spines["top"].set_visible(False)
        c_min, c_max = min(clicks), max(clicks)
        c_span = max(c_max - c_min, c_max * 0.2, 1.0)
        ax_l2.set_ylim(max(0.0, c_min - c_span * 0.35), c_max + c_span * 0.48)

        # Annotate first, last, peak, trough clicks without duplicate labels
        peak_i = int(np.argmax(clicks))
        trough_i = int(np.argmin(clicks))
        key_indices = list(dict.fromkeys([0, peak_i, trough_i, len(days) - 1]))
        for ki in key_indices:
            place_below = (ki == trough_i and ki != peak_i) or (
                ki == len(days) - 1
                and ki != peak_i
                and len(clicks) >= 2
                and clicks[ki - 1] > clicks[ki]
            )
            y_off = -13 if place_below else 8
            va = "top" if y_off < 0 else "bottom"
            ha = "left" if ki == 0 else ("right" if ki == len(days) - 1 else "center")
            ax_l2.annotate(
                format_int(clicks[ki]),
                xy=(x[ki], clicks[ki]),
                xytext=(0, y_off),
                textcoords="offset points",
                ha=ha,
                va=va,
                fontsize=7.5,
                fontweight="bold",
                color=_ORANGE_ACCENT,
                bbox={"boxstyle": "round,pad=0.12", "facecolor": "white", "edgecolor": "none", "alpha": 0.78},
            )

        ax_l.set_title(
            f"{dev_name} — View & Click (View {format_signed_pct(det_kpi.view_wow_pct)}, "
            f"Click {format_signed_pct(det_kpi.click_wow_pct)})",
            fontsize=9.5,
            fontweight="bold",
            loc="left",
            pad=7,
        )
        h1, lab1 = ax_l.get_legend_handles_labels()
        h2, lab2 = ax_l2.get_legend_handles_labels()
        ax_l.legend(h1 + h2, lab1 + lab2, loc="upper left", fontsize=7.5, frameon=True, facecolor="white", framealpha=0.88)
        _ = bars, line_c

        # Right column: CTR (%) with yellow W2 shading + W1/W2 mean lines
        ax_r = axes[row_idx, 1]
        ax_r.axvspan(6.5, 13.5, color=_W2_SHADE, alpha=0.58, zorder=0, label=bundle.period.labels.w2_label)
        ax_r.axvline(6.5, color=_RED_SPLIT, linestyle="--", linewidth=1.2, zorder=2)
        ax_r.plot(x, ctrs, color=_NAVY, marker="o", linewidth=2.1, markersize=4.5, label="CTR (%) ngày", zorder=4)

        ctr_w1 = det_kpi.ctr_w1_pct or 0.0
        ctr_w2 = det_kpi.ctr_w2_pct or 0.0
        ax_r.plot(
            [-0.4, 6.5],
            [ctr_w1, ctr_w1],
            color=_BLUE_PC,
            linestyle="--",
            linewidth=1.6,
            label=f"TB W1: {format_pct(ctr_w1)}",
            zorder=3,
        )
        ax_r.plot(
            [6.5, 13.4],
            [ctr_w2, ctr_w2],
            color=_ORANGE_ACCENT,
            linestyle="--",
            linewidth=1.6,
            label=f"TB W2: {format_pct(ctr_w2)}",
            zorder=3,
        )

        ctr_min, ctr_max = min(ctrs + [ctr_w1, ctr_w2]), max(ctrs + [ctr_w1, ctr_w2])
        ctr_span = max(ctr_max - ctr_min, 0.15)
        ax_r.set_ylim(max(0.0, ctr_min - ctr_span * 0.32), ctr_max + ctr_span * 0.50)

        ax_r.legend(
            loc="upper left",
            ncol=2,
            fontsize=7.3,
            frameon=True,
            facecolor="white",
            framealpha=0.90,
            columnspacing=0.9,
            handlelength=1.6,
        )
        ax_r.set_ylabel("CTR (%)", color=_NAVY, fontsize=8.8, fontweight="bold")
        ax_r.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:.2f}%"))
        ax_r.tick_params(axis="y", labelsize=8.0)
        ax_r.grid(True, axis="y", alpha=0.5)
        ax_r.spines["top"].set_visible(False)
        ax_r.spines["right"].set_visible(False)
        ax_r.set_title(
            f"{dev_name} — CTR (%) ({format_pct(ctr_w1)} → {format_pct(ctr_w2)}, "
            f"{format_signed_pct(det_kpi.ctr_wow_pct)})",
            fontsize=9.5,
            fontweight="bold",
            loc="left",
            pad=7,
        )

    for col in (0, 1):
        axes[1, col].set_xticks(x)
        axes[1, col].set_xticklabels(tick_labels, fontsize=7.3)
        axes[0, col].set_xlim(-0.55, 13.55)

    _save_figure(fig, out_path)
    return ChartArtifact(
        chart_id="fig2_detail",
        path=out_path,
        title=suptitle,
        dpi=_DPI,
        metadata={"period_label": bundle.period.labels.full_label},
    )


# ---------------------------------------------------------------------------
# Fig 3: Internal Navigation Share (Chart 3 — cols_4 denominator)
# ---------------------------------------------------------------------------


def generate_fig3_share(
    bundle: MetricsBundle,
    site_config: SiteConfig,
    out_path: Path,
) -> ChartArtifact:
    """Generate Fig 3: 4-group internal click volume & share strictly over cols_4."""
    _configure_style()
    labels_cfg = site_config.registry.chart3_prefixes.labels
    cols_4 = [
        labels_cfg["home"],
        labels_cfg["detail_rec"],
        labels_cfg["category"],
        labels_cfg["detail_aux"],
    ]
    colors = {
        labels_cfg["home"]: "#2563EB",
        labels_cfg["detail_rec"]: _ORANGE_ACCENT,
        labels_cfg["category"]: "#0D9488",
        labels_cfg["detail_aux"]: "#7C3AED",
    }

    share_lookup = {(r.device, r.chart3_group): r for r in bundle.internal_share}
    mob_rec_share = share_lookup[("mob", labels_cfg["detail_rec"])].click_share_pct or 0.0
    pc_rec_share = share_lookup[("pc", labels_cfg["detail_rec"])].click_share_pct or 0.0
    low_s, high_s = sorted([mob_rec_share, pc_rec_share])

    title = (
        f"Vị thế 4 Nhóm Box Nội bộ — {labels_cfg['detail_rec']} chiếm "
        f"{format_pct(low_s, 1)}–{format_pct(high_s, 1)} tổng click ({bundle.period.labels.full_label})"
    )

    fig, axes = plt.subplots(1, 2, figsize=(12.43, 4.55))
    fig.subplots_adjust(left=0.075, right=0.975, top=0.73, bottom=0.14, wspace=0.28)
    fig.suptitle(title, fontsize=12.5, fontweight="bold", color=_NAVY, y=0.955)

    devices_order = ["mob", "pc"]
    dev_titles = [site_config.devices.get("mob", "Mobile"), site_config.devices.get("pc", "Desktop")]
    x = np.arange(len(devices_order))
    bar_width = 0.48

    # Left subplot: Total 14d Clicks stacked
    ax_left = axes[0]
    bottoms_abs = np.zeros(len(devices_order))
    for grp in cols_4:
        vals = np.array([share_lookup[(d, grp)].total_click_14d for d in devices_order], dtype=float)
        ax_left.bar(x, vals, width=bar_width, bottom=bottoms_abs, color=colors[grp], label=grp, edgecolor="white", linewidth=0.8)
        for i, val in enumerate(vals):
            pct = share_lookup[(devices_order[i], grp)].click_share_pct or 0.0
            if pct >= 6.0:
                ax_left.text(
                    x[i],
                    bottoms_abs[i] + val / 2.0,
                    format_int(val),
                    ha="center",
                    va="center",
                    fontsize=8.5,
                    fontweight="bold",
                    color="white",
                )
        bottoms_abs += vals

    for i, tot in enumerate(bottoms_abs):
        ax_left.text(
            x[i],
            tot * 1.02,
            f"Tổng: {format_int(tot)}",
            ha="center",
            va="bottom",
            fontsize=8.8,
            fontweight="bold",
            color=_SLATE_TEXT,
        )
    ax_left.set_ylim(0.0, float(np.max(bottoms_abs)) * 1.16 if np.max(bottoms_abs) > 0 else 1.0)
    ax_left.set_xticks(x)
    ax_left.set_xticklabels(dev_titles, fontsize=9.5, fontweight="bold")
    ax_left.yaxis.set_major_formatter(_thousands_formatter())
    ax_left.set_ylabel("Tổng Click 14 ngày", fontsize=9.5, fontweight="bold")
    ax_left.set_title("Tổng Click 14 ngày (4 nhóm nội bộ)", fontsize=10.2, fontweight="bold", pad=8)
    ax_left.grid(True, axis="y", alpha=0.5)
    ax_left.spines["top"].set_visible(False)
    ax_left.spines["right"].set_visible(False)

    # Right subplot: 100% Share stacked + callout for thin detail_aux band
    ax_right = axes[1]
    bottoms_pct = np.zeros(len(devices_order))
    aux_lbl = labels_cfg["detail_aux"]
    for grp in cols_4:
        pcts = np.array([share_lookup[(d, grp)].click_share_pct or 0.0 for d in devices_order], dtype=float)
        ax_right.bar(x, pcts, width=bar_width, bottom=bottoms_pct, color=colors[grp], edgecolor="white", linewidth=0.8)
        for i, pct in enumerate(pcts):
            if pct >= 6.0:
                ax_right.text(
                    x[i],
                    bottoms_pct[i] + pct / 2.0,
                    format_pct(pct),
                    ha="center",
                    va="center",
                    fontsize=8.8,
                    fontweight="bold",
                    color="white",
                )
        if grp == aux_lbl:
            for i, pct in enumerate(pcts):
                clicks_14d = share_lookup[(devices_order[i], grp)].total_click_14d
                y_anchor = bottoms_pct[i] + pct / 2.0
                x_text = x[i] + 0.34 if i == 0 else x[i] + 0.34
                ax_right.annotate(
                    f"Box phụ:\n{format_pct(pct)} ({format_int(clicks_14d)})",
                    xy=(x[i] + bar_width / 2.0, min(y_anchor, 99.6)),
                    xytext=(x[i] + 0.33, 94.0 if i == 0 else 94.0),
                    ha="left",
                    va="center",
                    fontsize=7.6,
                    fontweight="bold",
                    color="#5B21B6",
                    arrowprops={"arrowstyle": "->", "color": "#7C3AED", "lw": 1.1},
                )
        bottoms_pct += pcts

    ax_right.set_xlim(-0.45, 1.92)
    ax_right.set_ylim(0.0, 108.0)
    ax_right.set_xticks(x)
    ax_right.set_xticklabels(dev_titles, fontsize=9.5, fontweight="bold")
    ax_right.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{int(v)}%"))
    ax_right.set_ylabel("Tỷ trọng Click (%)", fontsize=9.5, fontweight="bold")
    ax_right.set_title("Cơ cấu Tỷ trọng (%) trên mẫu số 4 nhóm", fontsize=10.2, fontweight="bold", pad=8)
    ax_right.grid(True, axis="y", alpha=0.5)
    ax_right.spines["top"].set_visible(False)
    ax_right.spines["right"].set_visible(False)

    handles, leg_labels = ax_left.get_legend_handles_labels()
    fig.legend(
        handles,
        leg_labels,
        loc="upper center",
        bbox_to_anchor=(0.5, 0.89),
        ncol=4,
        fontsize=8.5,
        frameon=True,
        facecolor="white",
    )

    _save_figure(fig, out_path)
    return ChartArtifact(
        chart_id="fig3_share",
        path=out_path,
        title=title,
        dpi=_DPI,
        metadata={
            "denominator": "cols_4",
            "groups": cols_4,
            "detail_rec_shares": {"mob": mob_rec_share, "pc": pc_rec_share},
        },
    )


# ---------------------------------------------------------------------------
# Fig 4: Related BTV vs ALG Comparison (2x2 Grouped Bar)
# ---------------------------------------------------------------------------


def _truncate_chart_label(text: str, max_len: int = 16) -> str:
    clean = " ".join(text.strip().split())
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 1].rstrip() + "…"


def generate_fig4_btv_vs_alg(
    dataset: LoadedDataset,
    bundle: MetricsBundle,
    site_config: SiteConfig,
    out_path: Path,
) -> ChartArtifact:
    """Generate Fig 4: 2x2 W1 vs W2 comparison (2-device, 1-device, or top-rec fallback)."""
    _configure_style()
    btv_box = next((b for b in site_config.registry.boxes if b.role == "related_btv"), None)
    alg_box = next((b for b in site_config.registry.boxes if b.role == "related_alg"), None)
    det_df = dataset.box_df[build_detail_mask(dataset.box_df, site_config)]

    ba_map = {r.device: r for r in bundle.btv_vs_alg}
    valid_devices = [d for d in ("pc", "mob") if d in ba_map]

    combos: list[tuple[str, str, str]] = []
    chart_meta: dict[str, Any] = {}

    if btv_box is not None and alg_box is not None and len(valid_devices) == 2:
        combos = [
            ("pc", btv_box.table_bucket, "PC - BTV"),
            ("pc", alg_box.table_bucket, "PC - ALG"),
            ("mob", btv_box.table_bucket, "Mob - BTV"),
            ("mob", alg_box.table_bucket, "Mob - ALG"),
        ]
        pc_ba, mob_ba = ba_map["pc"], ba_map["mob"]
        title = (
            f"Đối đầu Tin liên quan BTV vs ALG — CTR chênh {format_ratio_x(pc_ba.ctr_ratio)} (PC) "
            f"& {format_ratio_x(mob_ba.ctr_ratio)} (Mob) ({bundle.period.labels.full_label})"
        )
        chart_meta = {
            "mode": "btv_vs_alg_both",
            "btv_box_id": btv_box.box_id,
            "alg_box_id": alg_box.box_id,
            "devices": ["pc", "mob"],
        }
    elif btv_box is not None and alg_box is not None and len(valid_devices) == 1:
        dev = valid_devices[0]
        dev_short = "PC" if dev == "pc" else "Mob"
        dev_label = site_config.devices.get(dev, dev_short)
        combos = [
            (dev, btv_box.table_bucket, f"{dev_short} - BTV"),
            (dev, alg_box.table_bucket, f"{dev_short} - ALG"),
        ]
        title = (
            f"Đối đầu Tin liên quan BTV vs ALG ({dev_label}) — "
            f"CTR chênh {format_ratio_x(ba_map[dev].ctr_ratio)} ({bundle.period.labels.full_label})"
        )
        chart_meta = {
            "mode": "btv_vs_alg_single",
            "btv_box_id": btv_box.box_id,
            "alg_box_id": alg_box.box_id,
            "devices": [dev],
        }
    else:
        box_cfg_map = {b.box_id: b for b in site_config.registry.boxes}
        rec_ids = {b.box_id for b in site_config.registry.boxes if b.group == "rec"}
        main_ids = {b.box_id for b in site_config.registry.boxes}
        selected_rows = []
        for dev in ("pc", "mob"):
            dev_rec = [
                r
                for r in bundle.kpi_rows
                if r.device == dev and r.box_id in rec_ids and r.total_view_14d > 0.0
            ]
            dev_rec.sort(key=lambda r: (-r.click_per_day, -r.total_view_14d, r.box_id))
            selected_rows.extend(dev_rec[:2])
        if not selected_rows:
            for dev in ("pc", "mob"):
                dev_main = [
                    r
                    for r in bundle.kpi_rows
                    if r.device == dev and r.box_id in main_ids and r.total_view_14d > 0.0
                ]
                dev_main.sort(key=lambda r: (-r.click_per_day, -r.total_view_14d, r.box_id))
                selected_rows.extend(dev_main[:2])

        fallback_box_ids: list[str] = []
        for r in selected_rows:
            dev_short = "PC" if r.device == "pc" else "Mob"
            bcfg = box_cfg_map.get(r.box_id)
            raw_lbl = (
                (bcfg.short_name if (bcfg and bcfg.short_name) else (bcfg.display_name if bcfg else r.display_name))
                or r.box_id
            )
            short_lbl = _truncate_chart_label(raw_lbl, max_len=16)
            combos.append((r.device, r.table_bucket, f"{dev_short} - {short_lbl}"))
            fallback_box_ids.append(f"{r.device}:{r.box_id}")

        title = f"So sánh Nhóm Box Gợi ý Chủ lực W1 vs W2 ({bundle.period.labels.full_label})"
        chart_meta = {
            "mode": "top_rec_fallback",
            "selected_boxes": fallback_box_ids,
        }

    metrics_w1: dict[str, list[float]] = {"click_d": [], "ctr": [], "uclick_d": [], "ctp": []}
    metrics_w2: dict[str, list[float]] = {"click_d": [], "ctr": [], "uclick_d": [], "ctp": []}

    for dev, bucket, _ in combos:
        sub = det_df[(det_df["Type"] == dev) & (det_df["table_bucket"] == bucket)]
        for wk, target in ((1, metrics_w1), (2, metrics_w2)):
            wdf = sub[sub["week_index"] == wk]
            v = float(wdf["Total View"].sum())
            c = float(wdf["Total Click"].sum())
            uv = float(wdf["user_box_days_view"].sum())
            uc = float(wdf["user_box_days_click"].sum())
            target["click_d"].append(c / 7.0)
            target["ctr"].append(safe_div(c, v, scale=100.0) or 0.0)
            target["uclick_d"].append(uc / 7.0)
            target["ctp"].append(safe_div(uc, uv, scale=100.0) or 0.0)

    fig, axes = plt.subplots(2, 2, figsize=(10.6, 6.92))
    fig.subplots_adjust(left=0.075, right=0.975, top=0.81, bottom=0.10, hspace=0.35, wspace=0.22)
    fig.suptitle(title, fontsize=12.0, fontweight="bold", color=_NAVY, y=0.96)

    panels = [
        (0, 0, "click_d", "Click / Ngày", False),
        (0, 1, "ctr", "CTR (%)", True),
        (1, 0, "uclick_d", "User Click / Ngày (user-box-days)", False),
        (1, 1, "ctp", "CTP (%)", True),
    ]
    x = np.arange(len(combos))
    width = 0.36
    x_labels = [c[2] for c in combos]

    for r_i, c_i, key, panel_title, is_pct in panels:
        ax = axes[r_i, c_i]
        v1 = metrics_w1[key]
        v2 = metrics_w2[key]
        if not combos:
            ax.text(
                0.5,
                0.5,
                "Chưa có dữ liệu box đủ điều kiện hiển thị.",
                ha="center",
                va="center",
                transform=ax.transAxes,
                fontsize=9.0,
                color=_MUTED_TEXT,
                style="italic",
            )
            ax.set_title(panel_title, fontsize=10.0, fontweight="bold", loc="left", pad=6)
            ax.set_xticks([])
            ax.spines["top"].set_visible(False)
            ax.spines["right"].set_visible(False)
            continue

        b1 = ax.bar(x - width / 2.0, v1, width=width, color=_W1_BAR_BLUE, label=bundle.period.labels.w1_label, zorder=3)
        b2 = ax.bar(x + width / 2.0, v2, width=width, color=_NAVY, label=bundle.period.labels.w2_label, zorder=3)

        max_v = max(v1 + v2) if (v1 or v2) else 1.0
        ax.set_ylim(0.0, max_v * 1.24 if max_v > 0 else 1.0)
        for bars in (b1, b2):
            for rect in bars:
                h = rect.get_height()
                lbl = format_pct(h) if is_pct else format_int(h)
                ax.text(
                    rect.get_x() + rect.get_width() / 2.0,
                    h + max_v * 0.02,
                    lbl,
                    ha="center",
                    va="bottom",
                    fontsize=7.6,
                    fontweight="bold",
                    color=_SLATE_TEXT,
                )

        ax.set_title(panel_title, fontsize=10.0, fontweight="bold", loc="left", pad=6)
        ax.set_xticks(x)
        ax.set_xticklabels(x_labels, fontsize=8.0 if len(combos) >= 3 else 8.5, fontweight="bold")
        ax.grid(True, axis="y", alpha=0.5)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        if is_pct:
            ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:.1f}%"))
        else:
            ax.yaxis.set_major_formatter(_thousands_formatter())

    if combos:
        handles, leg_labels = axes[0, 0].get_legend_handles_labels()
        fig.legend(
            handles,
            leg_labels,
            loc="upper center",
            bbox_to_anchor=(0.5, 0.90),
            ncol=2,
            fontsize=8.8,
            frameon=True,
            facecolor="white",
        )

    unmatched_notes = [
        f"{site_config.devices.get(r.device, r.device)}: chênh User View {format_pct(r.uv_diff_pct, 1)} (exposure_matched=False)"
        for r in bundle.btv_vs_alg
        if not r.exposure_matched and r.uv_diff_pct is not None
    ]
    if unmatched_notes:
        fig.text(
            0.5,
            0.02,
            "Lưu ý tiếp cận: " + "; ".join(unmatched_notes),
            ha="center",
            va="bottom",
            fontsize=8.2,
            style="italic",
            color=_MUTED_TEXT,
        )

    _save_figure(fig, out_path)
    return ChartArtifact(
        chart_id="fig4_btv_vs_alg",
        path=out_path,
        title=title,
        dpi=_DPI,
        metadata=chart_meta,
    )


# ---------------------------------------------------------------------------
# Fig 5: PC vs Mobile WoW Divergence (Fixed 7 rec boxes & D11 footnote)
# ---------------------------------------------------------------------------


def generate_fig5_divergence(
    bundle: MetricsBundle,
    site_config: SiteConfig,
    out_path: Path,
) -> ChartArtifact:
    """Generate Fig 5: Horizontal diverging bars for group=='rec' boxes eligible on both devices."""
    _configure_style()
    kpi_map = {(r.device, r.box_id): r for r in bundle.kpi_rows}
    rec_boxes = sorted(
        [b for b in site_config.registry.boxes if b.group == "rec"],
        key=lambda b: b.display_order_pc,
    )

    included: list[tuple[str, str]] = []
    excluded_rec: list[str] = []
    for box in rec_boxes:
        r_pc = kpi_map.get(("pc", box.box_id))
        r_mob = kpi_map.get(("mob", box.box_id))
        if (
            r_pc is not None
            and r_mob is not None
            and r_pc.eligible_for_wow
            and r_mob.eligible_for_wow
        ):
            included.append((box.box_id, box.display_name))
        else:
            excluded_rec.append(box.box_id)

    det_map = {r.device: r for r in bundle.detail_overview}
    pc_det = det_map.get("pc")
    mob_det = det_map.get("mob")
    phase_code, phase_label = resolve_pc_mob_phase(
        pc_det.click_wow_pct if pc_det else None,
        mob_det.click_wow_pct if mob_det else None,
    )
    title = (
        f"{phase_label} — Biến động WoW ({len(included)} Box Gợi ý Chính — "
        f"{bundle.period.labels.full_label})"
    )

    pc_label = site_config.devices.get("pc", "PC (Desktop)")
    mob_label = site_config.devices.get("mob", "Mobile Web")

    custom_fig5_fn = site_config.footnotes.get("fig5", "").strip()
    if custom_fig5_fn and not excluded_rec:
        fig5_footnote = custom_fig5_fn
    else:
        other_boxes = [
            (b.short_name or b.display_name)
            for b in site_config.registry.boxes
            if b.group != "rec"
        ]
        excl_parts: list[str] = []
        if other_boxes:
            excl_parts.append(f"loại trừ nhóm phụ ({', '.join(other_boxes[:3])})")
        if excluded_rec:
            excl_parts.append(f"ẩn {len(excluded_rec)} box thiếu sản lượng WoW")
        suffix_txt = "; ".join(excl_parts) if excl_parts else "đủ điều kiện so sánh WoW trên cả 2 thiết bị"
        fig5_footnote = f"Phạm vi: {len(included)} box gợi ý chính ({suffix_txt})."

    fig, axes = plt.subplots(1, 2, figsize=(12.43, 4.75), sharey=True)
    fig.subplots_adjust(left=0.20, right=0.97, top=0.77, bottom=0.18, wspace=0.14)
    fig.suptitle(title, fontsize=12.2, fontweight="bold", color=_NAVY, y=0.945)

    if not included:
        for col_idx, (_, panel_title) in enumerate(
            (("click_wow_pct", "Click WoW (%)"), ("ctp_wow_pct", "CTP WoW (%)"))
        ):
            ax = axes[col_idx]
            ax.text(
                0.5,
                0.5,
                "Chưa có box gợi ý nào đủ ngưỡng WoW\nđồng thời trên cả 2 thiết bị.",
                ha="center",
                va="center",
                transform=ax.transAxes,
                fontsize=9.2,
                color=_MUTED_TEXT,
                style="italic",
            )
            ax.set_title(panel_title, fontsize=10.2, fontweight="bold", pad=8)
            ax.set_yticks([])
            ax.spines["top"].set_visible(False)
            ax.spines["right"].set_visible(False)
    else:
        y = np.arange(len(included))
        height = 0.36

        for col_idx, (attr, panel_title) in enumerate(
            (("click_wow_pct", "Click WoW (%)"), ("ctp_wow_pct", "CTP WoW (%)"))
        ):
            ax = axes[col_idx]
            pc_vals = [to_py_float(getattr(kpi_map[("pc", bid)], attr), allow_none=True) or 0.0 for bid, _ in included]
            mob_vals = [to_py_float(getattr(kpi_map[("mob", bid)], attr), allow_none=True) or 0.0 for bid, _ in included]

            # Put PC on top bar (y - height/2 after invert_yaxis) and Mob on bottom bar (y + height/2)
            b_pc = ax.barh(y - height / 2.0, pc_vals, height=height, color=_BLUE_PC, label=pc_label, zorder=3)
            b_mob = ax.barh(y + height / 2.0, mob_vals, height=height, color=_ORANGE_MOB, label=mob_label, zorder=3)

            ax.axvline(0.0, color="#334155", linewidth=1.1, zorder=4)
            all_vals = pc_vals + mob_vals + [0.0]
            v_min, v_max = min(all_vals), max(all_vals)
            span = max(v_max - v_min, 10.0)
            pad_l = max(span * 0.28, 4.5)
            pad_r = max(span * 0.28, 4.5)
            ax.set_xlim(v_min - pad_l, v_max + pad_r)

            for bars, text_color in ((b_pc, _BLUE_PC), (b_mob, _ORANGE_ACCENT)):
                for rect in bars:
                    w = rect.get_width()
                    offset = span * 0.025
                    if w >= 0.0:
                        ax.text(w + offset, rect.get_y() + rect.get_height() / 2.0, format_signed_pct(w), va="center", ha="left", fontsize=7.8, fontweight="bold", color=text_color)
                    else:
                        ax.text(w - offset, rect.get_y() + rect.get_height() / 2.0, format_signed_pct(w), va="center", ha="right", fontsize=7.8, fontweight="bold", color=text_color)

            ax.set_title(panel_title, fontsize=10.2, fontweight="bold", pad=8)
            ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:+.0f}%"))
            ax.grid(True, axis="x", alpha=0.5)
            ax.spines["top"].set_visible(False)
            ax.spines["right"].set_visible(False)

        axes[0].set_yticks(y)
        axes[0].set_yticklabels([dname for _, dname in included], fontsize=9.0, fontweight="bold")
        axes[0].invert_yaxis()

        handles, leg_labels = axes[0].get_legend_handles_labels()
        fig.legend(
            handles,
            leg_labels,
            loc="upper center",
            bbox_to_anchor=(0.56, 0.875),
            ncol=2,
            fontsize=8.8,
            frameon=True,
            facecolor="white",
        )

    fig.text(
        0.5,
        0.03,
        fig5_footnote,
        ha="center",
        va="bottom",
        fontsize=8.3,
        style="italic",
        color=_MUTED_TEXT,
    )

    _save_figure(fig, out_path)
    return ChartArtifact(
        chart_id="fig5_divergence",
        path=out_path,
        title=title,
        dpi=_DPI,
        metadata={
            "included_box_ids": [bid for bid, _ in included],
            "excluded_rec_box_ids": excluded_rec,
            "footnote": fig5_footnote,
            "phase_code": phase_code,
        },
    )


# ---------------------------------------------------------------------------
# Entrypoint: Generate All 5 Charts
# ---------------------------------------------------------------------------


def generate_all_charts(
    dataset: LoadedDataset,
    bundle: MetricsBundle,
    site_config: SiteConfig,
    output_dir: Union[str, Path],
) -> ChartGenerationResult:
    """Generate all 5 PNG charts (200 DPI, Segoe UI) into output_dir."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    artifacts = {
        "fig1_traffic": generate_fig1_traffic(dataset, bundle, site_config, out_dir / "fig1_traffic.png"),
        "fig2_detail": generate_fig2_detail(dataset, bundle, site_config, out_dir / "fig2_detail.png"),
        "fig3_share": generate_fig3_share(bundle, site_config, out_dir / "fig3_share.png"),
        "fig4_btv_vs_alg": generate_fig4_btv_vs_alg(dataset, bundle, site_config, out_dir / "fig4_btv_vs_alg.png"),
        "fig5_divergence": generate_fig5_divergence(bundle, site_config, out_dir / "fig5_divergence.png"),
    }
    return ChartGenerationResult(output_dir=out_dir, artifacts=artifacts)
