"""Phase 3 acceptance tests: Level-4 Bounded Agent Runtime (AnalystAgentRunner) with MockLLMClient."""

from __future__ import annotations

import json
from pathlib import Path

from docx import Document

from report_agent.agent import (
    AnalystAgentRunner,
    LLMResponse,
    MockLLMClient,
    ToolCallRequest,
    main as runner_cli_main,
    redact_secrets,
)

ROOT = Path(__file__).resolve().parents[1]
GOLDEN_STORE_ROOT = ROOT / "data" / "store"
W1_FROM, W1_TO = "2026-11-02", "2026-11-08"
W2_FROM, W2_TO = "2026-11-09", "2026-11-15"


def _all_anomalies_from_messages(messages: list[dict]) -> list[str]:
    for m in messages:
        if m.get("role") == "user":
            txt = str(m.get("content") or "")
            idx = txt.find("{")
            if idx != -1:
                try:
                    payload = json.loads(txt[idx:])
                    return [a["anomaly_id"] for a in payload.get("anomalies_queue", [])]
                except Exception:
                    pass
    return []


def _make_clean_memo_template(
    chart_embeds: list[str],
    keep_reading_pct: str | None = "61.38%",
) -> str:
    embeds_block = "\n\n".join(chart_embeds)
    finding_detail = (
        f"Dành cho bạn - top giữ mạch đọc đạt {keep_reading_pct}."
        if keep_reading_pct is not None
        else "Dành cho bạn - top ghi nhận chênh lệch rõ giữa PC và Mobile."
    )
    return (
        "# Weekly Analyst Memo — Báo Thanh Niên\n\n"
        "## Headline\n"
        "- `[SỐ LIỆU]` Tổng click Mobile giảm 5.60% trong khi PC tăng 3.77%.\n"
        "- `[ƯU TIÊN HÀNH ĐỘNG]` Xuất log click/view theo giờ ngày Thứ 5 trong sáng Thứ Ba.\n\n"
        "## Mốc neo tổng quan 60 giây\n\n"
        "{{BASELINE_SCORECARD_TABLE}}\n\n"
        "### Phát hiện 1: Mobile giảm 5.60% trên cả nhóm thuật toán lẫn biên tập\n"
        "- `[SỐ LIỆU]` Cả nhóm thuật toán và biên tập tay trên Mobile đều giảm cùng chiều; "
        f"{finding_detail}\n"
        "- `[GIẢ THUYẾT]` **Giả thuyết:** Biến động chịu tác động chung từ lưu lượng nền. "
        "**Kiểm chứng:** Đối chiếu lịch biên tập và log theo giờ.\n\n"
        f"{embeds_block}\n\n"
        "## Bảng giao việc tuần\n\n"
        "| Ưu tiên | Hạng mục việc cụ thể | Bộ phận đầu mối | Tên cá nhân | Hạn chốt đề xuất | Tiêu chí xong |\n"
        "| :---: | :--- | :--- | :---: | :---: | :--- |\n"
        "| P0 | Xuất log click/view theo giờ ngày Thứ 5 | BI / Tracking | `___` | Thứ Ba | Có bảng đối chiếu theo giờ |\n"
        "| P1 | Rà soát quy tắc slot ảnh/chữ cụm Tin liên quan (ALG) | RecSys / Biên tập | `___` | Thứ Sáu | Hoàn tất đề xuất thử nghiệm |\n\n"
        "## Đã kiểm tra nhưng không đáng lo\n"
        "- Các box lưu lượng nền nhỏ ở mức `n/m` chưa đủ ngưỡng tính biến động tuần.\n\n"
        "## Câu hỏi cần người trả lời\n"
        "- `[CẦN XÁC NHẬN]` Ban Biên tập có sự kiện tin nóng đặc biệt nào vào ngày Thứ 5 không?\n\n"
        "## Phụ lục\n\n"
        "pp = điểm phần trăm; n/m = chưa đủ ngưỡng tính biến động tuần (< 50 click/ngày); ngưỡng tham chiếu: CTR ≥ 2.00%, CTP ≥ 10.00%. "
        "User View/Click cấp box là user-box-days, không phải người dùng độc nhất.\n\n"
        "{{APPENDIX_TABLES}}\n"
    )


# ---------------------------------------------------------------------------
# 1. Happy Path E2E (< 10 tool calls)
# ---------------------------------------------------------------------------


def test_phase3_happy_path_e2e_under_10_tool_calls(tmp_path: Path):
    captured_embeds: list[str] = []

    def _turn_charts(messages, tools, system_prompt):
        # Extract call_ids of the 2 query_data calls from tool observations
        q_cids = []
        for m in messages:
            if m.get("role") == "tool" and m.get("name") == "query_data":
                q_cids.append(json.loads(m["content"])["call_id"])
        return LLMResponse(
            content="Tạo 3 biểu đồ takeaway và chốt điều tra.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_ch1",
                    name="plot_chart",
                    arguments={
                        "chart_type": "line_trend",
                        "title": "Dành cho bạn - top bật tăng đột biến vào ngày Thứ 5 trên hai nền tảng",
                        "source_call_id": q_cids[0],
                        "x_field": "date",
                        "y_fields": ["clicks"],
                        "series_field": "device",
                        "split_date": W2_FROM,
                    },
                ),
                ToolCallRequest(
                    id="tc_ch2",
                    name="plot_chart",
                    arguments={
                        "chart_type": "line_trend",
                        "title": "Diễn biến tổng click Detail theo ngày giữa PC và Mobile",
                        "source_call_id": q_cids[1],
                        "x_field": "date",
                        "y_fields": ["clicks"],
                        "series_field": "device",
                        "split_date": W2_FROM,
                    },
                ),
                ToolCallRequest(
                    id="tc_ch3",
                    name="plot_chart",
                    arguments={
                        "chart_type": "grouped_bar",
                        "title": "So sánh click theo ngày trên nhóm Tin liên quan PC và Mobile",
                        "sql": (
                            "SELECT box_id, device, SUM(clicks) / 14.0 AS cpd "
                            "FROM box_daily WHERE box_id IN ('related_btv', 'related_alg') "
                            "GROUP BY box_id, device"
                        ),
                        "x_field": "box_id",
                        "y_fields": ["cpd"],
                        "series_field": "device",
                    },
                ),
            ],
            prompt_tokens=600,
            completion_tokens=180,
        )

    def _turn_finish(messages, tools, system_prompt):
        for m in messages:
            if m.get("role") == "tool" and m.get("name") == "plot_chart":
                obs = json.loads(m["content"])
                assert obs["status"] == "ok", obs
                captured_embeds.append(obs["data"]["markdown_embed"])
        all_aids = _all_anomalies_from_messages(messages)
        return LLMResponse(
            content="Đã đủ bằng chứng và 3 biểu đồ.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_fin",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Xác minh đột biến Thứ 5 (12/11) trên PC & Mobile và phân kỳ PC +3.77% vs Mobile -5.60%.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "verified", "evidence_call_ids": ["c-0001", "c-0002"]}
                            for aid in all_aids
                        ],
                        "hypotheses": [
                            {
                                "hypothesis_id": "h1",
                                "statement": "Mobile giảm đồng thời ở cả ALG và BTV do lưu lượng nền giảm.",
                                "supporting_call_ids": ["c-0001", "c-0003"],
                                "verdict": "supported",
                            }
                        ],
                    },
                )
            ],
            prompt_tokens=500,
            completion_tokens=120,
        )

    def _turn_synthesize(messages, tools, system_prompt):
        return LLMResponse(
            content=_make_clean_memo_template(captured_embeds),
            prompt_tokens=800,
            completion_tokens=400,
        )

    mock_llm = MockLLMClient(
        [
            # Turn 1: 2 query_data + 1 batch calc
            LLMResponse(
                content="Truy vấn chuỗi ngày và tính tỷ lệ giữ mạch đọc.",
                tool_calls=[
                    ToolCallRequest(
                        id="tc_q1",
                        name="query_data",
                        arguments={
                            "sql": "SELECT date, device, clicks FROM box_daily WHERE box_id = 'foryou1' ORDER BY date, device"
                        },
                    ),
                    ToolCallRequest(
                        id="tc_q2",
                        name="query_data",
                        arguments={
                            "sql": "SELECT date, device, SUM(clicks) AS clicks FROM box_daily WHERE is_detail = true GROUP BY date, device ORDER BY date, device"
                        },
                    ),
                    ToolCallRequest(
                        id="tc_calc",
                        name="calc",
                        arguments={
                            "expressions": {"keep_reading_mob": "round(100 - 38.62, 2)"},
                            "inputs": ["c-0001"],
                        },
                    ),
                ],
                prompt_tokens=700,
                completion_tokens=150,
            ),
            # Turn 2: 3 plot_chart
            _turn_charts,
            # Turn 3: finish_investigation
            _turn_finish,
            # Turn 4 (Pha 3): synthesize memo using placeholders
            _turn_synthesize,
        ]
    )

    runner = AnalystAgentRunner(mock_llm, store_root=GOLDEN_STORE_ROOT)
    outcome = runner.run(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id="phase3_happy_run",
        out_dir=tmp_path,
    )

    assert outcome.status == "published", outcome
    assert outcome.exit_code == 0
    assert outcome.memo_md_path and Path(outcome.memo_md_path).exists()
    assert outcome.memo_docx_path and Path(outcome.memo_docx_path).exists()
    assert outcome.run_summary_path and Path(outcome.run_summary_path).exists()
    assert outcome.agent_trace_path and Path(outcome.agent_trace_path).exists()
    assert outcome.tool_ledger_path and Path(outcome.tool_ledger_path).exists()

    # Check < 10 tool calls recorded in ToolLedger
    # (1 snapshot + 2 query + 1 batch calc + 2 chart(source_call_id) + 1 chart(sql -> query+plot) = 8 < 10)
    ledger_json = json.loads(Path(outcome.tool_ledger_path).read_text(encoding="utf-8"))
    assert ledger_json["entry_count"] < 10
    assert ledger_json["entry_count"] == 8

    # Check placeholders were spliced with real Scorecard & Appendix tables
    memo_txt = Path(outcome.memo_md_path).read_text(encoding="utf-8")
    assert "{{BASELINE_SCORECARD_TABLE}}" not in memo_txt
    assert "{{APPENDIX_TABLES}}" not in memo_txt
    assert "Tổng toàn Detail" in memo_txt
    assert "Mobile Web" in memo_txt

    # Check 3 chart PNGs copied and embedded in memo.docx
    charts_dir = tmp_path / "phase3_happy_run" / "charts"
    assert len(list(charts_dir.glob("*.png"))) == 3
    doc = Document(outcome.memo_docx_path)
    assert len(doc.inline_shapes) == 3

    # Check agent_trace.json state & token accounting
    trace_json = json.loads(Path(outcome.agent_trace_path).read_text(encoding="utf-8"))
    assert trace_json["phase"] == "published"
    assert trace_json["revision_count"] == 0
    assert trace_json["token_usage"]["total_tokens"] == 3450


# ---------------------------------------------------------------------------
# 2. Self-Repair SQL & Plot Zero-Math Loop
# ---------------------------------------------------------------------------


def test_phase3_self_repair_sql_and_plot_zero_math(tmp_path: Path):
    def _turn2_fix_sql(messages, tools, system_prompt):
        last_tool = json.loads(messages[-1]["content"])
        assert last_tool["status"] == "error"
        assert "DuckDB" in last_tool["error"]
        return LLMResponse(
            content="Sửa lại tên cột SQL thành clicks.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_sql_ok",
                    name="query_data",
                    arguments={
                        "sql": (
                            "SELECT box_id, SUM(clicks) / SUM(views) * 100.0 AS ctr_pct "
                            "FROM box_daily WHERE device = 'pc' AND box_id IN ('related_btv', 'related_alg') "
                            "GROUP BY box_id ORDER BY box_id"
                        )
                    },
                )
            ],
            prompt_tokens=200,
            completion_tokens=60,
        )

    def _turn3_plot_uncomputed_ratio(messages, tools, system_prompt):
        q_obs = json.loads(messages[-1]["content"])
        assert q_obs["status"] == "ok"
        return LLMResponse(
            content="Vẽ biểu đồ với tỷ số chưa gọi calc (5.79x -> bị chặn Zero LLM Math).",
            tool_calls=[
                ToolCallRequest(
                    id="tc_plot_bad",
                    name="plot_chart",
                    arguments={
                        "chart_type": "horizontal_bar",
                        "title": "Trên PC, Tin liên quan BTV cao gấp 9.99x so với ALG",
                        "source_call_id": q_obs["call_id"],
                        "x_field": "box_id",
                        "y_fields": ["ctr_pct"],
                    },
                )
            ],
            prompt_tokens=200,
            completion_tokens=60,
        )

    def _turn4_calc_ratio(messages, tools, system_prompt):
        p_obs = json.loads(messages[-1]["content"])
        assert p_obs["status"] == "error"
        assert "Zero LLM Math" in p_obs["error"]
        # Grab query_data call_id and rows to compute exact derived ratio
        q_obs = next(
            json.loads(m["content"])
            for m in messages
            if m.get("role") == "tool" and m.get("name") == "query_data" and json.loads(m["content"])["status"] == "ok"
        )
        rows = {r["box_id"]: r["ctr_pct"] for r in q_obs["data"]["rows"]}
        return LLMResponse(
            content="Gọi calc để tính tỷ số CTR thực tế rồi vẽ lại biểu đồ.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_calc_ratio",
                    name="calc",
                    arguments={
                        "expression": f"round({rows['related_btv']} / {rows['related_alg']}, 2)",
                        "inputs": [q_obs["call_id"]],
                    },
                )
            ],
            prompt_tokens=200,
            completion_tokens=60,
        )

    def _turn5_retry_plot_and_finish(messages, tools, system_prompt):
        c_obs = json.loads(messages[-1]["content"])
        assert c_obs["status"] == "ok"
        assert c_obs["data"]["origin"] == "derived_from_ledger"
        ratio_val = c_obs["data"]["result"]
        q_obs = next(
            json.loads(m["content"])
            for m in messages
            if m.get("role") == "tool" and m.get("name") == "query_data" and json.loads(m["content"])["status"] == "ok"
        )
        all_aids = _all_anomalies_from_messages(messages)
        return LLMResponse(
            content="Vẽ lại biểu đồ với tỷ số đã tính trong ToolLedger và chốt điều tra.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_plot_ok",
                    name="plot_chart",
                    arguments={
                        "chart_type": "horizontal_bar",
                        "title": f"Trên PC, Tin liên quan BTV đạt CTR cao gấp {ratio_val:.2f}x so với ALG",
                        "source_call_id": q_obs["call_id"],
                        "x_field": "box_id",
                        "y_fields": ["ctr_pct"],
                    },
                ),
                ToolCallRequest(
                    id="tc_fin",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Đã sửa SQL và tính tỷ số CTR BTV/ALG qua calc.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "verified", "evidence_call_ids": ["c-0001"]}
                            for aid in all_aids
                        ],
                    },
                ),
            ],
            prompt_tokens=250,
            completion_tokens=80,
        )

    mock_llm = MockLLMClient(
        [
            # Turn 1: broken SQL
            LLMResponse(
                content="Chạy SQL sai tên cột.",
                tool_calls=[
                    ToolCallRequest(
                        id="tc_sql_bad",
                        name="query_data",
                        arguments={"sql": "SELECT non_existent_col FROM box_daily"},
                    )
                ],
                prompt_tokens=200,
                completion_tokens=40,
            ),
            _turn2_fix_sql,
            _turn3_plot_uncomputed_ratio,
            _turn4_calc_ratio,
            _turn5_retry_plot_and_finish,
            # Synthesis turn
            LLMResponse(
                content=_make_clean_memo_template([], keep_reading_pct=None),
                prompt_tokens=300,
                completion_tokens=150,
            ),
        ]
    )

    runner = AnalystAgentRunner(mock_llm, store_root=GOLDEN_STORE_ROOT)
    outcome = runner.run(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id="phase3_self_repair",
        out_dir=tmp_path,
        export_docx=False,
    )

    assert outcome.status == "published", outcome
    assert outcome.exit_code == 0
    assert outcome.state is not None
    # Verify both error recoveries were traced
    error_traces = [t for t in outcome.state.traces if t.status == "error"]
    assert {t.tool_name for t in error_traces} == {"query_data", "plot_chart"}
    assert len(outcome.state.charts_created) == 1


# ---------------------------------------------------------------------------
# 3. Hard-Gate Revision Recovery (Draft 1 fails -> Draft 2 fixes & publishes)
# ---------------------------------------------------------------------------


def test_phase3_hard_gate_revision_recovery(tmp_path: Path):
    def _revision_turn(messages, tools, system_prompt):
        feedback = json.loads(messages[-1]["content"])
        assert feedback["status"] == "needs_revision"
        assert any(u["token"] == "88.88%" for u in feedback["unmatched_numbers"])
        assert any(w["rule"] == "raw_box_id" for w in feedback["style_warnings"])
        return LLMResponse(
            content=_make_clean_memo_template([], keep_reading_pct=None),
            prompt_tokens=400,
            completion_tokens=200,
        )

    def _finish_all(messages, tools, system_prompt):
        all_aids = _all_anomalies_from_messages(messages)
        return LLMResponse(
            content="Chốt điều tra.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_fin",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Mobile giảm 5.60%, PC tăng 3.77%.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "verified", "evidence_call_ids": ["c-0001"]}
                            for aid in all_aids
                        ],
                    },
                )
            ],
            prompt_tokens=200,
            completion_tokens=60,
        )

    mock_llm = MockLLMClient(
        [
            # Phase 2: finish immediately with resolved critical anomalies
            _finish_all,
            # Phase 3 Draft 1: contains fabricated number 88.88% AND raw box_id foryou2
            LLMResponse(
                content=(
                    "# Weekly Analyst Memo\n\n"
                    "## Headline\n"
                    "- Box foryou2 tăng ảo 88.88%.\n"
                ),
                prompt_tokens=300,
                completion_tokens=80,
            ),
            # Phase 3 Revision 2: fixes both issues
            _revision_turn,
        ]
    )

    runner = AnalystAgentRunner(mock_llm, store_root=GOLDEN_STORE_ROOT)
    outcome = runner.run(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id="phase3_revision_recovery",
        out_dir=tmp_path,
        export_docx=True,
    )

    assert outcome.status == "published"
    assert outcome.exit_code == 0
    assert outcome.state is not None
    assert outcome.state.revision_count == 1
    assert len(outcome.draft_paths) == 1
    assert Path(outcome.draft_paths[0]).name == "draft_v1.md"
    assert Path(outcome.draft_paths[0]).exists()
    assert outcome.memo_docx_path and Path(outcome.memo_docx_path).exists()


# ---------------------------------------------------------------------------
# 4. Escalation Safety (needs_human_review after max_revisions=2, ZERO memo.docx)
# ---------------------------------------------------------------------------


def test_phase3_escalation_safety_needs_human_review_and_cli(tmp_path: Path):
    fabricated_draft = LLMResponse(
        content="# Weekly Analyst Memo\n\n- Click tăng bịa 99.99%.\n",
        prompt_tokens=200,
        completion_tokens=50,
    )
    def _finish_dismiss_all(messages, tools, system_prompt):
        all_aids = _all_anomalies_from_messages(messages)
        return LLMResponse(
            content="Chốt điều tra.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_fin",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Kết thúc điều tra.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "dismissed", "notes": "test"}
                            for aid in all_aids
                        ],
                    },
                )
            ],
            prompt_tokens=150,
            completion_tokens=50,
        )

    mock_llm = MockLLMClient(
        [
            _finish_dismiss_all,
            # 3 consecutive failing drafts (initial + 2 revisions)
            fabricated_draft,
            fabricated_draft,
            fabricated_draft,
        ]
    )

    runner = AnalystAgentRunner(mock_llm, store_root=GOLDEN_STORE_ROOT)
    outcome = runner.run(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id="phase3_escalation_run",
        out_dir=tmp_path,
        max_revisions=2,
        export_docx=True,
    )

    assert outcome.status == "needs_human_review"
    assert outcome.exit_code == 2
    assert outcome.memo_md_path is None
    assert outcome.memo_docx_path is None
    assert outcome.state is not None
    assert outcome.state.phase == "needs_human_review"
    assert outcome.state.revision_count == 2
    assert len(outcome.draft_paths) == 3

    run_dir = tmp_path / "phase3_escalation_run"
    assert (run_dir / "audit" / "draft_v1.md").exists()
    assert (run_dir / "audit" / "draft_v2.md").exists()
    assert (run_dir / "audit" / "draft_v3.md").exists()
    assert (run_dir / "audit" / "agent_trace.json").exists()
    assert not (run_dir / "memo.md").exists()
    assert not (run_dir / "memo.docx").exists()

    # Verify CLI main() returns exit code 2 for needs_human_review and redacts secrets
    cli_mock = MockLLMClient(
        [
            _finish_dismiss_all,
            fabricated_draft,
            fabricated_draft,
            fabricated_draft,
        ]
    )
    rc = runner_cli_main(
        [
            "--site",
            "thanhnien",
            "--a-from",
            W1_FROM,
            "--a-to",
            W1_TO,
            "--b-from",
            W2_FROM,
            "--b-to",
            W2_TO,
            "--run-id",
            "phase3_cli_escalate",
            "--out-dir",
            str(tmp_path),
            "--max-revisions",
            "2",
            "--min-charts",
            "0",
        ],
        llm_client=cli_mock,
    )
    assert rc == 2

    # Secret redaction sanity check
    leaked = "Error with AIzaSyDummySecretKey1234567890 and sk-proj-secret123456789012345"
    redacted = redact_secrets(leaked)
    assert "AIzaSy" not in redacted
    assert "sk-proj-" not in redacted
    assert "[REDACTED_API_KEY]" in redacted


def test_phase3_pending_anomaly_reminder_and_max_turns_cap(tmp_path: Path):
    # Part A: Calling finish_investigation with unresolved critical anomalies triggers 1-time reminder
    def _after_reminder(messages, tools, system_prompt):
        obs = json.loads(messages[-1]["content"])
        assert obs["status"] == "pending_anomalies"
        assert obs["pending_anomaly_ids"]
        return LLMResponse(
            content="Xác nhận xong các bất thường còn lại.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_fin_2",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Đã xác nhận lại đầy đủ.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "dismissed", "notes": "đã rà soát"}
                            for aid in obs["pending_anomaly_ids"]
                        ],
                    },
                )
            ],
        )

    mock_remind = MockLLMClient(
        [
            LLMResponse(
                content="Thử chốt sớm.",
                tool_calls=[
                    ToolCallRequest(
                        id="tc_fin_1",
                        name="finish_investigation",
                        arguments={"summary_findings": "Chốt sớm"},
                    )
                ],
            ),
            _after_reminder,
            LLMResponse(content=_make_clean_memo_template([], keep_reading_pct=None)),
        ]
    )
    runner = AnalystAgentRunner(mock_remind, store_root=GOLDEN_STORE_ROOT)
    out_rem = runner.run(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id="phase3_reminder_run",
        out_dir=tmp_path,
        max_turns=6,
        export_docx=False,
    )
    assert out_rem.status == "published"
    assert out_rem.state is not None
    assert out_rem.state.turn_count == 2  # Turn 1 reminded, Turn 2 finished

    # Part B: Loop stops cleanly at max_turns=2 and proceeds to Phase 3 (never hangs)
    loop_query = LLMResponse(
        content="Truy vấn thêm.",
        tool_calls=[
            ToolCallRequest(
                id="tc_loop",
                name="query_data",
                arguments={"sql": "SELECT COUNT(*) AS n FROM box_daily"},
            )
        ],
    )
    mock_cap = MockLLMClient(
        [
            loop_query,
            loop_query,
            # Directly moves to Phase 3 after max_turns=2
            LLMResponse(content=_make_clean_memo_template([], keep_reading_pct=None)),
        ]
    )
    runner_cap = AnalystAgentRunner(mock_cap, store_root=GOLDEN_STORE_ROOT)
    out_cap = runner_cap.run(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id="phase3_max_turns_run",
        out_dir=tmp_path,
        max_turns=2,
        export_docx=False,
    )
    assert out_cap.status == "published"
    assert out_cap.state is not None
    assert out_cap.state.turn_count == 2


# ---------------------------------------------------------------------------
# 5. Step 2 (P0): Runtime Loop Resilience & Phase 3 Cross-week Memory
# ---------------------------------------------------------------------------


def _extract_json_payload_from_user_message(content: str) -> dict:
    marker = "\n\n{"
    idx = content.find(marker)
    if idx != -1:
        return json.loads(content[idx + 2 :])
    idx = content.find("{")
    assert idx != -1, f"Không tìm thấy JSON payload trong message: {content[:200]}"
    return json.loads(content[idx:])


def test_malformed_tool_json_recovers_in_loop(tmp_path: Path):
    def _phase2_turn2_recover(messages, tools, system_prompt):
        obs = json.loads(messages[-1]["content"])
        assert messages[-1]["role"] == "tool"
        assert obs["status"] == "error"
        assert "Tham số JSON của tool 'query_data' không hợp lệ" in obs["error"]
        assert "Expecting ',' delimiter" in obs["error"]

        all_aids = _all_anomalies_from_messages(messages)
        return LLMResponse(
            content="Gọi lại query_data với JSON hợp lệ và chốt điều tra.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_q_fixed",
                    name="query_data",
                    arguments={
                        "sql": "SELECT date, device, clicks FROM box_daily ORDER BY date LIMIT 10"
                    },
                ),
                ToolCallRequest(
                    id="tc_fin",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Đã sửa JSON lỗi và xác minh dữ liệu.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "verified", "evidence_call_ids": ["c-0001"]}
                            for aid in all_aids
                        ],
                    },
                ),
            ],
            prompt_tokens=200,
            completion_tokens=70,
        )

    def _phase3_turn2_recover(messages, tools, system_prompt):
        obs = json.loads(messages[-1]["content"])
        assert messages[-1]["role"] == "tool"
        assert obs["status"] == "error"
        assert "Tham số JSON của tool 'calc' không hợp lệ" in obs["error"]
        assert "Unterminated string" in obs["error"]
        return LLMResponse(
            content=_make_clean_memo_template([], keep_reading_pct="61.38%").replace(
                "Dành cho bạn - top giữ mạch đọc đạt 61.38%",
                "Dành cho bạn - top có biến động theo ngày rõ rệt",
            ),
            prompt_tokens=250,
            completion_tokens=150,
        )

    mock_llm = MockLLMClient(
        [
            # Phase 2 Turn 1: malformed tool JSON arguments
            LLMResponse(
                content="Gọi query_data nhưng JSON bị hỏng.",
                tool_calls=[
                    ToolCallRequest(
                        id="tc_bad_json",
                        name="query_data",
                        arguments={},
                        raw_arguments_error="Malformed tool JSON arguments: Expecting ',' delimiter",
                    )
                ],
                prompt_tokens=180,
                completion_tokens=40,
            ),
            _phase2_turn2_recover,
            # Phase 3 Turn 1: malformed calc JSON arguments
            LLMResponse(
                content="Gọi calc với JSON lỗi ở Pha 3.",
                tool_calls=[
                    ToolCallRequest(
                        id="tc_p3_bad_json",
                        name="calc",
                        arguments={},
                        raw_arguments_error="Malformed tool JSON arguments: Unterminated string",
                    )
                ],
                prompt_tokens=200,
                completion_tokens=40,
            ),
            _phase3_turn2_recover,
        ]
    )

    runner = AnalystAgentRunner(mock_llm, store_root=GOLDEN_STORE_ROOT)
    outcome = runner.run(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id="step2_malformed_json",
        out_dir=tmp_path,
        export_docx=False,
    )

    assert outcome.status == "published", outcome
    assert outcome.exit_code == 0
    assert outcome.state is not None
    err_traces = [t for t in outcome.state.traces if t.status == "error"]
    assert {(t.phase, t.tool_name) for t in err_traces} == {
        ("investigate", "query_data"),
        ("synthesize", "calc"),
    }


def test_bad_tool_arg_type_does_not_crash_runner(tmp_path: Path):
    def _phase2_turn2_fix_types(messages, tools, system_prompt):
        # Expect 2 error tool observations from Turn 1 (query_data limit="abc", calc expressions="not_a_dict")
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        assert len(tool_msgs) == 2
        obs_q = json.loads(tool_msgs[0]["content"])
        obs_c = json.loads(tool_msgs[1]["content"])
        assert obs_q["status"] == "error"
        assert "abc" in obs_q["error"] or "int" in obs_q["error"]
        assert obs_c["status"] == "error"
        assert "expressions" in obs_c["error"]

        all_aids = _all_anomalies_from_messages(messages)
        return LLMResponse(
            content="Sửa limit thành 50 và chốt điều tra.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_q_fixed",
                    name="query_data",
                    arguments={
                        "sql": "SELECT date, device, clicks FROM box_daily ORDER BY date",
                        "limit": 50,
                    },
                ),
                ToolCallRequest(
                    id="tc_fin",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Đã sửa kiểu tham số limit=50 và hoàn tất điều tra.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "verified", "evidence_call_ids": ["c-0001"]}
                            for aid in all_aids
                        ],
                    },
                ),
            ],
            prompt_tokens=200,
            completion_tokens=70,
        )

    def _phase3_turn2_after_bad_calc(messages, tools, system_prompt):
        obs = json.loads(messages[-1]["content"])
        assert messages[-1]["role"] == "tool"
        assert obs["status"] == "error"
        assert "expressions" in obs["error"]
        return LLMResponse(
            content=_make_clean_memo_template([], keep_reading_pct=None),
            prompt_tokens=250,
            completion_tokens=150,
        )

    mock_llm = MockLLMClient(
        [
            # Phase 2 Turn 1: bad arg types (limit="abc", expressions="not_a_dict")
            LLMResponse(
                content="Thử gọi tool với sai kiểu tham số.",
                tool_calls=[
                    ToolCallRequest(
                        id="tc_q_bad_limit",
                        name="query_data",
                        arguments={
                            "sql": "SELECT date, device, clicks FROM box_daily ORDER BY date",
                            "limit": "abc",
                        },
                    ),
                    ToolCallRequest(
                        id="tc_c_bad_exprs",
                        name="calc",
                        arguments={
                            "expressions": "not_a_dict",
                            "inputs": ["c-0001"],
                        },
                    ),
                ],
                prompt_tokens=180,
                completion_tokens=60,
            ),
            _phase2_turn2_fix_types,
            # Phase 3 Turn 1: bad calc arg type in synthesis phase
            LLMResponse(
                content="Gọi calc sai kiểu expressions ở Pha 3.",
                tool_calls=[
                    ToolCallRequest(
                        id="tc_p3_bad_calc",
                        name="calc",
                        arguments={
                            "expressions": ["1 + 1"],
                            "inputs": ["c-0001"],
                        },
                    )
                ],
                prompt_tokens=180,
                completion_tokens=50,
            ),
            _phase3_turn2_after_bad_calc,
        ]
    )

    runner = AnalystAgentRunner(mock_llm, store_root=GOLDEN_STORE_ROOT)
    outcome = runner.run(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id="step2_bad_arg_types",
        out_dir=tmp_path,
        export_docx=False,
    )

    assert outcome.status == "published", outcome
    assert outcome.exit_code == 0
    assert outcome.state is not None
    err_traces = [t for t in outcome.state.traces if t.status == "error"]
    assert {(t.phase, t.tool_name) for t in err_traces} == {
        ("investigate", "query_data"),
        ("investigate", "calc"),
        ("synthesize", "calc"),
    }


def test_phase2_empty_text_triggers_reminder(tmp_path: Path):
    def _phase2_turn2_after_reminder(messages, tools, system_prompt):
        assert messages[-1]["role"] == "user"
        reminder_txt = str(messages[-1]["content"])
        assert "finish_investigation" in reminder_txt
        assert "rỗng" in reminder_txt or "bất thường trọng yếu" in reminder_txt

        all_aids = _all_anomalies_from_messages(messages)
        return LLMResponse(
            content="Đã nhận nhắc nhở, chốt điều tra đầy đủ.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_fin",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Đã hoàn tất điều tra sau khi nhận reminder.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "verified", "evidence_call_ids": ["c-0001"]}
                            for aid in all_aids
                        ],
                    },
                )
            ],
            prompt_tokens=200,
            completion_tokens=60,
        )

    mock_llm = MockLLMClient(
        [
            # Phase 2 Turn 1: empty text and no tool calls while critical anomalies are pending
            LLMResponse(content="", tool_calls=[], prompt_tokens=150, completion_tokens=5),
            _phase2_turn2_after_reminder,
            # Phase 3: synthesize clean memo
            LLMResponse(
                content=_make_clean_memo_template([], keep_reading_pct=None),
                prompt_tokens=250,
                completion_tokens=150,
            ),
        ]
    )

    runner = AnalystAgentRunner(mock_llm, store_root=GOLDEN_STORE_ROOT)
    outcome = runner.run(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id="step2_empty_text_reminder",
        out_dir=tmp_path,
        max_turns=6,
        export_docx=False,
    )

    assert outcome.status == "published", outcome
    assert outcome.exit_code == 0
    assert outcome.state is not None
    assert outcome.state.turn_count == 2
    assert any(
        t.phase == "investigate" and t.turn_index == 1 and t.status == "needs_confirmation"
        for t in outcome.state.traces
    )


def test_cross_week_memory_reaches_phase3_synthesis(tmp_path: Path):
    def _finish_all(messages, tools, system_prompt):
        all_aids = _all_anomalies_from_messages(messages)
        return LLMResponse(
            content="Chốt điều tra.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_fin",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Mobile giảm 5.60%, PC tăng 3.77%.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "verified", "evidence_call_ids": ["c-0001"]}
                            for aid in all_aids
                        ],
                    },
                )
            ],
            prompt_tokens=180,
            completion_tokens=60,
        )

    # Period 1: publish a memo with P0/P1 action items so run_summary.json is written
    memo_p1 = _make_clean_memo_template([]).replace(
        "Dành cho bạn - top giữ mạch đọc đạt 61.38%",
        "Dành cho bạn - top ghi nhận chênh lệch rõ giữa PC và Mobile",
    )
    mock_p1 = MockLLMClient(
        [
            _finish_all,
            LLMResponse(content=memo_p1, prompt_tokens=250, completion_tokens=180),
        ]
    )
    runner_p1 = AnalystAgentRunner(mock_p1, store_root=GOLDEN_STORE_ROOT)
    out_p1 = runner_p1.run(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id="step2_memory_period1",
        out_dir=tmp_path,
        export_docx=False,
    )
    assert out_p1.status == "published", out_p1
    assert out_p1.run_summary_path and Path(out_p1.run_summary_path).exists()

    # Period 2: verify recent_memos_summary reaches BOTH Phase 2 and Phase 3 LLM prompts
    observed_memos: dict[str, list[dict]] = {}

    def _p2_investigate(messages, tools, system_prompt):
        payload = _extract_json_payload_from_user_message(str(messages[0]["content"]))
        assert "recent_memos_summary" in payload
        observed_memos["phase2"] = payload["recent_memos_summary"]
        return _finish_all(messages, tools, system_prompt)

    def _p2_synthesize(messages, tools, system_prompt):
        user_content = str(messages[0]["content"])
        assert "P0/P1" in user_content
        payload = _extract_json_payload_from_user_message(user_content)
        assert "recent_memos_summary" in payload
        observed_memos["phase3"] = payload["recent_memos_summary"]
        return LLMResponse(content=memo_p1, prompt_tokens=250, completion_tokens=180)

    mock_p2 = MockLLMClient([_p2_investigate, _p2_synthesize])
    runner_p2 = AnalystAgentRunner(mock_p2, store_root=GOLDEN_STORE_ROOT)
    out_p2 = runner_p2.run(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id="step2_memory_period2",
        out_dir=tmp_path,
        export_docx=False,
    )
    assert out_p2.status == "published", out_p2

    for phase_key in ("phase2", "phase3"):
        memos = observed_memos.get(phase_key) or []
        assert len(memos) >= 1, f"{phase_key} không nhận được recent_memos_summary"
        p1_entry = next((m for m in memos if m.get("run_id") == "step2_memory_period1"), None)
        assert p1_entry is not None, f"{phase_key} thiếu run_id kỳ 1: {memos}"
        priorities = {a.get("priority") for a in (p1_entry.get("action_items") or [])}
        assert {"P0", "P1"}.issubset(priorities)


def test_phase3_exhausting_calc_steps_triggers_tool_free_finalization_turn(tmp_path: Path):
    """When Phase 3 consumes all 3 calc helper steps, runner forces 1 tool-free synthesis turn instead of empty draft."""
    seen_final_tools: list[list[dict]] = []

    def _p2_finish(messages, tools, system_prompt):
        all_aids = _all_anomalies_from_messages(messages)
        return LLMResponse(
            content="Chốt điều tra.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_fin",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Đã kiểm tra tổng quan.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "verified", "evidence_call_ids": ["c-0001"]}
                            for aid in all_aids
                        ],
                    },
                )
            ],
            prompt_tokens=150,
            completion_tokens=60,
        )

    def _p3_final_no_tools(messages, tools, system_prompt):
        seen_final_tools.append(list(tools))
        assert tools == []
        return LLMResponse(
            content=_make_clean_memo_template([], keep_reading_pct="61.38%"),
            prompt_tokens=200,
            completion_tokens=180,
        )

    mock_llm = MockLLMClient(
        [
            _p2_finish,
            # 3 consecutive calc calls in Phase 3 (exhausts _helper_step in range(3))
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="c1",
                        name="calc",
                        arguments={"expression": "'bad_str'", "inputs": ["c-0001"]},
                    )
                ],
                prompt_tokens=120,
                completion_tokens=30,
            ),
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="c2",
                        name="calc",
                        arguments={"expressions": {"empty": ""}, "inputs": ["c-0001"]},
                    )
                ],
                prompt_tokens=120,
                completion_tokens=30,
            ),
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="c3",
                        name="calc",
                        arguments={"expression": "round(100 - 38.62, 2)", "inputs": ["c-0001"]},
                    )
                ],
                prompt_tokens=120,
                completion_tokens=30,
            ),
            # 4th call: tool-free finalization turn must be invoked and publish cleanly
            _p3_final_no_tools,
        ]
    )

    runner = AnalystAgentRunner(mock_llm, store_root=GOLDEN_STORE_ROOT)
    outcome = runner.run(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id="phase3_calc_exhaustion_recovery",
        out_dir=tmp_path,
        export_docx=False,
    )
    assert outcome.status == "published", outcome
    assert outcome.exit_code == 0
    assert seen_final_tools == [[]]


# ---------------------------------------------------------------------------
# 6. Step 1 (P0): Phase 3 Synthesis Prompts — Executive 7 Sections & Rich Context
# ---------------------------------------------------------------------------


def test_phase3_synthesis_prompts_include_executive_7_sections_and_rich_payload(tmp_path: Path):
    """Verify Phase 3 synthesis system_prompt (7 Executive sections + 6-col table) and rich user_payload."""
    captured: dict[str, object] = {}

    def _p2_finish(messages, tools, system_prompt):
        all_aids = _all_anomalies_from_messages(messages)
        return LLMResponse(
            content="Chốt điều tra.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_fin",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Đã kiểm tra phân kỳ PC/Mobile và đột biến ngày 12/11.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "verified", "evidence_call_ids": ["c-0001"]}
                            for aid in all_aids
                        ],
                    },
                )
            ],
            prompt_tokens=150,
            completion_tokens=60,
        )

    def _p3_capture_and_emit(messages, tools, system_prompt):
        captured["system_prompt"] = system_prompt
        captured["user_prompt"] = str(messages[0]["content"])
        captured["payload"] = _extract_json_payload_from_user_message(str(messages[0]["content"]))
        return LLMResponse(
            content=_make_clean_memo_template([]).replace(
                "Dành cho bạn - top giữ mạch đọc đạt 61.38%",
                "Dành cho bạn - top ghi nhận biến động nổi bật theo ngày",
            ),
            prompt_tokens=300,
            completion_tokens=200,
        )

    mock_llm = MockLLMClient([_p2_finish, _p3_capture_and_emit])
    runner = AnalystAgentRunner(mock_llm, store_root=GOLDEN_STORE_ROOT)
    outcome = runner.run(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id="step1_synthesis_prompt_parity",
        out_dir=tmp_path,
        export_docx=False,
    )
    assert outcome.status == "published", outcome

    sys_prompt = str(captured["system_prompt"])
    # 7 Executive required sections + title format + Appendix UI context + placeholders
    for required_fragment in (
        "# Weekly Analyst Memo — Báo Thanh Niên (02/11–15/11/2026)",
        "## Headline",
        "[SỐ LIỆU]",
        "[ƯU TIÊN HÀNH ĐỘNG]",
        "## Mốc neo tổng quan 60 giây",
        "{{BASELINE_SCORECARD_TABLE}}",
        "## Phát hiện chính",
        "### Phát hiện 1",
        "### Phát hiện 2",
        "### Phát hiện 3",
        "**Giả thuyết:**",
        "**Kiểm chứng:**",
        "## Bảng giao việc tuần",
        "| Ưu tiên | Hạng mục việc cụ thể | Bộ phận đầu mối | Tên cá nhân | Hạn chốt đề xuất | Tiêu chí xong |",
        "## Đã kiểm tra nhưng không đáng lo",
        "## Câu hỏi cần người trả lời",
        "[CẦN XÁC NHẬN]",
        "## Phụ lục",
        "### Ngữ cảnh vị trí & vai trò box",
        "user-box-days, không phải người dùng độc nhất",
        "CTR ≥ 2.00%, CTP ≥ 10.00%",
        "< 50 click/ngày",
        "{{APPENDIX_TABLES}}",
    ):
        assert required_fragment in sys_prompt, f"Thiếu mục/quy ước bắt buộc trong system_prompt: {required_fragment}"

    payload = captured["payload"]
    assert isinstance(payload, dict)

    # Required rich fields in user_payload
    for key in (
        "decomposition",
        "anomalies_detail",
        "ui_status",
        "site_context_excerpt",
        "thresholds",
        "baseline_scorecard",
        "box_kpis",
        "charts_created",
        "recent_memos_summary",
    ):
        assert key in payload, f"Thiếu trường '{key}' trong user_payload Pha 3"

    assert payload["ui_status"] == {"pc": "verified", "mob": "unknown"}
    assert payload["thresholds"] == {
        "ctr_good": 2.0,
        "ctp_good": 10.0,
        "min_click_per_day": 50,
    }
    assert isinstance(payload["site_context_excerpt"], str)
    assert len(payload["site_context_excerpt"]) > 0
    assert len(payload["site_context_excerpt"]) <= 1800

    decomp = payload["decomposition"]
    assert isinstance(decomp, dict) and {"mob", "pc"}.issubset(decomp.keys())
    anomalies_detail = payload["anomalies_detail"]
    assert isinstance(anomalies_detail, dict)
    assert "structural_gaps_and_opportunity_sizing" in anomalies_detail
    assert "single_day_spikes" in anomalies_detail

    box_kpis = payload["box_kpis"]
    assert isinstance(box_kpis, dict) and {"mob", "pc"}.issubset(box_kpis.keys())
    assert len(box_kpis["mob"]) > 0
    assert "click_per_day_delta" in box_kpis["mob"][0]
    assert "robust_summary_vi" in box_kpis["mob"][0]


# ---------------------------------------------------------------------------
# 7. Step 2 (P0): Anti-Hallucination P0/P1 Progress Guard & Same-Period Filtering
# ---------------------------------------------------------------------------


def test_step2_same_period_filtering_and_p0_anti_hallucination_guard(tmp_path: Path):
    """Verify period persistence, self-exclusion, is_same_period tagging/filtering, and P0 anti-hallucination prompts."""
    from report_agent.memo import write_run_summary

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
    seed_md = (
        "# Weekly Analyst Memo — Báo Thanh Niên\n\n"
        "## Headline\n"
        "- Mobile giảm 5.60%, PC tăng 3.77%.\n\n"
        "## Bảng giao việc tuần\n"
        "| Ưu tiên | Hạng mục việc cụ thể | Bộ phận đầu mối | Tên cá nhân | Hạn chốt đề xuất | Tiêu chí xong |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| P0 | Xác minh sơ đồ UI Mobile | Product / Frontend | - | Thứ Tư | Có biên bản xác minh UI Mobile |\n"
        "| P1 | Thử nghiệm CTR box PC | RecSys / Biên tập | - | Sprint tới | Báo cáo đối chứng CTR |\n"
    )

    # Seed: (1) own run_id from an earlier attempt, (2) legacy same-period run without `period`, (3) real prior-period run
    write_run_summary(
        seed_md,
        tmp_path / "step2_guard_run" / "audit" / "run_summary.json",
        site_id="thanhnien",
        run_id="step2_guard_run",
        published_at="2026-11-16T05:00:00+00:00",
        period=current_period,
    )
    write_run_summary(
        seed_md,
        tmp_path / "thanhnien_memo_20261102_20261115_final" / "audit" / "run_summary.json",
        site_id="thanhnien",
        run_id="thanhnien_memo_20261102_20261115_final",
        published_at="2026-11-16T04:00:00+00:00",
    )
    write_run_summary(
        seed_md,
        tmp_path / "thanhnien_memo_20261026_20261108" / "audit" / "run_summary.json",
        site_id="thanhnien",
        run_id="thanhnien_memo_20261026_20261108",
        published_at="2026-11-09T04:00:00+00:00",
        period=prior_period,
    )

    clean_memo = _make_clean_memo_template([]).replace(
        "Dành cho bạn - top giữ mạch đọc đạt 61.38%",
        "Dành cho bạn - top ghi nhận chênh lệch rõ theo ngày",
    )

    # --- Case A: default Python API (exclude_same_period=False) ---
    # Excludes own run_id, tags same-period legacy run with is_same_period=True, and enforces strict prompt rules.
    captured_a: dict[str, object] = {}

    def _p2_capture_a(messages, tools, system_prompt):
        captured_a["p2_sys"] = system_prompt
        captured_a["p2_payload"] = _extract_json_payload_from_user_message(str(messages[0]["content"]))
        all_aids = _all_anomalies_from_messages(messages)
        return LLMResponse(
            content="Chốt điều tra.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_fin",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Hoàn tất điều tra.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "verified", "evidence_call_ids": ["c-0001"]}
                            for aid in all_aids
                        ],
                    },
                )
            ],
            prompt_tokens=160,
            completion_tokens=60,
        )

    def _p3_capture_a(messages, tools, system_prompt):
        captured_a["p3_sys"] = system_prompt
        captured_a["p3_user"] = str(messages[0]["content"])
        captured_a["p3_payload"] = _extract_json_payload_from_user_message(str(messages[0]["content"]))
        return LLMResponse(content=clean_memo, prompt_tokens=220, completion_tokens=160)

    runner_a = AnalystAgentRunner(MockLLMClient([_p2_capture_a, _p3_capture_a]), store_root=GOLDEN_STORE_ROOT)
    out_a = runner_a.run(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id="step2_guard_run",
        out_dir=tmp_path,
        export_docx=False,
    )
    assert out_a.status == "published", out_a
    assert out_a.run_summary_path and Path(out_a.run_summary_path).exists()

    # Newly written audit/run_summary.json must store explicit period metadata
    written_summary = json.loads(Path(out_a.run_summary_path).read_text(encoding="utf-8"))
    assert written_summary.get("period") == current_period

    # Verify recent_memos_summary in both Phase 2 and Phase 3
    for payload_key in ("p2_payload", "p3_payload"):
        memos = captured_a[payload_key]["recent_memos_summary"]  # type: ignore[index]
        by_id = {m["run_id"]: m for m in memos}
        assert "step2_guard_run" not in by_id
        assert by_id["thanhnien_memo_20261102_20261115_final"]["is_same_period"] is True
        assert by_id["thanhnien_memo_20261102_20261115_final"]["same_period_previous_run"] is True
        assert by_id["thanhnien_memo_20261026_20261108"]["is_same_period"] is False

    # Verify anti-hallucination rules are present in Phase 2 & Phase 3 prompts
    p2_sys = str(captured_a["p2_sys"])
    p3_sys = str(captured_a["p3_sys"])
    assert "is_same_period == true" in p2_sys
    for required_rule in (
        "is_same_period == false",
        "is_same_period == true",
        "đã hoàn tất xác minh",
        "ui_status.mob == 'unknown'",
        "đang mở / cần tiếp tục theo dõi",
    ):
        assert required_rule in p3_sys, f"Thiếu luật chống bịa P0 trong Pha 3: {required_rule}"

    # --- Case B: exclude_same_period=True (CLI default) ---
    # Filters out BOTH step2_guard_run (explicit period) AND thanhnien_memo_20261102_20261115_final (legacy run_id)
    captured_b: dict[str, object] = {}

    def _p2_capture_b(messages, tools, system_prompt):
        captured_b["p2_payload"] = _extract_json_payload_from_user_message(str(messages[0]["content"]))
        all_aids = _all_anomalies_from_messages(messages)
        return LLMResponse(
            content="Chốt điều tra.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_fin",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Hoàn tất điều tra.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "verified", "evidence_call_ids": ["c-0001"]}
                            for aid in all_aids
                        ],
                    },
                )
            ],
            prompt_tokens=160,
            completion_tokens=60,
        )

    def _p3_capture_b(messages, tools, system_prompt):
        captured_b["p3_payload"] = _extract_json_payload_from_user_message(str(messages[0]["content"]))
        return LLMResponse(content=clean_memo, prompt_tokens=220, completion_tokens=160)

    runner_b = AnalystAgentRunner(MockLLMClient([_p2_capture_b, _p3_capture_b]), store_root=GOLDEN_STORE_ROOT)
    out_b = runner_b.run(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id="step2_guard_filtered_run",
        out_dir=tmp_path,
        export_docx=False,
        exclude_same_period=True,
    )
    assert out_b.status == "published", out_b
    for payload_key in ("p2_payload", "p3_payload"):
        memos = captured_b[payload_key]["recent_memos_summary"]  # type: ignore[index]
        assert [m["run_id"] for m in memos] == ["thanhnien_memo_20261026_20261108"]
        assert memos[0]["is_same_period"] is False


# ---------------------------------------------------------------------------
# 8. Step 3 (P0): Phase 2 Investigation & Chart Discipline (min_charts & XOR)
# ---------------------------------------------------------------------------


def test_step3_investigation_prompts_include_xor_chart_examples_and_dismiss_guard(tmp_path: Path):
    """Verify Phase 2 system_prompt includes plot_chart XOR examples, 2-3 chart goal, and anti-mass-dismiss guard."""
    from report_agent.agent.runner import INVESTIGATION_TOOLS

    plot_tool = next(t for t in INVESTIGATION_TOOLS if t["name"] == "plot_chart")
    assert "XOR" in plot_tool["description"]
    assert "build_weekly_snapshot" in plot_tool["description"]

    captured: dict[str, str] = {}

    def _p2_capture_and_finish(messages, tools, system_prompt):
        captured["p2_sys"] = system_prompt
        all_aids = _all_anomalies_from_messages(messages)
        return LLMResponse(
            content="Chốt điều tra.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_fin",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Hoàn tất điều tra.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "verified", "evidence_call_ids": ["c-0001"]}
                            for aid in all_aids
                        ],
                    },
                )
            ],
            prompt_tokens=150,
            completion_tokens=60,
        )

    clean_memo = _make_clean_memo_template([]).replace(
        "Dành cho bạn - top giữ mạch đọc đạt 61.38%",
        "Dành cho bạn - top ghi nhận chênh lệch rõ theo ngày",
    )
    runner = AnalystAgentRunner(
        MockLLMClient(
            [
                _p2_capture_and_finish,
                LLMResponse(content=clean_memo, prompt_tokens=200, completion_tokens=150),
            ]
        ),
        store_root=GOLDEN_STORE_ROOT,
    )
    outcome = runner.run(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id="step3_prompt_check",
        out_dir=tmp_path,
        export_docx=False,
    )
    assert outcome.status == "published", outcome

    p2_sys = captured["p2_sys"]
    for required_fragment in (
        "XOR",
        "build_weekly_snapshot",
        "Mẫu 1 (2 bước",
        "query_data(sql=\"SELECT date, device, SUM(clicks) AS clicks FROM box_daily WHERE is_detail = true GROUP BY date, device ORDER BY date, device\")",
        f'split_date="{W2_FROM}"',
        "Mẫu 2 (1 bước SQL trực tiếp",
        "horizontal_bar",
        "grouped_bar",
        "2–3 biểu đồ",
        "dismissed",
        "query_data",
    ):
        assert required_fragment in p2_sys, f"Thiếu hướng dẫn Pha 2 bắt buộc: {required_fragment}"


def test_step3_min_charts_reminder_recovers_with_query_and_plots(tmp_path: Path):
    """When min_charts=2 and agent calls finish_investigation early with 0 charts + mass dismiss, runner reminds once and recovers."""
    captured_embeds: list[str] = []

    def _turn1_premature_mass_dismiss(messages, tools, system_prompt):
        all_aids = _all_anomalies_from_messages(messages)
        return LLMResponse(
            content="Thử chốt sớm không vẽ biểu đồ và dismiss toàn bộ.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_fin_early",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Dismiss toàn bộ không truy vấn.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "dismissed", "notes": "bỏ qua nhanh"}
                            for aid in all_aids
                        ],
                    },
                )
            ],
            prompt_tokens=200,
            completion_tokens=60,
        )

    def _turn2_after_charts_reminder_query_and_plot1(messages, tools, system_prompt):
        obs = json.loads(messages[-1]["content"])
        assert obs["status"] == "needs_more_charts"
        assert obs["charts_created_count"] == 0
        assert obs["min_charts"] == 2
        assert obs["missing_charts_count"] == 2
        assert obs["unqueried_mass_dismiss"] is True
        assert "query_data" in obs["message"]
        assert "XOR" in obs["message"]

        return LLMResponse(
            content="Chạy query_data theo ngày và vẽ biểu đồ 1 bằng SQL trực tiếp.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_q_daily",
                    name="query_data",
                    arguments={
                        "sql": "SELECT date, device, SUM(clicks) AS clicks FROM box_daily WHERE is_detail = true GROUP BY date, device ORDER BY date, device"
                    },
                ),
                ToolCallRequest(
                    id="tc_plot_bar",
                    name="plot_chart",
                    arguments={
                        "chart_type": "horizontal_bar",
                        "title": "So sánh CTR các box Detail trên PC trong kỳ báo cáo",
                        "sql": (
                            "SELECT box_id, SUM(clicks) / NULLIF(SUM(views), 0) * 100.0 AS ctr_pct "
                            "FROM box_daily WHERE device = 'pc' AND is_detail = true GROUP BY box_id ORDER BY ctr_pct DESC"
                        ),
                        "x_field": "box_id",
                        "y_fields": ["ctr_pct"],
                    },
                ),
            ],
            prompt_tokens=240,
            completion_tokens=90,
        )

    def _turn3_plot2_and_finish(messages, tools, system_prompt):
        q_cid = None
        for m in messages:
            if m.get("role") == "tool" and m.get("name") == "query_data":
                obs = json.loads(m["content"])
                if obs.get("status") == "ok":
                    q_cid = obs["call_id"]
            if m.get("role") == "tool" and m.get("name") == "plot_chart":
                obs = json.loads(m["content"])
                if obs.get("status") == "ok":
                    captured_embeds.append(obs["data"]["markdown_embed"])
        assert q_cid is not None
        all_aids = _all_anomalies_from_messages(messages)
        return LLMResponse(
            content="Vẽ biểu đồ 2 line_trend từ query_data rồi chốt điều tra.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_plot_line",
                    name="plot_chart",
                    arguments={
                        "chart_type": "line_trend",
                        "title": "Diễn biến tổng click Detail theo ngày phân kỳ giữa PC và Mobile",
                        "source_call_id": q_cid,
                        "x_field": "date",
                        "y_fields": ["clicks"],
                        "series_field": "device",
                        "split_date": W2_FROM,
                        "highlight_x": ["2026-11-12"],
                    },
                ),
                ToolCallRequest(
                    id="tc_fin_ok",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Đã kiểm chứng qua query_data và vẽ đủ 2 biểu đồ takeaway.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "verified", "evidence_call_ids": ["c-0001", q_cid]}
                            for aid in all_aids
                        ],
                    },
                ),
            ],
            prompt_tokens=260,
            completion_tokens=110,
        )

    def _turn4_synth(messages, tools, system_prompt):
        payload = _extract_json_payload_from_user_message(str(messages[0]["content"]))
        embeds = [c["markdown_embed"] for c in payload.get("charts_created", [])]
        assert len(embeds) == 2
        memo = _make_clean_memo_template(embeds).replace(
            "Dành cho bạn - top giữ mạch đọc đạt 61.38%",
            "Dành cho bạn - top ghi nhận chênh lệch rõ theo ngày",
        )
        return LLMResponse(content=memo, prompt_tokens=300, completion_tokens=200)

    runner = AnalystAgentRunner(
        MockLLMClient(
            [
                _turn1_premature_mass_dismiss,
                _turn2_after_charts_reminder_query_and_plot1,
                _turn3_plot2_and_finish,
                _turn4_synth,
            ]
        ),
        store_root=GOLDEN_STORE_ROOT,
    )
    outcome = runner.run(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id="step3_min_charts_recovery",
        out_dir=tmp_path,
        max_turns=6,
        min_charts=2,
        export_docx=True,
    )
    assert outcome.status == "published", outcome
    assert outcome.exit_code == 0
    assert outcome.state is not None
    assert outcome.state.min_charts == 2
    assert outcome.state.turn_count == 3
    assert len(outcome.state.charts_created) == 2
    assert outcome.memo_docx_path and Path(outcome.memo_docx_path).exists()
    doc = Document(outcome.memo_docx_path)
    assert len(doc.inline_shapes) == 2


def test_step3_reminded_charts_independent_from_reminded_pending_and_cli_default(tmp_path: Path):
    """reminded_charts fires independently after reminded_pending, never loops infinitely, and CLI defaults --min-charts=2."""
    from report_agent.agent.runner import build_arg_parser

    # Verify CLI default --min-charts is 2
    parsed = build_arg_parser().parse_args(
        [
            "--site",
            "thanhnien",
            "--a-from",
            W1_FROM,
            "--a-to",
            W1_TO,
            "--b-from",
            W2_FROM,
            "--b-to",
            W2_TO,
        ]
    )
    assert parsed.min_charts == 2

    # Part A: Turn 1 triggers pending_anomalies; Turn 2 resolves anomalies (0 charts) -> triggers needs_more_charts;
    # Turn 3 still calls finish_investigation with 0 charts -> finishes cleanly (no infinite loop).
    seen_statuses: list[str] = []

    def _turn2_resolve_without_charts(messages, tools, system_prompt):
        obs = json.loads(messages[-1]["content"])
        seen_statuses.append(obs["status"])
        assert obs["status"] == "pending_anomalies"
        return LLMResponse(
            content="Đánh dấu xong các bất thường nhưng chưa vẽ biểu đồ.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_fin_2",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Đã xử lý bất thường.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "verified", "evidence_call_ids": ["c-0001"]}
                            for aid in obs["pending_anomaly_ids"]
                        ],
                    },
                )
            ],
            prompt_tokens=160,
            completion_tokens=60,
        )

    def _turn3_still_no_charts_exits_cleanly(messages, tools, system_prompt):
        obs = json.loads(messages[-1]["content"])
        seen_statuses.append(obs["status"])
        assert obs["status"] == "needs_more_charts"
        return LLMResponse(
            content="Chốt lần cuối không tạo thêm biểu đồ.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_fin_3",
                    name="finish_investigation",
                    arguments={"summary_findings": "Chốt Pha 2 sau khi đã nhận đủ 2 nhắc nhở độc lập."},
                )
            ],
            prompt_tokens=160,
            completion_tokens=50,
        )

    clean_memo = _make_clean_memo_template([]).replace(
        "Dành cho bạn - top giữ mạch đọc đạt 61.38%",
        "Dành cho bạn - top ghi nhận chênh lệch rõ theo ngày",
    )
    runner = AnalystAgentRunner(
        MockLLMClient(
            [
                LLMResponse(
                    content="Thử chốt sớm không xử lý bất thường và không vẽ biểu đồ.",
                    tool_calls=[
                        ToolCallRequest(
                            id="tc_fin_1",
                            name="finish_investigation",
                            arguments={"summary_findings": "Chốt sớm lần 1"},
                        )
                    ],
                    prompt_tokens=150,
                    completion_tokens=40,
                ),
                _turn2_resolve_without_charts,
                _turn3_still_no_charts_exits_cleanly,
                LLMResponse(content=clean_memo, prompt_tokens=200, completion_tokens=150),
            ]
        ),
        store_root=GOLDEN_STORE_ROOT,
    )
    outcome = runner.run(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id="step3_independent_reminders",
        out_dir=tmp_path,
        max_turns=6,
        min_charts=2,
        export_docx=False,
    )
    assert outcome.status == "published", outcome
    assert seen_statuses == ["pending_anomalies", "needs_more_charts"]
    assert outcome.state is not None
    assert outcome.state.turn_count == 3

    # Part B: CLI main() enforces default --min-charts 2 without needing explicit flag
    cli_seen: list[str] = []

    def _cli_turn1_early(messages, tools, system_prompt):
        all_aids = _all_anomalies_from_messages(messages)
        return LLMResponse(
            content="Chốt sớm qua CLI.",
            tool_calls=[
                ToolCallRequest(
                    id="cli_fin_1",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Chốt sớm qua CLI.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "verified", "evidence_call_ids": ["c-0001"]}
                            for aid in all_aids
                        ],
                    },
                )
            ],
            prompt_tokens=150,
            completion_tokens=50,
        )

    def _cli_turn2_after_needs_more_charts(messages, tools, system_prompt):
        obs = json.loads(messages[-1]["content"])
        cli_seen.append(obs["status"])
        assert obs["status"] == "needs_more_charts"
        assert obs["min_charts"] == 2
        return LLMResponse(
            content="Chốt sau nhắc nhở CLI.",
            tool_calls=[
                ToolCallRequest(
                    id="cli_fin_2",
                    name="finish_investigation",
                    arguments={"summary_findings": "Chốt Pha 2 qua CLI."},
                )
            ],
            prompt_tokens=150,
            completion_tokens=50,
        )

    rc = runner_cli_main(
        [
            "--site",
            "thanhnien",
            "--a-from",
            W1_FROM,
            "--a-to",
            W1_TO,
            "--b-from",
            W2_FROM,
            "--b-to",
            W2_TO,
            "--run-id",
            "step3_cli_min_charts_default",
            "--out-dir",
            str(tmp_path),
            "--no-docx",
        ],
        llm_client=MockLLMClient(
            [
                _cli_turn1_early,
                _cli_turn2_after_needs_more_charts,
                LLMResponse(content=clean_memo, prompt_tokens=200, completion_tokens=150),
            ]
        ),
    )
    assert rc == 0
    assert cli_seen == ["needs_more_charts"]


# ---------------------------------------------------------------------------
# 9. Step 4 (P1): Hard Gate Blocks Missing Executive Structure & New Jargon
# ---------------------------------------------------------------------------


def test_step4_hard_gate_blocks_missing_structure_and_jargon_then_repairs(tmp_path: Path):
    """Phase 3 Hard Gate blocks draft missing ## Headline / sections or leaking single_day_spike / robust_fail, then publishes VERIFIED on v2."""
    captured_feedback: dict[str, object] = {}

    def _p2_finish(messages, tools, system_prompt):
        all_aids = _all_anomalies_from_messages(messages)
        return LLMResponse(
            content="Chốt điều tra.",
            tool_calls=[
                ToolCallRequest(
                    id="tc_fin",
                    name="finish_investigation",
                    arguments={
                        "summary_findings": "Mobile giảm 5.60%, PC tăng 3.77%.",
                        "resolved_anomalies": [
                            {"anomaly_id": aid, "status": "verified", "evidence_call_ids": ["c-0001"]}
                            for aid in all_aids
                        ],
                    },
                )
            ],
            prompt_tokens=180,
            completion_tokens=60,
        )

    def _p3_revision_v2(messages, tools, system_prompt):
        fb = json.loads(messages[-1]["content"])
        captured_feedback.update(fb)
        assert fb["status"] == "needs_revision"
        warnings = fb["style_warnings"]
        rules_hit = {w["rule"] for w in warnings}
        assert "code_syntax_jargon" in rules_hit
        assert "missing_executive_sections" in rules_hit

        jargon_matches = {w["match"] for w in warnings if w["rule"] == "code_syntax_jargon"}
        assert {"single_day_spike", "robust_fail"}.issubset(jargon_matches)

        missing_matches = {w["match"] for w in warnings if w["rule"] == "missing_executive_sections"}
        assert {
            "## Headline",
            "### Phát hiện",
            "## Bảng giao việc tuần",
            "## Câu hỏi cần người trả lời",
            "## Phụ lục",
        }.issubset(missing_matches)

        return LLMResponse(
            content=_make_clean_memo_template([], keep_reading_pct=None),
            prompt_tokens=300,
            completion_tokens=220,
        )

    # Draft 1: valid numbers from ToolLedger, but missing Executive headings AND leaks single_day_spike + robust_fail
    incomplete_jargon_draft = (
        "# Weekly Analyst Memo — Báo Thanh Niên\n\n"
        "- Mobile giảm 5.60%, PC tăng 3.77%.\n"
        "- Xuất hiện single_day_spike và trạng thái robust_fail ở Dành cho bạn - top.\n"
    )

    runner = AnalystAgentRunner(
        MockLLMClient(
            [
                _p2_finish,
                LLMResponse(content=incomplete_jargon_draft, prompt_tokens=220, completion_tokens=80),
                _p3_revision_v2,
            ]
        ),
        store_root=GOLDEN_STORE_ROOT,
    )
    outcome = runner.run(
        site_id="thanhnien",
        a_from=W1_FROM,
        a_to=W1_TO,
        b_from=W2_FROM,
        b_to=W2_TO,
        run_id="step4_hard_gate_structure_and_jargon",
        out_dir=tmp_path,
        export_docx=True,
    )

    assert outcome.status == "published", outcome
    assert outcome.exit_code == 0
    assert outcome.state is not None
    assert outcome.state.revision_count == 1
    assert len(outcome.draft_paths) == 1
    assert Path(outcome.draft_paths[0]).name == "draft_v1.md"
    assert Path(outcome.draft_paths[0]).exists()

    run_dir = tmp_path / "step4_hard_gate_structure_and_jargon"
    pub_status = json.loads((run_dir / "audit" / "publication_status.json").read_text(encoding="utf-8"))
    assert pub_status["status"] == "VERIFIED"
    assert pub_status["gate_passed"] is True
    assert pub_status["style_ok"] is True
    assert pub_status["numbers_ok"] is True

    final_style = json.loads((run_dir / "audit" / "memo_style_check.json").read_text(encoding="utf-8"))
    assert final_style["ok"] is True
    assert final_style["warning_count"] == 0

    assert outcome.memo_md_path and Path(outcome.memo_md_path).exists()
    assert outcome.memo_docx_path and Path(outcome.memo_docx_path).exists()
    memo_text = Path(outcome.memo_md_path).read_text(encoding="utf-8")
    assert "single_day_spike" not in memo_text
    assert "robust_fail" not in memo_text
    assert "## Headline" in memo_text
    assert "user-box-days" in memo_text


# ---------------------------------------------------------------------------
# 10. Step 5 (P2): CLI Defaults (--token-budget 250_000 & --min-charts 2)
# ---------------------------------------------------------------------------


def test_step5_runner_cli_defaults_token_budget_and_min_charts():
    """CLI defaults to --token-budget 250_000 and --min-charts 2 while Python run() keeps min_charts=0."""
    import inspect
    from report_agent.agent.runner import build_arg_parser

    parsed = build_arg_parser().parse_args(
        [
            "--site",
            "thanhnien",
            "--a-from",
            W1_FROM,
            "--a-to",
            W1_TO,
            "--b-from",
            W2_FROM,
            "--b-to",
            W2_TO,
        ]
    )
    assert parsed.token_budget == 250_000
    assert parsed.min_charts == 2
    assert parsed.include_same_period is False

    # Override flags work as expected
    parsed_custom = build_arg_parser().parse_args(
        [
            "--site",
            "thanhnien",
            "--a-from",
            W1_FROM,
            "--a-to",
            W1_TO,
            "--b-from",
            W2_FROM,
            "--b-to",
            W2_TO,
            "--token-budget",
            "300000",
            "--min-charts",
            "0",
            "--include-same-period",
        ]
    )
    assert parsed_custom.token_budget == 300_000
    assert parsed_custom.min_charts == 0
    assert parsed_custom.include_same_period is True

    # Python API default preserves min_charts=0 for unit-test compatibility
    run_sig = inspect.signature(AnalystAgentRunner.run)
    assert run_sig.parameters["min_charts"].default == 0






