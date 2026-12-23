"""Tests for Step 1: ToolLedger in-memory cache, verify_numbers alt-text scan, and toolkit.charts."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from PIL import Image

from report_agent.memo import verify_numbers
from report_agent.toolkit import (
    PlotChartRequest,
    ToolLedger,
    ToolResult,
    calc,
    compare_periods,
    decompose_change,
    load_chart_palette,
    plot_chart,
    query_data,
)
from report_agent.toolkit.charts import (
    _compute_line_ref_indices,
    _format_value,
    _render_grouped_bar,
    _render_line_trend,
    _render_waterfall_contrib,
    _replace_raw_box_ids,
)

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_STORE_ROOT = ROOT / "data" / "store"
W1_FROM, W1_TO = "2026-11-02", "2026-11-08"
W2_FROM, W2_TO = "2026-11-09", "2026-11-15"


def _assert_valid_png(chart_path_str: str) -> tuple[int, int]:
    p = Path(chart_path_str)
    assert p.exists()
    assert p.stat().st_size > 10_000
    with Image.open(p) as im:
        assert im.format == "PNG"
        dpi = im.info.get("dpi")
        assert dpi is not None
        assert dpi[0] == pytest.approx(200.0, abs=1.0)
        assert dpi[1] == pytest.approx(200.0, abs=1.0)
        return im.size


# ---------------------------------------------------------------------------
# 1. Golden Chart 1: Mobile waterfall (top_n=6 -> 8 bars)
# ---------------------------------------------------------------------------


def test_plot_golden_chart1_mobile_waterfall_from_ledger_top_n_6_yields_8_bars(tmp_path: Path):
    ledger = ToolLedger(session_id="chart1-golden")
    dec = decompose_change(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        device="mob",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert dec.status == "ok"

    res = plot_chart(
        chart_type="waterfall_contrib",
        site_id="thanhnien",
        source_call_id=dec.call_id,
        y_fields=["click_per_day_delta"],
        top_n=6,
        title="Mobile giảm 1,606 click/ngày (-5.60%): cả box ALG lẫn BTV đều kéo giảm",
        out_dir=str(tmp_path),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res.status == "ok", res.error
    _assert_valid_png(res.data["chart_path"])

    pts = res.data["plotted_data"]["series"][0]["points"]
    assert len(pts) == 8
    other_pt = next(p for p in pts if p["x"] == "other_grouped")
    assert other_pt["label"] == "Nhóm còn lại (4 box)"
    assert pts[-1]["x"] == "total"

    # Waterfall sum must close exactly to net total
    non_total_sum = sum(float(p["y"]) for p in pts if p["x"] != "total")
    assert non_total_sum == pytest.approx(float(pts[-1]["y"]), abs=1e-6)

    # Folded sum must be recorded in ToolLedger
    other_sum = float(res.data["plotted_data"]["summary_values"]["other_grouped_sum"])
    assert other_sum == pytest.approx(float(other_pt["y"]), abs=1e-6)
    assert ledger.contains_value(other_sum, tol=1e-6)

    # Boss-facing fields must have zero call_id or internal tool/table names
    for field_name in ("title", "subtitle", "footnote", "markdown_embed"):
        text = str(res.data[field_name])
        assert not re.search(r"\bc-\d{3,}\b", text, re.IGNORECASE), text
        for forbidden in ("decompose_change", "compare_periods", "query_data", "box_daily", "site_daily"):
            assert forbidden not in text.lower(), text
    assert "\\" not in res.data["relative_path"]
    assert "\\" not in res.data["markdown_embed"]


# ---------------------------------------------------------------------------
# 2. Synthetic waterfall unmapped residual closure
# ---------------------------------------------------------------------------


def test_plot_waterfall_closes_unmapped_residual_to_zero(tmp_path: Path):
    ledger = ToolLedger(session_id="wf-residual")
    dec_cid = ledger.next_call_id()
    fake_dec = ToolResult(
        status="ok",
        call_id=dec_cid,
        tool="decompose_change",
        params={"site_id": "thanhnien", "device": "mob"},
        data={
            "site_id": "thanhnien",
            "device": "mob",
            "period_a": {"from": "2026-11-02", "to": "2026-11-08", "days": 7},
            "period_b": {"from": "2026-11-09", "to": "2026-11-15", "days": 7},
            "total_detail_click_per_day_a": 10000.0,
            "total_detail_click_per_day_b": 9000.0,
            "total_detail_click_per_day_delta": -1000.0,
            "total_detail_click_wow_pct": -10.0,
            "total_contrib_pp": -10.0,
            "unmapped_contrib_pp": -1.5,
            "movers": [
                {"box_id": "foryou2", "display_name": "Dành cho bạn - bot (ALG)", "click_per_day_delta": -600.0, "contrib_pp": -6.0},
                {"box_id": "related_btv", "display_name": "Tin liên quan (BTV)", "click_per_day_delta": -250.0, "contrib_pp": -2.5},
            ],
        },
        row_count=2,
    )
    ledger.record(fake_dec)

    res = plot_chart(
        chart_type="waterfall_contrib",
        site_id="thanhnien",
        source_call_id=dec_cid,
        y_fields=["click_per_day_delta"],
        title="Phân rã biến động có box chưa map khép kín sai số về không",
        out_dir=str(tmp_path),
        ledger=ledger,
    )
    assert res.status == "ok", res.error
    _assert_valid_png(res.data["chart_path"])

    pts = res.data["plotted_data"]["series"][0]["points"]
    unm = [p for p in pts if p["x"] == "unmapped"]
    assert len(unm) == 1
    assert unm[0]["y"] == pytest.approx(-150.0, abs=1e-6)
    assert unm[0]["contrib_pp"] == pytest.approx(-1.5, abs=1e-6)
    total_non_agg = sum(float(p["y"]) for p in pts if p["x"] != "total")
    assert total_non_agg == pytest.approx(-1000.0, abs=1e-6)


# ---------------------------------------------------------------------------
# 3. Golden Chart 2: foryou1 spike 12/11 via SQL & highlight_x
# ---------------------------------------------------------------------------


def test_plot_golden_chart2_foryou1_spike_1211_via_sql_and_highlight_x(tmp_path: Path):
    ledger = ToolLedger(session_id="chart2-golden")
    sql = (
        "SELECT date, device, SUM(clicks) AS clicks "
        "FROM box_daily "
        "WHERE box_id = 'foryou1' AND device IN ('mob','pc') "
        "AND date BETWEEN DATE '2026-11-02' AND DATE '2026-11-15' "
        "GROUP BY date, device ORDER BY date, device"
    )
    res = plot_chart(
        chart_type="line_trend",
        site_id="thanhnien",
        sql=sql,
        x_field="date",
        y_fields=["clicks"],
        series_field="device",
        split_date="2026-11-09",
        highlight_x=["2026-11-05", "2026-11-12"],
        title="Dành cho bạn - top tăng vọt đồng pha ngày 12/11 trên cả Mobile và PC",
        footnote="Thiếu dữ liệu nền nhiều tuần nên cần xác nhận sự kiện biên tập hoặc release ngày 12/11.",
        out_dir=str(tmp_path),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res.status == "ok", res.error
    _assert_valid_png(res.data["chart_path"])
    assert res.data["source_mode"] == "sql"
    assert res.data["layout"] == "2x1"
    assert res.data["split_marker"] == "x=6.5"

    by_series = {s["name"]: {p["x"]: p for p in s["points"]} for s in res.data["plotted_data"]["series"]}
    mob_pts = by_series["Mobile Web"]
    pc_pts = by_series["PC (Desktop)"]
    assert mob_pts["2026-11-05"]["highlighted"] is True
    assert mob_pts["2026-11-12"]["highlighted"] is True
    assert mob_pts["2026-11-05"]["y"] == pytest.approx(5146.0, abs=1.0)
    assert mob_pts["2026-11-12"]["y"] == pytest.approx(9429.0, abs=1.0)
    assert pc_pts["2026-11-05"]["y"] == pytest.approx(556.0, abs=1.0)
    assert pc_pts["2026-11-12"]["y"] == pytest.approx(1114.0, abs=1.0)


# ---------------------------------------------------------------------------
# 4. Golden Chart 3: PC BTV vs ALG grouped_bar (2 metrics + delta_pp)
# ---------------------------------------------------------------------------


def test_plot_golden_chart3_pc_btv_vs_alg_grouped_bar_two_metrics_and_delta_pp(tmp_path: Path):
    ledger = ToolLedger(session_id="chart3-golden")
    cmp_res = compare_periods(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        group_by="box",
        device="pc",
        box_ids=["related_btv", "related_alg"],
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert cmp_res.status == "ok"

    # Without calc(), ratio claims 5.78x / 6.0x in title MUST be blocked before writing PNG
    title = "Trên PC, Tin liên quan BTV vượt ALG 5.78x CTR và gần 6.0x click/ngày"
    blocked = plot_chart(
        chart_type="grouped_bar",
        site_id="thanhnien",
        source_call_id=cmp_res.call_id,
        y_fields=["clicks_per_day", "ctr_pct"],
        title=title,
        out_dir=str(tmp_path / "blocked"),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert blocked.status == "error"
    assert "5.78x" in (blocked.error or "")
    assert not (tmp_path / "blocked").exists()

    # Compute ratios explicitly via calc() -> now ledger approves
    rows_by_id = {r["box_id"]: r for r in cmp_res.data["rows"]}
    r_ctr = calc(
        f"round({rows_by_id['related_btv']['ctr_pct']} / {rows_by_id['related_alg']['ctr_pct']}, 2)",
        inputs=[cmp_res.call_id],
        ledger=ledger,
    )
    r_cpd = calc(
        f"round({rows_by_id['related_btv']['period_b']['clicks_per_day']} / {rows_by_id['related_alg']['period_b']['clicks_per_day']}, 1)",
        inputs=[cmp_res.call_id],
        ledger=ledger,
    )
    assert r_ctr.status == "ok" and r_cpd.status == "ok"

    ok = plot_chart(
        chart_type="grouped_bar",
        site_id="thanhnien",
        source_call_id=cmp_res.call_id,
        y_fields=["clicks_per_day", "ctr_pct"],
        title=title,
        out_dir=str(tmp_path / "ok"),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert ok.status == "ok", ok.error
    _assert_valid_png(ok.data["chart_path"])
    assert ok.data["layout"] == "1x2"
    panels = ok.data["plotted_data"]["panels"]
    assert len(panels) == 2
    ctr_panel = panels[1]
    assert ctr_panel["metric"] == "ctr_pct"
    assert all(str(b["text"]).endswith("pp") for b in ctr_panel["badges"])


# ---------------------------------------------------------------------------
# 5. compare_periods all 3 group_by modes + multi-device disambiguation
# ---------------------------------------------------------------------------


def test_plot_compare_periods_all_group_by_modes_and_multi_device_labels(tmp_path: Path):
    ledger = ToolLedger(session_id="cmp-modes")

    r_site = compare_periods(
        "thanhnien", W1_FROM, W1_TO, W2_FROM, W2_TO, group_by="site", ledger=ledger, store_root=GOLDEN_STORE_ROOT
    )
    p_site = plot_chart(
        chart_type="grouped_bar",
        site_id="thanhnien",
        source_call_id=r_site.call_id,
        title="So sánh Pageviews mỗi ngày toàn site giữa hai tuần",
        out_dir=str(tmp_path),
        ledger=ledger,
    )
    assert p_site.status == "ok", p_site.error
    _assert_valid_png(p_site.data["chart_path"])

    r_dev = compare_periods(
        "thanhnien", W1_FROM, W1_TO, W2_FROM, W2_TO, group_by="device", ledger=ledger, store_root=GOLDEN_STORE_ROOT
    )
    p_dev = plot_chart(
        chart_type="grouped_bar",
        site_id="thanhnien",
        source_call_id=r_dev.call_id,
        y_fields=["clicks_per_day", "ctr_pct"],
        title="So sánh Click mỗi ngày và CTR theo thiết bị",
        out_dir=str(tmp_path),
        ledger=ledger,
    )
    assert p_dev.status == "ok", p_dev.error
    _assert_valid_png(p_dev.data["chart_path"])

    r_box_both = compare_periods(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        group_by="box",
        box_ids=["related_btv", "foryou2"],
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    p_box = plot_chart(
        chart_type="grouped_bar",
        site_id="thanhnien",
        source_call_id=r_box_both.call_id,
        y_fields=["clicks_per_day"],
        title="So sánh đa thiết bị không trùng nhãn giữa PC và Mobile",
        out_dir=str(tmp_path),
        ledger=ledger,
    )
    assert p_box.status == "ok", p_box.error
    cats = p_box.data["plotted_data"]["categories"]
    assert len(cats) == 4
    assert len(set(cats)) == 4
    assert any("(PC)" in c for c in cats)
    assert any("(Mob)" in c for c in cats)

    # Filtered metrics -> requesting missing key returns clear error
    r_filtered = compare_periods(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        group_by="box",
        device="pc",
        metrics=["clicks_per_day"],
        box_ids=["related_btv"],
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    p_missing = plot_chart(
        chart_type="grouped_bar",
        site_id="thanhnien",
        source_call_id=r_filtered.call_id,
        y_fields=["ctr_pct"],
        title="Yêu cầu metric bị thiếu sau khi lọc metrics",
        out_dir=str(tmp_path / "missing"),
        ledger=ledger,
    )
    assert p_missing.status == "error"
    assert "ctr_pct" in (p_missing.error or "")
    assert "clicks_per_day" in (p_missing.error or "")


# ---------------------------------------------------------------------------
# 6. Zero LLM Math gate on title/subtitle/footnote + verify_numbers alt-text
# ---------------------------------------------------------------------------


def test_plot_rejects_unverified_numbers_in_title_subtitle_footnote(tmp_path: Path):
    ledger = ToolLedger(session_id="zero-math")
    r_dev = compare_periods(
        "thanhnien", W1_FROM, W1_TO, W2_FROM, W2_TO, group_by="device", ledger=ledger, store_root=GOLDEN_STORE_ROOT
    )

    bad_title = plot_chart(
        chart_type="grouped_bar",
        site_id="thanhnien",
        source_call_id=r_dev.call_id,
        title="Hiệu quả vượt trội gấp 5.78x và tăng 999 click mỗi ngày",
        out_dir=str(tmp_path / "t"),
        ledger=ledger,
    )
    assert bad_title.status == "error"
    assert not (tmp_path / "t").exists()

    bad_sub = plot_chart(
        chart_type="grouped_bar",
        site_id="thanhnien",
        source_call_id=r_dev.call_id,
        title="So sánh Click mỗi ngày theo thiết bị giữa hai tuần",
        subtitle="Ước tính tăng 888.88% bất thường",
        out_dir=str(tmp_path / "s"),
        ledger=ledger,
    )
    assert bad_sub.status == "error"
    assert not (tmp_path / "s").exists()

    bad_fn = plot_chart(
        chart_type="grouped_bar",
        site_id="thanhnien",
        source_call_id=r_dev.call_id,
        title="So sánh Click mỗi ngày theo thiết bị giữa hai tuần",
        footnote="Ghi chú kiểm tra con số bịa 777 click",
        out_dir=str(tmp_path / "f"),
        ledger=ledger,
    )
    assert bad_fn.status == "error"
    assert not (tmp_path / "f").exists()

    # verify_numbers must now catch fabricated numbers inside ![alt](path) while masking path
    check = verify_numbers(
        "![Biểu đồ bịa tăng 77.77%](charts/fig1_1234.png)\n![](charts/fig2_5678.png)",
        ledger,
    )
    assert check["ok"] is False
    assert [u["token"] for u in check["unmatched"]] == ["77.77%"]


# ---------------------------------------------------------------------------
# 7. Strip call_ids and internal tool/table names
# ---------------------------------------------------------------------------


def test_plot_strips_call_ids_and_internal_tool_names_from_footnote_and_embed(tmp_path: Path):
    ledger = ToolLedger(session_id="strip-refs")
    dec = decompose_change(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        device="mob",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    res = plot_chart(
        chart_type="waterfall_contrib",
        site_id="thanhnien",
        source_call_id=dec.call_id,
        title="Biến động Mobile theo dữ liệu decompose_change (c-0001) từ box_daily",
        footnote="Nguồn: compare_periods query_data c-0003 trên site_daily và box_daily.",
        out_dir=str(tmp_path),
        ledger=ledger,
    )
    assert res.status == "ok", res.error
    _assert_valid_png(res.data["chart_path"])
    for key in ("title", "subtitle", "footnote", "markdown_embed"):
        val = str(res.data[key])
        assert not re.search(r"\bc-\d{3,}\b", val, re.IGNORECASE), f"{key}: {val}"
        for tok in ("decompose_change", "compare_periods", "query_data", "box_daily", "site_daily"):
            assert tok not in val.lower(), f"{key}: {val}"


# ---------------------------------------------------------------------------
# 8. horizontal_bar ranking & diverging with n/m handling
# ---------------------------------------------------------------------------


def test_plot_horizontal_bar_ranking_and_diverging_with_nm_handling(tmp_path: Path):
    ledger = ToolLedger(session_id="hbar")
    cmp_box = compare_periods(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        group_by="box",
        device="mob",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    # Ranking (all positive clicks_per_day from period_b)
    r_rank = plot_chart(
        chart_type="horizontal_bar",
        site_id="thanhnien",
        source_call_id=cmp_box.call_id,
        y_fields=["clicks_per_day"],
        title="Xếp hạng Click mỗi ngày của các box trên Mobile",
        out_dir=str(tmp_path),
        ledger=ledger,
    )
    assert r_rank.status == "ok", r_rank.error
    _assert_valid_png(r_rank.data["chart_path"])

    # Diverging with synthetic n/m row
    synth_cid = ledger.next_call_id()
    ledger.record(
        ToolResult(
            status="ok",
            call_id=synth_cid,
            tool="compare_periods",
            params={"group_by": "box"},
            data={
                "site_id": "thanhnien",
                "group_by": "box",
                "period_a": {"from": W1_FROM, "to": W1_TO, "days": 7},
                "period_b": {"from": W2_FROM, "to": W2_TO, "days": 7},
                "rows": [
                    {"device": "mob", "box_id": "foryou1", "display_name": "Foryou1", "click_wow_pct": 12.5, "delta_pct": {"clicks_per_day": 12.5}},
                    {"device": "mob", "box_id": "foryou2", "display_name": "Foryou2", "click_wow_pct": -8.3, "delta_pct": {"clicks_per_day": -8.3}},
                    {"device": "mob", "box_id": "dongsukien", "display_name": "Dòng sự kiện", "click_wow_pct": None, "delta_pct": {"clicks_per_day": None}},
                ],
            },
            row_count=3,
        )
    )
    r_div = plot_chart(
        chart_type="horizontal_bar",
        site_id="thanhnien",
        source_call_id=synth_cid,
        y_fields=["click_wow_pct"],
        title="So sánh tăng giảm WoW giữa các box có xử lý nhóm thiếu dữ liệu",
        out_dir=str(tmp_path),
        ledger=ledger,
    )
    assert r_div.status == "ok", r_div.error
    _assert_valid_png(r_div.data["chart_path"])
    assert len(r_div.data["plotted_data"]["series"][0]["points"]) == 2
    assert "n/m" in r_div.data["footnote"].lower()


# ---------------------------------------------------------------------------
# 9. stacked_bar percent_100 and absolute record shares in ToolLedger
# ---------------------------------------------------------------------------


def test_plot_stacked_bar_percent_100_and_absolute_records_shares_in_ledger(tmp_path: Path):
    ledger = ToolLedger(session_id="stacked")
    q_cid = ledger.next_call_id()
    ledger.record(
        ToolResult(
            status="ok",
            call_id=q_cid,
            tool="query_data",
            params={},
            data={
                "columns": ["device", "chart3_group", "clicks"],
                "rows": [
                    {"device": "pc", "chart3_group": "Box rec ở Detail", "clicks": 600.0},
                    {"device": "pc", "chart3_group": "Home", "clicks": 360.0},
                    {"device": "pc", "chart3_group": "Other_Site", "clicks": 40.0},
                    {"device": "mob", "chart3_group": "Box rec ở Detail", "clicks": 700.0},
                    {"device": "mob", "chart3_group": "Home", "clicks": 270.0},
                    {"device": "mob", "chart3_group": "Other_Site", "clicks": 30.0},
                ],
            },
            row_count=6,
        )
    )
    r_pct = plot_chart(
        chart_type="stacked_bar",
        site_id="thanhnien",
        source_call_id=q_cid,
        x_field="device",
        y_fields=["clicks"],
        series_field="chart3_group",
        value_format="pct",
        title="Cơ cấu tỷ trọng click theo nhóm vị trí trên PC và Mobile",
        out_dir=str(tmp_path),
        ledger=ledger,
    )
    assert r_pct.status == "ok", r_pct.error
    _assert_valid_png(r_pct.data["chart_path"])
    assert r_pct.data["plotted_data"]["stack_mode"] == "percent_100"
    # Even thin slice (4.0% / 3.0% < 6%) is logged in ToolLedger
    assert ledger.contains_value(4.0, tol=1e-6)
    assert ledger.contains_value(3.0, tol=1e-6)
    assert ledger.contains_value(60.0, tol=1e-6)

    r_abs = plot_chart(
        chart_type="stacked_bar",
        site_id="thanhnien",
        source_call_id=q_cid,
        x_field="device",
        y_fields=["clicks"],
        series_field="chart3_group",
        value_format="int",
        title="Tổng số lượt click tuyệt đối theo nhóm vị trí thiết bị",
        out_dir=str(tmp_path),
        ledger=ledger,
    )
    assert r_abs.status == "ok", r_abs.error
    _assert_valid_png(r_abs.data["chart_path"])
    assert r_abs.data["plotted_data"]["stack_mode"] == "absolute"
    assert ledger.contains_value(1000.0, tol=1e-6)


# ---------------------------------------------------------------------------
# 10. line_trend arbitrary N days (5d & 21d) and optional split_date
# ---------------------------------------------------------------------------


def test_plot_line_trend_arbitrary_n_days_and_optional_split_date(tmp_path: Path):
    ledger = ToolLedger(session_id="line-ndays")
    # 5 days without split_date
    r5 = plot_chart(
        chart_type="line_trend",
        site_id="thanhnien",
        sql=(
            "SELECT date, SUM(clicks) AS clicks FROM box_daily "
            "WHERE device = 'mob' AND date BETWEEN DATE '2026-11-02' AND DATE '2026-11-06' "
            "GROUP BY date ORDER BY date"
        ),
        x_field="date",
        y_fields=["clicks"],
        title="Diễn biến tổng click Mobile trong giai đoạn năm ngày đầu kỳ",
        out_dir=str(tmp_path),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert r5.status == "ok", r5.error
    _assert_valid_png(r5.data["chart_path"])
    assert "split_marker" not in r5.data
    assert len(r5.data["plotted_data"]["categories"]) == 5

    # 21 synthetic days with split_date on day 11 (index 10 -> x=9.5)
    q21 = ledger.next_call_id()
    rows21 = [
        {"date": f"2026-11-{d:02d}", "clicks": 1000.0 + d * 25.0}
        for d in range(1, 22)
    ]
    ledger.record(
        ToolResult(
            status="ok",
            call_id=q21,
            tool="query_data",
            params={},
            data={"columns": ["date", "clicks"], "rows": rows21},
            row_count=21,
        )
    )
    r21 = plot_chart(
        chart_type="line_trend",
        site_id="thanhnien",
        source_call_id=q21,
        x_field="date",
        y_fields=["clicks"],
        split_date="2026-11-11",
        title="Xu hướng chuỗi dài nhiều ngày có vạch chia kỳ động",
        out_dir=str(tmp_path),
        ledger=ledger,
    )
    assert r21.status == "ok", r21.error
    _assert_valid_png(r21.data["chart_path"])
    assert r21.data["split_marker"] == "x=9.5"


# ---------------------------------------------------------------------------
# 11. SQL guard enforcement & truncated rejection
# ---------------------------------------------------------------------------


def test_plot_chart_sql_source_enforces_sql_guard_and_rejects_truncated(tmp_path: Path):
    ledger = ToolLedger(session_id="sql-guard")
    for bad_sql in (
        "DROP TABLE box_daily",
        "SELECT * FROM read_csv('C:/Windows/win.ini')",
        "SELECT 1 AS a; SELECT 2 AS b",
    ):
        res = plot_chart(
            chart_type="line_trend",
            site_id="thanhnien",
            sql=bad_sql,
            title="Kiểm tra chặn truy vấn SQL nguy hiểm không an toàn",
            out_dir=str(tmp_path),
            ledger=ledger,
            store_root=GOLDEN_STORE_ROOT,
        )
        assert res.status == "error"
        assert "sql_guard" in (res.error or "")

    # Truncated query_data must be rejected
    q_trunc = query_data(
        "thanhnien",
        "SELECT date, device, box_id, clicks FROM box_daily",
        limit=5,
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert q_trunc.status == "ok" and q_trunc.truncated is True
    r_trunc = plot_chart(
        chart_type="line_trend",
        site_id="thanhnien",
        source_call_id=q_trunc.call_id,
        x_field="date",
        y_fields=["clicks"],
        title="Từ chối vẽ biểu đồ khi dữ liệu truy vấn bị cắt dòng",
        out_dir=str(tmp_path),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert r_trunc.status == "error"
    assert "truncated" in (r_trunc.error or "").lower()


# ---------------------------------------------------------------------------
# 12. Ledger cache not serialized, FIFO cap=50, no dpi/pixel pollution
# ---------------------------------------------------------------------------


def test_plot_chart_ledger_cache_not_serialized_and_no_dpi_pollution(tmp_path: Path):
    ledger = ToolLedger(session_id="cache-check")
    dec = decompose_change(
        "thanhnien", W1_FROM, W1_TO, W2_FROM, W2_TO, device="mob", ledger=ledger, store_root=GOLDEN_STORE_ROOT
    )
    res = plot_chart(
        chart_type="waterfall_contrib",
        site_id="thanhnien",
        source_call_id=dec.call_id,
        y_fields=["click_per_day_delta"],
        top_n=6,
        title="Kiểm tra không rò rỉ thông số ảnh vào bộ số kiểm toán",
        out_dir=str(tmp_path),
        ledger=ledger,
    )
    assert res.status == "ok", res.error
    w_px, h_px = _assert_valid_png(res.data["chart_path"])
    assert "actual=" in res.data["render_spec"]
    assert f"{w_px}x{h_px}px" in res.data["render_spec"]
    assert "200dpi" in res.data["render_spec"]

    # Ensure render metadata numbers never enter ToolResult.data numeric fields
    for forbidden_key in ("dpi", "width_px", "height_px", "panel_count", "split_x"):
        assert forbidden_key not in res.data
    plot_entry = ledger.get_entry(res.call_id)
    assert plot_entry is not None
    plot_raw_vals = [n.raw for n in plot_entry.numbers]
    assert 200.0 not in plot_raw_vals
    assert float(w_px) not in plot_raw_vals
    assert float(h_px) not in plot_raw_vals

    # Save ledger -> JSON must NOT contain 'data' field on any entry
    ledger_file = tmp_path / "tool_ledger.json"
    ledger.save(ledger_file)
    raw_json = json.loads(ledger_file.read_text(encoding="utf-8"))
    for entry_dict in raw_json["entries"]:
        assert "data" not in entry_dict

    # Reloaded ledger loses in-memory cache -> clear error message
    reloaded = ToolLedger.load(ledger_file)
    assert reloaded.get_data(dec.call_id) is None
    r_miss = plot_chart(
        chart_type="waterfall_contrib",
        site_id="thanhnien",
        source_call_id=dec.call_id,
        title="Báo lỗi rõ ràng khi cache không còn trong bộ nhớ",
        out_dir=str(tmp_path),
        ledger=reloaded,
    )
    assert r_miss.status == "error"
    assert "cache" in (r_miss.error or "").lower()

    # FIFO cap at 50 cacheable entries
    fifo_ledger = ToolLedger(session_id="fifo-50")
    cids = []
    for i in range(55):
        cid = fifo_ledger.next_call_id()
        cids.append(cid)
        fifo_ledger.record(
            ToolResult(
                status="ok",
                call_id=cid,
                tool="query_data",
                params={},
                data={"columns": ["x"], "rows": [{"x": i}]},
                row_count=1,
            )
        )
    for old_cid in cids[:5]:
        assert fifo_ledger.get_data(old_cid) is None
    for kept_cid in cids[5:]:
        assert fifo_ledger.get_data(kept_cid) is not None


# ---------------------------------------------------------------------------
# 13. Request validation, cwd independence, OO API check, legacy untouched
# ---------------------------------------------------------------------------


def test_plot_chart_validation_errors_xor_missing_cache_bad_title_and_top_n(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # Exactly 16 flat fields on PlotChartRequest
    assert len(PlotChartRequest.model_fields) == 16

    ledger = ToolLedger(session_id="validation")
    # XOR violations: neither or both
    r_none = plot_chart(
        chart_type="line_trend",
        title="Tiêu đề đủ dài nhưng không truyền nguồn dữ liệu",
        out_dir=str(tmp_path),
        ledger=ledger,
    )
    assert r_none.status == "error"
    r_both = plot_chart(
        chart_type="line_trend",
        title="Tiêu đề đủ dài nhưng truyền đồng thời cả hai nguồn",
        source_call_id="c-0001",
        sql="SELECT 1 AS a",
        out_dir=str(tmp_path),
        ledger=ledger,
    )
    assert r_both.status == "error"

    # Bad title (< 12 chars or < 3 words)
    assert plot_chart(chart_type="line_trend", title="Ngắn quá", sql="SELECT 1 AS a", ledger=ledger).status == "error"

    # Bad top_n (bool / 1 / 16)
    for bad_n in (True, 1, 16):
        r_tn = plot_chart(
            chart_type="waterfall_contrib",
            title="Kiểm tra giới hạn tham số top_n ngoài khoảng hợp lệ",
            sql="SELECT 1 AS a",
            top_n=bad_n,  # type: ignore[arg-type]
            ledger=ledger,
        )
        assert r_tn.status == "error"

    # Path traversal blocked on site_id and run_id
    assert (
        plot_chart(
            chart_type="line_trend",
            site_id="../evil",
            title="Kiểm tra chặn path traversal trên site_id",
            sql="SELECT 1 AS a",
            ledger=ledger,
        ).status
        == "error"
    )
    assert (
        plot_chart(
            chart_type="line_trend",
            run_id="../evil",
            title="Kiểm tra chặn path traversal trên run_id",
            sql="SELECT 1 AS a",
            ledger=ledger,
        ).status
        == "error"
    )

    # Missing cache entry
    assert (
        plot_chart(
            chart_type="line_trend",
            source_call_id="c-9999",
            title="Kiểm tra lỗi khi source_call_id không tồn tại",
            ledger=ledger,
        ).status
        == "error"
    )

    # Invalid highlight_x key rejected cleanly
    q_cid = ledger.next_call_id()
    ledger.record(
        ToolResult(
            status="ok",
            call_id=q_cid,
            tool="query_data",
            params={},
            data={"columns": ["date", "clicks"], "rows": [{"date": "2026-11-02", "clicks": 100.0}, {"date": "2026-11-03", "clicks": 120.0}]},
            row_count=2,
        )
    )
    r_hl = plot_chart(
        chart_type="line_trend",
        source_call_id=q_cid,
        x_field="date",
        y_fields=["clicks"],
        highlight_x=["2026-12-31"],
        title="Kiểm tra báo lỗi khi mốc highlight_x không có trong dữ liệu",
        out_dir=str(tmp_path),
        ledger=ledger,
    )
    assert r_hl.status == "error"
    assert "2026-12-31" in (r_hl.error or "")

    # load_chart_palette is independent of cwd
    monkeypatch.chdir(tmp_path)
    pal = load_chart_palette()
    assert pal["header_navy"] == "#0B3D91"
    assert pal["accent_orange"] == "#D95F02"

    # OO API invariant: toolkit/charts.py must never import matplotlib.pyplot
    import ast

    charts_src = (ROOT / "src" / "report_agent" / "toolkit" / "charts.py").read_text(encoding="utf-8")
    tree = ast.parse(charts_src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert "pyplot" not in alias.name
        elif isinstance(node, ast.ImportFrom):
            assert "pyplot" not in (node.module or "")
            for alias in node.names:
                assert alias.name != "pyplot"


# ---------------------------------------------------------------------------
# 14. WS3: integer delta formatting, dynamic legend & wide waterfall, t-7 ref, box_id localization
# ---------------------------------------------------------------------------


def test_format_value_auto_integer_for_click_view_deltas_and_waterfall_labels(tmp_path: Path):
    assert _format_value(-840.43, "auto", "click_per_day_delta", signed=True) == "-840"
    assert _format_value(-1606.14, "auto", "click_per_day_delta", signed=True) == "-1,606"
    assert _format_value(472.43, "auto", "click_per_day_delta", signed=True) == "+472"
    assert _format_value(-1234.56, "auto", "views_per_day_delta", signed=True) == "-1,235"
    assert _format_value(2500.4, "auto", "pageviews_per_day_delta", signed=True) == "+2,500"
    assert _format_value(-1.14, "auto", "click_per_day_delta", signed=True) == "-1.14"
    assert _format_value(0.0, "auto", "click_per_day_delta", signed=True) == "0"

    ledger = ToolLedger(session_id="ws3-wf-int")
    dec = decompose_change(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        device="mob",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    res = plot_chart(
        chart_type="waterfall_contrib",
        site_id="thanhnien",
        source_call_id=dec.call_id,
        y_fields=["click_per_day_delta"],
        top_n=6,
        title="Mobile giảm 1,606 click/ngày (-5.60%) trong tuần so với tuần trước",
        out_dir=str(tmp_path),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res.status == "ok", res.error
    _assert_valid_png(res.data["chart_path"])

    req = PlotChartRequest(
        chart_type="waterfall_contrib",
        site_id="thanhnien",
        source_call_id=dec.call_id,
        y_fields=["click_per_day_delta"],
        top_n=6,
        title=res.data["title"],
    )
    fig, _, _, _ = _render_waterfall_contrib(
        res.data["plotted_data"],
        req,
        res.data["title"],
        res.data["subtitle"],
        res.data["footnote"],
        load_chart_palette(),
    )
    all_texts = [t.get_text() for t in fig.axes[0].texts]
    joined = "\n".join(all_texts)
    assert "-840" in joined
    assert "-1,606" in joined
    assert "-840.43" not in joined
    assert "-1,606.14" not in joined


def test_waterfall_dynamic_legend_and_wide_layout_for_nine_plus_bars(tmp_path: Path):
    palette = load_chart_palette()
    ledger = ToolLedger(session_id="ws3-wf-legend")
    dec = decompose_change(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        device="mob",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )

    # 1) Without top_n -> 11 bars, NO "Nhóm còn lại" in legend, wide figsize & smaller x font
    res_full = plot_chart(
        chart_type="waterfall_contrib",
        site_id="thanhnien",
        source_call_id=dec.call_id,
        y_fields=["click_per_day_delta"],
        title="Phân rã đầy đủ toàn bộ các box Mobile giữa hai tuần",
        out_dir=str(tmp_path / "full"),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res_full.status == "ok", res_full.error
    _assert_valid_png(res_full.data["chart_path"])

    req_full = PlotChartRequest(
        chart_type="waterfall_contrib",
        site_id="thanhnien",
        source_call_id=dec.call_id,
        y_fields=["click_per_day_delta"],
        title=res_full.data["title"],
    )
    fig_full, figsize_full, _, _ = _render_waterfall_contrib(
        res_full.data["plotted_data"],
        req_full,
        res_full.data["title"],
        res_full.data["subtitle"],
        res_full.data["footnote"],
        palette,
    )
    ax_full = fig_full.axes[0]
    assert figsize_full == (8.6, 4.9)
    legend_full = ax_full.get_legend()
    assert legend_full is not None
    assert [t.get_text() for t in legend_full.get_texts()] == ["Tăng", "Giảm", "Tổng ròng"]
    xtick_labels = ax_full.get_xticklabels()
    assert len(xtick_labels) == 11
    assert all(lbl.get_fontsize() <= 7.1 for lbl in xtick_labels)

    # 2) With top_n=6 -> 8 bars, includes "Nhóm còn lại" in legend, standard figsize
    res_top6 = plot_chart(
        chart_type="waterfall_contrib",
        site_id="thanhnien",
        source_call_id=dec.call_id,
        y_fields=["click_per_day_delta"],
        top_n=6,
        title="Phân rã top box Mobile có gom nhóm còn lại giữa hai tuần",
        out_dir=str(tmp_path / "top6"),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res_top6.status == "ok", res_top6.error
    req_top6 = PlotChartRequest(
        chart_type="waterfall_contrib",
        site_id="thanhnien",
        source_call_id=dec.call_id,
        y_fields=["click_per_day_delta"],
        top_n=6,
        title=res_top6.data["title"],
    )
    fig_top6, figsize_top6, _, _ = _render_waterfall_contrib(
        res_top6.data["plotted_data"],
        req_top6,
        res_top6.data["title"],
        res_top6.data["subtitle"],
        res_top6.data["footnote"],
        palette,
    )
    assert figsize_top6 == (8.0, 4.6)
    legend_top6 = fig_top6.axes[0].get_legend()
    assert legend_top6 is not None
    assert [t.get_text() for t in legend_top6.get_texts()] == [
        "Tăng",
        "Giảm",
        "Nhóm còn lại",
        "Tổng ròng",
    ]

    # 3) Synthetic negative-only waterfall -> legend has ONLY ["Giảm", "Tổng ròng"]
    synth_data = {
        "metric": "click_per_day_delta",
        "series": [
            {
                "name": "delta",
                "points": [
                    {"x": "foryou2", "label": "Dành cho bạn - bot", "y": -600.0, "is_total": False},
                    {"x": "related_btv", "label": "Tin liên quan (BTV)", "y": -400.0, "is_total": False},
                    {"x": "total", "label": "Tổng ròng", "y": -1000.0, "is_total": True},
                ],
            }
        ],
    }
    fig_neg, _, _, _ = _render_waterfall_contrib(
        synth_data,
        req_top6,
        "Kiểm tra legend chỉ có giảm và tổng ròng",
        "Phụ đề thử nghiệm",
        "Nguồn thử nghiệm",
        palette,
    )
    legend_neg = fig_neg.axes[0].get_legend()
    assert legend_neg is not None
    assert [t.get_text() for t in legend_neg.get_texts()] == ["Giảm", "Tổng ròng"]


def test_line_trend_auto_t_minus_7_reference_annotation_preserves_highlighted_flag(tmp_path: Path):
    palette = load_chart_palette()
    ledger = ToolLedger(session_id="ws3-line-ref")
    sql = (
        "SELECT date, device, SUM(clicks) AS clicks "
        "FROM box_daily "
        "WHERE box_id = 'foryou1' AND device IN ('mob','pc') "
        "AND date BETWEEN DATE '2026-11-02' AND DATE '2026-11-15' "
        "GROUP BY date, device ORDER BY date, device"
    )
    res = plot_chart(
        chart_type="line_trend",
        site_id="thanhnien",
        sql=sql,
        x_field="date",
        y_fields=["clicks"],
        series_field="device",
        split_date="2026-11-09",
        highlight_x=["2026-11-12"],
        title="Dành cho bạn - top tăng vọt ngày 12/11 so với cùng thứ tuần trước",
        out_dir=str(tmp_path),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res.status == "ok", res.error
    _assert_valid_png(res.data["chart_path"])

    pd_data = res.data["plotted_data"]
    by_series = {s["name"]: {p["x"]: p for p in s["points"]} for s in pd_data["series"]}
    mob_pts = by_series["Mobile Web"]
    pc_pts = by_series["PC (Desktop)"]
    assert mob_pts["2026-11-12"]["highlighted"] is True
    assert mob_pts["2026-11-05"]["highlighted"] is False
    assert pc_pts["2026-11-05"]["highlighted"] is False

    x_keys = pd_data["categories"]
    assert _compute_line_ref_indices(x_keys, True, "2026-11-09", [10]) == [3]
    assert _compute_line_ref_indices(x_keys, True, "2026-11-09", [3, 10]) == []

    req = PlotChartRequest(
        chart_type="line_trend",
        site_id="thanhnien",
        sql=sql,
        x_field="date",
        y_fields=["clicks"],
        series_field="device",
        split_date="2026-11-09",
        highlight_x=["2026-11-12"],
        title=res.data["title"],
    )
    fig, _, _, _ = _render_line_trend(
        pd_data,
        req,
        res.data["title"],
        res.data["subtitle"],
        res.data["footnote"],
        palette,
    )

    # Mobile panel (axes[0])
    mob_ax = fig.axes[0]
    mob_texts = {t.get_text(): t.get_color() for t in mob_ax.texts}
    assert mob_texts.get("9,429") == palette["bad_red"]
    assert mob_texts.get("5,146") == palette["text_muted"]
    assert len(mob_ax.collections) == 1

    # PC panel (axes[1])
    pc_ax = fig.axes[1]
    pc_texts = {t.get_text(): t.get_color() for t in pc_ax.texts}
    assert pc_texts.get("1,114") == palette["bad_red"]
    assert pc_texts.get("556") == palette["text_muted"]
    assert len(pc_ax.collections) == 1


def test_plot_chart_localizes_raw_box_ids_before_verify_numbers(tmp_path: Path):
    ledger = ToolLedger(session_id="ws3-localize-box-id")
    dec = decompose_change(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        device="mob",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    res = plot_chart(
        chart_type="waterfall_contrib",
        site_id="thanhnien",
        source_call_id=dec.call_id,
        y_fields=["click_per_day_delta"],
        top_n=6,
        title="Biến động foryou2, related_btv và boxcate_1_13 trên Mobile (-5.60%)",
        subtitle="Đối chiếu foryou1 và Đọc thêm (Stream) trong kỳ",
        footnote="Ghi chú riêng cho cothebanquantam và dongsukien.",
        out_dir=str(tmp_path),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res.status == "ok", res.error
    _assert_valid_png(res.data["chart_path"])

    for field_name in ("title", "markdown_embed"):
        txt = str(res.data[field_name])
        assert "Dành cho bạn - bot" in txt
        assert "Tin liên quan (BTV)" in txt
        assert "Cụm boxcate1–13" in txt
        for raw_id in ("foryou2", "related_btv", "boxcate_1_13"):
            assert raw_id not in txt.lower()

    assert "Dành cho bạn - top" in res.data["subtitle"]
    assert "Đọc thêm (Stream)" in res.data["subtitle"]
    assert "foryou1" not in res.data["subtitle"].lower()

    assert "Có thể bạn quan tâm" in res.data["footnote"]
    assert "Dòng sự kiện" in res.data["footnote"]
    assert "cothebanquantam" not in res.data["footnote"].lower()
    assert "dongsukien" not in res.data["footnote"].lower()

    # Zero LLM Math must still block fabricated numbers even alongside raw box_id
    bad = plot_chart(
        chart_type="waterfall_contrib",
        site_id="thanhnien",
        source_call_id=dec.call_id,
        y_fields=["click_per_day_delta"],
        title="Hiệu quả boxcate_1_13 tăng 999 click mỗi ngày",
        out_dir=str(tmp_path / "blocked"),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert bad.status == "error"
    assert "999" in (bad.error or "")
    assert "13" not in (bad.error or "")
    assert not (tmp_path / "blocked").exists()

    # Helper sanity check for duplicate parenthetical cleanup
    from report_agent.data.local_provider import load_site_config

    site_cfg = load_site_config(ROOT / "knowledge" / "sites" / "thanhnien.yaml")
    assert _replace_raw_box_ids("Dòng sự kiện (dongsukien)", site_cfg) == "Dòng sự kiện"


# ---------------------------------------------------------------------------
# 15. WS4 Regression tests: line_trend ylim & label collision, waterfall ylabel/footnote, grouped_bar diverging & threshold
# ---------------------------------------------------------------------------


def test_line_trend_shared_axis_global_ylim_and_close_highlight_labels_and_footnote(tmp_path: Path):
    """Regression test: multi-series line_trend (auto_facet=False) must use global min/max ylim,
    separate colliding labels at the same highlight_x (6,268 vs 6,169), and explain amber highlight band."""
    palette = load_chart_palette()
    ledger = ToolLedger(session_id="ws4-line-regression")
    q_cid = ledger.next_call_id()

    dates = [f"2026-11-{d:02d}" for d in range(2, 16)]
    # Series 1: peak 9,429 on 2026-11-12, dip < 3,500 (3,120 on 2026-11-08)
    s1_vals = [4100, 4050, 4200, 5146, 3980, 3450, 3120, 4300, 4420, 4510, 9429, 4600, 4250, 4180]
    # Series 2: close to Series 3 on highlight 2026-11-12 (6,268) and dip < 3,500 (3,280)
    s2_vals = [5200, 5100, 5300, 5400, 5050, 4900, 3280, 5150, 5220, 5310, 6268, 5180, 5020, 4980]
    # Series 3 (last series): peak 6,650 on 2026-11-05, value 6,169 on 2026-11-12 (within 10% span of 6,268)
    s3_vals = [5600, 5750, 5900, 6650, 5820, 5500, 5350, 5700, 5800, 5920, 6169, 5760, 5540, 5410]

    rows: list[dict[str, object]] = []
    for dt, v1, v2, v3 in zip(dates, s1_vals, s2_vals, s3_vals):
        rows.append({"date": dt, "box_id": "foryou1", "clicks": float(v1)})
        rows.append({"date": dt, "box_id": "foryou2", "clicks": float(v2)})
        rows.append({"date": dt, "box_id": "related_btv", "clicks": float(v3)})

    ledger.record(
        ToolResult(
            status="ok",
            call_id=q_cid,
            tool="query_data",
            params={},
            data={"columns": ["date", "box_id", "clicks"], "rows": rows},
            row_count=len(rows),
        )
    )

    res = plot_chart(
        chart_type="line_trend",
        site_id="thanhnien",
        source_call_id=q_cid,
        x_field="date",
        y_fields=["clicks"],
        series_field="box_id",
        split_date="2026-11-09",
        highlight_x=["2026-11-12"],
        title="Biến động ngày của ba box lớn trên Mobile với đỉnh 9,429 ngày 12/11",
        out_dir=str(tmp_path),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res.status == "ok", res.error
    _assert_valid_png(res.data["chart_path"])
    assert res.data["layout"] == "1x1"

    # Footnote must auto-explain the dark amber highlight band when split_date is present
    fn_low = str(res.data["footnote"]).lower()
    assert "dải vàng đậm" in fn_low
    assert "vùng vàng nhạt" in fn_low

    req = PlotChartRequest(
        chart_type="line_trend",
        site_id="thanhnien",
        source_call_id=q_cid,
        x_field="date",
        y_fields=["clicks"],
        series_field="box_id",
        split_date="2026-11-09",
        highlight_x=["2026-11-12"],
        title=res.data["title"],
    )
    fig, _, layout_str, _ = _render_line_trend(
        res.data["plotted_data"],
        req,
        res.data["title"],
        res.data["subtitle"],
        res.data["footnote"],
        palette,
    )
    assert layout_str == "1x1"
    ax = fig.axes[0]
    min_all = min(s1_vals + s2_vals + s3_vals)
    y_lo, y_hi = ax.get_ylim()
    assert y_hi > 9429.0
    assert y_lo < min_all

    # Two close highlight labels (6,268 vs 6,169) must NOT share the same offset position
    from matplotlib.text import Annotation

    ann_by_text = {
        t.get_text(): t for t in ax.texts if isinstance(t, Annotation)
    }
    assert "6,268" in ann_by_text
    assert "6,169" in ann_by_text
    ann_hi = ann_by_text["6,268"]
    ann_lo = ann_by_text["6,169"]
    assert ann_hi.xyann != ann_lo.xyann
    assert ann_hi.xyann[1] > 0
    assert ann_lo.xyann[1] < 0


def test_waterfall_contrib_has_ylabel_and_folded_box_names_in_footnote(tmp_path: Path):
    """Regression test: waterfall_contrib must set non-empty ylabel and list folded box names when top_n is used."""
    palette = load_chart_palette()
    ledger = ToolLedger(session_id="ws4-wf-ylabel")
    dec = decompose_change(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        device="mob",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert dec.status == "ok"

    res = plot_chart(
        chart_type="waterfall_contrib",
        site_id="thanhnien",
        source_call_id=dec.call_id,
        y_fields=["click_per_day_delta"],
        top_n=6,
        title="Phân rã biến động click mỗi ngày trên Mobile với nhóm còn lại",
        out_dir=str(tmp_path),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res.status == "ok", res.error
    _assert_valid_png(res.data["chart_path"])

    fn = str(res.data["footnote"])
    assert "Nhóm còn lại gộp 4 box:" in fn
    # Verify folded box names appear explicitly in footnote (none raw English IDs)
    assert any(name in fn for name in ("Dòng sự kiện", "Cross-device", "Có thể bạn quan tâm", "Cụm boxcate"))
    # Verify negative numbers in parentheses are preserved in chart titles
    assert "(-5.60%)" in plot_chart(
        chart_type="waterfall_contrib",
        site_id="thanhnien",
        source_call_id=dec.call_id,
        y_fields=["click_per_day_delta"],
        top_n=6,
        title="Mobile giảm 1,606 click/ngày (-5.60%) trên toàn bộ box chính",
        out_dir=str(tmp_path / "neg_paren"),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    ).data["title"]

    req = PlotChartRequest(
        chart_type="waterfall_contrib",
        site_id="thanhnien",
        source_call_id=dec.call_id,
        y_fields=["click_per_day_delta"],
        top_n=6,
        title=res.data["title"],
    )
    fig, _, _, _ = _render_waterfall_contrib(
        res.data["plotted_data"],
        req,
        res.data["title"],
        res.data["subtitle"],
        res.data["footnote"],
        palette,
    )
    ax = fig.axes[0]
    assert ax.get_ylabel().strip() != ""


def test_grouped_bar_supports_negative_values_and_ctr_threshold_line(tmp_path: Path):
    """Regression test: grouped_bar must handle negative values (ylim[0] < 0) and draw 2.0% reference line for ctr_pct."""
    from report_agent.data.local_provider import load_site_config

    palette = load_chart_palette()
    site_cfg = load_site_config(ROOT / "knowledge" / "sites" / "thanhnien.yaml")
    ledger = ToolLedger(session_id="ws4-gbar-regression")

    # 1) Diverging grouped_bar with negative values (PC vs Mobile Click WoW %)
    q_div = ledger.next_call_id()
    div_rows = [
        {"box_id": "foryou2", "device": "mob", "click_wow_pct": -14.88},
        {"box_id": "foryou2", "device": "pc", "click_wow_pct": 11.42},
        {"box_id": "related_btv", "device": "mob", "click_wow_pct": -8.30},
        {"box_id": "related_btv", "device": "pc", "click_wow_pct": 4.50},
        {"box_id": "stream", "device": "mob", "click_wow_pct": -1.20},
        {"box_id": "stream", "device": "pc", "click_wow_pct": 3.10},
    ]
    ledger.record(
        ToolResult(
            status="ok",
            call_id=q_div,
            tool="query_data",
            params={},
            data={"columns": ["box_id", "device", "click_wow_pct"], "rows": div_rows},
            row_count=len(div_rows),
        )
    )
    r_div = plot_chart(
        chart_type="grouped_bar",
        site_id="thanhnien",
        source_call_id=q_div,
        x_field="box_id",
        y_fields=["click_wow_pct"],
        series_field="device",
        value_format="pct",
        title="Biến động Click WoW lệch pha giữa Mobile và PC ở các box chính",
        out_dir=str(tmp_path / "div"),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert r_div.status == "ok", r_div.error
    _assert_valid_png(r_div.data["chart_path"])

    req_div = PlotChartRequest(
        chart_type="grouped_bar",
        site_id="thanhnien",
        source_call_id=q_div,
        x_field="box_id",
        y_fields=["click_wow_pct"],
        series_field="device",
        value_format="pct",
        title=r_div.data["title"],
    )
    fig_div, _, _, _ = _render_grouped_bar(
        r_div.data["plotted_data"],
        req_div,
        r_div.data["title"],
        r_div.data["subtitle"],
        r_div.data["footnote"],
        palette,
        site_cfg=site_cfg,
    )
    ax_div = fig_div.axes[0]
    assert ax_div.get_ylim()[0] < 0.0
    assert ax_div.get_ylim()[1] > 11.42
    # Negative bar labels placed below the bar (va="top")
    neg_labels = [t for t in ax_div.texts if t.get_text().startswith("-")]
    assert neg_labels
    assert all(t.get_va() == "top" for t in neg_labels)

    # 2) grouped_bar with ctr_pct draws the 2.0% threshold dashed line & label
    cmp_res = compare_periods(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        group_by="box",
        device="pc",
        box_ids=["related_btv", "related_alg"],
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert cmp_res.status == "ok"
    r_ctr = plot_chart(
        chart_type="grouped_bar",
        site_id="thanhnien",
        source_call_id=cmp_res.call_id,
        y_fields=["clicks_per_day", "ctr_pct"],
        title="So sánh hiệu quả hai box Tin liên quan trên PC theo tuần",
        out_dir=str(tmp_path / "ctr"),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert r_ctr.status == "ok", r_ctr.error
    _assert_valid_png(r_ctr.data["chart_path"])

    req_ctr = PlotChartRequest(
        chart_type="grouped_bar",
        site_id="thanhnien",
        source_call_id=cmp_res.call_id,
        y_fields=["clicks_per_day", "ctr_pct"],
        title=r_ctr.data["title"],
    )
    fig_ctr, _, _, _ = _render_grouped_bar(
        r_ctr.data["plotted_data"],
        req_ctr,
        r_ctr.data["title"],
        r_ctr.data["subtitle"],
        r_ctr.data["footnote"],
        palette,
        site_cfg=site_cfg,
    )
    ctr_ax = fig_ctr.axes[1]
    has_2pct_line = any(
        line.get_linestyle() == "--"
        and len(line.get_ydata()) >= 2
        and all(float(y) == pytest.approx(2.0, abs=1e-6) for y in line.get_ydata())
        for line in ctr_ax.lines
    )
    assert has_2pct_line
    assert any("2.0%" in t.get_text() for t in ctr_ax.texts)

