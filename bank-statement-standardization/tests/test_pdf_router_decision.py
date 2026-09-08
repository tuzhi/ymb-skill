import importlib.util
import sys
import unittest
from pathlib import Path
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

from _paths import TESTDATA_ROOT  # noqa: E402
from _pdf_route_test_helper import match_pdf_route  # noqa: E402
ROUTER_SPEC = importlib.util.spec_from_file_location(
    "router",
    CORE_PACKAGE / "ymb_standardization_core" / "readers" / "router.py")
router = importlib.util.module_from_spec(ROUTER_SPEC)
ROUTER_SPEC.loader.exec_module(router)

from ymb_standardization_core.readers.routing.rule_loader import (  # noqa: E402
    PdfRouteRule,
    apply_required_reader_header_gate,
    fingerprint_md5,
    load_pdf_route_rules,
    match_reader_date_formats,
    match_reader_probe,
    validate_routing_rule_items,
)
from ymb_standardization_core.readers.registry import FunctionPdfReader, PdfReaderRegistry  # noqa: E402
from ymb_standardization_core.readers.pdf import common, coordinate_table, line_table, table  # noqa: E402
from ymb_standardization_core.readers.pdf_input import (  # noqa: E402
    _extract_first_page_text,
    _prepare_pdf_reader_view,
    _probe_route_candidates,
    _route_pdf_from_text,
    read_pdf_rows,
)
from ymb_standardization_core import core as standardization_core  # noqa: E402
from ymb_standardization_core.transforms import repeated_header_bottom  # noqa: E402


class PdfRouterDecisionTests(unittest.TestCase):
    def test_rotated_uses_baseline_angle_not_italic_shear(self):
        import math

        rules = [{"rotated": True}]
        for matrix in [(1, 0, 0, 1), (1, 0, 0.21256, 1), (2, 0, 0.5, 2),
                       (0, 0, 0, 0), (1,), None]:
            with self.subTest(matrix=matrix):
                self.assertFalse(common.should_drop_char({"matrix": matrix}, rules))
        for angle, expected in [(0.5, False), (-0.5, False), (2, True),
                                (90, True), (150, True), (180, True), (-90, True)]:
            rad = math.radians(angle)
            matrix = (math.cos(rad), math.sin(rad), -math.sin(rad), math.cos(rad))
            with self.subTest(angle=angle):
                self.assertEqual(common.should_drop_char({"matrix": matrix}, rules), expected)
        # 同一条过滤规则的其他条件仍需同时满足。
        self.assertFalse(common.should_drop_char(
            {"text": "正文", "matrix": (0, 1, -1, 0)},
            [{"rotated": True, "text_any": ["水印"]}],
        ))

    class _ProbePage:
        width = 300
        height = 800

        def __init__(self, words, edges=()):
            self._words = list(words)
            self.edges = list(edges)
            self.extract_words_calls = 0

        def extract_words(self, **_kwargs):
            self.extract_words_calls += 1
            return list(self._words)

        def close(self):
            pass

    class _ProbePdf:
        def __init__(self, pages):
            self.pages = pages

    @staticmethod
    def _probe_word(index):
        return {
            "text": f"2025-01-{index + 1:02d}",
            "x0": 10,
            "x1": 70,
            "top": 100 + index * 10,
        }

    def test_vertical_boundary_probe_detects_ruled_rows(self):
        edges = [
            {
                "orientation": "v",
                "x0": x,
                "top": 110 + segment * 20,
                "bottom": 110 + segment * 20 + 15,
            }
            for x in (0, 100, 200, 300)
            for segment in range(5)
        ]
        page = self._ProbePage(
            [self._probe_word(index) for index in range(5)],
            edges=edges,
        )

        detected = coordinate_table._probe_pdf_vertical_boundary_table(
            self._ProbePdf([page]),
            row_anchor={"column": "交易日期", "pattern": r"^20\d{2}-\d{2}-\d{2}$"},
        )

        self.assertTrue(detected)
        self.assertEqual(page.extract_words_calls, 1)

    def test_vertical_boundary_probe_stops_at_three_pages(self):
        pages = [self._ProbePage([self._probe_word(0)]) for _ in range(4)]

        detected = coordinate_table._probe_pdf_vertical_boundary_table(
            self._ProbePdf(pages),
            row_anchor={"column": "交易日期", "pattern": r"^20\d{2}-\d{2}-\d{2}$"},
        )

        self.assertFalse(detected)
        self.assertEqual(
            [page.extract_words_calls for page in pages],
            [1, 1, 1, 0],
        )

    def test_vertical_boundary_probe_stops_at_one_hundred_rows(self):
        first = self._ProbePage([
            {
                "text": "2025-01-01",
                "x0": 10,
                "x1": 70,
                "top": 100 + index,
            }
            for index in range(120)
        ])
        second = self._ProbePage([self._probe_word(0)])

        detected = coordinate_table._probe_pdf_vertical_boundary_table(
            self._ProbePdf([first, second]),
            row_anchor={"column": "交易日期", "pattern": r"^20\d{2}-\d{2}-\d{2}$"},
        )

        self.assertFalse(detected)
        self.assertEqual(first.extract_words_calls, 1)
        self.assertEqual(second.extract_words_calls, 0)

    def test_coordinate_reader_does_not_run_both_full_strategies(self):
        expected = [["交易日期", "金额"], ["2025-01-01", "1.00"]]
        with (
            mock.patch.object(
                coordinate_table,
                "_probe_pdf_vertical_boundary_table",
                return_value=False,
            ),
            mock.patch.object(
                coordinate_table,
                "_extract_pdf_vertical_boundary_table_rows",
                side_effect=AssertionError("vertical strategy must not run"),
            ),
            mock.patch.object(
                coordinate_table,
                "_extract_pdf_coordinate_table_rows",
                return_value=expected,
            ) as coordinate_reader,
            mock.patch.object(
                coordinate_table,
                "_starts_with_text_separator_table",
                return_value=False,
            ),
        ):
            rows = coordinate_table.read(self._ProbePdf([]), {})

        self.assertEqual(rows, expected)
        coordinate_reader.assert_called_once()

    def test_coordinate_reader_uses_detected_text_separator_strategy_directly(self):
        expected = [["交易日期", "金额"], ["2025-01-01", "1.00"]]
        with (
            mock.patch.object(
                coordinate_table,
                "_starts_with_text_separator_table",
                return_value=True,
            ) as separator_probe,
            mock.patch.object(
                coordinate_table,
                "_extract_pdf_text_separator_table_rows",
                return_value=expected,
            ) as separator_reader,
            mock.patch.object(
                coordinate_table,
                "_probe_pdf_vertical_boundary_table",
                side_effect=AssertionError("detected separator format must not probe boundaries"),
            ),
            mock.patch.object(
                coordinate_table,
                "_extract_pdf_coordinate_table_rows",
                side_effect=AssertionError("detected separator format must not parse coordinates"),
            ),
        ):
            rows = coordinate_table.read(self._ProbePdf([]), {})

        self.assertEqual(rows, expected)
        separator_probe.assert_called_once()
        separator_reader.assert_called_once()

    def test_text_separator_probe_respects_bottom_body_boundary(self):
        page = self._ProbePage([
            {"text": "2025/07/04", "x0": 20, "top": 511.3},
            {"text": "17:18:11", "x0": 20, "top": 518.3},
            {"text": "_" * 40, "x0": 20, "top": 563.98},
            {"text": "打印渠道:企业网银", "x0": 20, "top": 574.0},
        ])
        page.height = 595

        detected = coordinate_table._starts_with_text_separator_table(
            self._ProbePdf([page]),
            word_filters={"drop_words_below_page_bottom": 45},
        )

        self.assertFalse(detected)

    def test_coordinate_stop_line_uses_original_fractional_top(self):
        stop_top = coordinate_table._coordinate_stop_top(
            [{"text": "停止标记", "x0": 10, "top": 563.98}],
            word_filters={"stop_line_contains_any": ["停止标记"]},
        )

        self.assertEqual(stop_top, 563.98)

    def test_first_page_cache_survives_routing_until_reader_consumes_it(self):
        class CachedPage:
            width = 300

            def __init__(self):
                self.close_calls = 0

            def extract_text(self):
                return "交易明细 2025-01-01"

            def dedupe_chars(self):
                return self

            def extract_words(self, **_kwargs):
                return []

            def close(self):
                self.close_calls += 1

        page = CachedPage()
        pdf = mock.Mock(
            pages=[page],
            metadata={},
        )

        text = _extract_first_page_text(pdf)
        with mock.patch(
            "ymb_standardization_core.readers.router.collect_pdf_route_candidates",
            return_value={"decision": "matched"},
        ):
            _route_pdf_from_text(pdf, text, ())

        self.assertEqual(page.close_calls, 0)

    def test_first_page_routing_text_deduplicates_overlapping_glyphs(self):
        class DuplicatedPage:
            def __init__(self, text):
                self.text = text

            def dedupe_chars(self):
                return type(self)("中国工商银行借记账户历史明细")

            def extract_text(self):
                return self.text

        pdf = type("FakePdf", (), {
            "pages": [DuplicatedPage("中国工商银银行行借借记记")],
        })()

        self.assertEqual(
            _extract_first_page_text(pdf),
            "中国工商银行借记账户历史明细",
        )

    def test_rotated_chars_removed_before_candidate_selection_including_fulltext(self):
        class Page:
            def __init__(self, chars):
                self.chars = chars

            def filter(self, predicate):
                return Page([char for char in self.chars if predicate(char)])

            def dedupe_chars(self):
                return self

            def extract_text(self):
                return "".join(char["text"] for char in self.chars)

            def close(self):
                pass

        page = Page([
            {"text": "兴业银行", "matrix": (1, 0, 0, 1)},
            {"text": "水印", "matrix": (0.5, 0.866, -0.866, 0.5)},
            {"text": "交易明细", "matrix": (1, 0, 0, 1)},
        ])
        pdf = mock.Mock(pages=[page], metadata={"Producer": "test"})
        prefix = "ymb_standardization_core.readers.pdf_input."
        with mock.patch(prefix + "_open_pdf") as opened, mock.patch(
            prefix + "_route_pdf_from_text", return_value={"decision": "unmatched"}
        ) as route, mock.patch(
            prefix + "_probe_route_candidates", return_value={"decision": "matched_incomplete"}
        ) as probe:
            opened.return_value.__enter__.return_value = pdf
            read_pdf_rows("unused.pdf")

        self.assertEqual(route.call_count, 2)  # 首页与全文回退均使用清洁证据。
        for call in route.call_args_list:
            self.assertEqual(call.args[1], "兴业银行交易明细")
            self.assertEqual(call.args[0].metadata, pdf.metadata)
        self.assertIs(probe.call_args.args[0], pdf)  # Reader 仍接收原 PDF。
        self.assertEqual(page.extract_text(), "兴业银行水印交易明细")

    def test_coordinate_boundaries_use_gap_between_header_boxes(self):
        boundaries = coordinate_table._coordinate_boundaries(
            841.875,
            [316.23752, 385.46252, 495.78751],
            header_spans=[
                (316.23752, 379.23752),
                (385.46252, 448.46252),
                (495.78751, 513.78751),
            ],
        )

        self.assertAlmostEqual(boundaries[1], 382.35002, places=5)
        self.assertAlmostEqual(boundaries[2], 440.625015, places=5)

    def test_coordinate_boundaries_use_header_centers_when_boxes_overlap(self):
        boundaries = coordinate_table._coordinate_boundaries(
            300,
            [100, 170],
            header_spans=[(100, 180), (170, 230)],
        )

        self.assertEqual(boundaries, [0, 170.0, 310])

    def test_pdf_reader_view_applies_yaml_filters_to_every_page(self):
        calls = []

        class FakePage:
            def __init__(self, chars):
                self.chars = chars

            def dedupe_chars(self):
                calls.append("dedupe")
                return self

            def filter(self, predicate):
                calls.append("filter")
                return FakePage([char for char in self.chars if predicate(char)])

            def extract_text(self):
                return "".join(char["text"] for char in self.chars)

        class FakePdf:
            def __init__(self):
                self.pages = [
                    FakePage([
                        {"text": "正", "matrix": (1, 0, 0, 1)},
                        {"text": "W", "matrix": (0, 1, -1, 0)},
                    ]),
                    FakePage([
                        {"text": "文", "matrix": (1, 0, 0, 1)},
                        {"text": "M", "matrix": (0, 1, -1, 0)},
                    ]),
                ]

        raw_pdf = FakePdf()
        clean_pdf = _prepare_pdf_reader_view(raw_pdf, {
            "dedupe_chars": True,
            "drop_chars": [{"rotated": True}],
        })

        self.assertIsNot(clean_pdf, raw_pdf)
        self.assertEqual(
            [page.extract_text() for page in clean_pdf.pages],
            ["正", "文"],
        )
        self.assertEqual(calls, ["dedupe", "filter", "dedupe", "filter"])
        self.assertIs(_prepare_pdf_reader_view(raw_pdf, {}), raw_pdf)

    def test_pdf_text_extraction_releases_each_page_cache(self):
        calls = []

        class FakePage:
            def __init__(self, text):
                self.text = text

            def extract_text(self):
                calls.append(f"extract:{self.text}")
                return self.text

            def close(self):
                calls.append(f"close:{self.text}")

        pdf = type("FakePdf", (), {"pages": [FakePage("一"), FakePage("二")]})()

        self.assertEqual(common.extract_pdf_text(pdf), "一\n二")
        self.assertEqual(
            calls,
            ["extract:一", "close:一", "extract:二", "close:二"],
        )

    def test_pdf_reader_registry_has_stable_reader_ids_and_rejects_duplicates(self):
        self.assertEqual(
            router.pdf_reader_registry().ids(),
            (
                "pdfplumber_table",
                "pdfplumber_line_table",
                "pdfplumber_text_lines",
                "pdfplumber_coordinate_table",
            ),
        )

        registry = PdfReaderRegistry()
        reader = FunctionPdfReader("demo", lambda _pdf, _options: [["header"]])
        registry.register(reader)
        with self.assertRaisesRegex(ValueError, "duplicate PDF reader_id"):
            registry.register(reader)

    def test_pdf_cell_joins_line_breaks_without_removing_inline_spaces(self):
        self.assertEqual(
            common._clean_pdf_cell("华炬 (浦江\n) 金属制品有限公司"),
            "华炬 (浦江) 金属制品有限公司",
        )
        self.assertEqual(
            common._clean_pdf_cell("2026-\n03-10\n09:54:35"),
            "2026-03-1009:54:35",
        )

    def test_coordinate_cell_preserves_same_line_spaces_only(self):
        self.assertEqual(
            coordinate_table._coordinate_cell_text([
                (10.0, 10.0, "ABC"),
                (10.0, 40.0, "Trading"),
                (20.0, 10.0, "Co.,"),
                (20.0, 40.0, "Ltd."),
            ]),
            "ABC TradingCo., Ltd.",
        )
        self.assertEqual(
            coordinate_table._coordinate_cell_text([
                (10.0, 10.0, "华炬(浦江"),
                (20.0, 10.0, ")金属制品有限公司"),
            ]),
            "华炬(浦江)金属制品有限公司",
        )

    def test_coordinate_header_adapts_to_sub_point_anchor_drift(self):
        headers = [
            "交易日期", "收入金额", "支出金额", "余额",
            "对方户名", "对方账号", "交易摘要",
        ]
        tops = [
            117.7714, 118.3520, 117.6397, 117.6386,
            118.2205, 118.2503, 117.6435,
        ]
        words = [
            {
                "text": header,
                "x0": index * 70.0,
                "x1": index * 70.0 + 40.0,
                "top": top,
                "bottom": top + 7.5146,
            }
            for index, (header, top) in enumerate(zip(headers, tops))
        ]

        _top, actual_headers, starts, _spans = coordinate_table._coordinate_header(
            words,
            headers,
        )

        self.assertEqual(actual_headers, headers)
        self.assertEqual(starts, [index * 70.0 for index in range(7)])

    def test_coordinate_header_tolerance_is_ten_percent_of_anchor_height(self):
        matches = [
            {
                "anchor_center": center,
                "anchor_height": 7.5146,
            }
            for center in [
                121.5287, 122.1093, 121.3969, 121.3959,
                121.9778, 122.0076, 121.4008,
            ]
        ]

        tolerance = coordinate_table._adaptive_header_y_tolerance(matches)

        self.assertAlmostEqual(tolerance, 0.75146, places=6)

    def test_coordinate_header_tolerance_scales_with_font_height(self):
        matches = [
            {"anchor_center": center, "anchor_height": 20.0}
            for center in [100.0, 100.5, 101.4]
        ]

        self.assertEqual(
            coordinate_table._adaptive_header_y_tolerance(matches),
            2.0,
        )

    def test_coordinate_groups_preserve_unrounded_top(self):
        words = [{"top": 158.12}, {"top": 158.14}]
        self.assertEqual(list(coordinate_table._group_words_by_top(words)), [158.12, 158.14])

    def test_coordinate_header_drift_does_not_chain_merge(self):
        matches = [
            (center, str(index), {"anchor_center": center, "anchor_height": 10.0})
            for index, center in enumerate([100.0, 100.8, 101.6])
        ]
        self.assertEqual(
            [len(cluster) for cluster in coordinate_table._cluster_header_matches(matches)],
            [2, 1],
        )

    def test_coordinate_preamble_excludes_entire_header_band(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        headers = ["收/支", "交易对方", "商品说明"]
        words = [{"text": "交易类型：", "top": 145.0, "x0": 0}]
        words += [
            {"text": text, "top": top, "bottom": top + 10, "x0": i * 50, "x1": i * 50 + 30}
            for i, (text, top) in enumerate(zip(headers, [158.12, 158.5, 158.9]))
        ]
        top, actual, _, _ = coordinate_table._coordinate_header(words, headers)
        self.assertEqual(top, 158.12)
        self.assertEqual(actual, headers)
        page = SimpleNamespace(width=500)
        with patch.object(coordinate_table, "_coordinate_page_words", return_value=words), patch.object(
            coordinate_table, "close_pdf_page"
        ):
            self.assertEqual(coordinate_table._coordinate_metadata_preamble(
                SimpleNamespace(pages=[page]), {"reader_header_candidates": headers}
            ), "")

    def test_coordinate_header_does_not_merge_real_multiline_headers(self):
        headers = [
            "交易日期", "收入金额", "支出金额",
            "余额", "对方户名", "对方账号",
        ]
        words = [
            {
                "text": header,
                "x0": index * 70.0,
                "x1": index * 70.0 + 40.0,
                "top": 100.0 if index < 3 else 108.0,
                "bottom": 107.5 if index < 3 else 115.5,
            }
            for index, header in enumerate(headers)
        ]

        _top, actual_headers, _starts, _spans = coordinate_table._coordinate_header(
            words,
            headers,
        )

        self.assertEqual(actual_headers, headers[:3])

    def test_coordinate_repeated_header_ends_at_configured_marker_before_first_anchor(self):
        words = [
            {"text": "记账日期", "top": 43.6, "bottom": 53.4},
            {"text": "Transaction", "top": 60.9, "bottom": 70.7},
            {"text": "Amount", "top": 72.9, "bottom": 82.7},
            {"text": "Amount", "top": 120.0, "bottom": 129.8},
        ]

        self.assertEqual(
            repeated_header_bottom(
                words,
                header_top=43.6,
                first_anchor_top=90.5,
                config={"end_markers": ["Amount"]},
            ),
            82.7,
        )

    def test_pdf_table_cross_page_continuation_is_explicit_and_column_wise(self):
        class FakePage:
            def __init__(self, rows):
                self.rows = rows

            def extract_tables(self):
                return [self.rows]

        class FakePdf:
            def __init__(self, pages):
                self.pages = pages

        header = ["序号", "交易时间", "对方账号", "对方户名", "支出", "收入", "账户余额"]
        pdf = FakePdf([
            FakePage([
                header,
                ["553", "2025-\n03-14", "10010122301100", "", "340", "", "59267.77"],
            ]),
            FakePage([
                header,
                ["", "14:52:19", "1005", "", "", "", ""],
                ["554", "2025-\n03-14\n14:52:16", "100101223011001005", "", "50317.66", "", "59607.77"],
            ]),
        ])
        unchanged = table._extract_pdf_tables_default(pdf)
        merged = table._extract_pdf_tables_default(
            pdf,
            row_anchor={
                "column": "序号",
                "pattern": r"^\d+$",
                "continuation": "until_next_anchor_across_pages",
            },
        )

        self.assertEqual(len(unchanged), 4)
        self.assertEqual(len(merged), 3)
        self.assertEqual(merged[1][0], "553")
        self.assertEqual(merged[1][1], "2025-03-1414:52:19")
        self.assertEqual(merged[1][2], "100101223011001005")

    def test_coordinate_reader_repairs_datetime_split_across_physical_pages(self):
        headers = ["交易时间", "币种", "交易金额", "账户余额"]
        previous = [
            "2025-12-31 06:36:512025-12-30 16:23:",
            "人民币",
            "+53620.64",
            "232756.27",
        ]
        continuation = ["57", "人民币", "-30000.00", "179135.63"]

        repaired = coordinate_table._merge_coordinate_datetime_page_boundary(
            previous,
            continuation,
            headers,
            ["yyyy-mm-dd hh:mm:ss"],
        )

        self.assertTrue(repaired)
        self.assertEqual(previous[0], "2025-12-31 06:36:51")
        self.assertEqual(continuation[0], "2025-12-30 16:23:57")

    def test_coordinate_reader_leaves_normal_page_boundary_rows_unchanged(self):
        headers = ["交易时间", "币种"]
        previous = ["2025-12-31 06:36:51", "人民币"]
        continuation = ["2025-12-30 16:23:57", "人民币"]

        repaired = coordinate_table._merge_coordinate_datetime_page_boundary(
            previous,
            continuation,
            headers,
            ["yyyy-mm-dd hh:mm:ss"],
        )

        self.assertFalse(repaired)
        self.assertEqual(previous[0], "2025-12-31 06:36:51")
        self.assertEqual(continuation[0], "2025-12-30 16:23:57")

    def test_coordinate_reader_uses_yaml_datetime_format(self):
        headers = ["交易时间", "币种"]
        previous = [
            "2025/12/31 06:36:512025/12/30 16:23:",
            "人民币",
        ]
        continuation = ["57", "人民币"]

        repaired = coordinate_table._merge_coordinate_datetime_page_boundary(
            previous,
            continuation,
            headers,
            ["yyyy/mm/dd hh:mm:ss"],
        )

        self.assertTrue(repaired)
        self.assertEqual(previous[0], "2025/12/31 06:36:51")
        self.assertEqual(continuation[0], "2025/12/30 16:23:57")

    def test_pdf_table_column_transform_uses_actual_header_after_preamble(self):
        rows = [
            ["交易明细对应时间段", "2025-01-01 至 2025-12-31", ""],
            ["交易单号", "交易时间", "交易对方"],
            ["1001", "2025-01-01 12:00:00", "做路沿石，\n火烧板，吸\n水砖，"],
        ]
        output = []

        common._append_pdf_table_rows(
            output,
            rows,
            None,
        )

        self.assertEqual(output[2][2], "做路沿石，火烧板，吸水砖，")

    def test_pdfplumber_table_rows_can_use_pdfplumber_line_table_reader(self):
        path = (
            TESTDATA_ROOT / "斑马商业对公流水"
            / "斑马商业招行一般户（青山湖支行）-1221流水.1.pdf"
        )

        _preamble, rows, route_info = read_pdf_rows(str(path))

        self.assertEqual(route_info["reader_id"], "pdfplumber_line_table")
        self.assertEqual(route_info["fingerprint_id"], "md5:1de98a4d0d435b5daca86f7338ccd7e0")
        self.assertEqual(route_info["bank"], "招商银行")
        self.assertEqual(route_info["preamble_mapping"], {"用户所属公司": "本方名称"})
        self.assertEqual(rows[0], [
            "交易日期",
            "借方(出账)",
            "贷方(入账)",
            "余额",
            "摘要",
            "收(付)方名称",
            "收(付)方账号",
            "交易类型",
        ])
        self.assertEqual(len(rows) - 1, 1377)
        self.assertEqual(rows[1][0], "2025-01-1517:42:45")
        self.assertEqual(rows[1][1], "1,564.14")
        self.assertEqual(rows[1][3], "411.64")
        self.assertEqual(rows[2][0], "2025-02-0307:55:20")
        self.assertEqual(rows[2][5], "对公中间业务收入-网上其他收入")
        self.assertEqual(rows[2][6], "979154850070019810")
        self.assertEqual(rows[11][5], "上海寻梦信息技术有限公司")

    def test_pdfplumber_line_table_reader_does_not_call_default_extract_tables(self):
        path = (
            TESTDATA_ROOT / "斑马商业对公流水"
            / "斑马商业招行一般户（青山湖支行）-1221流水.1.pdf"
        )
        original = table._extract_pdf_tables_default
        try:
            table._extract_pdf_tables_default = lambda _pdf: (_ for _ in ()).throw(
                AssertionError("pdfplumber_line_table must not call extract_tables()")
            )

            _preamble, rows, route_info = read_pdf_rows(str(path))

            self.assertEqual(route_info["reader_id"], "pdfplumber_line_table")
            self.assertEqual(len(rows) - 1, 1377)
        finally:
            table._extract_pdf_tables_default = original

    def test_line_table_normalizes_split_datetime_from_declared_format(self):
        rows = [
            ["交易时间", "余额"],
            ["2026-08-1815:27:43", "580101.44"],
        ]

        normalized = line_table._normalize_datetimes(
            rows,
            ["yyyy-mm-dd hh:mm:ss"],
        )

        self.assertEqual(normalized[1][0], "2026-08-18 15:27:43")
        self.assertEqual(rows[1][0], "2026-08-1815:27:43")

    def test_reader_rows_report_only_expected_date_patterns(self):
        rows = [
            ["交易时间", "余额"],
            ["2026-08-18 15:27:43", "580101.44"],
        ]

        result = match_reader_date_formats(
            ["yyyy-mm-dd hh:mm:ss", "yyyy/mm/dd hh:mm:ss"],
            rows,
        )

        self.assertEqual(result, ["yyyy-mm-dd hh:mm:ss"])

    def test_reader_rows_allow_declared_date_before_compact_time(self):
        result = match_reader_date_formats(
            ["yyyy-mm-dd"],
            [["交易日期"], ["2025-01-1517:42:45"]],
        )

        self.assertEqual(result, ["yyyy-mm-dd"])

    def test_reader_date_column_can_match_date_part_of_declared_datetime(self):
        result = match_reader_date_formats(
            ["yyyy-mm-dd hh:mm:ss"],
            [["记账日期", "余额"], ["2025-06-05", "50.09"]],
        )

        self.assertEqual(result, ["yyyy-mm-dd hh:mm:ss"])

    def test_candidate_reader_probe_must_satisfy_its_yaml_before_selection(self):
        probe = {
            "id": "md5:test",
            "fingerprint_id": "md5:test",
            "reader_id": "pdfplumber_line_table",
            "reader_probe_headers": ["交易时间", "余额"],
            "date_formats": ["yyyy-mm-dd hh:mm:ss"],
            "missing_required_columns": [],
        }
        route = {
            "decision": "candidate_probe",
            "reader_id": "none",
            "candidates": [probe],
        }
        rows = [
            ["交易时间", "余额"],
            ["2026-08-18 15:27:43", "580101.44"],
        ]
        pdf = mock.Mock(pages=[object(), object()], metadata={})

        with (
            mock.patch(
                "ymb_standardization_core.readers.pdf_input._prepare_pdf_reader_view",
                return_value=pdf,
            ),
            mock.patch(
                "ymb_standardization_core.readers.pdf_input._probe_pdf_rows_by_reader",
                return_value=rows,
            ),
        ):
            result_route = _probe_route_candidates(pdf, "账户明细", route)

        self.assertEqual(result_route["decision"], "matched")
        self.assertEqual(result_route["fingerprint_id"], "md5:test")
        self.assertEqual(
            result_route["date_format_evidence"],
            ["yyyy-mm-dd hh:mm:ss"],
        )

    def test_probe_selects_only_candidate_whose_reader_rows_match_yaml(self):
        candidates = [
            {
                "id": "md5:wrong",
                "fingerprint_id": "md5:wrong",
                "reader_id": "pdfplumber_table",
                "reader_probe_headers": ["交易日期", "支出金额"],
                "date_formats": [],
                "missing_required_columns": [],
            },
            {
                "id": "md5:right",
                "fingerprint_id": "md5:right",
                "reader_id": "pdfplumber_line_table",
                "reader_probe_headers": ["交易时间", "收入金额"],
                "date_formats": [],
                "missing_required_columns": [],
            },
        ]
        route = {
            "decision": "candidate_probe",
            "reader_id": "none",
            "candidates": candidates,
        }
        pdf = mock.Mock(pages=[object()], metadata={})

        def probe_rows(_pdf, _reader_id, candidate):
            if candidate["fingerprint_id"] == "md5:right":
                return [["交易时间", "收入金额"], ["2026-08-18", "1.00"]]
            return [["账号", "户名"], ["1", "某公司"]]

        with (
            mock.patch(
                "ymb_standardization_core.readers.pdf_input._prepare_pdf_reader_view",
                return_value=pdf,
            ),
            mock.patch(
                "ymb_standardization_core.readers.pdf_input._probe_pdf_rows_by_reader",
                side_effect=probe_rows,
            ),
        ):
            result = _probe_route_candidates(pdf, "交易明细", route)

        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["fingerprint_id"], "md5:right")

    def test_reader_probe_rejects_candidate_with_wrong_headers(self):
        result = match_reader_probe(
            {
                "reader_probe_headers": ["交易时间", "账户余额"],
                "date_formats": [],
            },
            [["日期", "余额"], ["2026-08-18", "1.00"]],
        )

        self.assertIsNone(result)

    def test_reader_probe_does_not_reuse_page_text_date_evidence(self):
        result = match_reader_probe(
            {
                "reader_probe_headers": ["交易时间", "账户余额"],
                "date_formats": ["yyyy-mm-dd hh:mm:ss"],
                "date_format_evidence": ["yyyy-mm-dd hh:mm:ss"],
            },
            [["交易时间", "账户余额"], ["无法解析", "1.00"]],
        )

        self.assertIsNone(result)

    def test_line_table_candidate_probe_reads_only_first_page(self):
        pdf = mock.Mock(pages=[object(), object()], metadata={})
        rows = [["交易时间"], ["2026-08-1815:27:43"]]

        with mock.patch.object(
            line_table,
            "_extract_pdf_tables_from_horizontal_lines",
            return_value=rows,
        ) as extract:
            result = line_table.READER.probe(
                pdf,
                {"date_formats": ["yyyy-mm-dd hh:mm:ss"]},
            )

        self.assertEqual(result[1][0], "2026-08-18 15:27:43")
        probe_pdf = extract.call_args.args[0]
        self.assertEqual(len(probe_pdf.pages), 1)
        extract.assert_called_once_with(probe_pdf)

    def test_pdfplumber_coordinate_table_reader_groups_separator_rows(self):
        path = (
            TESTDATA_ROOT / "罗美英"
            / "交易明细记录SHLSMX20260602415882_1.pdf"
        )

        _preamble, rows, route_info = read_pdf_rows(str(path))

        self.assertEqual(route_info["reader_id"], "pdfplumber_coordinate_table")
        self.assertEqual(route_info["fingerprint_id"], "md5:350f23537180795535cad737d2e0c06b")
        self.assertEqual(rows[0], [
            "交易时间",
            "存入/支取",
            "对方账号",
            "对方户名",
            "对方行",
            "交易后余额",
            "交易渠道",
            "摘要",
            "备注",
        ])
        self.assertEqual(len(rows) - 1, 2000)
        self.assertEqual(rows[1], [
            "2025-06-04 09:29:38",
            "-30870.00",
            "6228482328664065375",
            "朱小平",
            "中国农业银行股份 有限公司",
            "1525858.00",
            "核心渠道",
            "转帐",
            "２０２５０６０２货款",
        ])
        self.assertIn(
            [
                "2025-06-04 09:50:44", "+10710.00", "3118083303100200700151",
                "/", "广东顺德农村商业 银行股份有限公司", "1294238.00",
                "核心渠道", "冲销", "/ 补记 /",
            ],
            rows,
        )
        self.assertTrue(any(row[0] == "2025-06-13 11:12:15" and row[2] == "" for row in rows[1:]))
        self.assertIn(
            [
                "2025-07-03 09:35:33", "-6980.00", "6228482328338011870",
                "周海燕", "中国农业银行股份 有限公司", "292144.21",
                "核心渠道", "转帐", "２０２５０７０２货款",
            ],
            rows,
        )

    def test_pdfplumber_coordinate_table_reader_groups_words_by_serial_number(self):
        cases = [
            (
                "程旭/江西嘟咔熊网商银行对账单2025.1.1-2025.12.31.pdf",
                1088,
                ["1", "2025010111120520154700490932671", "2025-01-0100:01:52"],
                ("77", "0.73"),
            ),
            (
                "程旭/鼎信网商银行2025.1.1-2025.7.31交易明细.pdf",
                1402,
                ["1", "2025010111120520156900087157781", "2025-01-0100:01:52"],
                ("151", "0.24"),
            ),
            (
                "程旭/鼎信网商银行2025.8.1-2025.12.31交易明细.pdf",
                2371,
                ["1", "2025080111120520156900426641531", "2025-08-0100:01:52"],
                ("1342", "5.33"),
            ),
        ]

        for relative_path, expected_rows, expected_prefix, income_example in cases:
            with self.subTest(relative_path=relative_path):
                path = TESTDATA_ROOT / relative_path

                _preamble, rows, route_info = read_pdf_rows(str(path))

                self.assertEqual(route_info["reader_id"], "pdfplumber_coordinate_table")
                self.assertEqual(route_info["fingerprint_id"], "md5:cccf7815c4118910b72612de7a9a8d0b")
                self.assertEqual(rows[0], route_info["reader_headers"])
                self.assertEqual(rows[0], [
                    "序号",
                    "账务流水号",
                    "提交时间",
                    "交易时间",
                    "交易名称",
                    "借方金额（收）",
                    "贷方金额（支）",
                    "余额",
                    "对方户名",
                    "对方账号",
                    "对方机构",
                    "备注",
                ])
                self.assertEqual(len(rows) - 1, expected_rows)
                self.assertEqual(rows[1][:3], expected_prefix)
                self.assertEqual(
                    route_info["column_mapping"]["借方金额（收）"],
                    "收入金额",
                )
                self.assertEqual(
                    route_info["column_mapping"]["贷方金额（支）"],
                    "支出金额",
                )

                header = rows[0]
                serial, amount = income_example
                example = next(row for row in rows[1:] if row[0] == serial)
                self.assertEqual(example[header.index("借方金额（收）")], amount)
                self.assertEqual(example[header.index("贷方金额（支）")], "")

                records = []
                for row in rows[1:]:
                    record = {}
                    for index, source_field in enumerate(header):
                        target_field = route_info["column_mapping"].get(source_field)
                        if target_field:
                            record[target_field] = row[index]
                    records.append(record)
                continuity_rows = standardization_core.continuity_rows(records)
                order, _strategy = standardization_core.best_continuity_order(
                    continuity_rows,
                )
                ordered_rows = [continuity_rows[index] for index in order]
                self.assertEqual(
                    standardization_core.balance_break_indices(ordered_rows),
                    [],
                )

    def test_pdfplumber_coordinate_table_reader_uses_composite_header_from_columns(self):
        path = TESTDATA_ROOT / "陈国付103135" / "26060214275857136186.pdf"

        _preamble, rows, route_info = read_pdf_rows(str(path))

        self.assertEqual(route_info["reader_id"], "pdfplumber_coordinate_table")
        self.assertEqual(rows[0], [
            "交易日期",
            "交易时间",
            "交易摘要",
            "交易金额",
            "本次余额",
            "对手信息",
            "日 志 号",
            "交易渠道",
            "交易附言",
        ])
        self.assertEqual(len(rows) - 1, 395)
        self.assertEqual(rows[6], [
            "20250608",
            "",
            "短信费",
            "-2.50",
            "670.14",
            "081701940050307",
            "R016358142",
            "",
            "短信费",
        ])
        self.assertEqual(rows[23][5], "国网江西省电力有限公司")
        self.assertEqual(rows[23][8], "")
        self.assertEqual(rows[51][7], "大额支付")
        self.assertEqual(rows[51][8], "网商银行转账")

    def test_jiangxi_yumin_pdf_uses_coordinate_table_reader(self):
        path = TESTDATA_ROOT / "陈国付103135" / "APPLY2026060214573700135618149968_trade_history_sign.pdf"

        _preamble, rows, route_info = read_pdf_rows(str(path))

        self.assertEqual(route_info["reader_id"], "pdfplumber_coordinate_table")
        self.assertEqual(rows[0], [
            "交易日期",
            "业务摘要",
            "交易金额(元)",
            "账户余额(元)",
            "交易币种",
            "交易类别",
            "对方户名",
            "对方账号",
        ])
        self.assertEqual(len(rows) - 1, 289)
        self.assertEqual(rows[7], [
            "2025-06-30",
            "转出",
            "50.00",
            "1194.45",
            "人民币",
            "行内转账支取（非支票）",
            "陈国泉",
            "6236433910000395765",
        ])
        self.assertEqual(rows[22][6], "丰城华英种鸭有限公司")
        self.assertEqual(rows[22][7], "14081901040002355")
        self.assertEqual(rows[26][5], "银联全渠道贷记发卡侧入账")
        self.assertEqual(rows[26][6], "银联待清算往来")

    def test_jiangxi_rural_commercial_pdf_uses_coordinate_table_reader(self):
        path = TESTDATA_ROOT / "艾晓林" / "江西·农商银行(2026年05月20日11时29分50秒)-2.pdf"

        _preamble, rows, route_info = read_pdf_rows(str(path))

        self.assertEqual(route_info["reader_id"], "pdfplumber_coordinate_table")
        self.assertEqual(rows[0], [
            "记账日期",
            "交易金额(元)",
            "交易后余额(元)",
            "交易摘要",
            "对方户名",
            "对方账号",
        ])
        self.assertEqual(len(rows) - 1, 1328)
        target = next(row for row in rows[1:] if row[0] == "2025-06-12" and row[1] == "-41,100.00")
        self.assertEqual(target, [
            "2025-06-12",
            "-41,100.00",
            "832,420.54",
            "跨行转出-南昌巨鲸农牧发展有限公司",
            "南昌巨鲸农牧发展有限公司",
            "36050182035200000593",
        ])

    def test_zhejiang_qyrcb_pdf_uses_coordinate_table_reader_with_anchor_blocks(self):
        path = TESTDATA_ROOT / "李先根" / "GRZD-9A202606081958362818-20250608-20260607-X_unsign_sign_18831.pdf"
        if not path.exists():
            self.skipTest("本地未提供李先根 GRZD 浙江庆元农商 PDF 样本")

        _preamble, rows, route_info = read_pdf_rows(str(path))

        self.assertEqual(route_info["reader_id"], "pdfplumber_coordinate_table")
        self.assertEqual(route_info["fingerprint_id"], "md5:bb38be0a2f2c1a510c75b839dc0588fb")
        self.assertEqual(rows[0], [
            "交易日期",
            "币种",
            "交易摘要",
            "交易金额",
            "账户余额",
            "对方账号",
            "对方户名",
            "对方行",
            "交易渠道",
            "备注",
        ])
        self.assertEqual(len(rows) - 1, 240)
        target = next(
            row for row in rows[1:]
            if row[0] == "2025-06-16" and row[2] == "汇出" and row[3] == "-168.65"
        )
        self.assertEqual(target[5], "201000022997361")
        self.assertEqual(target[6], "庆元县供排水有限公司水费专户")
        self.assertEqual(target[8], "人行接口（大小额）")

    def test_pdf_specialized_routes_are_loaded_from_config(self):
        rules = load_pdf_route_rules()

        by_id = {rule.id: rule for rule in rules}
        for fingerprint_id in [
            "md5:9e511d80594efdc217b4ce8a6d1cfd5a",
            "md5:ba0374ff76b34443a8c555c3f52f83dd",
            "md5:8b7eb4a358baef59f85210a5f15d28cc",
            "md5:bb38be0a2f2c1a510c75b839dc0588fb",
            "md5:ad9958268d66435c0cba9f63bd3f8a34",
            "md5:736db5142663fe121ee00a19d869e2a9",
        ]:
            self.assertIn(fingerprint_id, by_id)
        self.assertEqual(rules[0].bank, "中国农业银行")
        self.assertEqual(rules[0].file_type, "pdf")
        self.assertTrue(rules[0].id.startswith("md5:"))

        self.assertEqual(by_id["md5:9e511d80594efdc217b4ce8a6d1cfd5a"].account_type, "个人")
        for marker in ["交易日期", "交易时间", "交易摘要", "交易金额", "本次余额", "对手信息", "日 志 号", "交易渠道", "交易附言"]:
            self.assertIn(marker, by_id["md5:9e511d80594efdc217b4ce8a6d1cfd5a"].column_markers)
        self.assertEqual(by_id["md5:ad9958268d66435c0cba9f63bd3f8a34"].account_type, "对公")
        self.assertEqual(by_id["md5:aecf32d3b7fafab4b468106cd8a06d3a"].account_type, "对公")
        for marker in ["收/支/其他", "金额(元)", "交易对方", "商户单号"]:
            self.assertIn(marker, by_id["md5:736db5142663fe121ee00a19d869e2a9"].column_markers)

    def test_pdf_route_config_uses_fingerprint_columns_for_layout_and_mapping(self):
        rules_path = CORE_PACKAGE / "ymb_standardization_core" / "config" / "routing" / "routing_rules.yaml"
        items = [
            item for item in yaml.safe_load(rules_path.read_text(encoding="utf-8"))
            if item.get("file_type") == "pdf"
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
            self.assertFalse("all" in columns and "required" in columns)
            required = columns.get("required") if "required" in columns else columns.get("all")
            self.assertIsInstance(required, dict)
            self.assertTrue(required)
            optional = columns.get("optional") or {}
            self.assertIsInstance(optional, dict)
            for source, config in optional.items():
                self.assertTrue(source)
                self.assertIsInstance(config, dict)
                self.assertIn(config.get("qc", "optional"), {"optional", "required"})

    def test_routing_yaml_has_no_legacy_capability_locations(self):
        rules_path = CORE_PACKAGE / "ymb_standardization_core" / "config" / "routing" / "routing_rules.yaml"
        items = yaml.safe_load(rules_path.read_text(encoding="utf-8"))

        for item in items:
            self.assertNotIn("source_order", item)
            fingerprint = item.get("fingerprint") or {}
            self.assertNotIn("word_filters", fingerprint)
            options = item.get("reader_options") or {}
            self.assertNotIn("row_transforms", options)
            text_table = options.get("text_table") or {}
            self.assertNotIn("field_groups", text_table)
            self.assertNotIn("drop_chars", options.get("word_filters") or {})

    def test_routing_yaml_rejects_unknown_and_misplaced_capabilities(self):
        rules_path = CORE_PACKAGE / "ymb_standardization_core" / "config" / "routing" / "routing_rules.yaml"

        items = yaml.safe_load(rules_path.read_text(encoding="utf-8"))
        items[0]["source_order"] = "chronological"
        with self.assertRaisesRegex(ValueError, "unknown routing rule"):
            validate_routing_rule_items(items)

        items = yaml.safe_load(rules_path.read_text(encoding="utf-8"))
        text_rule = next(
            item for item in items
            if item.get("reader_id") == "pdfplumber_text_lines"
        )
        text_rule["reader_options"]["text_table"]["field_groups"] = {"交易日期": "date"}
        with self.assertRaisesRegex(ValueError, "unknown reader_options.text_table"):
            validate_routing_rule_items(items)

        items = yaml.safe_load(rules_path.read_text(encoding="utf-8"))
        table_rule = next(
            item for item in items
            if item.get("reader_id") == "pdfplumber_table"
        )
        table_rule.setdefault("reader_options", {})["word_filters"] = {
            "stop_line_contains_any": ["页脚"]
        }
        with self.assertRaisesRegex(ValueError, "word_filters is only supported"):
            validate_routing_rule_items(items)

    def test_wechat_pay_proof_pdf_route_requires_full_statement_header(self):
        text = (
            "微信支付交易明细证明 兹证明 交易明细对应时间段 具体交易明细 "
            "交易单号 交易时间 交易类型 收/支/其他 交易方式 金额(元) 交易对方 商户单号"
        )

        result = match_pdf_route(text, 1, 1)

        self.assertNotIn("parser", result)
        self.assertEqual(result["reader_id"], "pdfplumber_table")
        self.assertEqual(result["column_mapping"]["交易时间"], "交易时间")
        self.assertEqual(result["column_mapping"]["金额(元)"], "交易金额")
        self.assertTrue(result["fingerprint_id"].startswith("md5:"))
        self.assertEqual(result["decision"], "matched")

    def test_wechat_pay_proof_wps_pdf_route_allows_truncated_table_extract(self):
        text = (
            "微信支付交易明细证明 兹证明 交易明细对应时间段 具体交易明细 "
            "交易单号 交易时间 交易类型 收/支/其他 交易方式 金额(元) 交易对方 商户单号"
        )
        context = {
            "metadata": {"Creator": "WPS 表格"},
            "date_patterns": ["yyyy-mm-dd hh:mm:ss"],
            "lines": ["交易单号 交易时间 交易类型 收/支/其他 交易方式 金额(元)"],
        }

        result = match_pdf_route(text, 1, 1, context=context)

        self.assertNotIn("parser", result)
        self.assertEqual(result["fingerprint_id"], "md5:736db5142663fe121ee00a19d869e2a9")
        self.assertEqual(result["reader_id"], "pdfplumber_table")
        self.assertEqual(result["decision"], "matched")

    def test_identity_only_kasikorn_markers_do_not_create_ambiguous_route(self):
        text = (
            "中国农业银行账户活期交易明细清单 "
            "交易日期 交易时间 交易摘要 交易金额 本次余额 对手信息 日 志 号 交易渠道 交易附言 "
            "K PLUS K BIZ AccountMR. Account Number "
            "01-01-26 10:00 Transfer 100.00 "
            "02-01-26 10:00 Transfer 100.00 "
            "03-01-26 10:00 Transfer 100.00 "
            "04-01-26 10:00 Transfer 100.00 "
            "05-01-26 10:00 Transfer 100.00"
        )

        result = match_pdf_route(text, 0, 1)

        self.assertNotIn("parser", result)
        self.assertIn(result["fingerprint_id"], {'md5:9e511d80594efdc217b4ce8a6d1cfd5a'})
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["extract_mapping"], [{
            "source": "对手信息",
            "field": "对手账户",
            "pattern": r"^\s*(\d{12,})\s*$",
            "replacement": r"\1",
        }, {
            "source": "对手信息",
            "field": "对手名称",
            "pattern": r"^\s*\d{12,}\s*$",
            "replacement": "",
        }])

    def test_abc_pdf_route_requires_transaction_header_columns(self):
        result = match_pdf_route("中国农业银行账户活期交易明细清单", 0, 1)

        self.assertNotIn("parser", result)
        self.assertEqual(result["decision"], "unmatched")
        self.assertEqual(result["reader_id"], "none")

    def test_optional_qc_column_keeps_fingerprint_and_reports_incomplete_export(self):
        rule = PdfRouteRule(
            id="md5:test-optional-qc",
            reader_id="pdfplumber_coordinate_table",
            file_type="pdf",
            bank="测试银行",
            account_type="个人",
            column_mapping={"交易时间": "交易时间", "对手信息": "对手名称"},
            identity_any=["测试银行交易流水"],
            column_markers=["交易时间", "交易金额", "账户余额"],
            optional_columns={
                "对手信息": {
                    "field": "对手名称",
                    "qc": "required",
                    "missing_hint": "请重新导出并勾选“对手信息”",
                }
            },
            metadata_all={"Producer": "UnitTest"},
            style_all=[],
            date_format_any=[],
            has_fingerprint=True,
        )
        context = {"metadata": {"Producer": "UnitTest"}}
        incomplete = match_pdf_route(
            "测试银行交易流水 交易时间 交易金额 账户余额", 0, 1,
            context=context,
            rules=[rule],
        )
        complete = match_pdf_route(
            "测试银行交易流水 交易时间 交易金额 账户余额 对手信息", 0, 1,
            context=context,
            rules=[rule],
        )

        self.assertEqual(incomplete["decision"], "matched_incomplete")
        self.assertEqual(incomplete["fingerprint_id"], "md5:test-optional-qc")
        self.assertEqual(incomplete["bank"], "测试银行")
        self.assertEqual(incomplete["missing_required_columns"], ["对手信息"])
        self.assertEqual(incomplete["missing_hints"], ["请重新导出并勾选“对手信息”"])
        self.assertEqual(complete["decision"], "matched")
        self.assertEqual(complete["optional_columns_evidence"], ["对手信息"])

    def test_required_reader_headers_are_checked_after_pdf_reader(self):
        route = {
            "decision": "matched",
            "required_reader_headers": {
                "交易时间TransactionTime": "交易时间",
                "账户余额Account Balance": "账户余额",
            },
            "required_columns_evidence": ["交易金额"],
            "columns_evidence": ["交易金额"],
        }

        complete = apply_required_reader_header_gate(
            route,
            [[
                "交易时间TransactionTime",
                "账户余额Account Balance",
            ]],
        )
        incomplete = apply_required_reader_header_gate(
            route,
            [["交易时间TransactionTime"]],
        )

        self.assertEqual(complete["decision"], "matched")
        self.assertIn("账户余额Account Balance", complete["required_columns_evidence"])
        self.assertEqual(incomplete["decision"], "matched_incomplete")
        self.assertEqual(
            incomplete["missing_required_columns"],
            ["账户余额Account Balance"],
        )
        self.assertIn("请重新导出完整流水", incomplete["missing_hints"][0])

    def test_specialized_route_without_yaml_fingerprint_falls_back_to_generic(self):
        rule = PdfRouteRule(
            id="md5:test",
            reader_id="pdfplumber_table",
            file_type="pdf",
            bank="测试银行",
            account_type="未知",
            column_mapping={},
            identity_any=["测试银行"],
            column_markers=["交易时间", "账户余额"],
            metadata_all={},
            style_all=[],
            date_format_any=[],
        )

        result = match_pdf_route(
            "测试银行 交易时间 账户余额", 0, 1, rules=[rule]
        )

        self.assertNotIn("parser", result)
        self.assertEqual(result["decision"], "unmatched")
        self.assertEqual(result["reader_id"], "none")
        self.assertIn("candidate_fingerprints", result)
        self.assertEqual(result["candidate_fingerprints"][0]["reader_id"], "pdfplumber_table")
        self.assertEqual(result["candidate_fingerprints"][0]["reason"], "missing_yaml_fingerprint")

    def test_multiple_strict_fingerprint_matches_are_ambiguous(self):
        rules = []
        for parser_name in ("first_pdf", "second_pdf"):
            rules.append(PdfRouteRule(
                id=f"md5:{parser_name}",
                                reader_id="pdfplumber_table",
                file_type="pdf",
                bank="测试银行",
                account_type="未知",
                column_mapping={},
                identity_any=["测试银行"],
                column_markers=["交易时间", "账户余额"],
                metadata_all={"Producer": "UnitTest"},
                style_all=[],
                date_format_any=[],
                has_fingerprint=True,
            ))
        context = {"metadata": {"Producer": "UnitTest"}, "styles": [], "lines": [], "date_patterns": []}

        result = match_pdf_route(
            "测试银行 交易时间 账户余额", 0, 1,
            context=context,
            rules=rules,
        )

        self.assertNotIn("parser", result)
        self.assertEqual(result["reader_id"], "none")
        self.assertEqual(result["decision"], "ambiguous")
        self.assertEqual([c["fingerprint_id"] for c in result["candidates"]], ["md5:first_pdf", "md5:second_pdf"])

    def test_specialized_pdf_route_exposes_identity_and_columns_evidence(self):
        text = (
            "江西·农商银行交易流水 江西·农商银行 户 名 张华峰 账 号 6226822011500474554 起止日期 "
            "记账日期 交易金额(元) 交易后余额(元) 交易摘要 对方户名 对方账号 "
            "2025-01-01 1.00 2.00 2025-01-02 1.00 3.00 2025-01-03 1.00 4.00 "
            "2025-01-04 1.00 5.00 2025-01-05 1.00 6.00"
        )
        context = {"lines": text.splitlines(), "date_patterns": ["yyyy-mm-dd"]}

        result = match_pdf_route(text, 0, 1, context=context)

        self.assertNotIn("parser", result)
        self.assertIn(result["fingerprint_id"], {'md5:ba0374ff76b34443a8c555c3f52f83dd'})
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["bank"], "江西农商银行")
        self.assertEqual(result["file_type"], "pdf")
        self.assertTrue(result["id"].startswith("md5:"))
        self.assertIn("江西·农商银行", result["identity_evidence"])
        self.assertIn("户 名", result["columns_evidence"])
        self.assertEqual(result["date_format_evidence"], ["yyyy-mm-dd"])

    def test_identity_only_jiangxi_rural_commercial_pdf_does_not_match(self):
        text = (
            "江西·农商银行 户 名 张华峰 账 号 6226822011500474554 起止日期"
        )

        result = match_pdf_route(text, 0, 1)

        self.assertNotIn("parser", result)
        self.assertEqual(result["decision"], "unmatched")
        self.assertEqual(result["reader_id"], "none")
        self.assertEqual(result["decision"], "unmatched")

    def test_table_pdf_routes_to_specialized_icbc_parser(self):
        text = (
            "中国工商银行账户明细清单 账号：1502000209100022223 币种：人民币 "
            "交易时间 本方账号 对方户名 对方账号 对方账户开户行 凭证号 "
            "借/贷 借方发生额 贷方发生额 摘要 用途 余额"
        )

        result = match_pdf_route(text, 1, 1)

        self.assertNotIn("parser", result)
        self.assertIn(result["fingerprint_id"], {'md5:ad9958268d66435c0cba9f63bd3f8a34'})
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["bank"], "中国工商银行")
        self.assertEqual(result["file_type"], "pdf")
        self.assertEqual(result["account_type"], "对公")

    def test_corporate_online_detail_table_pdf_route(self):
        text = (
            "中国工商银行版权所有 企业网上银行--账户管理/明细查询 单位名称 账号 开户行 户名 "
            "交易时间 转出金额 转入金额 币种 余额 对方单位 对方账号 摘要 操作 详细信息"
        )

        result = match_pdf_route(text, 1, 1)

        self.assertNotIn("parser", result)
        self.assertIn(result["fingerprint_id"], {'md5:779ac95e49164978d2f63a808b850459'})
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["bank"], "中国工商银行")
        self.assertEqual(result["account_type"], "对公")

    def test_jiujiang_bank_corporate_detail_pdf_route(self):
        text = (
            "交易明细清单 查询账号:787079100000024212 开户银行:九江银行股份有限公司南昌分行营业部 "
            "账户名称:南昌宁聚商贸有限公司 交易时间范围:2026-01-01至2026-03-10 "
            "交易时间 收入(元) 支出(元) 余额(元) 对方账号 对方户名 摘要 交易用途"
        )

        result = match_pdf_route(text, 1, 1)

        self.assertNotIn("parser", result)
        self.assertIn(result["fingerprint_id"], {'md5:cdccd6123047eb2b26165e7e19d4e205'})
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["bank"], "九江银行")
        self.assertEqual(result["account_type"], "对公")

    def test_electronic_transaction_proof_pdf_route(self):
        text = (
            "中国光大银行账户明细查询清单 Transaction Statement of China Everbright Bank "
            "交易日期 支出金额 存入金额 账户余额 对手信息 摘要 "
            "Trans Date Trans Amt Dr Trans Amt Cr Account Balance Payment Receipt Account Information Abstract "
            "2025-08-30 89.00 660.55 支付宝 网上支付"
        )

        result = match_pdf_route(text, 1, 1, context={"date_patterns": ["yyyy-mm-dd"]})

        self.assertNotIn("parser", result)
        self.assertEqual(result["fingerprint_id"], "md5:e6e38346900050e3619ef4d86ec20fb1")
        self.assertEqual(result["account_type"], "个人")
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["bank"], "中国光大银行")
        self.assertEqual(result["preamble_extractors"], [
            {"field": "本方名称", "pattern": r"客户姓名[:：]\s*([^\s]+)"},
            {"field": "本方账户", "pattern": r"客户账号[:：]\s*(\d{8,})"},
        ])
        self.assertEqual(result["extract_mapping"], [
            {
                "source": "对手信息", "field": "对手账户",
                "pattern": r"^.*?(?<!\d)(\d{12,})(?!\d).*$", "replacement": r"\1",
            },
            {
                "source": "对手信息", "field": "对手名称",
                "pattern": r"(?<!\d)\d{12,}(?!\d)", "replacement": "",
            },
        ])

    def test_corporate_debit_credit_timestamp_pdf_route(self):
        text = (
            "中国工商银行账户明细清单 账号：1502209509300265378 币种：人民币 "
            "本方账号户名：江西奥飞科技有限公司 本方账号开户行：南昌高新支行营业厅 时间范围： "
            "交易时间 借贷标志 对方单位 摘要 转出金额 转入金额 余额 时间戳 "
            "2025-07-31 17:57:53 借 赣州市百诚工程咨询有限公司 保证金 10000.00 214746.53"
        )

        context = {
            "metadata": {"Producer": "iText 2.1.7 by 1T3XT"},
            "date_patterns": ["yyyy-mm-dd hh:mm:ss"],
        }

        result = match_pdf_route(text, 1, 1, context=context)

        self.assertNotIn("parser", result)
        self.assertEqual(result["fingerprint_id"], "md5:717bcba4db286d79f4050c5e736ab11e")
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["bank"], "中国工商银行")
        self.assertEqual(result["account_type"], "对公")

    def test_srbank_corporate_online_transaction_detail_pdf_route(self):
        text = (
            "交易明细 序号 交易流水号 交易时间 对方户名 对方账号 对方账户开户网点 "
            "支出 收入 账户余额 批次号 总笔数 附言 摘要 "
            "2025-12-27 19:45:07 江西万宏纺织有限公司 中国建设银行 13284 2980.7 纱 超网-贷记转出"
        )

        context = {
            "metadata": {"Creator": "JasperReports (testReport)", "Producer": "iText 2.1.7 by 1T3XT"},
            "styles": [{"text": "交易明细", "font": "STSong-Light", "size": 24, "top": 21, "x0": 260, "x1": 335, "page_width": 595}],
            "date_patterns": ["yyyy-mm-dd hh:mm:ss"],
        }

        result = match_pdf_route(text, 1, 1, context=context)

        self.assertNotIn("parser", result)
        self.assertEqual(result["fingerprint_id"], "md5:6a5112d8308bc6c15bc9e8da752c1bcf")
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["bank"], "上饶银行")

    def test_icbc_account_detail_pdf_allows_title_and_header_on_separate_lines(self):
        lines = [
            "中国工商银行账户明细清单",
            "账号： 1502000209100022223 币种： 人民币 单位： 元",
            "本方账号户名： 南昌玺诚房地产营销策划有限公司 本方账号开户行： 工行南昌市南昌银湖 时间范围： 20250601 - 20251130",
            "交易时间 本方账号 对方户名 对方账号 对方账户开户行 凭证号 借/贷 借方发生额 贷方发生额 摘要 用途 余额",
        ]

        result = match_pdf_route("\n".join(lines), 1, 1, context={"lines": lines})

        self.assertNotIn("parser", result)
        self.assertIn(result["fingerprint_id"], {'md5:ad9958268d66435c0cba9f63bd3f8a34'})
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["bank"], "中国工商银行")
        self.assertEqual(result["account_type"], "对公")

    def test_srbank_personal_history_pdf_route_is_distinct_from_corporate_detail(self):
        lines = [
            "上饶银行历史交易流水",
            "户名：付亮亮 账号：6214169112455813",
            "流水日期：2026/03/01 - 2026/03/10 开户行：南昌县支行",
            "申请时间：2026-03-10 17:45:22",
            "序号 交易日期 交易时间 交易金额 余额 对方银行 对方户名 摘要",
            "卡号",
        ]
        context = {
            "metadata": {},
            "styles": [
                {
                    "text": "上饶银行历史交易流水",
                    "font": "STSongStd-Light",
                    "size": 20,
                    "top": 62.4,
                    "x0": 197.5,
                    "x1": 397.5,
                    "page_width": 595,
                }
            ],
            "lines": lines,
            "date_patterns": ["yyyy-mm-dd hh:mm:ss"],
        }

        result = match_pdf_route("\n".join(lines), 1, 1, context=context)

        self.assertNotIn("parser", result)
        self.assertEqual(result["fingerprint_id"], "md5:faa41e63d794e9c93a71a882791fb90f")
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["bank"], "上饶银行")
        self.assertEqual(result["account_type"], "个人")
        self.assertEqual(result["column_mapping"]["卡号"], None)
        self.assertEqual(result["extract_mapping"], [
            {
                "source": "对方银行卡号",
                "field": "对手账户",
                "pattern": "^(.+)$",
                "replacement": r"\1",
            },
            {
                "source": "对方银行卡号",
                "field": "对手账户",
                "pattern": r"\s+",
                "replacement": "",
            },
        ])

        corporate_lines = [
            "上饶银行账户交易明细",
            "序号 交易时间 流水号 对方账号 对方户名 支出 收入 账户余额 摘要 附言",
        ]
        corporate_result = match_pdf_route(
            "\n".join(corporate_lines),
            1,
            1,
            context={"lines": corporate_lines, "date_patterns": ["yyyy-mm-dd hh:mm:ss"]},
        )
        self.assertNotIn("parser", corporate_result)
        self.assertEqual(corporate_result["decision"], "unmatched")
        self.assertEqual(corporate_result["reader_id"], "pdfplumber_table")

    def test_icbc_debit_history_electronic_pdf_route(self):
        text = (
            "中国工商银行借记账户历史明细（电子版） 卡号 6215581502001090422 户名：秦国有 "
            "交易日期 账号 储种 序号 币种 钞汇 地区 收入/支出金额 余额 渠道"
        )
        context = {
            "metadata": {"Creator": "PDFium", "Producer": "PDFium"},
            "date_patterns": ["yyyy-mm-dd"],
            "styles": [],
            "lines": text.splitlines(),
        }

        result = match_pdf_route(text, 1, 1, context=context)

        self.assertNotIn("parser", result)
        self.assertIn(result["fingerprint_id"], {'md5:12073bf82ed836a1dcba3d4bb8aa2047', 'md5:93b9d354b3ce0c48b27c87441bf73dd8'})
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["account_type"], "个人")

    def test_cgb_personal_transaction_certificate_pdfium_route(self):
        text = (
            "个人账户交易流水证明 账号: 6225685628000071156 户名: 赵德华 "
            "交易时间 币种 交易金额 账户余额 对方姓名 对方账号 商户名称 摘要 附言"
        )
        context = {
            "metadata": {"Creator": "PDFium", "Producer": "PDFium"},
            "date_patterns": ["yyyy-mm-dd"],
            "styles": [],
            "lines": text.splitlines(),
        }

        result = match_pdf_route(text, 1, 1, context=context)

        self.assertNotIn("parser", result)
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["fingerprint_id"], "md5:85579354be4140b0a03a09410d785031")
        self.assertEqual(result["bank"], "广发银行")
        self.assertEqual(result["account_type"], "个人")
        self.assertEqual(result["reader_id"], "pdfplumber_coordinate_table")
        self.assertIn("yyyy-mm-dd hh:mm:ss", result["date_formats"])
        self.assertEqual(
            result["row_anchor"]["continuation"],
            "until_next_anchor_across_pages",
        )

    def test_abc_corporate_account_detail_pdf_route(self):
        text = (
            "账户明细 账号：14-016301040004172 户名：新建区西山罗广兴旺家电店 币种：人民币 起止日期 "
            "交易时间 收入金额 支出金额 账户余额 交易行名 对方城市 对方账号 对方户名 交易用途 会计日期"
        )
        context = {
            "metadata": {"Producer": "OpenPDF 1.3.32"},
            "date_patterns": [],
            "styles": [],
            "lines": text.splitlines(),
        }

        result = match_pdf_route(text, 1, 1, context=context)

        self.assertNotIn("parser", result)
        self.assertIn(result["fingerprint_id"], {'md5:62e6d295a83d90bedc2c273c43fd29b6'})
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["bank"], "中国农业银行")
        self.assertEqual(result["source_order"], "descending")
        self.assertEqual(result["preamble_extractors"], [{
            "field": "本方名称",
            "pattern": r"户名[:：]\s*([^\s]+)",
        }])

    def test_abc_corporate_compact_account_detail_openpdf_route(self):
        text = (
            "账户明细 账户号:14-000000000000000 账户名称:某某有限公司 "
            "币种:人民币 起止日期: 2025年08月19日 - 2026年01月31日 "
            "交易时间 收入金额 支出金额 账户余额 对方账号 对方户名 对方开户行 摘要"
        )
        context = {
            "metadata": {"Producer": "OpenPDF 1.3.32"},
            "date_patterns": ["yyyy-mm-dd hh:mm:ss"],
            "styles": [],
            "lines": text.splitlines(),
        }

        result = match_pdf_route(text, 1, 1, context=context)

        self.assertNotIn("parser", result)
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(
            result["fingerprint_id"],
            "md5:9ed6b5da599ca9b97406e7dc137d1e9f",
        )
        self.assertEqual(result["bank"], "中国农业银行")
        self.assertEqual(result["account_type"], "对公")
        self.assertEqual(result["reader_id"], "pdfplumber_line_table")
        self.assertEqual(result["source_order"], "descending")
        self.assertEqual(result["preamble_extractors"], [
            {
                "field": "本方名称",
                "pattern": r"账户名称[:：]\s*(.+?)\s+币种[:：]",
            },
            {
                "field": "本方账户",
                "pattern": r"账户号[:：]\s*([0-9-]+)",
            },
        ])

    def test_abc_compact_is_a_generic_reader_probe_candidate(self):
        text = (
            "账户明细 账户号:14-000000000000000 账户名称:某某有限公司 "
            "币种:人民币 起止日期: 2026年02月01日 - 2026年08月19日 "
            "交易时间 收入金额 支出金额 账户余额 对方账号 对方户名 对方开户行 摘要"
        )
        context = {
            "metadata": {"Producer": "OpenPDF 1.3.32"},
            "date_patterns": ["yyyy-mm-dd"],
            "styles": [],
            "lines": text.splitlines(),
        }

        result = router.collect_pdf_route_candidates(text, context=context)

        self.assertEqual(result["decision"], "candidate_probe")
        self.assertEqual(len(result["candidate_fingerprints"]), 1)
        self.assertEqual(
            result["candidate_fingerprints"][0]["reason"],
            "fingerprint_mismatch",
        )
        probes = result["candidates"]
        target = next(
            probe
            for probe in probes
            if probe["fingerprint_id"] == "md5:9ed6b5da599ca9b97406e7dc137d1e9f"
        )
        self.assertEqual(target["reader_id"], "pdfplumber_line_table")
        self.assertEqual(
            target["reader_probe_headers"],
            [
                "交易时间", "收入金额", "支出金额", "账户余额",
                "对方账号", "对方户名", "对方开户行", "摘要",
            ],
        )

    def test_icbc_corporate_account_statement_pdf_route(self):
        text = (
            "中国工商银行账户明细清单 账号：1512201409000016548 本方账号户名 本方账号开户行 时间范围 "
            "对方账号 交易时间 借贷标志 对方单位 用途 摘要 附言 回单个性化信息 转出金额 转入金额 余额"
        )
        context = {
            "metadata": {"Producer": "iText 2.1.7 by 1T3XT"},
            "date_patterns": ["yyyy-mm-dd hh:mm:ss"],
            "styles": [],
            "lines": text.splitlines(),
        }

        result = match_pdf_route(text, 1, 1, context=context)

        self.assertNotIn("parser", result)
        self.assertIn(result["fingerprint_id"], {'md5:84a33d2b19cac75ce0e72118080eb538'})
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["account_type"], "对公")

    def test_icbc_corporate_account_detail_with_voucher_and_booking_date_route(self):
        text = (
            "中国工商银行账户明细清单 "
            "凭证号 对方账号 交易时间 借贷标志 对方单位 用途 摘要 "
            "转入金额 转出金额 入账日期 余额"
        )
        context = {
            "metadata": {"Producer": "iText 2.1.7 by 1T3XT"},
            "date_patterns": ["yyyy-mm-dd hh:mm:ss", "yyyy-mm-dd"],
            "styles": [],
            "lines": text.splitlines(),
        }

        result = match_pdf_route(text, 1, 1, context=context)

        self.assertNotIn("parser", result)
        self.assertEqual(
            result["fingerprint_id"],
            "md5:6788b775ef842f16b8933d314b83b43e",
        )
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["bank"], "中国工商银行")
        self.assertEqual(result["account_type"], "对公")
        self.assertEqual(result["preamble_extractors"], [
            {
                "field": "本方名称",
                "pattern": r"本方账号户名[:：]\s*(.+?)\s+本方账号开户行[:：]",
            },
            {
                "field": "本方账户",
                "pattern": r"账号[:：]\s*(\d{8,})",
            },
        ])

    def test_icbc_debit_history_wps_pdf_route(self):
        text = (
            "中国工商银行借记账户历史明细（电子版） 卡号 户名：徐长河 起止日期 "
            "交易日期 账号 储种 序号 币种 钞汇 摘要 地区 收入/支出金额"
        )
        context = {
            "metadata": {"Creator": "WPS 表格", "Title": "借记卡账户明细清单"},
            "date_patterns": ["yyyy-mm-dd hh:mm:ss"],
            "styles": [],
            "lines": text.splitlines(),
        }

        result = match_pdf_route(text, 1, 1, context=context)

        self.assertNotIn("parser", result)
        self.assertEqual(result["fingerprint_id"], "")
        self.assertEqual(result["decision"], "unmatched")

    def test_icbc_debit_history_openpdf_pdf_route(self):
        text = (
            "中国工商银行借记账户历史明细（电子版） 卡号 户名：夏侯军刚 起止日期 "
            "交易日期 账号 储种 序号 币种 钞汇 摘要 地区 收入/支出金额 余额 对方户名 对方账号 渠道"
        )
        context = {
            "metadata": {"Producer": "OpenPDF 1.3.27"},
            "date_patterns": ["yyyy-mm-dd hh:mm:ss"],
            "styles": [],
            "lines": text.splitlines(),
        }

        result = match_pdf_route(text, 1, 1, context=context)

        self.assertNotIn("parser", result)
        self.assertIn(result["fingerprint_id"], {'md5:12073bf82ed836a1dcba3d4bb8aa2047', 'md5:93b9d354b3ce0c48b27c87441bf73dd8'})
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["account_type"], "个人")

    def test_icbc_debit_history_openpdf_without_counterparty_columns_route(self):
        text = (
            "中国工商银行借记账户历史明细（电子版） 卡号 户名：夏侯军刚 起止日期 "
            "交易日期 账号 储种 序号 币种 钞汇 摘要 地区 收入/支出金额 余额 渠道"
        )
        context = {
            "metadata": {"Producer": "OpenPDF 1.3.27", "Title": "借记卡账户明细清单"},
            "date_patterns": ["yyyy-mm-dd hh:mm:ss"],
            "styles": [],
            "lines": text.splitlines(),
        }

        result = match_pdf_route(text, 1, 1, context=context)

        # 无对手列基础模板已撤下，不再承诺该格式可由生产 YAML 识别。
        self.assertEqual(result["decision"], "unmatched")
        self.assertEqual(result["fingerprint_id"], "")

    def test_industrial_bank_transaction_detail_pdf_route(self):
        text = (
            "兴业银⾏交易流⽔ Bank Transaction Details Transaction Time Accounting Date "
            "Transaction Type Transaction Amount Account Balance Counterparty’s "
            "Counterparty’s Account No."
        )
        context = {
            "date_patterns": ["yyyy-mm-dd hh:mm:ss"],
            "styles": [],
            "lines": text.splitlines(),
        }

        result = match_pdf_route(text, 1, 1, context=context)

        self.assertNotIn("parser", result)
        self.assertEqual(result["fingerprint_id"], "md5:0a45d881baf8861f2799735ca60e0652")
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["bank"], "兴业银行")
        self.assertEqual(result["account_type"], "个人")

    def test_industrial_bank_signed_personal_detail_pdf_route(self):
        text = (
            "兴业银行交易明细 记账日期 支/收 交易金额 交易用途 "
            "对方户名 对方账户/对方银行 "
            "说明：交易明细涉及您的个人隐私，请妥善处理。交易明细内容仅供个人参考"
        )
        context = {
            "date_patterns": ["yyyy-mm-dd hh:mm:ss"],
            "styles": [],
            "lines": text.splitlines(),
        }

        result = match_pdf_route(text, 1, 1, context=context)

        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["fingerprint_id"], "md5:a45eacad2710cb4976c2606901bc45c0")
        self.assertEqual(result["reader_id"], "pdfplumber_table")
        self.assertEqual(result["bank"], "兴业银行")
        self.assertEqual(result["account_type"], "个人")
        self.assertEqual(result["optional_columns_evidence"], [])
        self.assertEqual(
            set(result["required_reader_headers"]),
            {
                "交易时间TransactionTime",
                "记账日期Accounting Date",
                "摘要TransactionType",
                "支/收Expenditure/Income",
                "交易金额TransactionAmount",
                "账户余额Account Balance",
                "交易用途TransactionUsage",
                "对方户名Counterparty'sAccount Name",
                "对方账户/对方银行Counterparty's Account No.Counterparty's Account Bank",
            },
        )
        self.assertEqual(result["drop_chars"], [{"rotated": True}])
        self.assertEqual(result["preamble_extractors"], [
            {"field": "本方名称", "pattern": r"户\s*名[：:]\s*([^\s]+)"},
            {"field": "本方账户", "pattern": r"(?:账户)?账号[：:]\s*(\d{12,})"},
        ])

    def test_jiangxi_bank_corporate_online_banking_pdf_route(self):
        text = (
            "企业电子银行交易明细 户名 账号 "
            "序号 交易日期 对方账户 对方户名 交易类型 "
            "交易金额 账户余额 附言"
        )
        context = {
            "date_patterns": ["yyyy-mm-dd"],
            "styles": [],
            "lines": text.splitlines(),
        }

        result = match_pdf_route(text, 1, 1, context=context)

        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["fingerprint_id"], "md5:4d08f63283ef6a59a221231a6dd1c9d6")
        self.assertEqual(result["reader_id"], "pdfplumber_table")
        self.assertEqual(result["bank"], "江西银行")
        self.assertEqual(result["account_type"], "对公")
        self.assertEqual(
            result["preamble_mapping"],
            {"户名": "本方名称", "账号": "本方账户"},
        )

    def test_srbank_corporate_transaction_detail_pdf_route(self):
        text = (
            "上饶银行账户交易明细 账号：209103090000064662 户名：上饶市皓景光电科技有限公司 "
            "银行盖章： 打印时间：2026-03-11 操作员号：200158192402 "
            "序号 交易时间 流水号 对方账号 对方户名 支出 收入 账户余额 摘要 附言"
        )

        result = match_pdf_route(text, 1, 1)

        self.assertNotIn("parser", result)
        self.assertIn(result["fingerprint_id"], {'md5:49e1adc89b01128a16efbef11637143e'})
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["bank"], "上饶银行")
        self.assertEqual(result["account_type"], "对公")

    def test_mybank_corporate_statement_pdf_route(self):
        text = (
            "企业名称 江西嘟咔熊电子商务有限公司 企业账号 8888888826100206(人民币) "
            "借方交易笔数 935笔 借方交易金额 11562010.64元 "
            "贷方交易笔数 153笔 贷方交易金额 11565004.40元 "
            "序号 账务流水号 提交时间 交易时间 交易名称 借方金额（收） "
            "贷方金额（支） 余额 对方户名 对方账号 对方机构 备注"
        )

        result = match_pdf_route(text, 1, 1)

        self.assertNotIn("parser", result)
        self.assertIn(result["fingerprint_id"], {'md5:cccf7815c4118910b72612de7a9a8d0b'})
        self.assertEqual(result["decision"], "matched")
        self.assertEqual(result["bank"], "浙江网商银行")
        self.assertEqual(result["account_type"], "对公")

    def test_alipay_balance_proof_pdf_route(self):
        text = (
            "支付宝支付科技有限公司 余额收支流水证明 "
            "兹证明：jiujiangouge@163.com（九江欧歌服饰有限公司）在其支付宝账号 "
            "序号 入账时间 支付宝交易号 商户订单号 业务类型 对方账户名称 "
            "对方支付宝账号/银行卡号 收支余额 账户余额 备注"
        )

        result = match_pdf_route(text, 1, 1)

        self.assertEqual(result["decision"], "matched")
        self.assertEqual(
            result["fingerprint_id"],
            "md5:a7eb1c4ea91df7bda637c52c12212351",
        )
        self.assertEqual(result["reader_id"], "pdfplumber_table")
        self.assertEqual(result["bank"], "支付宝")
        self.assertEqual(result["account_type"], "未知")
        self.assertEqual(result["source_order"], "descending")
        self.assertEqual(
            result["column_mapping"],
            {
                "序号": None,
                "入账时间": "交易时间",
                "支付宝交易号": None,
                "商户订单号": "账户方附言",
                "业务类型": "交易渠道",
                "对方账户名称": "对手名称",
                "对方支付宝账号/银行卡号": "对手账户",
                "收支余额": "交易金额",
                "账户余额": "账户余额",
                "备注": "银行备注",
            },
        )
        self.assertEqual(
            result["preamble_extractors"],
            [
                {
                    "field": "本方名称",
                    "pattern": r"兹证明[:：]?\s*[^（(\s]+[（(]([^）)]+)[）)]\s*在其支付宝账号",
                },
                {
                    "field": "本方账户",
                    "pattern": r"兹证明[:：]?\s*([^\s（(]+)[（(]",
                },
                {
                    "field": "账户类型线索",
                    "pattern": r"兹证明[:：]?\s*[^\s（(]+[（(]([^）)]*(?:公司|合作社|个体工商户|商行|经营部|中心|工厂|厂))",
                    "template": "对公",
                },
            ],
        )


if __name__ == "__main__":
    unittest.main()
