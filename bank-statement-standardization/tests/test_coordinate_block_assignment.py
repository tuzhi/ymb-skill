"""文字块归列：连续文字、表头底线、同行就近及歧义保全。"""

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

    def test_midpoint_fallback_does_not_use_occupied_column_exclusion(self):
        amount, name = block("10.00", 22, 39), block("公司", 45, 55)
        for words in ([name, amount], [amount, name]):
            cells, issues = self.assign(words)
            self.assertEqual(cells[0], [amount, name])
            self.assertFalse(cells[1])
            self.assertFalse(issues)

    def test_multiline_text_is_assigned_on_each_line_before_concatenation(self):
        first, continuation = block("公司名称", 22, 39, 96), block("续行", 22, 35, 104)
        cells, issues = self.assign([first, continuation], ("对手名称", "备注", "附言"))
        self.assertEqual(cells[0], [first, continuation])
        self.assertFalse(issues)

    def test_nearby_sign_and_amount_form_one_continuous_block(self):
        cells, issues = self.assign([block("-", 22, 24), block("10.00", 26, 55)])
        self.assertEqual([w["text"] for w in cells[0]], ["- 10.00"])
        self.assertFalse(issues)

    def test_multiline_tail_uses_midpoint_without_connecting_across_lines(self):
        first, tail = block("+1,000,000.0", 22, 39, 96), block("0", 41, 45, 104)
        cells, issues = self.assign([first, tail])
        self.assertEqual(cells[0], [first, tail])
        self.assertFalse(issues)

    def test_distant_currency_uses_midpoint_without_merging_with_number(self):
        words = [block("20260601", 20, 39), block("100.00", 85, 95), block("RMB", 65, 75)]
        cells, issues = self.assign(words, ("交易日期", "收入金额", "摘要"))
        self.assertCountEqual(cells[1], words[1:])
        self.assertFalse(issues)

    def test_currency_and_number_form_one_continuous_block(self):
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

    def test_midpoint_fallback_requires_whole_block_on_one_side(self):
        for start, end, column in [(45, 55, 0), (65, 75, 1), (55, 60, 0), (60, 65, 1)]:
            word = block("内容", start, end)
            cells, issues = self.assign([word])
            self.assertEqual(cells[column], [word])
            self.assertFalse(issues)
        word = block("跨中线", 55, 65)
        cells, issues = self.assign([word])
        self.assertFalse(any(cells))
        self.assertEqual(issues[0]["reason"], "crosses_gap_midpoint")
        self.assertEqual(issues[0]["bbox"], [55, 100, 65, 108])

    def test_fallback_cannot_hide_multiple_values_in_a_joined_block(self):
        cells, issues = self.assign([block("10.00", 45, 49), block("20.00", 51, 55)])
        self.assertFalse(any(cells))
        self.assertEqual(issues[0]["reason"], "multiple_complete_scalar_values")

    def test_space_separated_chinese_latin_name_connects_without_log_number(self):
        words = [block("微信支付丰", 258.89, 286.39), block("e", 289.14, 291.89),
                 block("足食", 294.64, 305.64), block("Y114405619", 311.2, 338.7),
                 block("智慧零售", 258.89, 280.89, 108)]
        for word in words:
            word["bottom"] = word["top"] + 5.5
        for order in (words, list(reversed(words))):
            cells, issues = assign_coordinate_blocks(order, ["对手信息", "日 志 号"],
                                                     [(258.89, 280.89), (311.2, 333.2)], 400)
            self.assertFalse(issues)
            self.assertEqual([w["text"] for w in cells[0]], ["微信支付丰 e 足食", "智慧零售"])
            self.assertEqual([w["text"] for w in cells[1]], ["Y114405619"])

    def test_nearest_neighbor_wins_without_using_header_midpoint(self):
        words = [block("左", 20, 40), block("尾", 42, 74), block("右", 77, 90)]
        cells, issues = self.assign(words, ("A", "B", "C"))
        self.assertFalse(issues)
        self.assertEqual([w["text"] for w in cells[0]], ["左 尾"])
        self.assertEqual([w["text"] for w in cells[1]], ["右"])

    def test_equal_distance_between_different_columns_stays_ambiguous(self):
        words = [block("左", 20, 40), block("尾", 42, 75), block("右", 77, 90)]
        for order in (words, list(reversed(words))):
            cells, issues = self.assign(order, ("A", "B", "C"))
            self.assertEqual(cells[:2], [[words[0]], [words[2]]])
            self.assertEqual([w["text"] for w in issues], ["尾"])

    def test_normal_space_cannot_join_blocks_anchored_in_different_headers(self):
        words = [block("左", 20, 78), block("右", 80, 90)]
        cells, issues = self.assign(words, ("A", "B", "C"))
        self.assertEqual(cells[:2], [[words[0]], [words[1]]])
        self.assertFalse(issues)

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

    def test_multiple_merge_rounds_cannot_hide_two_complete_amounts(self):
        words = [block("10.00", 45, 53), block("20.00", 55, 65), block("RMB", 68, 83)]
        cells, issues = self.assign(words, ("支出金额", "账户余额", "摘要"))
        self.assertTrue(issues)
        self.assertFalse(any("10.00 20.00" in w['text'] for cell in cells for w in cell))

    def test_unanchored_continuous_blocks_do_not_prove_their_own_column(self):
        words = [block("10.00", 45, 55), block("公司", 57, 64)]
        cells, issues = self.assign(words)
        self.assertFalse(any(cells))
        self.assertEqual([w["text"] for w in issues], ["10.00 公司"])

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
