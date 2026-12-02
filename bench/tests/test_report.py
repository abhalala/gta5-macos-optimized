import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from sim import FakeRunner, S

import report


class Report(unittest.TestCase):
    def test_report_from_simulated_sweep(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            d = Path(tmp)
            (d / "runs").mkdir()
            env = {"model": "Mac17,1", "macos": "27.2", "macos_build": "27C1", "runtimes": ["wine-cx-26.3.0"],
                   "gtactl_sha": "abc", "power_source": "AC", "low_power_mode": "0"}
            S.append_result(d / "runs" / "sessions.jsonl", env)
            S.sweep(d, FakeRunner(fail_ids={"one-PostFX=1-1"}), S.PlanContext(), max_runs=300)
            path = report.write_report(d)
            text = path.read_text()
        for heading in ("## Environment", "## Noise floor", "## One-factor deltas", "### Greedy order",
                        "## Council votes", "### Council: max profile", "### Council: balanced profile",
                        "## Winners", "## Failed runs"):
            self.assertIn(heading, text)
        self.assertIn("within noise", text)
        self.assertIn("significant", text)
        self.assertIn("VETO", text)
        self.assertIn("Mac17,1", text)
        cmds = [line for line in text.splitlines() if line.startswith("gtactl preset max")]
        self.assertEqual(len(cmds), 2)
        for c in cmds:
            for kv in c.split()[3:]:
                k, v = kv.split("=")
                self.assertNotIn(k, ("VSync", "FrameLimit"))

    def test_empty_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            text = report.build_report(Path(tmp))
        self.assertIn("No session recorded", text)
        self.assertIn("no noise floor yet", text)
        self.assertIn("No qualifying candidate", text)

    def test_preset_command(self):
        import judges as J

        c = J.Candidate("k", ("PostFX=2",), {"PostFX": "2", "GrassQuality": "1"}, 0.9)
        self.assertEqual(report.preset_command(c), "gtactl preset max GrassQuality=1 PostFX=2")


if __name__ == "__main__":
    unittest.main()
