"""Sweep definition for the GTA V Enhanced preset search.

Everything a reader needs to reproduce or dispute the result lives here: the
baseline, the one-factor steps, the visual weights and the judge thresholds.
The values in MAX_PRESET mirror `preset("max")` in gtactl/src/main.rs; a unit
test checks that they stay in sync.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

# ---------------------------------------------------------------- baseline

BASE_PRESET = "max"

# gtactl `max` (raster maximum, no ray tracing). Values exactly as gtactl writes them.
MAX_PRESET: dict[str, str] = {
    "VSync": "1",
    "FrameLimit": "0",
    "Windowed": "2",
    "AnisotropicFiltering": "16",
    "Raytracing_Enabled": "false",
    "MotionBlurStrength": "0.000000",
    "PauseOnFocusLoss": "0",
    "ResScalingType": "0",
    "FrameGenType": "0",
    "TextureQuality": "2",
    "ShaderQuality": "2",
    "ShadowQuality": "3",
    "Shadow_SoftShadows": "3",
    "ReflectionQuality": "3",
    "WaterQuality": "2",
    "ParticleQuality": "2",
    "GrassQuality": "3",
    "PostFX": "3",
    "LodScale": "1.000000",
    "MaxLodScale": "1.000000",
    "CityDensity": "1.000000",
    "PedVarietyMultiplier": "1.000000",
    "VehicleVarietyMultiplier": "1.000000",
    "Lighting_FogVolumes": "true",
}

# The sweep runs uncapped so gains above 60 fps are measurable.
BASELINE_OVERRIDES: dict[str, str] = {"VSync": "0", "FrameLimit": "0"}

# Confirm runs use VSync on (what the player actually sees on the 60 Hz panel).
CONFIRM_OVERRIDES: dict[str, str] = {"VSync": "1", "FrameLimit": "0"}

# Keys that describe the run conditions, not the visual configuration.
RUN_CONDITION_KEYS = frozenset({"VSync", "FrameLimit"})

# ---------------------------------------------------------------- settings, levels, visual weights


@dataclass(frozen=True)
class Setting:
    """One graphics setting: ordered levels (worst -> best), perceived quality per level, weight.

    `quality[i]` is the fraction of this setting's visual contribution kept at `levels[i]`.
    `weight` is how much the setting matters to the overall look. Both are judgment calls,
    published so readers can substitute their own.
    """

    levels: tuple[str, ...]
    quality: tuple[float, ...]
    weight: float
    kind: str = "int"  # int | float | bool


def _f(x: float) -> str:
    return f"{x:.6f}"


SETTINGS: dict[str, Setting] = {
    # Integer quality levels; ranges follow gtactl's presets (Shadow/Reflection/Grass/PostFX 0-3,
    # Shader/Water/Particle/Texture 0-2; soft shadows 0-3 as in gtactl max=3, city=1).
    "ShadowQuality": Setting(("0", "1", "2", "3"), (0.0, 0.45, 0.75, 1.0), 3.0),
    "Shadow_SoftShadows": Setting(("0", "1", "2", "3"), (0.0, 0.5, 0.8, 1.0), 1.5),
    "ReflectionQuality": Setting(("0", "1", "2", "3"), (0.0, 0.5, 0.8, 1.0), 2.0),
    "GrassQuality": Setting(("0", "1", "2", "3"), (0.0, 0.45, 0.75, 1.0), 1.5),
    "PostFX": Setting(("0", "1", "2", "3"), (0.0, 0.5, 0.8, 1.0), 1.5),
    "ShaderQuality": Setting(("0", "1", "2"), (0.0, 0.6, 1.0), 2.5),
    "WaterQuality": Setting(("0", "1", "2"), (0.0, 0.65, 1.0), 1.0),
    "ParticleQuality": Setting(("0", "1", "2"), (0.0, 0.65, 1.0), 1.0),
    "TextureQuality": Setting(("0", "1", "2"), (0.0, 0.6, 1.0), 3.0),  # scored, not swept (VRAM, not GPU time)
    # Distance / density sliders.
    "LodScale": Setting((_f(0.0), _f(0.5), _f(0.7), _f(1.0)), (0.0, 0.45, 0.75, 1.0), 2.0, "float"),
    "MaxLodScale": Setting((_f(0.0), _f(0.5), _f(1.0)), (0.0, 0.6, 1.0), 1.0, "float"),
    "CityDensity": Setting((_f(0.0), _f(0.5), _f(0.7), _f(1.0)), (0.0, 0.55, 0.8, 1.0), 1.0, "float"),
    "PedVarietyMultiplier": Setting((_f(0.0), _f(0.5), _f(0.7), _f(1.0)), (0.0, 0.6, 0.85, 1.0), 0.5, "float"),
    "VehicleVarietyMultiplier": Setting((_f(0.0), _f(0.5), _f(0.7), _f(1.0)), (0.0, 0.6, 0.85, 1.0), 0.5, "float"),
    "Lighting_FogVolumes": Setting(("false", "true"), (0.0, 1.0), 1.0, "bool"),
}


def level_quality(key: str, value: str) -> float:
    """Quality fraction kept by `key` at `value`; floats between listed levels interpolate."""
    s = SETTINGS[key]
    if s.kind == "float":
        x = float(value)
        pts = sorted(zip((float(v) for v in s.levels), s.quality))
        if x <= pts[0][0]:
            return pts[0][1]
        for (x0, q0), (x1, q1) in zip(pts, pts[1:]):
            if x <= x1:
                return q0 + (q1 - q0) * (x - x0) / (x1 - x0)
        return pts[-1][1]
    v = value.strip().lower() if s.kind == "bool" else str(int(value))
    if v not in s.levels:
        raise ValueError(f"{key}={value} is outside levels {s.levels}")
    return s.quality[s.levels.index(v)]


def full_settings(overrides: dict[str, str]) -> dict[str, str]:
    merged = dict(MAX_PRESET)
    merged.update(overrides)
    return merged


# ---------------------------------------------------------------- one-factor steps


@dataclass(frozen=True)
class Step:
    """A cut from the baseline. `factor` groups steps that move the same knob (one level per factor).

    `frame_gen` marks configs whose reported fps include generated frames.
    `visual_factor` multiplies the visual score for changes the per-setting table cannot express
    (render-resolution upscaling).
    """

    id: str
    factor: str
    changes: tuple[tuple[str, str], ...]
    frame_gen: bool = False
    visual_factor: float = 1.0

    @property
    def changes_dict(self) -> dict[str, str]:
        return dict(self.changes)


def _step(key: str, value: str) -> Step:
    return Step(id=f"{key}={value}", factor=key, changes=((key, value),))


# (key, values to try, in sweep order). "Down one or two levels" from the max preset.
ONE_FACTOR_LEVELS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("ShadowQuality", ("2", "1")),
    ("Shadow_SoftShadows", ("2", "1")),
    ("ReflectionQuality", ("2", "1")),
    ("GrassQuality", ("2", "1")),
    ("PostFX", ("2", "1")),
    ("ShaderQuality", ("1", "0")),
    ("WaterQuality", ("1", "0")),
    ("ParticleQuality", ("1", "0")),
    ("LodScale", (_f(0.7), _f(0.5))),
    ("MaxLodScale", (_f(0.5), _f(0.0))),
    ("CityDensity", (_f(0.7), _f(0.5))),
    ("PedVarietyMultiplier", (_f(0.7), _f(0.5))),
    ("VehicleVarietyMultiplier", (_f(0.7), _f(0.5))),
    ("Lighting_FogVolumes", ("false",)),
)

# Upscaler / frame-generation dimensions. Each entry is a Step whose `changes` set the game's
# upscaler keys (e.g. ResScalingType, fsr3Quality, FrameGenType); entries are added once the
# enum values are confirmed on this build. Frame-gen entries must set frame_gen=True.
UPSCALER_VARIANTS: list[Step] = []


def one_factor_steps() -> list[Step]:
    steps = [_step(k, v) for k, values in ONE_FACTOR_LEVELS for v in values]
    steps.extend(UPSCALER_VARIANTS)
    return steps


def steps_by_id() -> dict[str, Step]:
    return {s.id: s for s in one_factor_steps()}


def overrides_for(cuts: list[str] | tuple[str, ...], conditions: dict[str, str] | None = None) -> dict[str, str]:
    """Run overrides for a set of cut ids on top of the baseline conditions."""
    table = steps_by_id()
    out = dict(BASELINE_OVERRIDES if conditions is None else conditions)
    for cid in cuts:
        out.update(table[cid].changes_dict)
    return out


def config_key(overrides: dict[str, str]) -> str:
    """Stable id of the visual configuration (run-condition keys excluded)."""
    visual = {k: v for k, v in sorted(overrides.items()) if k not in RUN_CONDITION_KEYS}
    return hashlib.sha256(json.dumps(visual, sort_keys=True).encode()).hexdigest()[:10]


def visual_score(overrides: dict[str, str], cuts: list[str] | tuple[str, ...] = ()) -> float:
    """Weighted visual quality in [0, 1]; the max preset scores 1.0."""
    full = full_settings(overrides)
    total = sum(s.weight for s in SETTINGS.values())
    kept = sum(s.weight * level_quality(k, full[k]) for k, s in SETTINGS.items())
    score = kept / total
    table = steps_by_id()
    for cid in cuts:
        if cid in table:
            score *= table[cid].visual_factor
    return score


def is_frame_gen(cuts: list[str] | tuple[str, ...]) -> bool:
    table = steps_by_id()
    return any(table[c].frame_gen for c in cuts if c in table)


# ---------------------------------------------------------------- sweep and judge parameters

NOISE_RUNS = 3  # baseline repetitions for the noise floor
NOISE_MIN_REL = 0.02  # noise is never assumed below 2% of baseline fps (benchmark granularity)
REPEAT_WITHIN_NOISE_X = 2.0  # one-factor run is repeated when |delta| <= 2x noise
MAX_ATTEMPTS = 2  # a failed run id is retried once

# Combine phase: greedy prefixes are predicted with an additive frame-time model, then measured.
COMBINE_TARGETS: dict[str, dict[str, float]] = {
    # Uncapped targets the greedy search aims for (judge vetoes are applied separately).
    "optimized_max": {"avg_fps": 55.0, "p1_low": 40.0},
    # 10% headroom over 60 so a warm machine with VSync on still holds 60.
    "optimized_balanced": {"avg_fps": 66.0, "p1_low": 45.0},
}
COMBINE_MAX_MEASURED = 4  # measured prefixes per target before giving up

# Confirm phase.
FINALISTS_PER_TARGET = 1
CONFIRM_REPEATS = 2  # VSync=1 runs per finalist for the default game-mode variant
SOAK_RUNS = 3  # back-to-back uncapped runs; the first starts cool, the rest without cooldown
CONFIRM_MAX_FINALIST_TRIES = 3  # walk down the ranking if a finalist fails confirmation

# Environment dimension, used only in the confirm phase. The first entry is the default launch
# path (CONFIRM_REPEATS runs and the soak); every other variant gets one confirm run.
GAME_MODE_VARIANTS: list[str] = ["off", "on"]

# Judges.
SMOOTHNESS_VETO_P1 = 40.0
THROUGHPUT_VETO = {"max": 55.0, "balanced": 60.0}
THERMAL_VETO_DROP = 0.25
LATENCY_VETO_REAL_FPS = 30.0
BALANCED_VISUAL_RATIO = 0.85
BALANCED_CONFIRM_MIN_AVG = 59.0

# Timing.
RUN_TIMEOUT_S = 40 * 60
COOLDOWN_FIXED_S = 10 * 60
COOLDOWN_MAX_S = 20 * 60
COOLDOWN_DELTA_C = 3.0
IDLE_BASELINE_S = 60
EST_RUN_MIN = 9.0  # boot + Steam settle + load + one benchmark iteration (used until runs exist)
