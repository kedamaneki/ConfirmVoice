"""Optional single-source microphone capture for Azure and local WAV storage.

The proven SDK microphone path remains the default when audio storage is off.
When storage is selected, PortAudio captures PCM once and sends those exact
bytes through the Speech SDK push stream. No audio file is written here.
"""
import queue
import threading

from .d0_mic import AzureMicrophoneSession, MicRecognitionError, MicTranscript


SAMPLE_RATE = 16000
BYTES_PER_SECOND = SAMPLE_RATE * 2


class BufferedAzureMicrophoneSession:
    def __init__(self, key, region, *, max_seconds=300, sdk=None, sounddevice=None):
        self.key, self.region, self.max_seconds = key, region, max_seconds
        self.sdk, self.sounddevice = sdk, sounddevice
        self._lock = threading.Lock()
        self._stop_lock = threading.Lock()
        self._active = False
        self._chunks = []
        self._utterances = []
        self._result_ids = []
        self._errors = []
        self._sequence = 0
        self._bytes_queued = 0
        self._queue = queue.Queue(maxsize=128)
        self._feed_done = threading.Event()
        self._session_stopped = threading.Event()
        self._stopping = False
        self._capture_closed = False
        self._push_closed = False
        self._stream = self._push = self._recognizer = self._feeder = None

    @property
    def active(self):
        with self._lock:
            return self._active

    def preflight(self):
        if not self.key or self.region != "japaneast":
            raise ValueError("既存Azure Speech設定が不足しています。")
        sd = self.sounddevice
        if sd is None:
            try:
                import sounddevice as sd
            except ImportError as exc:
                raise RuntimeError("音声保存にはsounddeviceが必要です。D1手順を確認してください。") from exc
        device = sd.query_devices(kind="input")
        if not device or device.get("max_input_channels", 0) < 1:
            raise OSError("マイク入力端末がありません。")
        sd.check_input_settings(samplerate=SAMPLE_RATE, channels=1, dtype="int16")
        self.sounddevice = sd

    def start(self, *, approved=False):
        if not approved:
            raise PermissionError("明示的な録音開始が必要です。")
        self.preflight()
        sdk = self.sdk
        if sdk is None:
            import azure.cognitiveservices.speech as sdk
        self.sdk = sdk
        config = sdk.SpeechConfig(subscription=self.key, region=self.region)
        config.speech_recognition_language = "ja-JP"
        fmt = sdk.audio.AudioStreamFormat(samples_per_second=SAMPLE_RATE,
                                          bits_per_sample=16, channels=1)
        self._push = sdk.audio.PushAudioInputStream(stream_format=fmt)
        audio = sdk.audio.AudioConfig(stream=self._push)
        recognizer = sdk.SpeechRecognizer(speech_config=config, audio_config=audio)
        self._recognizer = recognizer

        def recognized(event):
            result = event.result
            if result.reason == sdk.ResultReason.RecognizedSpeech and result.text.strip():
                with self._lock:
                    self._sequence += 1
                    self._utterances.append((self._sequence, result.text.strip()))
                    self._result_ids.append((self._sequence, getattr(result, "result_id", "") or ""))

        def canceled(event):
            details = event.cancellation_details
            if details.reason == sdk.CancellationReason.Error:
                with self._lock:
                    self._errors.append(str(details.code))
            self._session_stopped.set()
            self._feed_done.set()

        def session_stopped(event):
            with self._lock:
                if not self._stopping:
                    self._errors.append("UnexpectedSessionStop")
            self._session_stopped.set()
            if not self._stopping:
                self._feed_done.set()

        recognizer.recognized.connect(recognized)
        recognizer.canceled.connect(canceled)
        recognizer.session_stopped.connect(session_stopped)

        def callback(indata, frames, time_info, status):
            if self._feed_done.is_set():
                raise self.sounddevice.CallbackStop
            if status:
                with self._lock:
                    self._errors.append("AudioInputOverflow")
            chunk = bytes(indata)
            limit = int(self.max_seconds * BYTES_PER_SECOND)
            with self._lock:
                remaining = max(0, limit - self._bytes_queued)
                chunk = chunk[:remaining]
                self._bytes_queued += len(chunk)
            if chunk:
                try:
                    self._queue.put_nowait(chunk)
                except queue.Full:
                    with self._lock:
                        self._errors.append("AudioQueueFull")
            if remaining <= len(indata):
                raise self.sounddevice.CallbackStop

        try:
            recognizer.start_continuous_recognition_async().get()
            with self._lock:
                self._active = True
            self._feeder = threading.Thread(target=self._feed, daemon=True)
            self._feeder.start()
            self._stream = self.sounddevice.RawInputStream(
                samplerate=SAMPLE_RATE, channels=1, dtype="int16", blocksize=1600,
                callback=callback)
            self._stream.start()
            with self._lock:
                startup_error = self._errors[0] if self._errors else None
            if startup_error:
                raise MicRecognitionError(startup_error)
        except BaseException:
            self._cleanup_after_start_failure()
            raise

    def _feed(self):
        while not self._feed_done.is_set() or not self._queue.empty():
            try:
                chunk = self._queue.get(timeout=.1)
            except queue.Empty:
                continue
            try:
                self._push.write(chunk)
                self._chunks.append(chunk)
            except Exception:
                with self._lock:
                    self._errors.append("AudioPushFailed")
                self._feed_done.set()
                break

    def stop(self):
        if not self._stop_lock.acquire(blocking=False):
            raise MicRecognitionError("StopInProgress")
        try:
            if not self.active:
                raise RuntimeError("マイク認識は開始していません。")
            with self._lock:
                self._stopping = True
            capture_error = None
            if self._stream is None:
                self._capture_closed = True
            if not self._capture_closed:
                try:
                    self._stream.stop()  # stop capture before waiting for Azure
                except Exception:
                    capture_error = "AudioCaptureStopFailed"
                    try:
                        self._stream.abort()
                    except Exception:
                        pass
                try:
                    self._stream.close()
                    self._capture_closed = True
                except Exception:
                    capture_error = "AudioCaptureCloseFailed"
            self._feed_done.set()
            if self._feeder is not None:
                self._feeder.join(timeout=5)
                if self._feeder.is_alive():
                    capture_error = "AudioFeedStopTimeout"
            if not self._push_closed:
                try:
                    self._push.close()
                    self._push_closed = True
                except Exception:
                    capture_error = "AudioPushCloseFailed"
            try:
                self._recognizer.stop_continuous_recognition_async().get()
            except Exception as exc:
                raise MicRecognitionError("StopUnconfirmed") from exc
            self._session_stopped.wait(timeout=2)
            with self._lock:
                ordered = sorted(self._utterances)
                ids = sorted(self._result_ids)
                errors = tuple(self._errors)
                self._active = not self._capture_closed
            if not self.active:
                self._disconnect()
            if capture_error:
                raise MicRecognitionError(capture_error)
            if errors:
                raise MicRecognitionError(errors[0])
            if not ordered:
                raise MicRecognitionError("NoMatch")
            pcm = b"".join(self._chunks)
            return MicTranscript(tuple(text for _, text in ordered),
                                 tuple(value for _, value in ids),
                                 round(len(pcm) / BYTES_PER_SECOND, 2), pcm)
        finally:
            self._stop_lock.release()

    def _disconnect(self):
        self._recognizer.recognized.disconnect_all()
        self._recognizer.canceled.disconnect_all()
        self._recognizer.session_stopped.disconnect_all()

    def _cleanup_after_start_failure(self):
        if self._stream is not None:
            try:
                self._stream.stop(); self._stream.close()
            except Exception:
                pass
        self._feed_done.set()
        if self._feeder is not None:
            self._feeder.join(timeout=5)
        if self._push is not None:
            try:
                self._push.close()
                self._push_closed = True
            except Exception:
                pass
        stopped = self._recognizer is None
        if self._recognizer is not None:
            try:
                self._recognizer.stop_continuous_recognition_async().get()
                stopped = True
                self._disconnect()
            except Exception:
                pass
        with self._lock:
            self._active = not stopped


class D1MicrophoneRouter:
    """Use the existing direct SDK route unless the user opts to save audio."""
    def __init__(self, key, region, *, buffered_factory=BufferedAzureMicrophoneSession,
                 direct_factory=AzureMicrophoneSession):
        self.key, self.region = key, region
        self.buffered_factory, self.direct_factory = buffered_factory, direct_factory
        self.save_audio = False
        self.max_seconds = 300
        self.session = None

    @property
    def active(self):
        return bool(self.session and self.session.active)

    def preflight(self, *, save_audio=False, max_seconds=300):
        if self.active:
            raise RuntimeError("マイク認識は既に開始しています。")
        self.save_audio, self.max_seconds = save_audio, max_seconds
        if save_audio:
            candidate = self.buffered_factory(self.key, self.region, max_seconds=max_seconds)
            candidate.preflight()
            self.session = candidate
        else:
            self.session = self.direct_factory(self.key, self.region, max_seconds=max_seconds)

    def start(self, *, approved=False):
        if self.session is None:
            self.preflight()
        self.session.start(approved=approved)

    def stop(self):
        if self.session is None:
            raise RuntimeError("マイク認識は開始していません。")
        try:
            return self.session.stop()
        finally:
            if not self.session.active:
                self.session = None
