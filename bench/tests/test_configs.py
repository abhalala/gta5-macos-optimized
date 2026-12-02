import re
import unittest

import sim
import configs as C

GTACTL_SRC = sim.S.GTACTL_SRC


class Configs(unittest.TestCase):
    def test_baseline_is_uncapped_max(self):
        self.assertEqual(C.BASE_PRESET, "max")
        self.assertEqual(C.BASELINE_OVERRIDES, {"VSync": "0", "FrameLimit": "0"})
        self.assertAlmostEqual(C.visual_score(C.BASELINE_OVERRIDES), 1.0)

    @unittest.skipUnless(GTACTL_SRC.exists(), "gtactl source not present")
    def test_max_preset_mirrors_gtactl(self):
        src = GTACTL_SRC.read_text()
        common = src[src.index("let common = vec!["): src.index("let dlss = [")]
        max_block = src[src.index('"max" =>'):]
        max_block = max_block[: max_block.index("],")]
        pairs = dict(re.findall(r'\("(\w+)",\s*"([^"]*)"\)', common + max_block))
        self.assertEqual(pairs, C.MAX_PRESET)

    def test_steps(self):
        steps = C.one_factor_steps()
        self.assertEqual(len(steps), 27)
        self.assertEqual(len({s.id for s in steps}), len(steps))
        for s in steps:
            for k, v in s.changes:
                q = C.level_quality(k, v)  # raises when outside the documented range
                self.assertLess(q, C.level_quality(k, C.MAX_PRESET[k]), s.id)
                self.assertLess(C.visual_score(C.overrides_for([s.id]), [s.id]), 1.0)

    def test_level_ranges(self):
        for key in ("ShadowQuality", "ReflectionQuality", "GrassQuality", "PostFX", "Shadow_SoftShadows"):
            self.assertEqual(C.SETTINGS[key].levels, ("0", "1", "2", "3"))
        for key in ("ShaderQuality", "WaterQuality", "ParticleQuality", "TextureQuality"):
            self.assertEqual(C.SETTINGS[key].levels, ("0", "1", "2"))
        with self.assertRaises(ValueError):
            C.level_quality("ShadowQuality", "4")

    def test_float_interpolation_and_monotonic(self):
        self.assertAlmostEqual(C.level_quality("LodScale", "0.7"), 0.75)
        self.assertAlmostEqual(C.level_quality("LodScale", "0.850000"), 0.875)
        deeper = C.visual_score(C.overrides_for(["ShadowQuality=1"]))
        shallower = C.visual_score(C.overrides_for(["ShadowQuality=2"]))
        self.assertLess(deeper, shallower)

    def test_placeholders_and_dimensions(self):
        self.assertEqual(C.UPSCALER_VARIANTS, [])
        self.assertEqual(C.GAME_MODE_VARIANTS, ["off", "on"])

    def test_config_key_ignores_run_conditions(self):
        a = C.overrides_for(["PostFX=2"])
        b = C.overrides_for(["PostFX=2"], C.CONFIRM_OVERRIDES)
        self.assertNotEqual(a, b)
        self.assertEqual(C.config_key(a), C.config_key(b))


if __name__ == "__main__":
    unittest.main()
