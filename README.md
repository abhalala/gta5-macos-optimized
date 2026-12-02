# GTA V Enhanced — Optimized as Heck for macOS (Experimental)

An experimental, clean-room macOS launch wrapper, graphics preset manager, menu bar app, and thermal-aware benchmark harness for running your own **Steam PC copy of Grand Theft Auto V Enhanced (Story Mode)** on Apple Silicon via CrossOver Wine + Apple GPTK / D3DMetal + MetalFX.

> **100% source code only — zero game files, binaries, Steam data, or Apple GPTK redistributables.** You must bring your own Steam account, own a legitimate PC copy of *Grand Theft Auto V Enhanced*, install your own Wine/D3DMetal runtime (via Silo), and download the game through Steam yourself. See [Clean-Room Design & DMCA Compliance](#clean-room-design--dmca-compliance).

---

## What's in This Repo

| Path | Role |
|---|---|
| [`gtactl/`](gtactl/) | Zero-dependency Rust CLI that configures the Wine/D3DMetal environment, manages bottle lifecycle, applies user `settings.xml` presets, toggles macOS Game Mode, focuses the game window, and runs uncapped benchmarks. |
| [`menubar/`](menubar/) | Lightweight Swift macOS menu bar app (`GTA Menu.app`) + LaunchAgent installer (`local.gtactl.menu`) with required macOS device-permission usage strings. |
| [`bench/`](bench/) | Resumable, thermal-controlled A/B and multi-factor benchmark sweep harness (`sweep.py`, `quick.py`, `report.py`) plus 47 offline synthetic unit tests. See [`bench/README.md`](bench/README.md). |
| [`scripts/check_policy.py`](scripts/check_policy.py) | Automated static clean-room & source-only policy verifier (also enforced in [`.github/workflows/ci.yml`](.github/workflows/ci.yml)). |
| [`docs/`](docs/) | [Asset & compliance policy](docs/asset-policy.md) and M5 MacBook Air runtime tuning notes. |

---

## Why It Runs Better Than a Default Wine/Steam Launch

Every optimization here operates strictly at the **macOS / Wine / D3DMetal / user-settings layer**—no game binaries are patched, hooked, injected, or modified:

1. **Boots the Wine bottle in the game environment:** Rockstar Games Library Service runs under `services.exe`, which inherits the environment that started `wineserver`. Booting under Steam's default environment triggers a handshake/shared-memory error (`error 159`). `gtactl` boots the bottle with the full D3DMetal environment first, then starts Steam inside it.
2. **D3DMetal + MetalFX upscaling & Frame Generation:** Sets `D3DM_ENABLE_METALFX=1` and `CX_ACTIVE_GRAPHICS_BACKEND=d3dmetal` (so CrossOver's `win32u` reports WDDM 2.7 hardware GPU scheduling caps) to unlock DLSS → MetalFX upscaling and MetalFX Frame Interpolation.
3. **Rosetta & sync tuning:** Enables `WINEMSYNC=1` (disabling `WINEESYNC`) and `ROSETTA_ADVERTISE_AVX=1`.
4. **Forces macOS Game Mode:** Wine processes do not automatically engage macOS Game Mode. `gtactl` invokes `xcrun gamepolicyctl game-mode set on` for the session and restores `auto` on exit.
5. **Direct presentation & non-blocking startup:** Focuses the game window automatically so macOS WindowServer uses direct presentation instead of compositing, sets `PauseOnFocusLoss=0`, and optionally launches a user-built Win32 helper ([`gtactl/win/dismiss.c`](gtactl/win/dismiss.c)) to press OK on the driver-version dialog.
6. **Non-Retina desktop scaling + measured presets:** Turns Wine `RetinaMode` off so output matches the macOS desktop point resolution (e.g. `1920x1243`) and ships tuned `settings.xml` presets (`potato`, `balanced`, `city`, `max`) that cut Rosetta CPU bottlenecks (population/variety/LOD) while keeping GPU-cheap visuals high.
7. **Story Mode only (`-nobattleye`):** Launches strictly with the official Story Mode `-nobattleye` flag. Nothing here touches GTA Online or BattlEye.

---

## Setup Guide (Bring Your Own Steam Account & Game)

### Prerequisites

- **Apple Silicon Mac** (tested on 15" MacBook Air M5, 24 GB, fanless)
- **Your own Steam account** owning a legitimate copy of **Grand Theft Auto V Enhanced** (`AppID 3240220`)
- **[Silo](https://github.com/mikaelhug/Silo)** (user-installed; supplies the CrossOver Wine `wine-cx-26.3.0` runtime, Apple GPTK 4.0 / D3DMetal, DXVK, and the `SteamBottle` prefix under `~/Library/Application Support/Silo`)
- **Xcode Command Line Tools** (`xcode-select --install`, for `swiftc` and `xcrun gamepolicyctl`)
- **Rust toolchain** (`rustup` / `cargo`, edition 2024)
- **Python 3** (stdlib only, for `bench/` and `scripts/check_policy.py`)

### 1. Set Up Silo, Sign Into Your Steam Account & Download GTA V Enhanced

1. Install and launch **[Silo](https://github.com/mikaelhug/Silo)** on your Mac.
2. Let Silo install its Wine (`wine-cx-26.3.0`), DXVK (`dxvk-v1.10.3-cx26.3.0`), and GPTK / D3DMetal runtimes, and create `~/Library/Application Support/Silo/SteamBottle`.
3. Open **Steam** inside Silo's Steam bottle and **sign in with your own Steam account**.
4. **Download and install *Grand Theft Auto V Enhanced*** directly from Steam (~96 GB).
5. Launch the game once and sign into your own Rockstar account so `settings.xml` is generated at:
   ```text
   ~/Library/Application Support/Silo/SteamBottle/drive_c/users/crossover/Documents/Rockstar Games/GTAV Enhanced/settings.xml
   ```
6. Quit GTA, Steam, and Silo before using `gtactl`.

> **Note:** `gtactl` expects Silo's default paths (`~/Library/Application Support/Silo/Runtimes/wine-cx-26.3.0` and `~/Library/Application Support/Silo/SteamBottle`). If Silo updates to a newer Wine/DXVK runtime folder name, update `Paths` in [`gtactl/src/main.rs`](gtactl/src/main.rs).

### 2. Verify Clean-Room Policy & Offline Tests

```sh
python3 scripts/check_policy.py
(cd bench && python3 -m unittest discover -s tests)
```

### 3. Build and Install `gtactl`

```sh
cd gtactl
cargo build --release
mkdir -p ~/.local/bin
cp target/release/gtactl ~/.local/bin/gtactl
```

Make sure `~/.local/bin` is in your `PATH`.

*(Optional)* Build the Win32 driver-warning auto-dismisser locally from [`gtactl/win/dismiss.c`](gtactl/win/dismiss.c) if you have `mingw-w64` installed (the repo intentionally ships zero compiled `.exe` binaries; if omitted, just click OK if the driver dialog appears):

```sh
mkdir -p "$HOME/Library/Application Support/gtactl"
x86_64-w64-mingw32-gcc -Os -s -mwindows gtactl/win/dismiss.c \
  -o "$HOME/Library/Application Support/gtactl/dismiss.exe"
```

### 4. Pick a Preset & Launch

```sh
# Apply a preset while GTA is closed (potato | balanced | city | max)
gtactl preset balanced

# Boot the Wine bottle in the D3DMetal game environment, start Steam, and launch Story Mode
gtactl up
```

Other commands:

```sh
gtactl game                 # Launch GTA into an already-running gtactl bottle
gtactl status               # Check bottle, Steam, GTA, and supervisor status
gtactl down                 # Cleanly stop GTA, Steam, and the Wine bottle
gtactl preset potato        # 60 fps-first preset with DLSS/MetalFX Frame Gen
gtactl bench balanced 1     # Run built-in benchmark uncapped, then restore settings.xml
```

Environment variables:
- `GTA_HUD=0` — hide the Metal Performance HUD (shown by default)
- `GTA_STEAM_SETTLE=30` — seconds to wait for Steam sign-in after `ActiveProcess` registers

### 5. (Optional) Install the macOS Menu Bar App

```sh
./menubar/build.sh
```

Builds `~/Applications/GTA Menu.app` and registers `~/Library/LaunchAgents/local.gtactl.menu.plist` (also supports `open gtamenu://up`, `gtamenu://game`, `gtamenu://down`).

To uninstall it later:

```sh
launchctl bootout "gui/$(id -u)/local.gtactl.menu" 2>/dev/null || true
rm -f ~/Library/LaunchAgents/local.gtactl.menu.plist
rm -rf ~/Applications/"GTA Menu.app"
```

---

## Clean-Room Design & DMCA Compliance

This project is an independent, clean-room macOS interoperability & configuration tool intended solely for running a legitimate PC Steam copy that you own:

| Safeguard | Implementation |
|---|---|
| **100% UTF-8 source text only** | Zero game binaries, `.rpf` archives, DLLs, `.exe` binaries, textures, audio, shaders, screenshots, gameplay clips, or encryption keys. Even the tiny Win32 dialog helper is distributed strictly as 29 lines of C source ([`gtactl/win/dismiss.c`](gtactl/win/dismiss.c)). |
| **No DRM, license, or anti-cheat bypass** | Contains zero decryption routines, keys, cracks, or copy-protection circumvention. Users authenticate through their own Steam account and Rockstar Games Launcher. Story Mode launches with the official `-nobattleye` flag and never enables GTA Online. |
| **No game binary patching or reverse engineering** | Never decompiles, patches, hooks, injects into, or modifies any game executable or asset. Operates exclusively via documented Wine/D3DMetal/macOS environment variables, `xcrun gamepolicyctl`, standard user `settings.xml` keys, and built-in `-benchmark` CLI flags. |
| **No third-party runtime redistribution** | Ships zero Apple Game Porting Toolkit (`D3DMetal.framework`), CrossOver/Wine, DXVK, Steam, or Silo binaries. Users obtain those directly from upstream under their respective licenses. |
| **Automated static policy guardrails** | [`scripts/check_policy.py`](scripts/check_policy.py) (run locally and in CI) enforces UTF-8 text-only files and blocks binary headers (`MZ`/Mach-O/ELF/RPF/media), symlinks, media embeds, and hardcoded local user paths ([`docs/asset-policy.md`](docs/asset-policy.md)). All runtime files stay outside the repo tree. |
| **100% synthetic offline test suite** | All 47 unit tests in [`bench/tests/`](bench/tests/) run offline on synthetic fixtures with zero game files required. |

### Trademarks & Non-Affiliation

This is an independent, experimental open-source project and is **not affiliated with, endorsed by, or sponsored by** Take-Two Interactive Software, Inc., Rockstar Games, Valve Corporation, Apple Inc., or CodeWeavers, Inc. All product names, trademarks, and registered trademarks are the property of their respective owners and are referenced solely for nominative compatibility identification.

---

## Contributing & License

See [CONTRIBUTING.md](CONTRIBUTING.md) and [docs/asset-policy.md](docs/asset-policy.md) before opening an issue or PR. Licensed under the [MIT License](LICENSE).
