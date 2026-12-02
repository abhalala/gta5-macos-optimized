# GTA V Enhanced M5 Air Runtime Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Performance work follows superpowers:systematic-debugging: no lever is shipped before the frame time it is supposed to remove has been attributed and measured.

**Goal:** One command (`gtactl up`) starts GTA V Enhanced story mode on this 15" M5 MacBook Air with a tuned translation layer, a tuned settings profile and frame pacing that holds 60 fps on screen with good visuals.

**Architecture:** `gtactl` (Rust, no dependencies) owns the whole runtime: bottle lifecycle, launch environment, display and focus, Game Mode, settings profiles, benchmarks. `bench/quick.py` is the A/B harness that decides what goes into `gtactl`. Every lever is one factor against a repeated baseline; only levers that move the numbers are kept.

**Tech Stack:** CrossOver Wine 26.3 runtime (from Silo), Apple GPTK 4.0b3 D3DMetal (D3D12 -> Metal 4), MetalFX (via DLSS), Rosetta 2, Rust 1.100, Python 3 stdlib, Swift menu bar app.

**Spec:** this conversation; findings in `bench/quick/results.jsonl`.

## Global Constraints

- Story mode only, launched with `-nobattleye`. Nothing here touches GTA Online or BattlEye.
- The game is the user's Steam copy. Steam's files are never edited in place: game-data changes go through an overlay that a folder delete removes.
- No NVIDIA identity spoof (`D3DM_VENDOR_ID` etc.): it stalls Social Club at `WAIT_BROWSER`.
- Output is the macOS desktop size with Wine Retina mode off (1920x1243 at "More Space").
- Every benchmark: AC power, Low Power Mode off, game window focused, VSync off, same pass, baseline repeated last.
- "Steady 60" gate, on the long benchmark pass after a 15-minute warm soak:
  - real frames: at least 95% of frames at or under 16.7 ms; or
  - with frame generation: at least 99% of real frames at or under 33.3 ms, 60 shown, no visible trails at walking and driving speed.
- "Good visuals" gate: textures and shaders Very High, output upscaled from at least 720 lines.

## Review Focus

- Mac gets hot mid-session: frame rate must degrade to a locked lower rate, not to stutter.
- User changes macOS display scaling: output must follow the desktop, never fall back to a clamped window.
- Game update from Steam: profile and any overlay must fail loudly (version pin), not silently mis-apply.
- Launch from the menu bar while the user is in another app: game must still get focus and Direct presentation.
- Benchmark interrupted by a click: run is reported FAILED and never recorded as a result.

---

### Task 0: Attribute the frame time (root cause before fixes)

**Files:** `bench/quick.py` (done), results in `bench/quick/results.jsonl`.

- [ ] Baseline `1080p60` uncapped, focused. Record per-pass fps, 1% low, share of frames <= 16.7 ms, per-process CPU.
- [ ] GPU lever: same with `dlssQuality=0`. If fps rises, the GPU is a limit.
- [ ] CPU lever: same with population 0 and distance 50%. If fps rises, the game thread is a limit.
- [ ] Repeat baseline. Difference from the first run is the noise and thermal drift floor.
- [ ] Decide: which of GPU, game thread, translation overhead, other processes (Steam UI, wineserver), heat owns the missing milliseconds.

### Task 1: Harness speed

**Files:** `gtactl/src/main.rs` (`ensure_bottle`, `bench`), `bench/quick.py`.

- [x] Reuse the booted bottle and Steam between runs (saves about 75 s per run).
- [x] Benchmark uncapped, restore `settings.xml` afterwards, focus the game window.
- [ ] `-benchmarkPass 4`: confirm it runs only the long pass; if so make it the default screening run.

### Task 2: Platform layer (no game changes)

**Files:** `gtactl/src/main.rs` (`game_env`, `supervise`).

- [ ] Game Mode forced with `xcrun gamepolicyctl game-mode set on` for the session, `set auto` on exit. Keep if 1% low improves beyond noise.
- [ ] Steam UI cost: per-process CPU from Task 0. If `steamwebhelper.exe` uses more than half a core during play, suspend it (SIGSTOP) while the game runs and resume on exit.
- [ ] `D3DM_MTL4=0` versus default (Metal 3 versus Metal 4 backend).
- [ ] `-maxthreads 4` (performance-core count) versus default.
- [ ] Frame cap pacing: `D3DM_MAX_FPS=60` versus in-game VSync, compared on frame-time spread.

### Task 3: Settings profile

**Files:** `gtactl/src/main.rs` (`preset`), `menubar/GTAMenu.swift`.

- [ ] One-factor runs for the levers Task 0 says matter (population, variety, distance, extended distance, grass, shadows, DLSS mode).
- [ ] Combine the cuts with the best fps gain per visual loss until the gate is met or the levers run out.
- [ ] Replace `1080p60` with the measured profile; delete presets it supersedes.

### Task 4: Frame generation

**Files:** `gtactl/src/main.rs` (`game_env`, `preset`).

- [ ] Add `CX_ACTIVE_GRAPHICS_BACKEND=d3dmetal` (reported gate for DLSS frame generation under CrossOver Wine). Check `FrameGenType` survives startup and the Metal HUD shows the MetalFX frame interpolator.
- [ ] Risk: one report of a WindowServer hang with frame generation on GPTK 4.0b2 (this machine has 4.0b3). Run last in a batch, with other work saved.
- [ ] If DLSS frame generation is refused: FSR 3 frame generation with DLSS upscaling.
- [ ] Lock the real frame rate (30 or 40) under the interpolator and check trails on cars, HUD and minimap.

### Task 5: Upstream runtime tracking (no game binary modification)

- [ ] Track newer upstream CrossOver Wine / Apple D3DMetal releases for frame-pacing or CPU-overhead improvements (always user-installed, never redistributed).

### Task 6: Package

**Files:** `gtactl/src/main.rs`, `menubar/GTAMenu.swift`, `bench/README.md`.

- [ ] `gtactl doctor`: display mode, power, Low Power Mode, Game Mode, presentation, game build versus pinned build.
- [ ] Final profile is the default for `gtactl up` and the menu bar.
- [ ] Write up method and numbers in `bench/README.md`.
