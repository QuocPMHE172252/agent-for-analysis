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


def _make_clean_memo_template(chart_embeds: list[str], keep_reading_pct: str = "61.38%") -> str:
    embeds_block = "\n\n".join(chart_embeds)
    return (
        "# Weekly Analyst Memo — Báo Thanh Niên\n\n"
        "## Headline\n"
        "- `[SỐ LIỆU]` Tổng click Mobile giảm 5.60% trong khi PC tăng 3.77%.\n"
        "- `[ƯU TIÊN HÀNH ĐỘNG]` Xuất log click/view theo giờ ngày Thứ 5 trong sáng Thứ Ba.\n\n"
        "## Mốc neo tổng quan 60 giây\n\n"
        "{{BASELINE_SCORECARD_TABLE}}\n\n"
        "### Phát hiện 1: Mobile giảm 5.60% trên cả nhóm thuật toán lẫn biên tập\n"
        "- `[SỐ LIỆU]` Cả nhóm thuật toán và biên tập tay trên Mobile đều giảm cùng chiều; "
        f"Dành cho bạn - top giữ mạch đọc đạt {keep_reading_pct}.\n"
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
                content=(
                    "# Weekly Analyst Memo — Báo Thanh Niên\n\n"
                    "## Headline\n"
                    "- `[SỐ LIỆU]` Mobile giảm 5.60% và PC tăng 3.77%.\n\n"
                    "{{BASELINE_SCORECARD_TABLE}}\n\n"
                    "## Phụ lục\n\n"
                    "{{APPENDIX_TABLES}}\n"
                ),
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
            content=(
                "# Weekly Analyst Memo — Báo Thanh Niên\n\n"
                "## Headline\n"
                "- `[SỐ LIỆU]` Mobile giảm 5.60% trong khi PC tăng 3.77%.\n\n"
                "{{BASELINE_SCORECARD_TABLE}}\n\n"
                "## Phụ lục\n\n"
                "{{APPENDIX_TABLES}}\n"
            ),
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
            LLMResponse(
                content=(
                    "# Weekly Analyst Memo\n\n## Headline\n"
                    "- `[SỐ LIỆU]` Mobile giảm 5.60% và PC tăng 3.77%.\n\n"
                    "{{BASELINE_SCORECARD_TABLE}}\n\n## Phụ lục\n\n{{APPENDIX_TABLES}}\n"
                )
            ),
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
            LLMResponse(
                content=(
                    "# Weekly Analyst Memo\n\n## Headline\n"
                    "- `[SỐ LIỆU]` Mobile giảm 5.60% và PC tăng 3.77%.\n\n"
                    "{{BASELINE_SCORECARD_TABLE}}\n\n## Phụ lục\n\n{{APPENDIX_TABLES}}\n"
                )
            ),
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

