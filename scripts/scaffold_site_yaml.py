"""CLI wrapper to scaffold knowledge/sites/<site_id>.yaml from raw exports or a RawTransformSpec."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Optional, Sequence

import yaml

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from report_agent.data.local_provider import inspect_raw_export_files
from report_agent.store.scaffold import build_scaffold_config_dict
from report_agent.store.transform import execute_transform
from report_agent.store.transform_schemas import RawTransformSpec


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Tự động sinh file cấu hình knowledge/sites/<site_id>.yaml từ dữ liệu Metabase thô hoặc RawTransformSpec."
    )
    parser.add_argument("--site", required=True, help="Mã site_id (khớp ^[a-z0-9][a-z0-9_-]*$).")
    parser.add_argument("--display-name", default=None, help="Tên hiển thị của đầu báo.")
    parser.add_argument("--data-dir", default=None, help="Thư mục chứa file Website & Box Rec (.xlsx/.csv).")
    parser.add_argument("--web-file", nargs="+", default=None, help="Danh sách file Website Overview.")
    parser.add_argument("--box-file", nargs="+", default=None, help="Danh sách file Box Rec Overview.")
    parser.add_argument(
        "--transform",
        default=None,
        help="Đường dẫn YAML RawTransformSpec để chạy transform in-memory trước khi scaffold.",
    )
    parser.add_argument(
        "--detail-pattern",
        action="append",
        default=None,
        help="Ghi đè regex tiền tố box Detail (có thể truyền lặp lại nhiều lần).",
    )
    parser.add_argument("--out", default=None, help="Đường dẫn YAML đầu ra (mặc định: knowledge/sites/<site>.yaml).")
    parser.add_argument("--overwrite", action="store_true", help="Cho phép ghi đè nếu file YAML đã tồn tại.")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if (
        args.transform is None
        and args.data_dir is None
        and args.web_file is None
        and args.box_file is None
    ):
        print("Lỗi: cần truyền --transform hoặc --data-dir hoặc cặp --web-file & --box-file.", file=sys.stderr)
        return 2

    try:
        if args.transform is not None:
            transform_path = Path(args.transform)
            if not transform_path.exists():
                raise FileNotFoundError(f"Không tìm thấy file RawTransformSpec: {transform_path}")
            raw_spec = yaml.safe_load(transform_path.read_text(encoding="utf-8"))
            spec = RawTransformSpec.model_validate(raw_spec)
            data_root = Path(args.data_dir) if args.data_dir is not None else (ROOT / "data")
            tx_result = execute_transform(spec, data_root=data_root)
            if not tx_result.report.ok:
                raise ValueError(
                    "RawTransformSpec thất bại khi chạy thử: " + "; ".join(tx_result.report.errors)
                )
            cfg_dict = build_scaffold_config_dict(
                args.site,
                website_df=tx_result.website_df,
                box_df=tx_result.box_df,
                display_name=args.display_name,
                detail_patterns=args.detail_pattern,
                transform_spec=spec,
            )
        else:
            inspection = inspect_raw_export_files(
                data_dir=args.data_dir,
                web_files=args.web_file,
                box_files=args.box_file,
            )
            cfg_dict = build_scaffold_config_dict(
                args.site,
                inspection,
                display_name=args.display_name,
                detail_patterns=args.detail_pattern,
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
