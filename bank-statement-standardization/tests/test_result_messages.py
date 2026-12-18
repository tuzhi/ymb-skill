"""验证对外两层摘要、QC 明细和 CLI 透传，不依赖真实银行样本。"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runtime.models import PipelineExecutionResult
from runtime.runner import compact_public_result, public_result
from services.result_mapper import build_standardization_result


class ResultMessageTests(unittest.TestCase):
    def test_external_file_errors_are_localized_without_changing_diagnostics(self):
        for raw, expected in [
            ('Workbook is encrypted', '已加密'),
            ('Record not found', '加密记录'),
            ("'Book' object has no attribute 'properties'", '工作簿属性'),
            ('Bad CRC-32 for file internal.xml', '完整性'),
            ('Unrecognized internal exception', '诊断信息'),
        ]:
            with self.subTest(raw=raw):
                record = dict(name='test.xls', status='ERROR', reason_code='UNKNOWN', message=raw)
                result = self.result(record=record, reason='UNKNOWN')
                item = result.file_results[0]
                self.assertIn(expected, item.message)
                self.assertEqual(item.reason_code, 'UNKNOWN')
                self.assertEqual(record['message'], raw)
                self.assertNotIn(raw, item.message)

    def result(self, status='ERROR', record=None, rules=None, customer=None, reason='ROUTE_UNMATCHED'):
        return build_standardization_result(PipelineExecutionResult(
            exit_code=0 if status == 'DONE' else 1, run_id='test', client_name='客户',
            parent_run_id='', status=status,
            file_results={'files': {'md5:a': record or {'name': 'a.pdf', 'status': 'ERROR', 'reason_code': reason, 'message': '内部Reader异常'}}},
            stages={}, qc={'files': {'md5:a': rules or {}}, 'customer': customer or {}},
            run_result={'next_action': 'DELIVER' if status == 'DONE' else 'NEED_REPAIR', 'reason_code': reason, 'message': 'Stage 1异常'},
        ), 'v1')

    def test_localization_only_changes_file_message(self):
        def summary(raw):
            record = dict(name='a.pdf', status='ERROR', reason_code='UNKNOWN', message=raw)
            return self.result(record=record, reason='UNKNOWN').to_summary_dict()

        original = summary('PDF 原始中文提示')
        localized = summary('Record not found')
        self.assertEqual(original['file_results'][0].pop('message'), 'PDF 原始中文提示')
        self.assertIn('文件记录', localized['file_results'][0].pop('message'))
        self.assertEqual(original, localized)

    def test_blocked_sheet_errors_keep_specific_message(self):
        from ymb_standardization_core.readers.input_router import SHEET_ERRORS

        for message in SHEET_ERRORS.values():
            record = dict(name="a.xlsx", status="BLOCKED", reason_code="INPUT_SOURCE_INVALID", message=message)
            self.assertEqual(self.result(record=record).file_results[0].message, message)

    def test_failure_reasons_and_unexecuted_qc(self):
        for code, text in [('INPUT_PASSWORD_REQUIRED', '需要密码'), ('INPUT_PASSWORD_INVALID', '密码不正确'), ('ROUTE_UNMATCHED', '未匹配'), ('MAPPING_FAILED', '字段映射')]:
            with self.subTest(code=code):
                result = self.result(reason=code)
                f = result.file_results[0]
                self.assertIn(text, f.message)
                self.assertEqual(f.reason_code, code)
                self.assertEqual(f.status, 'ERROR')
                self.assertEqual(f.qc_file['status'], 'RUNNING')
                self.assertIn('1个文件处理未通过', result.message)
                self.assertNotIn('Stage', result.message)
                cli = compact_public_result(result.to_summary_dict())
                self.assertEqual(cli['message'], result.message)
                self.assertEqual(cli['result']['failed_files'][0]['message'], f.message)

    def test_qc_block_and_warning_keep_details(self):
        for level, status in [('HARD', 'BLOCKED'), ('SOFT', 'DONE')]:
            with self.subTest(level=level):
                rules = {'Q1': {'level': level, 'passed': False, 'message': '缺少对手信息'}}
                result = self.result(status='DONE' if status == 'DONE' else 'BLOCKED',
                    record={'name': 'a.pdf', 'status': status, 'reason_code': 'QC_HARD_FAILURE' if level == 'HARD' else ''}, rules=rules)
                f = result.file_results[0]
                self.assertIn('1项质量', f.message)
                self.assertEqual(f.qc_file['rules'], rules)
                self.assertNotIn('缺少对手信息', result.message)
                self.assertIn('质量提示' if level == 'SOFT' else '未通过', result.message)

    def test_parse_failure_precedes_qc(self):
        result = self.result(rules={'Q1': {'level': 'HARD', 'passed': False, 'message': '衍生检查'}})
        self.assertEqual(result.file_results[0].message, '未匹配流水模板')

    def test_success_customer_block_and_system_error(self):
        record = {'name': 'a.pdf', 'status': 'DONE'}
        result = self.result(status='DONE', record=record)
        self.assertEqual(result.file_results[0].message, '处理完成')
        result = self.result(status='BLOCKED', record=record, customer={'C1': {'level': 'HARD', 'passed': False, 'message': '覆盖不足'}})
        self.assertIn('客户级质量检查未通过', result.message)
        result = self.result(record=record, reason='DOWNSTREAM_STAGE_FAILURE')
        self.assertEqual(result.message, '流水标准化未完成，请查看诊断信息')

    def test_partial_failure_and_mixed_password_qc(self):
        from dataclasses import replace
        base = PipelineExecutionResult(
            exit_code=1, run_id='partial', client_name='客户', parent_run_id='', status='ERROR',
            file_results={'files': {
                'ok': {'name': 'ok.pdf', 'status': 'DONE'},
                'password': {'name': 'locked.pdf', 'status': 'ERROR', 'reason_code': 'INPUT_PASSWORD_REQUIRED'},
                'template': {'name': 'new.pdf', 'status': 'ERROR', 'reason_code': 'ROUTE_UNMATCHED'},
            }}, stages={}, qc={}, run_result={'next_action': 'REQUEST_USER', 'reason_code': 'INPUT_PASSWORD_REQUIRED'},
        )
        result = build_standardization_result(base, 'v1')
        self.assertEqual(result.message, '共3个文件，2个文件处理未通过，暂未生成交付物；请查看文件结果')
        self.assertEqual(result.next_action, 'REQUEST_USER')
        self.assertEqual(result.summary['processed_file_count'], 1)
        self.assertEqual(result.summary['failed_file_count'], 2)
        self.assertEqual(len(compact_public_result(result.to_summary_dict())['result']['failed_files']), 2)
        running = build_standardization_result(replace(base, status='RUNNING'), 'v1')
        self.assertEqual(running.message, '流水标准化正在执行')

    def test_repair_handoff_keeps_public_file_message(self):
        result = self.result()
        compact = compact_public_result(result.to_summary_dict())
        request = SimpleNamespace(contract_version=1, run_id='test', attempt=1, role='repair', request_id='req',
            failed_files=[{'name': 'a.pdf', 'status': 'ERROR', 'reason_code': 'ROUTE_UNMATCHED', 'message': '内部原始异常', 'input_ref': 'input/a.pdf'}])
        handoff = SimpleNamespace(request=request, run_dir=Path('/tmp/test'), request_path=Path('/tmp/test/request.json'))
        with patch('harness.repair_handoff.prepare_repair_handoff', return_value=handoff):
            value = public_result(compact, '/tmp/test')
        self.assertEqual(value['message'], result.message)
        self.assertEqual(value['result']['failed_files'][0]['message'], result.file_results[0].message)
