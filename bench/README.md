# Finding optimized GTA V Enhanced presets on a fanless MacBook Air

This directory holds a reproducible method for picking two graphics presets for **one machine**:

- **Optimized max**: the best-looking configuration that is still playable (no judge vetoes it).
- **Optimized balanced**: the configuration with the highest sustained frame rate that keeps at
  least 85% of optimized max's visual score and holds 59+ fps with VSync on.

The test machine: 15" MacBook Air M5 (10-core GPU, 24 GB, fanless), macOS 27.2, panel
2880x1864 @ 60 Hz. The game runs in story mode under Wine (CrossOver 26.3 runtime) with Apple
GPTK 4.0b3 / D3DMetal, launched by `gtactl` (a small local CLI). Output resolution is 1920x1243
(Retina off; macOS scales it to the panel). Ray tracing is off throughout.

## Files

| file | role |
|---|---|
| `configs.py` | baseline, one-factor steps, visual weights, judge thresholds, timing |
| `sweep.py` | runs the sweep (resumable), `--dry-run` prints the plan and duration estimate |
| `parsing.py` | benchmark-file and powermetrics parsers |
| `judges.py` | the judge council, Borda vote and winner rules |
| `report.py` | turns `results.jsonl` into `REPORT.md` |
| `results.jsonl` | one JSON line per run (written by the sweep) |
| `runs/<run_id>/` | raw benchmark files, `gtactl.log`, `powermetrics.plist` per run |
| `runs/sessions.jsonl` | environment snapshot per sweep session |
| `tests/` | offline unit tests, including a simulated end-to-end sweep |

## Method

### Measurement

Every run is the game's built-in benchmark, one iteration:

```
gtactl bench max 1 [--game-mode] Key=Value ...
```

`gtactl` writes the `max` preset plus the overrides into `settings.xml`, restarts the Wine bottle,
starts Steam and launches the game with `-benchmark -benchmarkIterations 1 -benchmarkFrameTimes
-benchmarknoaudio`. After the game exits the sweep stops the bottle (`gtactl down`), copies every
benchmark and frame-time file written during the run into `runs/<run_id>/raw/` and parses them.

Numbers taken from each run, in order of preference:

- **Average fps**: from the frame-time list when present (frames / total time), otherwise the mean
  of the per-pass averages, otherwise a generic "Average ... fps" line.
- **1% low**: 1000 / 99th-percentile frame time (from frame times, or from the per-pass percentile
  tables), otherwise the minimum fps. The source is recorded per run. A plain minimum includes
  scene-cut hitches, so it is scored but never used to veto.

The sweep runs **uncapped** (`VSync=0 FrameLimit=0`) so that gains above 60 fps are visible. Only
the confirm phase turns VSync on.

### Thermal control

A fanless laptop can differ by more than 70% between identical runs depending on how warm it
starts. Before every run (except the warm soak) the sweep waits for the machine to cool:

- If `sudo -n /usr/bin/powermetrics` is permitted and reports a temperature, it records an idle
  baseline when the sweep starts and waits until the temperature is within +3 °C of it (at most
  20 minutes).
- Otherwise it sleeps a fixed 10 minutes.

powermetrics, when available, also samples package/CPU/GPU power and thermal pressure every second
during each run. To allow it without a password, add a sudoers rule such as
`yourname ALL=(root) NOPASSWD: /usr/bin/powermetrics` (via `sudo visudo -f /etc/sudoers.d/powermetrics`).

The sweep refuses to start on battery, stops (resumably) if the Mac switches to battery, and
records the power source and Low Power Mode in every result.

### Phases

1. **Noise floor**: the baseline (gtactl `max`, uncapped) three times. The noise threshold is the
   larger of the observed range and 2% of the mean. Every later comparison is made against it.
2. **One factor at a time**: from the baseline, each setting is lowered by one and by two levels
   (27 runs): ShadowQuality, Shadow_SoftShadows, ReflectionQuality, GrassQuality, PostFX (3 → 2, 1);
   ShaderQuality, WaterQuality, ParticleQuality (2 → 1, 0); LodScale and CityDensity (1.0 → 0.7,
   0.5); MaxLodScale (1.0 → 0.5, 0.0); Ped/VehicleVarietyMultiplier (1.0 → 0.7, 0.5);
   Lighting_FogVolumes off. A cut whose delta is within 2x the noise threshold is run a second time
   and the two runs are averaged. A cut counts as **significant** only when its mean gain exceeds
   the noise threshold.
3. **Combine**: significant cuts are applied greedily, each step taking the cut (or deeper level of
   an already-cut setting) with the largest fps gain per unit of visual score lost. The fps of a
   combination is predicted by adding the per-cut frame-time savings (costs add in milliseconds,
   not in fps). For each target the shortest greedy prefix predicted to reach it is measured; if
   the measurement misses, the next prefix is measured (up to four). Targets, uncapped: optimized
   max avg ≥ 55 and 1% low ≥ 40; optimized balanced avg ≥ 66 (10% headroom over 60) and 1% low ≥ 45.
4. **Confirm**: the provisional winner of each target is run twice with VSync on (the default
   launch path), once with each other game-mode variant, then three times back-to-back uncapped
   with no cooldown (warm soak; only the first starts cool). If a finalist fails (thermal veto, or a
   balanced finalist dropping below 59 fps with VSync on), the next-ranked candidate is confirmed,
   up to three per target.

Every candidate configuration that was measured (baseline, single cuts, combinations) goes to the
council, not only the greedy ones.

### Visual score

Each setting has a weight (how much it matters to the overall image) and a quality fraction per
level (the table in `configs.py`). The visual score is the weighted mean of the quality fractions;
the `max` preset scores 1.0. These weights are a judgment, not a measurement: they are published so
that anyone can substitute their own and rerun `report.py` on the same `results.jsonl`.

### Judges

Each judge scores a candidate from 0 to 1 (or abstains) and may veto it:

| judge | looks at | veto |
|---|---|---|
| Smoothness | 1% low | < 40 fps (percentile-based 1% low only) |
| Throughput | max profile: cool uncapped avg; balanced profile: sustained fps (last warm soak run) | < 55 (max), < 60 (balanced) |
| Visual | visual score | none |
| Thermal | drop from first to last soak run | > 25% |
| Latency | rendered fps of frame-generation configs | < 30 rendered fps |

Non-vetoed candidates are ranked per judge; Borda points (n−1 for first … 0 for last, ties share)
are summed; an abstaining judge gives every candidate it did not score the neutral mean. Ties go to
the lower average package power. The council ranking is reported for both profiles. The winners
then follow fixed rules:

- **optimized max** = highest visual score among candidates no judge vetoes (max profile); ties by
  council rank, then power.
- **optimized balanced** = highest sustained fps among candidates no judge vetoes (balanced
  profile), with visual score ≥ 0.85 × optimized max, whose VSync-on confirm runs all hold ≥ 59 fps.

### Upscaling and frame generation

The game exposes FSR3 upscaling and FSR3 frame generation (DLSS is hidden; the GPU reports as
"AMD Compatibility Mode"). They are a pluggable dimension: `UPSCALER_VARIANTS` in `configs.py` is a
list of steps, empty in this sweep. Variants are added once the settings.xml enum values for this
build (`ResScalingType`, `fsr3Quality`, `FrameGenType`, …) are confirmed in-game; each variant then
carries a `visual_factor` for the lower render resolution and `frame_gen=True` where it generates
frames.

**Frame generation is excluded from fps scoring**: for a frame-gen configuration the reported fps
is halved before any judge sees it, so generated frames never make a configuration look faster, and
the Latency judge vetoes configurations rendering fewer than 30 real frames per second.

### Game Mode

`GAME_MODE_VARIANTS = ["off", "on"]` is an environment dimension used only in the confirm phase.
`on` launches through `gtactl bench … --game-mode`; the sweep checks whether `gtactl`'s usage
lists `--game-mode` and, if not, skips the `on` variant and says so in the plan and the report.

## Caveats

- **One machine.** The results describe this Air, this macOS, this GPTK build and this resolution.
  They are not a ranking of settings in general.
- **Thermals dominate.** Cooldown narrows but does not remove start-temperature effects; the noise
  floor measures what remains, and ambient temperature drift across a long sweep is not corrected.
  Deltas smaller than the noise threshold are reported as *within noise* and are not acted on.
- **Small samples.** Most configurations are measured once or twice. Treat differences near the
  noise threshold as unresolved.
- **The benchmark is not gameplay.** It is a fixed scripted sequence; heavy driving, flying or
  combat can be slower.
- **Additive model.** Combination predictions assume per-setting frame-time savings add up; every
  winner is measured, never predicted.
- **Subjective visual weights.** See above; they decide the trade-offs.
- **Frame generation excluded** from fps scoring (see above).
- **Translation layers.** Wine and D3DMetal versions change performance; the environment block of
  each report records the runtime directory names and the gtactl build.

## Reproduce

Requirements: macOS with the bottle and `gtactl` set up, Python 3 (stdlib only), AC power.

```sh
cd bench
python3 -m unittest discover -s tests     # offline tests, launch nothing
python3 sweep.py --dry-run                # plan, run counts, estimated hours
nohup python3 sweep.py > sweep.log 2>&1 & # full sweep (many hours; resumable)
python3 report.py                         # rebuild REPORT.md from results.jsonl at any time
```

Interrupting the sweep (Ctrl-C or `kill`) stops the game through `gtactl down`; rerunning
`sweep.py` resumes from `results.jsonl` (completed run ids are skipped, a failed run is retried
once, a broken warm soak restarts from a cool run). `--max-runs N` stops after N runs.

Apply a winner (game closed) with the `gtactl preset max …` line printed in `REPORT.md`; it starts
from gtactl's `max` preset, which already sets VSync on and no frame limit.
