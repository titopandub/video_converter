import io
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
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

    def test_gpu_retag_labels_frames_before_scale_cuda(self):
        command = convert.build_command(
            self.cfg, "ffmpeg", self.src, self.tmp, True, "h264", retag=True
        )

        self.assertEqual(
            command[command.index("-vf") + 1],
            "setparams=range=tv:colorspace=bt709:color_trc=bt709:"
            "color_primaries=bt709,scale_cuda=w=iw:h=ih:format=nv12",
        )

    def retag_input_options(self, codec="h264", retag=True, **overrides):
        command = convert.build_command(
            make_cfg(**overrides), "ffmpeg", self.src, self.tmp, True, codec, retag
        )
        return command[: command.index("-i")]

    def test_gpu_retag_fixes_h264_tags_before_decoding(self):
        # Tags that change mid-file would otherwise rebuild the filter graph.
        options = self.retag_input_options()

        self.assertEqual(
            options[options.index("-bsf:v") + 1],
            "h264_metadata=video_full_range_flag=0:colour_primaries=1"
            ":transfer_characteristics=1:matrix_coefficients=1",
        )

    def test_h264_tags_are_untouched_without_retag(self):
        self.assertNotIn("-bsf:v", self.retag_input_options(retag=False))

    def test_h264_filter_is_not_used_for_other_codecs(self):
        self.assertNotIn("-bsf:v", self.retag_input_options(codec="vp9"))

    def test_h264_filter_is_not_used_for_other_target_colors(self):
        self.assertNotIn("-bsf:v", self.retag_input_options(colorspace="bt2020nc"))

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


class NeedsNoColorConversionTests(unittest.TestCase):
    def check(self, **stream):
        return convert.needs_no_color_conversion(
            make_cfg(), {"pix_fmt": "yuv420p", **stream}
        )

    def test_untagged_8_bit_video_can_be_retagged(self):
        self.assertTrue(self.check())
        self.assertTrue(self.check(color_range="unknown", color_space="unknown"))

    def test_matching_tags_can_be_retagged(self):
        self.assertTrue(self.check(color_range="tv", color_space="bt709"))

    def test_full_range_is_left_alone(self):
        self.assertFalse(self.check(color_range="pc"))
        self.assertFalse(self.check(pix_fmt="yuvj420p"))

    def test_10_bit_is_left_alone(self):
        self.assertFalse(self.check(pix_fmt="yuv420p10le"))

    def test_other_color_standards_are_left_alone(self):
        self.assertFalse(self.check(color_space="smpte170m"))
        self.assertFalse(self.check(color_transfer="smpte2084"))
        self.assertFalse(self.check(color_primaries="bt2020"))


class RetagWiringTests(unittest.TestCase):
    def convert_with(self, stream, use_gpu=True):
        candidate = convert.Candidate(Path("in.mkv"), "h264")
        with mock.patch("convert.video_color", side_effect=stream) as probe:
            result = convert.with_retag(make_cfg(), "ffprobe", candidate, use_gpu)
        return result.retag, probe.called

    def test_normal_gpu_file_is_retagged(self):
        self.assertEqual(
            self.convert_with([{"pix_fmt": "yuv420p"}]), (True, True)
        )

    def test_cpu_file_is_not_probed_or_retagged(self):
        self.assertEqual(
            self.convert_with([{"pix_fmt": "yuv420p"}], use_gpu=False), (False, False)
        )

    def test_probe_error_keeps_the_original_command(self):
        self.assertEqual(self.convert_with(ProbeError("gone")), (False, True))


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


class FailureLogTests(unittest.TestCase):
    """Runs a real child process standing in for ffmpeg."""

    def setUp(self):
        self._tmp = workspace_temp_dir()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.videos = self.root / "videos"
        self.videos.mkdir()
        self.cfg = make_cfg(
            root_dir=self.videos,
            progress_log=self.root / "converted.log",
            failure_log=self.root / "failed.log",
        )
        self.stdout = io.StringIO()
        self.stderr = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")

    def video(self, name):
        path = self.videos / name
        path.write_bytes(b"source")
        return path

    def fake_ffmpeg(self, script):
        """Replace the ffmpeg command; the script sees src and tmp as argv."""

        def build(cfg, ffmpeg, src, tmp, *_):
            return [sys.executable, "-c", script, str(src), str(tmp)]

        return mock.patch("convert.build_command", build)

    def convert(self, src, script):
        with self.fake_ffmpeg(script), redirect_stdout(
            self.stdout
        ), redirect_stderr(self.stderr):
            return convert.convert_one(
                self.cfg, "ffmpeg", convert.Candidate(src, "h264"), False
            )

    def run_main(self, script, *argv, probe=lambda ffprobe, path: "h264"):
        with self.fake_ffmpeg(script), mock.patch(
            "convert.DEFAULT_CONFIG", self.cfg
        ), mock.patch("convert.find_ffmpeg", return_value="ffmpeg"), mock.patch(
            "convert.find_ffprobe", return_value="ffprobe"
        ), mock.patch("convert.video_codec", probe), redirect_stdout(
            self.stdout
        ), redirect_stderr(self.stderr):
            return convert.main(["--no-gpu", *argv])

    def log_text(self):
        return self.cfg.failure_log.read_text(encoding="utf-8")

    def stderr_text(self):
        self.stderr.flush()
        return self.stderr.buffer.getvalue().decode("utf-8")

    FAIL = (
        "import sys; sys.stderr.write('frame=1 fps=9\\rframe=2 fps=9\\r"
        "Invalid data found\\n'); sys.exit(3)"
    )
    SUCCEED = "import sys; open(sys.argv[2], 'wb').write(b'converted')"

    def test_ffmpeg_failure_records_path_exit_code_and_error_lines(self):
        src = self.video("bad.mkv")

        self.assertFalse(self.convert(src, self.FAIL))

        text = self.log_text()
        self.assertIn(str(src), text)
        self.assertIn("ffmpeg exited with 3", text)
        self.assertIn("Invalid data found", text)
        self.assertNotIn("frame=", text)
        self.assertEqual(src.read_bytes(), b"source")
        self.assertFalse(self.cfg.progress_log.exists())

    def test_only_the_last_error_lines_are_kept(self):
        script = (
            "import sys\nfor i in range(100): print(f'line {i};', file=sys.stderr)\n"
            "sys.exit(1)"
        )

        self.convert(self.video("bad.mkv"), script)

        self.assertIn("line 99;", self.log_text())
        self.assertNotIn("line 5;", self.log_text())

    def test_ffmpeg_output_still_reaches_the_terminal(self):
        self.convert(self.video("bad.mkv"), self.FAIL)

        self.assertIn("frame=1 fps=9\rframe=2 fps=9\r", self.stderr_text())

    def test_failures_are_appended(self):
        self.convert(self.video("one.mkv"), self.FAIL)
        self.convert(self.video("two.mkv"), self.FAIL)

        self.assertIn("one.mkv", self.log_text())
        self.assertIn("two.mkv", self.log_text())

    def test_success_does_not_create_a_failure_log(self):
        src = self.video("good.mkv")

        self.assertTrue(self.convert(src, self.SUCCEED))

        self.assertEqual(src.read_bytes(), b"converted")
        self.assertFalse(self.cfg.failure_log.exists())

    def test_replace_failure_is_recorded(self):
        src = self.video("good.mkv")
        self.cfg = replace(self.cfg, keep_original=True)
        (self.videos / "good.mkv.original").write_bytes(b"older backup")

        self.assertFalse(self.convert(src, self.SUCCEED))

        self.assertIn("backup already exists", self.log_text())

    def test_unstartable_ffmpeg_is_recorded(self):
        src = self.video("good.mkv")
        missing = [str(self.root / "no-such-ffmpeg.exe")]

        with mock.patch("convert.build_command", return_value=missing), redirect_stdout(
            self.stdout
        ), redirect_stderr(self.stderr):
            ok = convert.convert_one(
                self.cfg, "ffmpeg", convert.Candidate(src, "h264"), False
            )

        self.assertFalse(ok)
        self.assertIn("could not run ffmpeg", self.log_text())

    def test_unwritable_failure_log_only_warns(self):
        self.cfg = replace(self.cfg, failure_log=self.videos)  # a directory

        self.assertFalse(self.convert(self.video("bad.mkv"), self.FAIL))

        self.assertIn("[WARN]", self.stderr_text())

    def test_summary_lists_failed_files_and_log_location(self):
        bad = self.video("bad.mkv")
        good = self.video("good.mkv")
        script = (
            "import sys\nif 'bad' in sys.argv[1]: sys.exit(1)\n" + self.SUCCEED
        )

        self.assertEqual(self.run_main(script), 1)

        summary = self.stdout.getvalue().split("Summary:")[1]
        self.assertIn("1 converted, 1 failed", summary)
        self.assertIn(str(bad), summary)
        self.assertNotIn(str(good), summary)
        self.assertIn(str(self.cfg.failure_log), summary)

    def test_probe_failures_are_recorded_and_listed(self):
        bad = self.video("bad.mkv")

        def probe(ffprobe, path):
            raise ProbeError("broken header")

        self.assertEqual(self.run_main(self.SUCCEED, probe=probe), 1)

        self.assertIn(str(bad), self.log_text())
        self.assertIn("broken header", self.log_text())
        listed = self.stdout.getvalue().split("Failed files")[1]
        self.assertIn(str(bad), listed)

    def test_single_file_probe_failure_is_recorded(self):
        bad = self.video("bad.mkv")

        code = self.run_main(self.SUCCEED, str(bad), probe=lambda *_: None)

        self.assertEqual(code, 1)
        self.assertIn("no video stream found", self.log_text())

    def test_dry_run_writes_no_failure_log(self):
        bad = self.video("bad.mkv")

        self.run_main(self.SUCCEED, "--dry-run", probe=lambda *_: None)
        self.run_main(self.SUCCEED, "--dry-run", str(bad), probe=lambda *_: None)

        self.assertFalse(self.cfg.failure_log.exists())


class ConfigTests(unittest.TestCase):
    def test_default_log_lives_next_to_the_scripts(self):
        repo_root = Path(convert.__file__).resolve().parent

        self.assertEqual(DEFAULT_CONFIG.progress_log, repo_root / "converted.log")
        self.assertEqual(DEFAULT_CONFIG.failure_log, repo_root / "failed.log")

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
