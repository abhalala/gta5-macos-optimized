#!/usr/bin/env python3
"""Resumable benchmark sweep for GTA V Enhanced on one Mac.

Phases
  a. noise   baseline (gtactl max, VSync=0) x NOISE_RUNS
  b. one     each one-factor cut x1; repeated once when |delta| <= 2x noise
  c. combo   greedy cuts ranked by fps gain per visual loss, measured until each target is met
  d. confirm finalists at VSync=1 (per game-mode variant) plus a warm soak (back-to-back, no cooldown)

Every run: power check, cooldown, `gtactl bench max 1 K=V ...` under a timeout with powermetrics
sampling in parallel, `gtactl down`, raw files copied to runs/<run_id>/, one JSON line appended to
results.jsonl. The next run is always recomputed from results.jsonl, so an interrupted sweep
resumes where it stopped.

  python3 sweep.py --dry-run     print the plan and estimated duration, launch nothing
  python3 sweep.py               run (foreground; detach with nohup for long sweeps)
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import platform
import shutil
import signal
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import configs as C
import judges as J
from parsing import parse_powermetrics, parse_run_files, power_summary

BENCH_DIR = Path(__file__).resolve().parent
GTACTL = os.environ.get("GTACTL", str(Path.home() / ".local/bin/gtactl"))
GTACTL_SRC = BENCH_DIR.parent / "gtactl/src/main.rs"
SILO = Path.home() / "Library/Application Support/Silo"
DOCS_DIR = SILO / "SteamBottle/drive_c/users/crossover/Documents/Rockstar Games/GTAV Enhanced"
POWERMETRICS = "/usr/bin/powermetrics"
PM_SAMPLERS = (["smc", "cpu_power", "gpu_power", "thermal"], ["cpu_power", "gpu_power", "thermal"])
SOAK_RESUME_GAP_S = 5 * 60  # a soak member may follow the previous one only this soon


class SweepStop(Exception):
    """Stop the sweep cleanly (resumable)."""


def log(msg: str) -> None:
    print(f"[{dt.datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


# ---------------------------------------------------------------- results store


def load_results(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # a line cut off by a crash; the run is redone
    return out


def append_result(path: Path, record: dict) -> None:
    with path.open("a") as f:
        f.write(json.dumps(record, sort_keys=True) + "\n")


# ---------------------------------------------------------------- run specs


@dataclass(frozen=True)
class RunSpec:
    run_id: str
    phase: str
    cuts: tuple[str, ...] = ()
    conditions: tuple[tuple[str, str], ...] = tuple(C.BASELINE_OVERRIDES.items())
    cooldown: bool = True
    game_mode: str | None = None
    soak_group: int | None = None
    soak_index: int | None = None
    target: str | None = None

    @property
    def overrides(self) -> dict[str, str]:
        return C.overrides_for(self.cuts, dict(self.conditions))

    @property
    def config_key(self) -> str:
        return C.config_key(self.overrides)

    def gtactl_args(self, variant_args: list[str]) -> list[str]:
        return ["bench", C.BASE_PRESET, "1", *variant_args, *(f"{k}={v}" for k, v in self.overrides.items())]


@dataclass
class PlanContext:
    game_mode_supported: bool = False
    game_mode_reason: str = ""
    now: float = field(default_factory=time.time)


def _ok(records: list[dict], run_id: str) -> dict | None:
    for r in records:
        if r.get("run_id") == run_id and r.get("ok"):
            return r
    return None


def _attempts(records: list[dict], run_id: str) -> int:
    return sum(1 for r in records if r.get("run_id") == run_id)


def _needed(records: list[dict], run_id: str) -> bool:
    return _ok(records, run_id) is None and _attempts(records, run_id) < C.MAX_ATTEMPTS


def _avg(r: dict) -> float | None:
    return (r.get("metrics") or {}).get("avg_fps")


# ---------------------------------------------------------------- statistics shared with report.py


@dataclass
class Noise:
    runs: list[float]
    mean: float
    stdev: float
    range: float
    noise_fps: float

    @property
    def rel(self) -> float:
        return self.noise_fps / self.mean if self.mean else 0.0


def noise_floor(records: list[dict]) -> Noise | None:
    vals = [_avg(r) for r in records if r.get("phase") == "noise" and r.get("ok") and _avg(r) is not None]
    if len(vals) < 2:
        return None
    mean = statistics.fmean(vals)
    rng = max(vals) - min(vals)
    return Noise(vals, mean, statistics.stdev(vals), rng, max(rng, C.NOISE_MIN_REL * mean))


def baseline_p1(records: list[dict]) -> float | None:
    vals = [
        (r["metrics"] or {}).get("p1_low")
        for r in records
        if r.get("phase") == "noise" and r.get("ok") and (r.get("metrics") or {}).get("p1_low") is not None
    ]
    return statistics.fmean(vals) if vals else None


@dataclass
class StepResult:
    step: C.Step
    avgs: list[float]
    p1s: list[float]
    p1_sources: set[str]
    delta: float  # rendered fps vs baseline mean
    significant: bool
    visual_loss: float

    @property
    def avg(self) -> float:
        return statistics.fmean(self.avgs)

    @property
    def p1(self) -> float | None:
        return statistics.fmean(self.p1s) if self.p1s else None


def step_results(records: list[dict], noise: Noise) -> dict[str, StepResult]:
    out = {}
    for step in C.one_factor_steps():
        runs = [
            _ok(records, f"one-{step.id}-{i}") for i in (1, 2)
        ]
        runs = [r for r in runs if r is not None and _avg(r) is not None]
        if not runs:
            continue
        div = 2.0 if step.frame_gen else 1.0
        avgs = [_avg(r) / div for r in runs]
        p1s = [r["metrics"]["p1_low"] / div for r in runs if r["metrics"].get("p1_low") is not None]
        delta = statistics.fmean(avgs) - noise.mean
        vis = C.visual_score(C.overrides_for([step.id]), [step.id])
        out[step.id] = StepResult(
            step,
            avgs,
            p1s,
            {str(r["metrics"].get("p1_source")) for r in runs},
            delta,
            abs(delta) > noise.noise_fps,
            1.0 - vis,
        )
    return out


# ---------------------------------------------------------------- greedy combination


@dataclass
class GreedyState:
    cuts: tuple[str, ...]
    predicted_avg: float
    predicted_p1: float | None
    visual: float


def greedy_states(records: list[dict], noise: Noise) -> list[GreedyState]:
    """Greedy sequence of cut sets, each adding (or deepening) the cut with the best marginal
    fps gain per marginal visual loss. Only cuts whose gain clears the noise floor are eligible.
    Combined fps is predicted by adding per-cut frame-time savings."""
    results = step_results(records, noise)
    base_ft = 1000.0 / noise.mean
    bp1 = baseline_p1(records)
    eligible = {sid: r for sid, r in results.items() if r.significant and r.delta > 0}
    order = [s.id for s in C.one_factor_steps()]
    current: dict[str, str] = {}  # factor -> step id

    def predict(cuts: list[str]) -> tuple[float, float | None]:
        ft = base_ft + sum(1000.0 / eligible[c].avg - base_ft for c in cuts)
        p1 = None
        if bp1 is not None and all(eligible[c].p1 is not None for c in cuts):
            p1_ft = 1000.0 / bp1 + sum(1000.0 / eligible[c].p1 - 1000.0 / bp1 for c in cuts)
            p1 = 1000.0 / p1_ft if p1_ft > 0 else None
        return (1000.0 / ft if ft > 0 else float("inf")), p1

    states = [GreedyState((), noise.mean, bp1, 1.0)]
    while True:
        best = None
        for sid, r in eligible.items():
            f = r.step.factor
            cur = eligible.get(current.get(f, ""))
            gain = r.delta - (cur.delta if cur else 0.0)
            loss = r.visual_loss - (cur.visual_loss if cur else 0.0)
            if sid == current.get(f) or gain <= 0:
                continue
            ratio = gain / max(loss, 1e-6)
            key = (ratio, -order.index(sid))
            if best is None or key > best[0]:
                best = (key, sid)
        if best is None:
            break
        sid = best[1]
        current[eligible[sid].step.factor] = sid
        cuts = tuple(sorted(current.values(), key=order.index))
        avg, p1 = predict(list(cuts))
        states.append(GreedyState(cuts, avg, p1, C.visual_score(C.overrides_for(cuts), cuts)))
    return states


def _meets(avg: float | None, p1: float | None, p1_min_only: bool, target: dict) -> bool:
    if avg is None or avg < target["avg_fps"]:
        return False
    if p1 is None or p1_min_only:
        return True
    return p1 >= target["p1_low"]


# ---------------------------------------------------------------- planner


def _soak_specs(key_cuts: tuple[str, ...], ckey: str, attempt: int) -> list[RunSpec]:
    return [
        RunSpec(
            f"soak-{ckey}-a{attempt}-{i}",
            "soak",
            key_cuts,
            tuple(C.BASELINE_OVERRIDES.items()),
            cooldown=(i == 0),
            soak_group=attempt,
            soak_index=i,
        )
        for i in range(C.SOAK_RUNS)
    ]


def _confirm_next(records: list[dict], cand: J.Candidate, ctx: PlanContext, target: str) -> RunSpec | None:
    """Next confirm/soak run for a candidate, or None when it is fully confirmed (or given up)."""
    ckey = cand.config_key
    for vi, variant in enumerate(C.GAME_MODE_VARIANTS):
        if variant == "on" and not ctx.game_mode_supported:
            continue
        reps = C.CONFIRM_REPEATS if vi == 0 else 1
        for i in range(1, reps + 1):
            rid = f"confirm-{ckey}-{variant}-{i}"
            if _needed(records, rid):
                return RunSpec(
                    rid, "confirm", cand.cuts, tuple(C.CONFIRM_OVERRIDES.items()), game_mode=variant, target=target
                )
    # Soak: groups of back-to-back runs; a broken group is restarted as a new attempt.
    for attempt in range(1, C.MAX_ATTEMPTS + 1):
        specs = _soak_specs(cand.cuts, ckey, attempt)
        recs = [next((r for r in records if r.get("run_id") == s.run_id), None) for s in specs]
        if all(r is not None and r.get("ok") for r in recs):
            return None
        if all(r is None for r in recs):
            return specs[0]
        done = 0
        while done < len(recs) and recs[done] is not None and recs[done].get("ok"):
            done += 1
        last = records[-1] if records else None
        broken = (
            done == 0
            or recs[done] is not None  # the member ran and failed
            or last is None
            or last.get("run_id") != specs[done - 1].run_id
            or ctx.now - float(last.get("ended_ts", 0)) > SOAK_RESUME_GAP_S
        )
        if not broken:
            return specs[done]
    return None


def next_run(records: list[dict], ctx: PlanContext) -> RunSpec | None:
    # a. noise floor
    for i in range(1, C.NOISE_RUNS + 1):
        rid = f"noise-{i}"
        if _needed(records, rid):
            return RunSpec(rid, "noise")
    noise = noise_floor(records)
    if noise is None:
        raise SweepStop("noise floor needs at least 2 successful baseline runs; see runs/noise-*/gtactl.log")

    # b. one-factor runs, then repeats for deltas within 2x noise
    steps = C.one_factor_steps()
    for s in steps:
        rid = f"one-{s.id}-1"
        if _needed(records, rid):
            return RunSpec(rid, "one", (s.id,))
    for sid, r in step_results(records, noise).items():
        rid = f"one-{sid}-2"
        if abs(r.delta) <= C.REPEAT_WITHIN_NOISE_X * noise.noise_fps and _needed(records, rid):
            return RunSpec(rid, "one", (sid,))

    # c. combine
    states = greedy_states(records, noise)
    cands = {c.config_key: c for c in J.candidates_from_results(records)}
    for target, goal in C.COMBINE_TARGETS.items():
        k0 = next(
            (k for k, s in enumerate(states) if _meets(s.predicted_avg, s.predicted_p1, False, goal)),
            len(states) - 1,
        )
        for k in range(k0, min(len(states), k0 + C.COMBINE_MAX_MEASURED)):
            st = states[k]
            ckey = C.config_key(C.overrides_for(st.cuts))
            cand = cands.get(ckey)
            if cand is None or cand.avg_fps is None:
                rid = f"combo-{ckey}"
                if _needed(records, rid):
                    return RunSpec(rid, "combo", st.cuts, target=target)
                continue
            if _meets(cand.avg_fps, cand.p1_low, cand.p1_sources <= {"min"}, goal):
                break

    # d. confirm finalists. Rankings are recomputed as confirm data arrives: a finalist that fails
    # (thermal veto, or a balanced finalist below 59 fps at VSync on) hands over to the next one.
    cands_l = J.candidates_from_results(records)
    best_max = J.rank_max(cands_l)
    max_visual = best_max[0].visual if best_max else 1.0
    for target in ("optimized_max", "optimized_balanced"):
        if target == "optimized_max":
            ranking = best_max
            qualified = {c.config_key for c in best_max}
        else:
            ranking = J.rank_balanced(cands_l, max_visual, require_confirm=False)
            qualified = {c.config_key for c in J.rank_balanced(cands_l, max_visual, require_confirm=True)}
        processed = {c.config_key for c in cands_l if _confirm_processed(records, c, ctx)}
        failures = len(processed - qualified)
        winners = 0
        for cand in ranking:
            if cand.config_key in processed:
                if cand.config_key in qualified:
                    winners += 1
                    if winners >= C.FINALISTS_PER_TARGET:
                        break
                continue
            if failures >= C.CONFIRM_MAX_FINALIST_TRIES:
                break
            spec = _confirm_next(records, cand, ctx, target)
            if spec is not None:
                return spec
    return None


def _confirm_processed(records: list[dict], cand: J.Candidate, ctx: PlanContext) -> bool:
    """Confirm and soak runs all done (or given up after MAX_ATTEMPTS)."""
    started = any(str(r.get("run_id", "")).startswith(f"confirm-{cand.config_key}-") for r in records)
    return started and _confirm_next(records, cand, ctx, "") is None


# ---------------------------------------------------------------- machine state


def _run(cmd: list[str], timeout: float = 30) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def power_state() -> dict:
    """AC vs battery (`pmset -g batt` first line) and Low Power Mode (`pmset -g`)."""
    out = {"power_source": None, "low_power_mode": None}
    try:
        first = _run(["pmset", "-g", "batt"]).stdout.splitlines()[0]
        out["power_source"] = "Battery" if "Battery Power" in first else ("AC" if "AC Power" in first else first)
    except Exception as e:  # noqa: BLE001 - recorded, never fatal by itself
        out["power_source"] = f"unknown ({e})"
    try:
        for line in _run(["pmset", "-g"]).stdout.splitlines():
            if "lowpowermode" in line.lower():
                out["low_power_mode"] = line.split()[-1]
    except Exception:
        pass
    return out


def game_mode_support() -> tuple[bool, str]:
    """`gtactl` with no arguments prints its usage; Game Mode launch exists when it mentions game-mode."""
    try:
        p = _run([GTACTL], timeout=15)
    except Exception as e:  # noqa: BLE001
        return False, f"gtactl not runnable: {e}"
    if "game-mode" in (p.stdout + p.stderr):
        return True, "gtactl usage lists --game-mode"
    return False, "gtactl usage does not list --game-mode; variant 'on' skipped"


def launch_variant(variant: str | None, supported: bool) -> dict:
    """Launch-path hook for the game-mode dimension. 'on' adds `--game-mode` to `gtactl bench`."""
    if variant in (None, "off"):
        return {"variant": variant or "off", "args": [], "applied": True}
    if variant == "on":
        if not supported:
            return {"variant": "on", "args": [], "applied": False, "reason": "gtactl lacks --game-mode"}
        return {"variant": "on", "args": ["--game-mode"], "applied": True}
    raise ValueError(f"unknown game-mode variant {variant!r}")


def game_running() -> bool:
    return subprocess.run(["pgrep", "-f", "GTA5_Enhanced.exe"], capture_output=True).returncode == 0


def environment() -> dict:
    def sh(*cmd):
        try:
            return _run(list(cmd)).stdout.strip()
        except Exception:
            return None

    def sha(path: Path):
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        except OSError:
            return None

    runtimes = sorted(p.name for p in (SILO / "Runtimes").iterdir()) if (SILO / "Runtimes").is_dir() else []
    return {
        "captured": dt.datetime.now().isoformat(timespec="seconds"),
        "macos": sh("sw_vers", "-productVersion"),
        "macos_build": sh("sw_vers", "-buildVersion"),
        "model": sh("sysctl", "-n", "hw.model"),
        "chip": sh("sysctl", "-n", "machdep.cpu.brand_string"),
        "memory_gb": round(int(sh("sysctl", "-n", "hw.memsize") or 0) / 2**30, 1),
        "runtimes": runtimes,
        "gtactl_sha": sha(Path(GTACTL)),
        "gtactl_src_sha": sha(GTACTL_SRC),
        "python": platform.python_version(),
        **power_state(),
    }


# ---------------------------------------------------------------- powermetrics


class PowerMetrics:
    def __init__(self) -> None:
        self.samplers: list[str] | None = None
        self.idle_temp: float | None = None
        self.reason = ""

    def probe(self) -> None:
        if not Path(POWERMETRICS).exists():
            self.reason = "powermetrics missing"
            return
        if subprocess.run(["sudo", "-n", POWERMETRICS, "-h"], capture_output=True).returncode != 0:
            self.reason = "sudo -n powermetrics not permitted"
            return
        for samplers in PM_SAMPLERS:
            try:
                p = subprocess.run(
                    ["sudo", "-n", POWERMETRICS, "--samplers", ",".join(samplers), "-i", "200", "-n", "1", "-f", "plist"],
                    capture_output=True,
                    timeout=20,
                )
            except subprocess.TimeoutExpired:
                continue
            if p.returncode == 0:
                self.samplers = samplers
                self.reason = f"samplers {','.join(samplers)}"
                return
        self.reason = "no sampler set accepted"

    @property
    def available(self) -> bool:
        return self.samplers is not None

    def cmd(self, n: int | None = None) -> list[str]:
        c = ["sudo", "-n", POWERMETRICS, "--samplers", ",".join(self.samplers or []), "-i", "1000", "-f", "plist"]
        return c + (["-n", str(n)] if n else [])

    def sample(self, seconds: int) -> list[dict]:
        p = subprocess.run(self.cmd(seconds), capture_output=True, timeout=seconds + 30)
        return parse_powermetrics(p.stdout)

    def start(self, out: Path) -> subprocess.Popen:
        with out.open("wb") as f:
            return subprocess.Popen(self.cmd(), stdout=f, stderr=subprocess.DEVNULL, start_new_session=True)

    def capture_idle(self) -> None:
        if not self.available:
            return
        temps = [s["temp_c"] for s in self.sample(C.IDLE_BASELINE_S) if s.get("temp_c") is not None]
        self.idle_temp = statistics.median(temps) if temps else None
        if self.idle_temp is None:
            self.reason += "; no temperature readings (cooldown falls back to fixed sleep)"


def _stop(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=15)
    except Exception:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            pass


# ---------------------------------------------------------------- execution


class Runner:
    """Executes one RunSpec on the real machine."""

    def __init__(self, bench_dir: Path, pm: PowerMetrics, ctx: PlanContext) -> None:
        self.bench_dir = bench_dir
        self.pm = pm
        self.ctx = ctx
        self.proc: subprocess.Popen | None = None
        self.sampler: subprocess.Popen | None = None

    def cooldown(self) -> dict:
        start = time.time()
        if self.pm.available and self.pm.idle_temp is not None:
            limit = self.pm.idle_temp + C.COOLDOWN_DELTA_C
            last = None
            while time.time() - start < C.COOLDOWN_MAX_S:
                temps = [s["temp_c"] for s in self.pm.sample(15) if s.get("temp_c") is not None]
                last = statistics.median(temps) if temps else None
                if last is not None and last <= limit:
                    break
            return {"method": "powermetrics", "idle_c": self.pm.idle_temp, "end_c": last, "waited_s": time.time() - start}
        log(f"cooldown: fixed {C.COOLDOWN_FIXED_S // 60} min")
        time.sleep(C.COOLDOWN_FIXED_S)
        return {"method": "fixed", "waited_s": time.time() - start}

    def down(self) -> None:
        try:
            subprocess.run([GTACTL, "down"], capture_output=True, timeout=120)
        except Exception as e:  # noqa: BLE001
            log(f"gtactl down failed: {e}")

    def abort(self) -> None:
        _stop(self.proc)
        _stop(self.sampler)
        self.down()

    def execute(self, spec: RunSpec) -> dict:
        if power_state()["power_source"] == "Battery":
            raise SweepStop("running on battery; connect AC power and rerun to resume")
        run_dir = self.bench_dir / "runs" / spec.run_id
        if run_dir.exists():  # an earlier failed or interrupted attempt: keep it for the record
            run_dir.rename(run_dir.with_name(f"{spec.run_id}.prev-{int(run_dir.stat().st_mtime)}"))
        (run_dir / "raw").mkdir(parents=True)
        cool = self.cooldown() if spec.cooldown else {"method": "none (soak)", "waited_s": 0.0}
        power = power_state()  # recorded as it was at launch
        if power["power_source"] == "Battery":
            raise SweepStop("switched to battery during cooldown; connect AC power and rerun to resume")
        variant = launch_variant(spec.game_mode, self.ctx.game_mode_supported)
        args = [GTACTL, *spec.gtactl_args(variant["args"])]
        log(f"{spec.run_id}: {' '.join(args[1:])}")
        started = time.time()
        if self.pm.available:
            self.sampler = self.pm.start(run_dir / "powermetrics.plist")
        timed_out = False
        with (run_dir / "gtactl.log").open("w") as out:
            self.proc = subprocess.Popen(args, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                code = self.proc.wait(timeout=C.RUN_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                timed_out = True
                _stop(self.proc)
                code = None
        _stop(self.sampler)
        self.sampler = None
        self.proc = None
        ended = time.time()
        self.down()
        texts = collect_benchmark_files(run_dir, started)
        metrics = parse_run_files(texts) if texts else None
        pm_samples = []
        if (run_dir / "powermetrics.plist").exists():
            pm_samples = parse_powermetrics((run_dir / "powermetrics.plist").read_bytes())
        ok = (code == 0) and not timed_out and metrics is not None and metrics.get("avg_fps") is not None
        return {
            "run_id": spec.run_id,
            "phase": spec.phase,
            "target": spec.target,
            "cuts": list(spec.cuts),
            "overrides": spec.overrides,
            "config_key": spec.config_key,
            "run_dir": str(run_dir.relative_to(self.bench_dir)),
            "visual": C.visual_score(spec.overrides, spec.cuts),
            "game_mode": variant["variant"],
            "launch_variant": variant,
            "soak_group": spec.soak_group,
            "soak_index": spec.soak_index,
            "attempt": None,
            "started": dt.datetime.fromtimestamp(started).isoformat(timespec="seconds"),
            "ended_ts": ended,
            "duration_s": round(ended - started, 1),
            "cooldown": cool,
            "exit_code": code,
            "timed_out": timed_out,
            "ok": ok,
            "metrics": metrics,
            "power": power_summary(pm_samples) if pm_samples else None,
            **power,
        }


def _read_text(path: Path) -> str:
    data = path.read_bytes()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff") or data[1:2] == b"\x00":
        return data.decode("utf-16", "replace")
    return data.decode("utf-8-sig", "replace")


def collect_benchmark_files(run_dir: Path, since: float, docs: Path = DOCS_DIR) -> dict[str, str]:
    """Copy every benchmark/frame-time file written during the run into run_dir/raw; return texts."""
    texts = {}
    if not docs.is_dir():
        return texts
    for path in docs.rglob("*"):
        if not path.is_file() or path.stat().st_mtime < since - 1:
            continue
        name = path.name.lower()
        if name.startswith("settings.xml") or "settings" in path.relative_to(docs).parts[0].lower():
            continue
        if "bench" not in name and "frame" not in name:
            continue
        rel = "__".join(path.relative_to(docs).parts)
        shutil.copy2(path, run_dir / "raw" / rel)
        texts[rel] = _read_text(path)
    return texts


# ---------------------------------------------------------------- dry run / estimate


def estimate(records: list[dict], ctx: PlanContext) -> dict:
    n_steps = len(C.one_factor_steps())
    variants = [v for v in C.GAME_MODE_VARIANTS if v != "on" or ctx.game_mode_supported]
    per_finalist = C.CONFIRM_REPEATS + (len(variants) - 1) + C.SOAK_RUNS
    per_finalist_cooled = C.CONFIRM_REPEATS + (len(variants) - 1) + 1
    n_targets = len(C.COMBINE_TARGETS)
    bounds = {
        "noise": (C.NOISE_RUNS, C.NOISE_RUNS, C.NOISE_RUNS),
        "one": (n_steps, n_steps + round(0.3 * n_steps), 2 * n_steps),
        "combo": (0, n_targets, n_targets * C.COMBINE_MAX_MEASURED),
        "confirm": (per_finalist, 2 * per_finalist, 2 * C.CONFIRM_MAX_FINALIST_TRIES * per_finalist),
    }
    cooled_confirm = (per_finalist_cooled, 2 * per_finalist_cooled, 2 * C.CONFIRM_MAX_FINALIST_TRIES * per_finalist_cooled)
    durations = [r["duration_s"] for r in records if r.get("ok") and r.get("duration_s")]
    run_min = statistics.median(durations) / 60 if durations else C.EST_RUN_MIN
    cools = [r["cooldown"]["waited_s"] for r in records if r.get("ok") and (r.get("cooldown") or {}).get("waited_s")]
    cool_min = statistics.median(cools) / 60 if cools else C.COOLDOWN_FIXED_S / 60
    out = {"run_min": run_min, "cool_min": cool_min, "bounds": bounds, "runs_done": 0}
    done = {r["run_id"] for r in records if r.get("ok")}
    out["runs_done"] = len(done)
    hours = []
    for i in range(3):
        runs = sum(b[i] for b in bounds.values())
        cooled = runs - bounds["confirm"][i] + cooled_confirm[i]
        hours.append((runs * run_min + cooled * cool_min) / 60)
    out["runs"] = tuple(sum(b[i] for b in bounds.values()) for i in range(3))
    out["hours"] = tuple(hours)
    return out


def print_plan(records: list[dict], ctx: PlanContext) -> None:
    steps = C.one_factor_steps()
    done = {r["run_id"] for r in records if r.get("ok")}
    mark = lambda rid: "done" if rid in done else "todo"  # noqa: E731
    base = " ".join(f"{k}={v}" for k, v in C.BASELINE_OVERRIDES.items())
    print(f"GTA V Enhanced preset sweep - plan ({len(done)} runs already in results.jsonl)")
    print(f"baseline: gtactl {C.BASE_PRESET} {base}  (visual score 1.000)")
    print(f"game-mode variants (confirm phase only): {C.GAME_MODE_VARIANTS}; {ctx.game_mode_reason}")
    ps = power_state()
    print(f"power: {ps['power_source']}, low power mode: {ps['low_power_mode']}"
          + ("  ** the sweep refuses to start on battery **" if ps["power_source"] == "Battery" else ""))
    print(f"\n(a) noise floor: baseline x{C.NOISE_RUNS}")
    for i in range(1, C.NOISE_RUNS + 1):
        print(f"    [{mark(f'noise-{i}')}] noise-{i}")
    print(f"\n(b) one-factor: {len(steps)} cuts x1, repeated when |delta| <= {C.REPEAT_WITHIN_NOISE_X:g}x noise")
    for s in steps:
        rid = f"one-{s.id}-1"
        vis = C.visual_score(C.overrides_for([s.id]), [s.id])
        print(f"    [{mark(rid)}] {rid:<44} visual {vis:.3f}")
    print(f"    upscaler/frame-gen variants: {len(C.UPSCALER_VARIANTS)} (UPSCALER_VARIANTS)")
    print("\n(c) combine: greedy cuts by fps gain per visual loss (frame-time additive prediction), measured")
    for t, g in C.COMBINE_TARGETS.items():
        print(f"    {t}: uncapped avg >= {g['avg_fps']:g}, 1% low >= {g['p1_low']:g}; up to {C.COMBINE_MAX_MEASURED} measured")
    print(f"\n(d) confirm: per finalist {C.CONFIRM_REPEATS}x VSync=1 ({C.GAME_MODE_VARIANTS[0]}), 1x per other "
          f"game-mode variant, soak {C.SOAK_RUNS}x back-to-back uncapped (first cooled)")
    e = estimate(records, ctx)
    print("\nrun counts (min / expected / max):")
    for phase, b in e["bounds"].items():
        print(f"    {phase:<8} {b[0]:>3} / {b[1]:>3} / {b[2]:>3}")
    print(f"    {'total':<8} {e['runs'][0]:>3} / {e['runs'][1]:>3} / {e['runs'][2]:>3}")
    print(f"per run: {e['run_min']:.1f} min benchmark + {e['cool_min']:.1f} min cooldown "
          f"({'measured' if e['runs_done'] else 'assumed'})")
    print(f"estimated duration: {e['hours'][0]:.1f} h min, {e['hours'][1]:.1f} h expected, {e['hours'][2]:.1f} h max")
    try:
        nxt = next_run(records, ctx)
        print(f"next run: {nxt.run_id if nxt else 'none (sweep complete)'}")
    except SweepStop as s:
        print(f"next run: blocked ({s})")


# ---------------------------------------------------------------- main loop


def sweep(bench_dir: Path, runner, ctx: PlanContext, max_runs: int | None = None) -> int:
    """Run until the planner has nothing left. Returns the number of runs executed."""
    results = bench_dir / "results.jsonl"
    count = 0
    while max_runs is None or count < max_runs:
        records = load_results(results)
        ctx.now = time.time()
        spec = next_run(records, ctx)
        if spec is None:
            log("sweep complete")
            break
        rec = runner.execute(spec)
        rec["attempt"] = _attempts(records, spec.run_id) + 1
        append_result(results, rec)
        m = rec.get("metrics") or {}
        log(f"{spec.run_id}: ok={rec['ok']} avg={m.get('avg_fps')} p1={m.get('p1_low')}")
        count += 1
    return count


def run_sweep(bench_dir: Path, runner, ctx: PlanContext, max_runs: int | None = None) -> int:
    """sweep() with clean shutdown: Ctrl-C/SIGTERM stop the game via `gtactl down`. Returns an exit code."""
    try:
        sweep(bench_dir, runner, ctx, max_runs)
    except KeyboardInterrupt:
        log("interrupted: stopping GTA, Steam and the bottle (gtactl down)")
        runner.abort()
        return 130
    except SweepStop as s:
        log(f"stopped: {s}")
        runner.down()
        return 3
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="print the plan and estimated duration only")
    ap.add_argument("--max-runs", type=int, default=None, help="stop after N runs (resumable)")
    ap.add_argument("--no-report", action="store_true", help="skip writing REPORT.md at the end")
    a = ap.parse_args(argv)

    results = BENCH_DIR / "results.jsonl"
    supported, reason = game_mode_support()
    ctx = PlanContext(supported, reason)
    if a.dry_run:
        print_plan(load_results(results), ctx)
        return 0

    ps = power_state()
    if ps["power_source"] == "Battery":
        print("refusing to start: running on battery (thermals and clocks differ). Connect AC power.", file=sys.stderr)
        return 2
    if game_running():
        print("refusing to start: GTA5_Enhanced.exe is running", file=sys.stderr)
        return 2
    if not Path(GTACTL).exists():
        print(f"gtactl not found at {GTACTL} (set GTACTL=...)", file=sys.stderr)
        return 2
    log(f"game mode: {reason}")
    pm = PowerMetrics()
    pm.probe()
    log(f"powermetrics: {pm.reason or 'available'}")
    pm.capture_idle()
    if pm.idle_temp is not None:
        log(f"idle temperature {pm.idle_temp:.1f} C")
    (BENCH_DIR / "runs").mkdir(exist_ok=True)
    env = environment() | {"powermetrics": pm.reason, "idle_temp_c": pm.idle_temp, "game_mode": reason}
    append_result(BENCH_DIR / "runs" / "sessions.jsonl", env)

    runner = Runner(BENCH_DIR, pm, ctx)

    def on_term(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, on_term)
    code = run_sweep(BENCH_DIR, runner, ctx, a.max_runs)
    if code:
        return code
    if not a.no_report:
        import report

        report.write_report(BENCH_DIR)
        log(f"wrote {BENCH_DIR / 'REPORT.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
