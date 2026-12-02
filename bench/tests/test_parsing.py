import plistlib
import statistics
import unittest

import sim  # noqa: F401  (puts the bench dir on sys.path)
from parsing import (
    frametime_stats,
    parse_benchmark,
    parse_powermetrics,
    parse_run_files,
    power_summary,
)

LEGACY = """Frames Per Second (Higher is better) Min, Max, Avg
Pass 0, 34.236095, 105.305237, 69.233574
Pass 1, 22.149937, 116.093338, 69.797539
Pass 2, 37.469467, 129.140152, 82.393486
Pass 3, 33.722557, 149.700760, 89.624756
Pass 4, 11.016611, 146.311798, 74.264015

Time in milliseconds(ms). (Lower is Better). Min, Max, Avg
Pass 0, 9.496201, 29.208447, 14.443964
Pass 1, 8.613724, 45.147327, 14.327159
Pass 2, 7.743524, 26.688574, 12.136854
Pass 3, 6.680000, 29.653793, 11.157654
Pass 4, 6.834683, 90.771294, 13.465531

Frames under 16ms (for 60fps):
Pass 0: 1612/1816 frames (88.77%)
Pass 1: 1641/1896 frames (86.55%)
Pass 2: 1814/1900 frames (95.47%)
Pass 3: 2005/2073 frames (96.72%)
Pass 4: 8000/9000 frames (88.89%)
"""

PERCENTILES = "".join(
    f"Percentiles in ms for pass {p}\n50%,\t14.00\n90%,\t18.00\n99%,\t{20 + p}.00\n" for p in range(5)
)


class LegacyFormat(unittest.TestCase):
    def test_per_pass_tables(self):
        r = parse_benchmark(LEGACY)
        self.assertEqual(r["format"], "legacy")
        self.assertEqual(len(r["passes"]), 5)
        self.assertAlmostEqual(r["passes"][4]["avg_ms"], 13.465531)
        self.assertEqual(r["passes"][4]["frames"], 9000)
        expected = statistics.fmean([69.233574, 69.797539, 82.393486, 89.624756, 74.264015])
        self.assertAlmostEqual(r["avg_fps"], expected)
        self.assertEqual(r["avg_fps_source"], "mean_of_pass_avg")
        self.assertAlmostEqual(r["min_fps"], 11.016611)
        self.assertAlmostEqual(r["max_fps"], 149.700760)
        # No percentiles and no frame times: 1% low falls back to the minimum and says so.
        self.assertEqual(r["p1_source"], "min")
        self.assertAlmostEqual(r["p1_low"], 11.016611)
        self.assertIsNone(r["frametimes"])

    def test_percentiles_give_p1(self):
        r = parse_benchmark(LEGACY + "\n" + PERCENTILES)
        self.assertEqual(r["p1_source"], "pass_p99_ms")
        self.assertAlmostEqual(r["p1_low"], 1000.0 / 22.0)
        self.assertEqual(r["passes"][2]["percentiles_ms"]["99"], 22.0)


class FrameTimes(unittest.TestCase):
    def setUp(self):
        self.ms = [16.0] * 990 + [40.0] * 10

    def test_list_in_ms(self):
        r = parse_benchmark("\n".join(str(v) for v in self.ms))
        self.assertEqual(r["format"], "frametimes")
        self.assertAlmostEqual(r["avg_fps"], 1000 * 1000 / sum(self.ms))
        self.assertEqual(r["frametimes"]["p99_ms"], 16.0)
        self.assertEqual(r["frametimes"]["max_ms"], 40.0)
        self.assertEqual(r["p1_source"], "frametimes_p99")

    def test_seconds_and_indexed_lines(self):
        text = "\n".join(f"{i}, {v / 1000:.4f}" for i, v in enumerate([16.0] * 980 + [50.0] * 20))
        r = parse_benchmark(text)
        self.assertEqual(r["frametimes"]["unit_guess"], "s")
        self.assertAlmostEqual(r["frametimes"]["p99_ms"], 50.0)
        self.assertAlmostEqual(r["p1_low"], 20.0)

    def test_percentile_nearest_rank(self):
        st = frametime_stats(list(range(1, 101)))
        self.assertEqual(st["p50_ms"], 50)
        self.assertEqual(st["p99_ms"], 99)

    def test_run_files_merge_summary_and_frametimes(self):
        files = {"Benchmark-2026.txt": LEGACY, "Benchmark-FrameTimes-Pass0.txt": "\n".join(map(str, self.ms))}
        r = parse_run_files(files)
        self.assertEqual(r["summary_file"], "Benchmark-2026.txt")
        self.assertEqual(len(r["passes"]), 5)
        self.assertEqual(r["avg_fps_source"], "frametimes")
        self.assertEqual(r["frametimes"]["n"], 1000)


class OtherFormats(unittest.TestCase):
    def test_generic_lines(self):
        r = parse_benchmark("GTA V Enhanced benchmark\nAverage FPS: 61.5\n1% Low: 42.0\nMin FPS: 30\nMax FPS: 99")
        self.assertEqual(r["format"], "generic")
        self.assertEqual(r["avg_fps"], 61.5)
        self.assertEqual(r["p1_low"], 42.0)
        self.assertEqual(r["p1_source"], "reported_1pct")
        self.assertEqual(r["min_fps"], 30.0)

    def test_unknown_never_raises(self):
        for text in ("", "hello\nworld", "\x00\x01garbage", "Pass ,,,"):
            r = parse_benchmark(text)
            self.assertIsNone(r["avg_fps"])
            self.assertIn("no average fps found", r["warnings"])


class PowerMetricsParsing(unittest.TestCase):
    def test_plist_stream(self):
        s1 = {"processor": {"combined_power": 12000.0, "cpu_power": 4000.0, "gpu_power": 8000.0},
              "thermal_pressure": "Nominal", "smc": {"cpu_die": 61.0, "gpu_die": 66.5}}
        s2 = {"processor": {"combined_power": 14000.0, "gpu_power": 9000.0}, "thermal_pressure": "Heavy"}
        data = plistlib.dumps(s1) + b"\x00" + b"<broken" + b"\x00" + plistlib.dumps(s2) + b"\x00"
        samples = parse_powermetrics(data)
        self.assertEqual(len(samples), 2)
        self.assertEqual(samples[0]["pkg_w"], 12.0)
        self.assertEqual(samples[0]["temp_c"], 66.5)
        self.assertIsNone(samples[1]["temp_c"])
        summary = power_summary(samples)
        self.assertEqual(summary["pkg_w_avg"], 13.0)
        self.assertEqual(summary["gpu_w_max"], 9.0)
        self.assertEqual(summary["thermal_pressure_worst"], "Heavy")

    def test_text_fallback(self):
        text = ("*** Sampled system activity (Mon)\nCPU Power: 3500 mW\nGPU Power: 7000 mW\n"
                "Combined Power (CPU + GPU + ANE): 10600 mW\nCurrent pressure level: Nominal\n"
                "*** Sampled system activity (Mon)\nCPU die temperature: 70.50 C\n")
        samples = parse_powermetrics(text.encode())
        self.assertEqual(samples[0]["pkg_w"], 10.6)
        self.assertEqual(samples[0]["gpu_w"], 7.0)
        self.assertEqual(samples[0]["thermal_pressure"], "Nominal")
        self.assertEqual(samples[1]["temp_c"], 70.5)


if __name__ == "__main__":
    unittest.main()
