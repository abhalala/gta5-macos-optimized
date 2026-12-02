#!/usr/bin/env python3
"""Write REPORT.md from results.jsonl: environment, noise floor, per-setting deltas, council
votes, winners and the `gtactl preset` commands that reproduce them."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

import configs as C
import judges as J
from sweep import Noise, greedy_states, load_results, noise_floor, step_results

BENCH_DIR = Path(__file__).resolve().parent


def _f(x, fmt="{:.1f}", none="–") -> str:
    return none if x is None else fmt.format(x)


def preset_command(c: J.Candidate) -> str:
    """Settings for play: gtactl max (VSync=1, FrameLimit=0) plus the candidate's cuts."""
    kv = " ".join(f"{k}={v}" for k, v in sorted(c.overrides.items()))
    return f"gtactl preset {C.BASE_PRESET}" + (f" {kv}" if kv else "")


def _env_section(bench_dir: Path) -> list[str]:
    sessions = load_results(bench_dir / "runs" / "sessions.jsonl")
    out = ["## Environment", ""]
    if not sessions:
        return out + ["No session recorded (runs/sessions.jsonl missing).", ""]
    latest = sessions[-1]
    keys = ["model", "chip", "memory_gb", "macos", "macos_build", "runtimes", "gtactl_sha", "gtactl_src_sha",
            "resolution", "power_source", "low_power_mode", "powermetrics", "idle_temp_c", "game_mode", "python"]
    out += ["| key | value |", "|---|---|"]
    for k in keys:
        v = latest.get(k)
        out.append(f"| {k} | {', '.join(v) if isinstance(v, list) else v} |")
    stable = ("macos_build", "runtimes", "gtactl_sha")
    changed = [k for k in stable if len({json.dumps(s.get(k)) for s in sessions}) > 1]
    out.append("")
    out.append(f"{len(sessions)} sweep session(s)."
               + (f" **Changed between sessions: {', '.join(changed)}** — results across sessions are not"
                  " directly comparable." if changed else " Environment unchanged across sessions."))
    return out + [""]


def _noise_section(records: list[dict], noise: Noise | None) -> list[str]:
    out = ["## Noise floor", ""]
    if noise is None:
        return out + ["Fewer than 2 successful baseline runs; no noise floor yet.", ""]
    out += ["| run | avg fps | 1% low | p1 source | cooldown | pkg W |", "|---|---|---|---|---|---|"]
    for r in records:
        if r.get("phase") == "noise" and r.get("ok"):
            m = r["metrics"]
            out.append(f"| {r['run_id']} | {_f(m.get('avg_fps'))} | {_f(m.get('p1_low'))} | {m.get('p1_source')} | "
                       f"{(r.get('cooldown') or {}).get('method')} | {_f((r.get('power') or {}).get('pkg_w_avg'))} |")
    out += ["", f"Baseline mean {noise.mean:.1f} fps, stdev {noise.stdev:.2f}, range {noise.range:.2f}. "
                f"Noise threshold = max(range, {C.NOISE_MIN_REL:.0%} of mean) = **{noise.noise_fps:.2f} fps "
                f"({noise.rel:.1%})**. A delta smaller than this is reported as *within noise*.", ""]
    return out


def _delta_section(records: list[dict], noise: Noise | None) -> list[str]:
    out = ["## One-factor deltas (vs baseline, uncapped)", ""]
    if noise is None:
        return out + ["Waiting for the noise floor.", ""]
    res = step_results(records, noise)
    if not res:
        return out + ["No one-factor runs yet.", ""]
    out += ["| cut | runs | avg fps | Δ fps | Δ % | 1% low | visual loss | Δfps / visual loss | verdict |",
            "|---|---|---|---|---|---|---|---|---|"]
    rows = sorted(res.values(), key=lambda r: -(r.delta / max(r.visual_loss, 1e-6)))
    for r in rows:
        ratio = r.delta / max(r.visual_loss, 1e-6)
        verdict = "significant" if r.significant else "within noise"
        out.append(f"| {r.step.id} | {len(r.avgs)} | {r.avg:.1f} | {r.delta:+.1f} | {r.delta / noise.mean:+.1%} | "
                   f"{_f(r.p1)} | {r.visual_loss:.3f} | {ratio:.0f} | {verdict} |")
    out += ["", "Visual loss is 1 − visual score of the single cut (weights in `configs.py`). "
                "Only *significant* positive cuts enter the greedy combination.", ""]
    states = greedy_states(records, noise)
    if len(states) > 1:
        out += ["### Greedy order", "", "| step | cuts | predicted avg | predicted 1% low | visual |",
                "|---|---|---|---|---|"]
        for i, s in enumerate(states):
            out.append(f"| {i} | {', '.join(s.cuts) or 'baseline'} | {s.predicted_avg:.1f} | "
                       f"{_f(s.predicted_p1)} | {s.visual:.3f} |")
        out.append("")
    return out


def _council_section(cands: list[J.Candidate], profile: str) -> list[str]:
    rows = J.council(cands, profile)
    names = [j.__name__.removeprefix("judge_") for j in J.JUDGES]
    out = [f"### Council: {profile} profile", "",
           "| rank | config | visual | avg | sustained | 1% low | W | " + " | ".join(names) + " | Borda |",
           "|---|---|---|---|---|---|---|" + "---|" * len(names) + "---|"]
    for r in rows:
        c = r.candidate
        cells = []
        for v in r.verdicts:
            if v.veto:
                cells.append(f"VETO ({v.reason})")
            elif v.score is None:
                cells.append("abstain")
            else:
                cells.append(f"{v.score:.2f}")
        rank = "–" if r.vetoed else str(r.rank)
        borda = "vetoed" if r.vetoed else f"{r.points:.1f}"
        out.append(f"| {rank} | {c.label} | {c.visual:.3f} | {_f(c.avg_fps)} | {_f(c.sustained_fps)} | "
                   f"{_f(c.p1_low)} | {_f(c.pkg_watts)} | {' | '.join(cells)} | {borda} |")
    return out + [""]


def _winner_block(title: str, c: J.Candidate | None, max_visual: float | None) -> list[str]:
    out = [f"### {title}", ""]
    if c is None:
        return out + ["No qualifying candidate.", ""]
    out += [f"- cuts from `gtactl max`: {c.label}",
            f"- visual score {c.visual:.3f}" + (f" ({c.visual / max_visual:.0%} of optimized max)" if max_visual else ""),
            f"- uncapped avg {_f(c.avg_fps)} fps over {len(c.uncapped_avgs)} run(s), 1% low {_f(c.p1_low)}",
            f"- sustained (warm soak) {_f(c.sustained_fps)} fps" + ("" if c.sustained_measured else " (no soak; cool value)"),
            f"- soak drop {_f(c.soak_drop, '{:.0%}')}, package power {_f(c.pkg_watts)} W"]
    for variant, vals in c.confirm.items():
        out.append(f"- confirm VSync on, game mode {variant}: " + ", ".join(f"{v:.1f}" for v in vals) + " fps")
    out += ["", "```sh", preset_command(c), "```", ""]
    return out


def build_report(bench_dir: Path) -> str:
    records = load_results(bench_dir / "results.jsonl")
    noise = noise_floor(records)
    cands = J.candidates_from_results(records)
    ok = sum(1 for r in records if r.get("ok"))
    failed = [r for r in records if not r.get("ok")]
    out = ["# GTA V Enhanced optimized presets — sweep report", "",
           f"{len(records)} runs recorded ({ok} ok, {len(failed)} failed). Method: see README.md.", ""]
    out += _env_section(bench_dir)
    out += _noise_section(records, noise)
    out += _delta_section(records, noise)
    out += ["## Council votes", "",
            "Judges score 0–1 or abstain; a veto removes the candidate. Borda points sum each judge's rank "
            "among non-vetoed candidates (abstentions get the neutral mean); ties go to lower package power. "
            "Frame-generation fps are halved before scoring.", ""]
    if cands:
        out += _council_section(cands, "max")
        out += _council_section(cands, "balanced")
    else:
        out += ["No candidates yet.", ""]
    w = J.select_winners(cands, require_confirm=True)
    out += ["## Winners", ""]
    out += _winner_block("Optimized max (highest visual score with no veto)", w.optimized_max, None)
    out += _winner_block("Optimized balanced (highest sustained fps, visual >= 85% of max, holds 59+ at VSync on)",
                         w.optimized_balanced, w.optimized_max.visual if w.optimized_max else None)
    if w.notes:
        out += ["Notes:", ""] + [f"- {n}" for n in w.notes] + [""]
    out += _conditions_section(records)
    if failed:
        out += ["## Failed runs", "", "| run | exit | timed out | warnings |", "|---|---|---|---|"]
        for r in failed:
            warns = "; ".join((r.get("metrics") or {}).get("warnings", [])) or "no benchmark file parsed"
            out.append(f"| {r.get('run_id')} | {r.get('exit_code')} | {r.get('timed_out')} | {warns} |")
        out.append("")
    return "\n".join(out)


def _conditions_section(records: list[dict]) -> list[str]:
    """How every run was taken: power source, Low Power Mode, cooldown method, game-mode variant."""
    if not records:
        return []
    out = ["## Run conditions", "", "| field | values (run count) |", "|---|---|"]
    fields = {
        "power source": lambda r: r.get("power_source"),
        "low power mode": lambda r: r.get("low_power_mode"),
        "cooldown": lambda r: (r.get("cooldown") or {}).get("method"),
        "game mode": lambda r: r.get("game_mode"),
        "1% low source": lambda r: (r.get("metrics") or {}).get("p1_source"),
        "benchmark format": lambda r: (r.get("metrics") or {}).get("format"),
    }
    for name, get in fields.items():
        counts = Counter(str(get(r)) for r in records)
        out.append(f"| {name} | " + ", ".join(f"{k} ({v})" for k, v in sorted(counts.items())) + " |")
    lpm = sum(1 for r in records if str(r.get("low_power_mode")) == "1")
    if lpm:
        out += ["", f"**{lpm} run(s) had Low Power Mode on; their fps are not comparable with the rest.**"]
    return out + [""]


def write_report(bench_dir: Path = BENCH_DIR) -> Path:
    path = bench_dir / "REPORT.md"
    path.write_text(build_report(bench_dir))
    return path


if __name__ == "__main__":
    print(write_report(Path(sys.argv[1]) if len(sys.argv) > 1 else BENCH_DIR))
