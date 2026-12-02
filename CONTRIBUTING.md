# Contributing

Contributions are welcome—performance measurements, safer launch/focus handling, preset refinements, macOS/Wine compatibility fixes, and offline test coverage.

## The One Rule (Clean-Room Source Only)

**Never commit or attach anything from the game, Steam, Rockstar Games Launcher, CrossOver/Wine, or Apple's Game Porting Toolkit.**

- Zero game files, archives, executables, DLLs, shaders, textures, audio, or screenshots/gameplay clips.
- Zero compiled binaries (even `dismiss.exe`—only commit `gtactl/win/dismiss.c` source).
- Zero DRM, license, or anti-cheat circumvention, and zero binary patching/hooking/memory injection.
- Story Mode only (`-nobattleye`, the official launcher option). Do not submit anything targeting GTA Online.

Read [docs/asset-policy.md](docs/asset-policy.md) before opening an issue or pull request.

## Verification Checklist

Run these locally before opening a pull request:

```sh
# 1. Static clean-room & source-only policy check
python3 scripts/check_policy.py

# 2. Offline benchmark harness unit tests (47 tests, no game files needed)
cd bench && python3 -m unittest discover -s tests

# 3. Rust CLI type/build check
cd ../gtactl && cargo check
```

## Reporting Issues

Include:
- Mac model, unified memory size, and macOS version
- Silo / Wine / GPTK version numbers
- Exact `gtactl` command or `bench/` command used
- Text-only terminal output or error messages (never attach game files, screenshots, or personal Steam/Rockstar account logs)

## License

This project is licensed under the [MIT License](LICENSE). By contributing, you agree that your original contributions are licensed under the MIT License.
