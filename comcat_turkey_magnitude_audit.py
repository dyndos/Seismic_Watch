"""Summarise 2023 Turkey-pilot ComCat magnitude types; no data leave the computer.
Run from repository root: python comcat_turkey_magnitude_audit.py
This is descriptive, not magnitude conversion, completeness, or a forecast.
"""
import csv
import json
import math
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

path = Path('research/outputs/global-catalogue/global_catalogue_normalized.csv')
start = datetime(2023, 1, 1, tzinfo=timezone.utc)
end = datetime(2024, 1, 1, tzinfo=timezone.utc)
valid_mw = {'mw', 'mww', 'mwc', 'mwb', 'mwr'}
counters = Counter()
by_type = {}


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


with path.open(encoding='utf-8-sig', newline='') as f:
    for r in csv.DictReader(f):
        if r.get('source') != 'USGS-ComCat':
            continue
        try:
            t = datetime.fromisoformat(r['origin_time'].replace('Z', '+00:00'))
            if t.utcoffset() is None:
                raise ValueError('time has no offset')
            lat, lon = number(r.get('latitude')), number(r.get('longitude'))
            if lat is None or lon is None or not (start <= t < end and 33 <= lat < 43 and 25 <= lon < 48):
                continue
        except (ValueError, KeyError, TypeError):
            counters['invalid_time_or_fields'] += 1
            continue
        kind = (r.get('magnitude_type') or 'unknown').strip().lower()
        eligible = (r.get('mw_eligible') or '').strip().lower() in {'true', '1', 'yes', 'y'}
        depth, mag = number(r.get('depth_km')), number(r.get('reported_magnitude'))
        bucket = by_type.setdefault(kind, Counter())
        bucket['events_in_box_any_depth'] += 1
        bucket['mw_eligible_flag_true'] += int(eligible)
        if depth is None:
            bucket['depth_unknown'] += 1
        elif 0 <= depth <= 70:
            bucket['depth_0_70_km'] += 1
            if mag is not None and mag >= 5.95:
                bucket['depth_0_70_reported_mag_ge_5_95'] += 1
        else:
            bucket['depth_outside_0_70_km'] += 1
        if eligible != (kind in valid_mw):
            counters['magnitude_type_flag_mismatches'] += 1

result = {
    'scope': 'USGS-ComCat, 2023 UTC, 33<=latitude<43, 25<=longitude<48; retrospective descriptive audit',
    'note': 'Magnitude types are not interchangeable; do not add non-Mw values to Mw totals without validation. Source query threshold and completeness still need verification.',
    'counts_by_type': {k: dict(sorted(v.items())) for k, v in sorted(by_type.items())},
    'issues': dict(counters),
}
print(json.dumps(result, indent=2, ensure_ascii=False))
