import importlib.util
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from decimal import Decimal
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parent
CORE_PACKAGE = REPO_ROOT / "ymb-standardization-core" / "src"
QA_DIR = ROOT / "tools" / "qa"
if str(QA_DIR) not in sys.path:
    sys.path.insert(0, str(QA_DIR))
if str(CORE_PACKAGE) not in sys.path:
    sys.path.insert(0, str(CORE_PACKAGE))

from _paths import DATA_ROOT, RAW_STATEMENT_ROOT, TESTDATA_ROOT  # noqa: E402
from ymb_standardization_core import core  # noqa: E402
from ymb_standardization_core.readers.routing.rule_loader import ExcelRouteRule  # noqa: E402
from ymb_standardization_core.readers.routing.rule_loader import fingerprint_md5  # noqa: E402
from ymb_standardization_core.readers.routing.evidence import (  # noqa: E402
    enrich_pdf_table_routing_evidence,
)


def load_input_router():
    spec = importlib.util.spec_from_file_location(
        "input_router",
        CORE_PACKAGE / "ymb_standardization_core" / "readers" / "input_router.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.configure_readers(core.read_rows_excel, core.read_rows_csv, core.NotABankStatement,
                             excel_merger=core._merge_statement_sheets)
    return module


def iter_string_values(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from iter_string_values(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from iter_string_values(item)


class InputRouterTests(unittest.TestCase):
    def test_pdf_shared_row_transforms_run_once_at_input_boundary(self):
        module = load_input_router()
        rows = [["类型"], ["保留"]]
        route = {
            "decision": "matched",
            "reader_id": "pdfplumber_table",
            "drop_rows": [{"column": "类型", "values": ["删除"]}],
        }

        with (
            mock.patch.object(module, "read_pdf_rows", return_value=("", rows, route)),
            mock.patch.object(
                module,
                "merge_configured_header",
                side_effect=lambda value, info: (value, info),
            ),
            mock.patch.object(
                module,
                "apply_reader_options",
                wraps=module.apply_reader_options,
            ) as apply_options,
        ):
            result = module.read_rows("statement.pdf")

        self.assertEqual(result.rows, rows)
        apply_options.assert_called_once_with(rows, route)

    def test_core_passes_in_memory_password_to_reader(self):
        from ymb_standardization_core.readers import input_router

        captured = []
        original = input_router.read_rows

        def fake_read_rows(path, hints=None, route_rules=None):
            captured.append((Path(path).name, dict(hints or {})))
            return input_router.ReadResult(
                kind="pdf",
                preamble="",
                rows=[["交易日期", "收入金额"]],
                route_info={},
            )

        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "locked.pdf"
            pdf.write_bytes(b"%PDF")
            input_router.read_rows = fake_read_rows
            try:
                core.read_rows(str(pdf), open_password="secret")
            finally:
                input_router.read_rows = original

        self.assertEqual(captured, [("locked.pdf", {"open_password": "secret"})])

    def test_pdfplumber_password_wrapper_restores_password_exception(self):
        from pdfminer.pdfdocument import PDFPasswordIncorrect
        from pdfplumber.utils.exceptions import PdfminerException
        from ymb_standardization_core.readers import pdf_input

        wrapped = PdfminerException(PDFPasswordIncorrect())
        with mock.patch("pdfplumber.open", side_effect=wrapped):
            with self.assertRaises(PDFPasswordIncorrect):
                pdf_input._open_pdf("locked.pdf")

    def test_unmatched_excel_exposes_only_structural_routing_evidence(self):
        module = load_input_router()
        rows = [
            ["测试银行企业账户收支明细"],
            ["本企业名称", "本企业账号", "交易发生时间", "发生金额", "交易后余额"],
            ["测试客户秘密", "6222021234567890", "2026-01-02 09:10:00", 100, 1100],
        ]
        context = {
            "metadata": {"sheet": "企业流水", "creator": "Harness"},
            "date_patterns": ["yyyy-mm-dd hh:mm:ss"],
            "styles": [
                {"text": "测试银行企业账户收支明细", "bold": True, "row": 1, "col": 1},
                {"text": "本企业名称", "bold": True, "row": 2, "col": 1},
                {"text": "测试客户秘密", "row": 3, "col": 1},
            ],
        }

        route = module.route_excel(rows, "企业流水", context=context, rules=[])
        evidence = route["routing_evidence"]
        encoded = json.dumps(evidence, ensure_ascii=False)

        self.assertEqual(route["decision"], "unmatched")
        self.assertEqual(evidence["identity_candidates"], ["测试银行企业账户收支明细"])
        self.assertEqual(evidence["header_candidates"], [rows[1]])
        self.assertEqual(evidence["date_patterns"], ["yyyy-mm-dd hh:mm:ss"])
        self.assertNotIn("测试客户秘密", encoded)
        self.assertNotIn("6222021234567890", encoded)

    def test_unmatched_pdf_table_evidence_stops_before_transaction_rows(self):
        evidence = enrich_pdf_table_routing_evidence(
            {"file_type": "pdf", "reader_id": "none"},
            [
                ["交易日期", "交易金额", "账户余额", "对方户名"],
                ["2026-01-02", "100.00", "1100.00", "测试客户秘密"],
            ],
            "pdfplumber_table",
        )
        encoded = json.dumps(evidence, ensure_ascii=False)

        self.assertEqual(evidence["reader_id"], "pdfplumber_table")
        self.assertEqual(
            evidence["header_candidates"],
            [["交易日期", "交易金额", "账户余额", "对方户名"]],
        )
        self.assertNotIn("测试客户秘密", encoded)
        self.assertNotIn("100.00", encoded)

    def test_unmatched_bocom_pdf_backfills_reader_header_evidence(self):
        module = load_input_router()
        pdf = (
            DATA_ROOT
            / "testdata2"
            / "黄么其"
            / "交通银行交易流水(申请时间2026年07月21日16时08分08秒).pdf"
        )
        if not pdf.exists():
            self.skipTest("本地未提供交通银行个人客户交易清单 PDF 样本")

        result = module.read_rows(str(pdf), route_rules=[])
        route = result.route_info
        evidence = route["routing_evidence"]

        self.assertEqual(route["decision"], "unmatched")
        self.assertEqual(route["reader_id"], "pdfplumber_table")
        self.assertEqual(evidence["reader_id"], "pdfplumber_table")
        self.assertEqual(
            evidence["header_candidates"][0],
            [
                "序号Serial",
                "交易日期Trans Date",
                "交易时间Trans Time",
                "交易类型Trading Type",
                "借贷状态Dc Flg",
                "交易金额Trans Amt",
                "余额Balance",
                "对方账号Payment Receipt",
                "对方户名Payment Receipt",
                "交易地点Trading Place",
                "摘要Abstract",
            ],
        )
        for text in iter_string_values(evidence):
            self.assertIsNone(re.search(r"(?<!\d)\d{12,}(?!\d)", text))

    def test_directional_payer_payee_biff_xls_route(self):
        module = load_input_router()
        header = [
            "流水号",
            "付款账号",
            "付款人户名",
            "付款人开户行行名",
            "收款账号",
            "收款人户名",
            "收款人开户行行名",
            "交易日期",
            "交易时间",
            "交易金额",
            "借贷标志(1收2付)",
            "备注",
        ]
        rows = [
            header,
            [
                "1001",
                "10000001",
                "付款人",
                "付款行",
                "20000001",
                "收款人",
                "收款行",
                "2026-01-01",
                "2026-01-01 12:00:00",
                "100.00",
                "1",
                "",
            ],
        ]
        context = {
            "metadata": {"sheet": "第一页", "application": "BIFF/XLS"},
            "date_patterns": ["yyyy-mm-dd hh:mm:ss", "yyyy-mm-dd"],
            "styles": [],
            "lines": [" ".join(row) for row in rows],
        }

        route = module.route_excel(rows, "第一页", context=context)

        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["fingerprint_id"], "md5:98235c4e391e46ea704ef108db671a52")
        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["bank"], "未识别")
        self.assertEqual(route["account_type"], "未知")
        self.assertEqual(
            route["direction_from_column"],
            {
                "source": "借贷标志(1收2付)",
                "target": "收支方向",
                "income_prefixes": ["1"],
                "expense_prefixes": ["2"],
            },
        )
        self.assertEqual(
            route["conditional_mapping"][0]["if"],
            {"借贷标志(1收2付)": {"equals": "1"}},
        )

        original_context = module._excel_context
        try:
            module.configure_readers(
                lambda _path: ("第一页", rows),
                unsupported_error=core.NotABankStatement,
            )
            module._excel_context = lambda *_args, **_kwargs: context
            result = module.read_rows("directional.xls")
        finally:
            module._excel_context = original_context

        self.assertEqual(result.rows[0][-1], "收支方向")
        self.assertEqual(result.rows[1][-1], "收入")

    def test_csv_input_is_not_supported_as_raw_statement(self):
        module = load_input_router()
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "sample.csv"
            csv_path.write_text("交易日期,收入金额,账户余额\n2026-01-01,1.00,2.00\n", encoding="utf-8")

            with self.assertRaises(core.NotABankStatement) as cm:
                module.read_rows(str(csv_path))

        self.assertIn("CSV/TXT/TSV 当前不作为原始流水支持格式", str(cm.exception))

    def test_raw_csv_is_not_a_stage_one_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "sample.csv"
            csv_path.write_text("交易日期,金额\n2026-01-01,1.00\n", encoding="utf-8")

            with self.assertRaisesRegex(core.UnsupportedInputError, "仅接受 PDF"):
                core.screen_files([str(csv_path)])

    def test_excel_input_uses_specialized_excel_route(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "丰城市利华金属制品有限公司" / "2025.5.1-2025.5.31农行.xlsx"
        if not excel.exists():
            self.skipTest("本地未提供 Excel 样本")

        result = module.read_rows(str(excel))

        self.assertEqual(result.kind, "excel")
        self.assertNotIn("parser", result.route_info)

        self.assertEqual(result.route_info["reader_id"], "openpyxl_grid")
        self.assertEqual(result.route_info["decision"], "matched")
        self.assertEqual(result.route_info["file_type"], "excel")
        self.assertEqual(result.route_info["bank"], "中国农业银行")
        self.assertEqual(result.route_info["account_type"], "对公")
        self.assertEqual(result.route_info["fingerprint_id"], "md5:67782b663739efc4e1fe6abab80507cf")
        self.assertEqual(
            result.route_info["preamble_extractors"],
            [
                {"field": "本方账户", "pattern": r"账号[:：]\s*([0-9-]+)"},
                {"field": "本方名称", "pattern": r"户名[:：]\s*(.+?)\s+币种[:：]"},
            ],
        )

    def test_ceb_corporate_statement_excel_route(self):
        module = load_input_router()
        excel = DATA_ROOT / "testdata2" / "冷龙平" / "如语25.7.30-26.07.29.xlsx"
        if not excel.exists():
            self.skipTest("本地未提供中国光大银行对公账户对账单 Excel 样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["fingerprint_id"], "md5:5d5c5dcda1f71e15d5270931f34876f9")
        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["bank"], "中国光大银行")
        self.assertEqual(route["account_type"], "对公")
        self.assertEqual(route["source_order"], "descending")
        self.assertEqual(len(result.rows), 222)

        with tempfile.TemporaryDirectory() as tmp:
            _csv_path, _json_path, report = core.standardize(str(excel), out_dir=tmp)

        self.assertEqual(report["文件画像"]["本方名称"], "江西如语广告装饰有限公司")
        self.assertEqual(report["文件画像"]["本方账户"], "50060188000054623")
        self.assertEqual(report["标准化统计"]["交易笔数"], 215)

    def test_legacy_abc_xls_uses_specialized_excel_route(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "丰城市利华金属制品有限公司" / "2025.1.1-2025.1.31农行.xls"
        if not excel.exists():
            self.skipTest("本地未提供农行旧版 XLS 样本")

        result = module.read_rows(str(excel))

        self.assertNotIn("parser", result.route_info)

        self.assertEqual(result.route_info["reader_id"], "openpyxl_grid")
        self.assertEqual(result.route_info["decision"], "matched")
        self.assertEqual(result.route_info["bank"], "中国农业银行")
        self.assertTrue(result.route_info["style_evidence"])

    def test_account_detail_income_expense_usage_excel_does_not_infer_bank(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "江西轩宇塑业有限公司" / "农行01-07.xls"
        if not excel.exists():
            self.skipTest("本地未提供账户明细收入支出用途 Excel 样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "未识别")
        self.assertEqual(route["account_type"], "对公")

    def test_hunan_sanxiang_bank_account_detail_excel_route(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "河南路诚机电制造有限公司" / "三湘2022-01-01-2022-12-31流水.xls"
        if not excel.exists():
            self.skipTest("本地未提供湖南三湘银行账户明细样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "湖南三湘银行")
        self.assertEqual(route["account_type"], "对公")

    def test_detail_download_debit_credit_counterparty_excel_routes_to_bank_of_beijing(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "昌浩公司流水" / "北京银行2025.4.1-2026.3.31号流水.xlsx"
        if not excel.exists():
            self.skipTest("本地未提供明细下载借贷发生额 Excel 样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "北京银行")
        self.assertEqual(route["account_type"], "对公")

    def test_current_account_detail_query_excel_routes_to_changsha_bank(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "湖南新普翔供应链-银行流水" / "普翔长沙银行对公.xlsx"
        if not excel.exists():
            self.skipTest("本地未提供活期账户明细查询 Excel 样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "长沙银行")
        self.assertEqual(route["account_type"], "对公")

    def test_debit_card_date_range_detail_excel_does_not_infer_bank(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "湖南新普翔供应链-银行流水" / "浦发银行对私.xls"
        if not excel.exists():
            self.skipTest("本地未提供借记卡日期范围明细 Excel 样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "未识别")
        self.assertEqual(route["account_type"], "个人")

    def test_mybank_corporate_transaction_detail_excel_route(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "程旭" / "江西嘟咔熊网商银行对账单2025.1.1-2025.12.31.xlsx"
        if not excel.exists():
            self.skipTest("本地未提供浙江网商银行企业账户交易明细样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "浙江网商银行")
        self.assertEqual(route["account_type"], "对公")
        self.assertEqual(
            route["fingerprint_id"],
            "md5:ae6ac09468721643e8ad8a570466e610",
        )
        self.assertEqual(
            route["column_mapping"]["借方金额（收）"],
            "收入金额",
        )
        self.assertEqual(
            route["column_mapping"]["贷方金额（支）"],
            "支出金额",
        )

    def test_historydetail_debit_credit_excel_route_does_not_infer_bank(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "万建平" / "historydetail375.xlsx"

        result = module.read_rows(str(excel))

        self.assertNotIn("parser", result.route_info)

        self.assertEqual(result.route_info["reader_id"], "openpyxl_grid")
        self.assertEqual(result.route_info["decision"], "matched")
        self.assertEqual(result.route_info["bank"], "未识别")
        self.assertEqual(result.route_info["account_type"], "对公")

    def test_historydetail_transfer_amount_excel_route_does_not_infer_bank(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "共青极兔" / "2025年10月.xlsx"

        result = module.read_rows(str(excel))

        self.assertNotIn("parser", result.route_info)

        self.assertEqual(result.route_info["reader_id"], "openpyxl_grid")
        self.assertEqual(result.route_info["decision"], "matched")
        self.assertEqual(result.route_info["bank"], "未识别")
        self.assertEqual(result.route_info["account_type"], "对公")

    def test_historydetail_negative_transfer_out_preserves_split_amounts(self):
        excel = TESTDATA_ROOT / "共青极兔" / "2025年1月.xlsx"
        if not excel.exists():
            self.skipTest("本地未提供含负数转出的 HISTORYDETAIL 样本")
        with tempfile.TemporaryDirectory() as tmp:
            _, _, _, rows = core.standardize(str(excel), out_dir=tmp, return_dataframe=True)
        amounts = {int(row): Decimal(str(value)) for row, value in zip(rows["来源行号"], rows["交易金额"])}
        self.assertEqual(len(rows), 60)
        self.assertEqual(amounts[4], Decimal("-60000"))
        self.assertEqual(amounts[29], Decimal("4033.33"))
        self.assertEqual(sum(amounts.values()), Decimal("5904.24"))

    def test_historydetail_transfer_in_out_excel_route_does_not_infer_bank(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "河南路诚机电制造有限公司" / "工行2022年1月-6月流水.xlsx"
        if not excel.exists():
            self.skipTest("本地未提供 HISTORYDETAIL 转入转出 Excel 样本")

        result = module.read_rows(str(excel))

        self.assertNotIn("parser", result.route_info)

        self.assertEqual(result.route_info["reader_id"], "openpyxl_grid")
        self.assertEqual(result.route_info["decision"], "matched")
        self.assertEqual(result.route_info["bank"], "未识别")
        self.assertEqual(
            result.route_info["series_family"],
            "historydetail_transfer_in_out_v1",
        )

    def test_boc_hisxls_bilingual_corporate_excel_route(self):
        module = load_input_router()
        excel = (
            TESTDATA_ROOT
            / "吉安超创电子PCB"
            / "HISXLS-20250101-20250630-0842744197688651565.xls"
        )

        result = module.read_rows(str(excel))

        self.assertNotIn("parser", result.route_info)

        self.assertEqual(result.route_info["reader_id"], "openpyxl_grid")
        self.assertEqual(result.route_info["decision"], "matched")
        self.assertEqual(result.route_info["bank"], "中国银行")
        self.assertEqual(result.route_info["account_type"], "对公")

    def test_account_transaction_detail_export_excel_does_not_infer_bank(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "奥特联盈" / "2022.08.01-2023.08.01.xls"

        result = module.read_rows(str(excel))

        self.assertNotIn("parser", result.route_info)

        self.assertEqual(result.route_info["reader_id"], "openpyxl_grid")
        self.assertEqual(result.route_info["decision"], "matched")
        self.assertEqual(result.route_info["bank"], "未识别")
        self.assertEqual(result.route_info["account_type"], "对公")

    def test_account_header_debit_credit_excel_does_not_infer_bank_from_filename(self):
        module = load_input_router()
        excel = (
            TESTDATA_ROOT
            / "广州沛瑾家具"
            / "广州沛瑾家具有限公司_中国工商银行_TF_1.xlsx"
        )

        result = module.read_rows(str(excel))

        self.assertNotIn("parser", result.route_info)

        self.assertEqual(result.route_info["reader_id"], "openpyxl_grid")
        self.assertEqual(result.route_info["decision"], "matched")
        self.assertEqual(result.route_info["bank"], "未识别")
        self.assertEqual(result.route_info["account_type"], "对公")

    def test_ccb_flat_xls_has_single_specialized_route(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "张运贞" / "25年1-5月.xls"
        if not excel.exists():
            self.skipTest("本地未提供建行扁平对公 XLS 样本")

        result = module.read_rows(str(excel))

        self.assertNotIn("parser", result.route_info)

        self.assertEqual(result.route_info["reader_id"], "openpyxl_grid")
        self.assertEqual(result.route_info["decision"], "matched")
        self.assertEqual(result.route_info["bank"], "中国建设银行")

    def test_ccb_flat_xls_keeps_counterparty_bank_as_internal_evidence(self):
        module = load_input_router()
        excel = (
            ROOT
            / "testdata"
            / "河南路诚机电制造有限公司"
            / "建行2022年10-12月份流水.xls"
        )
        if not excel.exists():
            self.skipTest("本地未提供河南路诚建行 XLS 样本")

        result = module.read_rows(str(excel))

        self.assertEqual(result.route_info["bank"], "中国建设银行")
        self.assertEqual(
            result.route_info["column_mapping"]["对方开户机构"],
            "__对手开户行",
        )

    def test_ccb_detail_query_download_xls_route(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "潘荣平消防设备" / "温州总公司" / "2025年1-3月.xls"
        if not excel.exists():
            self.skipTest("本地未提供建行明细查询结果下载 XLS 样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "中国建设银行")
        self.assertEqual(route["account_type"], "对公")
        self.assertIn("发生额/元借方", result.rows[7])
        self.assertIn("发生额/元贷方", result.rows[7])
        self.assertEqual(route["column_mapping"]["发生额/元借方"], "支出金额")
        self.assertEqual(route["column_mapping"]["发生额/元贷方"], "收入金额")
        self.assertIsNone(route["column_mapping"]["本方账户开户机构"])
        self.assertTrue(all(value is None for value in result.rows[8]))

    def test_ccb_personal_pdf_joins_multiline_counterparty_name(self):
        module = load_input_router()
        pdf = TESTDATA_ROOT / "涂志" / "hqmx_20260604142056.pdf"
        if not pdf.exists():
            self.skipTest("本地未提供建行个人活期 PDF 样本")

        result = module.read_rows(str(pdf))
        route = result.route_info
        counterparty_index = result.rows[0].index("对方账号与户名")
        counterparties = {str(row[counterparty_index]) for row in result.rows[1:]}

        self.assertEqual(route["reader_id"], "pdfplumber_table")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "中国建设银行")
        self.assertEqual(route["account_type"], "个人")
        self.assertIn(
            "20880027421700340156/支付宝支付科技有限公司",
            counterparties,
        )
        self.assertIn(
            "44201501100059992888/平安证券股份有限公司（客户）",
            counterparties,
        )

    def test_icbc_corporate_online_pdf_extracts_identity_and_drops_quarter_totals(self):
        module = load_input_router()
        pdf = (
            TESTDATA_ROOT / "潘荣平消防设备" / "新余分公司"
            / "2025年10-12月-8.pdf"
        )
        if not pdf.exists():
            self.skipTest("本地未提供工行企业网银 PDF 样本")

        result = module.read_rows(str(pdf))
        route = result.route_info
        flattened = {
            str(value or "").strip()
            for row in result.rows
            for value in row
        }

        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "中国工商银行")
        self.assertEqual(route["account_type"], "对公")
        self.assertEqual(route["fingerprint_id"], "md5:779ac95e49164978d2f63a808b850459")
        self.assertIn("温州平荣消防器材有限公司江西分公司", result.preamble)
        self.assertIn("1505201109200407568", result.preamble)
        self.assertNotIn("合计 (人民币):", flattened)
        self.assertNotIn("借方发生额：", flattened)
        self.assertNotIn("贷方发生额：", flattened)

    def test_bank_of_nanjing_transaction_detail_xls_route(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "金鼎" / "金鼎南京2022年10月对账明细.xls"
        if not excel.exists():
            self.skipTest("本地未提供南京银行交易明细 XLS 样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "南京银行")

    def test_bank_of_jiangsu_corporate_statement_excel_route(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "金鼎" / "金鼎江苏2022年10月份对账明细.xls"
        if not excel.exists():
            self.skipTest("本地未提供江苏银行对公帐户对帐单样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "江苏银行")
        self.assertEqual(route["account_type"], "对公")

    def test_jiangxi_bank_account_serial_income_expense_excel_route(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "顺民制衣" / "江西银行(1).xls"
        if not excel.exists():
            self.skipTest("本地未提供账户号交易流水号收支 Excel 样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "江西银行")
        self.assertEqual(route["account_type"], "对公")

    def test_jiujiang_bank_corporate_detail_excel_route(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "宁聚&付亮亮&徐美琴" / "宁聚九江银行一般户4212.xlsx"
        if not excel.exists():
            self.skipTest("本地未提供九江银行对公交易明细 Excel 样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "九江银行")
        self.assertEqual(route["account_type"], "对公")

    def test_srbank_personal_history_excel_route(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "宁聚&付亮亮&徐美琴" / "付亮亮上饶银行5813.xlsx"
        if not excel.exists():
            self.skipTest("本地未提供上饶银行个人历史流水 Excel 样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "上饶银行")
        self.assertEqual(route["account_type"], "个人")

    def test_srbank_corporate_online_detail_excel_route(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "斑马商业对公流水" / "斑马商业上饶一般户（南昌县支行）-8259流水............xls"
        if not excel.exists():
            self.skipTest("本地未提供上饶银行企业网银交易明细 Excel 样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "上饶银行")
        self.assertEqual(route["account_type"], "对公")

    def test_corporate_query_account_summary_excel_does_not_infer_bank(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "斑马商业对公流水" / "10.17-1.15斑马商业九江银行7553（赣江新区分行营业部)流水.xlsx"
        if not excel.exists():
            self.skipTest("本地未提供查询账号汇总交易明细 Excel 样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "未识别")
        self.assertEqual(route["account_type"], "对公")

    def test_account_history_detail_excel_routes_to_abc(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "昌浩公司流水" / "农行2025.4.1-10.31号流水.xlsx"
        if not excel.exists():
            self.skipTest("本地未提供账户历史明细 Excel 样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "中国农业银行")
        self.assertEqual(route["account_type"], "对公")

    def test_counterparty_wide_debit_credit_excel_routes_to_bank_of_beijing(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "昌浩公司流水" / "北京银行流水明细2025.5-2026.4.xlsx"
        if not excel.exists():
            self.skipTest("本地未提供对手方宽表借贷明细 Excel 样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "北京银行")
        self.assertEqual(route["account_type"], "对公")

    def test_rural_account_query_header_variants_share_series_family(self):
        module = load_input_router()
        samples = (
            (TESTDATA_ROOT / "广源流水" / "农商流水1.xls", "md5:5ee6d3955fa1cca84bd4bed11ae23c6f"),
            (TESTDATA_ROOT / "广源流水" / "农商流水4.xls", "md5:94ff523d47e25a05d64e18944ecb9bf4"),
            (TESTDATA_ROOT / "秦国有" / "20260604.xls", "md5:5ee6d3955fa1cca84bd4bed11ae23c6f"),
            (TESTDATA_ROOT / "秦国有" / "20260604 (2).xls", "md5:5ee6d3955fa1cca84bd4bed11ae23c6f"),
            (TESTDATA_ROOT / "袁军" / "1-3.xls", "md5:5ee6d3955fa1cca84bd4bed11ae23c6f"),
            (TESTDATA_ROOT / "江西赣驰" / "江西赣驰2025年流水(1).xls", "md5:5ee6d3955fa1cca84bd4bed11ae23c6f"),
            (TESTDATA_ROOT / "江西轩宇塑业有限公司" / "农商202501-03.xls", "md5:5ee6d3955fa1cca84bd4bed11ae23c6f"),
            (TESTDATA_ROOT / "江西轩宇塑业有限公司" / "农商2601-03.xls", "md5:94ff523d47e25a05d64e18944ecb9bf4"),
        )
        for excel, fingerprint_id in samples:
            with self.subTest(filename=str(excel.relative_to(TESTDATA_ROOT))):
                result = module.read_rows(str(excel))
                route = result.route_info

                if route.get("reason") == "sheet_account_missing":
                    self.assertFalse(result.rows)
                    self.assertTrue(all(c["fingerprint_id"] == fingerprint_id for c in route["candidates"]))
                    route = route["candidates"][0]
                self.assertEqual(route["decision"], "matched")
                self.assertEqual(route["fingerprint_id"], fingerprint_id)
                self.assertEqual(route["bank"], "江西农商银行")
                self.assertEqual(route["account_type"], "未知")
                self.assertEqual(
                    route["series_family"],
                    "rural_account_detail_query_biff_v1",
                )
                self.assertEqual(
                    {item["text"] for item in route["style_evidence"]},
                    {"账户明细查询结果", "开始日期：", "截止日期：", "交易日期"},
                )

    def test_unknown_excel_structure_uses_generic_fallback_route(self):
        module = load_input_router()

        def fake_excel_reader(_path):
            return "Sheet1", [["not", "a", "known", "statement"], ["1", "2", "3", "4"]]

        module.configure_readers(fake_excel_reader, core.read_rows_csv, core.NotABankStatement)

        result = module.read_rows("unknown.xlsx")

        self.assertEqual(result.kind, "excel")
        self.assertNotIn("parser", result.route_info)

        self.assertEqual(result.route_info["reader_id"], "openpyxl_grid")
        self.assertEqual(result.route_info["decision"], "unmatched")
        self.assertEqual(result.route_info["file_type"], "excel")

    def test_excel_route_config_uses_fingerprint_columns_for_layout_and_mapping(self):
        rules_path = CORE_PACKAGE / "ymb_standardization_core" / "config" / "routing" / "routing_rules.yaml"
        items = [
            item for item in yaml.safe_load(rules_path.read_text(encoding="utf-8"))
            if item.get("file_type") == "excel"
        ]

        for item in items:
            self.assertNotIn("parser", item)
            self.assertIn("reader_id", item)
            self.assertNotIn("column_mapping", item)
            self.assertNotIn("identity", item)
            self.assertNotIn("layout", item)
            fingerprint = item.get("fingerprint") or {}
            self.assertIn("id", item)
            self.assertNotIn("version", item)
            self.assertEqual(item["id"], fingerprint_md5(fingerprint))
            self.assertIn("identity", fingerprint)
            self.assertNotIn("layout", fingerprint)
            self.assertNotIn("data", fingerprint)
            columns = fingerprint.get("columns") or {}
            # 新规则使用 required；all 仅作为已有模板的兼容形式。
            self.assertEqual(len({"all", "required"} & columns.keys()), 1)
            self.assertIsInstance(columns.get("required", columns.get("all")), dict)
            self.assertTrue(columns.get("required", columns.get("all")))

    def test_excel_route_without_yaml_fingerprint_falls_back_to_generic(self):
        module = load_input_router()
        original = module.load_excel_route_rules
        try:
            module.load_excel_route_rules = lambda: [
                ExcelRouteRule(
                    id="md5:test",
                                        reader_id="openpyxl_grid",
                    file_type="excel",
                    bank="测试银行",
                    account_type="未知",
                    column_mapping={},
                    identity_any=["测试银行"],
                    column_markers=["交易时间", "账户余额"],
                    metadata_all={},
                    style_all=[],
                    date_format_any=[],
                )
            ]

            route = module.route_excel([["测试银行", "交易时间", "账户余额"]], "Sheet1", context={})

            self.assertNotIn("parser", route)

            self.assertEqual(route["reader_id"], "openpyxl_grid")
            self.assertEqual(route["decision"], "unmatched")
            self.assertIn("candidate_fingerprints", route)
            self.assertNotIn("parser", route["candidate_fingerprints"][0])

            self.assertEqual(route["candidate_fingerprints"][0]["reader_id"], "openpyxl_grid")
            self.assertEqual(route["candidate_fingerprints"][0]["reason"], "missing_yaml_fingerprint")
        finally:
            module.load_excel_route_rules = original

    def test_headerless_excel_transfer_detail_route(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "杨德嘎" / "20260611105021.xlsx"
        if not excel.exists():
            self.skipTest("本地未提供无抬头 Excel 样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "未识别")
        self.assertTrue(route["metadata_evidence"])
        self.assertTrue(route["style_evidence"])

    def test_rural_commercial_administrator_account_query_excel_routes_to_jiangxi_rural_bank(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "昌浩公司流水" / "2025年4月份农商行（7738）网银流水 - 副本.xls"
        if not excel.exists():
            self.skipTest("本地未提供 Administrator 农商账户明细样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "江西农商银行")
        self.assertEqual(route["account_type"], "未知")

    def test_rural_commercial_administrator_no_range_excel_does_not_infer_bank(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "昌浩公司流水" / "农商银行流水明细2025.5-2026.4.xls"
        if not excel.exists():
            self.skipTest("本地未提供无起止日期 Administrator 农商账户明细样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "未识别")
        self.assertEqual(route["account_type"], "未知")

    def test_rural_commercial_expedited_transfer_excel_routes_to_jiangxi_rural_bank(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "永瑞制衣-周康" / "20260413.xls"
        if not excel.exists():
            self.skipTest("本地未提供农商加急汇账户明细样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "江西农商银行")
        self.assertEqual(route["account_type"], "未知")

    def test_pdf_input_keeps_existing_pdf_router(self):
        module = load_input_router()
        pdf = TESTDATA_ROOT / "李先根" / "GRZD-9A202606081958362818-20250608-20260607-X_unsign_sign_18831.pdf"
        if not pdf.exists():
            self.skipTest("本地未提供李先根 GRZD 浙江庆元农商 PDF 样本")

        result = module.read_rows(str(pdf))

        self.assertEqual(result.kind, "pdf")
        self.assertNotIn("parser", result.route_info)

        self.assertEqual(result.route_info["reader_id"], "pdfplumber_coordinate_table")
        self.assertGreater(len(result.rows), 200)

    def test_cmb_transaction_pdf_route_matches_local_sample(self):
        module = load_input_router()
        pdf = (
            TESTDATA_ROOT
            / "宁聚&付亮亮&徐美琴"
            / "付亮亮招商银行交易流水(申请时间2026年03月10日17时56分58秒).pdf"
        )

        result = module.read_rows(str(pdf))

        self.assertEqual(result.kind, "pdf")
        self.assertNotIn("parser", result.route_info)

        self.assertEqual(result.route_info["reader_id"], "pdfplumber_coordinate_table")
        self.assertEqual(result.route_info["decision"], "matched")
        self.assertEqual(result.route_info["bank"], "招商银行")
        self.assertEqual(result.route_info["account_type"], "个人")
        self.assertEqual(result.route_info["text_table"], {})
        self.assertEqual(
            result.route_info["row_anchor"],
            {"column": "记账日期", "pattern": r"^20\d{2}-\d{2}-\d{2}$"},
        )
        self.assertEqual(
            result.route_info["repeated_header"],
            {"end_markers": ["Amount"]},
        )
        self.assertEqual(
            result.route_info["word_filters"],
            {"stop_line_contains_any": ["————————————————————", "1.交易流水验真"],
             "drop_words_below_page_bottom": 45},
        )
        self.assertEqual(result.route_info["metadata_evidence"]["Producer"], "openhtmltopdf.com")
        self.assertEqual(result.route_info["date_format_evidence"], ["yyyy-mm-dd hh:mm:ss"])
        self.assertIn("记账日期", result.route_info["columns_evidence"])
        self.assertEqual(result.route_info["optional_columns_evidence"], ["对手信息"])
        self.assertEqual(len(result.rows) - 1, 176)
        self.assertEqual(result.rows[0], ["记账日期", "货币", "交易金额", "联机余额", "交易摘要", "对手信息"])
        self.assertIn(
            [
                "2025-07-19", "CNY", "-50.00", "667,726.29",
                "RI网银跨行实时转出手续费", "对私中间业务收入-个人同城转账收入",
            ],
            result.rows,
        )
        self.assertIn(
            [
                "2025-07-19", "CNY", "-47.96", "167,678.33",
                "RI网银跨行实时转出手续费", "对私中间业务收入-个人同城转账收入",
            ],
            result.rows,
        )

    def test_cmb_coordinate_reader_preserves_same_fingerprint_samples(self):
        module = load_input_router()
        cases = [
            ("吕建光", "招商银行交易流水(申请时间2026年06月13日13时27分20秒).pdf", 867),
            ("曾小园", "招商银行交易流水(申请时间2026年06月05日13时47分40秒).pdf", 337),
            ("金伟", "招商银行交易流水(申请时间2026年05月27日15时12分33秒).pdf", 1834),
            ("陈鑫伟", "招商银行交易流水(申请时间2026年06月03日15时00分00秒).pdf", 835),
        ]

        for folder, filename, expected_rows in cases:
            with self.subTest(folder=folder):
                result = module.read_rows(str(TESTDATA_ROOT / folder / filename))

                self.assertEqual(result.route_info["reader_id"], "pdfplumber_coordinate_table")
                self.assertEqual(
                    result.route_info["fingerprint_id"],
                    "md5:87cea4a65034a1a57614bbf20c562156",
                )
                self.assertEqual(len(result.rows) - 1, expected_rows)
                self.assertFalse(any(
                    str(cell).startswith((
                        "Date20",
                        "CurrencyCNY",
                        "TransactionAmount",
                        "Balance",
                        "Transaction",
                        "Type Counter Party",
                    ))
                    or re.search(r"\d+/\d+$", str(cell))
                    for row in result.rows[1:]
                    for cell in row
                ))

    def test_cmb_pdf_without_counterparty_option_is_matched_but_qc_incomplete(self):
        module = load_input_router()
        pdf = RAW_STATEMENT_ROOT / "余宏坤" / "招商银行交易流水(余宏坤-客户经理姚大发).pdf"
        if not pdf.exists():
            self.skipTest("本地未提供余宏坤招商五列 PDF 样本")

        result = module.read_rows(str(pdf))

        self.assertEqual(result.route_info["decision"], "matched_incomplete")
        self.assertEqual(result.route_info["fingerprint_id"], "md5:87cea4a65034a1a57614bbf20c562156")
        self.assertEqual(result.route_info["bank"], "招商银行")
        self.assertEqual(result.route_info["account_type"], "个人")
        self.assertEqual(result.route_info["missing_required_columns"], ["对手信息"])
        self.assertIn("勾选“对手信息”", result.route_info["missing_hints"][0])
        self.assertEqual(result.rows, [])

    def test_srbank_corporate_statement_merges_cross_page_transaction(self):
        module = load_input_router()
        pdf = TESTDATA_ROOT / "皓景-顾利斌" / "皓景近1年交易流水-上饶银行.pdf"
        if not pdf.exists():
            self.skipTest("本地未提供皓景上饶银行对公 PDF 样本")

        result = module.read_rows(str(pdf))
        route = result.route_info
        headers = result.rows[0]
        sequence_index = headers.index("序号")
        row_553 = next(row for row in result.rows[1:] if row[sequence_index] == "553")
        values = dict(zip(headers, row_553))

        self.assertEqual(route["reader_id"], "pdfplumber_table")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["fingerprint_id"], "md5:49e1adc89b01128a16efbef11637143e")
        self.assertEqual(route["bank"], "上饶银行")
        self.assertEqual(route["account_type"], "对公")
        self.assertEqual(
            route["row_anchor"],
            {
                "column": "序号",
                "pattern": r"^\d+$",
                "continuation": "until_next_anchor_across_pages",
            },
        )
        self.assertEqual(len(result.rows) - 1, 560)
        self.assertEqual(values["交易时间"], "2025-03-1414:52:19")
        self.assertEqual(values["对方账号"], "100101223011001005")
        self.assertEqual(values["支出"], "340")
        self.assertEqual(values["账户余额"], "59267.77")

    def test_boc_personal_statement_extracts_customer_name_from_preamble(self):
        module = load_input_router()
        pdf = TESTDATA_ROOT / "郭金伟" / "1.pdf"
        if not pdf.exists():
            self.skipTest("本地未提供郭金伟中国银行个人流水 PDF 样本")

        result = module.read_rows(str(pdf))
        route = result.route_info

        self.assertEqual(route["reader_id"], "pdfplumber_table")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "中国银行")
        self.assertEqual(route["account_type"], "个人")
        self.assertEqual(route["fingerprint_id"], "md5:46cb259aaeb59d1ed620281dcd3f1714")
        self.assertEqual(
            route["preamble_extractors"],
            [{"field": "本方名称", "pattern": r"客户姓名[:：]\s*([^\s]+)"}],
        )
        self.assertIn("客户姓名", result.preamble)
        self.assertIn("郭金伟", result.preamble)
        self.assertGreater(len(result.rows), 10)

    def test_boc_corporate_zero_transaction_statement_has_positive_route_evidence(self):
        module = load_input_router()
        pdf = DATA_ROOT / "testdata2" / "叶强" / "2026.5.pdf"
        if not pdf.exists():
            self.skipTest("本地未提供中国银行对公零交易对账单 PDF 样本")

        result = module.read_rows(str(pdf))
        route = result.route_info

        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["reader_id"], "pdfplumber_text_lines")
        self.assertEqual(route["fingerprint_id"], "md5:8437cc3cef89f20c4d7390df0d34372d")
        self.assertTrue(route["zero_transaction"])
        self.assertEqual(result.rows, [])

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(core.ZeroTransactionStatement) as caught:
                core.standardize(str(pdf), out_dir=tmp)
        self.assertEqual(caught.exception.code, "ZERO_TRANSACTION_STATEMENT")

    def test_jiujiang_personal_text_statement_uses_yaml_reader(self):
        module = load_input_router()
        pdf = (
            DATA_ROOT
            / "testdata2"
            / "吴伟华"
            / "d683c28522c9deef06e5e27fd1102e9a_4614763175059843620_m_2086630959107502082_1.pdf"
        )
        if not pdf.exists():
            self.skipTest("本地未提供吴伟华九江银行个人 PDF 样本")

        result = module.read_rows(str(pdf))
        route = result.route_info
        rows = [dict(zip(result.rows[0], row)) for row in result.rows[1:]]

        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["reader_id"], "pdfplumber_text_lines")
        self.assertEqual(route["fingerprint_id"], "md5:56000f63b074f9ee6df8318c2515ef4f")
        self.assertEqual(route["bank"], "九江银行")
        self.assertEqual(route["account_type"], "个人")
        self.assertEqual(len(rows), 1378)
        self.assertEqual(rows[0]["记账日期"], "20250810")
        self.assertEqual(rows[0]["对手信息"], "吴伟华 6222031502002705335")

    def test_jiangxi_personal_text_statement_rule_covers_both_volumes(self):
        module = load_input_router()
        samples = {
            "d683c28522c9deef06e5e27fd1102e9a_4614763175059843620_m_62608100944320216396_result.pdf": 895,
            "d683c28522c9deef06e5e27fd1102e9a_4614763175059843620_m_62608100945180485562_result.pdf": 704,
        }

        for name, expected_rows in samples.items():
            with self.subTest(name=name):
                pdf = DATA_ROOT / "testdata2" / "吴伟华" / name
                if not pdf.exists():
                    self.skipTest("本地未提供吴伟华江西银行个人 PDF 样本")

                result = module.read_rows(str(pdf))
                route = result.route_info

                self.assertEqual(route["decision"], "matched")
                self.assertEqual(route["reader_id"], "pdfplumber_text_lines")
                self.assertEqual(route["fingerprint_id"], "md5:8604418c67df1679e5679cb95f42cb4e")
                self.assertEqual(route["bank"], "江西银行")
                self.assertEqual(route["account_type"], "个人")
                self.assertEqual(len(result.rows) - 1, expected_rows)

        first_volume = module.read_rows(str(DATA_ROOT / "testdata2" / "吴伟华" / next(iter(samples))))
        first_row = dict(zip(first_volume.rows[0], first_volume.rows[1]))
        self.assertEqual(first_row["交易对手账号"], "6226 **** *** * 4785")
        self.assertEqual(first_row["交易对手名称"], "吴伟华")

    def test_boc_personal_statement_joins_multiline_counterparty_fields(self):
        module = load_input_router()
        pdf = TESTDATA_ROOT / "王超" / "KA0200035ff72ed91cf0001.pdf"
        if not pdf.exists():
            self.skipTest("本地未提供王超中国银行个人流水 PDF 样本")

        result = module.read_rows(str(pdf), hints={"open_password": "025423"})
        route = result.route_info
        headers = result.rows[0]
        rows = [dict(zip(headers, row)) for row in result.rows[1:]]

        self.assertEqual(route["fingerprint_id"], "md5:46cb259aaeb59d1ed620281dcd3f1714")
        self.assertNotIn("column_transforms", route)
        self.assertIn("支付宝支付科技有限公司", {row["对方账户名"] for row in rows})
        self.assertIn(
            "付费通(拼多多支付)-拼多多钱包余额充值",
            {row["对方账户名"] for row in rows},
        )
        self.assertIn("10200101104401040000012", {row["对方卡号/账号"] for row in rows})
        self.assertEqual(
            route["extract_mapping"],
            [
                {
                    "source": "对方账户名",
                    "field": "对手名称",
                    "pattern": r"^\s*-+\s*$",
                    "replacement": "",
                },
                {
                    "source": "对方卡号/账号",
                    "field": "对手账户",
                    "pattern": r"^\s*-+\s*$",
                    "replacement": "",
                },
                {
                    "source": "对方账户名",
                    "field": "对手名称",
                    "pattern": r"^(.*?)-\s+(.+)$",
                    "replacement": r"\1-\2",
                },
            ],
        )

    def test_wechat_proof_extracts_account_when_preamble_wraps_before_ru_xia(self):
        module = load_input_router()
        pdf = (
            ROOT
            / "testdata"
            / "范新春"
            / "微信支付交易明细证明(20250501-20260501)_20260527150734.pdf"
        )
        if not pdf.exists():
            self.skipTest("本地未提供杨小燕微信支付交易明细证明 PDF 样本")

        result = module.read_rows(str(pdf))
        route = result.route_info
        header_idx, _hits = core.find_header_row(result.rows)
        account = core.sniff_account_info(
            result.rows,
            header_idx,
            preamble=result.preamble,
            preamble_mapping=route.get("preamble_mapping"),
            preamble_extractors=route.get("preamble_extractors"),
            column_mapping=route.get("column_mapping"),
        )

        self.assertEqual(route["fingerprint_id"], "md5:736db5142663fe121ee00a19d869e2a9")
        self.assertEqual(account["本方名称"], "杨小燕")
        self.assertEqual(account["本方账户"], "wxid_mkxnotkoc4gw21")

    def test_cmb_corporate_account_statement_pdf_route_uses_confirmed_bank(self):
        module = load_input_router()
        pdf = TESTDATA_ROOT / "宁聚&付亮亮&徐美琴" / "宁聚招商银行基本户1245.pdf"

        result = module.read_rows(str(pdf))

        self.assertEqual(result.kind, "pdf")
        self.assertNotIn("parser", result.route_info)

        self.assertEqual(result.route_info["reader_id"], "pdfplumber_line_table")
        self.assertEqual(result.route_info["decision"], "matched")
        self.assertEqual(result.route_info["bank"], "招商银行")
        self.assertEqual(result.route_info["account_type"], "对公")
        self.assertEqual(result.route_info["metadata_evidence"]["Producer"], "OpenPDF 1.3.30")
        self.assertEqual(result.route_info["date_format_evidence"], ["yyyy-mm-dd"])
        self.assertIn("交易日期", result.route_info["columns_evidence"])
        self.assertEqual(result.rows[0], [
            "交易日期",
            "借方(出账)",
            "贷方(入账)",
            "余额",
            "摘要",
            "收(付)方名称",
            "收(付)方账号",
            "交易类型",
        ])
        self.assertEqual(len(result.rows) - 1, 162)

    def test_corporate_account_statement_excel_route_matches_openpyxl_sample(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "宁聚&付亮亮&徐美琴" / "宁聚招商银行基本户1245.xlsx"

        result = module.read_rows(str(excel))

        self.assertEqual(result.kind, "excel")
        self.assertNotIn("parser", result.route_info)

        self.assertEqual(result.route_info["reader_id"], "openpyxl_grid")
        self.assertEqual(result.route_info["decision"], "matched")
        self.assertEqual(result.route_info["bank"], "招商银行")
        self.assertEqual(result.route_info["account_type"], "对公")

    def test_card_detail_download_excel_route_does_not_infer_bank(self):
        module = load_input_router()
        excel = (
            TESTDATA_ROOT
            / "广州沛瑾家具"
            / "广州沛瑾家具有限公司@李果红_中国工商银行_TF_1.xlsx"
        )

        result = module.read_rows(str(excel))

        self.assertEqual(result.kind, "excel")
        self.assertNotIn("parser", result.route_info)

        self.assertEqual(result.route_info["reader_id"], "openpyxl_grid")
        self.assertEqual(result.route_info["decision"], "matched")
        self.assertEqual(result.route_info["bank"], "未识别")
        self.assertEqual(result.route_info["account_type"], "个人")
        self.assertEqual(result.route_info["fingerprint_id"], "md5:5b60788dfc16d41a099768cd619f2641")
        self.assertEqual(result.route_info["source_order"], "descending")
        self.assertIsNone(result.route_info["column_mapping"]["交易金额(收入)"])
        self.assertIsNone(result.route_info["column_mapping"]["交易金额(支出)"])
        self.assertEqual(result.route_info["column_mapping"]["记账金额(收入)"], "收入金额")
        self.assertEqual(result.route_info["column_mapping"]["记账金额(支出)"], "支出金额")

        self.assertEqual(result.route_info["metadata_evidence"], {})
        self.assertEqual(result.route_info["date_format_evidence"], ["yyyy-mm-dd"])
        self.assertIn("交易日期", result.route_info["columns_evidence"])

    def test_jiujiang_bank_wide_transaction_export_routes_to_jiujiang_bank(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "昌浩公司流水" / "九江银行流水明细2025.5-2026.4.xlsx"
        if not excel.exists():
            self.skipTest("本地未提供九江银行宽表交易明细样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "九江银行")
        self.assertEqual(route["account_type"], "对公")

    def test_alipay_proof_pdf_route_matches_real_statement(self):
        module = load_input_router()
        pdf = TESTDATA_ROOT / "徐育发" / "支付宝交易明细(20250501-20260430).pdf"

        result = module.read_rows(str(pdf))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "pdfplumber_coordinate_table")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "支付宝")
        self.assertEqual(route["account_type"], "个人")
        self.assertIn("收/支", route["columns_evidence"])
        self.assertGreater(len(result.rows), 1)
        self.assertEqual(result.rows[0], ["收/支", "交易对方", "商品说明", "收/付款方式", "金额", "交易订单号", "商家订单号", "交易时间"])
        self.assertRegex(result.rows[1][7], r"^\d{4}-\d{2}-\d{2}\d{2}:\d{2}:\d{2}$")
        self.assertIn("支付宝商家订单号=", result.rows[1][6])
        self.assertIn("支付宝交易订单号=", result.rows[1][6])

    def test_alipay_coordinate_reader_continues_pages_without_repeated_header(self):
        module = load_input_router()
        pdf = TESTDATA_ROOT / "吕建光" / "支付宝交易明细(20250701-20260630).pdf"

        result = module.read_rows(str(pdf))

        self.assertEqual(result.route_info["reader_id"], "pdfplumber_coordinate_table")
        self.assertGreater(len(result.rows), 1000)

    def test_jiangxi_rural_commercial_pdf_route_matches_watermarked_export(self):
        module = load_input_router()
        pdf = TESTDATA_ROOT / "张华峰" / "江西·农商银行(2026年03月04日09时54分56秒).pdf"

        result = module.read_rows(str(pdf))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "pdfplumber_coordinate_table")
        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["bank"], "江西农商银行")
        self.assertEqual(route["account_type"], "个人")
        self.assertEqual(route["date_format_evidence"], ["yyyy-mm-dd"])
        self.assertIn("记账日期", route["columns_evidence"])

    def test_jiangxi_rural_commercial_watermarked_excel_does_not_match_from_transaction_values(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "张华峰" / "江西·农商银行(2026年03月04日09时54分56秒).xlsx"
        if not excel.exists():
            self.skipTest("本地未提供张华峰江西农商 xlsx 样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertNotIn("parser", route)

        self.assertEqual(route["reader_id"], "openpyxl_grid")
        self.assertEqual(route["decision"], "unmatched")
        self.assertEqual(route["bank"], "")
        self.assertEqual(route["account_type"], "")
        self.assertEqual(route["fingerprint_id"], "")

    def test_wechat_pay_proof_pdf_to_wps_excel_is_not_supported(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "赵景楚" / "微信支付交易明细证明(20250521-20260521)——【解压密码可在微信支付公众号查看】(1).xlsx"
        if not excel.exists():
            self.skipTest("本地未提供带异常数字单元格的微信支付交易明细证明 Excel 样本")

        with self.assertRaises(core.NotABankStatement) as cm:
            module.read_rows(str(excel))

        self.assertIn("Kingsoft PDF to WPS", str(cm.exception))
        self.assertIn("不作为原始流水接收", str(cm.exception))

    def test_native_wechat_excel_remains_supported(self):
        module = load_input_router()
        excel = TESTDATA_ROOT / "赵景楚" / "微信支付账单流水文件(20250521-20260521)——【解压密码可在微信支付公众号查看】.xlsx"
        if not excel.exists():
            self.skipTest("本地未提供微信官方 Excel 账单样本")

        result = module.read_rows(str(excel))
        route = result.route_info

        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["fingerprint_id"], "md5:e0c9c0799dd30d32ec34a26ccb9e8270")
        self.assertEqual(route["bank"], "微信支付")
        self.assertGreater(len(result.rows), 1000)

    def test_cib_biff_wide_export_routes_by_published_fingerprint(self):
        module = load_input_router()
        headers = [
            "唯一流水编号", "银行流水号", "账号", "户名", "凭证代号", "币种", "现/转",
            "借方金额(支出)", "贷方金额(收入)", "账户余额", "摘要", "对方账号",
            "对方户名", "对方银行", "对方行号", "记账日期", "交易时间", "用途", "备注",
        ]
        rows = [
            ["打印时间：2026-01-01\n活期账号：<ACCOUNT>\n户名：<OWNER>\n开户行：兴业银行"],
            headers,
            ["流水", "银行流水", "账号", "户名", "", "人民币", "转账", 1, 0, 99,
             "摘要", "对方账号", "对方户名", "对方银行", "", "2026-01-01",
             "2026-01-01 10:00:00", "用途", "备注"],
        ]
        context = {
            "metadata": {"application": "BIFF/XLS", "creator": "cib", "sheet": "Sheet0"},
            "styles": [],
            "date_patterns": ["yyyy-mm-dd", "yyyy-mm-dd hh:mm:ss"],
        }

        route = module.route_excel(rows, "Sheet0", context=context)

        self.assertEqual(route["decision"], "matched")
        self.assertEqual(route["fingerprint_id"], "md5:0c2a869c611aec5fd6b0255d2e6ba305")
        self.assertEqual(route["bank"], "兴业银行")
        self.assertEqual(route["account_type"], "对公")
        self.assertEqual(route["source_order"], "descending")
        self.assertEqual(route["column_mapping"]["借方金额(支出)"], "支出金额")
        self.assertEqual(route["column_mapping"]["贷方金额(收入)"], "收入金额")

if __name__ == "__main__":
    unittest.main()
