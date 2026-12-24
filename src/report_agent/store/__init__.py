"""CSV-backed multi-period data store for Pivot A (Phase 1-Lite)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from report_agent.store.ingest import build_box_daily, build_site_daily, ingest_to_csv
    from report_agent.store.repository import (
        DEFAULT_STORE_ROOT,
        get_coverage,
        get_store_dir,
        load_box_daily,
        load_site_daily,
    )
    from report_agent.store.schema import (
        BOX_DAILY_COLUMNS,
        BOX_DAILY_DEDUP_KEY,
        SITE_DAILY_COLUMNS,
        SITE_DAILY_DEDUP_KEY,
        IngestReport,
        StoreCoverage,
    )

_EXPORTS = {
    "build_box_daily": ("report_agent.store.ingest", "build_box_daily"),
    "build_site_daily": ("report_agent.store.ingest", "build_site_daily"),
    "ingest_to_csv": ("report_agent.store.ingest", "ingest_to_csv"),
    "DEFAULT_STORE_ROOT": ("report_agent.store.repository", "DEFAULT_STORE_ROOT"),
    "get_coverage": ("report_agent.store.repository", "get_coverage"),
    "get_store_dir": ("report_agent.store.repository", "get_store_dir"),
    "load_box_daily": ("report_agent.store.repository", "load_box_daily"),
    "load_site_daily": ("report_agent.store.repository", "load_site_daily"),
    "BOX_DAILY_COLUMNS": ("report_agent.store.schema", "BOX_DAILY_COLUMNS"),
    "BOX_DAILY_DEDUP_KEY": ("report_agent.store.schema", "BOX_DAILY_DEDUP_KEY"),
    "SITE_DAILY_COLUMNS": ("report_agent.store.schema", "SITE_DAILY_COLUMNS"),
    "SITE_DAILY_DEDUP_KEY": ("report_agent.store.schema", "SITE_DAILY_DEDUP_KEY"),
    "IngestReport": ("report_agent.store.schema", "IngestReport"),
    "StoreCoverage": ("report_agent.store.schema", "StoreCoverage"),
}


def __getattr__(name: str):
    if name in _EXPORTS:
        import importlib

        mod_name, attr_name = _EXPORTS[name]
        module = importlib.import_module(mod_name)
        value = getattr(module, attr_name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = list(_EXPORTS.keys())
