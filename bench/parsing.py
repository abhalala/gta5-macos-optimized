"""Defensive parsers for GTA benchmark output and powermetrics samples.

The GTA V Enhanced benchmark file format is not documented. The parser understands the Legacy
layout (per-pass "Frames Per Second" / "Time in milliseconds" tables and percentiles), plain
frame-time lists, and generic "Average ... fps" lines, and records which source each number
came from. Raw files are always kept next to the parsed result.
"""

from __future__ import annotations

import math
import plistlib
import re
import statistics

NUM = r"[-+]?\d+(?:\.\d+)?"
_PASS_ROW = re.compile(rf"^\s*pass\s*(\d+)\s*[,:]\s*({NUM})\s*,\s*({NUM})\s*,\s*({NUM})", re.I)
_PCT_HEADER = re.compile(r"percentiles.*pass\s*(\d+)", re.I)
_PCT_ROW = re.compile(rf"^\s*({NUM})\s*%\s*[,:]?\s*({NUM})")
_FRAMES_UNDER = re.compile(r"^\s*pass\s*(\d+)\s*:\s*(\d+)\s*/\s*(\d+)\s*frames", re.I)
_LONE_NUM = re.compile(rf"^\s*(?:\d+\s*[,;\t ]\s*)?({NUM})\s*$")


def _percentile(sorted_vals: list[float], pct: float) -> float:
    """Nearest-rank percentile of an ascending list."""
    if not sorted_vals:
        raise ValueError("empty")
    k = max(0, min(len(sorted_vals) - 1, math.ceil(pct / 100.0 * len(sorted_vals) - 1e-9) - 1))
    return sorted_vals[k]


def frametime_stats(values: list[float]) -> dict | None:
    """Stats over a frame-time list. Values with a median below 0.5 are taken to be seconds."""
    vals = [v for v in values if v > 0]
    if len(vals) < 2:
        return None
    unit = "ms"
    if statistics.median(vals) < 0.5:
        vals = [v * 1000.0 for v in vals]
        unit = "s"
    s = sorted(vals)
    mean = statistics.fmean(s)
    p99 = _percentile(s, 99)
    return {
        "n": len(s),
        "unit_guess": unit,
        "mean_ms": mean,
        "p50_ms": _percentile(s, 50),
        "p95_ms": _percentile(s, 95),
        "p99_ms": p99,
        "max_ms": s[-1],
        "avg_fps": 1000.0 * len(s) / sum(s),
        "p1_low_fps": 1000.0 / p99,
    }


def extract_frametimes(text: str) -> list[float]:
    """Frame times from lines holding one number (optionally `index, value`). Needs >= 50 lines."""
    out = []
    for line in text.splitlines():
        m = _LONE_NUM.match(line)
        if m:
            out.append(float(m.group(1)))
    return out if len(out) >= 50 else []


def parse_benchmark(text: str) -> dict:
    """Parse one benchmark text. Unknown layouts give None fields plus warnings, never an exception."""
    result: dict = {
        "format": "unknown",
        "avg_fps": None,
        "avg_fps_source": None,
        "p1_low": None,
        "p1_source": None,
        "min_fps": None,
        "max_fps": None,
        "passes": [],
        "frametimes": None,
        "warnings": [],
    }
    passes: dict[int, dict] = {}
    section = None  # "fps" | "ms" | "pct"
    pct_pass = None
    generic: dict[str, float] = {}

    for raw in text.splitlines():
        line = raw.strip()
        low = line.lower()
        if not line:
            continue
        if "frames per second" in low:
            section = "fps"
            continue
        if low.startswith("time in milliseconds") or ("milliseconds" in low and "lower" in low):
            section = "ms"
            continue
        m = _PCT_HEADER.search(line)
        if m:
            section, pct_pass = "pct", int(m.group(1))
            continue
        if low.startswith("frames under"):
            section = "under"
            continue
        m = _PASS_ROW.match(line)
        if m and section in ("fps", "ms"):
            p = passes.setdefault(int(m.group(1)), {"pass": int(m.group(1))})
            a, b, c = (float(m.group(i)) for i in (2, 3, 4))
            if section == "fps":
                p.update(min_fps=a, max_fps=b, avg_fps=c)
            else:
                p.update(min_ms=a, max_ms=b, avg_ms=c)
            continue
        m = _FRAMES_UNDER.match(line)
        if m:
            p = passes.setdefault(int(m.group(1)), {"pass": int(m.group(1))})
            p.setdefault("frames", int(m.group(3)))
            continue
        if section == "pct" and pct_pass is not None:
            m = _PCT_ROW.match(line)
            if m:
                p = passes.setdefault(pct_pass, {"pass": pct_pass})
                p.setdefault("percentiles_ms", {})[m.group(1).rstrip("0").rstrip(".")] = float(m.group(2))
                continue
        # Generic "Average FPS: 61.2" / "1% low: 40" / "Min fps 30" lines.
        nums = re.findall(NUM, line.replace("1%", "", 1) if "1%" in line else line)
        if not nums or "pass" in low:
            continue
        if "1%" in low and ("low" in low or "fps" in low):
            generic.setdefault("p1_low", float(nums[0]))
        elif ("average" in low or re.search(r"\bavg\b", low)) and ("fps" in low or "frames per second" in low):
            generic.setdefault("avg_fps", float(nums[0]))
        elif re.search(r"\bmin(imum)?\b", low) and "fps" in low:
            generic.setdefault("min_fps", float(nums[0]))
        elif re.search(r"\bmax(imum)?\b", low) and "fps" in low:
            generic.setdefault("max_fps", float(nums[0]))

    result["passes"] = [passes[k] for k in sorted(passes)]
    fps_passes = [p for p in result["passes"] if "avg_fps" in p]
    ft = extract_frametimes(text)
    if ft:
        result["frametimes"] = frametime_stats(ft)

    if fps_passes:
        result["format"] = "legacy"
        result["avg_fps"] = statistics.fmean(p["avg_fps"] for p in fps_passes)
        result["avg_fps_source"] = "mean_of_pass_avg"
        result["min_fps"] = min(p["min_fps"] for p in fps_passes)
        result["max_fps"] = max(p["max_fps"] for p in fps_passes)
        p99s = [p["percentiles_ms"]["99"] for p in fps_passes if "99" in p.get("percentiles_ms", {})]
        if len(p99s) == len(fps_passes):
            result["p1_low"] = 1000.0 / statistics.fmean(p99s)
            result["p1_source"] = "pass_p99_ms"
        else:
            result["p1_low"] = result["min_fps"]
            result["p1_source"] = "min"
    elif generic:
        result["format"] = "generic"
        result["avg_fps"] = generic.get("avg_fps")
        result["avg_fps_source"] = "generic_line" if "avg_fps" in generic else None
        result["min_fps"] = generic.get("min_fps")
        result["max_fps"] = generic.get("max_fps")
        if "p1_low" in generic:
            result["p1_low"], result["p1_source"] = generic["p1_low"], "reported_1pct"
        elif "min_fps" in generic:
            result["p1_low"], result["p1_source"] = generic["min_fps"], "min"

    if result["frametimes"]:
        stats = result["frametimes"]
        if result["format"] == "unknown":
            result["format"] = "frametimes"
        # Frame times beat summary lines: one consistent definition across runs.
        result["avg_fps"], result["avg_fps_source"] = stats["avg_fps"], "frametimes"
        result["p1_low"], result["p1_source"] = stats["p1_low_fps"], "frametimes_p99"

    if result["avg_fps"] is None:
        result["warnings"].append("no average fps found")
    return result


def parse_run_files(texts: dict[str, str]) -> dict:
    """Merge several benchmark files of one run: the richest summary plus all frame-time lists."""
    summaries = {name: parse_benchmark(t) for name, t in texts.items()}
    order = {"legacy": 0, "generic": 1, "frametimes": 2, "unknown": 3}
    best_name = min(summaries, key=lambda n: (order[summaries[n]["format"]], n)) if summaries else None
    merged = dict(summaries[best_name]) if best_name else parse_benchmark("")
    all_ft: list[float] = []
    for _, t in sorted(texts.items()):
        all_ft.extend(extract_frametimes(t))
    stats = frametime_stats(all_ft) if all_ft else None
    if stats:
        merged["frametimes"] = stats
        merged["avg_fps"], merged["avg_fps_source"] = stats["avg_fps"], "frametimes"
        merged["p1_low"], merged["p1_source"] = stats["p1_low_fps"], "frametimes_p99"
        merged["warnings"] = [w for w in merged["warnings"] if w != "no average fps found"]
    merged["files"] = sorted(texts)
    merged["summary_file"] = best_name
    return merged


# ---------------------------------------------------------------- powermetrics


def _walk(d, path=()):
    if isinstance(d, dict):
        for k, v in d.items():
            yield from _walk(v, path + (str(k),))
    elif isinstance(d, (int, float)) and not isinstance(d, bool):
        yield path, float(d)


def summarize_power_sample(d: dict) -> dict:
    """One powermetrics plist sample -> watts / degrees C / thermal pressure (None when absent)."""
    out = {"pkg_w": None, "cpu_w": None, "gpu_w": None, "temp_c": None, "thermal_pressure": None}
    proc = d.get("processor") if isinstance(d.get("processor"), dict) else {}
    if "combined_power" in proc:
        out["pkg_w"] = float(proc["combined_power"]) / 1000.0
    elif "package_watts" in proc:
        out["pkg_w"] = float(proc["package_watts"])
    if "cpu_power" in proc:
        out["cpu_w"] = float(proc["cpu_power"]) / 1000.0
    if "gpu_power" in proc:
        out["gpu_w"] = float(proc["gpu_power"]) / 1000.0
    tp = d.get("thermal_pressure")
    if isinstance(tp, str):
        out["thermal_pressure"] = tp
    temps = [v for path, v in _walk(d) if re.search(r"temp|die", path[-1], re.I) and 0 < v < 130]
    if temps:
        out["temp_c"] = max(temps)
    return out


def parse_powermetrics_plist(data: bytes) -> list[dict]:
    """powermetrics -f plist emits NUL-separated plist documents; skip any that fail to parse."""
    samples = []
    for chunk in data.split(b"\x00"):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            d = plistlib.loads(chunk)
        except Exception:
            continue
        if isinstance(d, dict):
            samples.append(summarize_power_sample(d))
    return samples


_TEXT_PATTERNS = {
    "pkg_w": re.compile(rf"(?:combined power.*?|package power):\s*({NUM})\s*(m?W)", re.I),
    "cpu_w": re.compile(rf"^cpu power:\s*({NUM})\s*(m?W)", re.I),
    "gpu_w": re.compile(rf"^gpu (?:hw )?power:\s*({NUM})\s*(m?W)", re.I),
    "temp_c": re.compile(rf"(?:die temperature|temperature):\s*({NUM})\s*C", re.I),
}


def parse_powermetrics_text(text: str) -> list[dict]:
    """Text-format fallback: samples are separated by '*** Sampled system activity' banners."""
    samples = []
    for block in re.split(r"\*\*\*\s*Sampled system activity", text):
        s = {"pkg_w": None, "cpu_w": None, "gpu_w": None, "temp_c": None, "thermal_pressure": None}
        for line in block.splitlines():
            line = line.strip()
            for key, pat in _TEXT_PATTERNS.items():
                m = pat.search(line)
                if m and s[key] is None:
                    v = float(m.group(1))
                    if key != "temp_c" and m.group(2) == "mW":
                        v /= 1000.0
                    s[key] = v
            m = re.search(r"current pressure level:\s*(\w+)", line, re.I)
            if m:
                s["thermal_pressure"] = m.group(1)
        if any(v is not None for v in s.values()):
            samples.append(s)
    return samples


def parse_powermetrics(data: bytes) -> list[dict]:
    samples = parse_powermetrics_plist(data) if b"<plist" in data else []
    return samples or parse_powermetrics_text(data.decode("utf-8", "replace"))


def power_summary(samples: list[dict]) -> dict:
    """Mean/max of each field over a run (None when no sample carried the field)."""
    out: dict = {"samples": len(samples)}
    for key in ("pkg_w", "cpu_w", "gpu_w", "temp_c"):
        vals = [s[key] for s in samples if s.get(key) is not None]
        out[f"{key}_avg"] = statistics.fmean(vals) if vals else None
        out[f"{key}_max"] = max(vals) if vals else None
    pressures = [s["thermal_pressure"] for s in samples if s.get("thermal_pressure")]
    out["thermal_pressure_worst"] = _worst_pressure(pressures)
    return out


_PRESSURE_ORDER = ["nominal", "fair", "moderate", "serious", "heavy", "trapping", "sleeping", "critical"]


def _worst_pressure(levels: list[str]) -> str | None:
    if not levels:
        return None
    return max(levels, key=lambda p: _PRESSURE_ORDER.index(p.lower()) if p.lower() in _PRESSURE_ORDER else -1)
