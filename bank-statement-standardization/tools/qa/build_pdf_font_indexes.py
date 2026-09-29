#!/usr/bin/env python3
"""从已枚举的字体文件离线构建发布索引；不从 PDF 正文累计猜测码表。"""

import argparse
import gzip
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "ymb-standardization-core/src"))
from ymb_standardization_core.readers.pdf.font_index import build_font_index


def build(catalog_path, output, reference_ids):
    from fontTools.ttLib import TTFont

    catalog_path, output = Path(catalog_path), Path(output)
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    selected = set(reference_ids)
    entries = [entry for entry in catalog["reference_candidates"]
               if entry["id"] in selected and entry["source"] != "pdf_embedded_cmap"]
    if not selected or {entry["id"] for entry in entries} != selected:
        raise ValueError("必须指定目录中存在的外部参考字体 ID")
    output.mkdir(parents=True, exist_ok=True)
    manifest_path = output / "manifest.json"
    previous = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    references = []
    for entry in entries:
        source = catalog_path.parent / entry["path"]
        if hashlib.sha256(source.read_bytes()).hexdigest() != entry["sha256"]:
            raise ValueError(f"font checksum mismatch: {entry['id']}")
        metadata = {key: entry[key] for key in ("id", "families", "source", "sha256", "version", "face")}
        metadata["source_url"] = entry.get("source_url")
        with TTFont(source, fontNumber=entry["face"]) as font:
            payload = build_font_index(font, metadata)
        raw = gzip.compress(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(), mtime=0)
        filename = entry["sha256"][:16] + f"-{entry['face']}.json.gz"
        (output / filename).write_bytes(raw)
        references.append({**metadata, "file": filename, "index_sha256": hashlib.sha256(raw).hexdigest()})
    scope = {key: value for key, value in catalog["scope"].items() if key != "source_matrix"}
    manifest = {"schema_version": 1, "scope": scope,
                "font_families": sorted({family for item in references for family in item["families"]}),
                "references": references}
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    # 清理旧清单登记、此次不再发布的索引，避免打包时混入未选字体。
    current_files = {item["file"] for item in references}
    for item in previous.get("references", []):
        filename = item["file"]
        if filename not in current_files and Path(filename).name == filename and filename.endswith(".json.gz"):
            (output / filename).unlink(missing_ok=True)
    return len(references)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--reference-id", action="append", required=True,
                        help="明确选择要发布的参考字体 ID；多份时重复传入")
    args = parser.parse_args()
    print(f"built {build(args.catalog, args.output, args.reference_id)} font indexes")
