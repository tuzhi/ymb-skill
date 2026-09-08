"""维护 Skill 的当前接口、外部样本路径和路由状态回归。"""
import importlib.util
import json
from pathlib import Path


REPO = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "maintainer_inspect", REPO / "parser-fingerprint-maintainer/scripts/inspect_fingerprint.py"
)
inspect = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(inspect)


def test_external_data_root_and_explicit_override(tmp_path, monkeypatch):
    monkeypatch.setenv("YMB_STANDARDIZATION_DATA_ROOT", str(tmp_path / "data"))
    root, matrix = inspect._support_paths(REPO)
    assert root == tmp_path / "data/testdata"
    assert matrix == root / "support_matrix.xlsx"
    matrix = tmp_path / "support_matrix.xlsx"
    matrix.with_name("baseline_summary.json").write_text(
        json.dumps({"testdata_root": str(tmp_path / "other")}), encoding="utf-8"
    )
    assert inspect._support_paths(REPO, support_matrix=str(matrix))[0] == tmp_path / "other"
    assert inspect._support_paths(REPO, str(tmp_path / "explicit"), str(matrix))[0] == tmp_path / "explicit"


def test_current_route_states_and_missing_matrix(tmp_path):
    assert inspect._recommendation({"decision": "matched", "fingerprint_id": "md5:test"}, [])['status'] == 'matched_unique_no_peers'
    assert inspect._recommendation({"decision": "matched_incomplete"}, [])['status'] == 'matched_incomplete'
    assert inspect._recommendation({"decision": "ambiguous"}, [])['status'] == 'ambiguous'
    assert inspect._recommendation({"decision": "unmatched"}, [])['status'] == 'unmatched'
    assert inspect._support_peers(REPO, tmp_path / 'missing.xlsx', '', '.pdf') == []


def test_current_core_read_result_interface(tmp_path, monkeypatch):
    inspect._add_core_path(REPO)
    from ymb_standardization_core import core
    from ymb_standardization_core.models.read_result import ReadResult

    monkeypatch.setattr(core, 'read_rows', lambda path: (
        'pdf', '标题', [['日期', '金额']], {'decision': 'matched', 'fingerprint_id': 'md5:test'}
    ))
    result = inspect._read_result(REPO, tmp_path / 'sample.pdf')
    assert isinstance(result, ReadResult)
    assert result.route_info['fingerprint_id'] == 'md5:test'
    assert result.rows == [['日期', '金额']]
