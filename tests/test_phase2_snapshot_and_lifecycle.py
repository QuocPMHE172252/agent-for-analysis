"""Phase 2 acceptance tests: Level 3 build_weekly_snapshot, batch calc, caveats trimming,
ingest_data path security, cross-week memory (run_summary + get_recent_memos), and ledger size budget."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from report_agent import mcp_server
from report_agent.data.local_provider import load_site_config
from report_agent.memo import (
    extract_run_summary,
    get_recent_memos,
    is_same_period_memo,
    lint_executive,
    verify_numbers,
    write_run_summary,
)
from report_agent.toolkit import (
    ToolLedger,
    build_weekly_snapshot,
    calc,
    plot_chart,
    query_data,
)

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_STORE_ROOT = ROOT / "data" / "store"
THANHNIEN_CFG_PATH = ROOT / "knowledge" / "sites" / "thanhnien.yaml"
GOLDEN_FACTS_JSON = ROOT / "tests" / "fixtures" / "golden_facts.json"

W1_FROM, W1_TO = "2026-11-02", "2026-11-08"
W2_FROM, W2_TO = "2026-11-09", "2026-11-15"


# ---------------------------------------------------------------------------
# 1. Level 3 build_weekly_snapshot matches golden_facts.json in 1 call_id
# ---------------------------------------------------------------------------


def test_phase2_build_weekly_snapshot_golden_and_anomalies():
    ledger = ToolLedger(session_id="phase2-snapshot-golden")
    golden_facts = {
        f["fact_id"]: f for f in json.loads(GOLDEN_FACTS_JSON.read_text(encoding="utf-8"))
    }

    snap = build_weekly_snapshot(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
        site_config_path=THANHNIEN_CFG_PATH,
    )
    assert snap.status == "ok", snap.error
    assert snap.call_id == "c-0001"
    assert len(ledger.entries) == 1  # Strictly 1 call_id!
    assert ledger.get_data("c-0001") is not None  # Cached for plot_chart / verify_table_rows
    assert any("user-box-days" in c for c in snap.caveats)

    data = snap.data
    cov = data["coverage_and_warnings"]
    assert cov["missing_dates"] == []
    assert cov["is_partial_day"] is False
    assert cov["insufficient_multi_week_history"] is True
    assert cov["warnings_vi"]  # Clean Vietnamese warning about 14-day history
    assert all("insufficient_history" not in w for w in cov["warnings_vi"])

    # Baseline Scorecard 2x7 matches golden_facts.json
    sc_rows = {r["device"]: r for r in data["baseline_scorecard"]["rows"]}
    assert set(sc_rows.keys()) == {"mob", "pc"}
    assert sc_rows["mob"]["detail_clicks_wow_pct"] == pytest.approx(
        golden_facts["detail.mob.click.wow"]["value"], abs=1e-6
    )
    assert sc_rows["pc"]["detail_clicks_wow_pct"] == pytest.approx(
        golden_facts["detail.pc.click.wow"]["value"], abs=1e-6
    )
    assert sc_rows["mob"]["pv_wow_pct"] == pytest.approx(
        golden_facts["traffic.mob.pv.wow"]["value"], abs=1e-6
    )
    assert sc_rows["pc"]["pv_wow_pct"] == pytest.approx(
        golden_facts["traffic.pc.pv.wow"]["value"], abs=1e-6
    )

    # Appendix 11-column tables match golden_facts.json for every registered box + Tổng toàn Detail
    app = data["appendix_tables"]
    for dev in ("mob", "pc"):
        assert "Tổng toàn Detail" in app[f"markdown_{dev}"]
        header_cols = [c.strip() for c in app[f"markdown_{dev}"].splitlines()[0].strip("|").split("|")]
        assert len(header_cols) == 11
        for row in app[f"rows_{dev}"]:
            bid = row["box_id"]
            if bid == "cross_device_known":
                continue
            prefix = f"box.{dev}.{bid}"
            assert row["views_per_day"] == pytest.approx(
                golden_facts[f"{prefix}.view_per_day.full"]["value"], abs=1e-6
            )
            assert row["clicks_per_day"] == pytest.approx(
                golden_facts[f"{prefix}.click_per_day.full"]["value"], abs=1e-6
            )
            assert row["ctr_pct"] == pytest.approx(
                golden_facts[f"{prefix}.ctr.full"]["value"], abs=1e-6
            )
            assert row["ctp_pct"] == pytest.approx(
                golden_facts[f"{prefix}.ctp.full"]["value"], abs=1e-6
            )
            assert row["contrib_pp"] == pytest.approx(
                golden_facts[f"{prefix}.contrib_pp.wow"]["value"], abs=1e-6
            )

    # Anomalies: spike Thursday 2026-11-12 on foryou1 (both PC & Mob), PC vs Mob divergence, Opportunity Sizing BTV vs ALG
    anomalies = data["anomalies_to_investigate"]
    spikes = anomalies["single_day_spikes"]
    fy1_mob_spike = next(
        (s for s in spikes if s["device"] == "mob" and s["box_id"] == "foryou1"),
        None,
    )
    fy1_pc_spike = next(
        (s for s in spikes if s["device"] == "pc" and s["box_id"] == "foryou1"),
        None,
    )
    assert fy1_mob_spike is not None
    assert fy1_pc_spike is not None
    assert fy1_mob_spike["dominant_w2_date"] == "2026-11-12"
    assert fy1_pc_spike["dominant_w2_date"] == "2026-11-12"
    assert fy1_mob_spike["cross_platform_same_day"] is True
    assert fy1_pc_spike["cross_platform_same_day"] is True

    div = anomalies["platform_divergence"]
    assert div["detected"] is True
    assert div["pc_click_wow_pct"] == pytest.approx(3.76578, abs=1e-2)
    assert div["mob_click_wow_pct"] == pytest.approx(-5.5952, abs=1e-2)

    opps = anomalies["structural_gaps_and_opportunity_sizing"]
    btv_alg_pc = next(
        (
            o
            for o in opps
            if o["device"] == "pc"
            and o["leader_box_id"] == "related_btv"
            and o["laggard_box_id"] == "related_alg"
        ),
        None,
    )
    assert btv_alg_pc is not None
    assert btv_alg_pc["theoretical_ceiling_clicks_per_day"] > 0
    assert btv_alg_pc["conservative_25_clicks_per_day"] == pytest.approx(
        btv_alg_pc["theoretical_ceiling_clicks_per_day"] * 0.25, abs=1e-6
    )
    assert btv_alg_pc["conservative_50_clicks_per_day"] == pytest.approx(
        btv_alg_pc["theoretical_ceiling_clicks_per_day"] * 0.50, abs=1e-6
    )

    # ALG self-critique hint warns not to blame ALG alone on Mobile
    assert anomalies["alg_self_critique_hint"]["mob"]["both_btv_and_alg_down"] is True


# ---------------------------------------------------------------------------
# 2. Generated Scorecard & Appendix Markdown pass verify_numbers(strict=True) & lint_executive with 0 issues
# ---------------------------------------------------------------------------


def test_phase2_snapshot_markdown_passes_strict_verify_and_lint():
    site_cfg = load_site_config(THANHNIEN_CFG_PATH)
    ledger = ToolLedger(session_id="phase2-md-gate")
    snap = build_weekly_snapshot(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
        site_config_path=THANHNIEN_CFG_PATH,
    )
    assert snap.status == "ok"

    sc_md = snap.data["baseline_scorecard"]["scorecard_markdown"]
    app = snap.data["appendix_tables"]
    full_md = "\n\n".join(
        [
            "## Mốc neo tổng quan 60 giây",
            sc_md,
            "## Phụ lục",
            "### Phụ lục A — Mobile Web",
            app["markdown_mob"],
            "\n".join(app["footnotes_mob"]),
            "### Phụ lục B — PC Desktop",
            app["markdown_pc"],
            "\n".join(app["footnotes_pc"]),
        ]
    )

    # Must pass strict verify_numbers (both with and without site_cfg) with 0 unmatched & 0 semantic mismatches
    rep_strict = verify_numbers(full_md, ledger, site_cfg=site_cfg, strict=True)
    assert rep_strict["ok"] is True
    assert rep_strict["unmatched"] == []
    assert rep_strict["semantic_mismatches"] == []

    rep_strict_no_cfg = verify_numbers(full_md, ledger, strict=True)
    assert rep_strict_no_cfg["ok"] is True

    # Must pass lint_executive with 0 warnings
    lint_rep = lint_executive(full_md, site_cfg=site_cfg)
    assert lint_rep["ok"] is True, lint_rep["warnings"]
    assert lint_rep["warnings"] == []


# ---------------------------------------------------------------------------
# 3. Batch calc() & per-expression origin enforcement + caveats trimming
# ---------------------------------------------------------------------------


def test_phase2_batch_calc_origin_and_caveats_trimming():
    ledger = ToolLedger(session_id="phase2-batch-calc")
    snap = build_weekly_snapshot(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
        site_config_path=THANHNIEN_CFG_PATH,
    )
    assert snap.status == "ok"

    fy1_mob = next(r for r in snap.data["appendix_tables"]["rows_mob"] if r["box_id"] == "foryou1")
    exit_pct = fy1_mob["exit_view_pct"]
    c_mob_w1 = snap.data["baseline_scorecard"]["rows"][0]["detail_clicks_w1_per_day"]
    c_mob_w2 = snap.data["baseline_scorecard"]["rows"][0]["detail_clicks_w2_per_day"]

    # Batch calc with 2 valid derived expressions + 1 constant_only expression in 1 call_id
    r_batch = calc(
        expressions={
            "keep_reading_pct": f"round(100 - {exit_pct:.2f}, 2)",
            "abs_click_drop": f"round({c_mob_w1:.2f} - {c_mob_w2:.2f}, 0)",
            "sneaky_fake": "round(77.77, 2)",
        },
        inputs=[snap.call_id],
        ledger=ledger,
    )
    assert r_batch.status == "ok", r_batch.error
    assert r_batch.call_id == "c-0002"
    assert r_batch.caveats == []  # No caveat spam
    assert r_batch.data["origin"] == "mixed"
    assert r_batch.data["origins"]["keep_reading_pct"] == "derived_from_ledger"
    assert r_batch.data["origins"]["abs_click_drop"] == "derived_from_ledger"
    assert r_batch.data["origins"]["sneaky_fake"] == "constant_only"

    keep_val = r_batch.data["results"]["keep_reading_pct"]
    drop_val = int(r_batch.data["results"]["abs_click_drop"])

    # Derived outputs pass verify_numbers, while sneaky_fake is still blocked!
    assert verify_numbers(f"Tỷ lệ tiếp tục cuộn đạt {keep_val:.2f}% và giảm {drop_val:,} click/ngày.", ledger)["ok"] is True
    rep_fake = verify_numbers("Tăng ảo 77.77%.", ledger)
    assert rep_fake["ok"] is False
    assert [u["token"] for u in rep_fake["unmatched"]] == ["77.77%"]

    # Passing both expression and expressions, or neither -> error
    assert calc("1 + 1", expressions={"a": "1 + 1"}).status == "error"
    assert calc().status == "error"


# ---------------------------------------------------------------------------
# 4. ingest_data path security + idempotent ingest + run_summary.json & get_recent_memos
# ---------------------------------------------------------------------------


def test_phase2_ingest_data_security_and_cross_week_memory(tmp_path: Path, monkeypatch):
    # 4a. Path traversal / outside ROOT_DIR / "data" MUST be blocked
    bad_rel = mcp_server.ingest_data(site_id="thanhnien", data_dir="../../Windows")
    assert bad_rel["status"] == "error"
    assert bad_rel["error_type"] == "ValueError"

    bad_abs = mcp_server.ingest_data(site_id="thanhnien", data_dir=str(tmp_path))
    assert bad_abs["status"] == "error"
    assert bad_abs["error_type"] == "ValueError"

    bad_file = mcp_server.ingest_data(site_id="thanhnien", web_files=["../../Windows/win.ini"])
    assert bad_file["status"] == "error"
    assert bad_file["error_type"] == "ValueError"

    # 4b. Valid data_dir inside ROOT_DIR/data ingests idempotently into isolated test store
    isolated_store = tmp_path / "store"
    monkeypatch.setattr(mcp_server, "_DEFAULT_STORE_ROOT", isolated_store)

    ing1 = mcp_server.ingest_data(site_id="thanhnien", data_dir="data/golden")
    assert ing1["status"] == "ok", ing1
    assert ing1["box_rows_total"] > 0
    assert ing1["site_rows_total"] > 0
    assert ing1["date_min"] == W1_FROM
    assert ing1["date_max"] == W2_TO

    # Re-ingesting the same folder is idempotent (row totals unchanged, deduped > 0)
    ing2 = mcp_server.ingest_data(site_id="thanhnien", data_dir="data/golden")
    assert ing2["status"] == "ok"
    assert ing2["box_rows_total"] == ing1["box_rows_total"]
    assert ing2["site_rows_total"] == ing1["site_rows_total"]
    assert ing2["box_rows_deduped"] > 0

    # 4c. save_memo writes audit/run_summary.json and get_recent_memos reads back Action Plan P0/P1
    sid = "phase2-memory-session"
    snap_res = mcp_server.build_weekly_snapshot(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        session_id=sid,
    )
    assert snap_res["status"] == "ok"

    memo_md = (
        "# Weekly Analyst Memo — Báo Thanh Niên\n\n"
        "## Headline\n"
        "- `[SỐ LIỆU]` Mobile giảm 5.60% trong khi PC tăng 3.77%.\n"
        "- `[ƯU TIÊN HÀNH ĐỘNG]` Xuất log theo giờ ngày Thứ 5 trong sáng Thứ Ba.\n\n"
        "### Phát hiện 1: Mobile giảm 5.60% trên diện rộng\n"
        "- Cả nhóm thuật toán và biên tập tay đều giảm.\n\n"
        "### Phát hiện 2: Đột biến ngày Thứ 5 trên Dành cho bạn - top\n"
        "- Xuất hiện đồng thời trên cả hai nền tảng.\n\n"
        "## Bảng giao việc tuần\n\n"
        "| Ưu tiên | Hạng mục việc cụ thể | Bộ phận đầu mối | Tên cá nhân | Hạn chốt đề xuất | Tiêu chí xong |\n"
        "| :---: | :--- | :--- | :---: | :---: | :--- |\n"
        "| P0 | Xuất log click/view theo giờ ngày Thứ 5 | BI / Tracking | `___` | Thứ Ba | Có bảng đối chiếu theo giờ |\n"
        "| P1 | Rà soát quy tắc slot ảnh/chữ Tin liên quan (ALG) | RecSys / Biên tập | `___` | Thứ Sáu | Hoàn tất đề xuất thử nghiệm |\n\n"
        "## Câu hỏi cần người trả lời\n"
        "- `[CẦN XÁC NHẬN]` Có sự kiện biên tập nổi bật nào vào ngày Thứ 5 không?\n"
    )
    out_dir = tmp_path / "memos_out"
    saved = mcp_server.save_memo(
        markdown=memo_md,
        site_id="thanhnien",
        run_id="thanhnien_20261102_20261115",
        export_docx=False,
        out_dir=str(out_dir),
        session_id=sid,
    )
    assert saved["status"] == "ok", saved
    assert saved["run_summary_path"] is not None
    assert Path(saved["run_summary_path"]).exists()

    # Also test fallback extraction on an older run without run_summary.json
    legacy_dir = out_dir / "thanhnien_20261019_20261101"
    legacy_dir.mkdir(parents=True)
    legacy_memo = legacy_dir / "memo.md"
    legacy_memo.write_text(
        "# Weekly Memo\n\n## Headline\nKỳ trước ổn định.\n",
        encoding="utf-8",
    )
    old_ts = 1762000000.0  # earlier timestamp than newly published run
    os.utime(legacy_memo, (old_ts, old_ts))

    recent_res = mcp_server.get_recent_memos(
        site_id="thanhnien",
        limit=2,
        out_dir=str(out_dir),
        session_id=sid,
    )
    assert recent_res["status"] == "ok"
    memos = recent_res["data"]["memos"]
    assert len(memos) == 2
    latest = memos[0]
    assert latest["run_id"] == "thanhnien_20261102_20261115"
    assert latest["source"] == "run_summary_json"
    assert "Mobile giảm 5.60%" in latest["headline"]
    assert len(latest["top_findings"]) == 2
    assert len(latest["action_items"]) == 2
    assert latest["action_items"][0]["priority"] == "P0"
    assert latest["action_items"][0]["owner"] == "BI / Tracking"
    assert latest["action_items"][1]["priority"] == "P1"
    assert len(latest["open_questions"]) == 1

    # Direct toolkit call also works
    direct_recent = get_recent_memos("thanhnien", limit=2, out_dir=out_dir)
    assert direct_recent.status == "ok"
    assert direct_recent.data["count"] == 2


# ---------------------------------------------------------------------------
# 5. Standard session ledger budget: <= 10 tool calls and tool_ledger.json < 400 KB
# ---------------------------------------------------------------------------


def test_phase2_standard_session_ledger_size_and_call_budget(tmp_path: Path):
    ledger = ToolLedger(session_id="phase2-budget")

    # 1. build_weekly_snapshot (1 call)
    snap = build_weekly_snapshot(
        "thanhnien",
        W1_FROM,
        W1_TO,
        W2_FROM,
        W2_TO,
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
        site_config_path=THANHNIEN_CFG_PATH,
    )
    assert snap.status == "ok"

    # 2. 3 targeted query_data calls (total 4 calls)
    q1 = query_data(
        "thanhnien",
        "SELECT date, device, clicks FROM box_daily WHERE box_id = 'foryou1' ORDER BY date, device",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    q2 = query_data(
        "thanhnien",
        "SELECT date, device, SUM(clicks) AS clicks FROM box_daily WHERE is_detail = true GROUP BY date, device ORDER BY date, device",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    q3 = query_data(
        "thanhnien",
        "SELECT box_id, device, SUM(clicks) / 14.0 AS cpd FROM box_daily WHERE box_id IN ('related_btv','related_alg') GROUP BY box_id, device",
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    for q in (q1, q2, q3):
        assert q.status == "ok"
        assert q.caveats == []

    # 3. 1 batch calc call (total 5 calls)
    fy1_exit = next(
        r["exit_view_pct"] for r in snap.data["appendix_tables"]["rows_mob"] if r["box_id"] == "foryou1"
    )
    c_batch = calc(
        expressions={
            "keep_reading_mob": f"round(100 - {fy1_exit:.2f}, 2)",
        },
        inputs=[snap.call_id],
        ledger=ledger,
    )
    assert c_batch.status == "ok"

    # 4. 3 plot_chart calls (total 8 calls <= 10!)
    ch1 = plot_chart(
        chart_type="line_trend",
        title="Dành cho bạn - top bật tăng đột biến trong ngày Thứ 5 trên hai nền tảng",
        site_id="thanhnien",
        source_call_id=q1.call_id,
        x_field="date",
        y_fields=["clicks"],
        series_field="device",
        split_date=W2_FROM,
        run_id="budget_run",
        out_dir=str(tmp_path),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    ch2 = plot_chart(
        chart_type="line_trend",
        title="Diễn biến tổng click Detail theo ngày giữa PC và Mobile",
        site_id="thanhnien",
        source_call_id=q2.call_id,
        x_field="date",
        y_fields=["clicks"],
        series_field="device",
        split_date=W2_FROM,
        run_id="budget_run",
        out_dir=str(tmp_path),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    ch3 = plot_chart(
        chart_type="grouped_bar",
        title="So sánh click trung bình ngày giữa Tin liên quan BTV và ALG",
        site_id="thanhnien",
        source_call_id=q3.call_id,
        x_field="box_id",
        y_fields=["cpd"],
        series_field="device",
        run_id="budget_run",
        out_dir=str(tmp_path),
        ledger=ledger,
        store_root=GOLDEN_STORE_ROOT,
    )
    for ch in (ch1, ch2, ch3):
        assert ch.status == "ok", ch.error
        assert ch.caveats == []

    # Verify <= 10 tool calls and tool_ledger.json < 400 KB
    assert len(ledger.entries) <= 10
    ledger_path = ledger.save(tmp_path / "tool_ledger.json")
    size_bytes = ledger_path.stat().st_size
    assert size_bytes < 400 * 1024, f"tool_ledger.json too large: {size_bytes / 1024:.1f} KB"


# ---------------------------------------------------------------------------
# 6. Step 2 (P0): Period metadata in run_summary.json & same-period filtering
# ---------------------------------------------------------------------------


def test_run_summary_period_storage_and_same_period_filtering(tmp_path: Path):
    sample_md = (
        "# Weekly Analyst Memo — Báo Thanh Niên\n\n"
        "## Headline\n"
        "- Mobile giảm 5.60%, PC tăng 3.77%.\n\n"
        "## Bảng giao việc tuần\n"
        "| Ưu tiên | Hạng mục việc cụ thể | Bộ phận đầu mối | Tên cá nhân | Hạn chốt đề xuất | Tiêu chí xong |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| P0 | Xuất log ngày 12/11 | BI / Tracking | - | Thứ Ba tuần này | Đối chiếu xong log |\n"
    )
    current_period = {
        "a_from": W1_FROM,
        "a_to": W1_TO,
        "b_from": W2_FROM,
        "b_to": W2_TO,
    }
    prior_period = {
        "a_from": "2026-10-26",
        "a_to": "2026-11-01",
        "b_from": "2026-11-02",
        "b_to": "2026-11-08",
    }

    # Backward compatibility: omitting period omits the key, and deadline doesn't match 'Hạng mục'
    no_period_summary = extract_run_summary(
        sample_md,
        site_id="thanhnien",
        run_id="legacy_run",
    )
    assert "period" not in no_period_summary
    assert no_period_summary["action_items"][0]["task"] == "Xuất log ngày 12/11"
    assert no_period_summary["action_items"][0]["deadline"] == "Thứ Ba tuần này"

    # Explicit period detection & legacy YYYYMMDD_YYYYMMDD fallback
    assert is_same_period_memo({"run_id": "any_name", "period": current_period}, current_period) is True
    assert is_same_period_memo(
        {"run_id": "thanhnien_memo_20261102_20261115_diff", "period": prior_period},
        current_period,
    ) is False
    assert is_same_period_memo(
        {"run_id": "thanhnien_memo_20261102_20261115_final"},
        current_period,
    ) is True
    assert is_same_period_memo(
        {"run_id": "thanhnien_memo_20261026_20261108"},
        current_period,
    ) is False

    # Seed 4 runs: current run_id, explicit same-period run, legacy same-period run, and real prior-period run
    out_dir = tmp_path / "out"
    write_run_summary(
        sample_md,
        out_dir / "thanhnien_w2_api" / "audit" / "run_summary.json",
        site_id="thanhnien",
        run_id="thanhnien_w2_api",
        published_at="2026-11-16T04:00:00+00:00",
        period=current_period,
    )
    write_run_summary(
        sample_md,
        out_dir / "thanhnien_w2_api_prev" / "audit" / "run_summary.json",
        site_id="thanhnien",
        run_id="thanhnien_w2_api_prev",
        published_at="2026-11-16T03:00:00+00:00",
        period=current_period,
    )
    write_run_summary(
        sample_md,
        out_dir / "thanhnien_memo_20261102_20261115_final" / "audit" / "run_summary.json",
        site_id="thanhnien",
        run_id="thanhnien_memo_20261102_20261115_final",
        published_at="2026-11-16T02:00:00+00:00",
    )
    write_run_summary(
        sample_md,
        out_dir / "thanhnien_memo_20261026_20261108" / "audit" / "run_summary.json",
        site_id="thanhnien",
        run_id="thanhnien_memo_20261026_20261108",
        published_at="2026-11-09T02:00:00+00:00",
        period=prior_period,
    )

    # 1) exclude_same_period=False annotates is_same_period & excludes current run_id
    res_tag = get_recent_memos(
        "thanhnien",
        limit=5,
        out_dir=out_dir,
        exclude_run_id="thanhnien_w2_api",
        current_period=current_period,
        exclude_same_period=False,
    )
    tagged = {m["run_id"]: m for m in res_tag.data["memos"]}
    assert "thanhnien_w2_api" not in tagged
    assert tagged["thanhnien_w2_api_prev"]["is_same_period"] is True
    assert tagged["thanhnien_w2_api_prev"]["same_period_previous_run"] is True
    assert tagged["thanhnien_memo_20261102_20261115_final"]["is_same_period"] is True
    assert tagged["thanhnien_memo_20261102_20261115_final"]["same_period_previous_run"] is True
    assert tagged["thanhnien_memo_20261026_20261108"]["is_same_period"] is False
    assert "same_period_previous_run" not in tagged["thanhnien_memo_20261026_20261108"]

    # 2) exclude_same_period=True filters out both explicit & legacy same-period runs before limit=2
    res_filtered = get_recent_memos(
        "thanhnien",
        limit=2,
        out_dir=out_dir,
        exclude_run_id="thanhnien_w2_api",
        current_period=current_period,
        exclude_same_period=True,
    )
    filtered_ids = [m["run_id"] for m in res_filtered.data["memos"]]
    assert filtered_ids == ["thanhnien_memo_20261026_20261108"]
    assert res_filtered.data["memos"][0]["is_same_period"] is False

    # 3) save_memo infers period automatically from ToolLedger and persists it in run_summary.json
    sid = "phase2-period-infer"
    mcp_server.get_schema(site_id="thanhnien", reset_ledger=True, session_id=sid)
    snap = mcp_server.build_weekly_snapshot(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        session_id=sid,
    )
    assert snap["status"] == "ok"
    saved = mcp_server.save_memo(
        markdown=(
            "# Weekly Analyst Memo — Báo Thanh Niên\n\n"
            "## Headline\n"
            "- `[SỐ LIỆU]` Mobile giảm 5.60% và PC tăng 3.77%.\n\n"
            "## Phụ lục\n"
            "- User View/Click là user-box-days, không phải người dùng độc nhất.\n"
        ),
        site_id="thanhnien",
        run_id="mcp_period_infer_run",
        export_docx=False,
        out_dir=str(out_dir),
        session_id=sid,
    )
    assert saved["status"] == "ok", saved
    saved_summary = json.loads(Path(saved["run_summary_path"]).read_text(encoding="utf-8"))
    assert saved_summary.get("period") == current_period
