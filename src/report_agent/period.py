"""Period coverage inference, 14-day Mon-Sun validation, and dynamic PeriodLabels."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Iterable, Optional, Union

from report_agent.schemas import DateCoverage, PeriodLabels, PeriodWindow

WEEKDAY_NAMES_VI: dict[int, str] = {
    0: "Thứ 2",
    1: "Thứ 3",
    2: "Thứ 4",
    3: "Thứ 5",
    4: "Thứ 6",
    5: "Thứ 7",
    6: "Chủ nhật",
}

WEEKDAY_SHORT_VI: dict[int, str] = {
    0: "T2",
    1: "T3",
    2: "T4",
    3: "T5",
    4: "T6",
    5: "T7",
    6: "CN",
}


class PeriodValidationError(ValueError):
    """Raised when the requested or inferred 14-day Mon-Sun window is invalid."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "INVALID_PERIOD",
        missing_dates: Optional[dict[str, list[str]]] = None,
        coverage: Optional[DateCoverage] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.missing_dates = missing_dates or {}
        self.coverage = coverage


def _coerce_date(value: Union[str, date]) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(value.strip())
    except Exception as exc:
        raise PeriodValidationError(
            f"Định dạng ngày không hợp lệ '{value}'. Cần chuẩn YYYY-MM-DD.",
            code="INVALID_DATE_FORMAT",
        ) from exc


def infer_date_coverage(web_dates: Iterable[date], box_dates: Iterable[date]) -> DateCoverage:
    """Infer date coverage strictly from the parsed Date column values of both tables."""
    web_set = sorted(set(web_dates))
    box_set = sorted(set(box_dates))
    if not web_set:
        raise PeriodValidationError("Bảng Website Overview không có dữ liệu ngày hợp lệ.", code="EMPTY_WEB_DATES")
    if not box_set:
        raise PeriodValidationError("Bảng Box Rec Overview không có dữ liệu ngày hợp lệ.", code="EMPTY_BOX_DATES")

    common = sorted(set(web_set) & set(box_set))
    return DateCoverage(
        web_min=web_set[0],
        web_max=web_set[-1],
        box_min=box_set[0],
        box_max=box_set[-1],
        common_dates=common,
    )


def _format_week_span(start_d: date, end_d: date) -> str:
    if start_d.month == end_d.month and start_d.year == end_d.year:
        return f"{start_d:%d}–{end_d:%d/%m}"
    return f"{start_d:%d/%m}–{end_d:%d/%m}"


def build_period_labels(start_date: date, end_date: date) -> PeriodLabels:
    """Build dynamic Vietnamese period labels for tables, charts, narrative, and slides."""
    w1_start = start_date
    w1_end = start_date + timedelta(days=6)
    w2_start = start_date + timedelta(days=7)
    w2_end = end_date

    w1_label = f"Tuần 1 ({_format_week_span(w1_start, w1_end)})"
    w2_label = f"Tuần 2 ({_format_week_span(w2_start, w2_end)})"
    if start_date.year == end_date.year:
        full_label = f"{start_date:%d/%m} – {end_date:%d/%m/%Y}"
    else:
        full_label = f"{start_date:%d/%m/%Y} – {end_date:%d/%m/%Y}"
    slug = f"{start_date:%Y%m%d}_{end_date:%Y%m%d}"
    return PeriodLabels(
        w1_label=w1_label,
        w2_label=w2_label,
        full_label=full_label,
        slug=slug,
    )


def resolve_period(
    web_dates: Iterable[date],
    box_dates: Iterable[date],
    *,
    date_from: Optional[Union[str, date]] = None,
    date_to: Optional[Union[str, date]] = None,
    latest: bool = False,
) -> PeriodWindow:
    """Validate and resolve a strict 14-day Monday-to-Sunday comparison window."""
    web_set = set(web_dates)
    box_set = set(box_dates)
    coverage = infer_date_coverage(web_set, box_set)

    if latest and (date_from is not None or date_to is not None):
        raise PeriodValidationError(
            "Không được truyền đồng thời --latest và --from/--to.",
            code="CONFLICTING_PERIOD_ARGS",
            coverage=coverage,
        )
    if not latest and (date_from is None or date_to is None):
        raise PeriodValidationError(
            "Cần chỉ định --latest hoặc truyền đủ --from YYYY-MM-DD --to YYYY-MM-DD.",
            code="MISSING_PERIOD_ARGS",
            coverage=coverage,
        )

    if latest:
        if not coverage.common_dates:
            raise PeriodValidationError(
                f"Hai bảng không có ngày chung nào. Website: [{coverage.web_min}..{coverage.web_max}], "
                f"Box: [{coverage.box_min}..{coverage.box_max}].",
                code="NO_COMMON_DATES",
                coverage=coverage,
            )
        max_common = coverage.common_dates[-1]
        if max_common.weekday() == 6:
            end_date = max_common
        else:
            # Step back to the most recent Sunday strictly before max_common (never use system clock).
            end_date = max_common - timedelta(days=max_common.weekday() + 1)
        start_date = end_date - timedelta(days=13)
    else:
        assert date_from is not None and date_to is not None
        start_date = _coerce_date(date_from)
        end_date = _coerce_date(date_to)

        span_days = (end_date - start_date).days + 1
        if span_days != 14:
            raise PeriodValidationError(
                f"Kỳ báo cáo phải đúng 14 ngày liên tục (Thứ 2 → Chủ nhật). "
                f"Khoảng yêu cầu {start_date} → {end_date} có {span_days} ngày. "
                f"Vùng phủ dữ liệu hiện có: Website [{coverage.web_min}..{coverage.web_max}], "
                f"Box [{coverage.box_min}..{coverage.box_max}].",
                code="INVALID_SPAN_DAYS",
                coverage=coverage,
            )
        if start_date.weekday() != 0 or end_date.weekday() != 6:
            raise PeriodValidationError(
                f"Kỳ báo cáo bắt buộc căn Thứ 2 → Chủ nhật (không tự dịch ngày). "
                f"Ngày bắt đầu {start_date} là {WEEKDAY_NAMES_VI[start_date.weekday()]}, "
                f"ngày kết thúc {end_date} là {WEEKDAY_NAMES_VI[end_date.weekday()]}.",
                code="NOT_MON_TO_SUN",
                coverage=coverage,
            )

    expected_days = [start_date + timedelta(days=i) for i in range(14)]
    missing_web = [d.isoformat() for d in expected_days if d not in web_set]
    missing_box = [d.isoformat() for d in expected_days if d not in box_set]

    if missing_web or missing_box:
        missing_map: dict[str, list[str]] = {}
        parts = []
        if missing_web:
            missing_map["web"] = missing_web
            parts.append(f"Website thiếu {len(missing_web)} ngày: {', '.join(missing_web)}")
        if missing_box:
            missing_map["box"] = missing_box
            parts.append(f"Box Rec thiếu {len(missing_box)} ngày: {', '.join(missing_box)}")
        raise PeriodValidationError(
            f"Dữ liệu không đủ 14 ngày cho kỳ {start_date} → {end_date}. "
            + "; ".join(parts)
            + f". Vùng phủ thực tế trong cột Date: Website [{coverage.web_min}..{coverage.web_max}], "
            f"Box [{coverage.box_min}..{coverage.box_max}].",
            code="MISSING_DATES_IN_WINDOW",
            missing_dates=missing_map,
            coverage=coverage,
        )

    labels = build_period_labels(start_date, end_date)
    return PeriodWindow(
        start_date=start_date,
        end_date=end_date,
        w1_start=start_date,
        w1_end=start_date + timedelta(days=6),
        w2_start=start_date + timedelta(days=7),
        w2_end=end_date,
        labels=labels,
    )
