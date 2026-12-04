import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk

from confirmvoice.gui import App


class GuiSmokeTests(unittest.TestCase):
    def test_structured_result_and_local_model_failure_are_readable(self):
        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk()
            root.withdraw()
            try:
                extraction = {"source": [
                    {"id": "S1", "type": "ACTION", "normalized": "持参", "quote": "持ってきてください", "segment_id": "S01", "state": "active"},
                    {"id": "S2", "type": "TARGET", "normalized": "青い箱", "quote": "青い箱", "segment_id": "S01", "state": "active"},
                    {"id": "S3", "type": "LOCATION", "normalized": "実習室", "quote": "実習室", "segment_id": "S01", "state": "active"},
                ], "answer": [
                    {"id": "A1", "type": "ACTION", "normalized": "持参", "quote": "持参", "state": "active"},
                    {"id": "A2", "type": "TARGET", "normalized": "青い箱", "quote": "青い箱", "state": "active"},
                ]}
                proposal = {"items": [
                    {"source_id": "S1", "answer_ids": ["A1"], "status": "MATCH", "explanation": "行動が対応"},
                    {"source_id": "S2", "answer_ids": ["A2"], "status": "MATCH", "explanation": "対象が対応"},
                    {"source_id": "S3", "answer_ids": [], "status": "UNCONFIRMED", "explanation": "場所は未記載"},
                ]}
                calls = iter([extraction, proposal])
                app = App(root, Path(temp), model_call=lambda _: next(calls), structured=True)
                app.acknowledge_notice()
                with app.store.connect() as db:
                    db.execute("UPDATE TranscriptSegment SET recognized_text=? WHERE session_id=?",
                               ("青い箱を実習室へ持ってきてください。", app.selected_id))
                app.show_understanding()
                app.answer.insert("1.0", "青い箱を持参")
                app.start_evaluation()
                deadline = time.monotonic() + 5
                while app.busy and time.monotonic() < deadline:
                    root.update()
                    time.sleep(.01)
                self.assertFalse(app.busy)
                view = next(w for w in app.frame.winfo_children() if isinstance(w, tk.Text))
                self.assertIn("LOCATION", view.get("1.0", "end"))
                self.assertIn("回答から確認できない点", view.get("1.0", "end"))
                choice = next(w for w in app.frame.winfo_children() if isinstance(w, ttk.Combobox))
                choice.current(2)
                evidence_button = next(w for w in app.frame.winfo_children()
                                       if isinstance(w, ttk.Button) and w.cget("text") == "選択した条件の根拠を見る")
                evidence_button.invoke()
                transcript_view = next(w for w in app.frame.winfo_children() if isinstance(w, tk.Text))
                evidence_span = transcript_view.tag_ranges("evidence")
                self.assertEqual(transcript_view.get(evidence_span[0], evidence_span[1]), "実習室")
                app.model_call = lambda _: (_ for _ in ()).throw(ConnectionRefusedError("Ollama stopped"))
                app.show_understanding()
                app.answer.insert("1.0", "青い箱")
                app.start_evaluation()
                deadline = time.monotonic() + 5
                while app.busy and time.monotonic() < deadline:
                    root.update()
                    time.sleep(.01)
                result = app.store.results(app.store.attempts(app.selected_id)[0]["attempt_id"])
                self.assertEqual(result[0]["status"], "INDETERMINATE")
                self.assertNotIn("ConnectionRefusedError", result[0]["explanation"])
            finally:
                root.destroy()

    def test_offline_windows_gui_navigation_and_result(self):
        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk()
            root.withdraw()
            try:
                def mock_model(_prompt):
                    return {"items": [
                        {"fact_id": "F01", "status": "MATCH", "source_quote": "青い箱", "answer_quote": "青い箱", "explanation": "対象が一致"},
                        {"fact_id": "F02", "status": "UNCONFIRMED", "source_quote": "赤い箱", "answer_quote": "", "explanation": "省略"},
                        {"fact_id": "F04", "status": "UNCONFIRMED", "source_quote": "9時半", "answer_quote": "", "explanation": "省略"},
                    ]}

                app = App(root, Path(temp), model_call=mock_model)
                app.acknowledge_notice()
                app.show_transcript()  # direct access without an understanding attempt
                app.show_recording()
                app.show_understanding()
                app.answer.insert("1.0", "青い箱を持ってくる")
                app.start_evaluation()
                deadline = time.monotonic() + 5
                while app.busy and time.monotonic() < deadline:
                    root.update()
                    time.sleep(.01)
                self.assertFalse(app.busy)
                self.assertEqual(app.frame.winfo_children()[0].cget("text"), "理解の確認結果")
                self.assertEqual(len(app.store.attempts(app.selected_id)), 1)
                app.show_transcript("青い箱")
                text_widget = next(w for w in app.frame.winfo_children() if isinstance(w, tk.Text))
                self.assertTrue(text_widget.tag_ranges("evidence"))
                app.show_history()
                self.assertTrue(root.winfo_exists())
            finally:
                root.destroy()

    def test_old_result_evidence_opens_old_transcript_version(self):
        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk()
            root.withdraw()
            try:
                app = App(root, Path(temp), model_call=lambda _: {"items": [
                    {"fact_id": "F01", "status": "MATCH", "source_quote": "青い箱", "answer_quote": "青い箱", "explanation": "一致"},
                    {"fact_id": "F02", "status": "UNCONFIRMED", "source_quote": "赤い箱", "answer_quote": "", "explanation": "省略"},
                    {"fact_id": "F04", "status": "UNCONFIRMED", "source_quote": "9時半", "answer_quote": "", "explanation": "省略"},
                ]})
                app.acknowledge_notice()
                aid = app.store.create_attempt(app.selected_id, "青い箱")
                from confirmvoice.semantic_comparator import evaluate
                evaluate(app.store, aid, model_call=app.model_call)
                app.store.revise_transcript(app.selected_id, "新しい版には別の指示があります")
                app.show_results(aid)
                button = next(w for w in app.frame.winfo_children()
                              if isinstance(w, ttk.Button)
                              and w.cget("text") == "F01 の根拠を見る")
                button.invoke()
                labels = [w.cget("text") for w in app.frame.winfo_children()
                          if isinstance(w, ttk.Label)]
                self.assertTrue(any("版 1" in label for label in labels))
                self.assertTrue(any("過去の文字起こし版" in label for label in labels))
                view = next(w for w in app.frame.winfo_children() if isinstance(w, tk.Text))
                self.assertIn("青い箱を持ってきてください", view.get("1.0", "end"))
            finally:
                root.destroy()


if __name__ == "__main__":
    unittest.main()
