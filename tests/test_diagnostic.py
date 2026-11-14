import unittest

from diagnostic import extract_stats, format_size_change, suggest_crf


class FormatSizeChangeTests(unittest.TestCase):
    def test_sub_megabyte_changes_are_shown_in_kb(self):
        self.assertEqual(format_size_change(0.25), "+256 KB")
        self.assertEqual(format_size_change(-0.5), "-512 KB")

    def test_larger_changes_are_shown_in_mb(self):
        self.assertEqual(format_size_change(-12.34), "-12.3 MB")
        self.assertEqual(format_size_change(120.0), "+120.0 MB")


class SuggestCrfTests(unittest.TestCase):
    def test_no_suggestion_when_converted_is_smaller(self):
        self.assertIsNone(suggest_crf(35, 1000, 900))
        self.assertIsNone(suggest_crf(35, 1000, 1000))

    def test_no_suggestion_without_bitrate_data(self):
        self.assertIsNone(suggest_crf(35, 0, 900))
        self.assertIsNone(suggest_crf(35, 1000, 0))

    def test_doubling_bitrate_adds_six_crf(self):
        self.assertEqual(suggest_crf(35, 1000, 2000), 41)

    def test_small_overshoot_still_suggests_one_step(self):
        self.assertEqual(suggest_crf(35, 1000, 1100), 36)

    def test_crf_is_capped_at_51(self):
        self.assertEqual(suggest_crf(50, 100, 1000), 51)


class ExtractStatsTests(unittest.TestCase):
    def test_reads_video_stream_and_format_fields(self):
        data = {
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "hevc",
                    "profile": "Main",
                    "pix_fmt": "yuv420p",
                    "bit_rate": "800000",
                }
            ],
            "format": {"size": "1048576", "duration": "10", "bit_rate": "900000"},
        }

        stats = extract_stats(data)

        self.assertEqual(stats.codec, "hevc")
        self.assertEqual(stats.profile, "Main")
        self.assertAlmostEqual(stats.size_mb, 1.0)
        self.assertAlmostEqual(stats.duration, 10.0)
        self.assertEqual(stats.vbitrate_kbps, 800)
        self.assertFalse(stats.estimated_vbitrate)

    def test_falls_back_to_total_bitrate_when_stream_has_none(self):
        data = {
            "streams": [
                {"codec_type": "video", "codec_name": "hevc", "pix_fmt": "yuv420p"}
            ],
            "format": {"size": "1048576", "duration": "10"},
        }

        stats = extract_stats(data)

        self.assertEqual(stats.bitrate_kbps, 838)
        self.assertEqual(stats.vbitrate_kbps, 838)
        self.assertTrue(stats.estimated_vbitrate)

    def test_rejects_audio_only_files(self):
        with self.assertRaises(ValueError):
            extract_stats(
                {
                    "streams": [{"codec_type": "audio", "codec_name": "aac"}],
                    "format": {},
                }
            )


if __name__ == "__main__":
    unittest.main()
