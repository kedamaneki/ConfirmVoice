"""D1 saved-audio microphone route uses fake PortAudio and fake Speech SDK."""
import types
import unittest

from confirmvoice.d0_mic import MicRecognitionError, MicTranscript
from confirmvoice.d1_mic import BufferedAzureMicrophoneSession, D1MicrophoneRouter


class Signal:
    def __init__(self):
        self.callbacks = []
    def connect(self, callback):
        self.callbacks.append(callback)
    def disconnect_all(self):
        self.callbacks.clear()
    def emit(self, event):
        for callback in list(self.callbacks):
            callback(event)


class Future:
    def __init__(self, action=lambda: None):
        self.action = action
    def get(self):
        return self.action()


class FakePush:
    def __init__(self):
        self.chunks = []
        self.closed = False
    def write(self, data):
        self.chunks.append(bytes(data))
    def close(self):
        self.closed = True


class FakeSdk:
    ResultReason = types.SimpleNamespace(RecognizedSpeech="recognized")
    CancellationReason = types.SimpleNamespace(Error="error")

    def __init__(self):
        self.push = FakePush()
        self.stop_count = 0
        self.stop_errors_remaining = 0
        self.recognizer = None
        self.audio = types.SimpleNamespace(
            AudioStreamFormat=lambda **kwargs: kwargs,
            PushAudioInputStream=lambda **kwargs: self.push,
            AudioConfig=lambda **kwargs: kwargs)

    def SpeechConfig(self, **kwargs):
        return types.SimpleNamespace(speech_recognition_language=None)

    def SpeechRecognizer(self, **kwargs):
        sdk = self
        class Recognizer:
            def __init__(self):
                self.recognized = Signal()
                self.canceled = Signal()
                self.session_stopped = Signal()
            def start_continuous_recognition_async(self):
                return Future()
            def stop_continuous_recognition_async(self):
                def finish():
                    sdk.stop_count += 1
                    if sdk.stop_errors_remaining:
                        sdk.stop_errors_remaining -= 1
                        raise RuntimeError("fake SDK stop failure")
                    self.session_stopped.emit(types.SimpleNamespace())
                return Future(finish)
        self.recognizer = Recognizer()
        return self.recognizer

    def final(self, text, result_id):
        result = types.SimpleNamespace(reason="recognized", text=text, result_id=result_id)
        self.recognizer.recognized.emit(types.SimpleNamespace(result=result))


class FakeSoundDevice:
    class CallbackStop(Exception):
        pass
    def __init__(self, *, present=True, pcm=b"\x01\x00" * 1600):
        self.present = present
        self.pcm = pcm
        self.stream = None
    def query_devices(self, *, kind):
        if not self.present:
            raise OSError("no device")
        return {"max_input_channels": 1}
    def check_input_settings(self, **kwargs):
        return None
    def RawInputStream(self, **kwargs):
        outer = self
        class Input:
            stopped = False
            closed = False
            def start(self):
                try:
                    kwargs["callback"](outer.pcm, len(outer.pcm) // 2, None, False)
                except outer.CallbackStop:
                    pass
            def stop(self):
                self.stopped = True
            def close(self):
                self.closed = True
        self.stream = Input()
        return self.stream


class BufferedMicrophoneTests(unittest.TestCase):
    def test_manual_stop_keeps_order_and_same_audio_bytes(self):
        sdk, sd = FakeSdk(), FakeSoundDevice()
        mic = BufferedAzureMicrophoneSession("fake-key", "japaneast", sdk=sdk, sounddevice=sd)
        mic.start(approved=True)
        sdk.final("集合は9時です。", "id-1")
        sdk.final("訂正します。9時半です。", "id-2")
        result = mic.stop()
        self.assertEqual(result.utterances, ("集合は9時です。", "訂正します。9時半です。"))
        self.assertEqual(result.result_ids, ("id-1", "id-2"))
        self.assertEqual(result.audio_pcm, sd.pcm)
        self.assertEqual(b"".join(sdk.push.chunks), sd.pcm)
        self.assertTrue(sd.stream.stopped)
        self.assertTrue(sd.stream.closed)
        self.assertTrue(sdk.push.closed)
        self.assertFalse(mic.active)
        self.assertEqual(sdk.stop_count, 1)

    def test_no_device_fails_before_sdk_start(self):
        sdk, sd = FakeSdk(), FakeSoundDevice(present=False)
        mic = BufferedAzureMicrophoneSession("fake-key", "japaneast", sdk=sdk, sounddevice=sd)
        with self.assertRaises(OSError):
            mic.start(approved=True)
        self.assertIsNone(sdk.recognizer)

    def test_input_is_capped_at_selected_duration(self):
        sdk, sd = FakeSdk(), FakeSoundDevice(pcm=b"\x01\x00" * 32000)
        mic = BufferedAzureMicrophoneSession("fake-key", "japaneast", max_seconds=1,
                                             sdk=sdk, sounddevice=sd)
        mic.start(approved=True)
        sdk.final("一秒", "id")
        result = mic.stop()
        self.assertEqual(len(result.audio_pcm), 32000)
        self.assertEqual(result.duration_seconds, 1.0)

    def test_unexpected_sdk_end_is_error(self):
        sdk, sd = FakeSdk(), FakeSoundDevice()
        mic = BufferedAzureMicrophoneSession("fake-key", "japaneast", sdk=sdk, sounddevice=sd)
        mic.start(approved=True)
        sdk.recognizer.session_stopped.emit(types.SimpleNamespace())
        sdk.final("結果", "id")
        with self.assertRaises(MicRecognitionError):
            mic.stop()

    def test_unconfirmed_sdk_stop_can_be_retried_without_new_capture(self):
        sdk, sd = FakeSdk(), FakeSoundDevice()
        sdk.stop_errors_remaining = 1
        mic = BufferedAzureMicrophoneSession("fake-key", "japaneast", sdk=sdk, sounddevice=sd)
        mic.start(approved=True)
        sdk.final("確定文", "id")
        with self.assertRaises(MicRecognitionError):
            mic.stop()
        self.assertTrue(mic.active)
        self.assertTrue(sd.stream.closed)
        self.assertEqual(mic.stop().text, "確定文")
        self.assertFalse(mic.active)
        self.assertEqual(sdk.stop_count, 2)

    def test_router_keeps_proven_direct_path_when_not_saving(self):
        class Direct:
            active = False
            def __init__(self, key, region, *, max_seconds):
                self.max_seconds = max_seconds
            def start(self, *, approved):
                self.active = True
            def stop(self):
                self.active = False
                return MicTranscript(("直接認識",), ("id",), 2.0)
        router = D1MicrophoneRouter("fake-key", "japaneast", direct_factory=Direct)
        router.preflight(save_audio=False, max_seconds=12)
        router.start(approved=True)
        self.assertTrue(router.active)
        self.assertEqual(router.stop().text, "直接認識")
        self.assertFalse(router.active)


if __name__ == "__main__":
    unittest.main()
