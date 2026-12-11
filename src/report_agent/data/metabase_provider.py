"""Metabase REST API provider stub (deferred to Phase 2)."""

from __future__ import annotations

from datetime import date
from typing import Optional, Union

from report_agent.data.base import DataProvider, LoadedDataset
from report_agent.schemas import DateCoverage

_PHASE2_MSG = (
    "MetabaseProvider chưa triển khai trong Sprint 7 ngày (Phase 2). "
    "Hãy dùng LocalDataProvider với file .xlsx/.csv export từ Metabase."
)


class MetabaseProvider(DataProvider):
    """Phase 2 stub for direct Metabase Saved Question ingestion."""

    def __init__(
        self,
        url: str = "",
        api_key: str = "",
        web_card_id: Optional[int] = None,
        box_card_id: Optional[int] = None,
    ) -> None:
        self.url = url
        self.api_key = api_key
        self.web_card_id = web_card_id
        self.box_card_id = box_card_id

    def get_date_coverage(self) -> DateCoverage:
        raise NotImplementedError(_PHASE2_MSG)

    def load(
        self,
        *,
        date_from: Optional[Union[str, date]] = None,
        date_to: Optional[Union[str, date]] = None,
        latest: bool = False,
        verify_strict: bool = False,
    ) -> LoadedDataset:
        raise NotImplementedError(_PHASE2_MSG)
