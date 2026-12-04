"""Short, explicit microphone sessions for the D0 exhibition.

The caller must grant microphone-specific approval. WAV approval is unrelated.
No audio samples or credentials are persisted here.
"""
import threading
import time
from dataclasses import dataclass


MAX_MIC_SECONDS = 15


@dataclass(frozen=True)
class MicTranscript:
    utterances: tuple[str, ...]
    result_ids: tuple[str, ...]
    duration_seconds: float
    audio_pcm: bytes | None = None

    @property
    def text(self):
        return "".join(self.utterances)


class MicRecognitionError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(f"マイク認識失敗: {code}")


class AzureMicrophoneSession:
    """One continuous recognition session with final-result collection only."""

    def __init__(self, key, region, *, sdk=None, max_seconds=MAX_MIC_SECONDS):
        self._key = key
        self._region = region
        self._sdk = sdk
        self.max_seconds = max_seconds
        self._recognizer = None
        self._lock = threading.Lock()
        self._utterances = []
        self._result_ids = []
        self._errors = []
        self._started_at = None

    @property
    def active(self):
        with self._lock:
            return self._recognizer is not None

    def start(self, *, approved=False):
        # This gate runs before loading the SDK or opening the microphone.
        if not approved:
            raise PermissionError("Azureマイク実通信は未承認です。音声を送信していません。")
        if not self._key or self._region != "japaneast":
            raise ValueError("Azureマイク設定が不足、またはリージョンが不一致です。")
        with self._lock:
            if self._recognizer is not None:
                raise RuntimeError("マイク認識は既に開始しています。")
            sdk = self._sdk
            if sdk is None:
                import azure.cognitiveservices.speech as sdk
            config = sdk.SpeechConfig(subscription=self._key, region=self._region)
            config.speech_recognition_language = "ja-JP"
            audio = sdk.audio.AudioConfig(use_default_microphone=True)
            recognizer = sdk.SpeechRecognizer(speech_config=config, audio_config=audio)
            self._utterances = []
            self._result_ids = []
            self._errors = []
            self._recognizer = recognizer

        def recognized(event):
            result = event.result
            if result.reason == sdk.ResultReason.RecognizedSpeech and result.text.strip():
                with self._lock:
                    if self._recognizer is recognizer:
                        self._utterances.append(result.text.strip())
                        self._result_ids.append(getattr(result, "result_id", "") or "")

        def canceled(event):
            details = event.cancellation_details
            if details.reason == sdk.CancellationReason.Error:
                with self._lock:
                    if self._recognizer is recognizer:
                        self._errors.append(str(details.code))

        recognizer.recognized.connect(recognized)
        recognizer.canceled.connect(canceled)
        try:
            recognizer.start_continuous_recognition_async().get()
            self._started_at = time.monotonic()
        except BaseException:
            # Start may fail after opening the device; always request a stop.
            self._finish_recognizer(recognizer)
            raise

    def stop(self):
        with self._lock:
            recognizer = self._recognizer
        if recognizer is None:
            raise RuntimeError("マイク認識は開始していません。")
        clean_stop = self._stop_sdk(recognizer)
        self._disconnect(recognizer)
        with self._lock:
            utterances = tuple(self._utterances)
            result_ids = tuple(self._result_ids)
            errors = tuple(self._errors)
            started_at = self._started_at
            self._recognizer = None
            self._started_at = None
        if not clean_stop:
            raise MicRecognitionError("StopFailed")
        if errors:
            raise MicRecognitionError(errors[0])
        if not utterances:
            raise MicRecognitionError("NoMatch")
        return MicTranscript(utterances, result_ids,
                             round(min(self.max_seconds, time.monotonic() - started_at), 2))

    def abort(self):
        """Stop a session during app shutdown, even if no text was recognized."""
        with self._lock:
            recognizer = self._recognizer
        if recognizer is not None:
            self._finish_recognizer(recognizer)

    def _finish_recognizer(self, recognizer):
        self._stop_sdk(recognizer)
        self._disconnect(recognizer)
        with self._lock:
            if self._recognizer is recognizer:
                self._recognizer = None
                self._started_at = None

    @staticmethod
    def _stop_sdk(recognizer):
        try:
            recognizer.stop_continuous_recognition_async().get()
            return True
        except Exception:
            try:
                recognizer.stop_continuous_recognition()
                return False
            except Exception as exc:
                # Keep the recognizer and callbacks for an explicit retry.
                raise MicRecognitionError("StopUnconfirmed") from exc

    @staticmethod
    def _disconnect(recognizer):
        # Installed Speech SDK 1.53.1 exposes disconnect_all, not disconnect.
        recognizer.recognized.disconnect_all()
        recognizer.canceled.disconnect_all()
