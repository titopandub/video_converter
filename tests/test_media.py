import unittest
from pathlib import Path
from unittest import mock

import media
from tests.support import workspace_temp_dir


class FindExecutableTests(unittest.TestCase):
    def setUp(self):
        self._tmp = workspace_temp_dir()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_prefers_path_lookup(self):
        with mock.patch("shutil.which", return_value="C:/bin/ffmpeg.exe"):
            self.assertEqual(media.find_executable("ffmpeg"), "C:/bin/ffmpeg.exe")

    def test_falls_back_to_local_exe(self):
        local = self.root / "ffmpeg.exe"
        local.write_bytes(b"")

        with mock.patch("shutil.which", return_value=None), mock.patch.object(
            media, "SCRIPT_DIR", self.root
        ):
            self.assertEqual(media.find_executable("ffmpeg"), str(local))

    def test_raises_when_missing(self):
        with mock.patch("shutil.which", return_value=None), mock.patch.object(
            media, "SCRIPT_DIR", self.root
        ):
            with self.assertRaises(media.ToolError):
                media.find_executable("ffmpeg")


class VideoCodecTests(unittest.TestCase):
    def test_reads_first_selected_stream(self):
        # -show_entries stream=codec_name omits codec_type, so the helper must
        # trust the v:0 selection instead of scanning for codec_type.
        with mock.patch(
            "media.probe_media",
            return_value={"streams": [{"codec_name": "h264"}]},
        ):
            self.assertEqual(media.video_codec("ffprobe", Path("in.mkv")), "h264")

    def test_returns_none_without_streams(self):
        with mock.patch("media.probe_media", return_value={"streams": []}):
            self.assertIsNone(media.video_codec("ffprobe", Path("in.mkv")))

    def test_returns_none_for_missing_streams_key(self):
        with mock.patch("media.probe_media", return_value={}):
            self.assertIsNone(media.video_codec("ffprobe", Path("in.mkv")))


class VideoColorTests(unittest.TestCase):
    def test_returns_the_first_stream(self):
        stream = {"pix_fmt": "yuv420p", "color_range": "tv"}
        with mock.patch("media.probe_media", return_value={"streams": [stream]}):
            self.assertEqual(media.video_color("ffprobe", Path("in.mkv")), stream)

    def test_returns_empty_without_streams(self):
        with mock.patch("media.probe_media", return_value={}):
            self.assertEqual(media.video_color("ffprobe", Path("in.mkv")), {})


if __name__ == "__main__":
    unittest.main()
