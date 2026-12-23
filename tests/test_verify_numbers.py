"""Unit tests for memo.verify_numbers against ToolLedger."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from report_agent.memo import MemoVerificationError, verify_numbers
from report_agent.toolkit import ToolLedger, ToolResult, build_number_variants, calc


def _make_sample_ledger() -> ToolLedger:
    ledger = ToolLedger(session_id="test-verify-ledger")
    res = ToolResult(
        status="ok",
        call_id=ledger.next_call_id(),
        tool="compare_periods",
        params={"site_id": "thanhnien"},
        data={
            "click_wow_pct": -8.29926,
            "contrib_pp": -1.52533,
            "clicks_per_day": 5056.9285,
            "ctr_pct": 2.91431,
            "exit_view_rate": 0.44753,
            "pc_click_wow_pct": 3.76578,
        },
        row_count=1,
    )
    ledger.record(res)
    return ledger


def test_verify_numbers_matches_ledger_and_writes_json(tmp_path: Path):
    ledger = _make_sample_ledger()
    memo = (
        "# Weekly Memo\n"
        "- Mobile click giảm 8.30% (`-1.53pp`) (c-0001).\n"
        "- Trung bình đạt 5,057 click/ngày, CTR 2.91%, Exit View 44.75%.\n"
        "- PC click tăng 3.77% (`+3.77%`).\n"
    )
    out_file = tmp_path / "memo_numbers_check.json"
    rep = verify_numbers(memo, ledger, output_path=out_file)
    assert rep["ok"] is True
    assert rep["unmatched"] == []
    assert rep["coverage"]["total_tokens"] == 7
    assert rep["coverage"]["matched_tokens"] == 7
    assert rep["coverage"]["match_rate_pct"] == 100.0

    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved["ok"] is True
    assert saved["coverage"]["ledger_entries"] == 1


def test_verify_numbers_rounding_half_ulp_and_vn_sign_conventions():
    ledger = _make_sample_ledger()
    # Slightly rounded within ±0.5 ULP of the last shown digit + VN comma decimals
    memo = (
        "Click giảm 8,3% (tương đương -8.30%, -1,5pp, 5,057 click/ngày, CTR 2,9%, Exit View 44,8%).\n"
    )
    rep = verify_numbers(memo, ledger)
    assert rep["ok"] is True
    assert rep["unmatched"] == []


def test_verify_numbers_catches_fabricated_numbers_and_strict_raises():
    ledger = _make_sample_ledger()
    memo = (
        "- Đã đo: Mobile giảm 8.30% (c-0001).\n"
        "- Số bịa: tỷ lệ tăng 19.99% và mất 999 click/ngày.\n"
    )
    rep = verify_numbers(memo, ledger, strict=False)
    assert rep["ok"] is False
    bad_tokens = [item["token"] for item in rep["unmatched"]]
    assert bad_tokens == ["19.99%", "999"]
    assert rep["unmatched"][0]["line"] == 2
    assert "19.99%" in rep["unmatched"][0]["context"]

    with pytest.raises(MemoVerificationError) as exc_info:
        verify_numbers(memo, ledger, strict=True)
    assert exc_info.value.report["ok"] is False


def test_verify_numbers_ignores_dates_years_headings_call_ids_and_box_names():
    ledger = _make_sample_ledger()
    memo = (
        "# 1. Báo cáo tuần 2 (02–08/11 vs 09–15/11/2026)\n"
        "## 2.1 Phân tích chi tiết\n"
        "1. Giai đoạn từ 2026-11-02 đến 2026-11-15: `foryou1`, `foryou2`, `boxcate_1_13`.\n"
        "2. Ở Tầng 3, Mục 2, Bước 4, Thứ 5, Hình 3, Bảng 2 và Slide 9 (c-0001, c-0012): ![](charts/fig1_traffic.png)\n"
        "- Xem https://example.com/report/2026/12345\n"
        "- Số liệu thật duy nhất: CTR 2.91%.\n"
    )
    rep = verify_numbers(memo, ledger)
    assert rep["ok"] is True
    assert rep["unmatched"] == []
    assert rep["coverage"]["total_tokens"] == 1


def test_verify_numbers_derived_calc_vs_uncalculated():
    ledger = _make_sample_ledger()
    # Seed source values in ledger so derived calc is backed by real ToolLedger data
    src_res = ToolResult(
        status="ok",
        call_id=ledger.next_call_id(),
        tool="query_data",
        params={"site_id": "thanhnien"},
        data={"rows": [{"clicks_w2": 27099.57, "clicks_w1": 28705.71}]},
        row_count=1,
    )
    ledger.record(src_res)

    # Before calling calc(), derived value -229.45 must be flagged as unmatched
    memo = "Chênh lệch ước tính là -229.45 click/ngày."
    rep_before = verify_numbers(memo, ledger)
    assert rep_before["ok"] is False
    assert [u["token"] for u in rep_before["unmatched"]] == ["-229.45"]

    # Constant-only calc without valid backing input cannot smuggle numbers into verify_numbers
    r_fake = calc("round(77.77, 2)", ledger=ledger)
    assert r_fake.status == "ok"
    assert r_fake.data["origin"] == "constant_only"
    assert verify_numbers("Tăng 77.77%.", ledger)["ok"] is False

    # After calling data-backed calc(), derived value enters ToolLedger and passes
    r_calc = calc("round((27099.57 - 28705.71) / 7, 2)", inputs=[src_res.call_id], ledger=ledger)
    assert r_calc.status == "ok"
    assert r_calc.data["origin"] == "derived_from_ledger"
    rep_after = verify_numbers(memo, ledger)
    assert rep_after["ok"] is True
    assert rep_after["unmatched"] == []


def test_verify_numbers_scans_image_alt_text_but_ignores_image_path():
    ledger = _make_sample_ledger()

    # Fabricated number inside alt text MUST be caught
    rep_bad = verify_numbers("![alt có 77.77%](charts/a.png)", ledger)
    assert rep_bad["ok"] is False
    assert [item["token"] for item in rep_bad["unmatched"]] == ["77.77%"]

    # Empty alt text with numbers inside file path MUST remain ignored
    rep_path = verify_numbers("![](charts/fig1_1234.png)", ledger)
    assert rep_path["ok"] is True
    assert rep_path["coverage"]["total_tokens"] == 0

    # Verified number inside alt text passes while numbers in path are ignored
    rep_ok = verify_numbers("![Mobile giảm 8.30%](charts/c0005_20261115.png)", ledger)
    assert rep_ok["ok"] is True
    assert rep_ok["coverage"]["total_tokens"] == 1


def test_build_number_variants_positive_signed_comma_integer_and_verify():
    assert "+1,606" in build_number_variants(1606.14)
    assert "+1,606" in build_number_variants(1606.0)
    assert "+472" in build_number_variants(472.3)

    neg_variants = build_number_variants(-1606.14)
    assert "-1,606" in neg_variants
    assert "+1,606" not in neg_variants

    ledger = ToolLedger(session_id="test-signed-comma-ledger")
    ledger.record(
        ToolResult(
            status="ok",
            call_id=ledger.next_call_id(),
            tool="compare_periods",
            params={"site_id": "thanhnien"},
            data={"click_per_day_delta": 1606.14},
            row_count=1,
        )
    )
    assert ledger.contains_token("+1,606") is True
    rep = verify_numbers("Tăng +1,606 click/ngày.", ledger)
    assert rep["ok"] is True
    assert rep["unmatched"] == []
