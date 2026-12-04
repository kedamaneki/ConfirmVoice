"""D0 WAV input and Speech SDK boundary. The demo UI uses only MockSpeechAdapter."""
import hashlib
import json
import threading
import wave
from dataclasses import dataclass
from pathlib import Path


MAX_SECONDS = 30


@dataclass(frozen=True)
class Recognition:
    text: str
    source_kind: str
    wav_sha256: str
    duration_seconds: float
    sdk_result_id: str | None = None


def inspect_wav(wav_path, *, max_seconds=MAX_SECONDS):
    path = Path(wav_path).resolve(strict=True)
    if path.suffix.lower() != ".wav":
        raise ValueError("WAVファイルを選択してください")
    try:
        with wave.open(str(path), "rb") as audio:
            channels, width, rate = audio.getnchannels(), audio.getsampwidth(), audio.getframerate()
            duration = audio.getnframes() / rate
            if audio.getcomptype() != "NONE" or channels != 1 or width != 2 or rate != 16000:
                raise ValueError("16 kHz・16 bit・モノラルPCM WAVが必要です")
            if not 0 < duration <= max_seconds:
                raise ValueError(f"音声は{max_seconds}秒以内にしてください")
    except (EOFError, wave.Error) as exc:
        raise ValueError("WAVファイルを読み取れません") from exc
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return path, round(duration, 3), digest


class MockSpeechAdapter:
    """Only the bundled fictional WAV maps to the fixed demonstration transcript."""

    def __init__(self, manifest_path):
        self.manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))

    def recognize_wav(self, wav_path):
        _, duration, digest = inspect_wav(wav_path)
        if digest != self.manifest["sha256"]:
            raise ValueError("模擬認識は付属の架空WAV専用です。別のWAVを認識したようには表示しません")
        return Recognition(self.manifest["text"], "fixed", digest, duration)


class AzureSpeechAdapter:
    """Azure SDK adapter; the bounded D0 runner supplies the approval gate."""

    def __init__(self, subscription_key, region, sdk=None):
        self.subscription_key = subscription_key
        self.region = region
        self.sdk = sdk

    def recognize_wav(self, wav_path, *, approved=False):
        if not approved:
            raise PermissionError("Azure実接続には所有者の明示承認が必要です")
        if not self.subscription_key or not self.region:
            raise ValueError("Azure Speechのキーとリージョンが必要です")
        path, duration, digest = inspect_wav(wav_path)
        sdk = self.sdk
        if sdk is None:
            import azure.cognitiveservices.speech as sdk  # optional, never loaded by mock UI
        config = sdk.SpeechConfig(subscription=self.subscription_key, region=self.region)
        config.speech_recognition_language = "ja-JP"
        audio = sdk.audio.AudioConfig(filename=str(path))
        recognizer = sdk.SpeechRecognizer(speech_config=config, audio_config=audio)
        result = recognizer.recognize_once_async().get()
        if result.reason == sdk.ResultReason.RecognizedSpeech and result.text.strip():
            return Recognition(result.text.strip(), "azure", digest, duration,
                               getattr(result, "result_id", None))
        if result.reason == sdk.ResultReason.NoMatch:
            raise AzureRecognitionError("NoMatch")
        if result.reason == sdk.ResultReason.Canceled:
            details = sdk.CancellationDetails(result)
            # SDK error_details can contain sensitive connection information.
            # Persist and display only the SDK cancellation code enum.
            raise AzureRecognitionError(str(details.code))
        raise AzureRecognitionError("UnexpectedResult")

    def recognize_wav_continuous(self, wav_path, *, approved=False, max_seconds=MAX_SECONDS):
        """Collect every utterance in the short WAV until the file session ends."""
        if not approved:
            raise PermissionError("Azure実接続には所有者の承認が必要です")
        if not self.subscription_key or not self.region:
            raise ValueError("Azure Speechのキーとリージョンが必要です")
        path, duration, digest = inspect_wav(wav_path, max_seconds=max_seconds)
        sdk = self.sdk
        if sdk is None:
            import azure.cognitiveservices.speech as sdk
        config = sdk.SpeechConfig(subscription=self.subscription_key, region=self.region)
        config.speech_recognition_language = "ja-JP"
        audio = sdk.audio.AudioConfig(filename=str(path))
        recognizer = sdk.SpeechRecognizer(speech_config=config, audio_config=audio)
        done = threading.Event()
        utterances = []
        result_ids = []
        errors = []

        def recognized(event):
            result = event.result
            if result.reason == sdk.ResultReason.RecognizedSpeech and result.text.strip():
                utterances.append(result.text.strip())
                result_ids.append(getattr(result, "result_id", ""))

        def canceled(event):
            details = event.cancellation_details
            if details.reason == sdk.CancellationReason.Error:
                errors.append(str(details.code))
            done.set()

        recognizer.recognized.connect(recognized)
        recognizer.session_stopped.connect(lambda event: done.set())
        recognizer.canceled.connect(canceled)
        started = False
        try:
            recognizer.start_continuous_recognition_async().get()
            started = True
            if not done.wait(timeout=max(30, duration + 15)):
                raise AzureRecognitionError("SessionTimeout")
        finally:
            if started:
                recognizer.stop_continuous_recognition_async().get()
        if errors:
            raise AzureRecognitionError(errors[0])
        if not utterances:
            raise AzureRecognitionError("NoMatch")
        return Recognition("".join(utterances), "azure", digest, duration,
                           ",".join(x for x in result_ids if x) or None)


class AzureRecognitionError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(f"Azure認識失敗: {code}")
