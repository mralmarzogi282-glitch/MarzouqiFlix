import subprocess
import threading
import unittest

from tools.transcode_hls import TranscodeError, _wait_for_process


class FakeProcess:
    def __init__(self):
        self.completed = False
        self.wait_calls = 0
        self.terminated = False
        self.killed = False

    def poll(self):
        return 0 if self.completed else None

    def wait(self, timeout=None):
        self.wait_calls += 1
        if timeout == 0.25 and self.wait_calls == 1:
            raise subprocess.TimeoutExpired('ffmpeg', timeout)
        self.completed = True
        return 0

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True
        self.completed = True


class TranscodeWaitTests(unittest.TestCase):
    def test_poll_timeout_is_normal_while_ffmpeg_is_still_running(self):
        process = FakeProcess()
        self.assertEqual(_wait_for_process(process, threading.Event()), 0)
        self.assertGreaterEqual(process.wait_calls, 3)
        self.assertFalse(process.terminated)

    def test_cancel_terminates_process_and_returns_canceled_error(self):
        process = FakeProcess()
        cancel_event = threading.Event()
        cancel_event.set()
        with self.assertRaisesRegex(TranscodeError, 'canceled'):
            _wait_for_process(process, cancel_event)
        self.assertTrue(process.terminated)
        self.assertFalse(process.killed)


if __name__ == '__main__':
    unittest.main()
