import unittest
from dataclasses import replace
from pathlib import Path

import probe


BASE_PARAMS = probe.StreamParams(
    codec="hevc",
    width=1920,
    height=1080,
    pix_fmt="yuv420p10le",
    profile="main10",
    level_raw=153,
    level="5.1",
    fps="24/1",
    bit_rate=5_000_000,
    encoder="x265",
    encoder_options="crf=28 preset=slow",
    color_range="tv",
    color_space="bt709",
    color_transfer="bt709",
    color_primaries="bt709",
)


class LevelTests(unittest.TestCase):
    def test_hevc_levels(self):
        cases = {
            30: "1.0",
            60: "2.0",
            63: "2.1",
            90: "3.0",
            93: "3.1",
            120: "4.0",
            123: "4.1",
            150: "5.0",
            153: "5.1",
            180: "6.0",
        }
        for raw, expected in cases.items():
            self.assertEqual(probe.level_to_string(raw, "hevc"), expected)

    def test_h264_levels_use_a_different_scale(self):
        cases = {9: "1b", 10: "1.0", 11: "1.1", 40: "4.0", 41: "4.1", 51: "5.1"}
        for raw, expected in cases.items():
            self.assertEqual(probe.level_to_string(raw, "h264"), expected)

    def test_unsupported_codec_has_no_level_mapping(self):
        self.assertIsNone(probe.level_to_string(40, "mpeg2video"))

    def test_unknown_levels(self):
        self.assertIsNone(probe.level_to_string(None))
        self.assertIsNone(probe.level_to_string(0))


class ProfileTests(unittest.TestCase):
    def test_profile_matches_bit_depth(self):
        self.assertEqual(probe.profile_for("yuv420p"), "main")
        self.assertEqual(probe.profile_for("yuv420p10le"), "main10")
        self.assertEqual(probe.profile_for("yuv420p12le"), "main12")


class CrfTagTests(unittest.TestCase):
    def test_extracts_crf_from_encoder_options(self):
        self.assertEqual(probe.crf_from_tags("crf=28 preset=slow"), 28)
        self.assertEqual(probe.crf_from_tags("x265 crf=23"), 23)
        self.assertIsNone(probe.crf_from_tags(""))
        self.assertIsNone(probe.crf_from_tags("preset=slow"))


class ExtractParamsTests(unittest.TestCase):
    def test_extracts_stream_fields(self):
        data = {
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "hevc",
                    "width": 1920,
                    "height": 1080,
                    "pix_fmt": "yuv420p10le",
                    "level": 153,
                    "r_frame_rate": "24000/1001",
                    "bit_rate": "4500000",
                    "color_range": "tv",
                    "color_space": "bt709",
                    "color_transfer": "bt709",
                    "color_primaries": "bt709",
                    "tags": {"encoder": "x265", "ENCODER_OPTIONS": "crf=27"},
                }
            ],
            "format": {},
        }

        params = probe.extract_params(data)

        self.assertEqual((params.width, params.height), (1920, 1080))
        self.assertEqual(params.codec, "hevc")
        self.assertEqual(params.profile, "main10")
        self.assertEqual(params.level, "5.1")
        self.assertEqual(params.fps, "24000/1001")
        self.assertEqual(params.bit_rate, 4_500_000)
        self.assertEqual(params.encoder, "x265")
        self.assertEqual(probe.crf_from_tags(params.encoder_options), 27)

    def test_rejects_audio_only_files(self):
        with self.assertRaises(ValueError):
            probe.extract_params(
                {"streams": [{"codec_type": "audio"}], "format": {}}
            )


class SuggestCommandTests(unittest.TestCase):
    def test_uses_source_profile_and_color_metadata(self):
        command = probe.suggest_command(
            BASE_PARAMS, Path("in.mkv"), 35, "slow", Path("out.mkv")
        )

        self.assertEqual(command[:2], ["ffmpeg", "-i"])
        self.assertEqual(command[command.index("-crf") + 1], "35")
        self.assertEqual(command[command.index("-preset") + 1], "slow")
        self.assertEqual(command[command.index("-profile:v") + 1], "main10")
        self.assertEqual(command[command.index("-pix_fmt") + 1], "yuv420p10le")
        self.assertEqual(command[command.index("-level:v") + 1], "5.1")
        for flag in ("-color_range", "-colorspace", "-color_trc", "-color_primaries"):
            self.assertIn(flag, command)
        self.assertEqual(command[-1], "out.mkv")

    def test_does_not_reuse_an_h264_level_for_hevc(self):
        params = replace(BASE_PARAMS, codec="h264", level="4.0", level_raw=40)

        command = probe.suggest_command(
            params, Path("in.mkv"), 35, "slow", Path("out.mkv")
        )

        self.assertNotIn("-level:v", command)

    def test_omits_unknown_optional_metadata(self):
        params = replace(
            BASE_PARAMS,
            level=None,
            level_raw=None,
            color_range=None,
            color_space=None,
            color_transfer=None,
            color_primaries=None,
        )

        command = probe.suggest_command(
            params, Path("in.mkv"), 35, "slow", Path("out.mkv")
        )

        for flag in (
            "-level:v",
            "-color_range",
            "-colorspace",
            "-color_trc",
            "-color_primaries",
        ):
            self.assertNotIn(flag, command)

    def test_command_is_a_single_argv_list_without_shell_comments(self):
        command = probe.suggest_command(
            BASE_PARAMS, Path("in.mkv"), 35, "slow", Path("out.mkv")
        )

        self.assertNotIn("#", " ".join(command))
        self.assertNotIn("\n", " ".join(command))


if __name__ == "__main__":
    unittest.main()
