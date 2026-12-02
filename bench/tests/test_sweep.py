import contextlib
import io
import os
import subprocess
import tempfile
import time
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from sim import FakeRunner, S

import configs as C
import judges as J


class TempBench(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.results = self.dir / "results.jsonl"
        self.quiet = contextlib.redirect_stdout(io.StringIO())
        self.quiet.__enter__()

    def tearDown(self):
        self.quiet.__exit__(None, None, None)
        self.tmp.cleanup()

    def records(self):
        return S.load_results(self.results)


class FullSweep(TempBench):
    def test_phases_end_to_end(self):
        runner = FakeRunner()
        ctx = S.PlanContext(game_mode_supported=False)
        n = S.sweep(self.dir, runner, ctx, max_runs=300)
        self.assertLess(n, 300, "planner must terminate")
        recs = self.records()
        phases = [r["phase"] for r in recs]
        # Phases happen in order a, b, c, d.
        order = {"noise": 0, "one": 1, "combo": 2, "confirm": 3, "soak": 3}
        self.assertEqual([order[p] for p in phases], sorted(order[p] for p in phases))
        counts = Counter(phases)
        self.assertEqual(counts["noise"], C.NOISE_RUNS)
        first = [r for r in recs if r["phase"] == "one" and r["run_id"].endswith("-1")]
        self.assertEqual(len(first), len(C.one_factor_steps()))
        repeats = {r["cuts"][0] for r in recs if r["phase"] == "one" and r["run_id"].endswith("-2")}
        # Tiny savings (within 2x noise) are repeated; big ones are not.
        self.assertIn("WaterQuality=1", repeats)
        self.assertIn("PedVarietyMultiplier=0.700000", repeats)
        self.assertNotIn("ShadowQuality=1", repeats)
        self.assertGreater(counts["combo"], 0)
        self.assertGreater(counts["confirm"], 0)
        # Confirm runs use VSync on, soak runs are uncapped; game mode 'on' skipped when unsupported.
        for r in recs:
            if r["phase"] == "confirm":
                self.assertEqual(r["overrides"]["VSync"], "1")
                self.assertEqual(r["game_mode"], "off")
            if r["phase"] == "soak":
                self.assertEqual(r["overrides"]["VSync"], "0")
        soak_specs = [s for s in runner.executed if s.phase == "soak"]
        self.assertEqual(len(soak_specs) % C.SOAK_RUNS, 0)
        self.assertEqual([s.cooldown for s in soak_specs[: C.SOAK_RUNS]], [True] + [False] * (C.SOAK_RUNS - 1))
        # Everything except soak members after the first gets a cooldown.
        self.assertTrue(all(s.cooldown for s in runner.executed if s.phase != "soak"))
        w = J.select_winners(J.candidates_from_results(recs))
        self.assertIsNotNone(w.optimized_max)
        self.assertIsNotNone(w.optimized_balanced)
        self.assertGreaterEqual(w.optimized_max.avg_fps, 55)
        self.assertGreaterEqual(w.optimized_balanced.confirm_min(), 59)
        self.assertGreaterEqual(w.optimized_balanced.visual, 0.85 * w.optimized_max.visual)
        # Each finalist was confirmed.
        for c in (w.optimized_max, w.optimized_balanced):
            self.assertIn("off", c.confirm)
            self.assertEqual(len(c.soak), C.SOAK_RUNS)
        self.assertIsNone(S.next_run(recs, ctx))

    def test_game_mode_on_when_supported(self):
        runner = FakeRunner(game_mode_supported=True)
        S.sweep(self.dir, runner, S.PlanContext(game_mode_supported=True), max_runs=300)
        on = [r for r in self.records() if r["phase"] == "confirm" and r["game_mode"] == "on"]
        self.assertTrue(on)
        self.assertEqual(on[0]["launch_variant"]["args"], ["--game-mode"])
        offs = Counter(r["config_key"] for r in self.records() if r["phase"] == "confirm" and r["game_mode"] == "off")
        ons = Counter(r["config_key"] for r in on)
        for key in ons:
            self.assertEqual(offs[key], C.CONFIRM_REPEATS)
            self.assertEqual(ons[key], 1)

    def test_resume_never_repeats_ok_runs(self):
        runner = FakeRunner()
        ctx = S.PlanContext()
        S.sweep(self.dir, runner, ctx, max_runs=7)
        self.assertEqual(len(self.records()), 7)
        S.sweep(self.dir, runner, ctx, max_runs=300)
        ids = [r["run_id"] for r in self.records() if r["ok"]]
        self.assertEqual(len(ids), len(set(ids)))

    def test_failed_run_retried_once_then_skipped(self):
        runner = FakeRunner(fail_ids={"one-PostFX=2-1"})
        S.sweep(self.dir, runner, S.PlanContext(), max_runs=40)
        attempts = [r for r in self.records() if r["run_id"] == "one-PostFX=2-1"]
        self.assertEqual(len(attempts), C.MAX_ATTEMPTS)
        self.assertEqual([r["attempt"] for r in attempts], [1, 2])

    def test_noise_floor_needs_two_runs(self):
        runner = FakeRunner(fail_ids={"noise-1", "noise-2"})
        code = S.run_sweep(self.dir, runner, S.PlanContext(), max_runs=50)
        self.assertEqual(code, 3)
        self.assertEqual(runner.downs, 1)


class SoakResume(TempBench):
    def test_broken_soak_group_restarts(self):
        runner = FakeRunner()
        ctx = S.PlanContext()
        # Run until the first soak member is done.
        while True:
            spec = S.next_run(self.records(), ctx)
            rec = runner.execute(spec)
            S.append_result(self.results, rec)
            if spec.phase == "soak":
                break
        self.assertEqual(spec.soak_index, 0)
        ctx.now = time.time()
        nxt = S.next_run(self.records(), ctx)
        self.assertEqual((nxt.soak_group, nxt.soak_index, nxt.cooldown), (1, 1, False))
        # Same state, but resumed long after: the warm chain is broken, so a new cooled group starts.
        ctx.now = time.time() + S.SOAK_RESUME_GAP_S + 60
        nxt = S.next_run(self.records(), ctx)
        self.assertEqual((nxt.soak_group, nxt.soak_index, nxt.cooldown), (2, 0, True))


class Interrupts(TempBench):
    def test_ctrl_c_calls_abort(self):
        runner = FakeRunner(interrupt_at="noise-2")
        code = S.run_sweep(self.dir, runner, S.PlanContext())
        self.assertEqual(code, 130)
        self.assertTrue(runner.aborted)
        self.assertEqual([r["run_id"] for r in self.records()], ["noise-1"])

    def test_runner_abort_runs_gtactl_down(self):
        calls = []
        with mock.patch.object(S.subprocess, "run", side_effect=lambda cmd, **kw: calls.append(cmd)):
            S.Runner(self.dir, S.PowerMetrics(), S.PlanContext()).abort()
        self.assertEqual(calls, [[S.GTACTL, "down"]])

    def test_execute_refuses_on_battery(self):
        r = S.Runner(self.dir, S.PowerMetrics(), S.PlanContext())
        with mock.patch.object(S, "power_state", return_value={"power_source": "Battery", "low_power_mode": "0"}), \
                mock.patch.object(S.subprocess, "Popen", side_effect=AssertionError("launched")):
            with self.assertRaises(S.SweepStop):
                r.execute(S.RunSpec("noise-1", "noise"))


class LaunchVariant(unittest.TestCase):
    def test_variants(self):
        self.assertEqual(S.launch_variant("off", False)["args"], [])
        self.assertEqual(S.launch_variant(None, True)["variant"], "off")
        self.assertEqual(S.launch_variant("on", True)["args"], ["--game-mode"])
        v = S.launch_variant("on", False)
        self.assertFalse(v["applied"])
        self.assertEqual(v["args"], [])
        with self.assertRaises(ValueError):
            S.launch_variant("turbo", True)

    def test_gtactl_args(self):
        spec = S.RunSpec("x", "one", ("PostFX=2",))
        args = spec.gtactl_args(["--game-mode"])
        self.assertEqual(args[:4], ["bench", "max", "1", "--game-mode"])
        self.assertIn("VSync=0", args)
        self.assertIn("PostFX=2", args)

    def test_game_mode_detection(self):
        usage = subprocess.CompletedProcess([], 1, "", "usage:\n  gtactl bench <preset> [--game-mode]\n")
        with mock.patch.object(S, "_run", return_value=usage):
            self.assertTrue(S.game_mode_support()[0])
        usage = subprocess.CompletedProcess([], 1, "", "usage:\n  gtactl bench <preset>\n")
        with mock.patch.object(S, "_run", return_value=usage):
            ok, reason = S.game_mode_support()
            self.assertFalse(ok)
            self.assertIn("skipped", reason)

    def test_power_state_parsing(self):
        def fake(cmd, timeout=30):
            out = ("Now drawing from 'Battery Power'\n -InternalBattery-0 80%\n" if cmd[-1] == "batt"
                   else "System-wide power settings:\n lowpowermode         1\n")
            return subprocess.CompletedProcess(cmd, 0, out, "")
        with mock.patch.object(S, "_run", side_effect=fake):
            self.assertEqual(S.power_state(), {"power_source": "Battery", "low_power_mode": "1"})


class DryRun(TempBench):
    def test_dry_run_launches_nothing(self):
        def fake_run(cmd, timeout=30):
            self.assertNotIn("bench", cmd)
            self.assertNotIn("down", cmd)
            self.assertNotIn("up", cmd)
            if cmd[0] == "pmset":
                return subprocess.CompletedProcess(cmd, 0, "Now drawing from 'AC Power'\n lowpowermode 0\n", "")
            return subprocess.CompletedProcess(cmd, 1, "", "usage: gtactl ...")

        out = io.StringIO()
        with mock.patch.object(S, "BENCH_DIR", self.dir), mock.patch.object(S, "_run", side_effect=fake_run), \
                mock.patch.object(S.subprocess, "Popen", side_effect=AssertionError("launched")), \
                mock.patch.object(S.subprocess, "run", side_effect=AssertionError("ran")), \
                contextlib.redirect_stdout(out):
            self.assertEqual(S.main(["--dry-run"]), 0)
        text = out.getvalue()
        self.assertIn("run counts", text)
        self.assertIn("estimated duration", text)
        self.assertIn("next run: noise-1", text)
        self.assertFalse(self.results.exists())

    def test_main_refuses_on_battery(self):
        with mock.patch.object(S, "BENCH_DIR", self.dir), \
                mock.patch.object(S, "game_mode_support", return_value=(False, "x")), \
                mock.patch.object(S, "power_state", return_value={"power_source": "Battery", "low_power_mode": "0"}), \
                mock.patch.object(S.subprocess, "Popen", side_effect=AssertionError("launched")), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(S.main([]), 2)

    def test_estimate_uses_measured_durations(self):
        e0 = S.estimate([], S.PlanContext())
        self.assertEqual(e0["run_min"], C.EST_RUN_MIN)
        recs = [{"run_id": "noise-1", "ok": True, "duration_s": 1200, "cooldown": {"waited_s": 300}}]
        e1 = S.estimate(recs, S.PlanContext())
        self.assertEqual((e1["run_min"], e1["cool_min"]), (20.0, 5.0))
        self.assertLessEqual(e1["runs"][0], e1["runs"][1])
        self.assertLessEqual(e1["hours"][1], e1["hours"][2])


class CollectFiles(TempBench):
    def test_only_new_benchmark_files(self):
        docs = self.dir / "docs"
        (docs / "Settings").mkdir(parents=True)
        (docs / "Benchmarks").mkdir()
        old = docs / "Benchmarks" / "Benchmark-old.txt"
        old.write_text("Average FPS: 1")
        os.utime(old, (0, 0))
        since = time.time() - 5
        (docs / "settings.xml").write_text("<x/>")
        (docs / "Settings" / "benchmark-cache.bin").write_text("x")
        (docs / "Benchmarks" / "Benchmark-new.txt").write_text("Average FPS: 61")
        (docs / "Benchmarks" / "FrameTimes-Pass0.txt").write_bytes("16.0\n".encode("utf-16"))
        run = self.dir / "run"
        (run / "raw").mkdir(parents=True)
        texts = S.collect_benchmark_files(run, since, docs)
        self.assertEqual(sorted(texts), ["Benchmarks__Benchmark-new.txt", "Benchmarks__FrameTimes-Pass0.txt"])
        self.assertEqual(texts["Benchmarks__FrameTimes-Pass0.txt"].strip(), "16.0")
        self.assertTrue((run / "raw" / "Benchmarks__Benchmark-new.txt").exists())


class Greedy(TempBench):
    def test_greedy_prefers_gain_per_visual_loss(self):
        runner = FakeRunner()
        S.sweep(self.dir, runner, S.PlanContext(), max_runs=3 + 27 + 27)
        recs = self.records()
        noise = S.noise_floor(recs)
        states = S.greedy_states(recs, noise)
        self.assertEqual(states[0].cuts, ())
        # Predicted fps rises and visual falls monotonically along the greedy path.
        for a, b in zip(states, states[1:]):
            self.assertGreater(b.predicted_avg, a.predicted_avg)
            self.assertLess(b.visual, a.visual)
        used = {c for s in states for c in s.cuts}
        self.assertNotIn("WaterQuality=1", used)  # within noise: never chosen
        # One level per factor in every state.
        for s in states:
            factors = [c.split("=")[0] for c in s.cuts]
            self.assertEqual(len(factors), len(set(factors)))


if __name__ == "__main__":
    unittest.main()
