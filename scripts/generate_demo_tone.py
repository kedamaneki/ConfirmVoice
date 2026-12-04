"""Generate a deterministic, original tone fixture with no recorded speech."""
import hashlib
import math
import struct
import wave
from pathlib import Path


RATE = 16000
FRAMES = 99840  # 6.24 seconds
DESTINATION = Path(__file__).resolve().parents[1] / "demo-assets" / "d0_correction.wav"


def main():
    with wave.open(str(DESTINATION), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(RATE)
        frames = bytearray()
        for index in range(FRAMES):
            value = round(1800 * math.sin(2 * math.pi * 330 * index / RATE))
            frames.extend(struct.pack("<h", value))
        wav.writeframes(frames)
    print(hashlib.sha256(DESTINATION.read_bytes()).hexdigest())


if __name__ == "__main__":
    main()
