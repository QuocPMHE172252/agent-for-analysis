"""Unit and reconciliation tests for Pivot A Phase 2-Lite (2/2): compare, decompose, context, MCP tools."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from report_agent import mcp_server
from report_agent.toolkit import (
    ToolLedger,
    compare_periods,
    decompose_change,
    get_site_context,
)

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_STORE_ROOT = ROOT / "data" / "store"
FACTS_JSON = ROOT / "tests" / "fixtures" / "golden_facts.json"

W1_FROM, W1_TO = "2026-11-02", "2026-11-08"
W2_FROM, W2_TO = "2026-11-09", "2026-11-15"
TOL = 1e-4


@pytest.fixture(scope="module")
def golden_facts_map() -> dict[str, dict]:
    raw = json.loads(FACTS_JSON.read_text(encoding="utf-8"))
    return {item["fact_id"]: item for item in raw}


def test_compare_periods_reconciles_100pct_with_golden_facts_json(golden_facts_map):
    ledger = ToolLedger(session_id="test-compare-golden")

    # 1. Box-level reconciliation: all 9 main boxes + cross_device_known on BOTH pc & mob (20 rows)
    res_box = compare_periods(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        group_by="box",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res_box.status == "ok"
    assert res_box.row_count == 20
    assert res_box.data["is_7d_pair"] is True

    for row in res_box.data["rows"]:
        dev = row["device"]
        bid = row["box_id"]

        # click_wow_pct
        f_wow = golden_facts_map[f"box.{dev}.{bid}.click.wow"]
        assert row["eligible_for_wow"] == f_wow["eligible"]
        assert row["robust"] == f_wow["robust"]
        if f_wow["value"] is None:
            assert row["click_wow_pct"] is None
        else:
            assert row["click_wow_pct"] == pytest.approx(f_wow["value"], abs=TOL)
            assert ledger.contains_value(float(row["click_wow_pct"]), tol=1e-6)

        # ctr_pct (combined 14d matches facts.json ctr.full)
        f_ctr = golden_facts_map[f"box.{dev}.{bid}.ctr.full"]
        assert row["ctr_pct"] == pytest.approx(f_ctr["value"], abs=TOL)
        assert ledger.contains_value(float(row["ctr_pct"]), tol=1e-6)

        # ctp_pct & ctp_wow_pct
        f_ctp = golden_facts_map[f"box.{dev}.{bid}.ctp.full"]
        assert row["ctp_pct"] == pytest.approx(f_ctp["value"], abs=TOL)
        f_ctp_wow = golden_facts_map[f"box.{dev}.{bid}.ctp.wow"]
        if f_ctp_wow["value"] is None:
            assert row["ctp_wow_pct"] is None
        else:
            assert row["ctp_wow_pct"] == pytest.approx(f_ctp_wow["value"], abs=TOL)

    # 2. Device-level Detail Overview reconciliation
    res_dev = compare_periods(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        group_by="device",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res_dev.status == "ok"
    assert res_dev.row_count == 2
    for row in res_dev.data["rows"]:
        dev = row["device"]
        assert row["click_wow_pct"] == pytest.approx(golden_facts_map[f"detail.{dev}.click.wow"]["value"], abs=TOL)
        assert row["view_wow_pct"] == pytest.approx(golden_facts_map[f"detail.{dev}.view.wow"]["value"], abs=TOL)
        assert row["ctr_pct"] == pytest.approx(golden_facts_map[f"detail.{dev}.ctr.full"]["value"], abs=TOL)

    # 3. Site-level Traffic Summary reconciliation
    res_site = compare_periods(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        group_by="site",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res_site.status == "ok"
    assert res_site.row_count == 2
    for row in res_site.data["rows"]:
        dev = row["device"]
        assert row["delta_pct"]["pageviews_per_day"] == pytest.approx(
            golden_facts_map[f"traffic.{dev}.pv.wow"]["value"], abs=TOL
        )
        assert row["delta_pct"]["users_per_day"] == pytest.approx(
            golden_facts_map[f"traffic.{dev}.user.wow"]["value"], abs=TOL
        )
        assert row["delta_pct"]["duration_sec"] == pytest.approx(
            golden_facts_map[f"traffic.{dev}.duration.wow"]["value"], abs=TOL
        )


def test_decompose_change_reconciles_with_golden_facts_json(golden_facts_map):
    ledger = ToolLedger(session_id="test-decompose-golden")

    for dev in ("mob", "pc"):
        res = decompose_change(
            "thanhnien",
            W1_FROM,
            W1_TO,
            W2_FROM,
            W2_TO,
            device=dev,
            ledger=ledger,
            store_root=GOLDEN_STORE_ROOT,
        )
        assert res.status == "ok"
        assert res.data["device"] == dev
        assert res.data["is_disjoint_7d_pair"] is True
        assert res.row_count == 10  # 9 main boxes + cross_device_known

        # Waterfall total must match overall detail click WoW (%)
        f_tot_wow = golden_facts_map[f"detail.{dev}.click.wow"]
        assert res.data["total_detail_click_wow_pct"] == pytest.approx(f_tot_wow["value"], abs=TOL)
        assert res.data["total_contrib_pp"] == pytest.approx(f_tot_wow["value"], abs=TOL)
        assert ledger.contains_value(float(res.data["total_contrib_pp"]), tol=1e-6)

        by_id = {m["box_id"]: m for m in res.data["movers"]}
        for bid, m in by_id.items():
            f_pp = golden_facts_map[f"box.{dev}.{bid}.contrib_pp.wow"]
            assert m["contrib_pp"] == pytest.approx(f_pp["value"], abs=TOL)
            assert ledger.contains_value(float(m["contrib_pp"]), tol=1e-6)
            assert ledger.contains_value(float(m["click_per_day_delta"]), tol=1e-6)

            if bid != "cross_device_known":
                f_lopo = golden_facts_map[f"box.{dev}.{bid}.leave_one_pair_out.wow"]
                if f_lopo["value"] is None:
                    assert m["leave_one_pair_out_wow_pct"] is None
                else:
                    assert m["leave_one_pair_out_wow_pct"] == pytest.approx(f_lopo["value"], abs=TOL)
                assert m["days_up"] + m["days_down"] + m["days_flat"] == 7
                assert m["days_up_label"] == f"{m['days_up']}/7"

        # Specific spot checks explicitly mentioned in plan/acceptance criteria
        if dev == "mob":
            assert by_id["foryou2"]["contrib_pp"] == pytest.approx(-2.9277396238, abs=TOL)
            assert by_id["related_btv"]["contrib_pp"] == pytest.approx(-1.5253309446, abs=TOL)
            assert by_id["foryou2"]["robust"] is True
            assert by_id["related_btv"]["robust"] is True


def test_compare_and_decompose_arbitrary_periods_and_errors():
    ledger = ToolLedger()

    # 3-day vs 3-day arbitrary comparison with filters
    res_cmp = compare_periods(
        "thanhnien",
        "2026-11-02",
        "2026-11-04",
        "2026-11-09",
        "2026-11-11",
        metrics=["clicks_per_day", "ctr_pct", "ctr_pp"],
        device="mob",
        box_ids=["foryou2", "related_btv"],
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res_cmp.status == "ok"
    assert res_cmp.data["is_7d_pair"] is False
    assert res_cmp.row_count == 2
    for row in res_cmp.data["rows"]:
        assert row["device"] == "mob"
        assert row["robust"] is None
        assert set(row["period_a"].keys()) == {"clicks_per_day", "ctr_pct"}
        assert set(row["delta_pp"].keys()) == {"ctr_pp"}

    # 3-day vs 3-day arbitrary decomposition
    res_dec = decompose_change(
        "thanhnien",
        "2026-11-02",
        "2026-11-04",
        "2026-11-09",
        "2026-11-11",
        device="mob",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res_dec.status == "ok"
    assert res_dec.data["is_disjoint_7d_pair"] is False
    assert res_dec.data["total_contrib_pp"] == pytest.approx(
        res_dec.data["total_detail_click_wow_pct"], abs=TOL
    )
    assert all(m["robust"] is None for m in res_dec.data["movers"])
    assert all(m["leave_one_pair_out_wow_pct"] is None for m in res_dec.data["movers"])

    # Invalid inputs -> structured error envelopes
    assert compare_periods(
        "thanhnien", "2026-11-08", "2026-11-02", "2026-11-09", "2026-11-15", store_root=GOLDEN_STORE_ROOT
    ).status == "error"
    assert compare_periods(
        "thanhnien", W1_FROM, W1_TO, W2_FROM, W2_TO, metrics=["bad_metric"], store_root=GOLDEN_STORE_ROOT
    ).status == "error"
    assert decompose_change(
        "thanhnien", W1_FROM, W1_TO, W2_FROM, W2_TO, device="tablet", store_root=GOLDEN_STORE_ROOT  # type: ignore[arg-type]
    ).status == "error"


def test_get_site_context_yaml_fallback_and_markdown_override(tmp_path: Path):
    ledger = ToolLedger()

    # 1. YAML fallback when knowledge/site_context/thanhnien.md does not exist yet
    empty_ctx_dir = tmp_path / "empty_ctx"
    empty_ctx_dir.mkdir()
    res_yaml = get_site_context("thanhnien", ledger=ledger, site_context_dir=empty_ctx_dir)
    assert res_yaml.status == "ok"
    assert res_yaml.data["source"] == "yaml_fallback"
    content = res_yaml.data["content"]
    assert "Tầng 1" in content and "Tầng 5" in content
    assert "KHÔNG đề xuất xóa/giảm banner" in content
    assert "unknown" in content
    # Must contain ZERO golden period dates/figures
    for forbidden in ("2026-11-02", "2026-11-15", "02/11", "606716", "146090"):
        assert forbidden not in content

    # 2. Markdown override takes precedence when file exists
    md_dir = tmp_path / "site_context"
    md_dir.mkdir()
    md_file = md_dir / "thanhnien.md"
    md_file.write_text("# Custom Thanh Nien Context\nMobile layout is unverified.\n", encoding="utf-8")
    res_md = get_site_context("thanhnien", ledger=ledger, site_context_dir=md_dir)
    assert res_md.status == "ok"
    assert res_md.data["source"] == "markdown"
    assert "Custom Thanh Nien Context" in res_md.data["content"]

    # 3. Path traversal rejected
    assert get_site_context("../evil", ledger=ledger).status == "error"


def test_mcp_new_tools_shared_ledger_save_and_security(tmp_path: Path):
    sid = "pytest-mcp-session"
    mcp_server.reset_session_ledger(session_id=sid)

    r1 = mcp_server.get_schema(site_id="thanhnien", session_id=sid)
    r2 = mcp_server.query_data(
        site_id="thanhnien",
        sql="SELECT device, SUM(clicks) AS c FROM box_daily WHERE is_detail = true GROUP BY device ORDER BY device",
        session_id=sid,
    )
    r3 = mcp_server.compare_periods(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        device="mob",
        box_ids=["foryou2"],
        session_id=sid,
    )
    r4 = mcp_server.decompose_change(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        device="mob",
        session_id=sid,
    )
    r5 = mcp_server.calc(expression="round(27099.57 - 28705.71, 2)", inputs=[r2["call_id"]], session_id=sid)
    r6 = mcp_server.get_site_context(site_id="thanhnien", session_id=sid)

    for r in (r1, r2, r3, r4, r5, r6):
        assert r["status"] == "ok"

    assert [r["call_id"] for r in (r1, r2, r3, r4, r5, r6)] == [
        "c-0001",
        "c-0002",
        "c-0003",
        "c-0004",
        "c-0005",
        "c-0006",
    ]

    saved_path = mcp_server.save_session_ledger(str(tmp_path / "tool_ledger.json"), session_id=sid)
    assert saved_path.exists()
    reloaded = ToolLedger.load(saved_path)
    assert reloaded.session_id == sid
    assert len(reloaded.entries) == 6
    assert reloaded.contains_value(-1606.14, tol=1e-6)

    # Path traversal blocked cleanly on MCP tools
    bad = mcp_server.query_data(site_id="../evil", sql="SELECT 1", session_id=sid)
    assert bad["status"] == "error"
    assert bad["error_type"] == "ValueError"


def test_decompose_change_robustness_diagnostics_and_metric_dict_sync():
    metric_dict_path = ROOT / "knowledge" / "metric_dictionary.yaml"
    metric_dict = yaml.safe_load(metric_dict_path.read_text(encoding="utf-8"))
    robust_rule = metric_dict["formulas"]["robustness"]["robust_rule"]
    assert "abs(leave_one_pair_out_wow_pct) >= 0.5 * abs(click_wow_pct)" in robust_rule

    res_pc = decompose_change(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        device="pc",
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res_pc.status == "ok"
    pc_by_id = {m["box_id"]: m for m in res_pc.data["movers"]}

    foryou1_pc = pc_by_id["foryou1"]
    assert foryou1_pc["days_up_label"] == "6/7"
    assert foryou1_pc["direction_days_label"] == "Tăng 6/7 ngày"
    assert foryou1_pc["robust"] is False
    assert "loses_half_magnitude" in foryou1_pc["robust_fail_reasons"]
    assert foryou1_pc["robust_fail_reasons"] == ["loses_half_magnitude"]
    assert foryou1_pc["dominant_share_of_net_delta_pct"] == pytest.approx(
        558.0 / 933.0 * 100.0, abs=TOL
    )
    assert (
        foryou1_pc["robust_summary_vi"]
        == "Chưa bền — bỏ Thứ 5 còn +13.65% (< 50% mức +28.25%)"
    )

    res_mob = decompose_change(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        device="mob",
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res_mob.status == "ok"
    mob_by_id = {m["box_id"]: m for m in res_mob.data["movers"]}

    foryou1_mob = mob_by_id["foryou1"]
    assert foryou1_mob["direction_days_label"] == "Tăng 3/7 ngày"
    assert foryou1_mob["robust"] is False
    assert "flip_sign" in foryou1_mob["robust_fail_reasons"]
    assert "insufficient_consistent_days" in foryou1_mob["robust_fail_reasons"]
    assert foryou1_mob["dominant_share_of_net_delta_pct"] == pytest.approx(
        4283.0 / 3307.0 * 100.0, abs=TOL
    )
    assert (
        foryou1_mob["robust_summary_vi"]
        == "Chưa bền — chỉ tăng 3/7 ngày, bỏ Thứ 5 đảo chiều -4.14%"
    )

    related_alg_mob = mob_by_id["related_alg"]
    assert related_alg_mob["days_up_label"] == "0/7"
    assert related_alg_mob["direction_days_label"] == "Giảm 7/7 ngày"
    assert related_alg_mob["robust"] is True
    assert related_alg_mob["robust_fail_reasons"] == []
    assert related_alg_mob["robust_summary_vi"] == "Bền (giảm 7/7 ngày)"

    foryou2_mob = mob_by_id["foryou2"]
    assert foryou2_mob["direction_days_label"] == "Giảm 6/7 ngày"
    assert foryou2_mob["robust"] is True
    assert foryou2_mob["robust_fail_reasons"] == []
    assert foryou2_mob["robust_summary_vi"] == "Bền (giảm 6/7 ngày)"

    boxcate_mob = mob_by_id["boxcate_1_13"]
    assert boxcate_mob["eligible_for_wow"] is False
    assert boxcate_mob["direction_days_label"] == "n/m"
    assert boxcate_mob["robust_fail_reasons"] == []

    cross_mob = mob_by_id["cross_device_known"]
    assert cross_mob["direction_days_label"] is None
    assert cross_mob["dominant_share_of_net_delta_pct"] is None
    assert cross_mob["robust_fail_reasons"] == []
    assert cross_mob["robust_summary_vi"] is None

    res_short = decompose_change(
        "thanhnien",
        "2026-11-02",
        "2026-11-04",
        "2026-11-09",
        "2026-11-11",
        device="mob",
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res_short.status == "ok"
    for m in res_short.data["movers"]:
        assert m["direction_days_label"] is None
        assert m["dominant_share_of_net_delta_pct"] is None
        assert m["robust_fail_reasons"] == []
        assert m["robust_summary_vi"] is None


def test_compare_periods_view_share_pct_additive_and_filter_invariant():
    ledger = ToolLedger(session_id="test-view-share")

    res_all = compare_periods(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        group_by="box",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res_all.status == "ok"

    res_dev = compare_periods(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        group_by="device",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res_dev.status == "ok"
    dev_views = {r["device"]: float(r["combined"]["views"]) for r in res_dev.data["rows"]}

    for dev in ("pc", "mob"):
        dev_rows = [r for r in res_all.data["rows"] if r["device"] == dev]
        assert len(dev_rows) == 10
        share_sum = 0.0
        for row in dev_rows:
            assert "view_share_pct" in row
            expected = float(row["combined"]["views"]) / dev_views[dev] * 100.0
            assert row["view_share_pct"] == pytest.approx(expected, abs=TOL)
            assert ledger.contains_value(float(row["view_share_pct"]), tol=1e-6)
            share_sum += float(row["view_share_pct"])
        assert 99.99 <= share_sum <= 100.0 + TOL

    # Filtering to a single box must keep view_share_pct anchored to total device Detail views
    res_one = compare_periods(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        group_by="box",
        device="mob",
        box_ids=["foryou2"],
        store_root=GOLDEN_STORE_ROOT,
    )
    assert res_one.status == "ok"
    assert res_one.row_count == 1
    full_foryou2 = next(
        r for r in res_all.data["rows"] if r["device"] == "mob" and r["box_id"] == "foryou2"
    )
    assert res_one.data["rows"][0]["view_share_pct"] == pytest.approx(
        full_foryou2["view_share_pct"], abs=TOL
    )
    assert res_one.data["rows"][0]["view_share_pct"] < 100.0
