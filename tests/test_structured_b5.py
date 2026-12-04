import unittest

from confirmvoice.structured_b5_engine import supplement_explicit_limit


class ExplicitLimitTests(unittest.TestCase):
    def test_literal_synonym_with_exact_quotes(self):
        transcript = [{"segment_id": "S01", "recognized_text": "火曜日だけ札を付けてください。"}]
        source, answer, missing = supplement_explicit_limit([], [], ["CONDITION"], transcript,
                                                            "火曜のみ札を付けます。")
        self.assertEqual((source[0]["quote"], answer[0]["quote"], missing), ("だけ", "のみ", []))
        self.assertEqual(source[0]["segment_id"], "S01")

    def test_omitted_limit_has_no_answer_element(self):
        transcript = [{"segment_id": "S01", "recognized_text": "雨の場合だけ札を付けてください。"}]
        source, answer, missing = supplement_explicit_limit([], [], ["CONDITION"], transcript,
                                                            "札を付けます。")
        self.assertEqual(source[0]["quote"], "だけ")
        self.assertEqual(answer, [])
        self.assertEqual(missing, [])

    def test_multiple_source_qualifiers_are_not_guessed(self):
        transcript = [{"segment_id": "S01", "recognized_text": "月曜だけ、雨の日だけ札を付けてください。"}]
        source, answer, missing = supplement_explicit_limit([], [], ["CONDITION"], transcript,
                                                            "月曜のみ札を付けます。")
        self.assertEqual((source, answer, missing), ([], [], ["CONDITION"]))
