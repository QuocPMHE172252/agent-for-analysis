"""Direct golden regression tests for report_agent.analytics.metrics_core."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from report_agent.analytics.metrics_core import (
    compute_box_kpi_rows,
    compute_box_robustness,
    compute_movers_and_waterfall,
)
from report_agent.data.local_provider import LocalDataProvider, load_site_config

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_DIR = ROOT / "data" / "golden"
SITE_YAML = ROOT / "knowledge" / "sites" / "thanhnien.yaml"
GOLDEN_FACTS_JSON = ROOT / "tests" / "fixtures" / "golden_facts.json"


def test_metrics_core_matches_golden_facts_100pct():
    site_cfg = load_site_config(SITE_YAML)
    dataset = LocalDataProvider(site_cfg, data_dir=GOLDEN_DIR).load(latest=True)
    golden_facts = {f["fact_id"]: f for f in json.loads(GOLDEN_FACTS_JSON.read_text(encoding="utf-8"))}

    rob_rows = compute_box_robustness(dataset.box_df, dataset.period, site_cfg)
    rob_map = {(r.device, r.box_id): r.robust for r in rob_rows}
    kpi_rows, _ = compute_box_kpi_rows(dataset.box_df, site_cfg, robustness_map=rob_map)
    waterfall = compute_movers_and_waterfall(dataset.box_df, kpi_rows, site_cfg)

    # Verify every registered box's KPI values against golden_facts.json
    for row in kpi_rows:
        if row.box_id == "cross_device_known":
            continue
        prefix = f"box.{row.device}.{row.box_id}"
        assert row.view_per_day == pytest.approx(golden_facts[f"{prefix}.view_per_day.full"]["value"], abs=1e-6)
        assert row.view_share_pct == pytest.approx(golden_facts[f"{prefix}.view_share.full"]["value"], abs=1e-6)
        assert row.click_per_day == pytest.approx(golden_facts[f"{prefix}.click_per_day.full"]["value"], abs=1e-6)
        assert row.ctr_pct == pytest.approx(golden_facts[f"{prefix}.ctr.full"]["value"], abs=1e-6)
        assert row.ctp_pct == pytest.approx(golden_facts[f"{prefix}.ctp.full"]["value"], abs=1e-6)
        assert row.exit_view_pct == pytest.approx(golden_facts[f"{prefix}.exit_view.full"]["value"], abs=1e-6)
        assert row.contrib_pp == pytest.approx(golden_facts[f"{prefix}.contrib_pp.wow"]["value"], abs=1e-6)
        if row.eligible_for_wow:
            assert row.click_wow_pct == pytest.approx(golden_facts[f"{prefix}.click.wow"]["value"], abs=1e-6)
            assert row.ctp_wow_pct == pytest.approx(golden_facts[f"{prefix}.ctp.wow"]["value"], abs=1e-6)

    # Verify robustness leave-one-pair-out against golden_facts.json
    for rob in rob_rows:
        fid = f"box.{rob.device}.{rob.box_id}.leave_one_pair_out.wow"
        if fid in golden_facts and golden_facts[fid]["value"] is not None:
            assert rob.leave_one_pair_out_wow_pct == pytest.approx(golden_facts[fid]["value"], abs=1e-6)

    # Verify waterfall reconciliation matches Detail total Click WoW on both PC and Mobile
    assert waterfall["mob"].total_contrib_pp == pytest.approx(
        golden_facts["detail.mob.click.wow"]["value"], abs=1e-6
    )
    assert waterfall["pc"].total_contrib_pp == pytest.approx(
        golden_facts["detail.pc.click.wow"]["value"], abs=1e-6
    )
