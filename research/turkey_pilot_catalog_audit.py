"""Read-only retrospective catalogue suitability audit for the Turkey pilot.

This counts events; it does not fit a model, estimate completeness, or forecast.
Input is the existing normalized CSV schema (research.global_catalog). Event
origin-time filtering does not reconstruct which record versions were known at
historical cutoffs. Output is written only to an explicitly new JSON file.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

WEST, EAST, SOUTH, NORTH = 25.0, 48.0, 33.0, 43.0
REQUIRED = {"event_id", "source", "origin_time", "latitude", "longitude", "depth_km", "mw", "mw_eligible"}


def parse_utc(raw: str) -> datetime:
    value = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Dates must include a UTC offset")
    return value.astimezone(timezone.utc)


def finite(raw: str | None) -> float | None:
    if raw is None or not str(raw).strip():
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def audit_catalog(path: Path, start: datetime, end: datetime, source: str) -> dict[str, Any]:
    if start.tzinfo is None or end.tzinfo is None or start.utcoffset() is None or end.utcoffset() is None:
        raise ValueError("start and end must be timezone-aware")
    start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    if not start < end:
        raise ValueError("end must be later than start")
    if not source.strip() or source.lower() == "all":
        raise ValueError("Specify one source explicitly; mixed catalogues require separate reconciliation")
    counts: Counter[str] = Counter()
    thresholds: Counter[str] = Counter()
    months: Counter[str] = Counter()
    seen: set[str] = set()
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        missing = REQUIRED - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Missing required catalogue columns: {sorted(missing)}")
        for row in reader:
            counts["rows_read"] += 1
            if row["source"] != source:
                counts["excluded_source"] += 1
                continue
            event_id = (row.get("event_id") or "").strip()
            if not event_id:
                raise ValueError("Selected source contains an empty event_id")
            if event_id in seen:
                raise ValueError(f"Duplicate event_id in selected source: {event_id}")
            seen.add(event_id)
            try:
                timestamp = parse_utc(row["origin_time"])
            except (ValueError, TypeError):
                counts["excluded_invalid_time"] += 1
                continue
            if not start <= timestamp < end:
                counts["excluded_outside_time"] += 1
                continue
            lat, lon = finite(row.get("latitude")), finite(row.get("longitude"))
            if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
                counts["excluded_invalid_coordinates"] += 1
                continue
            if not (SOUTH <= lat < NORTH and WEST <= lon < EAST):
                counts["excluded_outside_box"] += 1
                continue
            flag = (row.get("mw_eligible") or "").strip().lower()
            if flag not in {"true", "1", "yes", "y"}:
                counts["excluded_not_mw_eligible"] += 1
                continue
            magnitude = finite(row.get("mw"))
            if magnitude is None:
                counts["excluded_invalid_mw"] += 1
                continue
            depth = finite(row.get("depth_km"))
            if depth is None:
                counts["excluded_unknown_or_invalid_depth"] += 1
                continue
            if not 0 <= depth <= 70:
                counts["excluded_depth_outside_0_70"] += 1
                continue
            counts["eligible_events_all_mw"] += 1
            for threshold in (4.0, 4.5, 5.0, 5.95, 6.5):
                if magnitude >= threshold:
                    thresholds[f"mw_ge_{threshold:.2f}"] += 1
            if magnitude >= 4.5:
                months[timestamp.strftime("%Y-%m")] += 1
    if not seen:
        raise ValueError(f"No rows found for source {source!r}")
    return {
        "schema_version": "1.0.0",
        "status": "catalogue_count_audit_not_a_forecast",
        "catalogue_sha256": file_hash(path),
        "source_exact": source,
        "filter": {
            "time_utc_start_inclusive": start.isoformat(), "time_utc_end_exclusive": end.isoformat(),
            "longitude_degrees_half_open": [WEST, EAST], "latitude_degrees_half_open": [SOUTH, NORTH],
            "depth_km_inclusive": [0, 70], "mw_eligible_required": True,
        },
        "counts": dict(counts),
        "threshold_counts": {f"mw_ge_{t:.2f}": thresholds[f"mw_ge_{t:.2f}"] for t in (4.0, 4.5, 5.0, 5.95, 6.5)},
        "monthly_mw_ge_4_5_nonzero_only": dict(sorted(months.items())),
        "limitations": [
            "Counts do not determine magnitude of completeness or rate calibration.",
            "Origin-time filtering is not an as-of snapshot; revised catalogues can leak future information.",
            "A single source only; unverified magnitude types are excluded. No de-duplication between sources.",
            "The rectangular box is a pilot study area, not a plate boundary or physical influence cutoff.",
            "Aftershocks are included; raw counts are dependent, not independent Poisson trials.",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalogue", type=Path, required=True)
    parser.add_argument("--source", required=True, help="Exact source label, e.g. ISC-GEM-main")
    parser.add_argument("--start", required=True, help="Inclusive timestamp with UTC offset")
    parser.add_argument("--end", required=True, help="Exclusive timestamp with UTC offset")
    parser.add_argument("--output", type=Path, required=True, help="New JSON path; never overwritten")
    args = parser.parse_args()
    result = audit_catalog(args.catalogue, parse_utc(args.start), parse_utc(args.end), args.source)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    print(f"Audit written to {args.output}; eligible events: {result['counts'].get('eligible_events_all_mw', 0)}")


if __name__ == "__main__":
    main()
