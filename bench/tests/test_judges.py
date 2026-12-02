import unittest

import sim  # noqa: F401
import configs as C
import judges as J


def cand(key, avg, p1=None, visual=1.0, watts=None, soak=(), confirm=None, frame_gen=False, p1_source="frametimes_p99"):
    return J.Candidate(
        config_key=key, cuts=(key,), overrides={}, visual=visual, frame_gen=frame_gen,
        uncapped_avgs=[avg], uncapped_p1=[p1 if p1 is not None else avg * 0.8], p1_sources={p1_source},
        watts=[watts] if watts is not None else [], confirm=confirm or {}, soak=list(soak),
    )


def verdict(c, judge, profile="max"):
    return judge(c, profile)


class Judges(unittest.TestCase):
    def test_smoothness_veto_and_min_source(self):
        self.assertTrue(verdict(cand("a", 60, p1=39.9), J.judge_smoothness).veto)
        self.assertFalse(verdict(cand("a", 60, p1=40.0), J.judge_smoothness).veto)
        v = verdict(cand("a", 60, p1=20, p1_source="min"), J.judge_smoothness)
        self.assertFalse(v.veto)
        self.assertIn("no veto", v.reason)

    def test_throughput_profiles(self):
        self.assertTrue(verdict(cand("a", 54.9), J.judge_throughput, "max").veto)
        self.assertFalse(verdict(cand("a", 55.0), J.judge_throughput, "max").veto)
        # Balanced judges sustained fps: the last warm soak run.
        c = cand("b", 70, soak=[70, 65, 59])
        self.assertFalse(verdict(c, J.judge_throughput, "max").veto)
        self.assertTrue(verdict(c, J.judge_throughput, "balanced").veto)
        self.assertFalse(verdict(cand("c", 70, soak=[70, 66, 61]), J.judge_throughput, "balanced").veto)

    def test_thermal(self):
        self.assertIsNone(verdict(cand("a", 60), J.judge_thermal).score)
        self.assertTrue(verdict(cand("a", 60, soak=[80, 70, 59]), J.judge_thermal).veto)  # 26% drop
        self.assertFalse(verdict(cand("a", 60, soak=[80, 70, 61]), J.judge_thermal).veto)

    def test_latency_only_for_frame_gen(self):
        self.assertIsNone(verdict(cand("a", 50), J.judge_latency).score)
        fg = cand("fg", 58, frame_gen=True)  # 29 rendered fps
        self.assertTrue(verdict(fg, J.judge_latency).veto)
        self.assertAlmostEqual(fg.avg_fps, 29.0)
        self.assertFalse(verdict(cand("fg", 62, frame_gen=True), J.judge_latency).veto)

    def test_borda_ranks_and_watts_tiebreak(self):
        a = cand("a", 70, p1=50, visual=0.9, watts=20)
        b = cand("b", 70, p1=50, visual=0.9, watts=15)
        vetoed = cand("v", 40)
        rows = J.council([a, b, vetoed], "max")
        self.assertEqual([r.candidate.config_key for r in rows], ["b", "a", "v"])
        self.assertEqual(rows[0].points, rows[1].points)
        self.assertTrue(rows[2].vetoed)
        self.assertIsNone(rows[2].rank)

    def test_borda_points(self):
        hi = cand("hi", 90, p1=70, visual=0.80)
        lo = cand("lo", 60, p1=45, visual=0.95)
        rows = {r.candidate.config_key: r for r in J.council([hi, lo], "max")}
        # hi wins smoothness and throughput (1 point each), lo wins visual; thermal/latency abstain.
        self.assertEqual(rows["hi"].points, 2.0)
        self.assertEqual(rows["lo"].points, 1.0)


class Winners(unittest.TestCase):
    def test_rules(self):
        base = cand("base", 50, visual=1.0)  # vetoed: below 55
        m = cand("m", 57, p1=45, visual=0.96)
        hot = cand("hot", 58, p1=45, visual=0.97, soak=[58, 50, 40])  # thermal veto
        b1 = cand("b1", 75, p1=55, visual=0.86, soak=[75, 72, 70], confirm={"off": [59.4, 59.2]})
        b2 = cand("b2", 90, p1=60, visual=0.80, soak=[90, 88, 86], confirm={"off": [59.6, 59.6]})  # < 0.85x
        b3 = cand("b3", 80, p1=58, visual=0.90, soak=[80, 76, 74], confirm={"off": [59.5, 58.0]})  # dips
        w = J.select_winners([base, m, hot, b1, b2, b3])
        # base fails throughput, hot fails thermal: m has the highest surviving visual score.
        self.assertEqual(w.optimized_max.config_key, "m")
        # Balanced: visual >= 0.85 * 0.96 drops b2; b3 dips below 59 at VSync on; m is below 60.
        self.assertEqual(w.optimized_balanced.config_key, "b1")
        self.assertEqual([c.config_key for c in w.max_ranking][:2], ["m", "b3"])

    def test_balanced_requires_visual_ratio_and_confirm(self):
        m = cand("m", 57, p1=45, visual=0.96)
        fast_ugly = cand("ugly", 95, p1=70, visual=0.80, soak=[95, 92, 90], confirm={"off": [59.8, 59.8]})
        ok = cand("ok", 72, p1=55, visual=0.83, soak=[72, 70, 68], confirm={"off": [59.3, 59.1]})
        unconfirmed = cand("unc", 85, p1=60, visual=0.90)
        w = J.select_winners([m, fast_ugly, ok, unconfirmed])
        self.assertEqual(w.optimized_max.config_key, "m")
        self.assertEqual(w.optimized_balanced.config_key, "ok")
        provisional = J.select_winners([m, fast_ugly, ok, unconfirmed], require_confirm=False)
        self.assertEqual(provisional.optimized_balanced.config_key, "unc")


class Aggregation(unittest.TestCase):
    def rec(self, rid, phase, avg, cuts=(), vsync="0", **kw):
        ov = C.overrides_for(cuts, {"VSync": vsync, "FrameLimit": "0"})
        return {"run_id": rid, "phase": phase, "ok": True, "cuts": list(cuts), "overrides": ov,
                "config_key": C.config_key(ov), "metrics": {"avg_fps": avg, "p1_low": avg * 0.8,
                                                            "p1_source": "frametimes_p99"},
                "power": {"pkg_w_avg": 20.0}, **kw}

    def test_grouping(self):
        cuts = ("PostFX=2",)
        records = [
            self.rec("one-PostFX=2-1", "one", 60, cuts),
            self.rec("one-PostFX=2-2", "one", 62, cuts),
            self.rec("confirm-x-off-1", "confirm", 59.5, cuts, "1", game_mode="off"),
            self.rec("confirm-x-on-1", "confirm", 59.9, cuts, "1", game_mode="on"),
            self.rec("soak-x-a1-0", "soak", 61, cuts, soak_group=1, soak_index=0),
            self.rec("soak-x-a1-1", "soak", 58, cuts, soak_group=1, soak_index=1),  # incomplete group
            self.rec("soak-x-a2-0", "soak", 63, cuts, soak_group=2, soak_index=0),
            self.rec("soak-x-a2-1", "soak", 60, cuts, soak_group=2, soak_index=1),
            self.rec("soak-x-a2-2", "soak", 57, cuts, soak_group=2, soak_index=2),
            dict(self.rec("one-x-bad", "one", 10, cuts), ok=False),
        ]
        (c,) = J.candidates_from_results(records)
        self.assertEqual(c.avg_fps, 61.0)
        self.assertEqual(c.confirm, {"off": [59.5], "on": [59.9]})
        self.assertEqual(c.soak, [63, 60, 57])
        self.assertAlmostEqual(c.soak_drop, 6 / 63)
        self.assertEqual(c.sustained_fps, 57)
        self.assertEqual(c.pkg_watts, 20.0)


if __name__ == "__main__":
    unittest.main()
