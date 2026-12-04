"""Optional Windows output-device smoke check; never contacts Azure."""
import time
from pathlib import Path

from confirmvoice.d12_audio import SegmentPlayback


source = Path(__file__).resolve().parents[1] / "demo-assets" / "d0_correction.wav"
player = SegmentPlayback()
player.load(source)
print(f"source_seconds={player.duration:.3f}")
for speed in (.75, 1.0, 1.25):
    player.seek(.2)
    started = time.monotonic()
    player.play(.2, .8, speed=speed)
    deadline = started + 5
    while player.snapshot()["state"] != "stopped" and time.monotonic() < deadline:
        time.sleep(.01)
    result = player.snapshot()
    print(f"speed={speed:.2f} elapsed={time.monotonic()-started:.3f} "
          f"position={result['position']:.3f} error={result['error']}")
    if result["error"] or result["state"] != "stopped":
        raise SystemExit(1)
    time.sleep(.1)
player.stop()
