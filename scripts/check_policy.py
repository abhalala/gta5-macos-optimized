#!/usr/bin/env python3
"""Static clean-room & source-only repository policy verifier.

Enforces docs/asset-policy.md on all git-tracked and non-ignored files:
- UTF-8 text files only (zero compiled binaries or proprietary assets)
- No symlinks
- No prohibited binary/media extensions
- No binary magic headers (PE/MZ, Mach-O, ELF, PNG, JPEG, GIF, MP4, ZIP, RPF)
- No markdown/HTML image or video embeds
- No hardcoded local user home paths (/Users/<name>/)
- Reasonable per-file size limit (256 KiB)
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_FILE_BYTES = 256 * 1024

PROHIBITED_EXTENSIONS = {
    ".exe", ".dll", ".dylib", ".so", ".a", ".o", ".obj", ".lib", ".pdb",
    ".rpf", ".pak", ".bin", ".dat", ".dmg", ".pkg", ".zip", ".tar", ".gz",
    ".7z", ".rar", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico",
    ".icns", ".mp4", ".mov", ".mkv", ".webm", ".avi", ".wav", ".mp3", ".ogg",
    ".flac", ".ttf", ".otf", ".woff", ".woff2", ".pdf",
}

BINARY_MAGICS = (
    (b"MZ", "PE/DOS executable"),
    (b"\x7fELF", "ELF binary"),
    (b"\xcf\xfa\xed\xfe", "Mach-O 64-bit binary"),
    (b"\xce\xfa\xed\xfe", "Mach-O 32-bit binary"),
    (b"\xca\xfe\xba\xbe", "Mach-O universal/Java class binary"),
    (b"\x89PNG\r\n\x1a\n", "PNG image"),
    (b"\xff\xd8\xff", "JPEG image"),
    (b"GIF87a", "GIF image"),
    (b"GIF89a", "GIF image"),
    (b"PK\x03\x04", "ZIP archive"),
    (b"RPF7", "RPF7 game archive"),
    (b"RPF8", "RPF8 game archive"),
)

MEDIA_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)|<img\b|<video\b", re.IGNORECASE)
USER_PATH_RE = re.compile(r"/Users/[A-Za-z0-9._-]+/")


def list_repo_files() -> list[Path]:
    out = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=ROOT,
    )
    paths = []
    for raw in out.split(b"\x00"):
        if raw:
            paths.append(ROOT / raw.decode("utf-8"))
    return paths


def check_file(path: Path) -> list[str]:
    rel = path.relative_to(ROOT)
    errs: list[str] = []

    if path.is_symlink():
        errs.append(f"{rel}: symlinks are prohibited")
        return errs

    if not path.is_file():
        return errs

    ext = path.suffix.lower()
    if ext in PROHIBITED_EXTENSIONS:
        errs.append(f"{rel}: prohibited binary/media extension '{ext}'")

    size = path.stat().st_size
    if size > MAX_FILE_BYTES:
        errs.append(f"{rel}: file size {size} exceeds {MAX_FILE_BYTES} bytes")

    data = path.read_bytes()
    for magic, label in BINARY_MAGICS:
        if data.startswith(magic):
            errs.append(f"{rel}: detected {label} magic header")

    if b"\x00" in data:
        errs.append(f"{rel}: contains NUL byte (binary file)")
        return errs

    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        errs.append(f"{rel}: not valid UTF-8 ({exc})")
        return errs

    # Skip regex self-matches in this policy checker itself.
    if rel.as_posix() == "scripts/check_policy.py":
        return errs

    if ext in {".md", ".markdown", ".html", ".htm", ".rst", ".txt"} and MEDIA_RE.search(text):
        errs.append(f"{rel}: embedded image/video markup is prohibited")

    for match in USER_PATH_RE.finditer(text):
        if match.group(0) != "/Users/<you>/":
            errs.append(f"{rel}: hardcoded local user path '{match.group(0)}'")

    return errs


def main() -> int:
    files = list_repo_files()
    errors: list[str] = []
    for path in files:
        errors.extend(check_file(path))

    if errors:
        print("Policy check FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(f"Policy check PASSED ({len(files)} UTF-8 source files verified, 0 binaries/assets).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
