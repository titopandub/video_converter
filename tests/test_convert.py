import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import convert
from media import ProbeError
from settings import DEFAULT_CONFIG
from tests.support import workspace_temp_dir


def make_cfg(**overrides):
    return replace(DEFAULT_CONFIG, **overrides)


class TempPathTests(unittest.TestCase):
    def test_temp_is_a_sibling_with_the_marker_in_the_name(self):
        src = Path("D:/movies/Episode.01.mkv")
        tmp = convert.temp_path(src)

        self.assertEqual(tmp.name, "Episode.01.x265_tmp.mkv")
        self.assertEqual(tmp.parent, src.parent)


class BuildCommandTests(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg()
        self.src = Path("D:/movies/movie.mkv")
        self.tmp = convert.temp_path(self.src)

    def build(self, use_gpu, codec="h264", cfg=None):
        return convert.build_command(
            cfg or self.cfg, "ffmpeg", self.src, self.tmp, use_gpu, codec
        )

    def test_cpu_command_uses_libx265_and_color_flags(self):
        command = self.build(False)

        self.assertIn("libx265", command)
        self.assertNotIn("hevc_nvenc", command)
        self.assertEqual(command[command.index("-crf") + 1], "35")
        self.assertEqual(command[command.index("-preset") + 1], "slow")
        self.assertEqual(command[command.index("-pix_fmt") + 1], "yuv420p")
        for flag in ("-color_range", "-colorspace", "-color_trc", "-color_primaries"):
            self.assertIn(flag, command)
        self.assertEqual(command[-3:], ["copy", "-y", str(self.tmp)])

    def test_gpu_command_uses_nvenc_cuvid_and_scale_cuda(self):
        command = self.build(True)

        self.assertIn("hevc_nvenc", command)
        self.assertNotIn("libx265", command)
        self.assertEqual(command.count("hevc_nvenc"), 1)
        self.assertEqual(command[command.index("-cq") + 1], "32")
        self.assertIn("h264_cuvid", command)
        self.assertIn("scale_cuda=w=iw:h=ih:format=nv12", command)
        # Color metadata must be passed on the GPU path too.
        self.assertIn("-color_primaries", command)

    def test_unknown_source_codec_falls_back_to_generic_hwaccel(self):
        command = self.build(True, codec="wmv3")

        self.assertNotIn("wmv3_cuvid", command)
        self.assertIn("-hwaccel", command)
        self.assertIn("hevc_nvenc", command)

    def test_overrides_change_the_encoder_settings(self):
        cfg = make_cfg(crf=30, cq=28, preset_cpu="medium", preset_gpu="p7")

        cpu = self.build(False, cfg=cfg)
        gpu = self.build(True, cfg=cfg)

        self.assertEqual(cpu[cpu.index("-crf") + 1], "30")
        self.assertEqual(cpu[cpu.index("-preset") + 1], "medium")
        self.assertEqual(gpu[gpu.index("-cq") + 1], "28")
        self.assertEqual(gpu[gpu.index("-preset") + 1], "p7")


class ScanTests(unittest.TestCase):
    def setUp(self):
        self._tmp = workspace_temp_dir()
        self.root = Path(self._tmp.name)
        self.cfg = make_cfg()

    def tearDown(self):
        self._tmp.cleanup()

    def touch(self, name):
        path = self.root / name
        path.write_bytes(b"x")
        return path

    def scan(self, paths, converted=None, probe=None):
        return convert.scan_paths(
            paths, self.cfg, converted or set(), probe or (lambda path: "h264")
        )

    def test_filters_logged_hevc_temp_and_unsupported_files(self):
        logged = self.touch("already.mkv")
        hevc = self.touch("done.mp4")
        candidate = self.touch("todo.avi")
        self.touch("partial.x265_tmp.mkv")
        self.touch("notes.txt")

        codecs = {candidate.resolve(): "h264", hevc.resolve(): "hevc"}
        result = self.scan(
            sorted(self.root.iterdir()),
            converted={convert.normalize_path(logged)},
            probe=lambda path: codecs[path.resolve()],
        )

        self.assertEqual([item.path for item in result.candidates], [candidate])
        self.assertEqual(result.skipped_logged, 1)
        self.assertEqual(result.skipped_hevc, [hevc])
        self.assertEqual(result.errors, [])

    def test_probe_errors_are_collected_not_raised(self):
        bad = self.touch("bad.mp4")
        good = self.touch("good.mp4")

        def probe(path):
            if path == bad:
                raise ProbeError("broken header")
            return "h264"

        result = self.scan([bad, good], probe=probe)

        self.assertEqual([item.path for item in result.candidates], [good])
        self.assertEqual(len(result.errors), 1)
        self.assertEqual(result.errors[0][0], bad)
        self.assertIn("broken header", result.errors[0][1])

    def test_missing_video_stream_is_an_error(self):
        path = self.touch("audio_only.mp4")

        result = self.scan([path], probe=lambda _: None)

        self.assertEqual(result.candidates, [])
        self.assertEqual(len(result.errors), 1)
        self.assertIn("no video stream", result.errors[0][1])


class ResumeLogTests(unittest.TestCase):
    def setUp(self):
        self._tmp = workspace_temp_dir()
        self.root = Path(self._tmp.name)
        self.log = self.root / "converted.log"

    def tearDown(self):
        self._tmp.cleanup()

    def test_missing_log_is_empty(self):
        self.assertEqual(convert.load_converted(self.log), set())

    def test_mark_is_idempotent_and_round_trips(self):
        video = self.root / "Video.MKV"
        video.write_bytes(b"x")

        self.assertTrue(convert.mark_converted(self.log, video))
        self.assertFalse(convert.mark_converted(self.log, video))
        self.assertEqual(
            convert.load_converted(self.log), {convert.normalize_path(video)}
        )

    def test_blank_lines_are_ignored(self):
        video = self.root / "a.mkv"
        self.log.write_text(
            "\n  \n" + convert.normalize_path(video) + "\n\n", encoding="utf-8"
        )

        self.assertEqual(convert.load_converted(self.log), {convert.normalize_path(video)})


class ConfigTests(unittest.TestCase):
    def test_default_log_lives_next_to_the_scripts(self):
        repo_root = Path(convert.__file__).resolve().parent

        self.assertEqual(DEFAULT_CONFIG.progress_log, repo_root / "converted.log")

    def test_config_is_immutable(self):
        with self.assertRaises(Exception):
            DEFAULT_CONFIG.crf = 10


class EncoderSelectionTests(unittest.TestCase):
    def test_forced_cpu_wins_over_available_gpu(self):
        cfg = make_cfg(use_gpu=False)

        with mock.patch("convert.has_nvidia", return_value=True), mock.patch(
            "convert.has_nvenc", return_value=True
        ):
            use_gpu, label = convert.resolve_encoder(cfg, "ffmpeg")

        self.assertFalse(use_gpu)
        self.assertIn("--no-gpu", label)

    def test_missing_gpu_falls_back_to_cpu(self):
        with mock.patch("convert.has_nvidia", return_value=False):
            use_gpu, label = convert.resolve_encoder(make_cfg(), "ffmpeg")

        self.assertFalse(use_gpu)
        self.assertIn("no NVIDIA GPU", label)

    def test_ffmpeg_without_nvenc_falls_back_to_cpu(self):
        with mock.patch("convert.has_nvidia", return_value=True), mock.patch(
            "convert.has_nvenc", return_value=False
        ):
            use_gpu, label = convert.resolve_encoder(make_cfg(), "ffmpeg")

        self.assertFalse(use_gpu)
        self.assertIn("no hevc_nvenc", label)

    def test_usable_gpu_selects_nvenc(self):
        with mock.patch("convert.has_nvidia", return_value=True), mock.patch(
            "convert.has_nvenc", return_value=True
        ):
            use_gpu, label = convert.resolve_encoder(make_cfg(), "ffmpeg")

        self.assertTrue(use_gpu)
        self.assertEqual(label, "hevc_nvenc (GPU)")


class CleanTempsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = workspace_temp_dir()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_removes_temp_files_and_keeps_real_ones(self):
        stale = self.root / "a.x265_tmp.mkv"
        stale.write_bytes(b"x")
        keep = self.root / "a.mkv"
        keep.write_bytes(b"x")

        with mock.patch("builtins.print"):
            self.assertEqual(convert.clean_temps(self.root), 0)

        self.assertFalse(stale.exists())
        self.assertTrue(keep.exists())

    def test_missing_directory_returns_usage_error(self):
        with mock.patch("builtins.print"):
            self.assertEqual(convert.clean_temps(self.root / "missing"), 2)


if __name__ == "__main__":
    unittest.main()
