#!/usr/bin/env python3
"""Compare original GEAR1, Kagan-Jackson and GSRM2.1 parent rate maps."""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np

from research.gear1_spatial_backtest import (
    GRID_STEP, MAX_DEPTH_KM, N_LATITUDE, N_LONGITUDE,
    load_observations, parse_utc, sha256_file,
)

EARTH_RADIUS_KM = 6371.0
SECONDS_PER_YEAR = 365.25 * 86400.0
MODEL_KEYS = ("gear1_rate_density", "kagan_jackson_rate_density", "gsrm21_rate_density")
MODEL_NAMES = ("gear1", "kagan_jackson", "gsrm21")
REQUIRED_SOURCE_HASHES = {
    "gear1_xml", "kagan_jackson_grid", "gsrm21_strain_grid",
    "shift_source", "shift_parameters", "shift_executable",
    "pb2002_tectonic_zones", "pb2002_steps", "underwater_mask",
    "gcmt_calibration_catalogue",
}
EXPECTED_DATES = {
    "forecast_start_utc": "2014-01-01T00:00:00Z",
    "forecast_end_utc": "2015-01-01T00:00:00Z",
    "issue_date_utc": "2014-06-04T23:59:59Z",
}


def cell_area_km2_by_row(
    n_latitude: int = N_LATITUDE,
    step_degrees: float = GRID_STEP,
    earth_radius_km: float = EARTH_RADIUS_KM,
) -> np.ndarray:
    """Exact spherical area of one lon/lat cell in each latitude row."""
    if n_latitude <= 0 or not math.isfinite(step_degrees) or step_degrees <= 0:
        raise ValueError("Grid dimensions and step must be positive")
    if not math.isfinite(earth_radius_km) or earth_radius_km <= 0:
        raise ValueError("Earth radius must be finite and positive")
    if not math.isclose(n_latitude * step_degrees, 180.0, abs_tol=1e-8):
        raise ValueError("Latitude rows must cover exactly 180 degrees")
    delta_lon = math.radians(step_degrees)
    result = np.empty(n_latitude, dtype=np.float64)
    for row in range(n_latitude):
        lower = math.radians(-90.0 + row * step_degrees)
        upper = math.radians(-90.0 + (row + 1) * step_degrees)
        result[row] = earth_radius_km**2 * delta_lon * (math.sin(upper) - math.sin(lower))
    if not np.all(np.isfinite(result)) or np.any(result <= 0):
        raise ArithmeticError("Spherical grid contains a non-positive cell area")
    return result


def poisson_log_likelihood(
    total_expected: float,
    event_counts: Counter[int],
    event_cell_expected: dict[int, float],
) -> float:
    """Independent-Poisson score; an observed event at zero rate gives -infinity."""
    if not math.isfinite(total_expected) or total_expected < 0:
        raise ValueError("Total expected count must be finite and non-negative")
    score = -total_expected
    for cell_id, observed in event_counts.items():
        mu = event_cell_expected.get(cell_id, 0.0)
        if mu <= 0.0:
            return float("-inf")
        score += observed * math.log(mu) - math.lgamma(observed + 1)
    return score


def score_rate_density_map(
    rate_density: np.ndarray,
    area_by_row_km2: np.ndarray,
    event_counts: Counter[int],
    duration_years: float,
    *,
    n_longitude: int = N_LONGITUDE,
) -> dict[str, Any]:
    """Return raw-rate and equal-global-count spatial Poisson scores for one map."""
    rates = np.asarray(rate_density)
    areas = np.asarray(area_by_row_km2, dtype=np.float64)
    if rates.ndim != 2 or rates.shape[0] != len(areas):
        raise ValueError("Rate map rows must match the supplied per-row cell areas")
    if rates.shape[1] != n_longitude:
        raise ValueError("Rate map longitude dimension does not match n_longitude")
    if rates.dtype.kind not in "fiu":
        raise ValueError("Rate map must contain numeric values")
    if not np.all(np.isfinite(rates)):
        raise ValueError("Rate map contains NaN or infinity; missing cells are not imputed")
    if np.any(rates < 0):
        raise ValueError("Rate map contains negative earthquake rates")
    if not np.all(np.isfinite(areas)) or np.any(areas <= 0):
        raise ValueError("Cell areas must be finite and positive")
    if not math.isfinite(duration_years) or duration_years <= 0:
        raise ValueError("Window duration must be finite and positive")

    n_cells = rates.shape[0] * rates.shape[1]
    for cell_id, count in event_counts.items():
        if not 0 <= cell_id < n_cells or count <= 0:
            raise ValueError(f"Invalid event cell/count: {cell_id} -> {count}")

    global_rate = math.fsum(
        float(np.sum(rates[row, :], dtype=np.float64)) * float(areas[row])
        for row in range(rates.shape[0])
    )
    if not math.isfinite(global_rate) or global_rate <= 0:
        raise ValueError("Model has no positive finite global rate")
    raw_total = global_rate * duration_years
    if not math.isfinite(raw_total) or raw_total <= 0:
        raise ValueError("Model has no positive finite expected count in this window")

    raw_mu: dict[int, float] = {}
    for cell_id in event_counts:
        row, col = divmod(cell_id, n_longitude)
        raw_mu[cell_id] = float(rates[row, col]) * float(areas[row]) * duration_years

    observed_total = sum(event_counts.values())
    raw_ll = poisson_log_likelihood(raw_total, event_counts, raw_mu)
    if observed_total:
        scale = observed_total / raw_total
        normalized_mu = {cell_id: mu * scale for cell_id, mu in raw_mu.items()}
        normalized_ll = poisson_log_likelihood(float(observed_total), event_counts, normalized_mu)
    else:
        normalized_mu = {}
        normalized_ll = None

    return {
        "raw_global_rate_events_per_year": global_rate,
        "raw_expected_events_in_window": raw_total,
        "observed_to_raw_expected_ratio": observed_total / raw_total,
        "raw_log_likelihood_nats": raw_ll,
        "spatial_normalized_global_expected_events": float(observed_total) if observed_total else None,
        "spatial_normalized_log_likelihood_nats": normalized_ll,
        "zero_rate_observed_cell_ids": sorted(cell for cell, mu in raw_mu.items() if mu <= 0),
        "event_cell_expected_raw": raw_mu,
        "event_cell_expected_spatial_normalized": normalized_mu,
    }


def area_uniform_log_likelihood(
    event_counts: Counter[int],
    area_by_row_km2: np.ndarray,
    n_longitude: int = N_LONGITUDE,
) -> float | None:
    """Area-uniform reference with the same global expected count as observations."""
    total_observed = sum(event_counts.values())
    if total_observed == 0:
        return None
    total_area = float(np.sum(area_by_row_km2, dtype=np.float64)) * n_longitude
    cell_mu = {
        cell: total_observed * float(area_by_row_km2[cell // n_longitude]) / total_area
        for cell in event_counts
    }
    return poisson_log_likelihood(float(total_observed), event_counts, cell_mu)


def _serial_score(value: float | None) -> tuple[float | None, str]:
    if value is None:
        return None, "not_scored_no_observed_events"
    if value == float("-inf"):
        return None, "negative_infinity_zero_rate_at_observed_cell"
    if not math.isfinite(value):
        raise ValueError("Unexpected non-finite score")
    return float(value), "finite"


def _information_gain(candidate: float | None, reference: float | None) -> dict[str, Any]:
    if candidate is None or reference is None:
        return {"nats": None, "bits_per_event": None, "status": "not_scored_no_observed_events"}
    if candidate == float("-inf") and reference == float("-inf"):
        status = "undefined_both_models_have_zero_rate_at_observed_cells"
        return {"nats": None, "bits_per_event": None, "status": status}
    if candidate == float("-inf"):
        return {"nats": None, "bits_per_event": None,
                "status": "negative_infinity_candidate_has_zero_rate_at_observed_cell"}
    if reference == float("-inf"):
        return {"nats": None, "bits_per_event": None,
                "status": "positive_infinity_reference_has_zero_rate_at_observed_cell"}
    return {"nats": candidate - reference, "bits_per_event": None, "status": "finite"}


def _validate_metadata(metadata: dict[str, Any], shape: tuple[int, int]) -> None:
    if metadata.get("schema_version") != "1.0.0":
        raise ValueError("metadata_json schema_version must be 1.0.0")
    if metadata.get("quantity") != "annual_rate_density" or metadata.get("units") != "events/km^2/year":
        raise ValueError("All maps must be annual rate density in events/km^2/year")
    threshold = metadata.get("threshold_mw")
    if not isinstance(threshold, (int, float)) or not math.isfinite(float(threshold)):
        raise ValueError("metadata_json must declare a finite threshold_mw")
    if not math.isclose(float(threshold) * 100, round(float(threshold) * 100), abs_tol=1e-7):
        raise ValueError("threshold_mw must be specified to 0.01 magnitude")
    if metadata.get("depth_km_inclusive") != [0.0, 70.0]:
        raise ValueError("All maps must declare the common inclusive depth range [0, 70] km")

    grid = metadata.get("grid")
    if not isinstance(grid, dict):
        raise ValueError("metadata_json must declare grid metadata")
    expected = {
        "rows": shape[0], "columns": shape[1], "step_degrees": GRID_STEP,
        "longitude_min": -180.0, "latitude_min": -90.0,
        "row_order": "south_to_north", "column_order": "west_to_east",
    }
    for key, value in expected.items():
        actual = grid.get(key)
        if isinstance(value, float):
            if not isinstance(actual, (int, float)) or not math.isclose(float(actual), value, abs_tol=1e-9):
                raise ValueError(f"Grid metadata mismatch for {key}: expected {value}, got {actual!r}")
        elif actual != value:
            raise ValueError(f"Grid metadata mismatch for {key}: expected {value!r}, got {actual!r}")

    for key, value in EXPECTED_DATES.items():
        if parse_utc(str(metadata.get(key, ""))) != parse_utc(value):
            raise ValueError(f"All maps must use original GEAR1 {key}: {value}")

    for field in ("model_generation_methods", "magnitude_alignment_methods", "depth_alignment_methods"):
        mapping = metadata.get(field)
        if not isinstance(mapping, dict):
            raise ValueError(f"metadata_json must include {field}")
        for model in MODEL_NAMES:
            if not isinstance(mapping.get(model), str) or not mapping[model].strip():
                raise ValueError(f"metadata_json {field}.{model} must explain the method")

    hashes = metadata.get("source_sha256")
    if not isinstance(hashes, dict):
        raise ValueError("metadata_json must include source_sha256")
    missing = REQUIRED_SOURCE_HASHES - set(hashes)
    if missing:
        raise ValueError(f"Missing source SHA-256 entries: {sorted(missing)}")
    for name in REQUIRED_SOURCE_HASHES:
        if not isinstance(hashes[name], str) or not re.fullmatch(r"[0-9a-fA-F]{64}", hashes[name]):
            raise ValueError(f"Invalid SHA-256 for source {name}")


def load_rate_maps(path: Path) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    with np.load(path, allow_pickle=False) as archive:
        required = set(MODEL_KEYS) | {"metadata_json"}
        missing = required - set(archive.files)
        if missing:
            raise ValueError(f"Map NPZ is missing arrays: {sorted(missing)}")
        raw = archive["metadata_json"]
        if raw.shape != ():
            raise ValueError("metadata_json must be a scalar JSON string")
        try:
            metadata = json.loads(str(raw.item()))
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("metadata_json is not valid JSON") from exc
        if not isinstance(metadata, dict):
            raise ValueError("metadata_json must decode to an object")
        maps = {name: np.array(archive[name], copy=True) for name in MODEL_KEYS}
    return metadata, maps


def run_comparison(
    maps_npz: Path,
    catalogue_path: Path,
    output_dir: Path,
    *,
    source_filter: str = "ISC-GEM-main",
    catalogue_version: str = "13.0",
) -> dict[str, Any]:
    metadata, maps = load_rate_maps(maps_npz)
    shape = (N_LATITUDE, N_LONGITUDE)
    _validate_metadata(metadata, shape)
    for name, rate_map in maps.items():
        if rate_map.shape != shape:
            raise ValueError(f"{name} has shape {rate_map.shape}; expected {shape}")
        if rate_map.dtype.kind not in "fiu" or not np.all(np.isfinite(rate_map)):
            raise ValueError(f"{name} must be a complete finite numeric grid; no imputation is allowed")
        if np.any(rate_map < 0):
            raise ValueError(f"{name} contains negative rates")

    threshold = float(metadata["threshold_mw"])
    start = parse_utc(metadata["forecast_start_utc"])
    end = parse_utc(metadata["forecast_end_utc"])
    issue = parse_utc(metadata["issue_date_utc"])
    if not start < issue < end:
        raise ValueError("GEAR1 issueDate must fall inside the 2014 forecast interval")

    observations, observation_meta = load_observations(
        catalogue_path, (threshold,), start, end, issue, source_filter
    )
    full_seconds = (end - start).total_seconds()
    post_start = max(start, issue)
    windows = {
        "full_period_hindcast": (start, end),
        "post_issue_period": (post_start, end),
    }
    areas = cell_area_km2_by_row(N_LATITUDE, GRID_STEP)
    score_rows: list[dict[str, Any]] = []
    event_rows: list[dict[str, Any]] = []

    for window_name, (window_start, window_end) in windows.items():
        seconds = (window_end - window_start).total_seconds()
        duration_years = seconds / SECONDS_PER_YEAR
        counts = observations[window_name][0]
        observed_total = sum(counts.values())
        results = {
            model: score_rate_density_map(
                maps[key], areas, counts, duration_years, n_longitude=N_LONGITUDE
            )
            for model, key in zip(MODEL_NAMES, MODEL_KEYS)
        }
        uniform_ll = area_uniform_log_likelihood(counts, areas, N_LONGITUDE)
        gear1_ll = results["gear1"]["spatial_normalized_log_likelihood_nats"]
        serialized: dict[str, Any] = {}

        for model, result in results.items():
            raw_ll, raw_status = _serial_score(result["raw_log_likelihood_nats"])
            normalized_ll, normalized_status = _serial_score(
                result["spatial_normalized_log_likelihood_nats"]
            )
            gain_uniform = _information_gain(
                result["spatial_normalized_log_likelihood_nats"], uniform_ll
            )
            gain_gear1 = _information_gain(
                result["spatial_normalized_log_likelihood_nats"], gear1_ll
            )
            for gain in (gain_uniform, gain_gear1):
                if gain["nats"] is not None and observed_total:
                    gain["bits_per_event"] = gain["nats"] / observed_total / math.log(2.0)
            serialized[model] = {
                "raw_global_rate_events_per_year": result["raw_global_rate_events_per_year"],
                "raw_expected_events_in_window": result["raw_expected_events_in_window"],
                "observed_to_raw_expected_ratio": result["observed_to_raw_expected_ratio"],
                "raw_poisson_log_likelihood_nats": raw_ll,
                "raw_score_status": raw_status,
                "spatial_normalized_global_expected_events": result["spatial_normalized_global_expected_events"],
                "spatial_normalized_poisson_log_likelihood_nats": normalized_ll,
                "spatial_normalized_score_status": normalized_status,
                "zero_rate_observed_cell_count": len(result["zero_rate_observed_cell_ids"]),
                "zero_rate_observed_cell_ids": result["zero_rate_observed_cell_ids"],
                "information_gain_vs_area_uniform": gain_uniform,
                "information_gain_vs_gear1": gain_gear1,
            }

        for cell_id, count in sorted(counts.items()):
            row, col = divmod(cell_id, N_LONGITUDE)
            record: dict[str, Any] = {
                "window": window_name, "threshold_mw": threshold, "cell_id": cell_id,
                "row_south_to_north": row, "column_west_to_east": col,
                "latitude_center": -90.0 + (row + 0.5) * GRID_STEP,
                "longitude_center": -180.0 + (col + 0.5) * GRID_STEP,
                "cell_area_km2": float(areas[row]), "observed_events": count,
            }
            for model, key in zip(MODEL_NAMES, MODEL_KEYS):
                record[f"{model}_rate_density_events_km2_year"] = float(maps[key][row, col])
                record[f"{model}_expected_count_raw"] = results[model]["event_cell_expected_raw"][cell_id]
                record[f"{model}_expected_count_spatial_normalized"] = (
                    results[model]["event_cell_expected_spatial_normalized"].get(cell_id)
                )
            event_rows.append(record)

        score_rows.append({
            "window": window_name, "threshold_mw": threshold,
            "start_utc": window_start.isoformat(), "end_utc_exclusive": window_end.isoformat(),
            "duration_days": seconds / 86400.0,
            "duration_fraction_of_full_interval": seconds / full_seconds,
            "observed_events": observed_total,
            "normalized_global_expected_events_for_each_model": observed_total if observed_total else None,
            "area_uniform_normalized_log_likelihood_nats": (
                None if uniform_ll is None or uniform_ll == float("-inf") else uniform_ll
            ),
            "area_uniform_score_status": "not_scored_no_observed_events" if uniform_ll is None else "finite",
            "models": serialized,
        })

    output_dir.mkdir(parents=True, exist_ok=True)
    event_path = output_dir / "parent_model_comparison_event_cells.csv"
    fields = [
        "window", "threshold_mw", "cell_id", "row_south_to_north",
        "column_west_to_east", "latitude_center", "longitude_center",
        "cell_area_km2", "observed_events",
    ]
    for model in MODEL_NAMES:
        fields.extend([
            f"{model}_rate_density_events_km2_year",
            f"{model}_expected_count_raw",
            f"{model}_expected_count_spatial_normalized",
        ])
    with event_path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(event_rows)

    summary = {
        "schema_version": "1.0.0",
        "comparison": "original GEAR1 vs Kagan-Jackson smoothed seismicity vs GSRM2.1/SHIFT tectonic parent",
        "maps_npz_sha256": sha256_file(maps_npz),
        "catalogue_sha256": observation_meta["catalogue_sha256"],
        "catalogue_version_declared": catalogue_version,
        "catalogue_source_filter": source_filter,
        "map_metadata": metadata,
        "observation_filter": {
            **observation_meta,
            "depth_km_inclusive": [0.0, MAX_DEPTH_KM],
            "magnitude_rule": f"Mw >= {threshold:.2f}",
            "full_period_window": "2014-01-01T00:00:00Z <= origin_time < 2015-01-01T00:00:00Z",
            "post_issue_window": "2014-06-04T23:59:59Z < origin_time < 2015-01-01T00:00:00Z",
        },
        "grid_area": {
            "rows": N_LATITUDE, "columns": N_LONGITUDE, "step_degrees": GRID_STEP,
            "earth_radius_km": EARTH_RADIUS_KM,
            "cell_area_method": "R^2 * delta_lon_rad * (sin(lat_upper) - sin(lat_lower))",
            "global_area_km2": float(np.sum(areas, dtype=np.float64) * N_LONGITUDE),
        },
        "scoring": {
            "primary": "independent-cell Poisson log likelihood after normalizing every model to the same observed global event count in each window",
            "raw_rate_diagnostic": "raw global rate, expected count, observed/expected ratio and un-normalized Poisson score",
            "zero_intensity": "no epsilon or pseudocount; an observed event at zero rate receives -infinity",
            "aftershocks": "not declustered; dependent sequences violate the independent-Poisson assumption",
            "catalogue_limitation": "ISC-GEM v13.0 is a modern retrospective catalogue, not a 2014 as-of snapshot",
            "blind_test_limitation": "post-issue scoring still uses a retrospective catalogue and is not a strict prospective blind test",
        },
        "score_rows": score_rows,
        "event_cells_csv": event_path.name,
    }
    (output_dir / "parent_model_comparison_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--maps", type=Path, required=True,
                        help="NPZ with three complete rate-density maps and metadata_json")
    parser.add_argument("--catalogue", type=Path, required=True,
                        help="Normalized ISC-GEM v13.0 catalogue CSV")
    parser.add_argument("--output", type=Path,
                        default=Path("research/outputs/gear1-parent-comparison"))
    parser.add_argument("--source-filter", default="ISC-GEM-main")
    parser.add_argument("--catalogue-version", default="13.0")
    args = parser.parse_args()
    result = run_comparison(
        args.maps, args.catalogue, args.output,
        source_filter=args.source_filter, catalogue_version=args.catalogue_version,
    )
    print(json.dumps({
        "status": "completed",
        "maps_npz_sha256": result["maps_npz_sha256"],
        "catalogue_sha256": result["catalogue_sha256"],
        "score_rows": len(result["score_rows"]),
        "summary": str(args.output / "parent_model_comparison_summary.json"),
        "event_cells": str(args.output / "parent_model_comparison_event_cells.csv"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
