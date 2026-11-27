from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from telemetry_monitor.board_recorder import output_path, stream_url


class BoardRecorderTest(unittest.TestCase):
    def test_stream_url(self):
        self.assertEqual(stream_url("http://x/stream", "all", None), "http://x/stream")
        self.assertEqual(stream_url("http://x/stream", "gyroscope", 10),
                         "http://x/stream?sensor=gyroscope&limit=10")

    def test_output_path_is_timestamped_and_unique(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            first = output_path(folder, "all")
            self.assertRegex(first.name, r"^telemetry-\d{8}_\d{6}-all\.jsonl$")
            first.touch()
            second = output_path(folder, "all")
            self.assertNotEqual(first, second)
            self.assertFalse(second.exists())
            self.assertRegex(second.name, r"-all(-\d+)?\.jsonl$")


if __name__ == "__main__":
    unittest.main()
