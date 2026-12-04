"""Microphone D0 tests use a fake Speech SDK; no audio is sent to Azure."""
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from confirmvoice import d0_live
from confirmvoice.d0_gui import ASSETS, D0App
from confirmvoice.d0_live import MIC_AZURE_APPROVED
from confirmvoice.d0_mic import AzureMicrophoneSession, MicTranscript
from confirmvoice.d0_speech import MockSpeechAdapter
from confirmvoice.store import SessionStore


class Signal:
    def __init__(self):
        self.callbacks = []
        self.disconnected = False

    def connect(self, callback):
        self.callbacks.append(callback)

    def disconnect_all(self):
        self.callbacks.clear()
        self.disconnected = True

    def fire(self, event):
        for callback in tuple(self.callbacks):
            callback(event)


class FakeSdk:
    def __init__(self, *, start_error=False, stop_error=False):
        self.ResultReason = SimpleNamespace(RecognizedSpeech=1)
        self.CancellationReason = SimpleNamespace(Error=2)
        self.start_error = start_error
        self.stop_error = stop_error
        self.start_count = 0
        self.stop_count = 0
        self.audio_options = []
        self.recognizer = None
        outer = self

        class AudioConfig:
            def __init__(self, **kwargs):
                outer.audio_options.append(kwargs)

        class Recognizer:
            def __init__(self, speech_config, audio_config):
                assert speech_config.speech_recognition_language == "ja-JP"
                self.recognized = Signal()
                self.canceled = Signal()
                outer.recognizer = self

            def start_continuous_recognition_async(self):
                outer.start_count += 1
                def get():
                    if outer.start_error:
                        raise RuntimeError("fake start failure")
                return SimpleNamespace(get=get)

            def stop_continuous_recognition_async(self):
                outer.stop_count += 1
                def get():
                    if outer.stop_error:
                        raise RuntimeError("fake stop failure")
                return SimpleNamespace(get=get)

            def stop_continuous_recognition(self):
                outer.stop_count += 1

        self.SpeechConfig = lambda **kwargs: SimpleNamespace(speech_recognition_language=None)
        self.audio = SimpleNamespace(AudioConfig=AudioConfig)
        self.SpeechRecognizer = Recognizer

    def final(self, text, result_id="fake-id"):
        self.recognizer.recognized.fire(SimpleNamespace(
            result=SimpleNamespace(reason=1, text=text, result_id=result_id)))


def spin(root, condition, seconds=3):
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        root.update()
        time.sleep(.01)
    if not condition():
        raise AssertionError("GUI worker did not finish")


class MicrophoneTests(unittest.TestCase):
    def test_01_start_uses_default_mic_and_japanese(self):
        sdk = FakeSdk()
        session = AzureMicrophoneSession("fake-key", "japaneast", sdk=sdk)
        session.start(approved=True)
        self.assertTrue(session.active)
        self.assertEqual(sdk.start_count, 1)
        self.assertEqual(sdk.audio_options, [{"use_default_microphone": True}])
        sdk.final("集合は9時半です。")
        session.stop()

    def test_02_start_failure_stops_and_disconnects(self):
        sdk = FakeSdk(start_error=True)
        session = AzureMicrophoneSession("fake-key", "japaneast", sdk=sdk)
        with self.assertRaises(RuntimeError):
            session.start(approved=True)
        self.assertFalse(session.active)
        self.assertEqual(sdk.stop_count, 1)
        self.assertTrue(sdk.recognizer.recognized.disconnected)

    def test_03_double_start_is_rejected(self):
        sdk = FakeSdk()
        session = AzureMicrophoneSession("fake-key", "japaneast", sdk=sdk)
        session.start(approved=True)
        with self.assertRaises(RuntimeError):
            session.start(approved=True)
        self.assertEqual(sdk.start_count, 1)
        session.abort()

    def test_04_stop_returns_only_final_text(self):
        sdk = FakeSdk()
        session = AzureMicrophoneSession("fake-key", "japaneast", sdk=sdk)
        session.start(approved=True)
        sdk.final("集合は9時です。", "id-1")
        result = session.stop()
        self.assertEqual(result.text, "集合は9時です。")
        self.assertEqual(result.result_ids, ("id-1",))
        self.assertFalse(session.active)
        self.assertEqual(sdk.stop_count, 1)

    def test_05_stop_failure_releases_device_and_callbacks(self):
        sdk = FakeSdk(stop_error=True)
        session = AzureMicrophoneSession("fake-key", "japaneast", sdk=sdk)
        session.start(approved=True)
        with self.assertRaises(RuntimeError):
            session.stop()
        self.assertFalse(session.active)
        self.assertTrue(sdk.recognizer.recognized.disconnected)
        self.assertTrue(sdk.recognizer.canceled.disconnected)

    def test_06_final_utterances_preserve_order_in_sqlite(self):
        sdk = FakeSdk()
        session = AzureMicrophoneSession("fake-key", "japaneast", sdk=sdk)
        session.start(approved=True)
        sdk.final("集合は9時です。", "id-1")
        sdk.final("訂正します。9時半にしてください。", "id-2")
        result = session.stop()
        with tempfile.TemporaryDirectory() as temp:
            store = SessionStore(Path(temp) / "d0.sqlite3")
            sid = store.create_microphone_session(result.utterances, result.result_ids)
            rows = store.transcript(sid)
            self.assertEqual([r["recognized_text"] for r in rows], list(result.utterances))
            self.assertEqual([r["sdk_result_id"] for r in rows], ["id-1", "id-2"])
            self.assertEqual(store.session(sid)["source_type"], "mic")

    def test_07_time_limit_requests_stop_and_updates_buttons(self):
        class FakeMic:
            start_count = 0
            stop_count = 0
            def start(self, *, approved):
                self.start_count += 1
            def stop(self):
                self.stop_count += 1
                return MicTranscript(("9時半です。",), ("id",), 15.0)

        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk(); root.withdraw()
            try:
                mic = FakeMic()
                app = D0App(root, data_dir=Path(temp), mic_adapter=mic, mic_approved=True)
                app.run_mic_start()
                spin(root, lambda: app.mic_state == "recording")
                self.assertTrue(app.mic_stop_button.instate(["!disabled"]))
                self.assertTrue(app.mic_start_button.instate(["disabled"]))
                app._mic_timeout()
                spin(root, lambda: app.mic_state == "idle")
                self.assertEqual(mic.stop_count, 1)
                self.assertIn("認識成功", app.mic_status.get())
            finally:
                root.destroy()

    def test_08_window_close_stops_microphone(self):
        class FakeMic:
            stop_count = 0
            def start(self, *, approved):
                pass
            def stop(self):
                self.stop_count += 1
                return MicTranscript(("確定文",), ("id",), 1.0)

        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk(); root.withdraw()
            mic = FakeMic()
            app = D0App(root, data_dir=Path(temp), mic_adapter=mic, mic_approved=True)
            app.run_mic_start()
            spin(root, lambda: app.mic_state == "recording")
            app.on_close()
            spin(root, lambda: app.mic_state == "idle")
            self.assertEqual(mic.stop_count, 1)
            try:
                exists = root.winfo_exists()
            except tk.TclError:
                exists = False
            self.assertFalse(exists)

    def test_09_unapproved_rejects_before_sdk_or_gui_worker(self):
        self.assertFalse(MIC_AZURE_APPROVED)
        sdk = FakeSdk()
        session = AzureMicrophoneSession("fake-key", "japaneast", sdk=sdk)
        with self.assertRaises(PermissionError):
            session.start()
        self.assertEqual(sdk.start_count, 0)
        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk(); root.withdraw()
            try:
                app = D0App(root, data_dir=Path(temp), mic_adapter=session, mic_approved=False)
                app.run_mic_start()
                self.assertIn("未承認", app.mic_status.get())
                self.assertEqual(sdk.start_count, 0)
            finally:
                root.destroy()

    def test_10_wav_mock_remains_available(self):
        result = MockSpeechAdapter(ASSETS / "d0_correction.json").recognize_wav(
            ASSETS / "d0_correction.wav")
        self.assertIn("9時半", result.text)
        self.assertEqual(result.source_kind, "fixed")

    def test_11_slow_start_keeps_gui_responsive(self):
        gate = threading.Event()
        class SlowMic:
            def start(self, *, approved):
                gate.wait(2)
            def stop(self):
                return MicTranscript(("確定文",), ("id",), 1.0)

        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk(); root.withdraw()
            try:
                app = D0App(root, data_dir=Path(temp), mic_adapter=SlowMic(), mic_approved=True)
                app.run_mic_start()
                root.update()  # must return while the fake SDK is waiting
                self.assertEqual(app.mic_state, "starting")
                self.assertTrue(app.mic_start_button.instate(["disabled"]))
                self.assertTrue(app.mic_stop_button.instate(["disabled"]))
                gate.set()
                spin(root, lambda: app.mic_state == "recording")
                app.run_mic_stop()
                spin(root, lambda: app.mic_state == "idle")
            finally:
                gate.set()
                root.destroy()

    def test_12_unconfirmed_stop_remains_retryable(self):
        class RetryStopMic:
            active = False
            stops = 0
            def start(self, *, approved):
                self.active = True
            def stop(self):
                self.stops += 1
                if self.stops == 1:
                    raise RuntimeError("fake unconfirmed stop")
                self.active = False
                return MicTranscript(("確定文",), ("id",), 1.0)

        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk(); root.withdraw()
            try:
                mic = RetryStopMic()
                app = D0App(root, data_dir=Path(temp), mic_adapter=mic, mic_approved=True)
                app.run_mic_start()
                spin(root, lambda: app.mic_state == "recording")
                app.run_mic_stop()
                spin(root, lambda: "停止未確認" in app.mic_status.get())
                self.assertTrue(app.mic_stop_button.instate(["!disabled"]))
                self.assertEqual(app.transcript.get("1.0", "end").strip(), "")
                app.run_mic_stop()
                spin(root, lambda: app.mic_state == "idle")
                self.assertEqual(mic.stops, 2)
            finally:
                root.destroy()

    def test_13_manual_stop_cancels_old_time_limit(self):
        class FakeMic:
            def start(self, *, approved):
                pass
            def stop(self):
                return MicTranscript(("確定文",), ("id",), 1.0)

        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk(); root.withdraw()
            try:
                app = D0App(root, data_dir=Path(temp), mic_adapter=FakeMic(), mic_approved=True)
                app.run_mic_start()
                spin(root, lambda: app.mic_state == "recording")
                first_timer = app.mic_timer_id
                self.assertIsNotNone(first_timer)
                app.run_mic_stop()
                spin(root, lambda: app.mic_state == "idle")
                self.assertIsNone(app.mic_timer_id)
                self.assertNotIn(first_timer, root.tk.call("after", "info"))
                app.run_mic_start()
                spin(root, lambda: app.mic_state == "recording")
                self.assertIsNotNone(app.mic_timer_id)
                self.assertNotEqual(first_timer, app.mic_timer_id)
                app.run_mic_stop()
                spin(root, lambda: app.mic_state == "idle")
            finally:
                root.destroy()

    def test_14_missing_microphone_shows_failure_without_crash(self):
        class MissingMic:
            active = False
            def start(self, *, approved):
                raise OSError("fake device unavailable")

        with tempfile.TemporaryDirectory() as temp:
            root = tk.Tk(); root.withdraw()
            try:
                app = D0App(root, data_dir=Path(temp), mic_adapter=MissingMic(), mic_approved=True)
                app.run_mic_start()
                spin(root, lambda: app.mic_state == "idle")
                self.assertIn("マイク利用不可", app.mic_status.get())
                self.assertTrue(app.mic_start_button.instate(["!disabled"]))
                self.assertTrue(root.winfo_exists())
            finally:
                root.destroy()

    def test_15_missing_shared_wav_ledger_blocks_restored_copy(self):
        class FakeWav:
            calls = 0
            def recognize_wav_continuous(self, path, *, approved):
                self.calls += 1

        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            fake = FakeWav()
            adapter = d0_live.BudgetedAzureAdapter("fake-key", "japaneast")
            adapter.inner = fake
            with patch.object(d0_live, "DATA", folder), patch.object(d0_live, "LEDGER", folder / "missing.json"):
                with self.assertRaises(ValueError):
                    adapter.recognize_wav(ASSETS / "d0_correction.wav", approved=True)
                self.assertEqual(fake.calls, 0)
                self.assertFalse((folder / "missing.json").exists())


if __name__ == "__main__":
    unittest.main()
