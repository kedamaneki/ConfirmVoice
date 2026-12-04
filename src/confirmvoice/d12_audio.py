"""Non-destructive, source-time WAV playback for D1.2."""
from array import array
import threading
import wave
from pathlib import Path


SPEEDS = (0.75, 1.0, 1.25)


def valid_range(start, end, duration):
    if not 0 <= start < end <= duration:
        raise ValueError("開始位置は終了位置より前にし、音声の長さ以内にしてください。")
    return start, end


class SegmentPlayback:
    """A single output stream; the callback advances in original audio frames."""

    def __init__(self, device_module=None):
        self.device_module = device_module
        self._lock = threading.RLock()
        self._samples = array("h")
        self._rate = 16000
        self._position = 0.0
        self._start = 0.0
        self._end = 0.0
        self._speed = 1.0
        self._loop = False
        self._state = "stopped"
        self._error = None
        self._generation = 0
        self._thread = None
        self._stop_event = None

    @property
    def duration(self):
        with self._lock:
            return len(self._samples) / self._rate

    def load(self, path):
        self.stop()
        with wave.open(str(Path(path).resolve(strict=True)), "rb") as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (1, 2, 16000, "NONE"):
                raise ValueError("16 kHz・16 bit・モノラルPCM WAVが必要です。")
            samples = array("h")
            samples.frombytes(wav.readframes(wav.getnframes()))
        if not samples:
            raise ValueError("音声が空です。")
        with self._lock:
            self._samples = samples
            self._rate = 16000
            self._position = self._start = 0.0
            self._end = len(samples) / self._rate
            self._speed = 1.0
            self._loop = False
            self._error = None

    def snapshot(self):
        with self._lock:
            return {"state": self._state, "position": self._position / self._rate,
                    "duration": len(self._samples) / self._rate,
                    "start": self._start, "end": self._end,
                    "loop": self._loop, "speed": self._speed, "error": self._error}

    def seek(self, seconds):
        with self._lock:
            duration = len(self._samples) / self._rate
            if not 0 <= seconds <= duration:
                raise ValueError("再生位置が音声の範囲外です。")
            self._position = float(seconds) * self._rate
            if self._state == "playing" and not self._start <= seconds < self._end:
                self._state = "paused"

    def set_range(self, start, end):
        with self._lock:
            valid_range(start, end, len(self._samples) / self._rate)
            self._start, self._end = float(start), float(end)
            if self._state == "playing" and not start * self._rate <= self._position < end * self._rate:
                self._position = float(start) * self._rate

    def set_loop(self, enabled):
        with self._lock:
            self._loop = bool(enabled)

    def set_speed(self, speed):
        if speed not in SPEEDS:
            raise ValueError("再生速度は0.75、1.00、1.25倍から選んでください。")
        with self._lock:
            self._speed = speed

    def play(self, start=None, end=None, *, loop=None, speed=None):
        with self._lock:
            duration = len(self._samples) / self._rate
            if not duration:
                raise ValueError("再生する音声がありません。")
            start = self._start if start is None else start
            end = self._end if end is None else end
            valid_range(start, end, duration)
            if speed is not None:
                self.set_speed(speed)
            if loop is not None:
                self._loop = bool(loop)
            self._start, self._end = float(start), float(end)
            if not start * self._rate <= self._position < end * self._rate:
                self._position = float(start) * self._rate
            self._state = "playing"
            self._error = None
            if self._thread is not None and self._thread.is_alive() and not self._stop_event.is_set():
                return
            previous = self._thread
            self._generation += 1
            generation = self._generation
            stop_event = threading.Event()
            self._stop_event = stop_event
            self._thread = threading.Thread(target=self._run, args=(generation, stop_event, previous), daemon=True)
            self._thread.start()

    def pause(self):
        with self._lock:
            if self._state == "playing":
                self._state = "paused"

    def resume(self):
        with self._lock:
            if self._state == "paused":
                self._state = "playing"

    def stop(self):
        with self._lock:
            self._state = "stopped"
            if self._stop_event is not None:
                self._stop_event.set()

    def clear(self):
        self.stop()
        with self._lock:
            self._samples = array("h")
            self._position = self._start = self._end = 0.0
            self._error = None

    def _run(self, generation, stop_event, previous):
        try:
            if previous is not None and previous.is_alive() and previous is not threading.current_thread():
                previous.join(timeout=2)
            if stop_event.is_set():
                return
            device = self.device_module
            if device is None:
                import sounddevice as device

            def callback(outdata, frames, _time, _status):
                chunk = array("h")
                finished = False
                with self._lock:
                    for _ in range(frames):
                        if stop_event.is_set() or generation != self._generation:
                            chunk.append(0)
                            continue
                        if self._state != "playing":
                            chunk.append(0)
                            continue
                        if self._position >= round(self._end * self._rate, 8):
                            if self._loop:
                                self._position = self._start * self._rate
                            else:
                                self._position = self._end * self._rate
                                self._state = "stopped"
                                finished = True
                                chunk.append(0)
                                continue
                        pos = round(self._position, 8)
                        index = min(int(pos), len(self._samples) - 1)
                        next_index = min(index + 1, len(self._samples) - 1)
                        fraction = pos - index
                        value = round(self._samples[index] * (1 - fraction) + self._samples[next_index] * fraction)
                        chunk.append(value)
                        self._position += self._speed
                    outdata[:] = chunk.tobytes()
                if finished:
                    stop_event.set()

            with device.RawOutputStream(samplerate=self._rate, channels=1, dtype="int16",
                                        blocksize=512, callback=callback):
                while not stop_event.wait(0.05):
                    pass
        except Exception as exc:
            with self._lock:
                if generation == self._generation:
                    self._error = f"{type(exc).__name__}: {exc}"
        finally:
            with self._lock:
                if generation == self._generation:
                    self._state = "stopped"
