import math
from collections import Counter

import numpy as np
import pytest

from research.compare_gear1_parents import (
    EARTH_RADIUS_KM,
    area_uniform_log_likelihood,
    cell_area_km2_by_row,
    score_rate_density_map,
)


def test_spherical_cell_areas_integrate_to_surface_area():
    areas = cell_area_km2_by_row()
    global_area = float(np.sum(areas) * 3600)
    sphere_area = 4.0 * math.pi * EARTH_RADIUS_KM**2
    assert math.isclose(global_area, sphere_area, rel_tol=1e-12)
    assert areas[0] < areas[900]
    assert areas[-1] == pytest.approx(areas[0], rel=1e-12)


def test_rate_density_score_uses_cell_area_and_equal_global_normalization():
    rates = np.array([[1.0, 2.0], [3.0, 4.0]])
    areas = np.array([2.0, 4.0])
    events = Counter({0: 1, 3: 1})
    result = score_rate_density_map(rates, areas, events, 1.0, n_longitude=2)

    assert result["raw_global_rate_events_per_year"] == pytest.approx(34.0)
    assert result["raw_expected_events_in_window"] == pytest.approx(34.0)
    assert result["spatial_normalized_global_expected_events"] == 2.0
    assert result["event_cell_expected_spatial_normalized"][0] == pytest.approx(4.0 / 34.0)
    assert result["event_cell_expected_spatial_normalized"][3] == pytest.approx(32.0 / 34.0)
    assert math.isfinite(result["spatial_normalized_log_likelihood_nats"])


def test_area_uniform_reference_weights_cells_by_surface_area():
    areas = np.array([1.0, 3.0])
    events = Counter({0: 1, 3: 1})
    score = area_uniform_log_likelihood(events, areas, n_longitude=2)
    expected = -2.0 + math.log(2.0 / 8.0) + math.log(6.0 / 8.0)
    assert score == pytest.approx(expected)


def test_zero_rate_at_observed_event_is_negative_infinity_without_epsilon():
    rates = np.array([[0.0, 1.0], [1.0, 1.0]])
    result = score_rate_density_map(
        rates, np.array([1.0, 1.0]), Counter({0: 1}), 1.0, n_longitude=2
    )
    assert result["spatial_normalized_log_likelihood_nats"] == float("-inf")
    assert result["zero_rate_observed_cell_ids"] == [0]
    assert result["event_cell_expected_spatial_normalized"][0] == 0.0


def test_missing_or_negative_rate_values_are_rejected_not_imputed():
    areas = np.array([1.0, 1.0])
    events = Counter({0: 1})
    with pytest.raises(ValueError, match="NaN or infinity"):
        score_rate_density_map(np.array([[1.0, np.nan], [1.0, 1.0]]), areas, events, 1.0, n_longitude=2)
    with pytest.raises(ValueError, match="negative"):
        score_rate_density_map(np.array([[1.0, -0.1], [1.0, 1.0]]), areas, events, 1.0, n_longitude=2)


def test_shape_and_zero_global_rate_are_rejected():
    areas = np.array([1.0, 1.0])
    events = Counter({0: 1})
    with pytest.raises(ValueError, match="longitude dimension"):
        score_rate_density_map(np.ones((2, 3)), areas, events, 1.0, n_longitude=2)
    with pytest.raises(ValueError, match="no positive finite global rate"):
        score_rate_density_map(np.zeros((2, 2)), areas, events, 1.0, n_longitude=2)


def test_empty_window_has_no_spatial_normalized_score():
    result = score_rate_density_map(
        np.ones((2, 2)), np.array([1.0, 1.0]), Counter(), 1.0, n_longitude=2
    )
    assert result["spatial_normalized_global_expected_events"] is None
    assert result["spatial_normalized_log_likelihood_nats"] is None
