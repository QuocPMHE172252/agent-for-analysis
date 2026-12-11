"""Abstract DataProvider interface and LoadedDataset container."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date
from typing import Optional, Union

import pandas as pd

from report_agent.schemas import DataQualityReport, DateCoverage, PeriodWindow


@dataclass
class LoadedDataset:
    """Validated and enriched dataset ready for the deterministic analytics engine."""

    site_id: str
    web_df: pd.DataFrame
    web_others_df: pd.DataFrame
    box_df: pd.DataFrame
    period: PeriodWindow
    quality_report: DataQualityReport


class DataProvider(ABC):
    """Abstract interface for data providers (Local files in V3; Metabase API in Phase 2)."""

    @abstractmethod
    def get_date_coverage(self) -> DateCoverage:
        """Return the available [min, max] date coverage from data contents."""

    @abstractmethod
    def load(
        self,
        *,
        date_from: Optional[Union[str, date]] = None,
        date_to: Optional[Union[str, date]] = None,
        latest: bool = False,
        verify_strict: bool = False,
    ) -> LoadedDataset:
        """Load, validate against all quality gates, and return a 14-day LoadedDataset."""
