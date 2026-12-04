import tempfile
import unittest
from pathlib import Path

from confirmvoice.instruction_extractor import verified_source_facts
from confirmvoice.safety_validator import validate_proposal
from confirmvoice.semantic_comparator import evaluate
from confirmvoice.store import SessionStore


class OfflinePrototypeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SessionStore(Path(self.tmp.name) / "cv.sqlite3")
        self.sid = self.store.ensure_demo("boxes")

    def tearDown(self):
        self.tmp.cleanup()

    def test_fixed_demo_has_corrected_fact_and_no_audio(self):
        session = self.store.session(self.sid)
        self.assertEqual(session["source_type"], "fixed")
        self.assertIsNone(session["audio_relpath"])
        facts = self.store.facts(self.sid, active_only=False)
        active = verified_source_facts(self.store.transcript(self.sid), facts)
        self.assertEqual({f["fact_id"] for f in active}, {"F01", "F02", "F04"})

    def test_demo_seed_is_idempotent(self):
        self.assertEqual(self.sid, self.store.ensure_demo("boxes"))
        self.assertEqual(len(self.store.sessions()), 1)

    def test_input_is_optional_for_transcript_but_required_for_evaluation(self):
        self.assertTrue(self.store.transcript(self.sid))
        with self.assertRaises(ValueError):
            self.store.create_attempt(self.sid, "  ")

    def test_summary_omission_is_unconfirmed(self):
        answer = "青い箱を持って9時半に集合"
        aid = self.store.create_attempt(self.sid, answer)

        def model(_prompt):
            return {"items": [
                {"fact_id": "F01", "status": "MATCH", "source_quote": "青い箱を持ってきてください", "answer_quote": "青い箱を持って", "explanation": "持参が一致"},
                {"fact_id": "F02", "status": "UNCONFIRMED", "source_quote": "赤い箱には触らないでください", "answer_quote": "", "explanation": "省略"},
                {"fact_id": "F04", "status": "MATCH", "source_quote": "9時半に変更します", "answer_quote": "9時半に集合", "explanation": "訂正後の時刻"},
            ]}

        result = evaluate(self.store, aid, model_call=model)
        self.assertEqual({r["fact_id"]: r["status"] for r in result},
                         {"F01": "MATCH", "F02": "UNCONFIRMED", "F04": "MATCH"})
        self.assertEqual(self.store.attempt(aid)["analysis_status"], "evaluated")

    def test_outdated_fact_id_is_rejected(self):
        facts = self.store.facts(self.sid)
        proposal = {"items": [{"fact_id": "F03", "status": "MATCH", "source_quote": "9時", "answer_quote": "9時", "explanation": "old"}]}
        with self.assertRaises(ValueError):
            validate_proposal(proposal, facts, "9時")

    def test_correction_cycle_and_wrong_segment_are_rejected(self):
        facts = self.store.facts(self.sid, active_only=False)
        revised = [dict(f) for f in facts]
        for fact in revised:
            if fact["fact_id"] == "F04":
                fact["revision_status"] = "revised"
                fact["replaced_by"] = "F03"
        with self.assertRaisesRegex(ValueError, "cycle"):
            verified_source_facts(self.store.transcript(self.sid), revised)
        revised = [dict(f) for f in facts]
        revised[0]["segment_id"] = "missing"
        with self.assertRaisesRegex(ValueError, "evidence"):
            verified_source_facts(self.store.transcript(self.sid), revised)

    def test_fabricated_quote_falls_back_to_indeterminate(self):
        aid = self.store.create_attempt(self.sid, "青い箱")

        def fabricated(_prompt):
            return {"items": [{"fact_id": f["fact_id"], "status": "MATCH",
                               "source_quote": "存在しない指示", "answer_quote": "青い箱", "explanation": "根拠なし"}
                              for f in self.store.facts(self.sid)]}

        result = evaluate(self.store, aid, model_call=fabricated)
        self.assertTrue(all(r["status"] == "INDETERMINATE" and r["validation_status"] == "rejected" for r in result))

    def test_uncertain_source_cannot_be_confirmed_by_model(self):
        with self.store.connect() as db:
            db.execute("UPDATE TranscriptSegment SET recognition_state='uncertain' WHERE session_id=?", (self.sid,))
        facts = verified_source_facts(self.store.transcript(self.sid), self.store.facts(self.sid, active_only=False))
        proposal = {"items": [
            {"fact_id": f["fact_id"], "status": "MATCH", "source_quote": f["source_quote"],
             "answer_quote": "青い箱", "explanation": "AIが一致と提案"} for f in facts
        ]}
        results = validate_proposal(proposal, facts, "青い箱")
        self.assertTrue(all(r["status"] == "SOURCE_UNCERTAIN" for r in results))

    def test_model_failure_does_not_claim_match(self):
        aid = self.store.create_attempt(self.sid, "青い箱")

        def stopped(_prompt):
            raise TimeoutError("simulated local model timeout")

        result = evaluate(self.store, aid, model_call=stopped)
        self.assertEqual(len(result), 3)
        self.assertTrue(all(r["status"] == "INDETERMINATE" for r in result))
        self.assertTrue(all("TimeoutError" not in r["explanation"] for r in result))
        self.assertTrue(all(r["uncertainty_reason"] == "model_timeout" for r in result))

    def test_transcript_revision_stales_old_attempt(self):
        aid = self.store.create_attempt(self.sid, "青い箱")
        self.assertEqual(self.store.revise_transcript(self.sid, "青い箱を運ぶ"), 2)
        with self.assertRaisesRegex(ValueError, "version changed"):
            evaluate(self.store, aid, model_call=lambda _: {})
        new_aid = self.store.create_attempt(self.sid, "青い箱")
        result = evaluate(self.store, new_aid, model_call=lambda _: {})
        self.assertEqual(result[0]["status"], "INDETERMINATE")
        self.assertEqual(result[0]["uncertainty_reason"], "source_facts_unverified")
        self.assertNotIn("ValueError", result[0]["explanation"])

    def test_results_are_append_only_per_attempt(self):
        aid = self.store.create_attempt(self.sid, "青い箱")
        evaluate(self.store, aid, model_call=lambda _: {})
        with self.assertRaises(ValueError):
            evaluate(self.store, aid, model_call=lambda _: {})

    def test_delete_cascades_all_offline_records(self):
        aid = self.store.create_attempt(self.sid, "青い箱")
        evaluate(self.store, aid, model_call=lambda _: {})
        self.assertTrue(self.store.delete_session(self.sid))
        self.assertIsNone(self.store.session(self.sid))
        self.assertIsNone(self.store.attempt(aid))
        self.assertEqual(self.store.results(aid), [])
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM TranscriptSegment WHERE session_id=?", (self.sid,)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM InstructionFact WHERE session_id=?", (self.sid,)).fetchone()[0], 0)

    def test_audio_session_cannot_be_partially_deleted(self):
        with self.store.connect() as db:
            db.execute("UPDATE Session SET audio_relpath='sessions/x.wav' WHERE session_id=?", (self.sid,))
        with self.assertRaises(RuntimeError):
            self.store.delete_session(self.sid)
        self.assertIsNotNone(self.store.session(self.sid))

    def test_full_lifecycle_restart_recompare_and_delete(self):
        path = self.store.path
        first = self.store.create_attempt(self.sid, "青い箱を持参、9時半に集合")
        evaluate(self.store, first, model_call=lambda _: {"items": [
            {"fact_id": "F01", "status": "MATCH", "source_quote": "青い箱", "answer_quote": "青い箱", "explanation": "対象が一致"},
            {"fact_id": "F02", "status": "UNCONFIRMED", "source_quote": "赤い箱", "answer_quote": "", "explanation": "省略"},
            {"fact_id": "F04", "status": "MATCH", "source_quote": "9時半", "answer_quote": "9時半", "explanation": "訂正後の時刻"},
        ]})
        reopened = SessionStore(path)
        self.assertEqual(reopened.attempt(first)["user_text"], "青い箱を持参、9時半に集合")
        self.assertEqual(len(reopened.results(first)), 3)
        second = reopened.create_attempt(self.sid, "青い箱を持参、9時半に集合、赤い箱には触れない")
        evaluate(reopened, second, model_call=lambda _: {"items": [
            {"fact_id": "F01", "status": "MATCH", "source_quote": "青い箱", "answer_quote": "青い箱", "explanation": "対象が一致"},
            {"fact_id": "F02", "status": "MATCH", "source_quote": "赤い箱", "answer_quote": "赤い箱", "explanation": "禁止が一致"},
            {"fact_id": "F04", "status": "MATCH", "source_quote": "9時半", "answer_quote": "9時半", "explanation": "訂正後の時刻"},
        ]})
        self.assertEqual(len(reopened.attempts(self.sid)), 2)
        version = reopened.revise_transcript(self.sid, "青い箱を運んでください")
        self.assertEqual(version, 2)
        self.assertEqual(reopened.results(first)[0]["transcript_version"], 1)
        self.assertEqual(reopened.transcript(self.sid, 1)[0]["recognized_text"],
                         "青い箱を持ってきてください。赤い箱には触らないでください。集合は9時、いや、9時半に変更します。")
        self.assertTrue(reopened.delete_session(self.sid))
        with reopened.connect() as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            for table in ("Session", "TranscriptSegment", "InstructionFact", "UnderstandingAttempt", "ComparisonResult"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
