"""Read-only audit of two known expressions in the supplied Bird Fortran sources.

This is a source-pattern diagnostic, not proof that an executable was built from
these sources or that either branch is reached by real data. No source is modified.
Run: python -m research.fortran_source_audit path/to/SHIFT.f90 path/to/GEAR1.f90
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from pathlib import Path

EARTH_RADIUS_M = 6_371_000.0
NOMINAL_DISTANCE_M = 200_000.0


def threshold_geometry(distance_m: float, radius_m: float) -> dict[str, float]:
    """Original 2*d/R versus exact squared unit-sphere chord for arc d."""
    if not all(math.isfinite(v) and v > 0 for v in (distance_m, radius_m)):
        raise ValueError("Distance and radius must be finite and positive")
    if distance_m > math.pi * radius_m:
        raise ValueError("Arc distance must not exceed half the circumference")
    original = 2.0 * distance_m / radius_m
    if original > 4.0:
        raise ValueError("Original threshold exceeds maximum squared chord")
    return {
        "nominal_arc_distance_m": distance_m,
        "original_squared_chord_threshold": original,
        "exact_squared_chord_for_nominal_arc": 4.0 * math.sin(distance_m / (2.0 * radius_m)) ** 2,
        "original_implied_arc_distance_m": 2.0 * radius_m * math.asin(math.sqrt(original) / 2.0),
    }


def audit_text(text: str) -> dict[str, object]:
    """Find patterns in active lines only; source-specific interpretation."""
    active = []
    for line_no, line in enumerate(text.splitlines(), 1):
        code = line.split("!", 1)[0]
        if code.strip():
            active.append((line_no, code))
    guard = re.compile(r"\bif\s*\(\s*i\s*<\s*nColumns\s*\)", re.IGNORECASE)
    distance = re.compile(
        r"\btest_radians2\s*=\s*\(\s*200000\.\s*/\s*Earth_radius_m\s*\)\s*\*\s*2(?!\s*\*)",
        re.IGNORECASE,
    )
    return {
        "row_index_compared_with_ncolumns_lines": [n for n, line in active if guard.search(line)],
        "distance_threshold_multiply_by_two_lines": [n for n, line in active if distance.search(line)],
        "note": "Pattern detection only. Reachability, executable provenance and model impact are not established.",
    }


def audit_file(path: Path) -> dict[str, object]:
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig")
    return {"filename": path.name, "sha256": hashlib.sha256(raw).hexdigest(), **audit_text(text)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="+", type=Path)
    args = parser.parse_args()
    report = {
        "sources": [audit_file(p) for p in args.sources],
        "threshold_geometry": threshold_geometry(NOMINAL_DISTANCE_M, EARTH_RADIUS_M),
        "scope": "Read-only source diagnostic; no earthquake forecast or full execution performed.",
    }
    print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
