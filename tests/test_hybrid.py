import unittest

from confirmvoice.hybrid_engine import contradiction_witness, decide, linked_complete_match


def a(status="MATCH", source="青い箱", answer="青い箱", validated=True):
    return {"status": status, "source_quote": source, "answer_quote": answer,
            "validation_status": "validated" if validated else "rejected"}


def b(status="MATCH", validated=True):
    return {"final_status": status, "validation_status": "validated" if validated else "rejected",
            "comparisons": [{"status": status}] if status == "CONTRADICTION" else []}


class HybridTests(unittest.TestCase):
    def test_numeric_conflict_survives_structured_rejection(self):
        result = decide("10時に集合してください。", "11時に集合します。",
                        a("CONTRADICTION", "10時", "11時"), b(validated=False))
        self.assertEqual(result["status"], "CONTRADICTION")
        self.assertEqual(result["witness"]["source_quote"], "10時")

    def test_old_revision_is_not_current_conflict(self):
        source = "9時に集合してください。いや、9時半に変更します。"
        self.assertIsNone(contradiction_witness(source, "9時半に集合します。"))
        result = decide(source, "9時半に集合します。",
                        a("CONTRADICTION", "9時に集合してください", "9時半"), b("MATCH"))
        self.assertEqual(result["status"], "INDETERMINATE")

    def test_correction_value_before_change_verb_is_current(self):
        source = "9時に集合してください。いや、9時半に変更します。"
        result = decide(source, "9時に集合します。",
                        a("CONTRADICTION", "9時半に変更します", "9時に集合します"),
                        b(validated=False))
        self.assertEqual(result["status"], "CONTRADICTION")
        self.assertEqual(result["witness"]["source_quote"], "9時半")

    def test_standalone_correction_uses_following_instruction(self):
        source = "集合は9時です。訂正します。9時半にしてください。"
        result = decide(source, "9時に集合します。",
                        a("CONTRADICTION", "9時半にしてください", "9時に集合します"),
                        b(validated=False))
        self.assertEqual(result["status"], "CONTRADICTION")

    def test_focused_negative_verb_conflict(self):
        result = decide("開けないでください", "扉を開けます。",
                        a("CONTRADICTION", "開けないでください", "開けます"),
                        b("UNCONFIRMED"))
        self.assertEqual(result["status"], "CONTRADICTION")

    def test_synonym_link_needs_full_source_coverage(self):
        source = "青い傘を受け取ってください。"
        answer = "青い傘をもらいます。"
        structured = {"validation_status": "validated", "stages": {"coverage": {"missing_cues": []}},
                      "elements": [
                          {"element_id": "S1", "origin": "transcript", "element_state": "active",
                           "element_type": "TARGET", "normalized": "青い傘", "original_text": "青い傘",
                           "start_char": 0, "end_char": 3},
                          {"element_id": "S2", "origin": "transcript", "element_state": "active",
                           "element_type": "ACTION", "normalized": "受け取る", "original_text": "受け取ってください",
                           "start_char": 4, "end_char": 13},
                          {"element_id": "A1", "origin": "answer", "element_state": "active",
                           "element_type": "TARGET", "normalized": "青い傘", "original_text": "青い傘",
                           "start_char": 0, "end_char": 3},
                          {"element_id": "A2", "origin": "answer", "element_state": "active",
                           "element_type": "ACTION", "normalized": "受け取る", "original_text": "もらいます",
                           "start_char": 4, "end_char": 9}],
                      "comparisons": [
                          {"source_element_id": "S1", "answer_element_ids": '["A1"]',
                           "status": "MATCH", "validation_status": "validated"},
                          {"source_element_id": "S2", "answer_element_ids": '["A2"]',
                           "status": "INDETERMINATE", "validation_status": "validated"}]}
        self.assertTrue(linked_complete_match(source, answer, structured))
        self.assertEqual(decide(source, answer, a("MATCH"), structured)["status"], "MATCH")
        self.assertFalse(linked_complete_match("青い傘と箱を受け取ってください。", answer, structured))
        structured["stages"]["coverage"]["missing_cues"] = ["TARGET"]
        self.assertFalse(linked_complete_match(source, answer, structured))

    def test_unconfirmed_overrules_old_match(self):
        self.assertEqual(decide("実習室で待ってください。", "待ちます。",
                                a(), b("UNCONFIRMED"))["status"], "UNCONFIRMED")

    def test_ambiguous_answer_never_becomes_match(self):
        self.assertEqual(decide("実習室で待ってください。", "いつもの場所で待ちます。",
                                a(), b("INDETERMINATE"))["status"], "INDETERMINATE")

    def test_no_unverified_conflict(self):
        result = decide("欠席者以外は受け取ってください。", "出席者は受け取ります。",
                        a("CONTRADICTION", "欠席者以外", "出席者"), b(validated=False))
        self.assertEqual(result["status"], "INDETERMINATE")

    def test_abbreviated_second_document_is_not_a_conflict(self):
        result = decide("資料Bは提出せず、資料Aを出してください。", "資料A提出、Bは出さない。",
                        a("CONTRADICTION", "資料Bは提出せず", "資料A提出、Bは出さない"),
                        b(validated=False))
        self.assertEqual(result["status"], "INDETERMINATE")

    def test_only_joint_match_is_whole_match(self):
        self.assertEqual(decide("青い箱を持ってきてください。", "青い箱を持参。",
                                a(), b())["status"], "MATCH")
        self.assertEqual(decide("青い箱を持ってきてください。", "青い箱を持参。",
                                a(validated=False), b())["status"], "INDETERMINATE")


if __name__ == "__main__":
    unittest.main()
