#!/usr/bin/env python3
"""Run a short queue of benchmark configurations back to back and print one line per run.

    quick.py [--cooldown SECONDS] 'label|preset|Key=Value,...|game args|ENV=value,...' ...

Only `label|preset` is required. Each run is `gtactl bench` (uncapped, settings.xml restored) after a
cooldown; the bottle and Steam stay up between runs and are stopped at the end. Raw output goes to
quick/<label>.log, parsed results are appended to quick/results.jsonl. Repeat the first
configuration last to see thermal drift. The game takes the screen during a run: a mouse click
exits the benchmark and the run is reported as FAILED.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import threading
import time
from collections import defaultdict
from pathlib import Path

import parsing

OUT = Path(__file__).parent / "quick"
BUDGET_MS = 1000.0 / 60.0


def sh(*cmd: str) -> str:
    return subprocess.run(cmd, capture_output=True, text=True).stdout


def conditions() -> dict:
    batt = sh("pmset", "-g", "batt")
    pct = re.search(r"(\d+)%", batt)
    return {
        "ac": "AC Power" in batt,
        "battery_pct": int(pct.group(1)) if pct else None,
        "charging": "; charging" in batt,
        "low_power": "lowpowermode         1" in sh("pmset", "-g"),
    }


def pass_stats(result_file: Path) -> dict[int, dict]:
    """Per-frame stats from the FrameTimes-PassN files written next to the benchmark summary."""
    stamp = result_file.name.removeprefix("Benchmark-")
    out = {}
    for f in sorted(result_file.parent.glob(f"FrameTimes-Pass*-{stamp}")):
        n = int(re.search(r"Pass(\d+)", f.name).group(1))
        ms = [v for v in parsing.extract_frametimes(f.read_text(errors="replace")) if v > 0]
        stats = parsing.frametime_stats(ms)
        if stats:
            out[n] = {
                "frames": stats["n"],
                "avg_fps": round(stats["avg_fps"], 1),
                "p1_low_fps": round(stats["p1_low_fps"], 1),
                "under_16_7_pct": round(100.0 * sum(v <= BUDGET_MS for v in ms) / len(ms), 1),
                "under_33_3_pct": round(100.0 * sum(v <= 2 * BUDGET_MS for v in ms) / len(ms), 1),
            }
    return out


def cpu_by_process(stop: threading.Event) -> dict[str, float]:
    """Mean %CPU (100 = one core) per process over samples taken while the game is running."""
    totals: dict[str, float] = defaultdict(float)
    samples = 0
    while not stop.wait(10):
        rows = [l.strip().split(None, 1) for l in sh("ps", "-Ao", "%cpu=,args=").splitlines()]
        rows = [(float(c), a) for c, a in (r for r in rows if len(r) == 2)]
        if not any("GTA5_Enhanced.exe" in a for _, a in rows):
            continue
        samples += 1
        for cpu, args in rows:
            exe = re.search(r"([\w.-]+\.exe)", args)
            totals[exe.group(1) if exe else os.path.basename(args.split()[0])] += cpu
    top = sorted(((v / samples, k) for k, v in totals.items()), reverse=True)[:6] if samples else []
    return {k: round(v) for v, k in top}


def run(spec: str) -> dict:
    fields = (spec.split("|") + ["", "", ""])[:5]
    label, preset, settings, game_args, env = (f.strip() for f in fields)
    cmd = ["gtactl", "bench", preset, "1", *filter(None, settings.split(","))]
    if game_args:
        cmd += ["--", *game_args.split()]
    extra_env = dict(kv.split("=", 1) for kv in filter(None, env.split(",")))
    record = {"label": label, "cmd": cmd, "env": extra_env, "started": time.strftime("%F %T"), **conditions()}
    stop = threading.Event()
    cpu: dict[str, float] = {}
    sampler = threading.Thread(target=lambda: cpu.update(cpu_by_process(stop)))
    sampler.start()
    proc = subprocess.run(cmd, capture_output=True, text=True, env={**os.environ, **extra_env})
    stop.set()
    sampler.join()
    record["cpu_pct"] = cpu
    text = proc.stdout + proc.stderr
    (OUT / f"{label}.log").write_text(text)
    record["exit"] = proc.returncode
    record["error"] = next((l for l in text.splitlines() if re.match(r"(SETTINGS_MISMATCH|NO_RESULT|NO_GAME)", l)), None)
    display = re.search(r"^Display: (.+)$", text, re.M)
    record["display"] = display.group(1) if display else None
    result_file = re.search(r"^benchmark result: (.+)$", text, re.M)
    record["passes"] = pass_stats(Path(result_file.group(1))) if result_file else {}
    return record


def summary(r: dict) -> str:
    if not r["passes"]:
        return f"RESULT {r['label']}: FAILED exit={r['exit']} {r['error'] or ''}"
    fps = " ".join(f"{p['avg_fps']:.0f}" for _, p in sorted(r["passes"].items()))
    long_pass = max(r["passes"].values(), key=lambda p: p["frames"])
    return (
        f"RESULT {r['label']}: pass fps [{fps}] | long pass avg {long_pass['avg_fps']} "
        f"1%low {long_pass['p1_low_fps']} <=16.7ms {long_pass['under_16_7_pct']}% "
        f"<=33.3ms {long_pass['under_33_3_pct']}% | {r['display']} | batt {r['battery_pct']}%"
        f"{' charging' if r['charging'] else ''}{'' if r['ac'] else ' ON BATTERY'}"
        f" | cpu {r['cpu_pct']}{' ' + r['error'] if r['error'] else ''}"
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cooldown", type=int, default=240, help="idle seconds before each run (default 240)")
    ap.add_argument("specs", nargs="+")
    args = ap.parse_args()
    OUT.mkdir(exist_ok=True)
    for spec in args.specs:
        time.sleep(args.cooldown)
        record = run(spec)
        with (OUT / "results.jsonl").open("a") as f:
            f.write(json.dumps(record) + "\n")
        print(summary(record), flush=True)
    subprocess.run(["gtactl", "down"], capture_output=True)
    print("QUEUE DONE", flush=True)


if __name__ == "__main__":
    main()
