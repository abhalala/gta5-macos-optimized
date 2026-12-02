"""Synthetic machine for offline tests: a fake Runner with a frame-time model (no GTA, no gtactl)."""

from __future__ import annotations

import hashlib
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import configs as C  # noqa: E402
import sweep as S  # noqa: E402

BASE_FT = 20.0  # 50 fps at max
SAVINGS_MS = {
    "ShadowQuality=2": 1.5, "ShadowQuality=1": 2.5,
    "Shadow_SoftShadows=2": 0.8, "Shadow_SoftShadows=1": 1.2,
    "ReflectionQuality=2": 1.0, "ReflectionQuality=1": 1.8,
    "GrassQuality=2": 1.2, "GrassQuality=1": 2.0,
    "PostFX=2": 0.5, "PostFX=1": 0.9,
    "ShaderQuality=1": 1.0, "ShaderQuality=0": 1.6,
    "WaterQuality=1": 0.1, "WaterQuality=0": 0.2,
    "ParticleQuality=1": 0.1, "ParticleQuality=0": 0.2,
    "LodScale=0.700000": 1.0, "LodScale=0.500000": 1.6,
    "MaxLodScale=0.500000": 0.8, "MaxLodScale=0.000000": 1.4,
    "CityDensity=0.700000": 0.05, "CityDensity=0.500000": 0.1,
    "Lighting_FogVolumes=false": 0.6,
}


def jitter(run_id: str) -> float:
    return (int(hashlib.sha256(run_id.encode()).hexdigest()[:4], 16) / 0xFFFF - 0.5) * 0.6  # +-0.3 fps


def model_fps(overrides: dict[str, str]) -> float:
    ft = BASE_FT
    for k, v in overrides.items():
        if k in C.RUN_CONDITION_KEYS or C.MAX_PRESET.get(k) == v:
            continue
        ft -= SAVINGS_MS.get(f"{k}={v}", 0.0)
    return 1000.0 / ft


class FakeRunner:
    def __init__(self, soak_drop_per_run: float = 0.03, fail_ids: set[str] | None = None,
                 interrupt_at: str | None = None, game_mode_supported: bool = False):
        self.executed: list[S.RunSpec] = []
        self.soak_drop = soak_drop_per_run
        self.fail_ids = fail_ids or set()
        self.interrupt_at = interrupt_at
        self.aborted = False
        self.downs = 0
        self.supported = game_mode_supported

    def execute(self, spec: S.RunSpec) -> dict:
        if spec.run_id == self.interrupt_at:
            raise KeyboardInterrupt
        self.executed.append(spec)
        ov = spec.overrides
        fps = model_fps(ov) + jitter(spec.run_id)
        if spec.phase == "soak":
            fps *= 1 - self.soak_drop * (spec.soak_index or 0)
        if ov.get("VSync") == "1":
            fps = min(60.0, fps) * 0.99
        failed = spec.run_id in self.fail_ids
        variant = S.launch_variant(spec.game_mode, self.supported)
        metrics = None if failed else {"avg_fps": fps, "p1_low": fps * 0.75, "p1_source": "frametimes_p99",
                                       "warnings": []}
        return {
            "run_id": spec.run_id, "phase": spec.phase, "target": spec.target, "cuts": list(spec.cuts),
            "overrides": ov, "config_key": spec.config_key, "visual": C.visual_score(ov, spec.cuts),
            "game_mode": variant["variant"], "launch_variant": variant, "soak_group": spec.soak_group,
            "soak_index": spec.soak_index, "ended_ts": time.time(), "duration_s": 540.0,
            "cooldown": {"method": "fixed", "waited_s": 600.0 if spec.cooldown else 0.0},
            "exit_code": 1 if failed else 0, "timed_out": False, "ok": not failed, "metrics": metrics,
            "power": {"pkg_w_avg": 15 + fps * 0.1}, "power_source": "AC", "low_power_mode": "0",
        }

    def abort(self) -> None:
        self.aborted = True

    def down(self) -> None:
        self.downs += 1
