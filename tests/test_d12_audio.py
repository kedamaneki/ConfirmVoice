"""Source-time playback tests without an actual output device or Azure."""
from array import array
import tempfile
import time
import unittest
import wave
from pathlib import Path

from confirmvoice.d12_audio import SegmentPlayback, valid_range


class FakeDevice:
    def __init__(self):
        self.callback = None
        self.closed = False
        self.kwargs = None

    def RawOutputStream(self, **kwargs):
        self.callback = kwargs["callback"]
        self.kwargs = kwargs
        self.closed = False
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.closed = True

    def render(self, frames):
        out = bytearray(frames * 2)
        self.callback(out, frames, None, None)
        samples = array("h")
        samples.frombytes(out)
        return samples.tolist()


class SegmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "test.wav"
        with wave.open(str(self.path), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(array("h", range(16000)).tobytes())
        self.original = self.path.read_bytes()
        self.device = FakeDevice()
        self.player = SegmentPlayback(self.device)
        self.player.load(self.path)
        self.addCleanup(self.player.stop)

    def start(self, start, end, loop=False, speed=1.0):
        self.player.seek(start)
        self.player.play(start, end, loop=loop, speed=speed)
        for _ in range(100):
            if self.device.callback is not None:
                return
            time.sleep(.005)
        self.fail("output stream did not start")

    def test_seek_start_middle_end_and_invalid_positions(self):
        for position in (0, .5, 1.0):
            self.player.seek(position)
            self.assertAlmostEqual(self.player.snapshot()["position"], position)
        with self.assertRaises(ValueError):
            self.player.seek(1.01)

    def test_interval_ends_without_loop_and_source_is_unchanged(self):
        self.start(.5, .50025)
        self.assertEqual(self.device.render(10)[:4], [8000, 8001, 8002, 8003])
        self.assertEqual(self.player.snapshot()["state"], "stopped")
        self.assertAlmostEqual(self.player.snapshot()["position"], .50025)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_zero_to_end_and_short_interval(self):
        self.start(0, 1.0)
        self.assertEqual(self.device.render(2), [0, 1])
        self.player.set_range(0, 1 / 16000)
        self.player.seek(0)
        self.assertEqual(self.device.render(3), [0, 0, 0])

    def test_loop_pause_seek_change_range_and_stop(self):
        self.start(.25, .250125, loop=True)
        self.assertEqual(self.device.render(6), [4000, 4001, 4000, 4001, 4000, 4001])
        self.player.pause()
        self.assertEqual(self.device.render(2), [0, 0])
        self.player.seek(.75)
        self.player.set_range(.75, .750125)
        self.player.play(.75, .750125, loop=False)
        self.assertEqual(self.device.render(4), [12000, 12001, 0, 0])
        self.player.stop()
        self.assertEqual(self.player.snapshot()["state"], "stopped")

    def test_seek_while_playing_and_release_output_on_stop(self):
        self.start(0, 1.0)
        self.device.render(2)
        self.player.seek(.5)
        self.assertEqual(self.device.render(2), [8000, 8001])
        self.player.stop()
        for _ in range(100):
            if self.device.closed:
                break
            time.sleep(.005)
        self.assertTrue(self.device.closed)

    def test_speed_change_during_loop_keeps_original_boundary(self):
        self.start(.5, .50025, loop=True)
        self.assertEqual(self.device.render(2), [8000, 8001])
        self.player.set_speed(1.25)
        self.assertEqual(self.device.render(3), [8002, 8003, 8000])
        self.assertTrue(.5 <= self.player.snapshot()["position"] <= .50025)

    def test_speed_changes_actual_output_sample_advance(self):
        for speed, expected in ((.75, [8000, 8001, 8002, 8002]),
                                (1.0, [8000, 8001, 8002, 8003]),
                                (1.25, [8000, 8001, 8002, 8004])):
            self.player.seek(.5)
            self.player.set_range(.5, .75)
            self.player.set_speed(speed)
            self.player.play(.5, .75)
            self.assertEqual(self.device.render(4), expected)
            self.assertAlmostEqual(self.player.snapshot()["position"], .5 + 4 * speed / 16000)

    def test_invalid_interval_and_speed_rejected(self):
        for start, end in ((0, 0), (.7, .5), (-1, .5), (0, 1.1)):
            with self.assertRaises(ValueError):
                valid_range(start, end, 1)
        with self.assertRaises(ValueError):
            self.player.set_speed(2)

    def test_clear_after_session_removal_resets_visible_position(self):
        self.player.seek(.5)
        self.player.clear()
        self.assertEqual(self.player.snapshot()["position"], 0)
        self.assertEqual(self.player.duration, 0)
        with self.assertRaises(ValueError):
            self.player.play()


if __name__ == "__main__":
    unittest.main()
