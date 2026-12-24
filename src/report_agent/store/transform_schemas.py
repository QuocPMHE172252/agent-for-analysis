"""Pydantic schemas for declarative raw data transformation specs."""

from __future__ import annotations

from typing import Any, Optional, Union

from pydantic import BaseModel, ConfigDict, Field


class TableSourceSpec(BaseModel):
    """Input source specification for a single logical table (website or box_rec)."""

    model_config = ConfigDict(extra="forbid")

    files: list[str]
    sheet_name: Optional[Union[str, int]] = None
    header_row: int = 0
    skip_footer: int = 0
    delimiter: Optional[str] = None


class ComputedColumnRule(BaseModel):
    """Rule to derive or overwrite a target column via a safe scalar expression."""

    model_config = ConfigDict(extra="forbid")

    target_col: str
    expr: str


class AggregateSpec(BaseModel):
    """Optional roll-up configuration to aggregate finer-grain rows to daily grain."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    sum_cols: list[str] = Field(default_factory=list)
    weighted_avg_cols: dict[str, str] = Field(default_factory=dict)


class TableTransformSpec(BaseModel):
    """Declarative transform pipeline for a single table.

    Note: ``column_map`` is strictly one-way: ``raw_col_name -> canonical_col_name``.
    """

    model_config = ConfigDict(extra="forbid")

    source: TableSourceSpec
    filters: list[str] = Field(default_factory=list)
    column_map: dict[str, str] = Field(default_factory=dict)
    value_maps: dict[str, dict[str, str]] = Field(default_factory=dict)
    case_insensitive: bool = True
    date_format: Optional[str] = None
    computed_columns: list[ComputedColumnRule] = Field(default_factory=list)
    defaults: dict[str, Any] = Field(default_factory=dict)
    aggregate: Optional[AggregateSpec] = None


class RawTransformSpec(BaseModel):
    """Top-level declarative transform recipe for a site's raw export files."""

    model_config = ConfigDict(extra="forbid")

    site_id: str
    version: int = 1
    description: str = ""
    website: Optional[TableTransformSpec] = None
    box_rec: Optional[TableTransformSpec] = None
