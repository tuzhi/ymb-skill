#!/usr/bin/env python3
"""Compare one file with support_matrix peers for a reader fingerprint."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


from inspect_fingerprint import _load_support_rows, _read_result, _support_paths


def _read_rows(repo_root: Path, path: Path):
    result = _read_result(repo_root, path)
    return result.kind, result.rows, result.route_info


def _signature(rows: list) -> dict:
    first_rows = [[str(cell or "").strip() for cell in row] for row in rows[:5]]
    header_guess = []
    for row in first_rows:
        if sum(1 for cell in row if cell) >= 3:
            header_guess = row
            break
    non_empty_counts = [sum(1 for cell in row if cell) for row in first_rows]
    return {
        "row_count": len(rows),
        "header_guess": header_guess,
        "first_rows": first_rows,
        "non_empty_counts": non_empty_counts,
    }


def _compatibility(target: dict, peer: dict) -> dict:
    target_header = target.get("header_guess") or []
    peer_header = peer.get("header_guess") or []
    same_header = target_header == peer_header
    shared = sorted(set(target_header) & set(peer_header))
    missing_from_peer = [item for item in target_header if item not in peer_header]
    extra_in_peer = [item for item in peer_header if item not in target_header]
    return {
        "same_header": same_header,
        "shared_header_count": len(shared),
        "missing_from_peer": missing_from_peer,
        "extra_in_peer": extra_in_peer,
    }


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare a target file with support_matrix peers")
    parser.add_argument("--repo-root", default=".")
    parser.add_argument("--file", required=True)
    parser.add_argument("--fingerprint-id", required=True, help="Fingerprint id to compare")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--support-matrix", help="指定 support_matrix.xlsx")
    parser.add_argument("--testdata-root", help="支持矩阵样本根目录")
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    file_path = Path(args.file)
    if not file_path.is_absolute():
        file_path = repo_root / file_path
    testdata_root, matrix_path = _support_paths(repo_root, args.testdata_root, args.support_matrix)
    if not matrix_path.is_file():
        parser.error(f"支持矩阵不存在，请指定 --support-matrix：{matrix_path}")
    if args.limit < 1:
        parser.error("--limit 必须大于 0")

    kind, rows, route_info = _read_rows(repo_root, file_path)
    target_sig = _signature(rows)
    peers = []
    for row in _load_support_rows(matrix_path):
        row_fingerprint_id = row.get("fingerprint_id") or row.get("router类")
        if row_fingerprint_id != args.fingerprint_id:
            continue
        if row.get("测试结果") and row.get("测试结果") != "PASS":
            continue
        peer_path = testdata_root / row.get("文件路径", "")
        if peer_path.suffix.lower() != file_path.suffix.lower() or not peer_path.exists():
            continue
        peer_kind, peer_rows, peer_route = _read_rows(repo_root, peer_path)
        peer_sig = _signature(peer_rows)
        peers.append({
            "file_path": row.get("文件路径", ""),
            "kind": peer_kind,
            "route_info": peer_route,
            "signature": peer_sig,
            "compatibility": _compatibility(target_sig, peer_sig),
        })
        if len(peers) >= args.limit:
            break

    report = {
        "file": _relative(file_path, repo_root),
        "fingerprint_id": args.fingerprint_id,
        "target": {
            "kind": kind,
            "route_info": route_info,
            "signature": target_sig,
        },
        "peer_count": len(peers),
        "peers": peers,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
