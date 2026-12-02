"""Council of independent judges and the winner rules.

Each judge looks at one property of a candidate configuration and returns a score in [0, 1]
(or None to abstain) plus a veto with a reason. Non-vetoed candidates are ranked per judge and
the ranks are summed Borda-style; ties go to the lower package power.

All fps numbers judged here are *rendered* fps: for frame-generation configs the reported fps is
halved before scoring, so generated frames never buy a better score.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field

import configs as C

# ---------------------------------------------------------------- candidates


@dataclass
class Candidate:
    config_key: str
    cuts: tuple[str, ...]
    overrides: dict[str, str]  # visual overrides only (no VSync/FrameLimit)
    visual: float
    frame_gen: bool = False
    uncapped_avgs: list[float] = field(default_factory=list)
    uncapped_p1: list[float] = field(default_factory=list)
    p1_sources: set[str] = field(default_factory=set)
    watts: list[float] = field(default_factory=list)
    confirm: dict[str, list[float]] = field(default_factory=dict)  # game-mode variant -> VSync=1 avgs
    soak: list[float] = field(default_factory=list)  # latest complete soak group, in order

    @property
    def fg_divisor(self) -> float:
        return 2.0 if self.frame_gen else 1.0

    @property
    def avg_fps(self) -> float | None:
        return statistics.fmean(self.uncapped_avgs) / self.fg_divisor if self.uncapped_avgs else None

    @property
    def p1_low(self) -> float | None:
        return statistics.fmean(self.uncapped_p1) / self.fg_divisor if self.uncapped_p1 else None

    @property
    def pkg_watts(self) -> float | None:
        return statistics.fmean(self.watts) if self.watts else None

    @property
    def soak_drop(self) -> float | None:
        if len(self.soak) < 2 or self.soak[0] <= 0:
            return None
        return max(0.0, (self.soak[0] - self.soak[-1]) / self.soak[0])

    @property
    def sustained_fps(self) -> float | None:
        """Last warm soak run (rendered fps); falls back to the cool uncapped mean."""
        if len(self.soak) >= 2:
            return self.soak[-1] / self.fg_divisor
        return self.avg_fps

    @property
    def sustained_measured(self) -> bool:
        return len(self.soak) >= 2

    def confirm_min(self, variant: str | None = None) -> float | None:
        variant = variant or C.GAME_MODE_VARIANTS[0]
        vals = self.confirm.get(variant, [])
        return min(vals) / self.fg_divisor if vals else None

    @property
    def label(self) -> str:
        return "baseline" if not self.cuts else ", ".join(self.cuts)


def _metric(rec: dict, key: str):
    m = rec.get("metrics") or {}
    return m.get(key)


def candidates_from_results(records: list[dict]) -> list[Candidate]:
    """Group successful runs by visual configuration."""
    by_key: dict[str, Candidate] = {}
    soak_groups: dict[tuple[str, int], list[dict]] = {}
    for r in records:
        if not r.get("ok") or _metric(r, "avg_fps") is None:
            continue
        cuts = tuple(r.get("cuts") or ())
        overrides = {k: v for k, v in (r.get("overrides") or {}).items() if k not in C.RUN_CONDITION_KEYS}
        key = r.get("config_key") or C.config_key(overrides)
        c = by_key.get(key)
        if c is None:
            c = by_key[key] = Candidate(
                config_key=key,
                cuts=cuts,
                overrides=overrides,
                visual=C.visual_score(overrides, cuts),
                frame_gen=C.is_frame_gen(cuts),
            )
        phase = r.get("phase")
        avg = float(_metric(r, "avg_fps"))
        if phase == "soak":
            soak_groups.setdefault((key, int(r.get("soak_group") or 0)), []).append(r)
            continue
        if phase == "confirm":
            c.confirm.setdefault(r.get("game_mode") or C.GAME_MODE_VARIANTS[0], []).append(avg)
            continue
        if str((r.get("overrides") or {}).get("VSync", "0")) != "0":
            continue
        c.uncapped_avgs.append(avg)
        if _metric(r, "p1_low") is not None:
            c.uncapped_p1.append(float(_metric(r, "p1_low")))
            c.p1_sources.add(str(_metric(r, "p1_source")))
        w = (r.get("power") or {}).get("pkg_w_avg")
        if w is not None:
            c.watts.append(float(w))
    for (key, _group), runs in sorted(soak_groups.items(), key=lambda kv: kv[0]):
        runs.sort(key=lambda r: int(r.get("soak_index", 0)))
        if len(runs) >= C.SOAK_RUNS and [int(r.get("soak_index", 0)) for r in runs[: C.SOAK_RUNS]] == list(
            range(C.SOAK_RUNS)
        ):
            # Later groups (higher attempt numbers sort later) replace earlier ones.
            by_key[key].soak = [float(_metric(r, "avg_fps")) for r in runs[: C.SOAK_RUNS]]
    return list(by_key.values())


# ---------------------------------------------------------------- judges


@dataclass
class Verdict:
    judge: str
    score: float | None  # None = abstain
    veto: bool
    reason: str


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def judge_smoothness(c: Candidate, profile: str) -> Verdict:
    p1 = c.p1_low
    if p1 is None:
        return Verdict("smoothness", None, False, "no 1% low measured")
    score = _clamp(p1 / 60.0)
    if c.p1_sources and c.p1_sources <= {"min"}:
        # A single-frame minimum includes scene-cut hitches; score it but do not veto on it.
        return Verdict("smoothness", score, False, f"min fps {p1:.1f} (no percentile data; no veto)")
    if p1 < C.SMOOTHNESS_VETO_P1:
        return Verdict("smoothness", score, True, f"1% low {p1:.1f} < {C.SMOOTHNESS_VETO_P1:.0f}")
    return Verdict("smoothness", score, False, f"1% low {p1:.1f}")


def judge_throughput(c: Candidate, profile: str) -> Verdict:
    limit = C.THROUGHPUT_VETO[profile]
    fps = c.avg_fps if profile == "max" else c.sustained_fps
    if fps is None:
        return Verdict("throughput", None, False, "no fps measured")
    what = "avg" if profile == "max" else ("sustained" if c.sustained_measured else "avg (soak pending)")
    score = _clamp(fps / (limit * 1.5))
    if fps < limit:
        return Verdict("throughput", score, True, f"{what} {fps:.1f} < {limit:.0f}")
    return Verdict("throughput", score, False, f"{what} {fps:.1f}")


def judge_visual(c: Candidate, profile: str) -> Verdict:
    return Verdict("visual", c.visual, False, f"visual {c.visual:.3f}")


def judge_thermal(c: Candidate, profile: str) -> Verdict:
    drop = c.soak_drop
    if drop is None:
        return Verdict("thermal", None, False, "no soak")
    score = _clamp(1.0 - drop / (2 * C.THERMAL_VETO_DROP))
    if drop > C.THERMAL_VETO_DROP:
        return Verdict("thermal", score, True, f"soak drop {drop:.0%} > {C.THERMAL_VETO_DROP:.0%}")
    return Verdict("thermal", score, False, f"soak drop {drop:.0%}")


def judge_latency(c: Candidate, profile: str) -> Verdict:
    if not c.frame_gen:
        return Verdict("latency", None, False, "no frame generation")
    real = c.avg_fps
    if real is None:
        return Verdict("latency", None, False, "no fps measured")
    score = _clamp((real - C.LATENCY_VETO_REAL_FPS) / C.LATENCY_VETO_REAL_FPS)
    if real < C.LATENCY_VETO_REAL_FPS:
        return Verdict("latency", score, True, f"rendered fps {real:.1f} < {C.LATENCY_VETO_REAL_FPS:.0f}")
    return Verdict("latency", score, False, f"rendered fps {real:.1f}")


JUDGES = (judge_smoothness, judge_throughput, judge_visual, judge_thermal, judge_latency)


@dataclass
class CouncilRow:
    candidate: Candidate
    verdicts: list[Verdict]
    points: float = 0.0
    rank: int | None = None

    @property
    def vetoed(self) -> bool:
        return any(v.veto for v in self.verdicts)

    @property
    def veto_reasons(self) -> list[str]:
        return [f"{v.judge}: {v.reason}" for v in self.verdicts if v.veto]


def _watts_key(c: Candidate) -> float:
    return c.pkg_watts if c.pkg_watts is not None else float("inf")


def council(candidates: list[Candidate], profile: str) -> list[CouncilRow]:
    """Judge every candidate; Borda-rank the non-vetoed ones. Returns rows sorted best first."""
    rows = [CouncilRow(c, [j(c, profile) for j in JUDGES]) for c in candidates]
    live = [r for r in rows if not r.vetoed]
    n = len(live)
    for ji in range(len(JUDGES)):
        scored = [r for r in live if r.verdicts[ji].score is not None]
        if not scored:
            continue
        scored.sort(key=lambda r: r.verdicts[ji].score, reverse=True)
        # Borda points n-1 .. 0, ties share the mean of their positions.
        i = 0
        assigned: dict[int, float] = {}
        while i < len(scored):
            j = i
            while j + 1 < len(scored) and scored[j + 1].verdicts[ji].score == scored[i].verdicts[ji].score:
                j += 1
            pts = statistics.fmean((n - 1 - k) for k in range(i, j + 1))
            for k in range(i, j + 1):
                assigned[id(scored[k])] = pts
            i = j + 1
        # An abstaining judge gives the mean of the points it handed out (neutral).
        neutral = statistics.fmean(assigned.values())
        for r in live:
            r.points += assigned.get(id(r), neutral)
    live.sort(key=lambda r: (-r.points, _watts_key(r.candidate)))
    for i, r in enumerate(live, 1):
        r.rank = i
    vetoed = [r for r in rows if r.vetoed]
    return live + vetoed


# ---------------------------------------------------------------- winners


@dataclass
class Winners:
    optimized_max: Candidate | None
    optimized_balanced: Candidate | None
    notes: list[str] = field(default_factory=list)
    max_ranking: list[Candidate] = field(default_factory=list)
    balanced_ranking: list[Candidate] = field(default_factory=list)


def rank_max(candidates: list[Candidate]) -> list[Candidate]:
    rows = council(candidates, "max")
    live = [r for r in rows if not r.vetoed]
    live.sort(key=lambda r: (-round(r.candidate.visual, 6), r.rank, _watts_key(r.candidate)))
    return [r.candidate for r in live]


def rank_balanced(candidates: list[Candidate], max_visual: float, require_confirm: bool) -> list[Candidate]:
    rows = council(candidates, "balanced")
    out = []
    for r in rows:
        c = r.candidate
        if r.vetoed or c.visual < C.BALANCED_VISUAL_RATIO * max_visual - 1e-9:
            continue
        if require_confirm:
            held = c.confirm_min()
            if held is None or held < C.BALANCED_CONFIRM_MIN_AVG:
                continue
        out.append(r)
    out.sort(key=lambda r: (-(r.candidate.sustained_fps or 0.0), _watts_key(r.candidate), r.rank))
    return [r.candidate for r in out]


def select_winners(candidates: list[Candidate], require_confirm: bool = True) -> Winners:
    """optimized_max: highest visual with no max-profile veto.
    optimized_balanced: highest sustained fps among balanced-profile survivors with
    visual >= 0.85 x optimized_max and (when require_confirm) confirm runs holding >= 59 fps.
    """
    notes = []
    max_rank = rank_max(candidates)
    best_max = max_rank[0] if max_rank else None
    if best_max is None:
        notes.append("no candidate passed the max-profile council")
    max_visual = best_max.visual if best_max else 1.0
    bal_rank = rank_balanced(candidates, max_visual, require_confirm)
    best_bal = bal_rank[0] if bal_rank else None
    if best_bal is None:
        notes.append(
            "no candidate met the balanced rules"
            + (" (confirm runs at VSync on must hold >= 59 fps)" if require_confirm else "")
        )
    if best_max is not None and not best_max.sustained_measured:
        notes.append("optimized_max has no soak data yet (thermal judge abstained)")
    if best_bal is not None and not best_bal.sustained_measured:
        notes.append("optimized_balanced sustained fps is the cool uncapped mean (no soak yet)")
    return Winners(best_max, best_bal, notes, max_rank, bal_rank)
