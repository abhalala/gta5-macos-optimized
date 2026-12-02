# Asset & Clean-Room Compliance Policy

This repository contains **100% original UTF-8 source text only** for configuring macOS, Wine/D3DMetal environment variables, user settings profiles, and offline benchmarking. Keep all proprietary software, game files, Steam data, Apple GPTK components, and runtime outputs strictly outside this repository.

## Strictly Prohibited

Never commit, upload, paste, or link in this repository (code, comments, tests, docs, issues, or PRs):

- **Game files or proprietary assets:** executables, DLLs, `.rpf` archives, shaders, textures, audio, video, save files, decrypted data, strings, or excerpts.
- **Screenshots or gameplay media:** screenshots, gameplay clips, embedded images/videos, or external links to hosted gameplay media.
- **Compiled binaries of any kind:** `.exe`, `.dll`, `.dylib`, `.so`, `.app`, `.dmg`, `.pkg`, or any non-UTF-8 binary blobs (even compiled from source in this repo—build locally instead).
- **Third-party runtime redistributables:** Apple Game Porting Toolkit (`D3DMetal.framework`, `libmetalirconverter.dylib`), CrossOver / Wine binaries, DXVK binaries, Steam binaries, or Silo binaries.
- **DRM, license, or anti-cheat circumvention:** no cracks, keys, account sharing, license bypasses, memory hooks, binary patches, script injectors, or online/multiplayer modifications.
- **Personal or machine-identifying runtime outputs:** Steam logs, Wine logs, Rockstar logs, or benchmark runs containing local paths or account identifiers.

## Allowed

- Original clean-room source code (Rust, Swift, Python, C, Shell) that sets documented environment variables, launches user-owned executables through the user's own Wine/Steam bottle, writes standard user-editable XML graphics settings, and parses local benchmark text output.
- Offline synthetic test fixtures and unit tests (such as `bench/tests/`) that require zero game files.
- Documentation, tuning notes, and reproduction steps requiring users to obtain and sign in with their own legitimate accounts and software licenses.

## Runtime Data

All runtime state, Wine bottles, Steam downloads, and logs live outside the source tree (e.g. `~/Library/Application Support/Silo` and `~/Library/Application Support/gtactl`).

## Automated Enforcement

Run the static policy verifier locally before committing (and enforced in CI):

```sh
python3 scripts/check_policy.py
```

The checker verifies that every tracked and non-ignored file in the repository:
1. Is valid UTF-8 text (no binary magic bytes: PE/MZ, Mach-O, ELF, PNG, JPEG, MP4, ZIP, RPF).
2. Is not a symlink.
3. Does not use prohibited binary or media extensions.
4. Stays within the text file-size cap (256 KiB).
5. Does not embed image/video media links or hardcoded local user paths.
