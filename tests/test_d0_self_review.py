"""Self-review flow tests: no model call and no Azure network call."""
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from confirmvoice.d0_gui import ASSETS
from confirmvoice.d0_self_review import SelfReviewApp
from confirmvoice.d0_speech import MockSpeechAdapter, Recognition
from confirmvoice.d0_mic import MicTranscript
from confirmvoice.d0_sr_store import SelfReviewStore


def saved_azure():
    fixed = MockSpeechAdapter(ASSETS / "d0_correction.json").recognize_wav(
        ASSETS / "d0_correction.wav")
    return Recognition(fixed.text, "azure", fixed.wav_sha256, fixed.duration_seconds, "saved-id")


def spin(root, condition):
    deadline = time.monotonic() + 4
    while not condition() and time.monotonic() < deadline:
        root.update()
        time.sleep(.01)
    if not condition():
        raise AssertionError("GUI worker did not finish")


class SelfReviewTests(unittest.TestCase):
    def test_saved_azure_initially_hidden_and_direct_without_answer(self):
        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk(); root.withdraw()
            try:
                app = SelfReviewApp(root, data_dir=Path(temp), saved_result=saved_azure())
                self.assertTrue(app.choose.winfo_manager())
                self.assertFalse(app.direct_view.winfo_manager())
                self.assertEqual(app.direct_transcript.get("1.0", "end").strip(), "")
                self.assertEqual(app.store.notes(app.review_id), [])
                app.open_direct()
                self.assertIn("9時半にしてください", app.direct_transcript.get("1.0", "end"))
                self.assertTrue(app.store.review(app.review_id)["first_viewed_at"])
                self.assertEqual(app.store.notes(app.review_id), [])
            finally:
                root.destroy()

    def test_pre_view_note_compare_revision_and_confirmation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk(); root.withdraw()
            try:
                app = SelfReviewApp(root, data_dir=Path(temp), saved_result=saved_azure())
                app.open_input()
                app.answer.insert("1.0", "9時に集合します。")
                app.open_compare()
                self.assertEqual(app.compare_answer.get("1.0", "end").strip(), "9時に集合します。")
                self.assertIn("9時半", app.compare_transcript.get("1.0", "end"))
                self.assertIn("保存済みAzure", app.compare_source.get())
                notes = app.store.notes(app.review_id)
                self.assertEqual([x["phase"] for x in notes], ["before_view"])
                app.open_input()
                app.answer.delete("1.0", "end")
                app.answer.insert("1.0", "9時半に集合します。")
                app.save_input()
                app.open_compare()
                app.confirm()
                notes = app.store.notes(app.review_id)
                self.assertEqual([x["phase"] for x in notes], ["before_view", "after_view"])
                self.assertEqual(notes[0]["content"], "9時に集合します。")
                self.assertEqual(notes[1]["content"], "9時半に集合します。")
                self.assertTrue(app.store.review(app.review_id)["confirmed_at"])
                self.assertNotIn("CONTRADICTION", app.status.get())
            finally:
                root.destroy()

    def test_arbitrary_text_and_no_ollama_dependency(self):
        with tempfile.TemporaryDirectory() as temp, patch("urllib.request.urlopen", side_effect=AssertionError("Ollama called")):
            root = tk.Tk(); root.withdraw()
            try:
                app = SelfReviewApp(root, data_dir=Path(temp), saved_result=saved_azure())
                app.open_input()
                app.answer.insert("1.0", "・集合\n・時間は要確認")
                app.save_input()
                app.open_compare()
                self.assertIn("時間は要確認", app.compare_answer.get("1.0", "end"))
                self.assertEqual(app.store.notes(app.review_id)[0]["phase"], "before_view")
            finally:
                root.destroy()

    def test_mock_source_and_second_session_do_not_mix_notes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk(); root.withdraw()
            try:
                app = SelfReviewApp(root, data_dir=Path(temp), saved_result=saved_azure())
                first = app.review_id
                app.open_input(); app.answer.insert("1.0", "最初の入力"); app.save_input()
                app.run_mock()
                second = app.review_id
                self.assertNotEqual(first, second)
                self.assertEqual(app.answer.get("1.0", "end").strip(), "")
                self.assertEqual(app.store.notes(second), [])
                app.open_direct()
                self.assertIn("模擬認識", app.direct_source.get())
                self.assertEqual(app.store.notes(first)[0]["content"], "最初の入力")
            finally:
                root.destroy()

    def test_restart_history_is_hidden_and_persistent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk(); root.withdraw()
            app = SelfReviewApp(root, data_dir=Path(temp), saved_result=saved_azure())
            first = app.review_id
            app.open_input(); app.answer.insert("1.0", "閲覧前のメモ"); app.open_direct()
            root.destroy()
            root2 = tk.Tk(); root2.withdraw()
            try:
                again = SelfReviewApp(root2, data_dir=Path(temp))
                self.assertFalse(again.direct_view.winfo_manager())
                self.assertEqual(again.direct_transcript.get("1.0", "end").strip(), "")
                self.assertIn(first, again.history_ids)
                again.history.current(again.history_ids.index(first))
                again.open_history()
                self.assertEqual(again.answer.get("1.0", "end").strip(), "閲覧前のメモ")
                self.assertFalse(again.direct_view.winfo_manager())
                self.assertIn("閲覧前", again.note_history.get("1.0", "end"))
            finally:
                root2.destroy()

    def test_saved_azure_backup_is_reused_without_duplicate_review(self):
        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk(); root.withdraw()
            first = SelfReviewApp(root, data_dir=Path(temp), saved_result=saved_azure())
            review = first.review_id
            count = len(first.store.reviews())
            root.destroy()
            root2 = tk.Tk(); root2.withdraw()
            try:
                again = SelfReviewApp(root2, data_dir=Path(temp), saved_result=saved_azure())
                self.assertEqual(again.review_id, review)
                self.assertEqual(len(again.store.reviews()), count)
                again.load_saved()
                self.assertEqual(len(again.store.reviews()), count)
                self.assertFalse(again.direct_view.winfo_manager())
            finally:
                root2.destroy()

    def test_fake_azure_result_remains_hidden_after_completion(self):
        class FakeAzure:
            remaining = 3
            used = 3
            limit = 6
            calls = 0
            def recognize_wav(self, path, *, approved):
                self.calls += 1
                self.used += 1
                self.remaining -= 1
                return saved_azure()

        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk(); root.withdraw()
            try:
                fake = FakeAzure()
                app = SelfReviewApp(root, data_dir=Path(temp), azure_adapter=fake)
                app.run_azure()
                spin(root, lambda: app.review_id is not None and not app.busy)
                self.assertEqual(fake.calls, 1)
                self.assertFalse(app.direct_view.winfo_manager())
                self.assertEqual(app.compare_transcript.get("1.0", "end").strip(), "")
                self.assertIn("今回のAzure WAV実認識", app.store.review(app.review_id)["source_label"])
            finally:
                root.destroy()

    def test_database_adds_tables_without_changing_existing_sessions(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "d0.sqlite3"
            store = SelfReviewStore(path)
            review = store.new_review(saved_azure(), "保存済みAzure実認識")
            speech = store.review(review)["speech_session_id"]
            self.assertIn("9時半", store.speech.transcript(speech)[0]["recognized_text"])
            self.assertEqual(store.notes(review), [])

    def test_d1_saved_wav_playback_restart_and_delete(self):
        class FakePlayer:
            played = None
            stopped = 0
            def play(self, path):
                self.played = path
            def stop(self):
                self.stopped += 1
        with tempfile.TemporaryDirectory() as temp:
            player = FakePlayer()
            root = tk.Tk(); root.withdraw()
            app = SelfReviewApp(root, data_dir=Path(temp), playback=player)
            app.save_audio.set(True)
            app.run_mock()
            review = app.review_id
            path = app.store.audio_path(review)
            app.open_input(); app.answer.insert("1.0", "9時に集合します。")
            app.open_compare()
            app.play_audio(); app.stop_audio()
            self.assertEqual(player.played, path)
            self.assertTrue(path.is_file())
            root.destroy()

            root2 = tk.Tk(); root2.withdraw()
            try:
                again = SelfReviewApp(root2, data_dir=Path(temp), playback=player)
                again.history.current(again.history_ids.index(review))
                again.open_history()
                self.assertFalse(again.direct_view.winfo_manager())
                self.assertEqual(again.answer.get("1.0", "end").strip(), "9時に集合します。")
                self.assertEqual(again.store.audio_path(review), path)
                with patch("confirmvoice.d0_self_review.messagebox.askyesno", return_value=True):
                    again.delete_current()
                self.assertFalse(path.exists())
                self.assertIsNone(again.store.review(review))
            finally:
                root2.destroy()

    def test_fake_mic_requires_consent_and_preserves_self_review_flow(self):
        class FakeMic:
            active = False
            calls = 0
            def start(self, *, consent, approved, max_seconds):
                self.calls += 1
                self.active = True
            def stop(self):
                self.active = False
                return MicTranscript(("集合は9時半です。",), ("fake-id",), 2.0)

        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk(); root.withdraw()
            try:
                fake = FakeMic()
                app = SelfReviewApp(root, data_dir=Path(temp), mic_adapter=fake)
                app.start_mic()
                self.assertEqual(fake.calls, 0)
                app.consent.set(True)
                app.start_mic()
                spin(root, lambda: app.mic_state == "recording")
                app.stop_mic()
                spin(root, lambda: app.mic_state == "idle" and app.review_id is not None)
                self.assertEqual(fake.calls, 1)
                self.assertEqual(app.direct_transcript.get("1.0", "end").strip(), "")
                app.open_input()
                app.answer.insert("1.0", "9時に集合します。")
                app.open_compare()
                self.assertIn("9時半", app.compare_transcript.get("1.0", "end"))
                self.assertIn("マイク", app.store.review(app.review_id)["source_label"])
            finally:
                root.destroy()


if __name__ == "__main__":
    unittest.main()
