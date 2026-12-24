"""Reusable SiteConfig scaffolding helpers (usable from both src/ and scripts/)."""

from __future__ import annotations

import re
from typing import Any, Optional, Sequence

import pandas as pd

from report_agent.data.local_provider import BoxRegistryClassifier
from report_agent.schemas import SiteConfig
from report_agent.store.transform_schemas import RawTransformSpec

_SITE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_SIMPLE_PREFIX_RE = re.compile(r"^\^([A-Za-z0-9_-]+)\.\*\$$")
_AUX_KEYWORD_RE = re.compile(r"(boxcate|dongsukien|event|strip|cate_strip)", re.IGNORECASE)
_CATE_KEYWORD_RE = re.compile(r"(boxcate|cate|strip)", re.IGNORECASE)
_ALG_KEYWORD_RE = re.compile(r"(_per$|_per_|alg|foryou|recommend|personal)", re.IGNORECASE)
_STREAM_KEYWORD_RE = re.compile(r"stream", re.IGNORECASE)
_DEV_PC_TOKEN_RE = re.compile(r"(?:^|_)pc(?:_|$)", re.IGNORECASE)
_DEV_MOB_TOKEN_RE = re.compile(r"(?:^|_)(?:mob|mobile)(?:_|$)", re.IGNORECASE)


def _strip_detail_prefix(box_name: str, detail_patterns: Sequence[str]) -> str:
    for pat in detail_patterns:
        m = _SIMPLE_PREFIX_RE.match(pat)
        if m:
            pref = m.group(1)
            if box_name.startswith(pref):
                return box_name[len(pref) :]
    return box_name


def _combine_detail_patterns(patterns: Sequence[str]) -> tuple[str, list[str]]:
    cleaned = [str(p).strip() for p in patterns if str(p).strip()]
    if not cleaned:
        return "^__unmatched_detail__$", ["^__unmatched_detail__$"]
    if len(cleaned) == 1:
        # Validate regex early
        re.compile(cleaned[0])
        return cleaned[0], cleaned
    # Validate each pattern individually, then combine via anchored alternation ^(...)$
    bodies: list[str] = []
    for p in cleaned:
        re.compile(p)
        body = p
        if body.startswith("^"):
            body = body[1:]
        if body.endswith("$") and not body.endswith(r"\$"):
            body = body[:-1]
        bodies.append(f"(?:{body})")
    combined = "^(?:" + "|".join(bodies) + ")$"
    re.compile(combined)
    return combined, cleaned


def _detect_native_device_and_stem(stem: str) -> tuple[Optional[str], str]:
    has_pc = bool(_DEV_PC_TOKEN_RE.search(stem))
    has_mob = bool(_DEV_MOB_TOKEN_RE.search(stem))
    if has_pc and not has_mob:
        cleaned = re.sub(r"(?:^|_)pc(?=_|$)", "_", stem, flags=re.IGNORECASE)
        return "pc", cleaned.strip("_") or stem
    if has_mob and not has_pc:
        cleaned = re.sub(r"(?:^|_)(?:mob|mobile)(?=_|$)", "_", stem, flags=re.IGNORECASE)
        return "mob", cleaned.strip("_") or stem
    return None, stem


def _slugify_box_id(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_")
    return slug or "detail_box"


def _humanize_box_name(box_id: str) -> str:
    parts = [p for p in box_id.split("_") if p]
    if not parts:
        return box_id
    return " ".join(p.upper() if p in {"alg", "btv", "pc", "mob"} else p.capitalize() for p in parts)


def _build_default_thresholds() -> dict[str, Any]:
    return {
        "ctr_good": 2.0,
        "ctp_good": 10.0,
        "near_threshold_margin_pct": 3.0,
        "min_clicks_for_depth": 30,
        "exposure_matched_max_diff_pct": 10.0,
        "baseline_flat_threshold_pct": 1.5,
        "growth_ratio_min_abs_pv_wow_pct": 1.0,
        "mover_min_abs_contrib_pp": 0.5,
        "waste_view_min_share_pct": 5.0,
        "waste_view_max_efficiency": 0.25,
        "material_wow_pct": 5.0,
        "min_volume_for_wow": {
            "pc": {"min_click_per_day": 50, "min_click_w1": 350, "caution_click_per_day": 150},
            "mob": {"min_click_per_day": 50, "min_click_w1": 350, "caution_click_per_day": 150},
        },
        "quality_gate_limits": {
            "unmapped_view_fail": 3.0,
            "unmapped_view_warn": 0.5,
            "unmapped_click_fail": 2.0,
            "cross_device_view_warn": 5.0,
            "cross_device_click_warn": 3.0,
            "other_site_click_warn": 2.0,
            "others_user_share_warn_pct": 30.0,
            "others_duration_warn_sec": 30.0,
            "nan_click_view_fail": 1000,
            "nan_click_low_ctr_view_fail": 10000,
            "nan_click_low_ctr_patterns": [],
            "last_day_drop_warn": 0.50,
            "row_inequality_tolerance_pct": 0.0,
        },
    }


def _build_default_levers() -> list[dict[str, Any]]:
    return [
        {
            "lever_id": "generic_negative_mover_review",
            "finding_types": ["mover_contrib", "detail_vs_baseline"],
            "device_scope": "both",
            "mover_directions": ["negative"],
            "title": "Rà soát các box suy giảm đóng góp lớn",
            "action": (
                "Đối chiếu nhật ký thuật toán đề xuất, độ tươi bài viết và tỷ lệ hiển thị của các box giảm sâu "
                "để tách bạch biến động nội tại với traffic nền."
            ),
            "constraints": [
                "Chỉ kết luận trên dữ liệu thực đo [DATA]; không suy diễn vị trí giao diện khi UI ở trạng thái unknown."
            ],
            "evidence_tag": "[DATA]",
        },
        {
            "lever_id": "generic_waste_view_review",
            "finding_types": ["waste_view"],
            "device_scope": "both",
            "title": "Tối ưu nhóm box tỷ trọng View cao nhưng hiệu suất thấp",
            "action": (
                "Đánh giá lại mức độ phù hợp nội dung hoặc tinh gọn các cụm box có hiệu suất chuyển đổi click/view thấp "
                "để ưu tiên không gian cho box chủ lực."
            ),
            "constraints": ["Theo dõi song song tác động lên tổng click trang chi tiết."],
            "evidence_tag": "[DATA]",
        },
        {
            "lever_id": "generic_spike_day_check",
            "finding_types": ["mover_single_day_dominated", "box_weekday_outlier"],
            "device_scope": "both",
            "title": "Kiểm định nhiễu ngày đột biến trước khi điều chỉnh",
            "action": (
                "Tách riêng các ngày có biến động cục bộ theo cặp cùng-thứ và kiểm tra leave-one-pair-out WoW "
                "trước khi thay đổi trọng số phân phối."
            ),
            "constraints": ["Không dùng các từ khẳng định xu hướng bền vững khi robust=False."],
            "evidence_tag": "[DATA]",
        },
    ]


def _build_default_forbidden_patterns() -> list[dict[str, str]]:
    return [
        {
            "id": "no_user_pct_on_box",
            "pattern": "(%\\s*người dùng|tỷ lệ người dùng độc nhất|người dùng độc nhất)",
            "scope": "all",
            "reason": "Chỉ số User View/Click cấp box là user-box-days (cộng dồn qua box và ngày), không phải unique user 14 ngày.",
        },
        {
            "id": "no_item_level_dedup_as_data",
            "pattern": "(trùng bài|lặp bài|cùng sự kiện|trùng nội dung|tin tức trùng)",
            "scope": "data_claim",
            "reason": "Dữ liệu export cấp box không có ID bài viết nên không được khẳng định trùng bài ở mức [DATA].",
        },
        {
            "id": "no_strength_words_unrobust",
            "pattern": "\\b(tăng mạnh|giảm mạnh|duy nhất|vững|áp đảo)\\b",
            "scope": "unrobust_claim",
            "reason": "Khi robust=False (lệch do 1 ngày đột biến hoặc đổi dấu khi bỏ 1 cặp cùng-thứ), cấm dùng từ khẳng định mạnh.",
        },
        {
            "id": "no_unknown_ui_claims",
            "pattern": "(dải\\s*\\d*\\s*banner|banner\\s*QC|tầng\\s*\\d+|giữa thân bài|dưới bình luận|funnel drop)",
            "scope": "mob_claim",
            "reason": "Sơ đồ UI ở trạng thái unknown; cấm mọi nhận định về vị trí UI, funnel drop và banner QC.",
        },
    ]


def _infer_prefix_from_names(box_names: Sequence[str], token: str) -> Optional[str]:
    """Infer a simple '^<prefix><token>.*$' regex when box names share a prefix around token."""
    prefixes: set[str] = set()
    needle = token.lower()
    for bn in box_names:
        low = bn.lower()
        idx = low.find(needle)
        if idx >= 0:
            pref = bn[: idx + len(token)]
            if re.match(r"^[A-Za-z0-9_-]+$", pref):
                prefixes.add(pref)
    if len(prefixes) == 1:
        only = next(iter(prefixes))
        return f"^{only}.*$"
    return None


def inspect_transformed_dataframes(
    *,
    website_df: Optional[pd.DataFrame] = None,
    box_df: Optional[pd.DataFrame] = None,
) -> dict[str, Any]:
    """Build an inspection dict from transformed in-memory canonical DataFrames."""
    web_domains: list[str] = []
    if website_df is not None and not website_df.empty and "Domain" in website_df.columns:
        web_domains = sorted(
            {str(d).strip() for d in website_df["Domain"].dropna().unique().tolist() if str(d).strip()}
        )

    box_domains: list[str] = []
    boxes_summary: list[dict[str, Any]] = []
    all_box_names: list[str] = []
    if box_df is not None and not box_df.empty and "Box Name" in box_df.columns:
        if "Domain" in box_df.columns:
            box_domains = sorted(
                {str(d).strip() for d in box_df["Domain"].dropna().unique().tolist() if str(d).strip()}
            )
        work = box_df.copy()
        work["_box_name"] = work["Box Name"].astype(str).str.strip()
        work["_device"] = (
            work["Type"].astype(str).str.strip() if "Type" in work.columns else "pc"
        )
        work["_views"] = (
            pd.to_numeric(work["Total View"], errors="coerce").fillna(0.0)
            if "Total View" in work.columns
            else 0.0
        )
        work["_clicks"] = (
            pd.to_numeric(work["Total Click"], errors="coerce").fillna(0.0)
            if "Total Click" in work.columns
            else 0.0
        )
        for bn, grp in work.groupby("_box_name", sort=True):
            if not bn:
                continue
            all_box_names.append(bn)
            devs = sorted({d for d in grp["_device"].tolist() if d in {"pc", "mob"}})
            boxes_summary.append(
                {
                    "box_name": bn,
                    "devices": devs,
                    "total_view": float(grp["_views"].sum()),
                    "total_click": float(grp["_clicks"].sum()),
                }
            )

    inferred_prefixes = {
        "detail_pattern": _infer_prefix_from_names(all_box_names, "_detail_"),
        "home_pattern": _infer_prefix_from_names(all_box_names, "_home_"),
        "category_pattern": _infer_prefix_from_names(all_box_names, "_cate_"),
    }
    return {
        "web_domains": web_domains,
        "box_domains": box_domains,
        "boxes_summary": boxes_summary,
        "inferred_prefixes": inferred_prefixes,
    }


def _extract_domains_from_transform_spec(spec: RawTransformSpec) -> set[str]:
    """Collect explicit static Domain defaults declared on a RawTransformSpec."""
    domains: set[str] = set()
    for tspec in (spec.website, spec.box_rec):
        if tspec is not None and tspec.defaults:
            dom = tspec.defaults.get("Domain")
            if dom is not None and str(dom).strip():
                domains.add(str(dom).strip())
    return domains


def build_scaffold_config_dict(
    site_id: str,
    inspection: Optional[dict[str, Any]] = None,
    *,
    website_df: Optional[pd.DataFrame] = None,
    box_df: Optional[pd.DataFrame] = None,
    display_name: Optional[str] = None,
    detail_pattern_override: Optional[str] = None,
    detail_patterns: Optional[Sequence[str]] = None,
    transform_spec: Optional[RawTransformSpec] = None,
) -> dict[str, Any]:
    """Build and validate a non-overlapping SiteConfig dictionary.

    Accepts either a precomputed ``inspection`` dict (from
    ``inspect_raw_export_files``) or transformed in-memory ``website_df`` /
    ``box_df`` DataFrames.
    """
    clean_site_id = site_id.strip()
    if not _SITE_ID_RE.match(clean_site_id):
        raise ValueError(
            f"site_id không hợp lệ '{site_id}'. Bắt buộc khớp ^[a-z0-9][a-z0-9_-]*$ (không bắt đầu bằng '_')."
        )

    if inspection is None:
        if website_df is None and box_df is None:
            raise ValueError("Cần truyền inspection dict hoặc ít nhất một trong website_df / box_df.")
        inspection = inspect_transformed_dataframes(website_df=website_df, box_df=box_df)

    inferred = inspection.get("inferred_prefixes") or {}
    hint_patterns: list[str] = []
    if detail_patterns:
        hint_patterns.extend(str(p).strip() for p in detail_patterns if str(p).strip())
    elif detail_pattern_override and detail_pattern_override.strip():
        hint_patterns.append(detail_pattern_override.strip())

    if hint_patterns:
        detail_pattern, strip_patterns = _combine_detail_patterns(hint_patterns)
    else:
        fallback_pat = inferred.get("detail_pattern") or "^__unmatched_detail__$"
        detail_pattern, strip_patterns = _combine_detail_patterns([fallback_pat])

    home_pattern = inferred.get("home_pattern") or "^__unmatched_home__$"
    category_pattern = inferred.get("category_pattern") or "^__unmatched_cate__$"

    m_simple = _SIMPLE_PREFIX_RE.match(detail_pattern)
    detail_prefix_label = f"{m_simple.group(1)}*" if m_simple else detail_pattern
    detail_aux_fallback = (
        f"^{m_simple.group(1)}.*(boxcate|dongsukien|event|strip).*$"
        if m_simple
        else "^__unmatched_detail_aux__$"
    )

    observed_domains = sorted(
        {
            str(d).strip()
            for d in (list(inspection.get("web_domains") or []) + list(inspection.get("box_domains") or []))
            if str(d).strip()
        }
    )
    spec_domains = _extract_domains_from_transform_spec(transform_spec) if transform_spec is not None else set()
    if spec_domains and observed_domains:
        obs_lower = {d.lower() for d in observed_domains}
        spec_lower = {d.lower() for d in spec_domains}
        if not (obs_lower & spec_lower):
            raise ValueError(
                f"Domain trong dữ liệu ({observed_domains}) không khớp defaults.Domain "
                f"trong RawTransformSpec ({sorted(spec_domains)})."
            )
    domain_values = observed_domains or sorted(spec_domains) or [clean_site_id]

    labels = {
        "home": "Home",
        "detail_rec": "Box rec ở Detail",
        "category": "Category",
        "detail_aux": "Box phụ ở Detail",
        "other_site": "Other_Site",
    }

    detail_re = re.compile(detail_pattern)
    detail_items = [
        item
        for item in (inspection.get("boxes_summary") or [])
        if detail_re.match(str(item.get("box_name") or ""))
    ]
    if not detail_items:
        raise ValueError(f"Không tìm thấy box nào khớp detail_pattern={detail_pattern!r} trong dữ liệu đầu vào.")

    grouped_entries: dict[str, dict[str, Any]] = {}
    cd_pc_patterns: list[str] = []
    cd_mob_patterns: list[str] = []
    assigned_pc: set[str] = set()
    assigned_mob: set[str] = set()

    for item in detail_items:
        box_name = str(item["box_name"])
        observed_devs = {str(d) for d in (item.get("devices") or []) if str(d) in {"pc", "mob"}}
        stem = _strip_detail_prefix(box_name, strip_patterns)
        native_dev, base_stem = _detect_native_device_and_stem(stem)
        box_id = _slugify_box_id(base_stem)
        anchored_pat = f"^{re.escape(box_name)}$"

        if box_id not in grouped_entries:
            is_aux = bool(_AUX_KEYWORD_RE.search(box_name))
            if is_aux:
                group = "other_detail"
                source_type = "category_strip" if _CATE_KEYWORD_RE.search(box_name) else "editorial_event"
                c3_group = labels["detail_aux"]
            else:
                group = "rec"
                if _STREAM_KEYWORD_RE.search(box_name):
                    source_type = "stream"
                elif _ALG_KEYWORD_RE.search(stem):
                    source_type = "alg"
                else:
                    source_type = "btv"
                c3_group = labels["detail_rec"]

            pretty = _humanize_box_name(box_id)
            grouped_entries[box_id] = {
                "box_id": box_id,
                "display_name": pretty,
                "short_name": pretty,
                "pc_patterns": [],
                "mob_patterns": [],
                "role": None,
                "source_type": source_type,
                "group": group,
                "table_bucket": box_id,
                "chart3_group": c3_group,
                "exit_semantics": "normal",
                "_total_click": 0.0,
                "_total_view": 0.0,
            }

        entry = grouped_entries[box_id]
        entry["_total_click"] += float(item.get("total_click") or 0.0)
        entry["_total_view"] += float(item.get("total_view") or 0.0)

        if native_dev == "pc":
            if anchored_pat not in assigned_pc:
                entry["pc_patterns"].append(anchored_pat)
                assigned_pc.add(anchored_pat)
            if "mob" in observed_devs and anchored_pat not in assigned_mob:
                cd_mob_patterns.append(anchored_pat)
                assigned_mob.add(anchored_pat)
        elif native_dev == "mob":
            if anchored_pat not in assigned_mob:
                entry["mob_patterns"].append(anchored_pat)
                assigned_mob.add(anchored_pat)
            if "pc" in observed_devs and anchored_pat not in assigned_pc:
                cd_pc_patterns.append(anchored_pat)
                assigned_pc.add(anchored_pat)
        else:
            if ("pc" in observed_devs or not observed_devs) and anchored_pat not in assigned_pc:
                entry["pc_patterns"].append(anchored_pat)
                assigned_pc.add(anchored_pat)
            if ("mob" in observed_devs or not observed_devs) and anchored_pat not in assigned_mob:
                entry["mob_patterns"].append(anchored_pat)
                assigned_mob.add(anchored_pat)

    ordered_entries = sorted(
        grouped_entries.values(),
        key=lambda e: (0 if e["group"] == "rec" else 1, -e["_total_click"], -e["_total_view"], e["box_id"]),
    )
    boxes_out: list[dict[str, Any]] = []
    for idx, entry in enumerate(ordered_entries, start=1):
        entry.pop("_total_click", None)
        entry.pop("_total_view", None)
        entry["display_order_pc"] = idx
        entry["display_order_mob"] = idx
        boxes_out.append(entry)

    site_display = (display_name.strip() if display_name and display_name.strip() else f"Báo {clean_site_id}")
    cfg_dict: dict[str, Any] = {
        "metadata": {
            "site_id": clean_site_id,
            "site_display_name": site_display,
            "domain_values": domain_values,
            "detail_prefix_label": detail_prefix_label,
            "layout_version": "pc_unknown_mob_unknown",
            "valid_from": "2026-01-01",
            "valid_to": None,
        },
        "devices": {"pc": "PC (Desktop)", "mob": "Mobile Web"},
        "registry": {
            "cross_device_policy": "separate",
            "cross_device_table_min_view_share_pct": 0.5,
            "boxes": boxes_out,
            "cross_device_known": {
                "table_bucket": "cross_device_known",
                "chart3_group": labels["detail_rec"],
                "pc_patterns": cd_pc_patterns,
                "mob_patterns": cd_mob_patterns,
            },
            "special_unmapped_detail": [],
            "chart3_prefixes": {
                "home_pattern": home_pattern,
                "category_pattern": category_pattern,
                "detail_pattern": detail_pattern,
                "detail_aux_fallback_pattern": detail_aux_fallback,
                "labels": labels,
            },
        },
        "ui_layout": {
            "pc": {
                "status": "unknown",
                "source_doc": None,
                "tiers": [],
                "ad_band": None,
                "funnel_pairs": [],
                "conditional_notes": [],
                "allow_layout_claims": False,
                "allow_funnel_claims": False,
                "allow_ad_band_claims": False,
                "notes": "Chưa có sơ đồ UI PC Detail Page; tắt toàn bộ nhận định vị trí hiển thị, funnel drop và banner QC.",
            },
            "mob": {
                "status": "unknown",
                "allow_layout_claims": False,
                "allow_funnel_claims": False,
                "allow_ad_band_claims": False,
                "notes": "Chưa có sơ đồ UI Mobile Detail Page; chỉ đánh giá trên dữ liệu thực đo [DATA].",
            },
        },
        "thresholds": _build_default_thresholds(),
        "rating_overrides": [],
        "lever_rules": _build_default_levers(),
        "forbidden_claim_patterns": _build_default_forbidden_patterns(),
        "qa_whitelist_patterns": [],
        "footnotes": {},
    }

    validated = SiteConfig.model_validate(cfg_dict)
    classifier = BoxRegistryClassifier(validated)
    for item in inspection.get("boxes_summary") or []:
        bn = str(item["box_name"])
        for dev in item.get("devices") or []:
            if dev in {"pc", "mob"}:
                bucket, _ = classifier.classify(bn, dev)
                if detail_re.match(bn) and bucket == "unmapped_detail":
                    raise ValueError(f"Box detail '{bn}' ({dev}) vẫn rơi vào unmapped_detail sau khi scaffold.")
    return cfg_dict
