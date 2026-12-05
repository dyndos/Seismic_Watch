"""List pilot-area 2023 ComCat events with reported magnitude >= 5.95.

Read-only diagnostic. Non-Mw types are NOT equivalent to Mw. No network access.
The CSV is the normalized catalogue, not proof of what was known in 2023.
"""
import csv
import json
import math
from datetime import datetime, timezone
from pathlib import Path

CATALOG = Path('research/outputs/global-catalogue/global_catalogue_normalized.csv')
START = datetime(2023, 1, 1, tzinfo=timezone.utc)
END = datetime(2024, 1, 1, tzinfo=timezone.utc)


def number(value):
    try:
        x = float(value)
        return x if math.isfinite(x) else None
    except (ValueError, TypeError):
        return None


def main():
    events = []
    with CATALOG.open(encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        required = {'event_id', 'source_record_id', 'source', 'origin_time', 'latitude', 'longitude', 'depth_km', 'reported_magnitude', 'magnitude_type', 'mw_eligible'}
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f'Missing required columns: {sorted(missing)}')
        for r in reader:
            if r['source'] != 'USGS-ComCat':
                continue
            try:
                t = datetime.fromisoformat(r['origin_time'].replace('Z', '+00:00'))
                if t.utcoffset() is None:
                    continue
            except ValueError:
                continue
            lat, lon, dep, mag = (number(r[k]) for k in ('latitude', 'longitude', 'depth_km', 'reported_magnitude'))
            if any(x is None for x in (lat, lon, dep, mag)):
                continue
            if not (START <= t < END and 33 <= lat < 43 and 25 <= lon < 48 and 0 <= dep <= 70 and mag >= 5.95):
                continue
            events.append({
                'event_id': r['event_id'], 'source_record_id': r['source_record_id'],
                'origin_time': r['origin_time'], 'latitude': lat, 'longitude': lon,
                'depth_km': dep, 'reported_magnitude': mag,
                'magnitude_type': r['magnitude_type'], 'mw_eligible': r['mw_eligible'],
            })
    events.sort(key=lambda x: (x['origin_time'], x['event_id']))
    print(json.dumps({'note': 'Reported magnitude threshold only, not equivalent to Mw for non-Mw types; no forecast.', 'events': events}, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
