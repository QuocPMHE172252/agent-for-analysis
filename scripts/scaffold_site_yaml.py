"""Scaffold a valid knowledge/sites/<site_id>.yaml draft directly from raw Metabase exports."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any, Optional, Sequence

import yaml

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from report_agent.data.local_provider import BoxRegistryClassifier, inspect_raw_export_files
from report_agent.schemas import SiteConfig

_SITE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_SIMPLE_PREFIX_RE = re.compile(r"^\^([A-Za-z0-9_-]+)\.\*\$$")
_AUX_KEYWORD_RE = re.compile(r"(boxcate|dongsukien|event|strip|cate_strip)", re.IGNORECASE)
_CATE_KEYWORD_RE = re.compile(r"(boxcate|cate|strip)", re.IGNORECASE)
_ALG_KEYWORD_RE = re.compile(r"(_per$|_per_|alg|foryou|recommend|personal)", re.IGNORECASE)
_STREAM_KEYWORD_RE = re.compile(r"stream", re.IGNORECASE)
_DEV_PC_TOKEN_RE = re.compile(r"(?:^|_)pc(?:_|$)", re.IGNORECASE)
_DEV_MOB_TOKEN_RE = re.compile(r"(?:^|_)(?:mob|mobile)(?:_|$)", re.IGNORECASE)


def _strip_detail_prefix(box_name: str, detail_pattern: str) -> str:
    m = _SIMPLE_PREFIX_RE.match(detail_pattern)
    if m:
        pref = m.group(1)
        if box_name.startswith(pref):
            return box_name[len(pref) :]
    return box_name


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


def build_scaffold_config_dict(
    site_id: str,
    inspection: dict[str, Any],
    *,
    display_name: Optional[str] = None,
    detail_pattern_override: Optional[str] = None,
) -> dict[str, Any]:
    """Build and validate a non-overlapping SiteConfig dictionary from raw export inspection."""
    clean_site_id = site_id.strip()
    if not _SITE_ID_RE.match(clean_site_id):
        raise ValueError(
            f"site_id không hợp lệ '{site_id}'. Bắt buộc khớp ^[a-z0-9][a-z0-9_-]*$ (không bắt đầu bằng '_')."
        )

    inferred = inspection.get("inferred_prefixes") or {}
    detail_pattern = detail_pattern_override or inferred.get("detail_pattern") or "^__unmatched_detail__$"
    home_pattern = inferred.get("home_pattern") or "^__unmatched_home__$"
    category_pattern = inferred.get("category_pattern") or "^__unmatched_cate__$"

    m_simple = _SIMPLE_PREFIX_RE.match(detail_pattern)
    detail_prefix_label = f"{m_simple.group(1)}*" if m_simple else detail_pattern
    detail_aux_fallback = (
        f"^{m_simple.group(1)}.*(boxcate|dongsukien|event|strip).*$"
        if m_simple
        else "^__unmatched_detail_aux__$"
    )

    domain_values = sorted(
        {
            str(d).strip()
            for d in (list(inspection.get("web_domains") or []) + list(inspection.get("box_domains") or []))
            if str(d).strip()
        }
    ) or [clean_site_id]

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
        stem = _strip_detail_prefix(box_name, detail_pattern)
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Tự động sinh file cấu hình knowledge/sites/<site_id>.yaml từ dữ liệu Metabase thô."
    )
    parser.add_argument("--site", required=True, help="Mã site_id (khớp ^[a-z0-9][a-z0-9_-]*$).")
    parser.add_argument("--display-name", default=None, help="Tên hiển thị của đầu báo.")
    parser.add_argument("--data-dir", default=None, help="Thư mục chứa file Website & Box Rec (.xlsx/.csv).")
    parser.add_argument("--web-file", nargs="+", default=None, help="Danh sách file Website Overview.")
    parser.add_argument("--box-file", nargs="+", default=None, help="Danh sách file Box Rec Overview.")
    parser.add_argument("--detail-pattern", default=None, help="Ghi đè regex tiền tố box Detail nếu cần.")
    parser.add_argument("--out", default=None, help="Đường dẫn YAML đầu ra (mặc định: knowledge/sites/<site>.yaml).")
    parser.add_argument("--overwrite", action="store_true", help="Cho phép ghi đè nếu file YAML đã tồn tại.")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.data_dir is None and args.web_file is None and args.box_file is None:
        print("Lỗi: cần truyền --data-dir hoặc cặp --web-file & --box-file.", file=sys.stderr)
        return 2

    try:
        inspection = inspect_raw_export_files(
            data_dir=args.data_dir,
            web_files=args.web_file,
            box_files=args.box_file,
        )
        cfg_dict = build_scaffold_config_dict(
            args.site,
            inspection,
            display_name=args.display_name,
            detail_pattern_override=args.detail_pattern,
        )
    except Exception as exc:
        print(f"[SCAFFOLD ERROR] {exc}", file=sys.stderr)
        return 1

    out_path = Path(args.out) if args.out else (ROOT / "knowledge" / "sites" / f"{args.site.strip()}.yaml")
    if out_path.exists() and not args.overwrite:
        print(
            f"[SCAFFOLD ERROR] File '{out_path}' đã tồn tại. Truyền --overwrite nếu muốn ghi đè.",
            file=sys.stderr,
        )
        return 1

    out_path.parent.mkdir(parents=True, exist_ok=True)
    header = (
        f"# {cfg_dict['metadata']['site_display_name']} — Auto-scaffolded SiteConfig\n"
        "# Kiểm tra lại display_name, short_name, source_type và role (related_btv / related_alg nếu có).\n\n"
    )
    yaml_body = yaml.safe_dump(cfg_dict, allow_unicode=True, sort_keys=False, width=120)
    out_path.write_text(header + yaml_body, encoding="utf-8")

    print(f"Đã tạo cấu hình hợp lệ: {out_path}")
    print(
        f"  site_id={cfg_dict['metadata']['site_id']} | domains={cfg_dict['metadata']['domain_values']} | "
        f"detail_boxes={len(cfg_dict['registry']['boxes'])} | "
        f"cross_device_pc={len(cfg_dict['registry']['cross_device_known']['pc_patterns'])} | "
        f"cross_device_mob={len(cfg_dict['registry']['cross_device_known']['mob_patterns'])}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
