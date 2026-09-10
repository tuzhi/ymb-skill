"""文字块归列：边界、占用排除、歧义保全及多行单元格。"""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ymb-standardization-core/src"))
from ymb_standardization_core.readers.pdf.coordinate_assignment import (
    CoordinateAmbiguityError, assign_coordinate_blocks, split_merged_coordinate_block,
)
from ymb_standardization_core.readers.pdf import coordinate_table


def block(text, x0, x1, top=100):
    return {"text": text, "x0": x0, "x1": x1, "top": top, "bottom": top + 8}


class CoordinateBlockAssignmentTests(unittest.TestCase):
    def assign(self, words, headers=("账户余额", "对手信息", "摘要")):
        return assign_coordinate_blocks(words, headers, [(20, 40), (80, 100), (140, 160)], 180)

    def test_long_centered_counterparty_and_its_continuation_are_not_balance(self):
        words = [block("5,143.75", 284.51, 310.49),
                 block("江西石沫湖现代农业投资有限", 333.12, 437.12, 96),
                 block("公司/1503229019000183515", 340.67, 429.57, 104)]
        cells, issues = assign_coordinate_blocks(
            words, ["账户余额", "对手信息", "附言/摘要"],
            [(275.5, 319.5), (363.12, 407.12), (459.85, 507.524)], 595,
        )
        self.assertEqual(issues, [])
        self.assertEqual(cells[0], words[:1])
        self.assertEqual(cells[1], words[1:])

    def test_unique_limits_do_not_require_entering_a_small_header(self):
        word = block("正文", 45, 130)
        cells, issues = self.assign([word])
        self.assertEqual(cells[1], [word])
        self.assertFalse(issues)

    def test_complete_scalar_excludes_column_independent_of_word_order(self):
        amount = block("10.00", 22, 39)
        name = block("公司", 45, 55)  # 中线在 60；占用排除应先于中线。
        for words in ([name, amount], [amount, name]):
            cells, issues = self.assign(words)
            self.assertEqual(cells[:2], [[amount], [name]])
            self.assertFalse(issues)

    def test_multiline_text_does_not_occupy_the_whole_column(self):
        first = block("公司名称", 22, 39, 96)
        continuation = block("续行", 45, 55, 104)
        cells, issues = self.assign([first, continuation], ("对手名称", "备注", "附言"))
        self.assertEqual(cells[0], [first, continuation])
        self.assertFalse(issues)

    def test_sign_is_not_a_complete_amount(self):
        sign = block("-", 22, 24)
        amount = block("10.00", 45, 55)
        cells, issues = self.assign([sign, amount])
        self.assertEqual(cells[0], [sign, amount])
        self.assertFalse(issues)

    def test_wrapped_decimal_does_not_occupy_amount_before_last_digit(self):
        words = [block("+1,000,000.0", 22, 39, 96), block("1,000,000.00", 85, 95, 96),
                 block("0", 45, 55, 104)]
        cells, issues = self.assign(words, ("交易金额", "收入金额", "摘要"))
        self.assertEqual(cells[0], [words[0], words[2]])
        self.assertFalse(issues)

    def test_currency_prefix_is_not_rejected_by_completed_amount(self):
        words = [block("20260601", 20, 39), block("100.00", 85, 95), block("RMB", 65, 75)]
        cells, issues = self.assign(words, ("交易日期", "收入金额", "摘要"))
        self.assertCountEqual(cells[1], words[1:])
        self.assertFalse(issues)

    def test_currency_and_number_can_form_one_block_across_gap_midpoint(self):
        words = [block("RMB", 55, 65), block("100.00", 68, 95)]
        cells, issues = self.assign(words, ("支出金额", "账户余额", "摘要"))
        self.assertFalse(cells[0])
        self.assertEqual([w["text"] for w in cells[1]], ["RMB 100.00"])
        self.assertFalse(issues)

    def test_currency_in_its_own_column_is_not_joined_to_amount(self):
        words = [block("RMB", 30, 40), block("100.00", 42, 95)]
        cells, issues = self.assign(words, ("币种", "账户余额", "摘要"))
        self.assertEqual(cells[:2], [[words[0]], [words[1]]])
        self.assertFalse(issues)

    def test_two_complete_values_in_one_scalar_column_are_ambiguous(self):
        words = [block("100.00", 20, 39), block("200.00", 20, 39, 110)]
        cells, issues = self.assign(words)
        self.assertFalse(cells[0])
        self.assertEqual(len(issues), 2)
        self.assertTrue(all(x["reason"] == "multiple_complete_scalar_values" for x in issues))

    def test_only_unique_physical_gap_can_split_a_cross_column_block(self):
        chars = [block("公", 30, 40), block("司", 40, 50),
                 block("1", 50.3, 70), block("2", 70, 90)]
        word = block("公司12", 30, 90)
        spans = [(20, 40), (80, 100)]
        parts = split_merged_coordinate_block(word, chars, spans)
        self.assertEqual([p["text"] for p in parts], ["公司", "12"])
        self.assertEqual("".join(p["text"] for p in parts), word["text"])
        chars[1]["x0"] = 40.1  # 两种切法均可能，不能挑其中一种。
        self.assertIsNone(split_merged_coordinate_block(word, chars, spans))

    def test_gap_midpoint_uses_whole_block_and_preserves_crossing_ambiguity(self):
        for start, end, col in [(45, 55, 0), (65, 75, 1)]:
            word = block("内容", start, end)
            cells, issues = self.assign([word])
            self.assertEqual(cells[col], [word])
            self.assertFalse(issues)
        word = block("跨中线", 55, 65)
        cells, issues = self.assign([word])
        self.assertFalse(any(cells))
        self.assertEqual(issues[0]["reason"], "crosses_gap_midpoint")
        self.assertEqual(issues[0]["text"], word["text"])
        self.assertEqual(issues[0]["bbox"], [55, 100, 65, 108])

    def test_block_entering_multiple_headers_cannot_be_forced_to_either(self):
        cells, issues = self.assign([block("两列误合并", 30, 90)])
        self.assertFalse(any(cells))
        self.assertEqual(issues[0]["reason"], "enters_multiple_headers")

    def test_overlapping_headers_are_reported_not_cut_at_midpoint(self):
        cells, issues = assign_coordinate_blocks(
            [block("正文", 30, 40)], ["A", "B"], [(20, 90), (80, 100)], 120,
        )
        self.assertFalse(any(cells))
        self.assertEqual(issues[0]["reason"], "overlapping_or_invalid_headers")

    def test_midpoint_guess_cannot_propagate_occupancy(self):
        words = [block("10.00", 45, 55), block("公司", 56, 64)]
        cells, issues = self.assign(words)
        self.assertEqual(cells[0], words[:1])
        self.assertFalse(cells[1])
        self.assertEqual(issues[0]["text"], "公司")

    def test_simultaneous_competing_scalars_are_not_assigned_by_iteration_order(self):
        words = [block("收款方", 85, 95), block("10.00", 45, 55), block("20.00", 46, 56)]
        cells, issues = self.assign(words)
        self.assertFalse(cells[0])
        self.assertEqual(len(issues), 2)
        self.assertTrue(all(x["reason"] == "competing_scalar_blocks" for x in issues))

    def test_every_block_is_assigned_once_or_retained_as_ambiguity(self):
        words = [block("10.00", 23, 39), block("公司", 85, 95),
                 block("附言", 145, 155), block("跨两列", 90, 150)]
        cells, issues = self.assign(words)
        texts = [w["text"] for c in cells for w in c] + [i["text"] for i in issues]
        self.assertCountEqual(texts, [w["text"] for w in words])

    def test_reader_retains_diagnostics_and_probe_does_not_hide_template(self):
        class Page:
            width, height = 300, 300

            def extract_words(self, **kwargs):
                return [block("交易日期", 20, 60, 20), block("余额", 100, 120, 20),
                        block("对手", 180, 220, 20), block("2026-06-01", 20, 60),
                        block("不确定", 140, 160)]

            def close(self):
                pass

        pdf = SimpleNamespace(pages=[Page()], metadata={})
        options = {"reader_header_candidates": ["交易日期", "余额", "对手"],
                   "row_anchor": {"column": "交易日期", "pattern": r"^20\d{2}-\d{2}-\d{2}$"}}
        with patch.object(coordinate_table, "_starts_with_text_separator_table", return_value=False), \
                patch.object(coordinate_table, "_probe_pdf_vertical_boundary_table", return_value=False):
            with self.assertRaises(CoordinateAmbiguityError) as ctx:
                coordinate_table.READER.read(pdf, options)
            issue = ctx.exception.ambiguities[0]
            self.assertEqual(issue["page"], 1)
            self.assertEqual(issue["transaction_on_page"], 1)
            self.assertEqual(issue["candidate_columns"], ["余额", "对手"])
            self.assertEqual(coordinate_table.READER.probe(pdf, options)[0], options["reader_header_candidates"])


if __name__ == "__main__":
    unittest.main()
