import tempfile
import unittest
from pathlib import Path

from confirmvoice.store import SessionStore
from confirmvoice.structured_engine import (evaluate_structured, supplement_explicit_answer_mentions,
                                            validate_comparisons, validate_extraction)


class StructuredSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SessionStore(Path(self.temp.name) / "test.sqlite3")
        self.sid = self.store.ensure_demo("boxes")
        with self.store.connect() as db:
            db.execute("UPDATE TranscriptSegment SET recognized_text=? WHERE session_id=?",
                       ("青い箱を実習室へ持ってきてください。", self.sid))
        self.aid = self.store.create_attempt(self.sid, "青い箱を持参")

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def extraction():
        return {"source": [
            {"id": "S1", "type": "ACTION", "normalized": "持参", "quote": "持ってきてください", "segment_id": "S01", "state": "active"},
            {"id": "S2", "type": "TARGET", "normalized": "青い箱", "quote": "青い箱", "segment_id": "S01", "state": "active"},
            {"id": "S3", "type": "LOCATION", "normalized": "実習室", "quote": "実習室", "segment_id": "S01", "state": "active"},
        ], "answer": [
            {"id": "A1", "type": "ACTION", "normalized": "持参", "quote": "持参", "state": "active"},
            {"id": "A2", "type": "TARGET", "normalized": "青い箱", "quote": "青い箱", "state": "active"},
        ]}

    def test_missing_location_cannot_be_promoted_to_match(self):
        proposal = {"items": [
            {"source_id": "S1", "answer_ids": ["A1"], "status": "MATCH", "explanation": "行動が対応"},
            {"source_id": "S2", "answer_ids": ["A2"], "status": "MATCH", "explanation": "対象が対応"},
            {"source_id": "S3", "answer_ids": [], "status": "MATCH", "explanation": "推測で一致"},
        ]}
        calls = iter([self.extraction(), proposal])
        final = evaluate_structured(self.store, self.aid, model_call=lambda _: next(calls))
        self.assertEqual(final[0]["status"], "UNCONFIRMED")
        self.assertEqual({r["element_type"]: r["status"] for r in self.store.element_results(self.aid)},
                         {"ACTION": "MATCH", "TARGET": "MATCH", "LOCATION": "UNCONFIRMED"})
        self.assertTrue(self.store.delete_session(self.sid))
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM SemanticElement").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM ElementComparison").fetchone()[0], 0)

    def test_unknown_answer_reference_forces_indeterminate(self):
        transcript = self.store.transcript(self.sid)
        proposal = self.extraction()
        proposal["answer"].append({"id": "A3", "type": "LOCATION", "normalized": "あの場所", "quote": "あの場所", "state": "active"})
        source, answer, _ = validate_extraction(proposal, transcript, "青い箱を持参、あの場所へ")
        self.assertEqual(answer[-1]["state"], "uncertain")
        comparisons = validate_comparisons({"items": [
            {"source_id": "S1", "answer_ids": ["A1"], "status": "MATCH", "explanation": "対応"},
            {"source_id": "S2", "answer_ids": ["A2"], "status": "MATCH", "explanation": "対応"},
            {"source_id": "S3", "answer_ids": ["A3"], "status": "MATCH", "explanation": "推測"},
        ]}, source, answer)
        self.assertEqual(comparisons[-1]["status"], "INDETERMINATE")

    def test_vague_quantity_is_not_absence_or_match(self):
        transcript = [{"segment_id": "S01", "recognized_text": "封筒を5枚持ってきてください。", "recognition_state": "final"}]
        proposal = {"source": [
            {"id": "S1", "type": "ACTION", "normalized": "持参", "quote": "持ってきてください", "segment_id": "S01", "state": "active"},
            {"id": "S2", "type": "QUANTITY", "normalized": "5枚", "quote": "5枚", "segment_id": "S01", "state": "active"},
        ], "answer": [{"id": "A1", "type": "QUANTITY", "normalized": "不定数", "quote": "何枚か", "state": "active"}]}
        source, answer, _ = validate_extraction(proposal, transcript, "何枚か持参")
        self.assertEqual(answer[0]["state"], "uncertain")
        result = validate_comparisons({"items": [
            {"source_id": "S1", "answer_ids": [], "status": "UNCONFIRMED", "explanation": "行動なし"},
            {"source_id": "S2", "answer_ids": ["A1"], "status": "MATCH", "explanation": "数量一致と誤提案"},
        ]}, source, answer)
        self.assertEqual(result[1]["status"], "INDETERMINATE")

    def test_unknown_source_quote_is_rejected_without_match(self):
        bad = self.extraction()
        bad["source"][1]["quote"] = "存在しない対象"
        result = evaluate_structured(self.store, self.aid, model_call=lambda _: bad)
        self.assertEqual(result[0]["status"], "INDETERMINATE")
        self.assertEqual(result[0]["validation_status"], "rejected")

    def test_missing_extracted_location_blocks_whole_match(self):
        proposal = self.extraction()
        proposal["source"] = proposal["source"][:2]
        source, _, missing = validate_extraction(proposal, self.store.transcript(self.sid), "青い箱を持参")
        self.assertEqual(len(source), 2)
        self.assertIn("LOCATION", missing)

    def test_stale_version_refuses_save(self):
        self.store.revise_transcript(self.sid, "別の指示です")
        with self.assertRaisesRegex(ValueError, "version changed"):
            evaluate_structured(self.store, self.aid, model_call=lambda _: {})

    def test_exact_omitted_answer_term_is_restored_without_numeric_substring(self):
        source = [{"id": "S1", "type": "TARGET", "normalized": "資料A", "quote": "資料A", "state": "active"},
                  {"id": "S2", "type": "TIME", "normalized": "9時", "quote": "9時", "state": "active"}]
        answer = supplement_explicit_answer_mentions(source, [], "資料Aは19時に提出")
        self.assertEqual([(x["type"], x["quote"]) for x in answer], [("TARGET", "資料A")])

    def test_explicit_hour_difference_overrides_model_match(self):
        source = [{"id": "S1", "type": "TIME", "quote": "午後2時", "state": "active"}]
        answer = [{"id": "A1", "type": "TIME", "quote": "13時", "state": "active"}]
        proposal = {"items": [{"source_id": "S1", "answer_ids": ["A1"],
                                "status": "MATCH", "explanation": "モデルが同じ時刻と誤認"}]}
        self.assertEqual(validate_comparisons(proposal, source, answer)[0]["status"], "CONTRADICTION")
        source[0]["state"] = "uncertain"
        self.assertEqual(validate_comparisons(proposal, source, answer)[0]["status"], "SOURCE_UNCERTAIN")

    def test_exception_without_named_excluded_group_is_not_a_certain_conflict(self):
        source = [{"id": "S1", "type": "CONDITION", "quote": "欠席者以外", "state": "active"}]
        answer = [{"id": "A1", "type": "CONDITION", "quote": "出席者", "state": "active"}]
        proposal = {"items": [{"source_id": "S1", "answer_ids": ["A1"],
                                "status": "CONTRADICTION", "explanation": "モデルの誤指摘"}]}
        self.assertEqual(validate_comparisons(proposal, source, answer)[0]["status"], "INDETERMINATE")
        answer[0]["quote"] = "欠席者も"
        self.assertEqual(validate_comparisons(proposal, source, answer)[0]["status"], "CONTRADICTION")

    def test_revision_without_later_active_target_is_incomplete(self):
        transcript = [{"segment_id": "S01", "recognized_text": "9時に集合。訂正して10時に集合してください。",
                       "recognition_state": "final"}]
        proposal = {"source": [
            {"id": "S1", "type": "TIME", "normalized": "9時", "quote": "9時", "segment_id": "S01", "state": "active"},
            {"id": "S2", "type": "TIME", "normalized": "10時", "quote": "10時", "segment_id": "S01", "state": "revised"},
            {"id": "S3", "type": "ACTION", "normalized": "集合", "quote": "集合してください", "segment_id": "S01", "state": "active"},
            {"id": "S4", "type": "REVISION", "normalized": "訂正", "quote": "訂正して", "segment_id": "S01", "state": "active"},
        ], "answer": []}
        _, _, missing = validate_extraction(proposal, transcript, "9時集合")
        self.assertIn("revision_target", missing)


if __name__ == "__main__":
    unittest.main()
