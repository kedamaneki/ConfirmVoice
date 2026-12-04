"""Offline D0 contract and Windows UI checks; no Azure call is made."""
import tempfile
import time
import tkinter as tk
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace

from confirmvoice.d0_gui import ASSETS, D0App
from confirmvoice.d0_speech import AzureRecognitionError, AzureSpeechAdapter, MockSpeechAdapter, Recognition, inspect_wav
from confirmvoice.semantic_comparator import evaluate
from confirmvoice.store import SessionStore


def mock_comparison(_prompt):
    return {"items": [{"fact_id": "F02", "status": "CONTRADICTION",
                       "source_quote": "9時半", "answer_quote": "9時",
                       "explanation": "訂正後の集合時刻と回答が異なる可能性"}]}


class D0Tests(unittest.TestCase):
    def setUp(self):
        self.wav = ASSETS / "d0_correction.wav"
        self.adapter = MockSpeechAdapter(ASSETS / "d0_correction.json")

    def test_fixture_is_japanese_wav_and_mock_is_hash_bound(self):
        path, duration, digest = inspect_wav(self.wav)
        self.assertEqual(path, self.wav.resolve())
        self.assertGreater(duration, 1)
        result = self.adapter.recognize_wav(path)
        self.assertEqual(result.wav_sha256, digest)
        self.assertIn("9時半", result.text)
        with tempfile.TemporaryDirectory() as temp:
            other = Path(temp) / "other.wav"
            with wave.open(str(other), "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(16000)
                audio.writeframes(b"\0\0" * 16000)
            with self.assertRaises(ValueError):
                self.adapter.recognize_wav(other)

    def test_azure_adapter_is_blocked_by_default_and_fake_sdk_contract(self):
        fake = SimpleNamespace()
        fake.calls = []
        fake.ResultReason = SimpleNamespace(RecognizedSpeech=1, NoMatch=2)

        class SpeechConfig:
            def __init__(self, subscription, region):
                fake.calls.append(("config", subscription, region))
                self.speech_recognition_language = None

        class AudioConfig:
            def __init__(self, filename):
                fake.calls.append(("audio", filename))

        class Recognizer:
            def __init__(self, speech_config, audio_config):
                fake.calls.append(("language", speech_config.speech_recognition_language))

            def recognize_once_async(self):
                fake.calls.append(("recognize",))
                return SimpleNamespace(get=lambda: SimpleNamespace(
                    reason=1, text="集合は9時半です。", result_id="fake-id"))

        fake.SpeechConfig = SpeechConfig
        fake.audio = SimpleNamespace(AudioConfig=AudioConfig)
        fake.SpeechRecognizer = Recognizer
        adapter = AzureSpeechAdapter("fake-key", "fake-region", sdk=fake)
        with self.assertRaises(PermissionError):
            adapter.recognize_wav(self.wav)
        self.assertEqual(fake.calls, [])
        result = adapter.recognize_wav(self.wav, approved=True)
        self.assertEqual(result.source_kind, "azure")
        self.assertEqual(result.sdk_result_id, "fake-id")
        self.assertIn(("language", "ja-JP"), fake.calls)
        self.assertIn(("recognize",), fake.calls)

    def test_azure_cancellation_reports_only_safe_code(self):
        fake = SimpleNamespace(ResultReason=SimpleNamespace(RecognizedSpeech=1, NoMatch=2, Canceled=3))
        fake.SpeechConfig = lambda **kwargs: SimpleNamespace(speech_recognition_language=None)
        fake.audio = SimpleNamespace(AudioConfig=lambda **kwargs: object())
        fake.SpeechRecognizer = lambda **kwargs: SimpleNamespace(
            recognize_once_async=lambda: SimpleNamespace(
                get=lambda: SimpleNamespace(reason=3, text="")))
        fake.CancellationDetails = lambda result: SimpleNamespace(
            code="AuthenticationFailure", error_details="secret-key-never-log")
        adapter = AzureSpeechAdapter("fake-key", "fake-region", sdk=fake)
        with self.assertRaises(AzureRecognitionError) as caught:
            adapter.recognize_wav(self.wav, approved=True)
        self.assertEqual(caught.exception.code, "AuthenticationFailure")
        self.assertNotIn("secret-key-never-log", str(caught.exception))

    def test_continuous_azure_collects_both_utterances(self):
        class Signal:
            def __init__(self):
                self.callbacks = []

            def connect(self, callback):
                self.callbacks.append(callback)

            def fire(self, event):
                for callback in self.callbacks:
                    callback(event)

        class Recognizer:
            def __init__(self, **kwargs):
                self.recognized = Signal()
                self.session_stopped = Signal()
                self.canceled = Signal()

            def start_continuous_recognition_async(self):
                for index, text in enumerate(("集合は9時です。", "訂正します。9時半にしてください。")):
                    self.recognized.fire(SimpleNamespace(result=SimpleNamespace(
                        reason=1, text=text, result_id=f"fake-{index}")))
                self.canceled.fire(SimpleNamespace(cancellation_details=SimpleNamespace(
                    reason=2, code="NoError")))
                return SimpleNamespace(get=lambda: None)

            def stop_continuous_recognition_async(self):
                return SimpleNamespace(get=lambda: None)

        fake = SimpleNamespace(ResultReason=SimpleNamespace(RecognizedSpeech=1),
                               CancellationReason=SimpleNamespace(Error=1))
        fake.SpeechConfig = lambda **kwargs: SimpleNamespace(speech_recognition_language=None)
        fake.audio = SimpleNamespace(AudioConfig=lambda **kwargs: object())
        fake.SpeechRecognizer = Recognizer
        result = AzureSpeechAdapter("fake-key", "fake-region", sdk=fake).recognize_wav_continuous(
            self.wav, approved=True)
        self.assertEqual(result.text, "集合は9時です。訂正します。9時半にしてください。")
        self.assertEqual(result.sdk_result_id, "fake-0,fake-1")

    def test_mock_transcript_and_comparison_saved_to_sqlite(self):
        with tempfile.TemporaryDirectory() as temp:
            store = SessionStore(Path(temp) / "d0.sqlite3")
            recognition = self.adapter.recognize_wav(self.wav)
            sid = store.create_speech_session(self.adapter.manifest["title"],
                                              recognition.text, recognition.wav_sha256,
                                              facts=self.adapter.manifest["facts"])
            self.assertEqual(store.transcript(sid)[0]["recognized_text"], recognition.text)
            self.assertEqual(store.attempts(sid), [])  # transcript needs no answer
            aid = store.create_attempt(sid, "9時に集合します。")
            evaluate(store, aid, model_call=mock_comparison)
            result = store.results(aid)
            self.assertEqual(result[0]["status"], "CONTRADICTION")
            self.assertEqual(result[0]["source_segment_id"], "S01")
            self.assertEqual(result[0]["transcript_version"], 1)

    def test_windows_gui_mock_flow(self):
        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk()
            root.withdraw()
            try:
                app = D0App(root, data_dir=Path(temp), model_call=mock_comparison)
                self.assertFalse(app.azure_approved)
                app.run_mock()
                self.assertEqual(app.transcript.get("1.0", "end").strip(),
                                 self.adapter.manifest["text"])
                self.assertEqual(app.store.attempts(app.session_id), [])
                app.show_transcript()
                self.assertTrue(any(isinstance(w, tk.Toplevel) for w in root.winfo_children()))
                app.start_evaluation()
                deadline = time.monotonic() + 5
                while app.busy and time.monotonic() < deadline:
                    root.update()
                    time.sleep(.01)
                self.assertFalse(app.busy)
                self.assertIn("集合時間に食い違いがある可能性", app.result.get("1.0", "end"))
            finally:
                root.destroy()

    def test_windows_gui_azure_wiring_with_fake_adapter_only(self):
        class FakeAzure:
            def __init__(self):
                self.calls = 0
                self.remaining = 3
                self.used = 3
                self.limit = 6

            def recognize_wav(self, wav_path, *, approved=False):
                self.calls += 1
                if not approved:
                    raise AssertionError("approval gate was omitted")
                _, duration, digest = inspect_wav(wav_path)
                return Recognition("集合は9時半です。", "azure", digest, duration, "fake")

        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk()
            root.withdraw()
            try:
                fake = FakeAzure()
                app = D0App(root, data_dir=Path(temp), model_call=mock_comparison,
                            azure_adapter=fake, azure_approved=True)
                self.assertEqual(app.azure_button.instate(["!disabled"]), True)
                self.assertIn("累計 3/6", app.budget_text.get())
                app.run_azure()
                self.assertIn("通信中", app.state_text.get())
                self.assertEqual(app.transcript.get("1.0", "end").strip(), "")
                deadline = time.monotonic() + 5
                while app.busy and time.monotonic() < deadline:
                    root.update()
                    time.sleep(.01)
                self.assertFalse(app.busy)
                self.assertEqual(fake.calls, 1)
                self.assertEqual(app.store.transcript(app.session_id)[0]["source_kind"], "azure")
                self.assertEqual(app.transcript.get("1.0", "end").strip(), "集合は9時半です。")
                self.assertIn("今回のAzure実通信に成功", app.state_text.get())
            finally:
                root.destroy()

    def test_windows_gui_failure_and_saved_fallback(self):
        class FailingAzure:
            remaining = 3
            used = 3
            limit = 6
            calls = 0

            def recognize_wav(self, wav_path, *, approved=False):
                self.calls += 1
                raise RuntimeError("fake Azure failure")

        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk()
            root.withdraw()
            try:
                saved = self.adapter.recognize_wav(self.wav)
                saved = Recognition(saved.text, "azure", saved.wav_sha256, saved.duration_seconds)
                fake = FailingAzure()
                app = D0App(root, data_dir=Path(temp), model_call=mock_comparison,
                            azure_adapter=fake, azure_approved=True, saved_recognition=saved)
                app.show_saved_result()
                self.assertIn("保存済み", app.state_text.get())
                app.run_azure()
                self.assertEqual(app.transcript.get("1.0", "end").strip(), "")
                deadline = time.monotonic() + 5
                while app.busy and time.monotonic() < deadline:
                    root.update()
                    time.sleep(.01)
                self.assertIn("今回のAzure実通信は失敗", app.state_text.get())
                self.assertEqual(fake.calls, 1)
                self.assertIsNone(app.session_id)
                app.show_saved_result()
                self.assertEqual(app.transcript.get("1.0", "end").strip(), saved.text)
                self.assertIn("保存済み", app.state_text.get())
            finally:
                root.destroy()


if __name__ == "__main__":
    unittest.main()
